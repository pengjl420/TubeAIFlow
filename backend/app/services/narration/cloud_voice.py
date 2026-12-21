"""Persistent batches for the formal cloud narration queue."""

import json
import logging
import math
import os
import re
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from uuid import uuid4

import httpx
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.config import get_settings
from app.database import engine
from app.infrastructure.atomic_files import atomic_output_path, write_text_atomic
from app.infrastructure.file_storage import ensure_inside_workspace
from app.integrations import comfyui, ssh_tunnel
from app.integrations.tts.runner_io import sha256_file, write_json
from app.models.cloud_gpu import CloudGPUInstance
from app.models.cloud_tts import CloudTTSTest
from app.models.cloud_voice_batch import CloudVoiceBatch
from app.models.video_plan import VideoPlan, VideoTranscriptSegment
from app.models.voice_generation import VoiceGenerationTask
from app.models.shot_image import ShotImageConnection
from app.services import cloud_gpu, shot_image_queue
from app.services.narration import cloud_tts, forced_subtitles, tts_service, voice_profile_service
from app.services.narration.output_paths import resolve_task_workspace, voice_output_directory
from app.services.narration.transcript_segments import character_count
from app.shared.time import utc_now_iso


ACTIVE = ("queued", "submitting", "submission_unknown", "remote", "downloading")
logger = logging.getLogger(__name__)


def directory(task: VoiceGenerationTask) -> Path:
    workspace = resolve_task_workspace(task, get_settings().workspace_dir)
    return ensure_inside_workspace(voice_output_directory(workspace, task.id, task.output_filename), workspace)


def _target(connection):
    return [connection.ssh_host, connection.ssh_user, connection.ssh_port, connection.remote_port]


def _forward(config):
    return config.get("narration_forward", config.get("local_port", 0))


def _open_connection(session, port, config):
    if "comfy_target" in config:
        connection = session.get(ShotImageConnection, port, populate_existing=True)
        if not connection or _target(connection) != config["comfy_target"]:
            raise comfyui.ConnectionError("配音任务的 ComfyUI 连接已变化，请恢复原配置")
        if "narration_forward" in config:
            if session.get(CloudGPUInstance, port):
                raise comfyui.ConnectionError("配音任务的独立服务绑定已变化，请恢复原配置")
            return cloud_tts.open_connection(session, port, config["narration_forward"])
        return shot_image_queue.open_connection(session, port)

    # Existing batches may already have been submitted to a dedicated endpoint.
    instance = session.get(CloudGPUInstance, port)
    if not instance or (instance.gpu_uuid, instance.instance_id, instance.narration_local_port, instance.narration_remote_port) != (
            config["gpu_uuid"], config["instance_id"], config["local_port"], config["remote_port"]):
        raise comfyui.ConnectionError("任务的云 GPU 绑定已变化，请恢复原配置")
    return cloud_tts.open_connection(session, port, config["local_port"])


def snapshot(session: Session, task: VoiceGenerationTask, plan: VideoPlan, profile, port: int) -> str:
    from app.services.narration.voice_generation_queue import plan_segments

    connection = session.get(ShotImageConnection, port)
    if not connection:
        raise ValueError("请先在云 GPU 平台设置默认 ComfyUI 连接")
    config = voice_profile_service.load_profile_config(profile)
    language = voice_profile_service.profile_language(config)
    model = cloud_tts.ENGINES.get((str(config.get("tts_engine")), language))
    if not model:
        raise ValueError("请选择云端已部署的音色组合（英文使用 Qwen3-TTS）")
    reference_text = str(config.get("reference_audio_text") or "").strip()
    if model == "CosyVoice2" and not reference_text:
        raise ValueError("CosyVoice2 需要音色参考原稿")
    segments = plan_segments(session, plan.id)
    if not segments or any(not s.text.strip() for s in segments):
        raise ValueError("云端配音需要非空的逐字稿分段")
    source = Path(profile.reference_audio_path)
    extension = source.suffix.lower()
    if extension not in voice_profile_service.SUPPORTED_AUDIO_EXTENSIONS:
        raise ValueError("参考音频格式不受支持")
    with source.open("rb") as stream:
        data = stream.read(cloud_tts.MAX_REFERENCE_BYTES + 1)
    if not data or len(data) > cloud_tts.MAX_REFERENCE_BYTES:
        raise ValueError("参考音频不能为空且不能超过 32 MB")
    output = directory(task)
    output.mkdir(parents=True, exist_ok=True)
    ref = output / f"cloud-reference{extension}"
    with atomic_output_path(ref) as staging:
        staging.write_bytes(data)
    return json.dumps({"port": port, "comfy_target": _target(connection),
                       "engine": model, "language": language, "reference_text": reference_text,
                       "speed": (voice_profile_service.profile_qwen_speed(config) if model == "Qwen3-TTS"
                                 else voice_profile_service.profile_cosyvoice_speed(config)),
                       "reference_extension": extension,
                       "reference_sha256": sha256_file(ref)}, ensure_ascii=False)


def _wav_path(task, index):
    return directory(task) / "segments" / f"{Path(task.output_filename).stem}_{index:04d}.wav"


def _checkpoint(task, index):
    return directory(task) / "logs" / "cloud-segments" / f"{index}.json"


def _entry(task, segment, *, verify=True):
    try:
        entry = json.loads(_checkpoint(task, segment.position).read_text(encoding="utf-8"))
        wav = _wav_path(task, segment.position)
        if not wav.is_file() or entry["text"] != segment.text or (verify and entry["sha256"] != sha256_file(wav)):
            return None
        return entry
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _segments(session, task):
    return list(session.exec(select(VideoTranscriptSegment).where(VideoTranscriptSegment.plan_id == task.plan_id)
                             .order_by(VideoTranscriptSegment.position)))


def _complete_subtitles(task, entries, output_path):
    try:
        pauses = tts_service.load_segment_pauses(Path(output_path).parent, len(entries))
        content = forced_subtitles.srt_from_spoken_segments([
            (entry["text"], [SimpleNamespace(**row) for row in entry["alignment"]], entry["duration"])
            for entry in entries
        ], pauses=pauses)
        path = Path(output_path).with_name(f"{Path(task.output_filename).stem}.spoken.srt")
        write_text_atomic(path, content)
    except (OSError, ValueError) as exc:
        return "failed", str(exc)
    return "ready", None


def _finalize(task, entries, kind):
    result = None
    if kind == "tts":
        rows = []
        for index, entry in enumerate(entries, start=1):
            path = _wav_path(task, index)
            rows.append({"index": index, "text": entry["text"], "filename": path.name,
                         "output_path": str(path), "duration": entry["duration"]})
        result = tts_service.merge_segment_outputs(directory(task), task.output_filename, rows, f"voice-generation-{task.id}")
    subtitle = _complete_subtitles(task, entries, result["output_path"] if result else task.output_path)
    return result, subtitle


def _enabled(task, kind: str) -> bool:
    return (task.status in ("queued", "running") if kind == "tts"
            else task.status == "completed" and task.subtitle_status == "cloud_queued")


def _batch_limit(default=20):
    try:
        return max(1, min(20, int(os.getenv("NARRATION_SUBMIT_BATCH", str(default)))))
    except ValueError:
        logger.warning("Invalid NARRATION_SUBMIT_BATCH, using %s", default)
        return default


def _bind_narration(session, task):
    config = json.loads(task.cloud_config_json)
    if "comfy_target" not in config or "narration_forward" in config:
        return
    port = config["port"]
    instance = session.get(CloudGPUInstance, port)
    if not instance:
        return
    connection = session.get(ShotImageConnection, port)
    if not connection or _target(connection) != config["comfy_target"]:
        raise ValueError("配音任务的 ComfyUI 连接已变化，请恢复原配置")
    # Use the existing dedicated dispatch and reconciliation path.
    config.pop("comfy_target")
    config.update(gpu_uuid=instance.gpu_uuid, instance_id=instance.instance_id,
                  local_port=instance.narration_local_port, remote_port=instance.narration_remote_port)
    task.cloud_config_json = json.dumps(config, ensure_ascii=False)


def _schedule(session: Session, task: VoiceGenerationTask) -> None:
    config = json.loads(task.cloud_config_json)
    segments = _segments(session, task)
    kind = "alignment" if task.status == "completed" else "tts"
    long_batch = kind == "alignment" or config["engine"] == "Qwen3-TTS"
    entries = [_entry(task, segment, verify=False) for segment in segments]
    pending = [(segment, entry) for segment, entry in zip(segments, entries)
               if entry is None or (kind == "alignment" and not entry["alignment"])]
    if not pending:
        entries = [_entry(task, segment) for segment in segments]
        pending = [(segment, entry) for segment, entry in zip(segments, entries) if entry is None]
    batch = None
    if pending:
        rows, count = [], 0
        for segment, entry in pending:
            if kind == "alignment" and entry is None:
                raise ValueError("有分段 WAV 已移动或损坏，无法单独重试字幕")
            length = character_count(segment.text)
            if len(rows) == 20 or (not long_batch and (len(rows) == 4 or (rows and count + length > 2400))):
                break
            rows.append({"index": segment.position, "text": segment.text})
            count += length
        if not rows:
            raise ValueError("没有可生成的云端分段")
        batch = CloudVoiceBatch(id=uuid4().hex, task_id=task.id, port=config["port"], kind=kind,
                                items_json=json.dumps(rows, ensure_ascii=False))
    else:
        path = directory(task)
        path.mkdir(parents=True, exist_ok=True)
        plan = session.get(VideoPlan, task.plan_id)
        write_text_atomic(path / f"{Path(task.output_filename).stem}.txt", plan.original_transcript)
        result, subtitle = _finalize(task, entries, kind)
    cloud_gpu.lock_database(session)
    current = session.get(VoiceGenerationTask, task.id, populate_existing=True)
    if current is None or not _enabled(current, kind):
        session.rollback()
        return
    if batch:
        if session.exec(select(CloudVoiceBatch.id).where(
            CloudVoiceBatch.task_id == current.id, CloudVoiceBatch.status.in_(ACTIVE),
        ).limit(1)).first() is not None:
            session.rollback()
            return
        _bind_narration(session, current)
        session.add(batch)
    else:
        if result:
            current.output_path, current.duration = result["output_path"], result["duration"]
            current.status, current.finished_at, current.error_message = "completed", utc_now_iso(), None
        current.subtitle_status, current.subtitle_error = subtitle
    current.updated_at = utc_now_iso()
    ready_task_id = (
        current.id
        if not batch and current.status == "completed" and current.subtitle_status == "ready"
        else None
    )
    session.commit()
    if ready_task_id:
        from app.services import storyboard_task_service

        storyboard_task_service.maybe_enqueue_stage1_for_voice(ready_task_id)


def _upload(http, path: Path, filename: str) -> str:
    with path.open("rb") as stream:
        response = http.post("/upload/image", files={"image": (filename, stream)},
                             data={"type": "input", "overwrite": "true"}, timeout=45)
    response.raise_for_status()
    result = response.json()
    if (result.get("name"), result.get("subfolder"), result.get("type")) != (filename, "", "input"):
        raise comfyui.ComfyError("云端未确认上传文件")
    return filename


CLAIM_SECONDS = 240


@dataclass
class _BatchClaim:
    batch_id: str
    deadline: float
    status: str = "queued"

    def lock(self, session):
        # Compare the original claim, not the ORM object refreshed after a commit.
        cloud_gpu.lock_database(session)
        with session.no_autoflush:
            owned = session.exec(select(CloudVoiceBatch.id).where(
                CloudVoiceBatch.id == self.batch_id, CloudVoiceBatch.status == self.status,
                CloudVoiceBatch.next_check == self.deadline,
            )).first()
        if not owned:
            session.rollback()
            return False
        return True

    def renew(self, session, batch):
        now = time.time()
        if now + CLAIM_SECONDS / 2 < self.deadline:
            return True
        if not self.lock(session):
            return False
        self.deadline = batch.next_check = now + CLAIM_SECONDS
        session.commit()
        return True


def _forward_port(session, port):
    reserved = set(session.exec(select(ShotImageConnection.port)))
    reserved.update(session.exec(select(CloudGPUInstance.narration_local_port)))
    reserved.update(session.exec(select(CloudTTSTest.local_port).where(CloudTTSTest.connection_port != port)))
    previous = None
    for raw in session.exec(select(VoiceGenerationTask.cloud_config_json).where(
        VoiceGenerationTask.cloud_config_json.contains("narration_forward")
    )):
        try:
            config = json.loads(raw)
            local = config["narration_forward"]
            if type(local) is not int or not 1024 <= local <= 65535:
                continue
            if config["port"] == port:
                previous = local
            else:
                reserved.add(local)
        except (ValueError, TypeError, KeyError):
            continue
    if previous and previous not in reserved:
        return previous
    for local in range(18191, 65536):
        if local not in reserved:
            return local
    raise ValueError("没有可用的配音转发端口")


def _tail_partner(session, task, config, slots, *, mixed, speed_supported):
    """Only borrow from the next waiting task on this endpoint."""
    def skip(reason):
        logger.info("Qwen tail task=%s slots=%s skipped: %s", task.id, slots, reason)

    if not slots:
        return None
    waiting = session.exec(select(VoiceGenerationTask).where(
        VoiceGenerationTask.status == "queued", VoiceGenerationTask.id != task.id,
        VoiceGenerationTask.cloud_config_json != "",
    ).order_by(VoiceGenerationTask.queue_sequence, VoiceGenerationTask.id))
    for other in waiting:
        try:
            peer = json.loads(other.cloud_config_json)
            if peer["port"] != config["port"]:
                continue
            if any(peer.get(k) != config.get(k) for k in (
                "engine", "language", "comfy_target", "gpu_uuid", "instance_id", "local_port", "remote_port",
            )) or peer.get("narration_forward", config.get("narration_forward")) != config.get("narration_forward"):
                return skip("endpoint or language mismatch")
            same_voice = all(peer[k] == config[k] for k in ("reference_sha256", "reference_text", "speed"))
            if not same_voice and not mixed:
                return skip("different voice settings require mixed_qwen")
            if not speed_supported and peer["speed"] != 1:
                return skip("unsupported speed")
            if session.exec(select(CloudVoiceBatch.id).where(
                CloudVoiceBatch.task_id == other.id, CloudVoiceBatch.status.in_(ACTIVE),
            )).first():
                return skip("peer already has an active batch")
            ref = directory(other) / f"cloud-reference{peer['reference_extension']}"
            if sha256_file(ref) != peer["reference_sha256"]:
                return skip("reference changed")
            rows = []
            for segment in _segments(session, other):
                if not _entry(other, segment, verify=False):
                    rows.append({"index": segment.position, "text": segment.text})
                    if len(rows) == slots:
                        break
            if rows:
                return other.id, other.cloud_config_json, rows, None if same_voice else ref
        except (OSError, ValueError, TypeError, KeyError):
            return skip("invalid peer snapshot or reference")
        return skip("no pending segments")
    return skip("no waiting task on this port")


def _shared(batch):
    return json.loads(batch.items_json)[0].get("shared") if getattr(batch, "items_json", "") else None


def _job_key(batch):
    return (_shared(batch) or {}).get("key", batch.id)


def _start(task):
    if task.status == "queued":
        task.status = "running"
        task.started_at = task.updated_at = utc_now_iso()
        task.attempt_count += 1


def _submit(session, http, task, batch, config, claim):
    try:
        ready = cloud_tts.readiness(http)
    except httpx.HTTPStatusError as exc:
        if (exc.response.status_code != 404 or exc.request.url.path != "/tubeaifolw/narration/readiness"):
            raise
        target = config.get("comfy_target")
        if (not target or not target[0] or target[-1] == cloud_tts.REMOTE_PORT
                or "narration_forward" in config or session.get(CloudGPUInstance, batch.port)):
            raise comfyui.ComfyError("当前 ComfyUI 缺少配音接口，请检查配音节点及端口") from exc
        # Only switch before upload/submission. Persist the endpoint for all
        # subsequent polls, reconciliation, downloads and alignment batches.
        dedicated = {**config, "narration_forward": _forward_port(session, batch.port)}
        with _open_connection(session, batch.port, dedicated) as narration:
            try:
                capabilities = cloud_tts.readiness(narration)
            except httpx.HTTPError as error:
                raise comfyui.ConnectionError("默认服务缺少配音接口，等待远端 8191 配音服务就绪") from error
            if not capabilities["batch"] or not capabilities["cuda_visible"]:
                raise comfyui.ComfyError("远端 8191 需要启用批量配音和 CUDA")
            cloud_gpu.require_empty_queue(http)
            cloud_gpu.require_empty_queue(narration)
            # The admission gate releases the old endpoint on the next pass.
        task.cloud_config_json = json.dumps(dedicated, ensure_ascii=False)
        batch.error = ""
        return
    if not ready["batch"] or not ready["cuda_visible"]:
        raise comfyui.ComfyError("云端需要支持批量配音的托管节点，请更新部署")
    rows = json.loads(batch.items_json)
    # Negotiate before uploading. Persist the exact submitted subset for reconciliation.
    qwen = batch.kind == "tts" and config["engine"] == "Qwen3-TTS"
    can_share = qwen and ready.get("long_batch")
    mixed = can_share and ready.get("mixed_qwen")
    limit = _batch_limit(20 if mixed or ready.get("dedicated_gpu") else 4)
    rows = rows[:limit]
    partner = None
    sibling = None
    if not ready.get("long_batch"):
        count = 0
        for index, row in enumerate(rows):
            count += character_count(row["text"])
            if index == 4 or (index > 0 and count > 2400):
                rows = rows[:index]
                break
    if not rows:
        raise ValueError("没有可提交的云端分段")
    slots = min(limit - len(rows), -len(rows) % 4)
    if can_share and slots:
        partner = _tail_partner(session, task, config, slots, mixed=mixed,
                                speed_supported=ready.get("qwen_speed"))
    elif qwen and len(rows) % 4:
        logger.info("Qwen tail task=%s skipped: %s", task.id,
                    "batch limit" if can_share else "long_batch unavailable")
    # Leave only an incomplete group for a later dispatch if a peer may arrive.
    if mixed and not partner and not ready.get("dedicated_gpu") and len(rows) > 4 and len(rows) % 4:
        rows = rows[:len(rows) // 4 * 4]
    negotiated = json.dumps(rows, ensure_ascii=False)
    for row in rows:
        row["spoken"] = forced_subtitles.spoken_alignment_text(row["text"])
    inputs = {"job_key": batch.id, "engine": "alignment", "language": forced_subtitles.LANGUAGES[config["language"]]}
    workflow = {"2": {"class_type": "TubeAiFolwNarrationBatch", "inputs": inputs}}
    if batch.kind == "tts":
        cloud_tts.check_speed(ready, config["engine"], config["speed"])
        if not ready["engines"].get(config["engine"]):
            raise comfyui.ComfyError("云端缺少所选配音引擎")
        ref = directory(task) / f"cloud-reference{config['reference_extension']}"
        if sha256_file(ref) != config["reference_sha256"]:
            raise ValueError("任务的参考音频快照已变化")
        if not claim.renew(session, batch):
            return False
        filename = _upload(http, ref, f"tubeaifolw-batch-{task.id}{ref.suffix}")
        workflow["1"] = {"class_type": "LoadAudio", "inputs": {"audio": filename}}
        inputs.update(engine=config["engine"], reference_audio=["1", 0],
                      reference_text=config["reference_text"], speed=config["speed"])
    else:
        if not ready["alignment"]:
            raise comfyui.ComfyError("云端缺少强制对齐环境")
        for row in rows:
            if not claim.renew(session, batch):
                return False
            index = row["index"]
            row["filename"] = _upload(http, _wav_path(task, index), f"tubeaifolw-batch-{batch.id}-{index}.wav")
    if partner:
        peer_id, snapshot, extra, ref = partner
        peer = json.loads(snapshot)
        if ref is not None:
            cloud_tts.check_speed(ready, peer["engine"], peer["speed"])
            if not claim.renew(session, batch):
                return False
            filename = _upload(http, ref, f"tubeaifolw-batch-{peer_id}{ref.suffix}")
            workflow["3"] = {"class_type": "LoadAudio", "inputs": {"audio": filename}}
            inputs.update(second_audio=["3", 0], second_text=peer["reference_text"], second_speed=peer["speed"])
        logger.info("Qwen shared request task=%s peer=%s segments=%s+%s", task.id, peer_id, len(rows), len(extra))
        # Wire indices are local to this prompt. Each task keeps its original positions.
        shared = {"key": batch.id, "total": len(rows) + len(extra)}
        primary = json.loads(negotiated)
        primary[0]["shared"] = dict(shared, offset=0)
        negotiated = json.dumps(primary, ensure_ascii=False)
        secondary = [dict(row, spoken=forced_subtitles.spoken_alignment_text(row["text"]))
                     for row in extra]
        if ref is not None:
            for row in secondary:
                row["second"] = True
        extra[0]["shared"] = dict(shared, offset=len(rows))
        rows = [dict(row, index=i) for i, row in enumerate(rows + secondary, 1)]
    inputs["manifest"] = json.dumps(rows, ensure_ascii=False)
    cloud_gpu.verify_submission_queue(session, batch.port, "narration", http)
    if not claim.lock(session):
        return False
    current = session.get(VoiceGenerationTask, task.id, populate_existing=True)
    if (current is None or not _enabled(current, batch.kind)
            or not cloud_gpu.can_submit_locked(session, batch.port, "narration", forward=_forward(config))):
        session.rollback()
        return
    if current.id not in _queue_heads(session):
        session.rollback()
        return  # Release our preparation lease through the normal retry path.
    if partner:
        other = session.get(VoiceGenerationTask, peer_id, populate_existing=True)
        if (not other or other.status != "queued" or other.cloud_config_json != snapshot
                or session.exec(select(CloudVoiceBatch.id).where(
                    CloudVoiceBatch.task_id == peer_id, CloudVoiceBatch.status.in_(ACTIVE))).first()):
            session.rollback()
            return
        if "narration_forward" in config:
            peer["narration_forward"] = config["narration_forward"]
            other.cloud_config_json = json.dumps(peer, ensure_ascii=False)
        sibling = CloudVoiceBatch(id=uuid4().hex, task_id=peer_id, port=batch.port, kind="tts",
                                  items_json=json.dumps(extra, ensure_ascii=False), status="submitting",
                                  next_check=time.time() + 120)
        session.add(sibling)
        _start(other)
    _start(current)
    batch.items_json = negotiated
    batch.preparing = False
    claim.status = batch.status = "submitting"
    claim.deadline = batch.next_check = time.time() + 120
    session.commit()
    try:
        batch.prompt_id = comfyui.submit(http, workflow, batch.id)
    except comfyui.SubmissionUnknown:
        if sibling:
            sibling.status, sibling.next_check = "submission_unknown", time.time()
        raise
    except (comfyui.SubmissionNotSent, comfyui.ComfyError):
        if sibling:
            sibling.status = "failed"
            batch.items_json = json.dumps([{"index": r["index"], "text": r["text"]} for r in primary])
        raise
    if sibling:
        sibling.prompt_id, sibling.status, sibling.next_check = batch.prompt_id, "remote", time.time() + 2
    batch.status, batch.error = "remote", ""


_samples: dict[str, tuple[float, dict]] = {}
# Skip repeated early downloads only. Final outputs always undergo fresh validation.
_overlong_previews: dict[tuple[str, int], str] = {}


def live_progress(batch_id):
    timestamp, data = _samples.get(batch_id, (0, {}))
    return data if time.monotonic() - timestamp < 10 else {}


def _sample_progress(http, batch):
    try:
        response = http.get(f"/tubeaifolw/narration/progress/{_job_key(batch)}", timeout=2)
        if response.status_code != 200:
            return
        data = response.json()
        if not isinstance(data, dict):
            return
        sample = {key: data[key] for key, limit in (("size", 20), ("completed", 20), ("gpu", 100))
                  if type(data.get(key)) is int and 0 <= data[key] <= limit}
        shared = _shared(batch)
        if shared:
            sample["shared_total"] = shared["total"]
            sample["shared_size"] = sample.get("size", 0)
            start = shared["offset"] + 1
            ids = set(range(start, start + len(json.loads(batch.items_json))))
            for key, field in (("completed", "finished_ids"), ("size", "active_ids")):
                if isinstance(data.get(field), list):
                    sample[key] = len(ids.intersection(data[field]))
                else:
                    # Older nodes report aggregate counts only.
                    sample.pop(key, None)
        if "completed" in sample or "shared_total" in sample:
            if len(_samples) >= 128:
                _samples.pop(next(iter(_samples)), None)
            _samples[batch.id] = (time.monotonic(), sample)
        audio = data.get("audio")
        if isinstance(audio, dict):
            rows = json.loads(batch.items_json)
            ready = {}
            for i, row in enumerate(rows):
                remote = str(shared["offset"] + i + 1 if shared else row["index"])
                if remote in audio:
                    ready[row["index"]] = {"audio": audio[remote]}
            return ready
    except (httpx.HTTPError, ValueError, AttributeError, TypeError):
        pass  # Older servers may not support live progress.


def _pause_remote(session, http, batch):
    if _shared(batch):
        peers = session.exec(select(CloudVoiceBatch).where(
            CloudVoiceBatch.port == batch.port, CloudVoiceBatch.id != batch.id,
            CloudVoiceBatch.status.in_(ACTIVE),
        ))
        if any(_job_key(peer) == _job_key(batch) and
               session.get(VoiceGenerationTask, peer.task_id).status != "paused" for peer in peers):
            return
    state = comfyui.prompt_queue_state(http, batch.prompt_id)
    if not state:
        return
    try:
        if state == "pending":
            comfyui.cancel_prompt(http, batch.prompt_id)
        else:
            comfyui.request_running_prompt_cancel(http, batch.prompt_id)
            # Older nodes block inside subprocess.run even after ComfyUI accepts cancellation.
            if comfyui.prompt_queue_state(http, batch.prompt_id) == "running":
                ssh_tunnel.tunnels.stop_narration_runner(http.base_url.port, _job_key(batch))
    except (httpx.HTTPError, ValueError, ssh_tunnel.TunnelError):
        logger.warning("Cloud pause not confirmed for batch %s", batch.id)
    # Only history/queue reconciliation can release the port or archive partial results.


def _receive(http, batch):
    data = comfyui.completed_outputs(http, batch.prompt_id)
    if data is None:
        if comfyui.prompt_queue_state(http, batch.prompt_id):
            batch.missing_since = 0
            if batch.kind == "tts":
                return _sample_progress(http, batch)
        elif not batch.missing_since:
            batch.missing_since = time.time()
        elif time.time() - batch.missing_since > 60:
            raise comfyui.ComfyError("云端持续找不到原批次，请确认实例后重试缺失分段")
        return
    output = data.get("2", {})
    if batch.kind == "tts" and not str((output.get("device") or [""])[0]).startswith("cuda:"):
        raise ValueError("云端未确认批次使用 GPU")
    rows = json.loads(output["segments"][0])
    local = json.loads(batch.items_json)
    shared = local[0].get("shared")
    expected = set(range(1, shared["total"] + 1)) if shared else {row["index"] for row in local}
    if not isinstance(rows, list) or len(rows) != len(expected) or {row["index"] for row in rows} != expected:
        raise ValueError("云端结果和批次分段不一致")
    if shared:
        by_index = {row["index"]: row for row in rows}
        rows = [dict(by_index[i], index=item["index"])
                for i, item in enumerate(local, shared["offset"] + 1)]
    batch.results_json = json.dumps(rows, ensure_ascii=False)
    batch.status = "downloading"


def _poll_remote(session, http, task, batch, owner):
    partial = _receive(http, batch)
    if partial and task.status == "running":
        try:
            _archive(session, http, task, batch, owner, partial=partial)
        except (httpx.HTTPError, comfyui.ComfyError, OSError, ValueError):
            # Early download is optional. Reconcile again against final outputs.
            session.rollback()


def _safe_alignment(items):
    if not isinstance(items, list) or not items or not all(
        isinstance(row, dict) and isinstance(row.get("text"), str)
        and all(type(row.get(key)) in (int, float) and math.isfinite(row[key]) for key in ("start_time", "end_time"))
        and 0 <= row["start_time"] <= row["end_time"] for row in items
    ):
        return []
    return items


class _ClaimLost(Exception):
    pass


def _archive(session, http, task, batch, owner, *, partial=None):
    items = partial if partial is not None else {row["index"]: row for row in json.loads(batch.results_json)}
    missing = []
    invalid = {}
    for input_row in json.loads(batch.items_json):
        if not owner.renew(session, batch):
            raise _ClaimLost
        index = input_row["index"]
        if partial is not None and index not in items:
            continue
        row = items[index]
        segment = session.get(VideoTranscriptSegment, (task.plan_id, index))
        if not segment or segment.text != input_row["text"]:
            raise ValueError("批次分段与任务快照不一致")
        entry = _entry(task, segment) if partial is None else _entry(task, segment, verify=False)
        if partial is not None and entry is not None:
            continue
        audio = row.get("audio")
        alignment = _safe_alignment(row.get("alignment"))
        if batch.kind == "tts" and entry is None and audio:
            if (not isinstance(audio, dict) or audio.get("type") != "output"
                    or audio.get("subfolder") != "TubeAiFolwNarration"
                    or not re.fullmatch(r"[a-f0-9]{32}\.wav", str(audio.get("filename", "")))):
                invalid[index] = "云端 WAV 文件信息无效"
                missing.append(index)
                continue
            preview_key = (batch.id, index) if partial is not None else None
            if preview_key and _overlong_previews.get(preview_key) == audio["filename"]:
                continue
            path = _wav_path(task, index)
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                with atomic_output_path(path) as temporary:
                    duration = cloud_tts.download_wav(http, audio, temporary)
                    if duration > forced_subtitles.MAX_AUDIO_SECONDS:
                        if preview_key:
                            if len(_overlong_previews) >= 256:
                                _overlong_previews.pop(next(iter(_overlong_previews)))
                            _overlong_previews[preview_key] = audio["filename"]
                            logger.warning("Cloud TTS batch=%s segment=%s duration=%.1fs exceeds limit, "
                                           "will recheck final output", batch.id, index, duration)
                        raise cloud_tts.InvalidWav("音频超过 5 分钟")
                    entry = {"text": segment.text, "duration": duration, "sha256": sha256_file(temporary), "alignment": []}
                    # Publish only while holding the write lock, never during network I/O.
                    if not owner.lock(session):
                        raise _ClaimLost
            except (cloud_tts.InvalidWav, wave.Error, EOFError) as exc:
                invalid[index] = str(exc) if isinstance(exc, cloud_tts.InvalidWav) else "WAV 文件损坏"
                missing.append(index)
                continue
        elif entry is not None and not owner.lock(session):
            raise _ClaimLost
        if entry is None:
            missing.append(index)
            continue
        if alignment:
            try:
                forced_subtitles.srt_from_spoken_alignment(segment.text,
                    [SimpleNamespace(**item) for item in alignment], entry["duration"])
                entry["alignment"] = alignment
            except ValueError:
                pass
        if batch.kind == "alignment" and not entry["alignment"]:
            missing.append(index)
        write_json(_checkpoint(task, index), entry)
        segment.audio_path, segment.audio_duration = str(_wav_path(task, index)), entry["duration"]
        session.commit()
    if partial is not None:
        return
    if missing:
        reasons = {"timeout": "推理超时", "oom": "显存不足", "process": "推理进程异常",
                   "inference": "分段推理失败"}
        details = []
        for index in missing:
            reason = invalid.get(index) or reasons.get(str(items[index].get("failure")))
            details.append(f"第 {index} 段" + (f"（{reason}）" if reason else ""))
        raise ValueError(f"云端未完成{'、'.join(details)}，可重试缺失分段")
    batch.status = "done"


def _fail(session, task, kind, error):
    session.refresh(task)
    if _enabled(task, kind):
        if kind == "tts":
            task.status, task.error_message, task.finished_at = "failed", str(error), utc_now_iso()
        else:
            task.subtitle_status, task.subtitle_error = "failed", str(error)
        task.updated_at = utc_now_iso()


def reconcile_missing_submission(session: Session, task: VoiceGenerationTask) -> None:
    batch = session.exec(select(CloudVoiceBatch).where(
        CloudVoiceBatch.task_id == task.id, CloudVoiceBatch.status == "submission_unknown",
    ).limit(1)).first()
    if (batch is None or not batch.missing_since or time.time() - batch.missing_since < 60
            or batch.next_check > time.time() + 15):
        raise ValueError("等待云端查询连续确认缺失后再核对")
    batch_id = batch.id
    claim = session.exec(update(CloudVoiceBatch).where(
        CloudVoiceBatch.id == batch_id, CloudVoiceBatch.status == "submission_unknown",
        CloudVoiceBatch.next_check == batch.next_check,
    ).values(next_check=time.time() + 120))
    session.commit()
    if not claim.rowcount:
        raise ValueError("云端批次正在核对，请稍后重试")
    config = json.loads(task.cloud_config_json)
    try:
        with _open_connection(session, batch.port, config) as http:
            prompt = cloud_tts._find_prompt(http, _job_key(batch))
            if not prompt:
                cloud_gpu.require_empty_queue(http)
    except (httpx.HTTPError, ValueError, comfyui.ComfyError, ssh_tunnel.TunnelError, cloud_gpu.InstanceBusy):
        batch.next_check = time.time() + 5
        session.commit()
        raise
    cloud_gpu.lock_database(session)
    session.refresh(batch)
    if batch.status != "submission_unknown":
        session.rollback()
        return
    if prompt:
        batch.prompt_id, batch.status, batch.error, batch.next_check = prompt, "remote", "", 0
    else:
        batch.status, batch.error = "failed", "云端队列和最近记录中没有原批次，可继续生成缺失分段"
        _fail(session, task, batch.kind, batch.error)
    session.commit()


def _queue_heads(session: Session, *, exclude_stopped=False) -> set[str]:
    # A connection port stays stable across the switch to the narration tunnel.
    # Even paused tasks retain the port until their remote work is reconciled.
    task, batch = VoiceGenerationTask, CloudVoiceBatch
    rows = session.exec(select(task.id, task.cloud_config_json, batch.status).outerjoin(
        batch, (batch.task_id == task.id) & batch.status.in_(ACTIVE),
    ).where(task.cloud_config_json != "", (
        task.status.in_(("queued", "running"))
        | ((task.status == "completed") & (task.subtitle_status == "cloud_queued"))
        | (batch.status != "queued")
    )).order_by((batch.status.in_(ACTIVE[1:])).is_(True).desc(),
                (task.status == "running").desc(), task.queue_sequence, task.id))
    stopped = set(session.exec(select(CloudGPUInstance.visual_port).where(
        CloudGPUInstance.power_state != "",
    ))) if exclude_stopped else set()
    heads = {}
    for task_id, raw, _ in rows:
        try:
            port = json.loads(raw)["port"]
            if type(port) is not int or not 1024 <= port <= 65535:
                raise ValueError
        except (ValueError, TypeError, KeyError):
            continue
        if port not in stopped:
            heads.setdefault(port, task_id)
    return set(heads.values())


def process_next(session: Session) -> bool:
    heads = _queue_heads(session)
    now = time.time()
    batch = session.exec(select(CloudVoiceBatch).join(VoiceGenerationTask).where(
        CloudVoiceBatch.status.in_(ACTIVE), CloudVoiceBatch.next_check <= now,
        (CloudVoiceBatch.status != "queued") | CloudVoiceBatch.task_id.in_(heads),
    ).order_by(CloudVoiceBatch.next_check, CloudVoiceBatch.id)).first()
    if batch is None:
        active_batch = select(CloudVoiceBatch.id).where(
            CloudVoiceBatch.task_id == VoiceGenerationTask.id, CloudVoiceBatch.status.in_(ACTIVE),
        ).exists()
        task = session.exec(select(VoiceGenerationTask).where(VoiceGenerationTask.id.in_(heads),
                            ~active_batch).order_by(VoiceGenerationTask.queue_sequence)).first()
        if task is None:
            return False
        task_id = task.id
        kind = "alignment" if task.status == "completed" else "tts"
        try:
            _schedule(session, task)
        except IntegrityError:
            session.rollback()
            cloud_gpu.lock_database(session)
            current = session.get(VoiceGenerationTask, task_id, populate_existing=True)
            # Another scheduler may have won the unique active-batch constraint.
            if current and not session.exec(select(CloudVoiceBatch.id).where(
                CloudVoiceBatch.task_id == task_id, CloudVoiceBatch.status.in_(ACTIVE),
            )).first():
                _fail(session, current, kind, "云端批次创建失败：数据库约束冲突，请检查原 ComfyUI 连接后重试")
            session.commit()
        except (OSError, RuntimeError, ValueError) as exc:
            session.rollback()
            _fail(session, task, "alignment" if task.status == "completed" else "tts", exc)
            session.commit()
        return True
    task = session.get(VoiceGenerationTask, batch.task_id)
    phase = batch.status
    # Remote polls can publish completed segments before the whole batch finishes.
    owner = _BatchClaim(batch.id, now + CLAIM_SECONDS, phase) if phase in ("queued", "remote", "downloading") else None
    claim = session.exec(update(CloudVoiceBatch).where(
        CloudVoiceBatch.id == batch.id, CloudVoiceBatch.status == phase, CloudVoiceBatch.next_check == batch.next_check,
    ).values(next_check=now + CLAIM_SECONDS, preparing=phase == "queued"))
    session.commit()
    if not claim.rowcount:
        return True
    if phase == "submitting":
        batch.status = "submission_unknown"
        batch.next_check = now
        session.commit()
        return True
    try:
        try:
            config = json.loads(task.cloud_config_json)
            if config["port"] != batch.port:
                raise ValueError
        except (ValueError, TypeError, KeyError):
            batch.error = "云配音配置异常，请恢复原连接配置后核对。"
            batch.preparing = False
            batch.next_check = time.time() + 60
            session.commit()
            return True
        if phase != "queued" or (
            cloud_gpu.phase_allowed(session, "narration")
            and cloud_gpu.prepare_dispatch(session, batch.port, "narration", forward=_forward(config))
        ):
            with _open_connection(session, batch.port, config) as http:
                if phase == "queued":
                    if _submit(session, http, task, batch, config, owner) is False:
                        return True
                elif phase == "submission_unknown":
                    prompt = cloud_tts._find_prompt(http, _job_key(batch))
                    if prompt:
                        batch.prompt_id, batch.status, batch.error = prompt, "remote", ""
                    else:
                        batch.missing_since = batch.missing_since or time.time()
                        batch.error = "尚未核对到云端批次，暂缓重发"
                elif phase == "remote":
                    session.refresh(task)
                    if task.status == "paused" and batch.kind == "tts":
                        _pause_remote(session, http, batch)
                    try:
                        _poll_remote(session, http, task, batch, owner)
                    except _ClaimLost:
                        return True
                else:
                    try:
                        _archive(session, http, task, batch, owner)
                    except _ClaimLost:
                        return True
                    except Exception:
                        session.rollback()
                        raise
    except comfyui.SubmissionUnknown as exc:
        batch.status, batch.error = "submission_unknown", str(exc)
    except (cloud_gpu.InstanceBusy, comfyui.ConnectionError, comfyui.SubmissionNotSent, httpx.HTTPError, ssh_tunnel.TunnelError) as exc:
        batch.status, batch.error = phase, "等待云端连接恢复" if isinstance(exc, httpx.HTTPError) else str(exc)
    except (comfyui.ComfyError, OSError, ValueError, TypeError, KeyError, IndexError, wave.Error, EOFError) as exc:
        batch.status, batch.error = "failed", str(exc)
        if owner and not owner.lock(session):
            return True
        owner = None
        _fail(session, task, batch.kind, exc)
    if owner and not owner.lock(session):
        return True
    batch.preparing = False
    batch.next_check = time.time() + (cloud_gpu.RETRY_SECONDS if batch.status == "queued" or batch.error else 2)
    session.commit()
    return True


def recover_interrupted_batches(session: Session) -> None:
    for task in session.exec(select(VoiceGenerationTask).where(
        VoiceGenerationTask.cloud_config_json != "",
        VoiceGenerationTask.status.in_(("queued", "running")) | (VoiceGenerationTask.subtitle_status == "cloud_queued"),
    )):
        try:
            port = json.loads(task.cloud_config_json)["port"]
            if type(port) is not int or not 1024 <= port <= 65535:
                raise ValueError
        except (ValueError, TypeError, KeyError):
            _fail(session, task, "alignment" if task.status == "completed" else "tts", "云配音连接配置损坏，请检查原任务。")
    # Older workers counted waiting batches as started. Keep real submissions intact.
    heads = _queue_heads(session)
    for task in session.exec(select(VoiceGenerationTask).join(CloudVoiceBatch).where(
        VoiceGenerationTask.status == "running", CloudVoiceBatch.status == "queued",
        CloudVoiceBatch.kind == "tts", CloudVoiceBatch.prompt_id == "",
    )):
        if task.id in heads and session.exec(select(CloudVoiceBatch.id).where(
            CloudVoiceBatch.task_id == task.id, CloudVoiceBatch.status == "done",
        ).limit(1)).first():
            continue
        task.status = "queued"
        task.started_at = None
        task.attempt_count = max(0, task.attempt_count - 1)
        task.updated_at = utc_now_iso()
    session.exec(update(CloudVoiceBatch).where(CloudVoiceBatch.status == "submitting")
                 .values(status="submission_unknown", next_check=0))
    session.exec(update(CloudVoiceBatch).where(CloudVoiceBatch.status.in_(ACTIVE)).values(next_check=0, preparing=False))
    session.commit()


def start_worker():
    with Session(engine) as session:
        recover_interrupted_batches(session)
    stop = Event()

    def run():
        while not stop.is_set():
            try:
                with Session(engine) as session:
                    if process_next(session):
                        continue
            except Exception:
                logger.exception("Cloud voice worker failed")
            stop.wait(1)

    worker = Thread(target=run, name="cloud-voice-worker", daemon=True)
    worker.start()
    return stop, worker
