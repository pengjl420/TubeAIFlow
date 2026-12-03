import json
import re
import time
from pathlib import Path, PureWindowsPath
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, BeforeValidator, Field
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.config import get_settings
from app.database import get_session
from app.infrastructure.atomic_files import atomic_output_path
from app.infrastructure.file_storage import ensure_inside_workspace
from app.infrastructure.output_names import SHORT_ID_PATTERN, new_record_id, safe_file_stem, short_id
from app.models.shot_book import BookShot, ShotBook
from app.models.shot_image import (
    ACTIVE_ASSET_STATUSES, BATCH_GPU_STATUSES, BATCH_RUNNING_STATUSES, ShotImageJob, ShotMediaBatch,
)
from app.services import shot_image_queue, shot_media_delivery

from app.api.shot_connections import generation_connection
from app.api.shot_images import enqueue
from app.services.shot_output_paths import book_archive_name
from app.services.shot_workflows import ImageRequest

router = APIRouter(tags=["shot-media-batches"])
BATCHES = "/shot-books/{book_id}/media-batches"

def _normalize_narration_id(value: object) -> str:
    if isinstance(value, str) and re.fullmatch(SHORT_ID_PATTERN, value):
        return value
    if isinstance(value, str):
        try:
            return UUID(value).hex
        except ValueError:
            pass
    raise ValueError("无效的旁白文件 ID")


NarrationId = Annotated[str, BeforeValidator(_normalize_narration_id)]


class MediaBatchRequest(ImageRequest):
    shot_ids: list[str] | None = Field(default=None, min_length=1)
    narration_id: NarrationId | None = None


class MediaMergeRequest(BaseModel):
    narration_id: NarrationId | None = None
    use_latest_videos: bool = False


def _batch_summary(batch: ShotMediaBatch) -> dict:
    return {"id": batch.id, "port": batch.port, "status": batch.status, "error": batch.error,
            "paused": batch.paused,
            "created_at": batch.created_at, "elapsed_ms": shot_image_queue.elapsed_ms(
                batch.created_at, batch.finished_at),
            "merge_elapsed_ms": shot_image_queue.elapsed_ms(
                batch.merge_started_at, time.time() if batch.status == "merging" else batch.finished_at),
            "duration_ms": batch.duration_ms, "has_narration": bool(batch.narration_id)}


def _require_batch(session: Session, book_id: str, batch_id: str) -> ShotMediaBatch:
    batch = session.get(ShotMediaBatch, batch_id)
    if batch is None or batch.book_id != book_id:
        raise HTTPException(404, "批量任务不存在。")
    return batch


@router.post(BATCHES + "/narration", status_code=201)
def upload_batch_narration(book_id: str, file: UploadFile, batch_id: str | None = None,
                           session: Session = Depends(get_session)):
    book = session.get(ShotBook, book_id)
    if book is None:
        raise HTTPException(404, "视频不存在。")
    batch = _require_batch(session, book_id, batch_id) if batch_id else None
    workspace = Path(batch.workspace) if batch else get_settings().workspace_dir
    name = PureWindowsPath(file.filename or "")
    suffix = name.suffix.lower() if re.fullmatch(r"\.[a-zA-Z0-9]{1,8}", name.suffix) else ""
    stem = safe_file_stem(name.stem, "完整旁白")
    try:
        directory = shot_media_delivery.narration_directory(
            workspace, book_id, batch.archive_name if batch else book_archive_name(book)
        )
        narration_id = short_id()
        while any(directory.glob(f"{narration_id}__*")):
            narration_id = short_id()
        path = ensure_inside_workspace(directory / f"{narration_id}__{stem}{suffix}", directory)
        with atomic_output_path(path) as temporary:
            size = 0
            with temporary.open("wb") as stream:
                while chunk := file.file.read(1024 * 1024):
                    size += len(chunk)
                    if size > 1024 ** 3:
                        raise HTTPException(413, "完整配音文件不能超过 1 GB。")
                    stream.write(chunk)
            duration = shot_media_delivery.narration_duration(temporary)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(422, "无法读取配音，请检查音频文件及本地 ffprobe 配置。") from exc
    except OSError as exc:
        raise HTTPException(500, "无法保存配音，请检查工作目录。") from exc
    return {"success": True, "data": {"id": narration_id, "duration_ms": duration}}


def _validate_batch_timing(session: Session, batch: ShotMediaBatch, items: list[dict]) -> None:
    try:
        audio_ms = None
        if batch.narration_id:
            all_shots = set(session.exec(select(BookShot.shot_id).where(BookShot.book_id == batch.book_id)))
            if all_shots != {item["shot_id"] for item in items}:
                raise ValueError("完整配音只能用于包含文档全部镜头的批次。")
            audio_ms = shot_media_delivery.narration_duration(
                shot_media_delivery.narration_path(batch)
            )
        shot_media_delivery.merge_timing(items, audio_ms)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(422, "无法读取配音，请检查音频文件及本地 ffprobe 配置。") from exc


def _batch_for_request(session: Session, request_id: str) -> ShotMediaBatch | None:
    return session.exec(select(ShotMediaBatch).where(
        (ShotMediaBatch.request_id == request_id) | (ShotMediaBatch.id == request_id)
    )).first()


@router.post(BATCHES, status_code=202)
def create_media_batch(book_id: str, payload: MediaBatchRequest, session: Session = Depends(get_session)):
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    request_id = payload.request_id.hex
    existing = _batch_for_request(session, request_id)
    if existing is not None:
        return {"success": True, "data": _batch_summary(_require_batch(session, book_id, existing.id))}
    book = session.get(ShotBook, book_id)
    if book is None:
        raise HTTPException(404, "视频不存在。")
    connection = generation_connection(session, payload.port)
    if not connection.video_workflow_json:
        raise HTTPException(422, "请先为云端连接保存图生视频工作流。")
    query = select(BookShot).where(BookShot.book_id == book_id).order_by(BookShot.shot_order)
    wanted = set(payload.shot_ids or [])
    shots = [shot for shot in session.exec(query) if not wanted or shot.shot_id in wanted]
    if not shots or (wanted and len(wanted) != len(shots)):
        raise HTTPException(422, "批量范围内没有可用镜头，或包含不存在的镜头。")
    missing = [shot.shot_id for shot in shots if not shot.image_prompt.strip() or not shot.motion_prompt.strip()]
    if missing:
        raise HTTPException(422, "请先补齐图片和视频提示词：" + "、".join(missing[:10])
                            + (f" 等 {len(missing)} 镜" if len(missing) > 10 else ""))
    batch = ShotMediaBatch(id=new_record_id(session, ShotMediaBatch), book_id=book_id, port=connection.port,
                           request_id=request_id, archive_name=book_archive_name(book),
                           workspace=str(get_settings().workspace_dir.resolve()), created_at=time.time(),
                           narration_id=payload.narration_id, status="queued")
    items = [{"shot_id": shot.shot_id, "start_ms": shot.start_ms, "end_ms": shot.end_ms} for shot in shots]
    _validate_batch_timing(session, batch, items)
    try:
        session.add(batch)
        session.flush()
        for shot, item in zip(shots, items, strict=True):
            image_payload = payload.model_copy(update={
                "port": connection.port, "generate_video": True, "request_id": uuid4(),
            })
            try:
                image_id = enqueue(book_id, "shots", shot.shot_id, image_payload, session, batch=batch)["data"]["id"]
            except HTTPException as exc:
                raise HTTPException(exc.status_code, f"{shot.shot_id} · {exc.detail}") from exc
            image = session.get(ShotImageJob, image_id)
            item.update(image_id=image_id, video_id=json.loads(image.video_json)["id"])
        batch.items_json = json.dumps(items, ensure_ascii=False)
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        existing = _batch_for_request(session, request_id)
        if existing is not None:
            return {"success": True, "data": _batch_summary(_require_batch(session, book_id, existing.id))}
        raise HTTPException(409, "无法保存批量任务，请刷新后重试。") from exc
    except HTTPException:
        session.rollback()
        raise
    return {"success": True, "data": _batch_summary(batch)}


@router.get(BATCHES)
def list_media_batches(book_id: str, session: Session = Depends(get_session)):
    batches = session.exec(select(ShotMediaBatch).where(ShotMediaBatch.book_id == book_id)
                           .order_by(ShotMediaBatch.created_at.desc()))
    return {"success": True, "data": [_batch_summary(batch) for batch in batches]}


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
    items = []
    for item in json.loads(batch.items_json):
        shot = {"shot_id": item["shot_id"]}
        for kind in ("image", "video"):
            job = jobs.get(item[f"{kind}_id"])
            shot[kind] = None if job is None else {
                "status": job.status, "error": job.error,
                "elapsed_ms": job.remote_elapsed_ms,
            }
        items.append(shot)
    return {"success": True, "data": {
        **_batch_summary(batch), "items": items,
        "image_elapsed_ms": durations.get("image"),
        "video_elapsed_ms": durations.get("video"),
        "has_recoverable_jobs": any(job.status in ("waiting_remote", "waiting_download") for job in jobs.values()),
    }}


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
    return {"success": True, "data": _batch_summary(batch)}


@router.post(BATCHES + "/{batch_id}/resume")
def resume_media_batch(book_id: str, batch_id: str, session: Session = Depends(get_session)):
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    try:
        batch = _require_batch(session, book_id, batch_id)
        if batch.status == "failed":
            _restore_failed_batch(session, batch)
        elif batch.status not in ("queued", "images", "videos", "merge_pending"):
            raise HTTPException(409, "当前阶段无法继续。")
        if batch.status in ("images", "videos"):
            for waiting, ready in (("waiting_remote", "remote"), ("waiting_download", "downloading")):
                session.exec(update(ShotImageJob).where(
                    ShotImageJob.batch_id == batch.id, ShotImageJob.status == waiting,
                ).values(status=ready, error="", next_check=0, archive_retries=0,
                         deadline=time.time() + shot_image_queue.REMOTE_DEADLINE))
            batch.error = ""
        batch.paused = False
        session.commit()
    except HTTPException:
        session.rollback()
        raise
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "分镜或云端连接已有其他批次或生成任务，请处理后再继续。") from exc
    return {"success": True, "data": _batch_summary(batch)}


def _restore_failed_batch(session: Session, batch: ShotMediaBatch) -> None:
    jobs = {job.id: job for job in session.exec(select(ShotImageJob).where(ShotImageJob.batch_id == batch.id))}
    items = json.loads(batch.items_json)
    videos_exist = any(job.media_kind == "video" for job in jobs.values())
    required_keys = ("image_id", "video_id") if videos_exist else ("image_id",)
    if not items or any(item.get(key) not in jobs for item in items for key in required_keys):
        raise HTTPException(409, "原批次的镜头任务已缺失，无法继续。")
    if session.exec(select(ShotMediaBatch.id).where(
        ((ShotMediaBatch.port == batch.port) & ShotMediaBatch.status.in_(BATCH_GPU_STATUSES))
        | ((ShotMediaBatch.book_id == batch.book_id) & ShotMediaBatch.status.in_(BATCH_RUNNING_STATUSES)),
    )).first() or session.exec(select(ShotImageJob.id).where(
        ShotImageJob.batch_id.is_distinct_from(batch.id),
        ShotImageJob.status.in_((*ACTIVE_ASSET_STATUSES, "waiting_references")),
        (ShotImageJob.port == batch.port) | (ShotImageJob.book_id == batch.book_id),
    )).first():
        raise HTTPException(409, "请先完成或处理此分镜和云端连接上的其他生成任务。")
    for job in jobs.values():
        if job.status not in ("failed", "batch_skipped", "closed"):
            continue
        has_dependencies = any(ref.get("dependency_id") for ref in json.loads(job.references_json))
        job.status = "waiting_references" if has_dependencies else "pending"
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


@router.post(BATCHES + "/{batch_id}/merge")
def retry_media_merge(book_id: str, batch_id: str, payload: MediaMergeRequest | None = None,
                      session: Session = Depends(get_session)):
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    batch = _require_batch(session, book_id, batch_id)
    try:
        if batch.status not in ("succeeded", "merge_failed"):
            raise HTTPException(409, "当前任务无法重新合并。")
        items = shot_media_delivery.batch_timing(session, book_id, json.loads(batch.items_json))
        if payload and payload.narration_id:
            batch.narration_id = payload.narration_id
        _validate_batch_timing(session, batch, items)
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
        session.commit()
    except ValueError as exc:
        session.rollback()
        raise HTTPException(422, str(exc)) from exc
    except HTTPException:
        session.rollback()
        raise
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "请先等待此视频的当前批量任务完成。") from exc
    return {"success": True, "data": _batch_summary(batch)}


@router.get(BATCHES + "/{batch_id}/video")
def get_media_batch_video(book_id: str, batch_id: str, session: Session = Depends(get_session)):
    batch = _require_batch(session, book_id, batch_id)
    path = shot_media_delivery.batch_video_path(batch)
    if batch.status != "succeeded" or not path.is_file():
        raise HTTPException(404, "合并视频不可用。")
    return FileResponse(path, media_type="video/mp4", filename=path.name if batch.archive_name else f"TubeAiFolw-{batch.id}.mp4")
