import json
import time
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.config import get_settings
from app.database import get_session
from app.models.shot_book import BookShot, ShotBook
from app.models.shot_image import ShotImageJob
from app.services import shot_image_queue
from app.services.shot_generation_service import (
    enqueue,
    existing_request as _existing_request,
    generation_connection,
    latest_shot_image_job,
    new_video_job as _new_video_job,
    public_job as _public,
    reserve_generation as _reserve_generation,
)
from app.services.shot_workflows import ImageRequest


router = APIRouter(tags=["shot-images"])
JOBS = "/shot-books/{book_id}/shots/{shot_id}/image-jobs"
ASSET_JOBS = "/shot-books/{book_id}/assets/{asset_id}/image-jobs"
Scope = Literal["shots", "assets"]


class VideoRequest(BaseModel):
    port: int | None = Field(default=None, ge=1024, le=65535)
    request_id: UUID


@router.post(JOBS, status_code=202)
def enqueue_shot(book_id: str, shot_id: str, payload: ImageRequest, session: Session = Depends(get_session)):
    return enqueue(book_id, "shots", shot_id, payload, session)


@router.post(ASSET_JOBS, status_code=202)
def enqueue_asset(book_id: str, asset_id: str, payload: ImageRequest, session: Session = Depends(get_session)):
    return enqueue(book_id, "assets", asset_id, payload, session)


@router.post(JOBS + "/video", status_code=202)
def enqueue_video(book_id: str, shot_id: str, payload: VideoRequest, session: Session = Depends(get_session)):
    shot = session.get(BookShot, (book_id, shot_id))
    if shot is None:
        raise HTTPException(404, "镜头不存在。")
    request_id = str(payload.request_id)
    existing = _existing_request(session, request_id, book_id, shot_id, None, "video")
    if existing:
        return {"success": True, "data": _public(existing)}
    connection = generation_connection(session, payload.port)
    _reserve_generation(session, book_id, connection.port)
    try:
        job = _new_video_job(session, connection, session.get(ShotBook, book_id), shot, request_id,
                             str(get_settings().workspace_dir.resolve()))
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, str(exc)) from exc
    try:
        session.add(job)
        session.flush()
        if shot.visual_source == "reuse_shot":
            if not shot.reuse_shot_id:
                session.rollback()
                raise HTTPException(422, "复用镜头未指定源镜头。")
            source = latest_shot_image_job(session, book_id, shot.reuse_shot_id)
            if source is None:
                session.rollback()
                raise HTTPException(409, f"请先完成复用镜头 {shot.reuse_shot_id} 的图片生成。")
        else:
            source = latest_shot_image_job(session, book_id, shot_id)
            if source is None:
                session.rollback()
                raise HTTPException(409, "请先完成镜头图片生成。")
        shot_image_queue.bind_video_source(job, source)
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        existing = _existing_request(session, request_id, book_id, shot_id, None, "video")
        if existing:
            return {"success": True, "data": _public(existing)}
        raise HTTPException(409, "此镜头已有待完成的生成任务。") from exc
    return {"success": True, "data": _public(job)}


@router.get(JOBS)
def list_shot_jobs(book_id: str, shot_id: str, session: Session = Depends(get_session)):
    return list_jobs(book_id, "shots", shot_id, session)


@router.get(ASSET_JOBS)
def list_asset_jobs(book_id: str, asset_id: str, session: Session = Depends(get_session)):
    return list_jobs(book_id, "assets", asset_id, session)


def list_jobs(book_id: str, scope: Scope, subject_id: str, session: Session):
    subject_column = ShotImageJob.shot_id if scope == "shots" else ShotImageJob.asset_id
    jobs = session.exec(select(ShotImageJob).where(
        ShotImageJob.book_id == book_id, subject_column == subject_id,
    ).order_by(ShotImageJob.created_at.desc(), ShotImageJob.id)).all()
    return {"success": True, "data": [_public(job) for job in jobs]}


def _require_job(session: Session, book_id: str, scope: Scope, subject_id: str, job_id: str) -> ShotImageJob:
    job = session.get(ShotImageJob, job_id)
    if job is None or job.book_id != book_id or (job.shot_id if scope == "shots" else job.asset_id) != subject_id:
        raise HTTPException(404, "出图任务不存在。")
    return job


@router.post(JOBS + "/{job_id}/resume")
def resume_shot(book_id: str, shot_id: str, job_id: str, session: Session = Depends(get_session)):
    return resume(book_id, "shots", shot_id, job_id, session)


@router.post(ASSET_JOBS + "/{job_id}/resume")
def resume_asset(book_id: str, asset_id: str, job_id: str, session: Session = Depends(get_session)):
    return resume(book_id, "assets", asset_id, job_id, session)


def resume(book_id: str, scope: Scope, subject_id: str, job_id: str, session: Session):
    job = _require_job(session, book_id, scope, subject_id, job_id)
    status = {"waiting_remote": "remote", "waiting_download": "downloading"}.get(job.status)
    if status is None:
        raise HTTPException(409, "当前任务无法恢复。")
    return _transition(session, job, status)


@router.post(JOBS + "/{job_id}/resolve-unknown")
def resolve_unknown_shot(book_id: str, shot_id: str, job_id: str, session: Session = Depends(get_session)):
    return resolve_unknown(book_id, "shots", shot_id, job_id, session)


@router.post(ASSET_JOBS + "/{job_id}/resolve-unknown")
def resolve_unknown_asset(book_id: str, asset_id: str, job_id: str, session: Session = Depends(get_session)):
    return resolve_unknown(book_id, "assets", asset_id, job_id, session)


def resolve_unknown(book_id: str, scope: Scope, subject_id: str, job_id: str, session: Session):
    job = _require_job(session, book_id, scope, subject_id, job_id)
    if job.status not in ("submission_unknown", "waiting_remote"):
        raise HTTPException(409, "当前任务无需人工结束。")
    return _transition(session, job, "closed")


def _transition(session: Session, job: ShotImageJob, status: str) -> dict:
    result = session.exec(update(ShotImageJob).where(
        ShotImageJob.id == job.id, ShotImageJob.status == job.status,
    ).values(status=status, error="", next_check=0, archive_retries=0,
             finished_at=time.time() if status == "closed" else 0,
             deadline=time.time() + shot_image_queue.REMOTE_DEADLINE))
    if not result.rowcount:
        raise HTTPException(409, "任务状态已变化，请刷新后重试。")
    session.commit()
    session.refresh(job)
    return {"success": True, "data": _public(job)}


@router.get(JOBS + "/{job_id}/images/{filename}")
def get_shot_image(book_id: str, shot_id: str, job_id: str, filename: str, session: Session = Depends(get_session)):
    return get_image(book_id, "shots", shot_id, job_id, filename, session)


@router.get(ASSET_JOBS + "/{job_id}/images/{filename}")
def get_asset_image(book_id: str, asset_id: str, job_id: str, filename: str, session: Session = Depends(get_session)):
    return get_image(book_id, "assets", asset_id, job_id, filename, session)


def get_image(book_id: str, scope: Scope, subject_id: str, job_id: str, filename: str, session: Session):
    job = _require_job(session, book_id, scope, subject_id, job_id)
    if job.media_kind != "image" or not any(image["filename"] == filename for image in json.loads(job.images_json)):
        raise HTTPException(404, "图片不存在。")
    try:
        path = shot_image_queue.image_path(job, filename)
    except ValueError as exc:
        raise HTTPException(404, "图片路径无效。") from exc
    if not path.is_file():
        raise HTTPException(404, "本地图片已移除。")
    return FileResponse(path, headers={"X-Content-Type-Options": "nosniff"})


@router.get(JOBS + "/{job_id}/videos/{filename}")
def get_shot_video(book_id: str, shot_id: str, job_id: str, filename: str, session: Session = Depends(get_session)):
    job = _require_job(session, book_id, "shots", shot_id, job_id)
    if job.media_kind != "video" or job.status != "succeeded" or filename != "01.mp4":
        raise HTTPException(404, "视频不存在。")
    try:
        path = shot_image_queue.image_path(job, filename)
    except ValueError as exc:
        raise HTTPException(404, "视频路径无效。") from exc
    if not path.is_file():
        raise HTTPException(404, "本地视频已移除。")
    return FileResponse(path, media_type="video/mp4", headers={"X-Content-Type-Options": "nosniff"})
