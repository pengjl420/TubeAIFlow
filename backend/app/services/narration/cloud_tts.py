import json
import logging
import math
import re
import time
import wave
from contextlib import suppress
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace

import httpx
from sqlalchemy import update
from sqlmodel import Session, select

from app.database import engine
from app.infrastructure import credential_store
from app.infrastructure.file_storage import ensure_inside_workspace
from app.integrations import comfyui, ssh_tunnel
from app.models.cloud_gpu import CloudGPUInstance
from app.models.cloud_tts import CloudTTSTest
from app.models.shot_image import ShotImageConnection
from app.services import cloud_gpu
from app.services.narration.forced_subtitles import srt_from_spoken_alignment, spoken_alignment_text

REMOTE_PORT = 8191
MAX_REFERENCE_BYTES = 32 * 1024 * 1024
MAX_WAV_BYTES = 64 * 1024 * 1024
ENGINES = {
    ("index_tts", "zh-CN"): "IndexTTS",
    ("cosyvoice", "yue-HK"): "CosyVoice2",
    ("qwen3_tts", "en-US"): "Qwen3-TTS",
}
logger = logging.getLogger(__name__)


def task_directory(task: CloudTTSTest) -> Path:
    workspace = Path(task.workspace)
    return ensure_inside_workspace(workspace / "cloud-tts-tests" / task.id, workspace)


def open_connection(session: Session, connection_port: int, local_port: int) -> httpx.Client:
    row = session.get(ShotImageConnection, connection_port)
    if not row or not row.ssh_host or not row.ssh_user:
        raise comfyui.ComfyError("请选择已保存的 SSH 连接。")
    instance = session.get(CloudGPUInstance, connection_port)
    if instance and local_port != instance.narration_local_port:
        raise comfyui.ComfyError("请使用该 GPU 实例已保存的配音转发端口。")
    if not instance and session.exec(select(CloudGPUInstance.visual_port).where(
        CloudGPUInstance.narration_local_port == local_port,
    )).first() is not None:
        raise comfyui.ComfyError("该配音转发端口已绑定到其他 GPU 实例。")
    if session.get(ShotImageConnection, local_port):
        raise comfyui.ComfyError("配音转发端口与现有 ComfyUI 连接冲突，请更换本地端口。")
    password = None
    if row.ssh_password_credential_id:
        password = credential_store.load_secret(row.ssh_password_credential_id)
        if not password:
            raise comfyui.ComfyError("SSH 登录密码缺失，请重新保存连接。")
    remote_port = instance.narration_remote_port if instance else REMOTE_PORT
    target = ssh_tunnel.Target(row.ssh_host, row.ssh_user, row.ssh_port, remote_port)
    ssh_tunnel.tunnels.ensure(local_port, target, password=password)
    return comfyui.client(local_port, "")


def _resident_status(state):
    if not isinstance(state, dict) or state.get("protocol") != 1:
        return None
    error = state.get("error", "")
    models = state.get("models")
    return {
        "protocol": 1,
        **{key: state.get(key) is True for key in ("enabled", "ready", "loaded", "busy")},
        "device": "cuda:0" if state.get("device") == "cuda:0" else None,
        "models": [name for name in ("Qwen3-TTS-12Hz-1.7B-Base", "Qwen3-ForcedAligner-0.6B")
                   if isinstance(models, list) and name in models],
        "error": error if error in ("", "oom", "cuda_required", "load_failed", "inference_failed",
                                     "exit_pending", "incompatible_runner") else "unknown",
    }


def readiness(http: httpx.Client) -> dict:
    info = comfyui.health(http)
    response = http.get("/tubeaifolw/narration/readiness")
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict) or data.get("protocol") != 1:
        raise comfyui.ComfyError("请更新独立配音实例的 TubeAiFolw 节点。")
    response = http.get("/object_info")
    response.raise_for_status()
    nodes = response.json()
    required = {"LoadAudio", "TubeAiFolwNarrationTTS", "TubeAiFolwNarrationSaveWav"}
    if not required.issubset(nodes):
        raise comfyui.ComfyError("独立实例缺少读取音频、配音或 WAV 保存节点。")
    return {
        "devices": [str(item.get("name", ""))[:160] for item in info["devices"] if isinstance(item, dict)],
        "cuda_visible": any(isinstance(item, dict) and
                            (item.get("type") == "cuda" or str(item.get("name", "")).startswith("cuda:"))
                            for item in info["devices"]),
        "engines": {name: data.get("engines", {}).get(name) is True for name in ENGINES.values()},
        "alignment": data.get("alignment") is True and "TubeAiFolwNarrationAlign" in nodes,
        "qwen_speed": data.get("qwen_speed") is True,
        "mixed_qwen": data.get("mixed_qwen") is True,
        "resident": _resident_status(data.get("resident")),
        "long_batch": data.get("long_batch") is True,
        "dedicated_gpu": data.get("dedicated_gpu") is True,
        "batch": data.get("batch_protocol") == 1 and "TubeAiFolwNarrationBatch" in nodes,
    }


def workflow(task: CloudTTSTest, filename: str) -> dict:
    template = {
        "1": {"class_type": "LoadAudio", "inputs": {"audio": filename}},
        "2": {"class_type": "TubeAiFolwNarrationTTS", "inputs": {
            "engine": task.engine, "text": task.text, "reference_audio": ["1", 0],
            "reference_text": task.reference_text, "speed": task.speed, "require_gpu": task.require_gpu,
        }},
        "3": {"class_type": "TubeAiFolwNarrationSaveWav", "inputs": {"audio": ["2", 0], "device": ["2", 1]}},
    }
    if task.align:
        template["4"] = {"class_type": "TubeAiFolwNarrationAlign", "inputs": {
            "audio": ["2", 0], "text": spoken_alignment_text(task.text),
            "language": {"zh-CN": "Chinese", "yue-HK": "Cantonese", "en-US": "English"}[task.language],
        }}
    return template


def check_speed(ready: dict, engine: str, speed: float) -> None:
    if engine == "Qwen3-TTS" and speed != 1 and not ready.get("qwen_speed"):
        raise comfyui.ComfyError("云端节点尚未支持 Qwen3-TTS 变速，请更新配音节点或使用 1.00×")


def _submit(session: Session, http: httpx.Client, task: CloudTTSTest, deadline: float) -> bool:
    ready = readiness(http)
    check_speed(ready, task.engine, task.speed)
    if not ready["engines"].get(task.engine) or task.align and not ready["alignment"]:
        raise comfyui.ComfyError("云端缺少所选引擎或强制对齐的部署文件。")
    if task.require_gpu and not ready["cuda_visible"]:
        raise comfyui.ComfyError("独立配音实例未报告 CUDA 设备，请检查专用 GPU 启动配置。")
    filename = f"tubeaifolw-narration-{task.id}{task.reference_extension}"
    # ComfyUI's input upload route also stores audio files for LoadAudio.
    with (task_directory(task) / f"reference{task.reference_extension}").open("rb") as stream:
        response = http.post("/upload/image", files={"image": (filename, stream)},
                             data={"type": "input", "overwrite": "true"}, timeout=30)
    response.raise_for_status()
    result = response.json()
    if (result.get("name"), result.get("subfolder"), result.get("type")) != (filename, "", "input"):
        raise comfyui.ComfyError("云端没有确认保存参考音频。")
    cloud_gpu.verify_submission_queue(session, task.connection_port, "narration", http)
    cloud_gpu.lock_database(session)
    session.refresh(task)
    if task.status != "queued" or task.next_check != deadline or deadline <= time.time():
        session.rollback()
        return False
    if not cloud_gpu.can_submit_locked(session, task.connection_port, "narration", forward=task.local_port):
        session.rollback()
        return True
    task.preparing = False
    task.status = "submitting"
    task.updated_at = time.time()
    session.commit()
    task.prompt_id = comfyui.submit(http, workflow(task, filename), task.id)
    task.status = "remote"
    return True


def find_prompt(http: httpx.Client, request_id: str) -> str:
    """Resolve a ComfyUI prompt_id from its submitted client_id via shared client helper."""
    return comfyui.find_prompt_by_client_id(http, request_id) or ""


_find_prompt = find_prompt


def _receive(http: httpx.Client, task: CloudTTSTest) -> None:
    outputs = comfyui.completed_outputs(http, task.prompt_id)
    if outputs is None:
        if comfyui.prompt_queue_state(http, task.prompt_id):
            task.missing_since = 0
            return
        task.missing_since = task.missing_since or time.time()
        if time.time() - task.missing_since < 60:
            return
        outputs = comfyui.completed_outputs(http, task.prompt_id)
        if outputs is None:
            raise comfyui.ComfyError("云端队列和历史持续找不到原测试，已结束等待，未重新提交。")
    task.missing_since = 0
    saved = outputs.get("3", {})
    audio = saved.get("audio", [])
    devices = saved.get("device", [])
    if len(audio) != 1 or len(devices) != 1 or not isinstance(devices[0], str):
        raise comfyui.ComfyError("云端未返回一份有效的 WAV 和推理设备。")
    record = audio[0]
    if (not isinstance(record, dict) or record.get("type") != "output"
            or record.get("subfolder") != "TubeAiFolwNarration"
            or not re.fullmatch(r"[a-f0-9]{32}\.wav", str(record.get("filename", "")))):
        raise comfyui.ComfyError("云端 WAV 文件信息无效。")
    task.device = devices[0][:200]
    if task.require_gpu and not task.device.startswith("cuda:"):
        raise comfyui.ComfyError("远端未确认本次 TTS 使用 CUDA。")
    alignment = outputs.get("4", {})
    if task.align:
        timestamps = alignment.get("timestamps", [])
        try:
            items = json.loads(timestamps[0]) if timestamps else []
        except (ValueError, TypeError, KeyError):
            items = []
        if isinstance(items, list) and items and all(
            isinstance(item, dict) and isinstance(item.get("text"), str)
            and all(isinstance(item.get(key), (int, float)) and math.isfinite(item[key])
                    for key in ("start_time", "end_time"))
            and 0 <= item["start_time"] <= item["end_time"]
            for item in items
        ):
            task.alignment_json = json.dumps(items, ensure_ascii=False)
    task.output_json = json.dumps({key: record[key] for key in ("filename", "subfolder", "type")})
    task.status = "downloading"


class InvalidWav(comfyui.ComfyError):
    """A downloaded segment is unusable even if the connection succeeded."""


def download_wav(http: httpx.Client, record: dict, target: Path) -> float:
    staging = target.with_suffix(".partial.wav")
    try:
        with http.stream("GET", "/view", params=record, timeout=30) as response:
            response.raise_for_status()
            size = 0
            with staging.open("wb") as stream:
                for chunk in response.iter_bytes(65536):
                    size += len(chunk)
                    if size > MAX_WAV_BYTES:
                        raise InvalidWav("云端分段 WAV 超过下载上限。")
                    stream.write(chunk)
        with wave.open(str(staging), "rb") as wav:
            frames = wav.getnframes()
            frame_size = wav.getnchannels() * wav.getsampwidth()
            if not frames or not frame_size or frames * frame_size > size:
                raise InvalidWav("WAV 为空或音频数据不完整。")
            for start in range(0, frames, 8192):
                chunk_frames = min(8192, frames - start)
                if len(wav.readframes(chunk_frames)) != chunk_frames * frame_size:
                    raise InvalidWav("WAV 音频数据不完整。")
            if wav.getframerate() <= 0:
                raise InvalidWav("WAV 采样率无效。")
            duration = frames / wav.getframerate()
        staging.replace(target)
    finally:
        staging.unlink(missing_ok=True)
    return duration


def _download(http: httpx.Client, task: CloudTTSTest) -> None:
    directory = task_directory(task)
    duration = download_wav(http, json.loads(task.output_json), directory / "output.wav")
    if task.align:
        _archive_subtitle(task, directory, duration)
    task.duration = duration
    task.status = "succeeded"


def _archive_subtitle(task: CloudTTSTest, directory: Path, duration: float) -> None:
    if not task.alignment_json:
        task.error = "强制对齐失败，未生成 SRT。WAV 仍可试听和下载。"
        return
    staged = directory / "output.partial.srt"
    try:
        items = [SimpleNamespace(**item) for item in json.loads(task.alignment_json)]
        srt = srt_from_spoken_alignment(task.text, items, duration)
        staged.write_text(srt, encoding="utf-8", newline="\n")
        staged.replace(directory / "output.srt")
    except ValueError as exc:
        task.error = f"SRT 生成失败：{exc}。WAV 仍可试听和下载。"
    except OSError:
        task.error = "无法保存 SRT。WAV 仍可试听和下载。"
    finally:
        with suppress(OSError):
            staged.unlink(missing_ok=True)


def process_next(session: Session) -> bool:
    now = time.time()
    stale = session.exec(select(CloudTTSTest.id).where(
        CloudTTSTest.status == "submitting", CloudTTSTest.next_check <= now,
    ).limit(1)).first()
    if stale:
        session.exec(update(CloudTTSTest).where(
            CloudTTSTest.id == stale, CloudTTSTest.status == "submitting", CloudTTSTest.next_check <= now,
        ).values(status="submission_unknown", next_check=0, error="正在核对上次提交。"))
        session.commit()
    task = session.exec(select(CloudTTSTest).where(
        CloudTTSTest.status.in_(("queued", "remote", "downloading", "submission_unknown")),
        CloudTTSTest.next_check <= now,
    ).order_by(CloudTTSTest.next_check, CloudTTSTest.created_at).limit(1)).first()
    if task is None:
        return False
    phase, original_check = task.status, task.next_check
    if phase == "queued" and (not cloud_gpu.phase_allowed(session, "narration")
                              or not cloud_gpu.prepare_dispatch(session, task.connection_port, "narration", forward=task.local_port)):
        session.exec(update(CloudTTSTest).where(
            CloudTTSTest.id == task.id, CloudTTSTest.status == "queued", CloudTTSTest.next_check <= now,
        ).values(next_check=time.time() + cloud_gpu.RETRY_SECONDS, preparing=False))
        session.commit()
        return True
    claimed = session.exec(update(CloudTTSTest).where(
        CloudTTSTest.id == task.id, CloudTTSTest.status == phase, CloudTTSTest.next_check == original_check,
    ).values(next_check=now + 120, preparing=phase == "queued"))
    session.commit()
    if not claimed.rowcount:
        return False
    try:
        with open_connection(session, task.connection_port, task.local_port) as http:
            task.error = ""
            if phase == "queued":
                if not _submit(session, http, task, now + 120):
                    return True
            elif phase == "remote":
                _receive(http, task)
            elif phase == "downloading":
                _download(http, task)
            else:
                task.prompt_id = _find_prompt(http, task.id)
                task.status = "remote" if task.prompt_id else "submission_unknown"
                if task.prompt_id:
                    task.missing_since = 0
                else:
                    task.missing_since = task.missing_since or time.time()
                    task.error = "尚未在云端队列或最近的记录中找到原任务。"
    except cloud_gpu.InstanceBusy as exc:
        task.error = str(exc)
    except comfyui.SubmissionUnknown as exc:
        task.status, task.error = "submission_unknown", str(exc)
    except (httpx.HTTPError, ssh_tunnel.TunnelError) as exc:
        task.missing_since = 0
        task.status = "failed" if phase == "queued" else phase
        task.error = str(exc) if isinstance(exc, ssh_tunnel.TunnelError) else (
            "无法访问云端配音服务，请核对 SSH 隧道和独立实例。"
        )
    except (comfyui.ComfyError, OSError, ValueError, EOFError, wave.Error, TypeError, KeyError, AttributeError) as exc:
        task.status = "failed"
        task.error = str(exc) if isinstance(exc, comfyui.ComfyError) else "无法读取本地音频或云端结果格式无效。"
    task.updated_at = time.time()
    task.preparing = False
    interval = 15 if task.error else 2
    task.next_check = task.updated_at + interval
    session.commit()
    return True


def start_worker() -> tuple[Event, Thread]:
    stop = Event()

    def run() -> None:
        while not stop.is_set():
            try:
                with Session(engine) as session:
                    processed = process_next(session)
            except Exception:
                logger.exception("Cloud TTS test worker error")
                processed = False
            if not processed:
                stop.wait(1)

    thread = Thread(target=run, name="cloud-tts-test", daemon=True)
    thread.start()
    return stop, thread
