"""Domain service for video production stage projection, linking, and lifecycle."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import case, delete, func
from sqlalchemy.orm import aliased, load_only
from sqlalchemy.orm import defer
from sqlmodel import Session, select

from app.database import begin_immediate
from app.infrastructure.output_names import new_record_id
from app.models.shot_book import ShotBook
from app.models.shot_image import ShotImageJob, ShotMediaBatch
from app.models.storyboard_task import StoryboardGenerationTask
from app.models.video_production import VideoProduction, VideoProductionEvent
from app.models.voice_generation import VoiceGenerationTask
from app.services.youtube_download import parse_video_id
from app.shared.errors import AppError
from app.shared.release_date import ReleaseDate
from app.shared.time import utc_now_iso

Stage = Literal["voice", "excel", "batch", "edit", "upload"]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
STAGES: tuple[Stage, ...] = ("voice", "excel", "batch", "edit", "upload")


class ProductionInput(BaseModel):
    title: Title
    voice_task_id: str | None = None
    book_id: str | None = None
    batch_id: str | None = None


class BatchDeleteInput(BaseModel):
    ids: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]] = Field(min_length=1, max_length=500)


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


def _stage(
    status: str = "waiting",
    *,
    source: str = "manual",
    started_at=None,
    finished_at=None,
    detail=None,
    error=None,
) -> dict:
    return dict(
        status=status,
        source=source,
        started_at=started_at,
        finished_at=finished_at,
        detail=detail,
        error=error,
    )


def _audio_stage(task: VoiceGenerationTask) -> dict:
    return _stage(
        task.status,
        source="auto",
        started_at=task.started_at,
        finished_at=task.finished_at,
        error=task.error_message,
    )


def _batch_stage(batch: ShotMediaBatch, started_at: str | None) -> dict:
    return _stage(
        "paused" if batch.paused else {
            "images": "running",
            "videos": "running",
            "merge_pending": "running",
            "merging": "running",
            "succeeded": "completed",
            "merge_failed": "failed",
            "batch_skipped": "cancelled",
        }.get(batch.status, batch.status),
        source="auto",
        started_at=started_at,
        finished_at=_timestamp(batch.finished_at),
        detail=batch.status,
        error=batch.error,
    )


def _storyboard_stage(task: StoryboardGenerationTask) -> dict:
    if task.status == "stage1_queued":
        return _stage("queued", source="auto", detail="storyboard_stage1_queued")
    if task.status in ("stage1_running", "stage1_validating"):
        return _stage(
            "running",
            source="auto",
            started_at=task.started_at,
            detail=f"storyboard_{task.status}",
        )
    if task.status == "stage1_ready":
        return _stage(
            "waiting",
            source="auto",
            started_at=task.started_at,
            detail="storyboard_stage1_ready",
        )
    if task.status == "queued":
        return _stage("queued", source="auto", detail="storyboard_queued")
    if task.status == "running":
        return _stage(
            "running",
            source="auto",
            started_at=task.started_at,
            detail="storyboard_running",
        )
    if task.status == "needs_review":
        return _stage(
            "failed",
            source="auto",
            started_at=task.started_at,
            finished_at=task.finished_at,
            detail="storyboard_needs_review",
            error=task.error_message or (
                f"AI 分镜有 {task.error_count} 个 QA 错误，待人工确认导入"
                if task.error_count > 0
                else "AI 分镜已生成，待人工确认导入"
            ),
        )
    if task.status == "cancelled":
        return _stage(
            "cancelled",
            source="auto",
            started_at=task.started_at,
            finished_at=task.finished_at,
            detail="storyboard_cancelled",
        )
    if task.status == "succeeded":
        return _stage(
            "waiting",
            source="auto",
            started_at=task.started_at,
            finished_at=task.finished_at,
            detail="storyboard_succeeded",
        )
    return _stage(
        "failed",
        source="auto",
        started_at=task.started_at,
        finished_at=task.finished_at,
        detail="storyboard_failed",
        error=task.error_message or "AI 分镜生成失败",
    )


def project_production(
    record,
    voice,
    book,
    batch,
    batch_start: str | None = None,
    storyboard_task: StoryboardGenerationTask | None = None,
) -> dict:
    manual = json.loads(record.manual_json)
    stages = {key: {**_stage(), **manual.get(key, {})} for key in STAGES}
    if voice:
        stages["voice"] = _audio_stage(voice)
    if book:
        stages["excel"] = _stage(
            "completed",
            source="auto",
            started_at=stages["excel"]["started_at"] or (storyboard_task.started_at if storyboard_task else None),
            finished_at=book.created_at,
            detail="imported",
        )
    elif storyboard_task and not record.book_id and storyboard_task.status != "succeeded":
        manual_excel_status = (manual.get("excel") or {}).get("status")
        has_manual_excel = bool(manual_excel_status and manual_excel_status != "waiting")
        if storyboard_task.status in {
            "stage1_queued",
            "stage1_running",
            "stage1_validating",
            "stage1_ready",
            "queued",
            "running",
            "needs_review",
        } or not has_manual_excel:
            stages["excel"] = _storyboard_stage(storyboard_task)
    if batch:
        stages["batch"] = _batch_stage(batch, batch_start)
    for key, source, source_id in (
        ("voice", voice, record.voice_task_id),
        ("excel", book, record.book_id),
        ("batch", batch, record.batch_id),
    ):
        if source_id and not source:
            stages[key] = _stage("failed", source="auto", error="关联记录已删除，请编辑关联")
    if book and not record.voice_task_id and "voice" not in manual:
        stages["voice"] = _stage("completed", detail="imported_history")
    if record.published_at or record.youtube_url:
        stages["upload"].update(status="completed", finished_at=record.published_at)
    candidates = STAGES[3:] if manual.get("publication_reopened") else STAGES
    active = (
        "upload"
        if record.published_at or record.youtube_url
        else next((key for key in candidates if stages[key]["status"] != "completed"), "upload")
    )
    state = stages[active]["status"]
    overall = (
        "published"
        if record.published_at or record.youtube_url
        else "attention"
        if state in {"paused", "failed", "cancelled"}
        else "waiting"
        if state == "waiting"
        else "running"
    )
    previous_index = STAGES.index(active) - 1
    waiting_since = (
        stages[STAGES[previous_index]]["finished_at"] if previous_index >= 0 else record.created_at
    )
    return {
        **record.model_dump(exclude={"manual_json"}),
        "stages": stages,
        "active_stage": active,
        "status": overall,
        "waiting_since": waiting_since,
        "voice_duration": voice.duration if voice else None,
        "voice_available": voice is not None,
        "book_available": book is not None,
        "batch_available": batch is not None,
        "storyboard_task_id": storyboard_task.id if storyboard_task else None,
        "storyboard_progress": (
            {
                "completed": storyboard_task.completed_batches,
                "total": storyboard_task.total_batches,
                "error_count": storyboard_task.error_count,
                "warning_count": storyboard_task.warning_count,
                "status": storyboard_task.status,
            }
            if storyboard_task
            else None
        ),
    }


def _production_query():
    return (
        select(VideoProduction, VoiceGenerationTask, ShotBook, ShotMediaBatch)
        .select_from(VideoProduction)
        .options(
            load_only(
                VoiceGenerationTask.status,
                VoiceGenerationTask.started_at,
                VoiceGenerationTask.finished_at,
                VoiceGenerationTask.error_message,
                VoiceGenerationTask.duration,
            ),
            load_only(ShotBook.created_at),
            load_only(
                ShotMediaBatch.status,
                ShotMediaBatch.paused,
                ShotMediaBatch.finished_at,
                ShotMediaBatch.error,
            ),
        )
        .outerjoin(VoiceGenerationTask, VoiceGenerationTask.id == VideoProduction.voice_task_id)
        .outerjoin(ShotBook, ShotBook.id == VideoProduction.book_id)
        .outerjoin(ShotMediaBatch, ShotMediaBatch.id == VideoProduction.batch_id)
    )


def _batch_start(session: Session, batch: ShotMediaBatch) -> str | None:
    start = session.exec(
        select(func.min(ShotImageJob.started_at)).where(
            ShotImageJob.batch_id == batch.id,
            ShotImageJob.started_at > 0,
        )
    ).one()
    return _timestamp(start or 0)


def _latest_storyboard_tasks(session: Session, voice_task_ids: set[str]) -> dict[str, StoryboardGenerationTask]:
    if not voice_task_ids:
        return {}
    rows = session.exec(
        select(StoryboardGenerationTask)
        .options(
            defer(StoryboardGenerationTask.logs_json),
            defer(StoryboardGenerationTask.result_json),
            defer(StoryboardGenerationTask.stage1_summary_json),
            defer(StoryboardGenerationTask.options_json),
        )
        .where(StoryboardGenerationTask.voice_task_id.in_(voice_task_ids))
        .order_by(StoryboardGenerationTask.created_at.desc(), StoryboardGenerationTask.id.desc())
    ).all()
    latest: dict[str, StoryboardGenerationTask] = {}
    for item in rows:
        if item.voice_task_id and item.voice_task_id not in latest:
            latest[item.voice_task_id] = item
    return latest


def get_production_entry(session: Session, production_id: str) -> dict:
    row = session.exec(_production_query().where(VideoProduction.id == production_id)).one()
    record, _, _, batch = row
    progress = None
    batch_start = _batch_start(session, batch) if batch else None
    storyboard_task = (
        _latest_storyboard_tasks(session, {record.voice_task_id}).get(record.voice_task_id)
        if record.voice_task_id
        else None
    )
    if batch:
        items = json.loads(batch.items_json)
        jobs = dict(
            session.exec(
                select(ShotImageJob.id, ShotImageJob.status).where(ShotImageJob.batch_id == batch.id)
            ).all()
        )
        progress = {
            "total": len(items),
            "images": sum(jobs.get(item.get("image_id")) == "succeeded" for item in items),
            "videos": sum(jobs.get(item.get("video_id")) == "succeeded" for item in items),
        }
    events = session.exec(
        select(VideoProductionEvent)
        .where(VideoProductionEvent.production_id == record.id)
        .order_by(VideoProductionEvent.id.desc())
    ).all()
    return {
        **project_production(*row, batch_start, storyboard_task=storyboard_task),
        "batch_progress": progress,
        "events": events,
    }


def get_production_or_raise(session: Session, production_id: str) -> VideoProduction:
    record = session.get(VideoProduction, production_id)
    if record is None:
        raise AppError("VIDEO_PRODUCTION_NOT_FOUND", "视频制作记录不存在", status_code=404)
    return record


def record_event(
    session: Session, record: VideoProduction, stage: str, action: str, note: str = ""
) -> None:
    record.updated_at = utc_now_iso()
    session.add(
        VideoProductionEvent(
            production_id=record.id, stage=stage, action=action, source="manual", note=note
        )
    )


def set_production_release_date(
    session: Session, record: VideoProduction, value: str | None
) -> None:
    if record.release_date != value:
        record.release_date = value
        record_event(session, record, "", "release_date_updated", value or "已清除发布日期")


def set_production_title(
    session: Session, record: VideoProduction, value: str
) -> None:
    if record.title != value:
        record.title = value
        record_event(session, record, "", "renamed", value)


def _set_links(session: Session, record: VideoProduction, payload: ProductionInput) -> None:
    voice = session.get(VoiceGenerationTask, payload.voice_task_id) if payload.voice_task_id else None
    book = session.get(ShotBook, payload.book_id) if payload.book_id else None
    batch = session.get(ShotMediaBatch, payload.batch_id) if payload.batch_id else None
    if any(
        key and not item
        for key, item in (
            (payload.voice_task_id, voice),
            (payload.book_id, book),
            (payload.batch_id, batch),
        )
    ):
        raise AppError("VIDEO_PRODUCTION_LINK_INVALID", "选择的配音任务、分镜或批次已不存在", status_code=422)
    if batch and (not book or batch.book_id != book.id):
        raise AppError("VIDEO_PRODUCTION_LINK_INVALID", "请选择该批次所属的分镜文档", status_code=422)
    if voice and book and book.voice_task_id and book.voice_task_id != voice.id:
        raise AppError("VIDEO_PRODUCTION_LINK_INVALID", "该分镜已关联其他配音任务", status_code=422)
    voice_id = payload.voice_task_id or (book.voice_task_id if book else None)
    for field, value in (
        (VideoProduction.voice_task_id, voice_id),
        (VideoProduction.book_id, payload.book_id),
        (VideoProduction.batch_id, payload.batch_id),
    ):
        if value and session.exec(
            select(VideoProduction.id).where(field == value, VideoProduction.id != record.id)
        ).first():
            raise AppError(
                "VIDEO_PRODUCTION_LINK_CONFLICT",
                "选择的配音任务、分镜或批次已关联到另一支视频",
                status_code=409,
            )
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


def shot_book_release_dates():
    book_production = aliased(VideoProduction)
    voice_production = aliased(VideoProduction)
    release_date = case(
        (book_production.id.is_not(None), book_production.release_date),
        (voice_production.id.is_not(None), voice_production.release_date),
        (VoiceGenerationTask.id.is_not(None), VoiceGenerationTask.release_date),
        else_=ShotBook.release_date,
    )
    return (
        select(ShotBook.id.label("book_id"), release_date.label("release_date"))
        .select_from(ShotBook)
        .outerjoin(book_production, book_production.book_id == ShotBook.id)
        .outerjoin(voice_production, voice_production.voice_task_id == ShotBook.voice_task_id)
        .outerjoin(VoiceGenerationTask, VoiceGenerationTask.id == ShotBook.voice_task_id)
        .subquery()
    )


def list_productions(session: Session) -> list[dict]:
    rows = session.exec(
        _production_query().order_by(VideoProduction.updated_at.desc(), VideoProduction.id)
    ).all()
    starts = {}
    if any(row[0].batch_id for row in rows):
        linked_batches = select(VideoProduction.batch_id).where(VideoProduction.batch_id.is_not(None))
        starts = dict(
            session.exec(
                select(ShotImageJob.batch_id, func.min(ShotImageJob.started_at))
                .where(ShotImageJob.batch_id.in_(linked_batches), ShotImageJob.started_at > 0)
                .group_by(ShotImageJob.batch_id)
            ).all()
        )
    voice_ids = {row[0].voice_task_id for row in rows if row[0].voice_task_id}
    storyboard_tasks = _latest_storyboard_tasks(session, voice_ids)
    return [
        project_production(
            *row,
            _timestamp(starts.get(row[0].batch_id, 0)),
            storyboard_task=storyboard_tasks.get(row[0].voice_task_id) if row[0].voice_task_id else None,
        )
        for row in rows
    ]


def create_production(session: Session, payload: ProductionInput) -> dict:
    begin_immediate(session)
    record = VideoProduction(id=new_record_id(session, VideoProduction), title=payload.title)
    _set_links(session, record, payload)
    session.add(record)
    session.flush()
    record_event(session, record, "", "created")
    session.commit()
    return get_production_entry(session, record.id)


def update_links(session: Session, production_id: str, payload: ProductionInput) -> dict:
    begin_immediate(session)
    record = get_production_or_raise(session, production_id)
    _set_links(session, record, payload)
    record_event(
        session,
        record,
        "",
        "linked",
        " / ".join(filter(None, [record.voice_task_id, record.book_id, record.batch_id])),
    )
    session.commit()
    return get_production_entry(session, production_id)


def update_release_date(session: Session, production_id: str, release_date: str | None) -> dict:
    begin_immediate(session)
    record = get_production_or_raise(session, production_id)
    set_production_release_date(session, record, release_date)
    session.commit()
    return get_production_entry(session, production_id)


def update_progress(session: Session, production_id: str, payload: ProgressInput) -> dict:
    begin_immediate(session)
    record = get_production_or_raise(session, production_id)
    if record.published_at or record.youtube_url:
        raise AppError("VIDEO_PRODUCTION_PUBLISHED", "请先撤销上传标记，再调整制作进度", status_code=409)
    linked = {"voice": record.voice_task_id, "excel": record.book_id, "batch": record.batch_id}
    if linked.get(payload.stage):
        raise AppError("VIDEO_PRODUCTION_STAGE_LOCKED", "该环节由关联记录同步", status_code=409)
    if payload.stage == "upload" and payload.status == "completed":
        raise AppError("VIDEO_PRODUCTION_USE_PUBLISH", "请使用上传标记按钮确认发布", status_code=422)
    now = utc_now_iso()
    manual = json.loads(record.manual_json)
    previous = manual.get(payload.stage, {})
    if any(value and value.utcoffset() is None for value in (payload.started_at, payload.finished_at)):
        raise AppError("VIDEO_PRODUCTION_TIME_INVALID", "开始和完成时间必须包含时区", status_code=422)
    started = payload.started_at.astimezone(UTC).isoformat() if payload.started_at else previous.get("started_at")
    finished = None
    if payload.status == "waiting":
        started = None
    elif payload.status == "running":
        started = started or now
    else:
        finished = payload.finished_at.astimezone(UTC).isoformat() if payload.finished_at else now
    if started and finished and datetime.fromisoformat(finished) < datetime.fromisoformat(started):
        raise AppError("VIDEO_PRODUCTION_TIME_INVALID", "完成时间不能早于开始时间", status_code=422)
    manual[payload.stage] = _stage(
        payload.status, started_at=started, finished_at=finished, detail=payload.note or None
    )
    record.manual_json = json.dumps(manual, ensure_ascii=False)
    record_event(session, record, payload.stage, payload.status, payload.note)
    session.commit()
    return get_production_entry(session, production_id)


def publish_production(session: Session, production_id: str, url: str) -> dict:
    try:
        video_id = parse_video_id(url.strip()) if url.strip() else None
    except ValueError as exc:
        raise AppError("VIDEO_PRODUCTION_URL_INVALID", str(exc), status_code=422) from exc
    begin_immediate(session)
    record = get_production_or_raise(session, production_id)
    normalized = f"https://www.youtube.com/watch?v={video_id}" if video_id else record.youtube_url
    if not record.published_at or normalized != record.youtube_url:
        action = "youtube_link_updated" if record.published_at or record.youtube_url else "published"
        record.youtube_url = normalized
        record.published_at = record.published_at or utc_now_iso()
        record_event(session, record, "upload", action, normalized or "")
        session.commit()
    else:
        session.rollback()
    return get_production_entry(session, production_id)


def delete_production(session: Session, production_id: str) -> None:
    begin_immediate(session)
    record = get_production_or_raise(session, production_id)
    session.execute(
        delete(VideoProductionEvent).where(VideoProductionEvent.production_id == production_id)
    )
    session.delete(record)
    session.commit()


def batch_delete_productions(session: Session, production_ids: list[str]) -> dict:
    unique_ids = list(dict.fromkeys(production_ids))
    begin_immediate(session)
    existing = set(session.exec(
        select(VideoProduction.id).where(VideoProduction.id.in_(unique_ids))
    ).all())
    deleted = [pid for pid in unique_ids if pid in existing]
    failed = [{"id": pid, "error": "视频制作记录不存在"} for pid in unique_ids if pid not in existing]
    if deleted:
        session.execute(
            delete(VideoProductionEvent).where(VideoProductionEvent.production_id.in_(deleted))
        )
        session.execute(
            delete(VideoProduction).where(VideoProduction.id.in_(deleted))
        )
        session.commit()
    else:
        session.rollback()
    return {"deleted": deleted, "failed": failed}


def undo_publication(session: Session, production_id: str) -> dict:
    begin_immediate(session)
    record = get_production_or_raise(session, production_id)
    if record.published_at or record.youtube_url:
        record_event(session, record, "upload", "unpublished", record.youtube_url or "")
        manual = json.loads(record.manual_json)
        for stage in ("edit", "upload"):
            manual.pop(stage, None)
        manual["publication_reopened"] = True
        record.manual_json = json.dumps(manual, ensure_ascii=False)
        record.youtube_url = None
        record.published_at = None
        session.commit()
    else:
        session.rollback()
    return get_production_entry(session, production_id)
