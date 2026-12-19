from pathlib import Path

import httpx
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import case, or_
from sqlmodel import Session, select

from app.services.video_production_service import (
    ReleaseDateInput,
    set_production_release_date,
    set_production_title,
)
from app.database import begin_immediate, get_session
from app.config import get_settings
from app.infrastructure.file_storage import ensure_inside_workspace
from app.services.narration.output_paths import voice_output_directory
from app.services.narration.tts_checkpoint import checkpoint_audio_path
from app.services.shot_output_paths import book_archive_name
from app.models.shot_book import ShotBook
from app.models.video_plan import VoiceSegmentCount
from app.models.video_production import VideoProduction
from app.models.voice_generation import VoiceGenerationTask
from app.services.narration import forced_subtitles, voice_generation_queue
from app.services import cloud_gpu
from app.services.narration import cloud_voice
from app.integrations import comfyui, ssh_tunnel


router = APIRouter(prefix="/tools/voice-generation", tags=["voice-generation"])


class SubtitleRequest(BaseModel):
    mode: forced_subtitles.SubtitleMode


class TaskRename(BaseModel):
    display_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class TaskBatchDelete(BaseModel):
    ids: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]] = Field(min_length=1, max_length=500)


@router.get("/tasks")
def list_tasks(
    limit: int = Query(default=100, ge=1, le=500), session: Session = Depends(get_session),
    summary: bool = False,
) -> dict:
    if summary:
        return {"success": True, "data": voice_generation_queue.task_summaries(session)}
    return {"success": True, "data": voice_generation_queue.list_tasks(session, limit)}


@router.post("/transcript-search")
def transcript_search(payload: dict[str, str], session: Session = Depends(get_session)) -> dict:
    query = payload.get("query", "").strip().casefold()
    rows = session.exec(select(VoiceGenerationTask.id, VoiceGenerationTask.text)) if query else []
    return {"success": True, "data": [key for key, text in rows if query in text.casefold()]}


@router.get("/cloud-progress")
def cloud_progress(session: Session = Depends(get_session)) -> dict:
    batch = cloud_voice.CloudVoiceBatch
    rows = session.exec(select(batch.task_id, batch.id).where(batch.status == "remote", batch.kind == "tts"))
    return {"success": True, "data": {task: sample for task, key in rows
                                      if (sample := cloud_voice.live_progress(key))}}


@router.get("/active-progress")
def active_progress(session: Session = Depends(get_session), include_waiting: bool = False) -> dict:
    task = VoiceGenerationTask
    count = select(VoiceSegmentCount.total).where(VoiceSegmentCount.plan_id == task.plan_id).scalar_subquery()
    condition = task.status == "running"
    if include_waiting:
        condition |= task.status.in_(("queued", "paused")) & (task.attempt_count > 0)
    rows = session.exec(select(task.id, task.output_filename, task.workspace, task.started_at, count,
                               case((task.plan_id.is_(None), task.text), else_=""))
                        .where(condition, task.cloud_config_json == "")).all()
    progress = {}
    for key, filename, workspace, started, total, legacy in rows:
        if legacy:
            total = len(voice_generation_queue.split_transcript_lines(legacy))
        directory = voice_output_directory(Path(workspace) if workspace else get_settings().workspace_dir, key, filename)
        durations = voice_generation_queue.checkpoint_durations(directory, total)
        if durations is not None:
            progress[key] = len(durations)
        elif started:
            progress[key] = voice_generation_queue._completed_segments(directory, started, total)
    return {"success": True, "data": progress}


def _get_task_or_404(session: Session, task_id: str) -> VoiceGenerationTask:
    task = session.get(VoiceGenerationTask, task_id)
    if not task:
        raise HTTPException(status_code=404, detail={"success": False, "error": "配音任务不存在"})
    return task


@router.get("/tasks/{task_id}")
def get_task(task_id: str, session: Session = Depends(get_session)) -> dict:
    task = _get_task_or_404(session, task_id)
    return {"success": True, "data": voice_generation_queue.serialize_task(session, task)}


@router.patch("/tasks/{task_id}")
def rename_task(task_id: str, payload: TaskRename, session: Session = Depends(get_session)) -> dict:
    begin_immediate(session)
    task = _get_task_or_404(session, task_id)
    task.display_name = payload.display_name
    production = session.exec(
        select(VideoProduction).where(VideoProduction.voice_task_id == task.id)
    ).one_or_none()
    book_conditions = [ShotBook.voice_task_id == task.id]
    if production is not None and production.book_id:
        book_conditions.append(ShotBook.id == production.book_id)
    books = session.exec(select(ShotBook).where(or_(*book_conditions))).all()
    for book in books:
        if book.project_title != payload.display_name:
            book.archive_name = book_archive_name(book)
            book.project_title = payload.display_name
    productions_by_id: dict[str, VideoProduction] = {}
    if production is not None:
        productions_by_id[production.id] = production
    book_ids = [book.id for book in books]
    if book_ids:
        for linked_production in session.exec(
            select(VideoProduction).where(VideoProduction.book_id.in_(book_ids))
        ).all():
            productions_by_id[linked_production.id] = linked_production
    for linked_production in productions_by_id.values():
        set_production_title(session, linked_production, payload.display_name)
    session.commit()
    return {"success": True, "data": voice_generation_queue.serialize_task(session, task)}


@router.patch("/tasks/{task_id}/release-date")
def update_task_release_date(task_id: str, payload: ReleaseDateInput, session: Session = Depends(get_session)) -> dict:
    begin_immediate(session)
    task = _get_task_or_404(session, task_id)
    production = session.exec(select(VideoProduction).where(VideoProduction.voice_task_id == task.id)).one_or_none()
    if production is None:
        task.release_date = payload.release_date
    else:
        set_production_release_date(session, production, payload.release_date)
    session.commit()
    return {"success": True, "data": voice_generation_queue.serialize_task(session, task)}


@router.get("/tasks/{task_id}/subtitles")
def download_task_subtitles(task_id: str, session: Session = Depends(get_session)) -> FileResponse:
    task = _get_task_or_404(session, task_id)
    path = voice_generation_queue.spoken_subtitle_path(task)
    if not path or not path.is_file():
        raise HTTPException(status_code=404, detail={"success": False, "error": "口播字幕文件不存在"})
    try:
        safe_path = ensure_inside_workspace(path, voice_generation_queue.task_workspace(task))
    except ValueError as exc:
        raise HTTPException(status_code=403, detail={"success": False, "error": "字幕文件路径超出工作目录"}) from exc
    return FileResponse(
        safe_path,
        media_type="application/x-subrip",
        filename=safe_path.name,
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.post("/tasks/{task_id}/subtitles")
def generate_task_subtitles(
    task_id: str, payload: SubtitleRequest, session: Session = Depends(get_session)
) -> dict:
    task = _get_task_or_404(session, task_id)
    try:
        result = voice_generation_queue.generate_task_subtitles(session, task, payload.mode)
        return {"success": True, "data": result}
    except forced_subtitles.AlignmentBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/tasks/{task_id}/subtitles/retry")
def retry_task_subtitles(task_id: str, session: Session = Depends(get_session)) -> dict:
    task = _get_task_or_404(session, task_id)
    if task.status != "completed" or task.subtitle_status != "failed" or not task.output_path:
        raise HTTPException(status_code=409, detail="当前任务没有可重试的口播字幕")
    task.subtitle_status = "cloud_queued" if task.cloud_config_json else "pending"
    task.subtitle_error = None
    session.commit()
    voice_generation_queue.wake_worker()
    return {"success": True, "data": voice_generation_queue.serialize_task(session, task)}


@router.post("/tasks/{task_id}/cloud/reconcile")
def reconcile_task(task_id: str, session: Session = Depends(get_session)) -> dict:
    task = _get_task_or_404(session, task_id)
    try:
        cloud_voice.reconcile_missing_submission(session, task)
    except (ValueError, comfyui.ComfyError, cloud_gpu.InstanceBusy, ssh_tunnel.TunnelError, httpx.HTTPError) as exc:
        message = "云端暂不可达，请稍后重新核对" if isinstance(exc, httpx.HTTPError) else str(exc)
        raise HTTPException(status_code=409, detail=message) from exc
    return {"success": True, "data": voice_generation_queue.serialize_task(session, task)}


@router.post("/tasks/{task_id}/pause")
def pause_task(task_id: str, session: Session = Depends(get_session)) -> dict:
    try:
        task = voice_generation_queue.pause_task(session, _get_task_or_404(session, task_id))
        return {"success": True, "data": voice_generation_queue.serialize_task(session, task)}
    except ValueError as exc:
        raise HTTPException(status_code=409, detail={"success": False, "error": str(exc)}) from exc


@router.post("/tasks/{task_id}/resume")
def resume_task(task_id: str, session: Session = Depends(get_session)) -> dict:
    try:
        task = voice_generation_queue.resume_task(session, _get_task_or_404(session, task_id))
        data = voice_generation_queue.serialize_task(session, task)
        voice_generation_queue.wake_worker()
        return {"success": True, "data": data}
    except ValueError as exc:
        raise HTTPException(status_code=409, detail={"success": False, "error": str(exc)}) from exc


@router.post("/tasks/batch-delete")
def batch_delete_tasks(payload: TaskBatchDelete, session: Session = Depends(get_session)) -> dict:
    deleted: list[str] = []
    failed: list[dict[str, str]] = []
    for task_id in dict.fromkeys(payload.ids):
        task = session.get(VoiceGenerationTask, task_id)
        if not task:
            failed.append({"id": task_id, "error": "配音任务不存在"})
            continue
        try:
            voice_generation_queue.delete_task(session, task)
            deleted.append(task_id)
        except (OSError, ValueError) as exc:
            session.rollback()
            failed.append({"id": task_id, "error": str(exc)})
    return {"success": True, "data": {"deleted": deleted, "failed": failed}}


@router.delete("/tasks/{task_id}")
def delete_task(task_id: str, session: Session = Depends(get_session)) -> dict:
    try:
        recycled = voice_generation_queue.delete_task(session, _get_task_or_404(session, task_id))
        return {"success": True, "data": {"id": task_id, "recycled_paths": recycled}}
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=409, detail={"success": False, "error": str(exc)}) from exc


@router.get("/tasks/{task_id}/audio")
def get_audio(task_id: str, download: bool = False, session: Session = Depends(get_session)):
    task = session.get(VoiceGenerationTask, task_id)
    if not task or task.status != "completed" or not task.output_path:
        raise HTTPException(status_code=404, detail={"success": False, "error": "配音文件不存在"})
    path = Path(task.output_path)
    if not path.is_file():
        raise HTTPException(
            status_code=404, detail={"success": False, "error": "配音文件已被移动或删除"}
        )
    try:
        safe_path = ensure_inside_workspace(path, voice_generation_queue.task_workspace(task))
    except ValueError as exc:
        raise HTTPException(status_code=403, detail={"success": False, "error": "配音文件路径超出工作目录"}) from exc
    disposition = "attachment" if download else "inline"
    return FileResponse(
        safe_path,
        media_type="audio/wav",
        filename=task.output_filename,
        content_disposition_type=disposition,
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.get("/tasks/{task_id}/segments/{segment_index}/audio")
def get_segment_audio(
    task_id: str,
    segment_index: int,
    download: bool = False,
    session: Session = Depends(get_session),
):
    task = session.get(VoiceGenerationTask, task_id)
    if not task or segment_index < 1:
        raise HTTPException(status_code=404, detail={"success": False, "error": "分段音频不存在"})
    filename = f"{Path(task.output_filename).stem}_{segment_index:04d}.wav"
    if task.plan_id:
        segment = next((s for s in voice_generation_queue.plan_segments(session, task.plan_id)
                        if s.position == segment_index), None)
        path = Path(segment.audio_path) if segment and segment.audio_path else Path()
    if not task.plan_id or (not task.cloud_config_json and path.parent.name != "aligned-segments"):
        path = Path(task.output_path).parent / "segments" / filename if task.output_path else Path()
    if task.status != "completed" and not task.cloud_config_json:
        directory = voice_output_directory(voice_generation_queue.task_workspace(task), task.id, task.output_filename)
        path = checkpoint_audio_path(directory, Path(filename).stem)
    if not path or not path.is_file():
        raise HTTPException(status_code=404, detail={"success": False, "error": "分段音频不存在"})
    try:
        safe_path = ensure_inside_workspace(path, voice_generation_queue.task_workspace(task))
    except ValueError as exc:
        raise HTTPException(status_code=403, detail={"success": False, "error": "分段音频路径超出工作目录"}) from exc
    disposition = "attachment" if download else "inline"
    return FileResponse(
        safe_path,
        media_type="audio/wav",
        filename=filename,
        content_disposition_type=disposition,
        headers={"X-Content-Type-Options": "nosniff"},
    )
