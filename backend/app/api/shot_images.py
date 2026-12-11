import hashlib
import json
import time
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased
from sqlmodel import Session, select

from app.config import get_settings
from app.database import get_session
from app.infrastructure import credential_store
from app.infrastructure.output_names import new_record_id
from app.models.shot_book import BookAsset, BookAssetImage, BookShot, ShotBook, ShotFields
from app.models.shot_image import (
    ACTIVE_ASSET_STATUSES, BATCH_GPU_STATUSES, BATCH_MERGE_STATUSES, ShotImageConnection, ShotImageJob,
    ShotMediaBatch,
)
from app.services import shot_image_queue
from app.services.shot_output_paths import book_archive_name
from app.services.shot_references import MAX_REFERENCES, image_status, load_references

from app.api.shot_connections import generation_connection
from app.services.shot_workflows import ImageRequest, VideoWorkflow, _compile_video, _resolve_image_workflow, compile_workflow


router = APIRouter(tags=["shot-images"])
JOBS = "/shot-books/{book_id}/shots/{shot_id}/image-jobs"
ASSET_JOBS = "/shot-books/{book_id}/assets/{asset_id}/image-jobs"
Scope = Literal["shots", "assets"]


class VideoRequest(BaseModel):
    port: int | None = Field(default=None, ge=1024, le=65535)
    request_id: UUID


def _public(job: ShotImageJob) -> dict:
    video = job.media_kind == "video"
    media = json.loads(job.images_json)
    return {"id": job.id, "port": job.port, "status": job.status, "error": job.error,
            "prompt_id": job.prompt_id, "created_at": job.created_at, "media_kind": job.media_kind,
            "elapsed_ms": shot_image_queue.elapsed_ms(job.started_at, job.finished_at),
            "images": [] if video else media, "videos": media if video else [],
            "source_image_job_id": json.loads(job.video_json).get("source_image_job_id") if video else None,
            "references": [
                {key: value for key, value in reference.items()
                 if key not in {"workspace", "archive_name", "extension", "node", "dependency_id", "description"}}
                for reference in json.loads(job.references_json)
            ]}


def _new_video_job(session: Session, connection: ShotImageConnection, book: ShotBook, shot: BookShot,
                   request_id: str, workspace: str, *, image_job_id: str = "") -> ShotImageJob:
    if not connection.video_workflow_json:
        raise ValueError("请先为此连接保存图生视频工作流。")
    if not shot.motion_prompt.strip():
        raise ValueError("请先保存镜头的视频生成提示词。")
    spec = VideoWorkflow.model_validate_json(connection.video_workflow_json)
    job_id = new_record_id(session, ShotImageJob)
    while job_id == image_job_id:
        job_id = new_record_id(session, ShotImageJob)
    workflow, ltx23 = _compile_video(spec, shot.motion_prompt, job_id, shot.duration_ms)
    video = {"input_node": spec.input_node}
    if ltx23:
        video["ltx23_compatibility"] = True
    return ShotImageJob(
        id=job_id, book_id=shot.book_id, shot_id=shot.shot_id, media_kind="video",
        port=connection.port, request_id=request_id, workspace=workspace, archive_name=book_archive_name(book),
        workflow_json=workflow, output_node=spec.output_node,
        workflow_sha256=hashlib.sha256(spec.workflow.encode()).hexdigest(),
        video_json=json.dumps(video),
    )


@router.post(JOBS, status_code=202)
def enqueue_shot(book_id: str, shot_id: str, payload: ImageRequest, session: Session = Depends(get_session)):
    return enqueue(book_id, "shots", shot_id, payload, session)


@router.post(ASSET_JOBS, status_code=202)
def enqueue_asset(book_id: str, asset_id: str, payload: ImageRequest, session: Session = Depends(get_session)):
    return enqueue(book_id, "assets", asset_id, payload, session)


def latest_shot_image_job(session: Session, book_id: str, shot_id: str) -> ShotImageJob | None:
    return session.exec(select(ShotImageJob).where(
        ShotImageJob.book_id == book_id, ShotImageJob.shot_id == shot_id,
        ShotImageJob.status == "succeeded", ShotImageJob.media_kind == "image",
    ).order_by(ShotImageJob.created_at.desc(), ShotImageJob.id)).first()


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


def _existing_request(session: Session, request_id: str, book_id: str, shot_id: str | None,
                      asset_id: str | None, kind: str = "image") -> ShotImageJob | None:
    job = session.exec(select(ShotImageJob).where(ShotImageJob.request_id == request_id)).first()
    if job and (job.book_id, job.shot_id, job.asset_id, job.media_kind) != (book_id, shot_id, asset_id, kind):
        raise HTTPException(409, "请求 ID 已用于其他生成任务。")
    return job


def _queue_reference(session: Session, book: ShotBook, asset: BookAsset, payload: ImageRequest, workspace: str,
                     batch_id: str | None = None) -> str:
    if batch_id is not None:
        existing = session.exec(select(ShotImageJob.id).where(
            ShotImageJob.batch_id == batch_id, ShotImageJob.asset_id == asset.asset_id,
        )).first()
        if existing:
            return existing
    job_id = new_record_id(session, ShotImageJob)
    prompt = asset.reference_prompt.strip() or (
        f"Create a clear reference image focused on {asset.display_name}. "
        f"Asset type: {asset.asset_type}. Variant: {asset.variant_key}.\n{asset.source_note}"
    )
    workflow, output, template_hash = compile_workflow(
        payload, book,
        ShotFields(visual_description=asset.display_name, image_prompt=prompt), job_id, [], vary_seed=True,
    )
    statement = insert(ShotImageJob).values(**ShotImageJob(
        id=job_id, book_id=book.id, asset_id=asset.asset_id, port=payload.port, request_id=str(uuid4()),
        workspace=workspace, archive_name=book_archive_name(book), workflow_json=workflow, output_node=output, workflow_sha256=template_hash,
        batch_id=batch_id, status="queued" if batch_id else "pending",
    ).model_dump())
    if batch_id is not None:
        session.exec(statement)
        return job_id
    session.exec(statement.on_conflict_do_nothing())
    return session.exec(select(ShotImageJob.id).where(
        ShotImageJob.book_id == book.id, ShotImageJob.asset_id == asset.asset_id,
        ShotImageJob.status.in_(ACTIVE_ASSET_STATUSES),
    )).one()


def _reserve_generation(session: Session, book_id: str, port: int) -> None:
    # Serialize admission with a batch's reservation of the book and port.
    session.exec(update(ShotImageConnection).where(ShotImageConnection.port == port).values(
        port=ShotImageConnection.port,
    ))
    merging = aliased(ShotMediaBatch)
    waiting_for_merge = select(merging.id).where(
        merging.book_id == ShotMediaBatch.book_id, merging.status.in_(BATCH_MERGE_STATUSES),
    ).exists()
    batch = session.exec(select(ShotMediaBatch.id).where(
        (ShotMediaBatch.status.in_(BATCH_GPU_STATUSES)
         & ((ShotMediaBatch.book_id == book_id) | (ShotMediaBatch.port == port)))
        | ((ShotMediaBatch.status == "queued")
           & ((ShotMediaBatch.book_id == book_id) | ((ShotMediaBatch.port == port) & ~waiting_for_merge))),
    )).first()
    if batch:
        raise HTTPException(409, "此视频或云端连接有排队中或进行中的批量任务。")


def _shot_references(session: Session, shot: BookShot, payload: ImageRequest):
    references = []
    missing = []
    enable_images = []
    for asset, link, image in load_references(session, shot.book_id, shot.shot_id):
        if not link.required and asset.asset_id in payload.skip_optional_assets:
            continue
        reference = {**asset.model_dump(include={"asset_id", "display_name", "variant_key"}),
                     "usage_note": link.usage_note,
                     "description": asset.reference_prompt.strip() or asset.source_note.strip()}
        if image_status(image) != "missing" and image is not None:
            reference.update(image.model_dump(include={"sha256", "workspace", "extension", "archive_name"}))
            references.append(reference)
            if not image.approved:
                enable_images.append(image)
        elif link.required:
            reference["sha256"] = ""
            references.append(reference)
            missing.append((asset, reference))
    if len(references) > MAX_REFERENCES:
        raise HTTPException(422, f"每次最多使用 {MAX_REFERENCES} 张参考图。请调整本镜头启用的参考。")
    if payload.expected_reference_hashes is not None and payload.expected_reference_hashes != [
        reference["sha256"] for reference in references if reference["sha256"]
    ]:
        raise HTTPException(409, "参考图已变化，请刷新分镜并核对后再生成。")
    return references, missing, enable_images


def enqueue(book_id: str, scope: Scope, subject_id: str, payload: ImageRequest, session: Session,
            *, batch: ShotMediaBatch | None = None):
    shot_id, asset_id = (subject_id, None) if scope == "shots" else (None, subject_id)
    book = session.get(ShotBook, book_id)
    model = BookShot if scope == "shots" else BookAsset
    subject = session.get(model, (book_id, subject_id))
    if subject is None or book is None:
        raise HTTPException(404, "镜头或参考资产不存在。")
    request_id = str(payload.request_id)
    existing = _existing_request(session, request_id, book_id, shot_id, asset_id)
    if existing:
        return {"success": True, "data": _public(existing)}
    references = []
    missing = []
    enable_images = []
    if isinstance(subject, BookShot):
        if subject.visual_source == "reuse_shot" and not subject.image_prompt.strip():
            raise HTTPException(422, f"此镜头复用 {subject.reuse_shot_id} 的图片，无需单独生成图片，可直接生成视频。")
        if not subject.image_prompt.strip():
            raise HTTPException(422, "请先保存镜头的图片生成提示词。")
        fields = subject
        references, missing, enable_images = _shot_references(session, subject, payload)
    else:
        if subject.reference_mode != "generate" or not subject.reference_prompt.strip():
            raise HTTPException(422, "该资产需要人工提供参考图。")
        fields = ShotFields(visual_description=subject.display_name, image_prompt=subject.reference_prompt)
    connection = generation_connection(session, payload.port)
    payload = payload.model_copy(update={"port": connection.port})
    if batch is None:
        _reserve_generation(session, book_id, payload.port)
    job_id = new_record_id(session, ShotImageJob)
    workspace = batch.workspace if batch else str(get_settings().workspace_dir.resolve())
    followup = "{}"
    try:
        payload = _resolve_image_workflow(payload, connection)
        workflow, output, template_hash = compile_workflow(
            payload, book, fields, job_id, references, vary_seed=True,
        )
        token = credential_store.load_secret(connection.credential_id)
        if not token:
            raise ValueError("请重新保存 ComfyUI Token。")
        if payload.workflow and len(token) >= 8 and token in payload.workflow:
            raise ValueError("请先将 Token 从工作流中移除。")
        if payload.generate_video:
            if not isinstance(subject, BookShot):
                raise ValueError("只有镜头图片可以继续生成视频。")
            followup = _new_video_job(
                session, connection, book, subject, str(uuid4()), workspace, image_job_id=job_id,
            ).model_dump_json()
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, str(exc)) from exc
    job = ShotImageJob(id=job_id, book_id=book_id, shot_id=shot_id, asset_id=asset_id, port=payload.port,
                       request_id=request_id, workflow_json=workflow, output_node=output,
                       workflow_sha256=template_hash, workspace=workspace, archive_name=book_archive_name(book), video_json=followup,
                       batch_id=batch.id if batch else None, status="queued" if batch else "pending")
    try:
        session.add(job)
        session.flush()
        for asset, reference in missing:
            # A shared asset can finish between the initial lookup and acquiring the SQLite write lock.
            current = session.get(BookAssetImage, (book_id, asset.asset_id), populate_existing=True)
            if image_status(current) != "missing" and current is not None:
                reference.update(current.model_dump(include={"sha256", "workspace", "extension", "archive_name"}))
                enable_images.append(current)
            else:
                reference["dependency_id"] = _queue_reference(session, book, asset, payload, workspace,
                                                               job.batch_id)
        for image in enable_images:
            image.approved = True
        if batch is None and any("dependency_id" in reference for reference in references):
            job.status = "waiting_references"
        job.references_json = json.dumps(references, ensure_ascii=False)
        if batch is None:
            session.commit()
        else:
            session.flush()
    except IntegrityError as exc:
        if batch is not None:
            raise
        session.rollback()
        existing = _existing_request(session, request_id, book_id, shot_id, asset_id)
        if existing:
            return {"success": True, "data": _public(existing)}
        raise HTTPException(409, "此镜头或参考资产已有待完成的生成任务。") from exc
    session.refresh(job)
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
