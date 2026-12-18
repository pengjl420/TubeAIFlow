import json
import shutil
import time
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.config import get_settings
from app.database import begin_immediate, get_session
from app.infrastructure.atomic_files import atomic_output_path
from app.infrastructure.file_storage import ensure_inside_workspace
from app.infrastructure.output_names import new_record_id
from app.integrations.tts.runner_io import sha256_file
from app.models.shot_book import BookShot, ShotBook
from app.models.shot_image import (
    ACTIVE_ASSET_STATUSES, BATCH_RUNNING_STATUSES, PendingExportCleanup, ShotImageJob, ShotMediaBatch,
)
from app.models.video_production import VideoProduction, VideoProductionEvent
from app.models.voice_generation import VoiceGenerationTask
from app.services import shot_export, shot_image_queue, shot_media_delivery
from app.services.narration.voice_generation_queue import task_workspace

from app.services.video_production_service import shot_book_release_dates
from app.services.shot_generation_service import (
    enqueue,
    generation_connection,
    latest_shot_image_job,
    new_video_job as _new_video_job,
    sync_book_video_resolution,
)
from app.services.shot_output_paths import book_archive_name
from app.services.shot_workflows import ImageRequest
from app.shared.errors import AppError
from app.shared.time import utc_now_iso

router = APIRouter(tags=["shot-media-batches"])
BATCHES = "/shot-books/{book_id}/media-batches"


class MediaBatchRequest(ImageRequest):
    shot_ids: list[str] | None = Field(default=None, min_length=1)
    use_linked_narration: bool = False
    low_cpu: bool = False
    link_production: bool | None = None


class MediaMergeRequest(BaseModel):
    use_latest_videos: bool = False
    low_cpu: bool | None = None


class QueuePositionRequest(BaseModel):
    position: int = Field(ge=1, strict=True)
    queue_version: str = Field(min_length=64, max_length=64)


class QueueOrderRequest(BaseModel):
    batch_ids: list[str] = Field(min_length=1)
    queue_version: str = Field(min_length=64, max_length=64)


def _batch_position(session: Session, batch: ShotMediaBatch) -> int | None:
    if batch.status != "queued":
        return None
    positions = shot_image_queue.queued_batch_positions()
    return session.exec(select(positions.c.position).where(positions.c.id == batch.id)).first()


def _queue_version(batch_ids: list[str]) -> str:
    return sha256(json.dumps(batch_ids).encode()).hexdigest()


def _batch_summary(batch: ShotMediaBatch, queue_position: int | None = None) -> dict:
    return {"id": batch.id, "port": batch.port, "status": batch.status, "error": batch.error,
            "paused": batch.paused,
            "queue_position": queue_position,
            "created_at": batch.created_at, "elapsed_ms": shot_image_queue.elapsed_ms(
                batch.created_at, batch.finished_at),
            "merge_progress": shot_export.progress.get(shot_media_delivery.merge_process_id(batch.id)),
            "merge_elapsed_ms": shot_image_queue.elapsed_ms(
                batch.merge_started_at, time.time() if batch.status == "merging" else batch.finished_at),
            "duration_ms": batch.duration_ms}


def _require_batch(session: Session, book_id: str, batch_id: str) -> ShotMediaBatch:
    batch = session.get(ShotMediaBatch, batch_id)
    if batch is None or batch.book_id != book_id:
        raise HTTPException(404, "批量任务不存在。")
    return batch


def _validate_batch_timing(items: list[dict]) -> None:
    try:
        shot_media_delivery.merge_timing(items)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _batch_for_request(session: Session, request_id: str) -> ShotMediaBatch | None:
    return session.exec(select(ShotMediaBatch).where(
        (ShotMediaBatch.request_id == request_id) | (ShotMediaBatch.id == request_id)
    )).first()


def _production_for_book(session: Session, book_id: str) -> VideoProduction | None:
    return session.exec(select(VideoProduction).where(VideoProduction.book_id == book_id)).first()


@router.get("/shot-books/{book_id}/production-link")
def get_production_link(book_id: str, session: Session = Depends(get_session)):
    if session.get(ShotBook, book_id) is None:
        raise HTTPException(404, "分镜文档不存在。")
    production = _production_for_book(session, book_id)
    return {"success": True, "data": production.association() if production else None}


@router.post(BATCHES, status_code=202)
def create_media_batch(book_id: str, payload: MediaBatchRequest, session: Session = Depends(get_session)):
    begin_immediate(session)
    request_id = payload.request_id.hex
    existing = _batch_for_request(session, request_id)
    if existing is not None:
        batch = _require_batch(session, book_id, existing.id)
        return {"success": True, "data": _batch_summary(batch, _batch_position(session, batch))}
    book = session.get(ShotBook, book_id)
    if book is None:
        raise HTTPException(404, "视频不存在。")
    connection = generation_connection(session, payload.port)
    if not connection.video_workflow_json:
        raise HTTPException(422, "请先为云端连接保存图生视频工作流。")
    query = select(BookShot).where(BookShot.book_id == book_id).order_by(BookShot.shot_order)
    wanted = set(payload.shot_ids or [])
    all_shots = session.exec(query).all()
    shots = [shot for shot in all_shots if not wanted or shot.shot_id in wanted]
    if not shots or (wanted and len(wanted) != len(shots)):
        raise HTTPException(422, "批量范围内没有可用镜头，或包含不存在的镜头。")
    missing = [
        shot.shot_id for shot in shots
        if not shot.motion_prompt.strip()
        or (shot.visual_source != "reuse_shot" and not shot.image_prompt.strip())
    ]
    if missing:
        raise HTTPException(422, "请先补齐图片和视频提示词：" + "、".join(missing[:10])
                            + (f" 等 {len(missing)} 镜" if len(missing) > 10 else ""))
    full_batch = len(shots) == len(all_shots)
    production = _production_for_book(session, book_id) if full_batch and payload.link_production is not False else None
    can_link = production is not None and production.batch_id is None and production.published_at is None
    if payload.link_production is True and not can_link:
        raise HTTPException(409, "无法关联此批次。请刷新关联状态，并确认所选范围包含全部镜头。")

    last_sequence = session.exec(select(func.max(ShotMediaBatch.queue_sequence))
                                 .where(ShotMediaBatch.status.in_(("queued", "images", "videos")))).one()
    batch = ShotMediaBatch(id=new_record_id(session, ShotMediaBatch), book_id=book_id, port=connection.port,
                           request_id=request_id, archive_name=book_archive_name(book),
                           workspace=str(get_settings().workspace_dir.resolve()), created_at=time.time(),
                           status="queued", queue_sequence=(last_sequence or 0) + 1)
    items = [{"shot_id": shot.shot_id, "start_ms": shot.start_ms, "end_ms": shot.end_ms} for shot in shots]
    if book.video_resolution:
        for item in items:
            item["video_resolution"] = book.video_resolution
    batch.low_cpu = payload.low_cpu
    _validate_batch_timing(items)
    narration_path = None
    snapshot_committed = False
    try:
        session.add(batch)
        session.flush()
        batch_image_ids: dict[str, str] = {}
        used_job_ids: set[str] = set()
        for shot, item in zip(shots, items, strict=True):
            if shot.visual_source == "reuse_shot":
                if not shot.reuse_shot_id:
                    raise HTTPException(422, f"{shot.shot_id} · 复用镜头未指定源镜头。")
                source_image_id = batch_image_ids.get(shot.reuse_shot_id)
                if source_image_id is None:
                    existing_source = latest_shot_image_job(session, book_id, shot.reuse_shot_id)
                    if existing_source is None:
                        raise HTTPException(
                            422,
                            f"复用镜头 {shot.shot_id} 依赖 {shot.reuse_shot_id} 的图片，"
                            f"请先生成 {shot.reuse_shot_id} 的图片或将其一并加入本批次。",
                        )
                    source_image_id = existing_source.id
                try:
                    video_job = _new_video_job(session, connection, book, shot, str(uuid4()), batch.workspace)
                    while video_job.id in used_job_ids:
                        video_job = _new_video_job(session, connection, book, shot, str(uuid4()), batch.workspace)
                except (ValueError, RecursionError) as exc:
                    raise HTTPException(422, f"{shot.shot_id} · {exc}") from exc
                used_job_ids.add(video_job.id)
                item.update(
                    image_id=None,
                    reuse_shot_id=shot.reuse_shot_id,
                    source_image_id=source_image_id,
                    video_id=video_job.id,
                    video_job_json=video_job.model_dump_json(),
                )
                continue
            image_payload = payload.model_copy(update={
                "port": connection.port, "generate_video": True, "request_id": uuid4(),
            })
            try:
                image_id = enqueue(book_id, "shots", shot.shot_id, image_payload, session, batch=batch)["data"]["id"]
            except AppError as exc:
                raise AppError(
                    exc.code,
                    f"{shot.shot_id} · {exc.message}",
                    status_code=exc.status_code,
                    details=exc.details,
                ) from exc
            except HTTPException as exc:
                raise HTTPException(exc.status_code, f"{shot.shot_id} · {exc.detail}") from exc
            image = session.get(ShotImageJob, image_id)
            video_id = json.loads(image.video_json)["id"]
            batch_image_ids[shot.shot_id] = image_id
            used_job_ids.add(image_id)
            used_job_ids.add(video_id)
            item.update(image_id=image_id, video_id=video_id)
        batch.items_json = json.dumps(items, ensure_ascii=False)
        if payload.use_linked_narration:
            if wanted:
                raise HTTPException(422, "关联的完整配音只用于全部镜头批次。")
            voice = session.get(VoiceGenerationTask, book.voice_task_id) if book.voice_task_id else None
            if not voice or voice.status != "completed" or not voice.output_path:
                raise HTTPException(422, "请先完成该分镜关联的配音任务。")
            try:
                voice_root = task_workspace(voice)
                source = ensure_inside_workspace(Path(voice.output_path), voice_root / "voice_generations")
                ensure_inside_workspace(source, voice_root)
                narration = shot_media_delivery.batch_narration_path(batch)
                with atomic_output_path(narration) as staging:
                    shutil.copyfile(source, staging)
                    shot_media_delivery.validate_narration(staging, items)
                    batch.voice_audio_sha256 = sha256_file(staging)
                narration_path = narration
            except (OSError, RuntimeError, ValueError) as exc:
                raise HTTPException(422, f"无法归档关联配音：{exc}") from exc
        if can_link and production is not None:
            production.batch_id = batch.id
            production.updated_at = utc_now_iso()
            session.add(VideoProductionEvent(
                production_id=production.id, stage="batch", action="linked", source="auto", note=batch.id,
            ))
        session.commit()
        snapshot_committed = True
    except IntegrityError as exc:
        session.rollback()
        existing = _batch_for_request(session, request_id)
        if existing is not None:
            batch = _require_batch(session, book_id, existing.id)
            return {"success": True, "data": _batch_summary(batch, _batch_position(session, batch))}
        raise HTTPException(409, "无法保存批量任务，请刷新后重试。") from exc
    except (HTTPException, AppError):
        session.rollback()
        raise
    finally:
        if narration_path and not snapshot_committed:
            narration_path.unlink(missing_ok=True)
    return {"success": True, "data": _batch_summary(batch, _batch_position(session, batch))}


@router.get("/shot-books/media-batches/queue")
def list_media_batch_queue(session: Session = Depends(get_session)):
    dates = shot_book_release_dates()
    rows = session.exec(select(
        ShotMediaBatch.id, ShotMediaBatch.book_id, ShotBook.project_title,
        ShotMediaBatch.created_at, ShotMediaBatch.paused, dates.c.release_date,
    ).select_from(ShotMediaBatch).join(ShotBook, ShotBook.id == ShotMediaBatch.book_id)
        .join(dates, dates.c.book_id == ShotBook.id)
        .where(ShotMediaBatch.status == "queued").order_by(*shot_image_queue.queued_batch_order())).all()
    return {"success": True, "data": {
        "queue_version": _queue_version([row.id for row in rows]),
        "items": [
            {"id": row.id, "book_id": row.book_id, "title": row.project_title,
             "created_at": row.created_at, "paused": row.paused, "queue_position": position,
             "release_date": row.release_date}
            for position, row in enumerate(rows, 1)
        ],
    }}


def _first_queued_sequence(session: Session) -> int:
    # Reordering the waiting list must not move it ahead of yielded videos.
    active = session.exec(select(func.max(ShotMediaBatch.queue_sequence)).where(
        ShotMediaBatch.status.in_(("images", "videos")),
    )).one()
    return (active or 0) + 1


@router.put("/shot-books/media-batches/queue")
def save_media_batch_queue(payload: QueueOrderRequest, session: Session = Depends(get_session)):
    begin_immediate(session)
    queued = {batch.id: batch for batch in session.exec(
        select(ShotMediaBatch).where(ShotMediaBatch.status == "queued")
        .order_by(*shot_image_queue.queued_batch_order())
    )}
    if payload.queue_version != _queue_version(list(queued)):
        raise HTTPException(409, "排队顺序已变化，请重新调整位次。")
    if len(payload.batch_ids) != len(queued) or set(payload.batch_ids) != queued.keys():
        raise HTTPException(422, "保存的顺序必须包含每个排队批次，且每个批次只能出现一次。")
    for sequence, batch_id in enumerate(payload.batch_ids, _first_queued_sequence(session)):
        queued[batch_id].queue_sequence = sequence
    session.commit()
    return {"success": True, "data": True}


@router.get(BATCHES)
def list_media_batches(book_id: str, session: Session = Depends(get_session)):
    positions = shot_image_queue.queued_batch_positions()
    batches = session.exec(select(ShotMediaBatch, positions.c.position)
                           .outerjoin(positions, positions.c.id == ShotMediaBatch.id)
                           .where(ShotMediaBatch.book_id == book_id)
                           .order_by(ShotMediaBatch.created_at.desc()))
    return {"success": True, "data": [_batch_summary(batch, position) for batch, position in batches]}


@router.get("/shot-books/export-cache/abandoned")
def pending_export_cleanup(session: Session = Depends(get_session)):
    return {"success": True, "data": session.exec(select(func.count()).select_from(PendingExportCleanup)).one()}


@router.post("/shot-books/export-cache/abandoned/retry")
def retry_export_cleanup(session: Session = Depends(get_session)):
    return {"success": True, "data": shot_media_delivery.retry_abandoned(session)}


def _available_video(batch: ShotMediaBatch) -> Path | None:
    if batch.status not in ("succeeded", "merge_failed"):
        return None
    try:
        path = shot_media_delivery.batch_video_path(batch)
        if path.is_file() and path.stat().st_size > 0:
            return path
    except (OSError, ValueError, RuntimeError):
        pass
    return None


@router.get(BATCHES + "/{batch_id}")
def get_media_batch(book_id: str, batch_id: str, session: Session = Depends(get_session)):
    batch = _require_batch(session, book_id, batch_id)
    jobs = {row.id: row for row in session.exec(select(
        ShotImageJob.id, ShotImageJob.status, ShotImageJob.error, ShotImageJob.media_kind, ShotImageJob.remote_elapsed_ms,
    ).where(ShotImageJob.batch_id == batch.id))}
    durations: dict[str, int] = {}
    for job in jobs.values():
        if job.remote_elapsed_ms is not None:
            durations[job.media_kind] = durations.get(job.media_kind, 0) + job.remote_elapsed_ms
    raw_items = json.loads(batch.items_json)
    process_id = shot_media_delivery.merge_process_id(batch.id)
    method, reason = shot_export.decisions.get(process_id, (batch.merge_method, batch.merge_reason))
    cache_bytes, has_cache = None, False
    if batch.status in ("merge_failed", "succeeded"):
        try:
            output = shot_media_delivery.batch_video_path(batch)
            cache_bytes, has_cache = shot_export.cache_info(shot_media_delivery.export_cache_dir(output), output)
        except (OSError, ValueError, RuntimeError):
            # Optional metadata must not prevent reading a historical batch.
            pass
    external_source_ids = {
        item["source_image_id"]
        for item in raw_items
        if item.get("image_id") is None and item.get("source_image_id") and item["source_image_id"] not in jobs
    }
    external_sources = {
        row.id: row for row in session.exec(select(
            ShotImageJob.id, ShotImageJob.status, ShotImageJob.error, ShotImageJob.media_kind, ShotImageJob.remote_elapsed_ms,
        ).where(ShotImageJob.id.in_(external_source_ids)))
    } if external_source_ids else {}
    items = []
    for item in raw_items:
        shot: dict = {"shot_id": item["shot_id"]}
        if item.get("image_id") is None:
            shot["reuse_shot_id"] = item.get("reuse_shot_id") or ""
            source_id = item.get("source_image_id")
            source_job = jobs.get(source_id) or external_sources.get(source_id)
            if source_job is None:
                shot["image"] = None
            elif source_job.status == "succeeded":
                shot["image"] = {"status": "reused", "error": "", "elapsed_ms": None}
            else:
                shot["image"] = {"status": source_job.status, "error": source_job.error, "elapsed_ms": None}
        else:
            job = jobs.get(item["image_id"])
            shot["image"] = None if job is None else {
                "status": job.status, "error": job.error,
                "elapsed_ms": job.remote_elapsed_ms,
            }
        video_job = jobs.get(item["video_id"])
        shot["video"] = None if video_job is None else {
            "status": video_job.status, "error": video_job.error,
            "elapsed_ms": video_job.remote_elapsed_ms,
        }
        items.append(shot)
    return {"success": True, "data": {
        **_batch_summary(batch, _batch_position(session, batch)), "items": items,
        "low_cpu": batch.low_cpu if batch.low_cpu is not None else bool(raw_items and raw_items[0].get("low_cpu")),
        "cache_bytes": cache_bytes, "has_cache": has_cache,
        "merge_method": method, "merge_reason": reason,
        "video_available": _available_video(batch) is not None,
        "cleaning": shot_export.cleaning(batch_id),
        "merge_warning": shot_export.warnings.get(process_id),
        "image_elapsed_ms": durations.get("image"),
        "video_elapsed_ms": durations.get("video"),
        "has_recoverable_jobs": any(job.status in ("waiting_remote", "waiting_download") for job in jobs.values()),
    }}


@router.patch(BATCHES + "/{batch_id}/queue-position")
def move_media_batch(book_id: str, batch_id: str, payload: QueuePositionRequest,
                     session: Session = Depends(get_session)):
    begin_immediate(session)
    batch = _require_batch(session, book_id, batch_id)
    if batch.status != "queued":
        raise HTTPException(409, "此批次已离开待启动队列。")
    queued = list(session.exec(select(ShotMediaBatch).where(ShotMediaBatch.status == "queued")
                               .order_by(*shot_image_queue.queued_batch_order())))
    if payload.queue_version != _queue_version([item.id for item in queued]):
        raise HTTPException(409, "排队顺序已变化，请重新选择位次。")
    if payload.position > len(queued):
        raise HTTPException(422, f"排队位次必须在 1 至 {len(queued)} 之间。")
    queued.remove(batch)
    queued.insert(payload.position - 1, batch)
    for sequence, item in enumerate(queued, _first_queued_sequence(session)):
        item.queue_sequence = sequence
    summary = _batch_summary(batch, payload.position)
    session.commit()
    return {"success": True, "data": summary}


@router.post(BATCHES + "/{batch_id}/pause")
def pause_media_batch(book_id: str, batch_id: str, session: Session = Depends(get_session)):
    batch = _require_batch(session, book_id, batch_id)
    result = session.exec(update(ShotMediaBatch).where(
        ShotMediaBatch.id == batch.id, ShotMediaBatch.status.in_(("queued", "images", "videos", "merge_pending")),
    ).values(paused=True))
    if not result.rowcount:
        session.rollback()
        raise HTTPException(409, "当前阶段无法暂停。")
    session.commit()
    return {"success": True, "data": _batch_summary(batch, _batch_position(session, batch))}


@router.post(BATCHES + "/{batch_id}/resume")
def resume_media_batch(book_id: str, batch_id: str, session: Session = Depends(get_session)):
    begin_immediate(session)
    try:
        batch = _require_batch(session, book_id, batch_id)
        if batch.status == "failed":
            _restore_failed_batch(session, batch)
        elif batch.status not in ("queued", "images", "videos", "merge_pending"):
            raise HTTPException(409, "当前阶段无法继续。")
        if batch.status in ("images", "videos"):
            if batch.status == "images" and session.exec(select(ShotMediaBatch.id).where(
                ShotMediaBatch.id != batch.id, ShotMediaBatch.status == "images",
                ShotMediaBatch.paused.is_(False),
            )).first():
                raise HTTPException(409, "已有分镜正在生成图片，请等待完成后再继续。")
            for waiting, ready in (("waiting_remote", "remote"), ("waiting_download", "downloading")):
                session.exec(update(ShotImageJob).where(
                    ShotImageJob.batch_id == batch.id, ShotImageJob.status == waiting,
                ).values(status=ready, error="", next_check=0, archive_retries=0,
                         deadline=time.time() + shot_image_queue.REMOTE_DEADLINE))
            batch.error = ""
        batch.paused = False
        session.commit()
    except (HTTPException, AppError):
        session.rollback()
        raise
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "分镜或云端连接已有其他批次或生成任务，请处理后再继续。") from exc
    return {"success": True, "data": _batch_summary(batch, _batch_position(session, batch))}


def _restore_failed_batch(session: Session, batch: ShotMediaBatch) -> None:
    jobs = {job.id: job for job in session.exec(select(ShotImageJob).where(ShotImageJob.batch_id == batch.id))}
    items = json.loads(batch.items_json)
    videos_exist = any(job.media_kind == "video" for job in jobs.values())
    missing_jobs = not items
    for item in items:
        if item.get("image_id") is not None:
            if item["image_id"] not in jobs:
                missing_jobs = True
                break
        else:
            source_id = item.get("source_image_id")
            source = jobs.get(source_id) or (session.get(ShotImageJob, source_id) if source_id else None)
            if source is None or source.media_kind != "image" or not item.get("video_job_json"):
                missing_jobs = True
                break
        if videos_exist and item.get("video_id") not in jobs:
            missing_jobs = True
            break
    if missing_jobs:
        raise HTTPException(409, "原批次的镜头任务已缺失，无法继续。")
    if session.exec(select(ShotMediaBatch.id).where(
        ((ShotMediaBatch.port == batch.port) & (ShotMediaBatch.status == "images")
         & ShotMediaBatch.paused.is_(False) & (not videos_exist))
        | ((ShotMediaBatch.book_id == batch.book_id) & ShotMediaBatch.status.in_(BATCH_RUNNING_STATUSES)),
    )).first() or session.exec(select(ShotImageJob.id).where(
        ShotImageJob.batch_id.is_distinct_from(batch.id),
        ShotImageJob.status.in_((*ACTIVE_ASSET_STATUSES, "waiting_references")),
        ShotImageJob.book_id == batch.book_id,
    )).first():
        raise HTTPException(409, "请先完成或处理此分镜和云端连接上的其他生成任务。")
    for job in jobs.values():
        if job.status not in ("failed", "batch_skipped", "closed"):
            continue
        has_dependencies = any(ref.get("dependency_id") for ref in json.loads(job.references_json))
        job.status = "waiting_references" if has_dependencies else "pending"
        job.remote_client_id = job.remote_output_node = ""
        job.error = job.prompt_id = ""
        job.outputs_json = job.images_json = "[]"
        job.started_at = job.finished_at = job.deadline = job.next_check = 0
        job.remote_elapsed_ms = None
        job.dispatch_retries = 0
        job.generation_retries = job.archive_retries = job.remote_missing_since = 0
        job.remote_cancel_requested = False
        job.archive_attempt += 1
    batch.status = "videos" if videos_exist else "images"
    batch.finished_at = 0
    book = session.get(ShotBook, batch.book_id)
    if book is not None:
        try:
            sync_book_video_resolution(session, book, book.video_resolution)
        except (ValueError, RecursionError) as exc:
            raise HTTPException(422, str(exc)) from exc


# Single local engine. Claim under BEGIN IMMEDIATE so a retry cannot slip
# between the terminal-state check and registration. Never hold SQLite during deletion.


@router.post(BATCHES + "/{batch_id}/merge")
def retry_media_merge(book_id: str, batch_id: str, payload: MediaMergeRequest | None = None,
                      session: Session = Depends(get_session)):
    begin_immediate(session)
    batch = _require_batch(session, book_id, batch_id)
    try:
        if batch.status not in ("succeeded", "merge_failed"):
            raise HTTPException(409, "当前任务无法重新合并。")
        if shot_export.cleaning(batch_id):
            raise HTTPException(409, "正在清理转码缓存，请稍后重试。")
        items = shot_media_delivery.batch_timing(session, book_id, json.loads(batch.items_json))
        _validate_batch_timing(items)
        if payload and payload.low_cpu is not None:
            batch.low_cpu = payload.low_cpu
        if payload and payload.use_latest_videos:
            for item in items:
                candidates = session.exec(select(ShotImageJob).where(
                    ShotImageJob.book_id == book_id, ShotImageJob.shot_id == item["shot_id"],
                    ShotImageJob.media_kind == "video", ShotImageJob.status == "succeeded",
                ).order_by(ShotImageJob.finished_at.desc(), ShotImageJob.created_at.desc(), ShotImageJob.id.desc()))
                latest = next((job for job in candidates if shot_image_queue.image_path(job, "01.mp4").is_file()), None)
                if latest is not None:
                    item["video_id"] = latest.id
        batch.items_json = json.dumps(items, ensure_ascii=False)
        batch.status = "merge_pending"
        batch.error = ""
        batch.paused = False
        batch.finished_at = batch.merge_started_at = 0
        batch.duration_ms = None
        batch.merge_method = batch.merge_reason = None
        session.commit()
    except ValueError as exc:
        session.rollback()
        raise HTTPException(422, str(exc)) from exc
    except (HTTPException, AppError):
        session.rollback()
        raise
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "请先等待此视频的当前批量任务完成。") from exc
    return {"success": True, "data": _batch_summary(batch)}


@router.get(BATCHES + "/{batch_id}/video")
def get_media_batch_video(book_id: str, batch_id: str, session: Session = Depends(get_session)):
    batch = _require_batch(session, book_id, batch_id)
    path = _available_video(batch)
    if path is None:
        raise HTTPException(404, "合并视频不可用。")
    return FileResponse(path, media_type="video/mp4", filename=path.name if batch.archive_name else f"TubeAiFolw-{batch.id}.mp4")


@router.delete(BATCHES + "/{batch_id}/export-cache")
def clear_export_cache(book_id: str, batch_id: str, session: Session = Depends(get_session)):
    begin_immediate(session)
    batch = _require_batch(session, book_id, batch_id)
    if batch.status not in ("merge_failed", "succeeded"):
        raise HTTPException(409, "仅可清理已结束的合并任务。")
    snapshot = batch.model_copy()
    with shot_export.claim_cleanup(batch_id) as acquired:
        if not acquired:
            raise HTTPException(409, "正在清理转码缓存，请稍后重试。")
        session.rollback()
        try:
            output = shot_media_delivery.batch_video_path(snapshot)
            shot_export.remove_cache(shot_media_delivery.export_cache_dir(output), output)
        except (OSError, ValueError, RuntimeError) as exc:
            raise HTTPException(409, "清理未完成，请检查归档路径、文件占用及磁盘权限。") from exc
    return {"success": True, "data": True}
