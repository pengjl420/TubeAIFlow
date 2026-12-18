"""Domain service for shot image/video job admission, workflow binding, and connection resolution."""

from __future__ import annotations

import hashlib
import json
from typing import Literal
from uuid import uuid4

from sqlalchemy import update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased
from sqlmodel import Session, select

from app.config import get_settings
from app.infrastructure import credential_store
from app.infrastructure.output_names import new_record_id
from app.models.shot_book import BookAsset, BookAssetImage, BookShot, ShotBook, ShotFields
from app.models.shot_image import (
    ACTIVE_ASSET_STATUSES,
    BATCH_GPU_STATUSES,
    BATCH_MERGE_STATUSES,
    ShotGenerationDefaults,
    ShotImageConnection,
    ShotImageJob,
    ShotMediaBatch,
)
from app.services import shot_image_queue
from app.services.shot_output_paths import book_archive_name
from app.services.shot_references import MAX_REFERENCES, image_status, load_references
from app.services.shot_workflows import (
    ImageRequest,
    VideoWorkflow,
    _compile_video,
    _resolve_image_workflow,
    compile_workflow,
)
from app.shared.errors import AppError

Scope = Literal["shots", "assets"]


def default_shot_connection(session: Session) -> ShotImageConnection | None:
    defaults = session.get(ShotGenerationDefaults, 1)
    return session.get(ShotImageConnection, defaults.port) if defaults and defaults.port else None


def generation_connection(session: Session, port: int | None) -> ShotImageConnection:
    connection = (
        session.get(ShotImageConnection, port)
        if port is not None
        else default_shot_connection(session)
    )
    if connection is None:
        raise AppError("SHOT_CONNECTION_MISSING", "请在云 GPU 平台保存默认 ComfyUI 连接。", status_code=422)
    return connection


def public_job(job: ShotImageJob) -> dict:
    video = job.media_kind == "video"
    media = json.loads(job.images_json)
    return {
        "id": job.id,
        "port": job.port,
        "status": job.status,
        "error": job.error,
        "prompt_id": job.prompt_id,
        "created_at": job.created_at,
        "media_kind": job.media_kind,
        "elapsed_ms": shot_image_queue.elapsed_ms(job.started_at, job.finished_at),
        "images": [] if video else media,
        "videos": media if video else [],
        "source_image_job_id": json.loads(job.video_json).get("source_image_job_id") if video else None,
        "references": [
            {
                key: value
                for key, value in reference.items()
                if key not in {"workspace", "archive_name", "extension", "node", "dependency_id", "description"}
            }
            for reference in json.loads(job.references_json)
        ],
    }


def latest_shot_image_job(session: Session, book_id: str, shot_id: str) -> ShotImageJob | None:
    return session.exec(
        select(ShotImageJob)
        .where(
            ShotImageJob.book_id == book_id,
            ShotImageJob.shot_id == shot_id,
            ShotImageJob.status == "succeeded",
            ShotImageJob.media_kind == "image",
        )
        .order_by(ShotImageJob.created_at.desc(), ShotImageJob.id)
    ).first()


def new_video_job(
    session: Session,
    connection: ShotImageConnection,
    book: ShotBook,
    shot: BookShot,
    request_id: str,
    workspace: str,
    *,
    image_job_id: str = "",
) -> ShotImageJob:
    if not connection.video_workflow_json:
        raise ValueError("请先为此连接保存图生视频工作流。")
    if not shot.motion_prompt.strip():
        raise ValueError("请先保存镜头的视频生成提示词。")
    spec = VideoWorkflow.model_validate_json(connection.video_workflow_json)
    job_id = new_record_id(session, ShotImageJob)
    while job_id == image_job_id:
        job_id = new_record_id(session, ShotImageJob)
    workflow, ltx23 = _compile_video(spec, shot.motion_prompt, job_id, shot.duration_ms, book.video_resolution)
    video: dict = {"input_node": spec.input_node}
    if ltx23:
        video["ltx23_compatibility"] = True
    return ShotImageJob(
        id=job_id,
        book_id=shot.book_id,
        shot_id=shot.shot_id,
        media_kind="video",
        port=connection.port,
        request_id=request_id,
        workspace=workspace,
        archive_name=book_archive_name(book),
        workflow_json=workflow,
        output_node=spec.output_node,
        workflow_sha256=hashlib.sha256(spec.workflow.encode()).hexdigest(),
        video_json=json.dumps(video),
    )


def _recompile_video_job(
    session: Session,
    job: ShotImageJob,
    shot: BookShot,
    spec: VideoWorkflow,
    resolution: str,
) -> None:
    workflow, ltx23 = _compile_video(spec, shot.motion_prompt, job.id, shot.duration_ms, resolution)
    job.workflow_json = workflow
    job.output_node = spec.output_node
    job.workflow_sha256 = hashlib.sha256(spec.workflow.encode()).hexdigest()
    video = json.loads(job.video_json) if job.video_json else {}
    video["input_node"] = spec.input_node
    if ltx23:
        video["ltx23_compatibility"] = True
    else:
        video.pop("ltx23_compatibility", None)
    job.video_json = json.dumps(video)
    source_id = video.get("source_image_job_id")
    if ltx23 and source_id:
        source = session.get(ShotImageJob, source_id)
        if source is not None:
            shot_image_queue.bind_video_source(job, source)


def sync_book_video_resolution(session: Session, book: ShotBook, resolution: str) -> int:
    """Recompile unsubmitted video jobs and active batch metadata to match the book's video resolution."""
    shots = {
        shot.shot_id: shot
        for shot in session.exec(select(BookShot).where(BookShot.book_id == book.id)).all()
    }
    specs: dict[int, VideoWorkflow | None] = {}

    def video_spec(port: int) -> VideoWorkflow | None:
        if port not in specs:
            connection = session.get(ShotImageConnection, port)
            specs[port] = (
                VideoWorkflow.model_validate_json(connection.video_workflow_json)
                if connection and connection.video_workflow_json
                else None
            )
        return specs[port]

    updated = 0
    pending_videos = session.exec(
        select(ShotImageJob).where(
            ShotImageJob.book_id == book.id,
            ShotImageJob.media_kind == "video",
            ShotImageJob.status.in_(("pending", "queued")),
        )
    ).all()
    for job in pending_videos:
        shot = shots.get(job.shot_id or "")
        spec = video_spec(job.port)
        if shot is None or spec is None or not shot.motion_prompt.strip():
            continue
        _recompile_video_job(session, job, shot, spec, resolution)
        updated += 1

    batches = session.exec(
        select(ShotMediaBatch).where(
            ShotMediaBatch.book_id == book.id,
            ShotMediaBatch.status.in_(("queued", "images", "videos")),
        )
    ).all()
    pre_video_batch_ids = [batch.id for batch in batches if batch.status in ("queued", "images")]
    for batch in batches:
        items = json.loads(batch.items_json)
        for item in items:
            if resolution:
                item["video_resolution"] = resolution
            else:
                item.pop("video_resolution", None)
            if batch.status in ("queued", "images") and item.get("video_job_json"):
                video_job = ShotImageJob.model_validate_json(item["video_job_json"])
                shot = shots.get(video_job.shot_id or "")
                spec = video_spec(video_job.port)
                if shot is not None and spec is not None and shot.motion_prompt.strip():
                    _recompile_video_job(session, video_job, shot, spec, resolution)
                    item["video_job_json"] = video_job.model_dump_json()
                    updated += 1
        batch.items_json = json.dumps(items, ensure_ascii=False)

    standalone_pending = ShotImageJob.batch_id.is_(None) & ShotImageJob.status.notin_(
        ("succeeded", "failed", "closed", "batch_skipped")
    )
    image_scope = (
        ShotImageJob.batch_id.in_(pre_video_batch_ids) | standalone_pending
        if pre_video_batch_ids
        else standalone_pending
    )
    followup_images = session.exec(
        select(ShotImageJob).where(
            ShotImageJob.book_id == book.id,
            ShotImageJob.media_kind == "image",
            ShotImageJob.video_json.notin_(("", "{}")),
            image_scope,
        )
    ).all()
    for image in followup_images:
        raw = json.loads(image.video_json)
        if raw.get("media_kind") != "video":
            continue
        video_job = ShotImageJob.model_validate(raw)
        shot = shots.get(video_job.shot_id or "")
        spec = video_spec(video_job.port)
        if shot is None or spec is None or not shot.motion_prompt.strip():
            continue
        _recompile_video_job(session, video_job, shot, spec, resolution)
        image.video_json = video_job.model_dump_json()
        updated += 1

    return updated


def existing_request(
    session: Session,
    request_id: str,
    book_id: str,
    shot_id: str | None,
    asset_id: str | None,
    kind: str = "image",
) -> ShotImageJob | None:
    job = session.exec(select(ShotImageJob).where(ShotImageJob.request_id == request_id)).first()
    if job and (job.book_id, job.shot_id, job.asset_id, job.media_kind) != (book_id, shot_id, asset_id, kind):
        raise AppError("SHOT_REQUEST_ID_CONFLICT", "请求 ID 已用于其他生成任务。", status_code=409)
    return job


def queue_reference(
    session: Session,
    book: ShotBook,
    asset: BookAsset,
    payload: ImageRequest,
    workspace: str,
    batch_id: str | None = None,
) -> str:
    if batch_id is not None:
        existing = session.exec(
            select(ShotImageJob.id).where(
                ShotImageJob.batch_id == batch_id,
                ShotImageJob.asset_id == asset.asset_id,
            )
        ).first()
        if existing:
            return existing
    job_id = new_record_id(session, ShotImageJob)
    prompt = asset.reference_prompt.strip() or (
        f"Create a clear reference image focused on {asset.display_name}. "
        f"Asset type: {asset.asset_type}. Variant: {asset.variant_key}.\n{asset.source_note}"
    )
    workflow, output, template_hash = compile_workflow(
        payload,
        book,
        ShotFields(visual_description=asset.display_name, image_prompt=prompt),
        job_id,
        [],
        vary_seed=True,
    )
    statement = insert(ShotImageJob).values(
        **ShotImageJob(
            id=job_id,
            book_id=book.id,
            asset_id=asset.asset_id,
            port=payload.port,
            request_id=str(uuid4()),
            workspace=workspace,
            archive_name=book_archive_name(book),
            workflow_json=workflow,
            output_node=output,
            workflow_sha256=template_hash,
            batch_id=batch_id,
            status="queued" if batch_id else "pending",
        ).model_dump()
    )
    if batch_id is not None:
        session.exec(statement)
        return job_id
    session.exec(statement.on_conflict_do_nothing())
    return session.exec(
        select(ShotImageJob.id).where(
            ShotImageJob.book_id == book.id,
            ShotImageJob.asset_id == asset.asset_id,
            ShotImageJob.status.in_(ACTIVE_ASSET_STATUSES),
        )
    ).one()


def reserve_generation(session: Session, book_id: str, port: int) -> None:
    session.exec(
        update(ShotImageConnection)
        .where(ShotImageConnection.port == port)
        .values(port=ShotImageConnection.port)
    )
    merging = aliased(ShotMediaBatch)
    waiting_for_merge = (
        select(merging.id)
        .where(merging.book_id == ShotMediaBatch.book_id, merging.status.in_(BATCH_MERGE_STATUSES))
        .exists()
    )
    batch = session.exec(
        select(ShotMediaBatch.id).where(
            (
                ShotMediaBatch.status.in_(BATCH_GPU_STATUSES)
                & ((ShotMediaBatch.book_id == book_id) | ((ShotMediaBatch.port == port)
                   & (ShotMediaBatch.status == "images") & ShotMediaBatch.paused.is_(False)))
            )
            | (
                (ShotMediaBatch.status == "queued")
                & (
                    (ShotMediaBatch.book_id == book_id)
                    | ((ShotMediaBatch.port == port) & ~waiting_for_merge & ShotMediaBatch.paused.is_(False))
                )
            )
        )
    ).first()
    if batch:
        raise AppError("SHOT_BATCH_ACTIVE", "此视频或云端连接有排队中或进行中的批量任务。", status_code=409)


def shot_references(session: Session, shot: BookShot, payload: ImageRequest):
    references = []
    missing = []
    enable_images = []
    for asset, link, image in load_references(session, shot.book_id, shot.shot_id):
        if not link.required and asset.asset_id in payload.skip_optional_assets:
            continue
        reference = {
            **asset.model_dump(include={"asset_id", "display_name", "variant_key"}),
            "usage_note": link.usage_note,
            "description": asset.reference_prompt.strip() or asset.source_note.strip(),
        }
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
        raise AppError(
            "SHOT_TOO_MANY_REFERENCES",
            f"每次最多使用 {MAX_REFERENCES} 张参考图。请调整本镜头启用的参考。",
            status_code=422,
        )
    if payload.expected_reference_hashes is not None and payload.expected_reference_hashes != [
        reference["sha256"] for reference in references if reference["sha256"]
    ]:
        raise AppError("SHOT_REFERENCES_CHANGED", "参考图已变化，请刷新分镜并核对后再生成。", status_code=409)
    return references, missing, enable_images


def enqueue(
    book_id: str,
    scope: Scope,
    subject_id: str,
    payload: ImageRequest,
    session: Session,
    *,
    batch: ShotMediaBatch | None = None,
) -> dict:
    shot_id, asset_id = (subject_id, None) if scope == "shots" else (None, subject_id)
    book = session.get(ShotBook, book_id)
    model = BookShot if scope == "shots" else BookAsset
    subject = session.get(model, (book_id, subject_id))
    if subject is None or book is None:
        raise AppError("SHOT_SUBJECT_NOT_FOUND", "镜头或参考资产不存在。", status_code=404)
    request_id = str(payload.request_id)
    existing = existing_request(session, request_id, book_id, shot_id, asset_id)
    if existing:
        return {"success": True, "data": public_job(existing)}
    references = []
    missing = []
    enable_images = []
    if isinstance(subject, BookShot):
        if subject.visual_source == "reuse_shot" and not subject.image_prompt.strip():
            raise AppError(
                "SHOT_REUSE_ONLY",
                f"此镜头复用 {subject.reuse_shot_id} 的图片，无需单独生成图片，可直接生成视频。",
                status_code=422,
            )
        if not subject.image_prompt.strip():
            raise AppError("SHOT_IMAGE_PROMPT_REQUIRED", "请先保存镜头的图片生成提示词。", status_code=422)
        fields = subject
        references, missing, enable_images = shot_references(session, subject, payload)
    else:
        if subject.reference_mode != "generate" or not subject.reference_prompt.strip():
            raise AppError("ASSET_MANUAL_REFERENCE_REQUIRED", "该资产需要人工提供参考图。", status_code=422)
        fields = ShotFields(visual_description=subject.display_name, image_prompt=subject.reference_prompt)
    connection = generation_connection(session, payload.port)
    payload = payload.model_copy(update={"port": connection.port})
    if batch is None:
        reserve_generation(session, book_id, payload.port)
    job_id = new_record_id(session, ShotImageJob)
    workspace = batch.workspace if batch else str(get_settings().workspace_dir.resolve())
    followup = "{}"
    try:
        payload = _resolve_image_workflow(payload, connection)
        workflow, output, template_hash = compile_workflow(
            payload, book, fields, job_id, references, vary_seed=True
        )
        token = credential_store.load_secret(connection.credential_id)
        if not token:
            raise ValueError("请重新保存 ComfyUI Token。")
        if payload.workflow and len(token) >= 8 and token in payload.workflow:
            raise ValueError("请先将 Token 从工作流中移除。")
        if payload.generate_video:
            if not isinstance(subject, BookShot):
                raise ValueError("只有镜头图片可以继续生成视频。")
            followup = new_video_job(
                session, connection, book, subject, str(uuid4()), workspace, image_job_id=job_id
            ).model_dump_json()
    except (ValueError, RecursionError) as exc:
        raise AppError("SHOT_WORKFLOW_INVALID", str(exc), status_code=422) from exc
    job = ShotImageJob(
        id=job_id,
        book_id=book_id,
        shot_id=shot_id,
        asset_id=asset_id,
        port=payload.port,
        request_id=request_id,
        workflow_json=workflow,
        output_node=output,
        workflow_sha256=template_hash,
        workspace=workspace,
        archive_name=book_archive_name(book),
        video_json=followup,
        batch_id=batch.id if batch else None,
        status="queued" if batch else "pending",
    )
    try:
        session.add(job)
        session.flush()
        for asset, reference in missing:
            current = session.get(BookAssetImage, (book_id, asset.asset_id), populate_existing=True)
            if image_status(current) != "missing" and current is not None:
                reference.update(
                    current.model_dump(include={"sha256", "workspace", "extension", "archive_name"})
                )
                enable_images.append(current)
            else:
                reference["dependency_id"] = queue_reference(
                    session, book, asset, payload, workspace, job.batch_id
                )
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
        existing = existing_request(session, request_id, book_id, shot_id, asset_id)
        if existing:
            return {"success": True, "data": public_job(existing)}
        raise AppError("SHOT_JOB_ALREADY_ACTIVE", "此镜头或参考资产已有待完成的生成任务。", status_code=409) from exc
    session.refresh(job)
    return {"success": True, "data": public_job(job)}
