"""Persistent service and background worker for AI storyboard generation (Stage 1 -> Stage 2/3 -> ShotBook)."""

from __future__ import annotations

import json
import logging
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func
from sqlmodel import Session, select

from app.api.shot_books import import_workbook_bytes
from app.config import DEFAULT_STORYBOARD_TEMPLATE_PATH, get_settings
from app.database import begin_immediate, engine
from app.infrastructure.atomic_files import write_bytes_atomic
from app.infrastructure.output_names import new_record_id, safe_file_stem
from app.models.shot_book import ShotBook
from app.models.storyboard_task import (
    STORYBOARD_TASK_ACTIVE_STATUSES,
    StoryboardGenerationTask,
)
from app.models.video_plan import VideoPlan
from app.models.voice_generation import VoiceGenerationTask
from app.services.narration import voice_generation_queue
from app.services.storyboard_generator.deepseek_client import DeepSeekAPIError
from app.services.storyboard_generator.models import (
    RoutingMode,
    Stage1Master,
    load_stage1_master,
    plan_batches,
)
from app.services.storyboard_generator.pipeline import (
    GenerationCancelledError,
    GenerationOptions,
    OffPeakPausedError,
    run_stage2_and_stage3,
)
from app.services.storyboard_generator.schedule import (
    DeepSeekExecutionMode,
    get_deepseek_window_status,
    is_deepseek_off_peak,
    next_off_peak_start,
    normalize_execution_mode,
)
from app.shared.time import utc_now_iso


logger = logging.getLogger(__name__)

MAX_STAGE1_JSON_BYTES = 20 * 1024 * 1024
MAX_LOG_LINES = 120
_PROGRESS_FLUSH_INTERVAL_SECONDS = 0.8

_WORKER_WAKE = threading.Event()
_RUNTIME_LOCK = threading.Lock()
_ACTIVE_CANCEL_EVENTS: dict[str, threading.Event] = {}


def tasks_root_dir(workspace: Path | None = None) -> Path:
    base = (workspace or get_settings().workspace_dir).expanduser().resolve()
    root = base / "storyboard_tasks"
    root.mkdir(parents=True, exist_ok=True)
    return root


def task_dir(task: StoryboardGenerationTask) -> Path:
    base = Path(task.workspace) if task.workspace else get_settings().workspace_dir
    return tasks_root_dir(base) / task.id


def task_work_dir(task: StoryboardGenerationTask) -> Path:
    return task_dir(task) / "work"


def task_xlsx_path(task: StoryboardGenerationTask) -> Path:
    if task.output_xlsx_path:
        return Path(task.output_xlsx_path)
    stem = safe_file_stem(Path(task.source_filename).stem, "storyboard")
    return task_dir(task) / f"{stem}_TubeAiFolw.xlsx"


def _safe_filename(filename: str, *, suffix: str) -> str:
    clean = (filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not clean or "/" in clean or clean in {".", ".."} or ".." in clean:
        raise HTTPException(400, "文件名无效")
    if not clean.lower().endswith(suffix):
        raise HTTPException(400, f"仅支持 {suffix} 文件")
    return clean


def _voice_task_title(session: Session, voice_task_id: str) -> tuple[VoiceGenerationTask, str]:
    row = session.exec(
        select(
            VoiceGenerationTask,
            func.coalesce(
                VoiceGenerationTask.display_name,
                func.nullif(VideoPlan.title, ""),
                VoiceGenerationTask.output_filename,
            ).label("title"),
        )
        .outerjoin(VideoPlan, VideoPlan.id == VoiceGenerationTask.plan_id)
        .where(VoiceGenerationTask.id == voice_task_id)
    ).first()
    if row is None:
        raise HTTPException(422, "所选配音任务不存在，请重新选择。")
    voice, title = row
    return voice, str(title or voice.output_filename or "").strip()


def _parse_stage1_bytes(data: bytes, filename: str) -> tuple[str, Stage1Master]:
    safe = _safe_filename(filename, suffix=".json")
    if not data or len(data) > MAX_STAGE1_JSON_BYTES:
        raise HTTPException(422, "stage1_master.json 文件不能为空且不能超过 20 MB")
    with tempfile.TemporaryDirectory() as tmp_dir:
        staged = Path(tmp_dir) / safe
        staged.write_bytes(data)
        try:
            master = load_stage1_master(staged)
        except ValueError as exc:
            raise HTTPException(422, str(exc) or "stage1_master.json 格式无效") from exc
    return safe, master


def preview_stage1_bytes(
    data: bytes,
    filename: str,
    *,
    batch_size: int = 15,
    routing_mode: RoutingMode = "hybrid",
) -> dict[str, Any]:
    safe, master = _parse_stage1_bytes(data, filename)
    settings = get_settings()
    batches = plan_batches(master, batch_size=batch_size, routing_mode=routing_mode)
    return {
        "filename": safe,
        "size_bytes": len(data),
        "project_metadata": master.resolved_project_metadata(),
        "shots": len(master.shots),
        "cues": len(master.cues),
        "assets": len(master.assets),
        "bound_asset_links": master.bound_asset_links,
        "hero_shots": master.hero_count,
        "mini_sequences": len(master.mini_sequences),
        "total_batches": len(batches),
        "pro_batches": sum(1 for b in batches if b.tier == "pro"),
        "flash_batches": sum(1 for b in batches if b.tier == "flash"),
        "pro_model": settings.deepseek_pro_model,
        "flash_model": settings.deepseek_flash_model,
        "batches": [
            {
                "batch_id": b.batch_id,
                "tier": b.tier,
                "model": settings.deepseek_pro_model if b.tier == "pro" else settings.deepseek_flash_model,
                "is_hero_batch": b.is_hero_batch,
                "shot_count": len(b.shots),
                "first_shot_id": b.first_shot_id,
                "last_shot_id": b.last_shot_id,
                "referenced_assets": len(b.referenced_assets(master)),
                "sequence_titles": b.sequence_titles,
            }
            for b in batches
        ],
    }


def _resolve_srt_for_voice(voice: VoiceGenerationTask) -> Path | None:
    try:
        path = voice_generation_queue.spoken_subtitle_path(voice)
    except Exception:
        return None
    if path and path.is_file():
        return path
    return None


def create_task_from_json_bytes(
    session: Session,
    data: bytes,
    filename: str,
    *,
    source_type: str = "upload",
    voice_task_id: str | None = None,
    project_title: str | None = None,
    srt_bytes: bytes | None = None,
    srt_filename: str | None = None,
    srt_path: Path | None = None,
    auto_import: bool = True,
    routing_mode: RoutingMode = "hybrid",
    batch_size: int = 15,
    concurrency: int = 3,
    max_repair_rounds: int = 2,
    resume: bool = True,
    max_batches: int | None = None,
    aspect_ratio: str | None = None,
    style_prompt: str | None = None,
    style_negative_prompt: str | None = None,
    execution_mode: DeepSeekExecutionMode | None = None,
    require_deepseek: bool = True,
) -> StoryboardGenerationTask:
    """Unified entry point for creating a persistent storyboard task.

    Called by UI uploads, API automation, and future local AI model pipelines.
    """
    settings = get_settings()
    if require_deepseek and not settings.deepseek_api_key:
        raise HTTPException(400, "未配置 DeepSeek API Key，请先前往「系统设置 → 常规设置」配置。")
    if not DEFAULT_STORYBOARD_TEMPLATE_PATH.is_file():
        raise HTTPException(400, f"缺少分镜 Excel 模板文件：{DEFAULT_STORYBOARD_TEMPLATE_PATH.name}，无法组装工作簿。")

    safe_name, master = _parse_stage1_bytes(data, filename)
    all_batches = plan_batches(master, batch_size=batch_size, routing_mode=routing_mode)
    target_batch_count = min(len(all_batches), max_batches) if max_batches else len(all_batches)

    clean_voice_id = (voice_task_id or "").strip() or None
    voice_title = ""
    resolved_srt: Path | None = srt_path if (srt_path and srt_path.is_file()) else None
    if clean_voice_id:
        voice, voice_title = _voice_task_title(session, clean_voice_id)
        if resolved_srt is None and srt_bytes is None:
            resolved_srt = _resolve_srt_for_voice(voice)

    meta = master.resolved_project_metadata()
    resolved_title = (project_title or "").strip() or voice_title or meta.get("project_title") or Path(safe_name).stem

    if srt_bytes is not None:
        _safe_filename(srt_filename or "subtitle.srt", suffix=".srt")
        if not srt_bytes or len(srt_bytes) > MAX_STAGE1_JSON_BYTES:
            raise HTTPException(422, "字幕 .srt 文件不能为空且不能超过 20 MB")

    workspace = settings.workspace_dir.expanduser().resolve()
    effective_execution_mode = normalize_execution_mode(execution_mode)
    options_extra = {
        key: value
        for key, value in (
            ("execution_mode", effective_execution_mode),
            ("max_batches", max_batches),
            ("aspect_ratio", aspect_ratio),
            ("style_prompt", style_prompt),
            ("style_negative_prompt", style_negative_prompt),
        )
        if value is not None
    }

    begin_immediate(session)
    task_id = new_record_id(session, StoryboardGenerationTask)
    t_dir = tasks_root_dir(workspace) / task_id
    t_dir.mkdir(parents=True, exist_ok=True)
    stage1_target = t_dir / "stage1_master.json"
    xlsx_target = t_dir / f"{safe_file_stem(Path(safe_name).stem, 'storyboard')}_TubeAiFolw.xlsx"

    try:
        write_bytes_atomic(stage1_target, data)
        if srt_bytes is not None:
            srt_target = t_dir / "subtitle.srt"
            write_bytes_atomic(srt_target, srt_bytes)
            resolved_srt = srt_target
    except OSError as exc:
        session.rollback()
        shutil.rmtree(t_dir, ignore_errors=True)
        raise HTTPException(500, "无法保存 Stage1 文件到工作目录。") from exc

    mode_label = "空闲时段" if effective_execution_mode == "off_peak" else "立即执行"
    init_log = (
        f"[QUEUED] 已创建 AI 分镜任务：{safe_name}，计划执行 {target_batch_count}/{len(all_batches)} 批"
        f"（路由={routing_mode}，执行时机={mode_label}，自动入库={'开启' if auto_import else '关闭'}）"
    )
    if effective_execution_mode == "off_peak" and not is_deepseek_off_peak():
        resume_at = next_off_peak_start()
        resume_hint = f"预计北京时间 {resume_at.strftime('%H:%M')} 自动开始" if resume_at else "将在空闲时段自动开始"
        init_log = f"{init_log}。当前为 DeepSeek 高峰时段，{resume_hint}。"
    now = utc_now_iso()
    task = StoryboardGenerationTask(
        id=task_id,
        source_type=source_type,
        source_filename=safe_name,
        project_title=resolved_title,
        voice_task_id=clean_voice_id,
        workspace=str(workspace),
        stage1_path=str(stage1_target),
        srt_path=str(resolved_srt) if resolved_srt else None,
        output_xlsx_path=str(xlsx_target),
        status="queued",
        auto_import=auto_import,
        routing_mode=routing_mode,
        batch_size=batch_size,
        concurrency=concurrency,
        max_repair_rounds=max_repair_rounds,
        resume=resume,
        options_json=json.dumps(options_extra, ensure_ascii=False),
        shots_count=len(master.shots),
        cues_count=len(master.cues),
        assets_count=len(master.assets),
        hero_shots_count=master.hero_count,
        completed_batches=0,
        total_batches=target_batch_count,
        logs_json=json.dumps([init_log], ensure_ascii=False),
        created_at=now,
        updated_at=now,
    )
    session.add(task)
    session.commit()
    session.refresh(task)
    wake_worker()
    return task


def create_task_from_file(
    session: Session,
    stage1_file: Path,
    *,
    source_type: str = "local_ai",
    voice_task_id: str | None = None,
    project_title: str | None = None,
    srt_path: Path | None = None,
    auto_import: bool = True,
    routing_mode: RoutingMode = "hybrid",
    batch_size: int = 15,
    concurrency: int = 3,
    max_repair_rounds: int = 2,
    resume: bool = True,
    max_batches: int | None = None,
    aspect_ratio: str | None = None,
    style_prompt: str | None = None,
    style_negative_prompt: str | None = None,
    execution_mode: DeepSeekExecutionMode | None = None,
    require_deepseek: bool = True,
) -> StoryboardGenerationTask:
    """Automation hook: ingest a stage1_master.json generated on disk (e.g. by a local AI model)."""
    resolved = Path(stage1_file).expanduser().resolve()
    if not resolved.is_file():
        raise HTTPException(404, f"未找到 Stage1 文件：{resolved.name}")
    data = resolved.read_bytes()
    return create_task_from_json_bytes(
        session,
        data,
        resolved.name,
        source_type=source_type,
        voice_task_id=voice_task_id,
        project_title=project_title,
        srt_path=srt_path,
        auto_import=auto_import,
        routing_mode=routing_mode,
        batch_size=batch_size,
        concurrency=concurrency,
        max_repair_rounds=max_repair_rounds,
        resume=resume,
        max_batches=max_batches,
        aspect_ratio=aspect_ratio,
        style_prompt=style_prompt,
        style_negative_prompt=style_negative_prompt,
        execution_mode=execution_mode,
        require_deepseek=require_deepseek,
    )


def _load_options(task: StoryboardGenerationTask) -> dict[str, Any]:
    try:
        parsed = json.loads(task.options_json or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def _task_execution_mode(task: StoryboardGenerationTask) -> DeepSeekExecutionMode:
    options = _load_options(task)
    return normalize_execution_mode(options.get("execution_mode"))


def serialize_task(session: Session, task: StoryboardGenerationTask) -> dict[str, Any]:
    work_dir = task_work_dir(task)
    xlsx_path = task_xlsx_path(task)
    checkpoint_batches = len(list(work_dir.glob("batch_*.json"))) if work_dir.is_dir() else 0
    try:
        logs = json.loads(task.logs_json or "[]")
        if not isinstance(logs, list):
            logs = []
    except json.JSONDecodeError:
        logs = []
    try:
        result = json.loads(task.result_json) if task.result_json else None
    except json.JSONDecodeError:
        result = None
    options = _load_options(task)
    execution_mode = _task_execution_mode(task)
    window = get_deepseek_window_status()
    waiting_for_off_peak = (
        task.status == "queued"
        and execution_mode == "off_peak"
        and not window.is_off_peak
    )

    voice_title: str | None = None
    if task.voice_task_id:
        row = session.exec(
            select(
                func.coalesce(
                    VoiceGenerationTask.display_name,
                    func.nullif(VideoPlan.title, ""),
                    VoiceGenerationTask.output_filename,
                )
            )
            .select_from(VoiceGenerationTask)
            .outerjoin(VideoPlan, VideoPlan.id == VoiceGenerationTask.plan_id)
            .where(VoiceGenerationTask.id == task.voice_task_id)
        ).first()
        voice_title = str(row) if row else None

    book_exists = bool(task.book_id and session.get(ShotBook, task.book_id) is not None)
    return {
        "id": task.id,
        "source_type": task.source_type,
        "source_filename": task.source_filename,
        "project_title": task.project_title,
        "voice_task_id": task.voice_task_id,
        "voice_title": voice_title,
        "book_id": task.book_id if book_exists else None,
        "has_srt": bool(task.srt_path and Path(task.srt_path).is_file()),
        "srt_name": Path(task.srt_path).name if task.srt_path else None,
        "status": task.status,
        "cancelling": task.cancelling,
        "auto_import": task.auto_import,
        "routing_mode": task.routing_mode,
        "batch_size": task.batch_size,
        "concurrency": task.concurrency,
        "max_repair_rounds": task.max_repair_rounds,
        "resume": task.resume,
        "execution_mode": execution_mode,
        "waiting_for_off_peak": waiting_for_off_peak,
        "next_off_peak_at": window.next_off_peak_at if waiting_for_off_peak else None,
        "options": options,
        "shots_count": task.shots_count,
        "cues_count": task.cues_count,
        "assets_count": task.assets_count,
        "hero_shots_count": task.hero_shots_count,
        "completed_batches": task.completed_batches,
        "total_batches": task.total_batches,
        "checkpoint_batches": checkpoint_batches,
        "error_count": task.error_count,
        "warning_count": task.warning_count,
        "output_xlsx_exists": xlsx_path.is_file(),
        "result": result,
        "logs": logs,
        "error": task.error_message,
        "created_at": task.created_at,
        "updated_at": task.updated_at,
        "started_at": task.started_at,
        "finished_at": task.finished_at,
    }


def list_tasks(session: Session, limit: int = 50) -> list[dict[str, Any]]:
    rows = session.exec(
        select(StoryboardGenerationTask)
        .order_by(StoryboardGenerationTask.created_at.desc(), StoryboardGenerationTask.id.desc())
        .limit(limit)
    ).all()
    return [serialize_task(session, row) for row in rows]


def get_task_or_404(session: Session, task_id: str) -> StoryboardGenerationTask:
    task = session.get(StoryboardGenerationTask, task_id)
    if task is None:
        raise HTTPException(404, "AI 分镜任务不存在")
    return task


def cancel_task(session: Session, task_id: str) -> StoryboardGenerationTask:
    begin_immediate(session)
    task = get_task_or_404(session, task_id)
    if task.status not in STORYBOARD_TASK_ACTIVE_STATUSES:
        raise HTTPException(409, "当前任务不在排队或运行中，无法取消")
    now = utc_now_iso()
    logs = _load_logs(task)
    if task.status == "queued":
        task.status = "cancelled"
        task.cancelling = False
        task.finished_at = now
        task.updated_at = now
        logs = _append_log(logs, "[CANCELLED] 任务已从队列取消。")
        task.logs_json = json.dumps(logs, ensure_ascii=False)
        session.add(task)
        session.commit()
        session.refresh(task)
        return task

    if not task.cancelling:
        task.cancelling = True
        task.updated_at = now
        logs = _append_log(logs, "[CANCEL] 已请求取消，等待当前批次请求结束后停止…")
        task.logs_json = json.dumps(logs, ensure_ascii=False)
        session.add(task)
        session.commit()
        session.refresh(task)
    else:
        session.commit()

    with _RUNTIME_LOCK:
        event = _ACTIVE_CANCEL_EVENTS.get(task.id)
        if event is not None:
            event.set()
    return task


def retry_task(
    session: Session,
    task_id: str,
    *,
    resume: bool = True,
    auto_import: bool | None = None,
    execution_mode: DeepSeekExecutionMode | None = None,
) -> StoryboardGenerationTask:
    settings = get_settings()
    if not settings.deepseek_api_key:
        raise HTTPException(400, "未配置 DeepSeek API Key，请先前往「系统设置 → 常规设置」配置。")
    begin_immediate(session)
    task = get_task_or_404(session, task_id)
    if task.status in STORYBOARD_TASK_ACTIVE_STATUSES:
        raise HTTPException(409, "任务正在排队或运行中，无需重试")
    stage1_file = Path(task.stage1_path)
    if not stage1_file.is_file():
        raise HTTPException(404, "原始 stage1_master.json 文件已丢失，请重新上传创建任务")

    if not resume:
        work_dir = task_work_dir(task)
        if work_dir.is_dir():
            shutil.rmtree(work_dir, ignore_errors=True)
        xlsx_path = task_xlsx_path(task)
        xlsx_path.unlink(missing_ok=True)
        task.completed_batches = 0
        task.result_json = None
        task.error_count = 0
        task.warning_count = 0

    now = utc_now_iso()
    task.status = "queued"
    task.cancelling = False
    task.resume = resume
    if auto_import is not None:
        task.auto_import = auto_import
    options = _load_options(task)
    options_changed = False
    if execution_mode is not None:
        options["execution_mode"] = normalize_execution_mode(execution_mode)
        options_changed = True
    # If resuming after a max_batches smoke test finished its capped batches, clear max_batches
    # so "断点续传" actually continues the remaining batches.
    if resume and options.get("max_batches") is not None:
        try:
            capped = int(options["max_batches"])
        except (TypeError, ValueError):
            capped = 0
        if capped > 0 and task.completed_batches >= capped and task.completed_batches < task.total_batches:
            options.pop("max_batches", None)
            options_changed = True
    if options_changed:
        task.options_json = json.dumps(options, ensure_ascii=False)
    task.error_message = None
    task.finished_at = None
    task.updated_at = now
    logs = _load_logs(task)
    retry_log = "[RETRY] 已重新加入队列（断点续传）" if resume else "[RETRY] 已清理断点并重新加入队列"
    effective_mode = _task_execution_mode(task)
    if effective_mode == "off_peak" and not is_deepseek_off_peak():
        resume_at = next_off_peak_start()
        resume_hint = f"预计北京时间 {resume_at.strftime('%H:%M')} 自动开始" if resume_at else "将在空闲时段自动开始"
        retry_log = f"{retry_log}。当前为 DeepSeek 高峰时段，{resume_hint}。"
    logs = _append_log(logs, retry_log)
    task.logs_json = json.dumps(logs, ensure_ascii=False)
    session.add(task)
    session.commit()
    session.refresh(task)
    wake_worker()
    return task


def run_task_now(session: Session, task_id: str) -> StoryboardGenerationTask:
    """Switch a queued off-peak storyboard task to immediate execution and wake the worker."""
    settings = get_settings()
    if not settings.deepseek_api_key:
        raise HTTPException(400, "未配置 DeepSeek API Key，请先前往「系统设置 → 常规设置」配置。")
    begin_immediate(session)
    task = get_task_or_404(session, task_id)
    if task.status != "queued":
        raise HTTPException(409, "仅排队中的任务可切换为立即执行")
    options = _load_options(task)
    options["execution_mode"] = "immediate"
    task.options_json = json.dumps(options, ensure_ascii=False)
    task.updated_at = utc_now_iso()
    logs = _append_log(_load_logs(task), "[SCHEDULE] 已切换为立即执行，正在唤醒后台 Worker…")
    task.logs_json = json.dumps(logs, ensure_ascii=False)
    session.add(task)
    session.commit()
    session.refresh(task)
    wake_worker()
    return task


def import_task_book(
    session: Session,
    task_id: str,
    *,
    project_title: str | None = None,
    voice_task_id: str | None = None,
    force: bool = False,
) -> tuple[StoryboardGenerationTask, ShotBook]:
    task = get_task_or_404(session, task_id)
    if task.status in STORYBOARD_TASK_ACTIVE_STATUSES:
        raise HTTPException(409, "任务正在生成中，请等待完成后再导入。")
    xlsx_path = task_xlsx_path(task)
    if not xlsx_path.is_file():
        raise HTTPException(404, "尚未生成完整的 .xlsx 文件，请先完成全量生成。")
    if task.error_count > 0 and not force:
        raise HTTPException(409, f"当前工作簿仍有 {task.error_count} 个 QA 错误，请先修复或确认强制导入。")

    effective_voice_id = (
        (voice_task_id.strip() or None)
        if voice_task_id is not None
        else task.voice_task_id
    )
    effective_title = (project_title or "").strip() or task.project_title or None
    book = import_workbook_bytes(
        session,
        xlsx_path.read_bytes(),
        xlsx_path.name,
        project_title=effective_title,
        voice_task_id=effective_voice_id,
    )
    begin_immediate(session)
    fresh = get_task_or_404(session, task_id)
    fresh.book_id = book.id
    if effective_voice_id is not None:
        fresh.voice_task_id = effective_voice_id
    if effective_title:
        fresh.project_title = book.project_title
    fresh.status = "succeeded"
    fresh.error_message = None
    fresh.updated_at = utc_now_iso()
    logs = _load_logs(fresh)
    mode_text = "强制导入" if force and fresh.error_count > 0 else "手动导入"
    logs = _append_log(logs, f"[IMPORT] 已{mode_text}分镜管理（book_id={book.id}）")
    fresh.logs_json = json.dumps(logs, ensure_ascii=False)
    session.add(fresh)
    session.commit()
    session.refresh(fresh)
    return fresh, book


def delete_task(session: Session, task_id: str) -> None:
    begin_immediate(session)
    task = get_task_or_404(session, task_id)
    if task.status in STORYBOARD_TASK_ACTIVE_STATUSES:
        raise HTTPException(409, "任务正在排队或运行中，请先取消后再删除")
    t_dir = task_dir(task)
    session.delete(task)
    session.commit()
    if t_dir.is_dir():
        shutil.rmtree(t_dir, ignore_errors=True)


def cleanup_finished_tasks(session: Session) -> dict[str, Any]:
    """Delete completed/cancelled task records and their temporary work directories.

    Imported ShotBooks are preserved; queued, running, needs_review, and failed tasks are kept.
    """
    begin_immediate(session)
    targets = session.exec(
        select(StoryboardGenerationTask).where(
            StoryboardGenerationTask.status.in_(("succeeded", "cancelled"))
        )
    ).all()
    if not targets:
        session.rollback()
        return {"deleted_count": 0, "deleted_ids": []}
    dirs_to_remove = [task_dir(task) for task in targets]
    deleted_ids = [task.id for task in targets]
    for task in targets:
        session.delete(task)
    session.commit()
    for t_dir in dirs_to_remove:
        if t_dir.is_dir():
            shutil.rmtree(t_dir, ignore_errors=True)
    return {"deleted_count": len(deleted_ids), "deleted_ids": deleted_ids}


def recover_tasks(session: Session) -> int:
    """Mark tasks left in 'running' state from an unclean shutdown as failed with checkpoints intact.

    Never auto-resubmits to DeepSeek on restart to avoid unintended billing.
    """
    stale = session.exec(
        select(StoryboardGenerationTask).where(StoryboardGenerationTask.status == "running")
    ).all()
    if not stale:
        return 0
    now = utc_now_iso()
    for task in stale:
        task.status = "failed"
        task.cancelling = False
        task.finished_at = now
        task.updated_at = now
        task.error_message = "引擎重启导致任务中断，已完成批次断点已保留，可点击断点续传继续。"
        logs = _load_logs(task)
        logs = _append_log(logs, "[RECOVER] 检测到上次运行异常中断，断点缓存已保留。")
        task.logs_json = json.dumps(logs, ensure_ascii=False)
        session.add(task)
    session.commit()
    return len(stale)


def wake_worker() -> None:
    _WORKER_WAKE.set()


def request_stop() -> None:
    _WORKER_WAKE.set()
    with _RUNTIME_LOCK:
        for event in _ACTIVE_CANCEL_EVENTS.values():
            event.set()


def start_worker() -> tuple[threading.Event, threading.Thread]:
    stop = threading.Event()
    thread = threading.Thread(
        target=_worker_loop,
        args=(stop,),
        name="storyboard-task-worker",
        daemon=True,
    )
    thread.start()
    return stop, thread


def _load_logs(task: StoryboardGenerationTask) -> list[str]:
    try:
        parsed = json.loads(task.logs_json or "[]")
        return [str(item) for item in parsed] if isinstance(parsed, list) else []
    except json.JSONDecodeError:
        return []


def _append_log(logs: list[str], line: str) -> list[str]:
    updated = [*logs, line]
    if len(updated) > MAX_LOG_LINES:
        updated = updated[-MAX_LOG_LINES:]
    return updated


def _claim_next_task() -> str | None:
    off_peak_now = is_deepseek_off_peak()
    with Session(engine) as session:
        # Read-only pre-check to avoid acquiring a SQLite BEGIN IMMEDIATE write lock every 2s when idle.
        preview = session.exec(
            select(StoryboardGenerationTask)
            .where(StoryboardGenerationTask.status == "queued")
            .order_by(StoryboardGenerationTask.created_at.asc(), StoryboardGenerationTask.id.asc())
        ).all()
        has_runnable = any(
            _task_execution_mode(candidate) == "immediate" or off_peak_now
            for candidate in preview
        )
        if not has_runnable:
            return None
        session.rollback()

        begin_immediate(session)
        candidates = session.exec(
            select(StoryboardGenerationTask)
            .where(StoryboardGenerationTask.status == "queued")
            .order_by(StoryboardGenerationTask.created_at.asc(), StoryboardGenerationTask.id.asc())
        ).all()
        task = next(
            (
                candidate
                for candidate in candidates
                if _task_execution_mode(candidate) == "immediate" or off_peak_now
            ),
            None,
        )
        if task is None:
            session.rollback()
            return None
        now = utc_now_iso()
        task.status = "running"
        task.cancelling = False
        task.started_at = task.started_at or now
        task.finished_at = None
        task.error_message = None
        task.updated_at = now
        logs = _append_log(_load_logs(task), "[START] 后台 Worker 开始执行 DeepSeek 分镜设计…")
        task.logs_json = json.dumps(logs, ensure_ascii=False)
        session.add(task)
        session.commit()
        return task.id


def _execute_task(task_id: str, stop: threading.Event) -> None:
    with Session(engine) as session:
        task = session.get(StoryboardGenerationTask, task_id)
        if task is None:
            return
        stage1_file = Path(task.stage1_path)
        work_dir = task_work_dir(task)
        xlsx_path = task_xlsx_path(task)
        srt_path = Path(task.srt_path) if (task.srt_path and Path(task.srt_path).is_file()) else None
        extra = _load_options(task)
        execution_mode = _task_execution_mode(task)
        settings = get_settings()
        options = GenerationOptions(
            routing_mode=task.routing_mode,  # type: ignore[arg-type]
            batch_size=task.batch_size,
            concurrency=task.concurrency,
            max_repair_rounds=task.max_repair_rounds,
            resume=task.resume,
            max_batches=extra.get("max_batches"),
            project_title=task.project_title or None,
            srt_path=srt_path,
            aspect_ratio=extra.get("aspect_ratio"),
            style_prompt=extra.get("style_prompt"),
            style_negative_prompt=extra.get("style_negative_prompt"),
            api_key=settings.deepseek_api_key,
            base_url=settings.deepseek_base_url,
            pro_model=settings.deepseek_pro_model,
            flash_model=settings.deepseek_flash_model,
            timeout_seconds=settings.deepseek_timeout_seconds,
            max_tokens=settings.deepseek_max_tokens,
            retry_count=settings.deepseek_retry_count,
            enforce_off_peak=(execution_mode == "off_peak"),
        )
        initial_logs = _load_logs(task)
        total_batches = task.total_batches
        auto_import = task.auto_import
        voice_task_id = task.voice_task_id
        project_title = task.project_title

    cancel_event = threading.Event()
    if stop.is_set():
        cancel_event.set()
    with _RUNTIME_LOCK:
        _ACTIVE_CANCEL_EVENTS[task_id] = cancel_event

    log_lock = threading.Lock()
    logs_buffer = list(initial_logs)
    completed_batches = 0
    last_flush = 0.0

    def _flush_progress(force: bool = False) -> None:
        nonlocal last_flush
        with log_lock:
            now_mono = time.monotonic()
            if not force and (now_mono - last_flush) < _PROGRESS_FLUSH_INTERVAL_SECONDS:
                return
            last_flush = now_mono
            snapshot_logs = list(logs_buffer)
            snapshot_done = completed_batches
        with Session(engine) as progress_session:
            row = progress_session.get(StoryboardGenerationTask, task_id)
            if row and row.status == "running":
                row.completed_batches = snapshot_done
                row.logs_json = json.dumps(snapshot_logs, ensure_ascii=False)
                row.updated_at = utc_now_iso()
                progress_session.add(row)
                progress_session.commit()

    def _on_progress(line: str) -> None:
        nonlocal completed_batches
        if stop.is_set():
            cancel_event.set()
        with log_lock:
            logs_buffer[:] = _append_log(logs_buffer, line)
            if line.startswith(("[DONE]", "[RESUME]")):
                completed_batches = min(total_batches or 9999, completed_batches + 1)
                should_force = True
            else:
                should_force = False
        _flush_progress(force=should_force)

    try:
        result = run_stage2_and_stage3(
            stage1_file,
            work_dir=work_dir,
            output_xlsx=xlsx_path,
            options=options,
            on_progress=_on_progress,
            cancel_event=cancel_event,
        )
        with log_lock:
            final_logs = list(logs_buffer)

        verdict = (
            "已生成可导入的 .xlsx"
            if result.output_xlsx
            else f"已完成前 {result.completed_batches} 批试跑并保存断点"
        )
        final_logs = _append_log(
            final_logs,
            f"[FINISH] {verdict}（errors={result.error_count}, warnings={result.warning_count}）",
        )

        imported_book_id: str | None = None
        import_error: str | None = None
        if result.output_xlsx and result.output_xlsx.is_file() and result.error_count == 0 and auto_import:
            try:
                with Session(engine) as import_session:
                    book = import_workbook_bytes(
                        import_session,
                        result.output_xlsx.read_bytes(),
                        result.output_xlsx.name,
                        project_title=project_title or None,
                        voice_task_id=voice_task_id,
                    )
                    imported_book_id = book.id
                final_logs = _append_log(
                    final_logs,
                    f"[IMPORT] QA 无错误，已自动导入分镜管理（book_id={imported_book_id}）",
                )
            except Exception as exc:
                logger.exception("Auto-import failed for storyboard task %s", task_id)
                import_error = f"分镜已生成，但自动导入失败：{exc}"
                final_logs = _append_log(final_logs, f"[WARN] {import_error}")

        with Session(engine) as finish_session:
            row = finish_session.get(StoryboardGenerationTask, task_id)
            if row is not None:
                now = utc_now_iso()
                row.cancelling = False
                row.finished_at = now
                row.updated_at = now
                row.completed_batches = result.completed_batches
                row.total_batches = result.total_batches
                row.error_count = result.error_count
                row.warning_count = result.warning_count
                row.result_json = json.dumps(result.to_dict(), ensure_ascii=False)
                if imported_book_id:
                    row.book_id = imported_book_id
                    row.status = "succeeded"
                    row.error_message = None
                elif result.output_xlsx and result.output_xlsx.is_file():
                    row.status = "needs_review"
                    row.error_message = import_error or (
                        f"存在 {result.error_count} 个 QA 错误，请人工审核或确认强制导入。"
                        if result.error_count > 0
                        else None
                    )
                else:
                    row.status = "needs_review"
                    row.error_message = None
                row.logs_json = json.dumps(final_logs, ensure_ascii=False)
                finish_session.add(row)
                finish_session.commit()

    except OffPeakPausedError as exc:
        logger.info("Storyboard task %s paused for DeepSeek peak window: %s", task_id, exc)
        with log_lock:
            final_logs = _append_log(list(logs_buffer), f"[WAIT] {exc}")
            snapshot_done = completed_batches
        with Session(engine) as finish_session:
            row = finish_session.get(StoryboardGenerationTask, task_id)
            if row is not None:
                now = utc_now_iso()
                row.status = "queued"
                row.cancelling = False
                row.resume = True
                row.completed_batches = snapshot_done
                row.finished_at = None
                row.updated_at = now
                row.error_message = None
                row.logs_json = json.dumps(final_logs, ensure_ascii=False)
                finish_session.add(row)
                finish_session.commit()

    except GenerationCancelledError:
        logger.info("Storyboard task %s cancelled", task_id)
        with log_lock:
            final_logs = _append_log(list(logs_buffer), "[CANCELLED] 任务已取消，已完成批次断点已保留。")
        with Session(engine) as finish_session:
            row = finish_session.get(StoryboardGenerationTask, task_id)
            if row is not None:
                now = utc_now_iso()
                row.status = "cancelled"
                row.cancelling = False
                row.finished_at = now
                row.updated_at = now
                row.error_message = None
                row.logs_json = json.dumps(final_logs, ensure_ascii=False)
                finish_session.add(row)
                finish_session.commit()

    except (ValueError, DeepSeekAPIError, OSError) as exc:
        logger.warning("Storyboard task %s failed: %s", task_id, exc)
        with log_lock:
            final_logs = _append_log(list(logs_buffer), f"[ERROR] {exc}")
        with Session(engine) as finish_session:
            row = finish_session.get(StoryboardGenerationTask, task_id)
            if row is not None:
                now = utc_now_iso()
                row.status = "failed"
                row.cancelling = False
                row.finished_at = now
                row.updated_at = now
                row.error_message = str(exc)
                row.logs_json = json.dumps(final_logs, ensure_ascii=False)
                finish_session.add(row)
                finish_session.commit()

    except Exception as exc:
        logger.exception("Unexpected error during storyboard task %s", task_id)
        message = f"生成过程发生异常：{exc}"
        with log_lock:
            final_logs = _append_log(list(logs_buffer), f"[ERROR] {message}")
        with Session(engine) as finish_session:
            row = finish_session.get(StoryboardGenerationTask, task_id)
            if row is not None:
                now = utc_now_iso()
                row.status = "failed"
                row.cancelling = False
                row.finished_at = now
                row.updated_at = now
                row.error_message = message
                row.logs_json = json.dumps(final_logs, ensure_ascii=False)
                finish_session.add(row)
                finish_session.commit()
    finally:
        with _RUNTIME_LOCK:
            _ACTIVE_CANCEL_EVENTS.pop(task_id, None)


def _worker_loop(stop: threading.Event) -> None:
    while not stop.is_set():
        task_id = _claim_next_task()
        if task_id is None:
            _WORKER_WAKE.wait(timeout=2.0)
            _WORKER_WAKE.clear()
            continue
        _execute_task(task_id, stop)
    with _RUNTIME_LOCK:
        for event in _ACTIVE_CANCEL_EVENTS.values():
            event.set()
