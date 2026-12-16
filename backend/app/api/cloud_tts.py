import json
import time
from pathlib import Path
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator
from sqlmodel import Session, select

from app.config import get_settings
from app.database import begin_immediate, get_session
from app.infrastructure.output_names import new_record_id
from app.integrations import comfyui, ssh_tunnel
from app.models.cloud_gpu import CloudGPUInstance
from app.models.cloud_tts import CloudTTSTest
from app.models.shot_image import ShotImageConnection
from app.services import cloud_gpu
from app.services.narration import cloud_tts, voice_profile_service as voices

router = APIRouter(prefix="/cloud-tts-tests", tags=["cloud-tts-tests"])


class Connection(BaseModel):
    connection_port: int = Field(ge=1024, le=65535)
    local_port: int = Field(default=18191, ge=1024, le=65535)


class CreateTest(Connection):
    request_id: UUID
    voice_id: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1, max_length=300)
    require_gpu: bool = True
    align: bool = False

    @field_validator("text", mode="before")
    @classmethod
    def strip_text(cls, value):
        return value.strip() if isinstance(value, str) else value


def _public(task: CloudTTSTest) -> dict:
    data = task.model_dump(exclude={"workspace", "reference_text", "reference_extension", "output_json",
                                    "alignment_json", "next_check", "preparing", "request_id"})
    data["alignment"] = json.loads(task.alignment_json) if task.alignment_json else []
    data["has_srt"] = task.align and task.status == "succeeded" and (
        cloud_tts.task_directory(task) / "output.srt"
    ).is_file()
    return data


@router.post("/check")
def check_connection(payload: Connection, session: Session = Depends(get_session)):
    try:
        with cloud_tts.open_connection(session, payload.connection_port, payload.local_port) as http:
            return {"success": True, "data": cloud_tts.readiness(http)}
    except (comfyui.ComfyError, ssh_tunnel.TunnelError) as exc:
        raise HTTPException(422, str(exc)) from exc
    except (httpx.HTTPError, ValueError, AttributeError, TypeError) as exc:
        raise HTTPException(502, "无法检测配音服务，请确认独立实例已启动且已部署测试节点。") from exc


@router.get("")
def list_tests(session: Session = Depends(get_session)):
    tasks = session.exec(select(CloudTTSTest).order_by(CloudTTSTest.created_at.desc()).limit(30))
    return {"success": True, "data": [_public(task) for task in tasks]}


@router.post("", status_code=202)
def create_test(payload: CreateTest, session: Session = Depends(get_session)):
    begin_immediate(session)
    existing = session.exec(select(CloudTTSTest).where(CloudTTSTest.request_id == payload.request_id.hex)).first()
    if existing:
        if any(getattr(existing, field) != value for field, value in payload.model_dump(exclude={"request_id"}).items()):
            raise HTTPException(409, "此请求 ID 已用于其他测试参数。")
        return {"success": True, "data": _public(existing)}

    connection = session.get(ShotImageConnection, payload.connection_port)
    if not connection or not connection.ssh_host or not connection.ssh_user:
        raise HTTPException(422, "请选择已保存的 SSH 连接。")
    instance = session.get(CloudGPUInstance, payload.connection_port)
    if instance and payload.local_port != instance.narration_local_port:
        raise HTTPException(422, "请使用该 GPU 实例已保存的配音转发端口。")
    if session.get(ShotImageConnection, payload.local_port):
        raise HTTPException(409, "本地转发端口与现有 ComfyUI 连接冲突。")
    profile = voices.get_profile(session, payload.voice_id)
    if profile is None:
        raise HTTPException(404, "找不到选定音色。")
    voice = voices.serialize_profile(profile)
    engine = cloud_tts.ENGINES.get((voice["tts_engine"], voice["language"]))
    if engine is None:
        raise HTTPException(422, "请选择云端已部署的音色组合（英文使用 Qwen3-TTS）。")
    reference_text = (voice["reference_audio_text"] or "").strip() if engine != "IndexTTS" else ""
    if engine == "CosyVoice2" and not reference_text:
        raise HTTPException(422, "CosyVoice2 音色需要参考原稿。")
    source = Path(profile.reference_audio_path)
    if source.suffix.lower() not in voices.SUPPORTED_AUDIO_EXTENSIONS:
        raise HTTPException(422, "参考音频格式不受支持。")
    try:
        with source.open("rb") as stream:
            reference = stream.read(cloud_tts.MAX_REFERENCE_BYTES + 1)
    except OSError as exc:
        raise HTTPException(422, "无法读取音色的参考音频。") from exc
    if not 0 < len(reference) <= cloud_tts.MAX_REFERENCE_BYTES:
        raise HTTPException(422, "参考音频不能为空且不能超过 32 MB。")
    now = time.time()
    task = CloudTTSTest(
        **payload.model_dump(exclude={"request_id"}), id=new_record_id(session, CloudTTSTest),
        request_id=payload.request_id.hex, voice_name=voice["name"], engine=engine, language=voice["language"],
        reference_text=reference_text, speed=voice["qwen_speed"] if engine == "Qwen3-TTS" else voice["cosyvoice_speed"],
        reference_extension=source.suffix.lower(),
        workspace=str(get_settings().workspace_dir.resolve()), created_at=now, updated_at=now,
    )
    directory = cloud_tts.task_directory(task)
    directory.mkdir(parents=True, exist_ok=False)
    snapshot = directory / f"reference{task.reference_extension}"
    try:
        snapshot.write_bytes(reference)
        session.add(task)
        session.commit()
    except Exception:
        snapshot.unlink(missing_ok=True)
        directory.rmdir()
        raise
    session.refresh(task)
    return {"success": True, "data": _public(task)}


@router.get("/{task_id}/audio")
def get_audio(task_id: str, download: bool = False, session: Session = Depends(get_session)):
    task = session.get(CloudTTSTest, task_id)
    if task is None or task.status != "succeeded":
        raise HTTPException(404, "测试音频尚未归档。")
    path = cloud_tts.task_directory(task) / "output.wav"
    if not path.is_file():
        raise HTTPException(404, "本地测试音频已移除。")
    return FileResponse(path, media_type="audio/wav", filename=f"cloud-tts-{task.id}.wav",
                        content_disposition_type="attachment" if download else "inline")


@router.get("/{task_id}/subtitle")
def get_subtitle(task_id: str, session: Session = Depends(get_session)):
    task = session.get(CloudTTSTest, task_id)
    if task is None or task.status != "succeeded" or not task.align:
        raise HTTPException(404, "测试字幕尚未归档。")
    path = cloud_tts.task_directory(task) / "output.srt"
    if not path.is_file():
        raise HTTPException(404, "没有可下载的测试字幕。")
    return FileResponse(path, media_type="application/x-subrip", filename=f"cloud-tts-{task.id}.srt")


@router.post("/{task_id}/resolve-unknown")
def resolve_unknown(task_id: str, session: Session = Depends(get_session)):
    task = session.get(CloudTTSTest, task_id)
    now = time.time()
    if (not task or task.status != "submission_unknown" or not task.missing_since
            or now - task.missing_since < 60 or task.next_check > now + 15):
        raise HTTPException(409, "请等待连续核对缺失满一分钟后再处理。")
    try:
        with cloud_tts.open_connection(session, task.connection_port, task.local_port) as http:
            prompt = cloud_tts.find_prompt(http, task.id)
            if not prompt:
                cloud_gpu.require_empty_queue(http)
    except (httpx.HTTPError, comfyui.ComfyError, ssh_tunnel.TunnelError, cloud_gpu.InstanceBusy, ValueError) as exc:
        raise HTTPException(409, "无法确认远端任务已结束。") from exc
    begin_immediate(session)
    session.refresh(task)
    if task.status != "submission_unknown" or task.next_check > time.time() + 15:
        raise HTTPException(409, "测试状态已变化，请刷新。")
    task.prompt_id = prompt or ""
    task.status = "remote" if prompt else "failed"
    task.error = "" if prompt else "已人工核对结束，未重新提交。"
    task.updated_at = time.time()
    task.next_check = task.missing_since = 0
    session.commit()
    session.refresh(task)
    return {"success": True, "data": _public(task)}
