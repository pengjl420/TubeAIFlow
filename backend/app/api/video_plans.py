from typing import Literal
import re

from app.services.narration.english_segments import word_count
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.database import get_session
from app.infrastructure.output_names import new_record_id, safe_file_stem, without_video_extension
from app.models.channel import Channel
from app.models.video_plan import VideoPlan, VideoTranscriptSegment
from app.models.voice_generation import VoiceGenerationTask
from app.services.narration import voice_generation_queue as queue, voice_profile_service
from app.services.narration.transcript_segments import character_count, plan_transcript
from app.shared.release_date import ReleaseDate


router = APIRouter(prefix="/tools/voice-generation/plans", tags=["video-plans"])


class TranscriptRequest(BaseModel):
    english_mode: Literal["auto", "lines"] = "auto"
    original_transcript: str = Field(min_length=1)


class ExecutionRequest(BaseModel):
    track_production: bool = True
    release_date: ReleaseDate | None = None
    cloud_port: int | None = Field(default=None, ge=1024, le=65535)


class VideoPlanRequest(TranscriptRequest, ExecutionRequest):
    title: str = Field(min_length=1, max_length=200)
    voice_profile_id: str = Field(min_length=1)
    channel_id: str | None = None
    output_filename: str = Field(default="", max_length=200)


def _get_plan(session: Session, plan_id: str) -> VideoPlan:
    plan = session.get(VideoPlan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="视频生成计划不存在")
    return plan


def _prepare_plan(payload: VideoPlanRequest, session: Session) -> VideoPlan:
    title = payload.title.strip()
    profile = voice_profile_service.get_profile(session, payload.voice_profile_id.strip())
    if not title or not profile:
        raise HTTPException(status_code=400, detail="请填写视频标题、逐字稿并选择有效音色")
    clean_channel_id = (payload.channel_id or "").strip() or None
    if clean_channel_id is not None and session.get(Channel, clean_channel_id) is None:
        raise HTTPException(status_code=400, detail="所选频道不存在，请刷新后重试")
    try:
        texts, enforce_limits = plan_transcript(payload.original_transcript, payload.english_mode)
        requested = payload.output_filename.strip()
        filename = queue.normalize_output_filename(
            requested or safe_file_stem(without_video_extension(title), "配音")
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    config = voice_profile_service.load_profile_config(profile)
    plan = VideoPlan(
        id=new_record_id(session, VideoPlan),
        title=title,
        original_transcript=payload.original_transcript,
        channel_id=clean_channel_id,
        voice_profile_id=profile.id,
        voice_profile_name=profile.name,
        reference_audio_path=profile.reference_audio_path,
        tts_engine=str(config.get("tts_engine") or "qwen3_tts"),
        language=voice_profile_service.profile_language(config),
        reference_audio_text=str(config.get("reference_audio_text") or ""),
        cosyvoice_speed=voice_profile_service.profile_cosyvoice_speed(config),
        output_filename=filename,
        enforce_segment_limits=enforce_limits,
    )
    session.add(plan)
    segments = [
        VideoTranscriptSegment(plan_id=plan.id, position=position, text=text)
        for position, text in enumerate(texts, start=1)
    ]
    session.add_all(segments)
    return plan


@router.post("/preview")
def preview_transcript(payload: TranscriptRequest) -> dict:
    try:
        texts, enforce_limits = plan_transcript(payload.original_transcript, payload.english_mode)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"success": True, "data": {
        "enforce_segment_limits": enforce_limits,
        "segments": [{"text": text, "character_count": character_count(text),
                      "word_count": word_count(text) if not enforce_limits and re.search(r"[A-Za-z]", payload.original_transcript) else None} for text in texts],
    }}


@router.post("")
def save_plan(payload: VideoPlanRequest, session: Session = Depends(get_session)) -> dict:
    plan = _prepare_plan(payload, session)
    session.flush([plan])
    session.commit()
    return {"success": True, "data": {
        "id": plan.id,
        "title": plan.title,
        "task_id": None,
        "voice_profile_name": plan.voice_profile_name,
        "tts_engine": plan.tts_engine,
        "language": plan.language,
        "output_filename": plan.output_filename,
    }}


@router.post("/tts")
def create_plan_and_generate_audio(payload: VideoPlanRequest, session: Session = Depends(get_session)) -> dict:
    return _enqueue_plan(session, _prepare_plan(payload, session), payload)


@router.get("")
def list_plans(session: Session = Depends(get_session)) -> dict:
    rows = session.exec(
        select(
            VideoPlan.id, VideoPlan.title, VoiceGenerationTask.id,
            VideoPlan.voice_profile_name, VideoPlan.output_filename,
            VideoPlan.tts_engine, VideoPlan.language,
        )
        .outerjoin(VoiceGenerationTask, VoiceGenerationTask.plan_id == VideoPlan.id)
        .order_by(VideoPlan.created_at.desc(), VideoPlan.id)
    ).all()
    return {
        "success": True,
        "data": [
            {
                "id": plan_id,
                "title": title,
                "task_id": task_id,
                "voice_profile_name": voice_profile_name,
                "output_filename": output_filename,
                "tts_engine": tts_engine,
                "language": language,
            }
            for plan_id, title, task_id, voice_profile_name, output_filename, tts_engine, language in rows
        ],
    }


@router.get("/{plan_id}")
def get_plan(plan_id: str, session: Session = Depends(get_session)) -> dict:
    plan = _get_plan(session, plan_id)
    segments = queue.plan_segments(session, plan_id)
    return {"success": True, "data": {**plan.model_dump(), "segments": segments}}


@router.post("/{plan_id}/tts")
def generate_plan_audio(plan_id: str, session: Session = Depends(get_session), payload: ExecutionRequest | None = None) -> dict:
    return _enqueue_plan(session, _get_plan(session, plan_id), payload or ExecutionRequest())


def _enqueue_plan(session: Session, plan: VideoPlan, execution: ExecutionRequest) -> dict:
    try:
        task = queue.enqueue(
            session,
            plan=plan,
            voice_profile_id=plan.voice_profile_id,
            text=plan.original_transcript,
            output_filename=plan.output_filename,
            cloud_port=execution.cloud_port,
            track_production=execution.track_production,
            release_date=execution.release_date,
        )
    except (OSError, ValueError) as exc:
        session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    data = queue.serialize_task(session, task)
    queue.wake_worker()
    return {"success": True, "data": data}
