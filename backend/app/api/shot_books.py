from contextlib import ExitStack
import json
import time
from collections import defaultdict
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from PIL import Image
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import case, delete, func, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import aliased
from sqlmodel import Session, select

from app.services.shot_generation_service import sync_book_video_resolution
from app.services.video_resolution import parse_resolution
from app.services.video_production_service import (
    ReleaseDateInput,
    set_production_release_date,
    shot_book_release_dates,
)
from app.config import get_settings
from app.database import begin_immediate, get_session
from app.infrastructure import process_runner
from app.infrastructure.atomic_files import atomic_output_path
from app.infrastructure.output_names import new_record_id, safe_file_stem
from app.integrations.comfyui import MAX_IMAGE_BYTES
from app.models.shot_book import (
    BookAsset, BookAssetImage, BookCue, BookIssue, BookShot, BookShotAsset, BookShotCue, ShotBook, ShotFields,
)
from app.models.shot_image import (
    ACTIVE_ASSET_STATUSES, BATCH_RUNNING_STATUSES, PendingExportCleanup, ShotImageJob, ShotMediaBatch,
)
from app.models.video_plan import VideoPlan
from app.models.video_production import VideoProduction
from app.models.voice_generation import VoiceGenerationTask
from app.services.shot_image_queue import cancel_remote, image_path, inspect_image, queued_batch_positions
from app.services.shot_media_delivery import merge_process_id, retry_abandoned
from app.services.shot_references import describe_asset, image_status, load_references, reference_path, store_reference
from app.services.shot_output_paths import book_archive_name, book_archive_path
from app.services.shot_book_import import MAX_FILE_SIZE, parse_shot_book
from app.shared.errors import AppError


router = APIRouter(prefix="/shot-books", tags=["shot-books"])


class BookRename(BaseModel):
    project_title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class BookBatchDelete(BaseModel):
    ids: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]] = Field(min_length=1, max_length=500)
    terminate_tasks: bool = False


def _read(file: UploadFile):
    filename = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    try:
        data = file.file.read(MAX_FILE_SIZE + 1)
        book, tables = parse_shot_book(data, filename)
        return book, tables, data
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _require(session, book_id, shot_id=None):
    model = BookShot if shot_id is not None else ShotBook
    row = session.get(model, (book_id, shot_id) if shot_id is not None else book_id)
    if row is None:
        raise HTTPException(404, "分镜不存在" if shot_id is not None else "分镜生产文档不存在")
    return row


@router.post("/preview")
def preview(file: UploadFile, session: Session = Depends(get_session)):
    book, tables, _ = _read(file)
    existing = _imported_book(session, book.id)
    return {"success": True, "data": {
        "book": existing or book,
        "shots": len(tables[BookShot]),
        "cues": len(tables[BookCue]),
        "assets": len(tables[BookAsset]),
        "warnings": len(tables[BookIssue]),
        "imported": existing is not None,
    }}


def _imported_book(session: Session, digest: str) -> ShotBook | None:
    return session.exec(select(ShotBook).where(
        (ShotBook.workbook_sha256 == digest) | (ShotBook.id == digest)
    )).first()


def _voice_tasks():
    return select(
        VoiceGenerationTask.id,
        func.coalesce(
            VoiceGenerationTask.display_name, func.nullif(VideoPlan.title, ""), VoiceGenerationTask.output_filename,
        ).label("title"),
    ).outerjoin(
        VideoPlan, VideoPlan.id == VoiceGenerationTask.plan_id,
    )


@router.get("/voice-tasks")
def list_voice_tasks(session: Session = Depends(get_session)):
    rows = session.exec(_voice_tasks().add_columns(VideoProduction).outerjoin(
        VideoProduction, VideoProduction.voice_task_id == VoiceGenerationTask.id,
    ).order_by(VoiceGenerationTask.created_at.desc(), VoiceGenerationTask.id))
    return {"success": True, "data": [
        {"id": task_id, "title": title, **({"production": production.association()} if production else {})}
        for task_id, title, production in rows
    ]}


def _import_parsed_workbook(
    session: Session,
    book: ShotBook,
    tables: dict,
    data: bytes,
    *,
    project_title: str | None = None,
    voice_task_id: str | None = None,
) -> ShotBook:
    digest = book.id
    if voice_task_id:
        begin_immediate(session)
    existing = _imported_book(session, digest)
    if existing:
        existing_id = existing.id
        session.rollback()
        return _require(session, existing_id)
    if voice_task_id:
        voice = session.exec(_voice_tasks().where(VoiceGenerationTask.id == voice_task_id)).first()
        if voice is None:
            session.rollback()
            raise HTTPException(422, "所选配音任务已不存在，请重新选择。")
        book.voice_task_id = voice.id
        book.project_title = voice.title
    if project_title is not None:
        book.project_title = project_title
    book.workbook_sha256 = digest
    while True:
        book.id = new_record_id(session, ShotBook)
        cursor = session.execute(insert(ShotBook.__table__).values(**book.model_dump()).on_conflict_do_nothing())
        if cursor.rowcount:
            break
        existing = _imported_book(session, digest)
        if existing:
            existing_id = existing.id
            session.rollback()
            return _require(session, existing_id)
    for model, rows in tables.items():
        if rows:
            session.execute(model.__table__.insert(), [{**row, "book_id": book.id} for row in rows])
    workspace = get_settings().workspace_dir
    source_name = safe_file_stem(Path(book.workbook_name).stem, "分镜工作簿") + ".xlsx"
    try:
        path = book_archive_path(workspace, book_archive_name(book), source_name)
        with atomic_output_path(path) as temporary:
            temporary.write_bytes(data)
    except (OSError, RuntimeError, ValueError) as exc:
        session.rollback()
        raise HTTPException(500, "无法归档原始工作簿，请检查工作目录。") from exc
    session.commit()
    return _require(session, book.id)


def import_workbook_bytes(
    session: Session,
    data: bytes,
    filename: str,
    *,
    project_title: str | None = None,
    voice_task_id: str | None = None,
) -> ShotBook:
    if project_title is not None:
        project_title = project_title.strip()
        if not project_title:
            raise HTTPException(422, "文档名称不能为空")
    try:
        book, tables = parse_shot_book(data, filename)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return _import_parsed_workbook(
        session,
        book,
        tables,
        data,
        project_title=project_title,
        voice_task_id=voice_task_id,
    )


@router.post("/import")
def import_book(
    file: UploadFile,
    session: Session = Depends(get_session),
    project_title: Annotated[str | None, Form()] = None,
    voice_task_id: Annotated[str | None, Form()] = None,
):
    if project_title is not None:
        project_title = project_title.strip()
        if not project_title:
            raise HTTPException(422, "文档名称不能为空")
    book, tables, data = _read(file)
    imported = _import_parsed_workbook(
        session,
        book,
        tables,
        data,
        project_title=project_title,
        voice_task_id=voice_task_id,
    )
    return {"success": True, "data": imported}


@router.get("")
def list_books(session: Session = Depends(get_session)):
    positions = queued_batch_positions()
    queued_by_book = defaultdict(list)
    queued = session.exec(select(
        positions.c.id, positions.c.book_id, positions.c.paused, positions.c.position,
    ).order_by(positions.c.position))
    for row in queued:
        queued_by_book[row.book_id].append({
            "id": row.id, "paused": row.paused, "queue_position": row.position,
        })
    candidate = aliased(ShotMediaBatch)
    dates = shot_book_release_dates()
    overview_id = (
        select(candidate.id)
        .where(candidate.book_id == ShotBook.id)
        .order_by(
            case(
                (candidate.status.in_(BATCH_RUNNING_STATUSES), 0),
                ((candidate.status == "queued") & candidate.paused.is_(False), 1),
                (candidate.status == "queued", 2),
                else_=3,
            ),
            candidate.created_at.desc(),
            candidate.id,
        )
        .limit(1)
        .scalar_subquery()
    )
    rows = session.exec(
        select(ShotBook, ShotMediaBatch.status, ShotMediaBatch.paused, dates.c.release_date,
               VoiceGenerationTask.duration)
        .select_from(ShotBook)
        .outerjoin(ShotMediaBatch, ShotMediaBatch.id == overview_id)
        .outerjoin(VoiceGenerationTask, VoiceGenerationTask.id == ShotBook.voice_task_id)
        .join(dates, dates.c.book_id == ShotBook.id)
        .order_by(ShotBook.created_at.desc(), ShotBook.id)
    )
    return {"success": True, "data": [
        {**book.model_dump(), "release_date": tag, "voice_duration": voice_duration,
         "batch_status": {"status": status, "paused": paused} if status else None,
         "queued_batches": queued_by_book.get(book.id, [])}
        for book, status, paused, tag, voice_duration in rows
    ]}


@router.get("/{book_id}")
def get_book(book_id: str, session: Session = Depends(get_session)):
    book = _require(session, book_id)
    voice = (session.exec(_voice_tasks().add_columns(VoiceGenerationTask.duration)
                          .where(VoiceGenerationTask.id == book.voice_task_id)).first()
             if book.voice_task_id else None)
    issues = session.exec(
        select(BookIssue, BookCue.cue_id)
        .outerjoin(BookCue, (BookCue.book_id == BookIssue.book_id) & (BookCue.cue_id == BookIssue.object_id))
        .where(BookIssue.book_id == book_id)
        .order_by(BookIssue.issue_order)
    )
    return {"success": True, "data": {
        "book": book,
        "voice_title": voice.title if voice else None,
        "voice_duration": voice.duration if voice else None,
        "shots": session.exec(select(BookShot).where(BookShot.book_id == book_id).order_by(BookShot.shot_order)).all(),
        "issues": [{**issue.model_dump(), "is_cue": cue_id is not None} for issue, cue_id in issues],
    }}


class VideoResolutionInput(BaseModel):
    video_resolution: str = Field(max_length=9)


@router.patch("/{book_id}/video-resolution")
def set_video_resolution(book_id: str, payload: VideoResolutionInput, session: Session = Depends(get_session)):
    try:
        parse_resolution(payload.video_resolution)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    begin_immediate(session)
    book = _require(session, book_id)
    book.video_resolution = payload.video_resolution
    try:
        sync_book_video_resolution(session, book, payload.video_resolution)
    except (ValueError, RecursionError) as exc:
        session.rollback()
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    session.refresh(book)
    return {"success": True, "data": book}


@router.patch("/{book_id}")
def rename_book(book_id: str, payload: BookRename, session: Session = Depends(get_session)):
    begin_immediate(session)
    book = _require(session, book_id)
    book.archive_name = book_archive_name(book)
    book.project_title = payload.project_title
    session.commit()
    session.refresh(book)
    return {"success": True, "data": book}


@router.patch("/{book_id}/release-date")
def update_book_release_date(book_id: str, payload: ReleaseDateInput, session: Session = Depends(get_session)):
    begin_immediate(session)
    book = _require(session, book_id)
    production = session.exec(select(VideoProduction).where(VideoProduction.book_id == book.id)).one_or_none()
    if production is None and book.voice_task_id:
        production = session.exec(select(VideoProduction).where(
            VideoProduction.voice_task_id == book.voice_task_id,
        )).one_or_none()
    if production is not None:
        set_production_release_date(session, production, payload.release_date)
    else:
        voice = session.get(VoiceGenerationTask, book.voice_task_id) if book.voice_task_id else None
        owner = voice if voice is not None else book
        owner.release_date = payload.release_date
    session.commit()
    return {"success": True, "data": {"release_date": payload.release_date}}


@router.post("/batch-delete")
def batch_delete_books(payload: BookBatchDelete, session: Session = Depends(get_session)):
    unique_ids = list(dict.fromkeys(payload.ids))
    if not payload.terminate_tasks:
        existing_ids = set(session.exec(select(ShotBook.id).where(ShotBook.id.in_(unique_ids))).all())
        if existing_ids:
            active_batches = set(session.exec(select(ShotMediaBatch.book_id).where(
                ShotMediaBatch.book_id.in_(existing_ids),
                ShotMediaBatch.status.in_(("queued", "images", "videos", "merge_pending", "merging")),
            )).all())
            active_jobs = set(session.exec(select(ShotImageJob.book_id).where(
                ShotImageJob.book_id.in_(existing_ids),
                ShotImageJob.status.in_((*ACTIVE_ASSET_STATUSES, "waiting_references")),
            )).all())
            conflicts = [book_id for book_id in unique_ids if book_id in active_batches or book_id in active_jobs]
            if conflicts:
                raise AppError(
                    "SHOT_DELETE_REQUIRES_TERMINATION",
                    "选中的分镜文档中有关联的生成任务或可重试批次，请确认是否终止后删除。",
                    status_code=409,
                    details={"book_ids": conflicts},
                )
    deleted: list[str] = []
    failed: list[dict[str, str]] = []
    unconfirmed_remote = 0
    pending_cleanup = 0
    for book_id in unique_ids:
        try:
            response = _delete_book_content(session, book_id, terminate_tasks=payload.terminate_tasks)
        except HTTPException as exc:
            session.rollback()
            detail = exc.detail if isinstance(exc.detail, dict) else {}
            if exc.status_code == 409 and detail.get("code") == "SHOT_DELETE_REQUIRES_TERMINATION" and not deleted:
                raise AppError(
                    "SHOT_DELETE_REQUIRES_TERMINATION",
                    str(detail.get("error") or "选中的分镜文档中有关联的生成任务或可重试批次，请确认是否终止后删除。"),
                    status_code=409,
                    details={"book_ids": [book_id]},
                ) from exc
            failed.append({"id": book_id, "error": str(detail.get("error") or exc.detail)})
            continue
        deleted.append(book_id)
        data = response.get("data")
        if isinstance(data, dict):
            unconfirmed_remote += int(data.get("unconfirmed_remote") or 0)
            pending_cleanup += int(data.get("pending_cleanup") or 0)
    return {"success": True, "data": {
        "deleted": deleted,
        "failed": failed,
        "unconfirmed_remote": unconfirmed_remote,
        "pending_cleanup": pending_cleanup,
    }}


@router.delete("/{book_id}")
def delete_book(book_id: str, terminate_tasks: bool = False, session: Session = Depends(get_session)):
    return _delete_book_content(session, book_id, terminate_tasks=terminate_tasks)


@router.delete("/{book_id}/shots/{shot_id}")
def delete_shot(book_id: str, shot_id: str, terminate_tasks: bool = False, session: Session = Depends(get_session)):
    return _delete_book_content(session, book_id, shot_id, terminate_tasks=terminate_tasks)


def _delete_book_content(session: Session, book_id: str, shot_id: str | None = None, *, terminate_tasks: bool):
    # Serialize the dependency checks and deletion with queue writes.
    begin_immediate(session)
    target = _require(session, book_id, shot_id)
    if shot_id is not None:
        reused_by = session.exec(select(BookShot.shot_id).where(
            BookShot.book_id == book_id, BookShot.reuse_shot_id == shot_id,
        ).order_by(BookShot.shot_order)).first()
        if reused_by:
            raise HTTPException(409, f"镜头 {reused_by} 正在复用此镜头，请先删除复用镜头。")
    statuses = ("queued", "images", "videos", "merge_pending", "merging", "merge_failed")
    if shot_id is None:
        statuses += ("succeeded",)
    batches = session.exec(select(ShotMediaBatch).where(
        ShotMediaBatch.book_id == book_id,
        ShotMediaBatch.status.in_(statuses),
    )).all()
    if shot_id is not None:
        batches = [batch for batch in batches if any(item["shot_id"] == shot_id for item in json.loads(batch.items_json))]
    cached = [batch for batch in batches if batch.status in ("merge_failed", "merge_pending", "merging", "succeeded")]
    if shot_id is None:
        batches = [batch for batch in batches if batch.status not in ("merge_failed", "succeeded")]
    abandoned = [batch.id for batch in cached]
    batch_ids = [batch.id for batch in batches]
    jobs = select(ShotImageJob.id, ShotImageJob.port, ShotImageJob.prompt_id, ShotImageJob.status).where(
        ShotImageJob.book_id == book_id,
        ShotImageJob.status.in_((*ACTIVE_ASSET_STATUSES, "waiting_references")),
    )
    if shot_id is not None:
        jobs = jobs.where((ShotImageJob.shot_id == shot_id) | ShotImageJob.batch_id.in_(batch_ids))
    active_jobs = session.exec(jobs).all()
    if (batches or active_jobs) and not terminate_tasks:
        raise HTTPException(409, {
            "code": "SHOT_DELETE_REQUIRES_TERMINATION",
            "error": "此分镜有关联的生成任务或可重试批次，请确认是否终止后删除。",
        })

    merging = [batch.id for batch in batches if batch.status == "merging"]
    if shot_id is not None and batch_ids:
        now = time.time()
        session.exec(update(ShotMediaBatch).where(ShotMediaBatch.id.in_(batch_ids)).values(
            status="cancelled", paused=False, finished_at=now, error="用户终止批次并删除了其中的镜头。",
        ))
        session.exec(update(ShotImageJob).where(
            ShotImageJob.batch_id.in_(batch_ids),
            ShotImageJob.status.in_((*ACTIVE_ASSET_STATUSES, "waiting_references", "queued")),
        ).values(status="closed", finished_at=now, error="用户终止了批量生成。"))

    for model in (ShotImageJob, BookShotAsset, BookShotCue, BookIssue):
        statement = delete(model).where(model.book_id == book_id)
        if shot_id is not None:
            subject = BookIssue.object_id if model is BookIssue else model.shot_id
            statement = statement.where(subject == shot_id)
        session.exec(statement)
    if shot_id is None:
        for model in (ShotMediaBatch, BookAssetImage, BookAsset, BookCue, BookShot):
            session.exec(delete(model).where(model.book_id == book_id))
    session.delete(target)
    for batch in cached:
        session.add(PendingExportCleanup(id=batch.id, book_id=batch.book_id, workspace=batch.workspace,
                                         archive_name=batch.archive_name))
    # Commit deletion and signal cancellation before a worker can replace the MP4.
    with ExitStack() as guards:
        for batch_id in sorted(merging):
            guards.enter_context(process_runner.publication_lock(merge_process_id(batch_id)))
        session.commit()
        for batch_id in merging:
            process_runner.cancel(merge_process_id(batch_id))
    # A paired image prompt belongs to two shots in the same terminated batch.
    targets = {(job.port, job.prompt_id) for job in active_jobs
               if job.prompt_id and job.status in ("remote", "waiting_remote")}
    unconfirmed = sum(job.status in ("submitting", "submission_unknown") or
                      (not job.prompt_id and job.status in ("remote", "waiting_remote")) for job in active_jobs)
    unconfirmed += sum(not cancel_remote(session, port, prompt) for port, prompt in targets)
    pending = retry_abandoned(session, abandoned) if abandoned else 0
    result = {"unconfirmed_remote": unconfirmed}
    if pending:
        result["pending_cleanup"] = pending
    return {"success": True, "data": result if terminate_tasks or pending else True}


ASSETS = "/{book_id}/assets"


def _require_asset(session: Session, book_id: str, asset_id: str) -> BookAsset:
    asset = session.get(BookAsset, (book_id, asset_id))
    if asset is None:
        raise HTTPException(404, "参考资产不存在。")
    return asset


@router.get(ASSETS)
def list_assets(book_id: str, session: Session = Depends(get_session)):
    _require(session, book_id)
    images = {image.asset_id: image for image in session.exec(
        select(BookAssetImage).where(BookAssetImage.book_id == book_id)
    )}
    dependencies: dict[str, list[str]] = {}
    for link in session.exec(select(BookShotAsset).where(BookShotAsset.book_id == book_id)):
        if link.required:
            dependencies.setdefault(link.asset_id, []).append(link.shot_id)
    assets = session.exec(select(BookAsset).where(BookAsset.book_id == book_id).order_by(BookAsset.asset_id))
    return {"success": True, "data": [
        {**describe_asset(asset, images.get(asset.asset_id)), "required_by": sorted(dependencies.get(asset.asset_id, []))}
        for asset in assets
    ]}


def _save_reference(session: Session, asset: BookAsset, data: bytes) -> dict:
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(422, "参考图不能超过 32 MB。")
    try:
        extension, _, _ = inspect_image(data)
    except (OSError, ValueError, Image.DecompressionBombWarning, Image.DecompressionBombError) as exc:
        raise HTTPException(422, "请使用不超过 2400 万像素的静态 PNG、JPEG 或 WebP 图片。") from exc
    workspace = str(get_settings().workspace_dir.resolve())
    store_reference(session, asset.book_id, asset.asset_id, workspace, data, extension,
                    book_archive_name(_require(session, asset.book_id)))
    session.commit()
    return {"success": True, "data": describe_asset(asset, session.get(BookAssetImage, (asset.book_id, asset.asset_id)))}


@router.put(ASSETS + "/{asset_id}/image")
def upload_reference(book_id: str, asset_id: str, file: UploadFile, session: Session = Depends(get_session)):
    return _save_reference(session, _require_asset(session, book_id, asset_id), file.file.read(MAX_IMAGE_BYTES + 1))


class GeneratedReference(BaseModel):
    job_id: str
    filename: str


@router.post(ASSETS + "/{asset_id}/image/from-job")
def select_generated_reference(book_id: str, asset_id: str, payload: GeneratedReference,
                               session: Session = Depends(get_session)):
    asset = _require_asset(session, book_id, asset_id)
    job = session.get(ShotImageJob, payload.job_id)
    if job is None or (job.book_id, job.asset_id) != (book_id, asset_id) or job.status != "succeeded":
        raise HTTPException(404, "资产出图任务不存在。")
    if not any(image["filename"] == payload.filename for image in json.loads(job.images_json)):
        raise HTTPException(404, "生成图片不存在。")
    path = image_path(job, payload.filename)
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_IMAGE_BYTES + 1)
    except OSError as exc:
        raise HTTPException(404, "本地图片已移除。") from exc
    return _save_reference(session, asset, data)


class Approval(BaseModel):
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


@router.post(ASSETS + "/{asset_id}/image/approve")
def approve_reference(book_id: str, asset_id: str, payload: Approval, session: Session = Depends(get_session)):
    asset = _require_asset(session, book_id, asset_id)
    image = session.get(BookAssetImage, (book_id, asset_id))
    if image_status(image) == "missing" or image.sha256 != payload.sha256:
        raise HTTPException(409, "待审核图片已变化或丢失，请刷新后重试。")
    result = session.exec(update(BookAssetImage).where(
        BookAssetImage.book_id == book_id, BookAssetImage.asset_id == asset_id, BookAssetImage.sha256 == payload.sha256,
    ).values(approved=True))
    if not result.rowcount:
        raise HTTPException(409, "待审核图片已变化，请刷新后重试。")
    session.commit()
    return {"success": True, "data": describe_asset(asset, session.get(BookAssetImage, (book_id, asset_id)))}


@router.get(ASSETS + "/{asset_id}/image/{sha256}")
def get_reference_image(book_id: str, asset_id: str, sha256: str, session: Session = Depends(get_session)):
    image = session.get(BookAssetImage, (book_id, asset_id))
    if image is None or image.sha256 != sha256 or image_status(image) == "missing":
        raise HTTPException(404, "参考图不存在。")
    return FileResponse(reference_path(image.workspace, book_id, sha256, image.extension, image.archive_name),
                        headers={"X-Content-Type-Options": "nosniff"})


class ReferenceRequirement(BaseModel):
    required: bool


@router.put("/{book_id}/shots/{shot_id}/references/{asset_id}")
def set_reference_requirement(book_id: str, shot_id: str, asset_id: str, payload: ReferenceRequirement,
                              session: Session = Depends(get_session)):
    link = session.get(BookShotAsset, (book_id, shot_id, asset_id))
    if link is None:
        raise HTTPException(404, "镜头参考关联不存在。")
    link.required = payload.required
    session.add(link)
    session.commit()
    return {"success": True, "data": link.required}


@router.get("/{book_id}/shots/{shot_id}")
def get_shot(book_id: str, shot_id: str, session: Session = Depends(get_session)):
    shot = _require(session, book_id, shot_id)
    cues = session.exec(select(BookCue).join(BookShotCue).where(
        BookShotCue.book_id == book_id, BookShotCue.shot_id == shot_id,
    ).order_by(BookCue.cue_order)).all()
    references = load_references(session, book_id, shot_id)
    return {"success": True, "data": {
        "shot": shot, "cues": cues,
        "references": [
            {**describe_asset(asset, image), "usage_note": link.usage_note, "required": link.required}
            for asset, link, image in references
        ],
    }}


@router.put("/{book_id}/shots/{shot_id}")
def update_shot(book_id: str, shot_id: str, payload: ShotFields, session: Session = Depends(get_session)):
    shot = _require(session, book_id, shot_id)
    values = payload.model_dump()
    if any(len(value) > 32767 for value in values.values()):
        raise HTTPException(422, "每项内容最多支持 32,767 字符")
    if not payload.visual_description.strip():
        raise HTTPException(422, "画面描述不能为空")
    if shot.visual_source == "generate_image" and not payload.image_prompt.strip():
        raise HTTPException(422, "生成图片镜头必须填写正向提示词")
    if shot.visual_source == "source_asset" and not payload.review_note.strip():
        raise HTTPException(422, "外部素材镜头必须填写审核备注")
    shot.sqlmodel_update(values)
    session.add(shot)
    session.commit()
    session.refresh(shot)
    return {"success": True, "data": shot}
