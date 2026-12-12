import json
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, StringConstraints
from sqlalchemy import delete, func
from sqlalchemy.orm import load_only
from sqlmodel import Session, select

from app.database import get_session
from app.infrastructure.output_names import new_record_id
from app.models.shot_book import ShotBook
from app.models.shot_image import ShotImageJob, ShotMediaBatch
from app.models.video_production import VideoProduction, VideoProductionEvent
from app.models.voice_generation import VoiceGenerationTask
from app.services.youtube_download import parse_video_id
from app.shared.release_date import ReleaseDate
from app.shared.time import utc_now_iso

router = APIRouter(prefix="/video-productions", tags=["video-productions"])
Stage = Literal["voice", "excel", "batch", "edit", "upload"]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
STAGES: tuple[Stage, ...] = ("voice", "excel", "batch", "edit", "upload")


class ProductionInput(BaseModel):
    title: Title
    voice_task_id: str | None = None
    book_id: str | None = None
    batch_id: str | None = None


class ProgressInput(BaseModel):
    stage: Stage
    status: Literal["waiting", "running", "completed"]
    started_at: datetime | None = None
    finished_at: datetime | None = None
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] = ""


class PublishInput(BaseModel):
    url: Annotated[str, StringConstraints(max_length=2048)] = ""


class ReleaseDateInput(BaseModel):
    release_date: ReleaseDate | None


def _timestamp(value: float) -> str | None:
    return datetime.fromtimestamp(value, UTC).isoformat() if value else None


def _stage(status="waiting", *, source="manual", started_at=None, finished_at=None, detail=None, error=None):
    return dict(status=status, source=source, started_at=started_at, finished_at=finished_at,
                detail=detail, error=error)


def _audio(task: VoiceGenerationTask) -> dict:
    return _stage(task.status, source="auto", started_at=task.started_at, finished_at=task.finished_at,
                  error=task.error_message)


def _batch(batch: ShotMediaBatch, started_at: str | None) -> dict:
    return _stage(
        "paused" if batch.paused else {
            "images": "running", "videos": "running", "merge_pending": "running", "merging": "running",
            "succeeded": "completed", "merge_failed": "failed", "batch_skipped": "cancelled",
        }.get(batch.status, batch.status),
        source="auto", started_at=started_at, finished_at=_timestamp(batch.finished_at),
        detail=batch.status, error=batch.error,
    )


def _project(record, voice, book, batch, batch_start=None) -> dict:
    manual = json.loads(record.manual_json)
    stages = {key: {**_stage(), **manual.get(key, {})} for key in STAGES}
    if voice:
        stages["voice"] = _audio(voice)
    if book:
        stages["excel"] = _stage("completed", source="auto", started_at=stages["excel"]["started_at"],
                                 finished_at=book.created_at, detail="imported")
    if batch:
        stages["batch"] = _batch(batch, batch_start)
    for key, source, source_id in (
        ("voice", voice, record.voice_task_id), ("excel", book, record.book_id), ("batch", batch, record.batch_id),
    ):
        if source_id and not source:
            stages[key] = _stage("failed", source="auto", error="关联记录已删除，请编辑关联")
    # Imported projects can enter the workflow after upstream work has already happened.
    if book and not record.voice_task_id and "voice" not in manual:
        stages["voice"] = _stage("completed", detail="imported_history")
    if record.published_at or record.youtube_url:
        stages["upload"].update(status="completed", finished_at=record.published_at)
    # Reopened publications resume at export even when older records lack upstream progress.
    candidates = STAGES[3:] if manual.get("publication_reopened") else STAGES
    active = "upload" if record.published_at or record.youtube_url else next(
        (key for key in candidates if stages[key]["status"] != "completed"), "upload",
    )
    state = stages[active]["status"]
    overall = (
        "published" if record.published_at or record.youtube_url else "attention" if state in {"paused", "failed", "cancelled"}
        else "waiting" if state == "waiting" else "running"
    )
    previous_index = STAGES.index(active) - 1
    waiting_since = (stages[STAGES[previous_index]]["finished_at"] if previous_index >= 0 else record.created_at)
    return {
        **record.model_dump(exclude={"manual_json"}),
        "stages": stages, "active_stage": active, "status": overall, "waiting_since": waiting_since,
        "voice_duration": voice.duration if voice else None,
        "voice_available": voice is not None, "book_available": book is not None, "batch_available": batch is not None,
    }


def _query():
    return (
        select(VideoProduction, VoiceGenerationTask, ShotBook, ShotMediaBatch)
        .select_from(VideoProduction)
        .options(load_only(VoiceGenerationTask.status, VoiceGenerationTask.started_at,
                           VoiceGenerationTask.finished_at, VoiceGenerationTask.error_message,
                           VoiceGenerationTask.duration),
                 load_only(ShotBook.created_at),
                 load_only(ShotMediaBatch.status, ShotMediaBatch.paused, ShotMediaBatch.finished_at,
                           ShotMediaBatch.error))
        .outerjoin(VoiceGenerationTask, VoiceGenerationTask.id == VideoProduction.voice_task_id)
        .outerjoin(ShotBook, ShotBook.id == VideoProduction.book_id)
        .outerjoin(ShotMediaBatch, ShotMediaBatch.id == VideoProduction.batch_id)
    )


def _entry(session: Session, production_id: str) -> dict:
    row = session.exec(_query().where(VideoProduction.id == production_id)).one()
    record, _, _, batch = row
    progress = None
    batch_start = _batch_start(session, batch) if batch else None
    if batch:
        items = json.loads(batch.items_json)
        jobs = dict(session.exec(select(ShotImageJob.id, ShotImageJob.status).where(
            ShotImageJob.batch_id == batch.id,
        )).all())
        progress = {
            "total": len(items),
            "images": sum(jobs.get(item.get("image_id")) == "succeeded" for item in items),
            "videos": sum(jobs.get(item.get("video_id")) == "succeeded" for item in items),
        }
    events = session.exec(select(VideoProductionEvent).where(
        VideoProductionEvent.production_id == record.id,
    ).order_by(VideoProductionEvent.id.desc())).all()
    return {**_project(*row, batch_start), "batch_progress": progress, "events": events}


def _batch_start(session: Session, batch: ShotMediaBatch) -> str | None:
    start = session.exec(select(func.min(ShotImageJob.started_at)).where(
        ShotImageJob.batch_id == batch.id, ShotImageJob.started_at > 0,
    )).one()
    return _timestamp(start or 0)


def _get(session: Session, production_id: str) -> VideoProduction:
    record = session.get(VideoProduction, production_id)
    if record is None:
        raise HTTPException(404, "视频制作记录不存在")
    return record


def _event(session: Session, record: VideoProduction, stage: str, action: str, note: str = "") -> None:
    record.updated_at = utc_now_iso()
    session.add(VideoProductionEvent(production_id=record.id, stage=stage, action=action, source="manual", note=note))


def set_production_release_date(session: Session, record: VideoProduction, value: str | None) -> None:
    if record.release_date != value:
        record.release_date = value
        _event(session, record, "", "release_date_updated", value or "已清除发布日期")


def _set_links(session: Session, record: VideoProduction, payload: ProductionInput) -> None:
    voice = session.get(VoiceGenerationTask, payload.voice_task_id) if payload.voice_task_id else None
    book = session.get(ShotBook, payload.book_id) if payload.book_id else None
    batch = session.get(ShotMediaBatch, payload.batch_id) if payload.batch_id else None
    if any((key and not item) for key, item in (
        (payload.voice_task_id, voice), (payload.book_id, book), (payload.batch_id, batch),
    )):
        raise HTTPException(422, "选择的配音任务、分镜或批次已不存在")
    if batch and (not book or batch.book_id != book.id):
        raise HTTPException(422, "请选择该批次所属的分镜文档")
    if voice and book and book.voice_task_id and book.voice_task_id != voice.id:
        raise HTTPException(422, "该分镜已关联其他配音任务")
    voice_id = payload.voice_task_id or (book.voice_task_id if book else None)
    for field, value in (
        (VideoProduction.voice_task_id, voice_id),
        (VideoProduction.book_id, payload.book_id),
        (VideoProduction.batch_id, payload.batch_id),
    ):
        if value and session.exec(select(VideoProduction.id).where(
            field == value, VideoProduction.id != record.id,
        )).first():
            raise HTTPException(409, "选择的配音任务、分镜或批次已关联到另一支视频")
    record.title = payload.title
    if record.release_date is None and voice_id and voice_id != record.voice_task_id:
        linked_voice = voice or session.get(VoiceGenerationTask, voice_id)
        if linked_voice:
            record.release_date = linked_voice.release_date
    if record.release_date is None and book and book.id != record.book_id and not voice_id:
        record.release_date = book.release_date
    record.voice_task_id = voice_id
    record.book_id = payload.book_id
    record.batch_id = payload.batch_id


@router.get("")
def list_productions(session: Session = Depends(get_session)) -> dict:
    rows = session.exec(_query().order_by(VideoProduction.updated_at.desc(), VideoProduction.id)).all()
    starts = {}
    if any(row[0].batch_id for row in rows):
        linked_batches = select(VideoProduction.batch_id).where(VideoProduction.batch_id.is_not(None))
        starts = dict(session.exec(
            select(ShotImageJob.batch_id, func.min(ShotImageJob.started_at))
            .where(ShotImageJob.batch_id.in_(linked_batches), ShotImageJob.started_at > 0)
            .group_by(ShotImageJob.batch_id)
        ).all())
    return {"success": True, "data": [_project(*row, _timestamp(starts.get(row[0].batch_id, 0))) for row in rows]}


@router.get("/{production_id}")
def get_production(production_id: str, session: Session = Depends(get_session)) -> dict:
    _get(session, production_id)
    return {"success": True, "data": _entry(session, production_id)}


@router.post("", status_code=201)
def create_production(payload: ProductionInput, session: Session = Depends(get_session)) -> dict:
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    record = VideoProduction(id=new_record_id(session, VideoProduction), title=payload.title)
    _set_links(session, record, payload)
    session.add(record)
    session.flush()
    _event(session, record, "", "created")
    session.commit()
    return {"success": True, "data": _entry(session, record.id)}


@router.put("/{production_id}/links")
def update_links(production_id: str, payload: ProductionInput, session: Session = Depends(get_session)) -> dict:
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    record = _get(session, production_id)
    _set_links(session, record, payload)
    _event(session, record, "", "linked", " / ".join(filter(None, [
        record.voice_task_id, record.book_id, record.batch_id,
    ])))
    session.commit()
    return {"success": True, "data": _entry(session, production_id)}


@router.patch("/{production_id}/release-date")
def update_release_date(production_id: str, payload: ReleaseDateInput, session: Session = Depends(get_session)) -> dict:
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    record = _get(session, production_id)
    set_production_release_date(session, record, payload.release_date)
    session.commit()
    return {"success": True, "data": _entry(session, production_id)}


@router.patch("/{production_id}/progress")
def update_progress(production_id: str, payload: ProgressInput, session: Session = Depends(get_session)) -> dict:
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    record = _get(session, production_id)
    if record.published_at or record.youtube_url:
        raise HTTPException(409, "请先撤销上传标记，再调整制作进度")
    linked = {"voice": record.voice_task_id, "excel": record.book_id, "batch": record.batch_id}
    if linked.get(payload.stage):
        raise HTTPException(409, "该环节由关联记录同步")
    if payload.stage == "upload" and payload.status == "completed":
        raise HTTPException(422, "请使用上传标记按钮确认发布")
    now = utc_now_iso()
    manual = json.loads(record.manual_json)
    previous = manual.get(payload.stage, {})
    if any(value and value.utcoffset() is None for value in (payload.started_at, payload.finished_at)):
        raise HTTPException(422, "开始和完成时间必须包含时区")
    started = payload.started_at.astimezone(UTC).isoformat() if payload.started_at else previous.get("started_at")
    finished = None
    if payload.status == "waiting":
        started = None
    elif payload.status == "running":
        started = started or now
    else:
        finished = payload.finished_at.astimezone(UTC).isoformat() if payload.finished_at else now
    if started and finished and datetime.fromisoformat(finished) < datetime.fromisoformat(started):
        raise HTTPException(422, "完成时间不能早于开始时间")
    manual[payload.stage] = _stage(payload.status, started_at=started, finished_at=finished, detail=payload.note or None)
    record.manual_json = json.dumps(manual, ensure_ascii=False)
    _event(session, record, payload.stage, payload.status, payload.note)
    session.commit()
    return {"success": True, "data": _entry(session, production_id)}


@router.put("/{production_id}/publication")
def publish(production_id: str, payload: PublishInput, session: Session = Depends(get_session)) -> dict:
    try:
        video_id = parse_video_id(payload.url.strip()) if payload.url.strip() else None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    record = _get(session, production_id)
    url = f"https://www.youtube.com/watch?v={video_id}" if video_id else record.youtube_url
    if not record.published_at or url != record.youtube_url:
        action = "youtube_link_updated" if record.published_at or record.youtube_url else "published"
        record.youtube_url = url
        record.published_at = record.published_at or utc_now_iso()
        _event(session, record, "upload", action, url or "")
        session.commit()
    return {"success": True, "data": _entry(session, production_id)}


@router.delete("/{production_id}")
def delete_production(production_id: str, session: Session = Depends(get_session)) -> dict:
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    record = _get(session, production_id)
    session.execute(delete(VideoProductionEvent).where(VideoProductionEvent.production_id == production_id))
    session.delete(record)
    session.commit()
    return {"success": True, "data": None}


@router.delete("/{production_id}/publication")
def undo_publication(production_id: str, session: Session = Depends(get_session)) -> dict:
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    record = _get(session, production_id)
    if record.published_at or record.youtube_url:
        _event(session, record, "upload", "unpublished", record.youtube_url or "")
        manual = json.loads(record.manual_json)
        for stage in ("edit", "upload"):
            manual.pop(stage, None)
        manual["publication_reopened"] = True
        record.manual_json = json.dumps(manual, ensure_ascii=False)
        record.youtube_url = None
        record.published_at = None
        session.commit()
    return {"success": True, "data": _entry(session, production_id)}

