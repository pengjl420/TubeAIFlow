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
from app.models.channel import Channel
from app.models.shot_book import ShotBook
from app.models.storyboard_task import (
    STORYBOARD_TASK_ACTIVE_STATUSES,
    STORYBOARD_TASK_STAGE1_STATUSES,
    StoryboardGenerationTask,
)
from app.models.video_plan import VideoPlan
from app.models.voice_generation import VoiceGenerationTask
from app.services import channel_service
from app.services.local_ai_cli.log_parser import build_execution_view
from app.services.local_ai_cli.runner import (
    Stage1CancelledError,
    Stage1ExecutionError,
    check_cli_status,
    get_adapter,
    run_stage1_cli_session,
)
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
_STAGE1_WORKER_WAKE = threading.Event()
_RUNTIME_LOCK = threading.Lock()
_ACTIVE_CANCEL_EVENTS: dict[str, threading.Event] = {}


def tasks_root_dir(workspace: Path | None = None, *, create: bool = False) -> Path:
    base = (workspace or get_settings().workspace_dir).expanduser().resolve()
    root = base / "storyboard_tasks"
    if create:
        root.mkdir(parents=True, exist_ok=True)
    return root


def task_dir(task: StoryboardGenerationTask) -> Path:
    base = Path(task.workspace) if task.workspace else get_settings().workspace_dir
    return tasks_root_dir(base, create=False) / task.id


def task_work_dir(task: StoryboardGenerationTask) -> Path:
    return task_dir(task) / "work"


def task_stage1_run_dir(task: StoryboardGenerationTask) -> Path:
    return task_dir(task) / "stage1_run"


def task_cli_log_path(task: StoryboardGenerationTask) -> Path:
    return task_stage1_run_dir(task) / "cli_output.log"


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
    if resolved.stat().st_size > MAX_STAGE1_JSON_BYTES:
        raise HTTPException(422, f"stage1_master.json 文件过大（上限 {MAX_STAGE1_JSON_BYTES // (1024 * 1024)} MB）")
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


class _DuplicateVoiceStage1Error(Exception):
    """Internal sentinel raised when an active/non-cancelled storyboard task already exists for a voice task."""

    def __init__(self, existing_task_id: str) -> None:
        super().__init__(existing_task_id)
        self.existing_task_id = existing_task_id


def _enqueue_stage1_cli_task(
    session: Session,
    *,
    srt_bytes: bytes,
    source_filename: str,
    channel_id: str,
    voice_task_id: str | None = None,
    default_title: str = "",
    source_type: str = "cli_manual",
    cli_provider: str | None = None,
    auto_continue_deepseek: bool | None = None,
    project_title: str | None = None,
    auto_import: bool | None = None,
    routing_mode: RoutingMode | None = None,
    batch_size: int | None = None,
    concurrency: int | None = None,
    max_repair_rounds: int | None = None,
    execution_mode: DeepSeekExecutionMode | None = None,
    skip_if_existing_for_voice: bool = False,
) -> StoryboardGenerationTask:
    channel = channel_service.get_channel_or_404(session, channel_id.strip())
    prompt_row = channel_service.get_active_prompt_by_role(session, channel.id, "storyboard_stage1")
    if prompt_row is None or not prompt_row.content.strip():
        raise HTTPException(
            400,
            f"频道「{channel.name}」未配置已启用的「分镜头策划 (storyboard_stage1)」提示词，请先前往频道管理完善。",
        )

    template_path = channel_service.resolve_channel_template_path(channel)
    if not template_path.is_file():
        raise HTTPException(400, f"缺少分镜 Excel 模板文件：{template_path.name}，无法执行分镜策划。")

    settings = get_settings()
    raw_provider = (cli_provider or channel.cli_provider or settings.local_ai_cli_provider or "codex").strip()
    try:
        adapter = get_adapter(raw_provider)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    effective_provider = adapter.provider_id

    defaults = channel_service.parse_storyboard_defaults(channel.storyboard_defaults_json)
    effective_auto_continue = (
        bool(auto_continue_deepseek)
        if auto_continue_deepseek is not None
        else bool(channel.auto_continue_deepseek)
    )
    effective_routing: RoutingMode = routing_mode or defaults["routing_mode"]  # type: ignore[assignment]
    effective_batch_size = int(batch_size or defaults["batch_size"])
    effective_concurrency = int(concurrency or defaults["concurrency"])
    effective_repairs = int(
        max_repair_rounds if max_repair_rounds is not None else defaults["max_repair_rounds"]
    )
    effective_auto_import = bool(defaults["auto_import"] if auto_import is None else auto_import)
    effective_exec_mode = normalize_execution_mode(execution_mode or defaults.get("execution_mode"))

    resolved_title = (project_title or "").strip() or default_title or Path(source_filename).stem
    workspace = settings.workspace_dir.expanduser().resolve()

    options_extra: dict[str, Any] = {
        "execution_mode": effective_exec_mode,
        "aspect_ratio": channel.aspect_ratio or "16:9",
        "template_path": str(template_path),
    }

    begin_immediate(session)
    if skip_if_existing_for_voice and voice_task_id:
        existing_id = session.exec(
            select(StoryboardGenerationTask.id)
            .where(
                StoryboardGenerationTask.voice_task_id == voice_task_id,
                StoryboardGenerationTask.status != "cancelled",
            )
            .limit(1)
        ).first()
        if existing_id is not None:
            session.rollback()
            raise _DuplicateVoiceStage1Error(str(existing_id))
    task_id = new_record_id(session, StoryboardGenerationTask)
    t_dir = tasks_root_dir(workspace) / task_id
    t_dir.mkdir(parents=True, exist_ok=True)
    staged_srt = t_dir / "subtitle.srt"
    xlsx_target = t_dir / f"{safe_file_stem(resolved_title, 'storyboard')}_TubeAiFolw.xlsx"
    try:
        write_bytes_atomic(staged_srt, srt_bytes)
    except OSError as exc:
        session.rollback()
        shutil.rmtree(t_dir, ignore_errors=True)
        raise HTTPException(500, "无法保存 SRT 字幕文件到任务目录。") from exc

    flow_desc = "自动继续 DeepSeek" if effective_auto_continue else "完成后暂停待确认"
    init_log = (
        f"[STAGE1_QUEUED] 已创建本地 CLI 分镜策划任务（频道={channel.name}，"
        f"CLI={effective_provider}，字幕={source_filename}，流转策略={flow_desc}）"
    )
    now = utc_now_iso()
    task = StoryboardGenerationTask(
        id=task_id,
        source_type=source_type,
        source_filename=source_filename,
        project_title=resolved_title,
        channel_id=channel.id,
        voice_task_id=voice_task_id,
        workspace=str(workspace),
        stage1_provider=effective_provider,
        auto_continue_deepseek=effective_auto_continue,
        stage1_attempts=0,
        stage1_path="",
        srt_path=str(staged_srt),
        output_xlsx_path=str(xlsx_target),
        status="stage1_queued",
        auto_import=effective_auto_import,
        routing_mode=effective_routing,
        batch_size=effective_batch_size,
        concurrency=effective_concurrency,
        max_repair_rounds=effective_repairs,
        resume=True,
        options_json=json.dumps(options_extra, ensure_ascii=False),
        logs_json=json.dumps([init_log], ensure_ascii=False),
        created_at=now,
        updated_at=now,
    )
    session.add(task)
    session.commit()
    session.refresh(task)
    wake_stage1_worker()
    return task


def create_stage1_cli_task(
    session: Session,
    *,
    voice_task_id: str,
    channel_id: str,
    source_type: str = "cli_manual",
    cli_provider: str | None = None,
    auto_continue_deepseek: bool | None = None,
    project_title: str | None = None,
    auto_import: bool | None = None,
    routing_mode: RoutingMode | None = None,
    batch_size: int | None = None,
    concurrency: int | None = None,
    max_repair_rounds: int | None = None,
    execution_mode: DeepSeekExecutionMode | None = None,
    skip_if_existing_for_voice: bool = False,
) -> StoryboardGenerationTask:
    """Create a persistent storyboard task that first generates stage1_master.json via local AI CLI."""
    voice, voice_title = _voice_task_title(session, voice_task_id.strip())
    if voice.status != "completed":
        raise HTTPException(409, "所选配音任务尚未完成，无法发起分镜策划")
    srt_source = _resolve_srt_for_voice(voice)
    if srt_source is None or not srt_source.is_file():
        raise HTTPException(409, "所选配音任务尚未生成可用的 SRT 字幕文件")

    try:
        if srt_source.stat().st_size > MAX_STAGE1_JSON_BYTES:
            raise HTTPException(422, f"SRT 字幕文件过大（上限 {MAX_STAGE1_JSON_BYTES // (1024 * 1024)} MB）")
        srt_bytes = srt_source.read_bytes()
    except OSError as exc:
        raise HTTPException(500, "无法读取配音任务的 SRT 字幕文件。") from exc

    return _enqueue_stage1_cli_task(
        session,
        srt_bytes=srt_bytes,
        source_filename="subtitle.srt",
        channel_id=channel_id,
        voice_task_id=voice.id,
        default_title=voice_title or Path(srt_source).stem,
        source_type=source_type,
        cli_provider=cli_provider,
        auto_continue_deepseek=auto_continue_deepseek,
        project_title=project_title,
        auto_import=auto_import,
        routing_mode=routing_mode,
        batch_size=batch_size,
        concurrency=concurrency,
        max_repair_rounds=max_repair_rounds,
        execution_mode=execution_mode,
        skip_if_existing_for_voice=skip_if_existing_for_voice,
    )


def create_stage1_cli_task_from_srt(
    session: Session,
    *,
    srt_bytes: bytes,
    srt_filename: str,
    channel_id: str,
    source_type: str = "cli_srt_upload",
    cli_provider: str | None = None,
    auto_continue_deepseek: bool | None = None,
    project_title: str | None = None,
    auto_import: bool | None = None,
    routing_mode: RoutingMode | None = None,
    batch_size: int | None = None,
    concurrency: int | None = None,
    max_repair_rounds: int | None = None,
    execution_mode: DeepSeekExecutionMode | None = None,
) -> StoryboardGenerationTask:
    """Create a Stage 1 local CLI task directly from an uploaded .srt subtitle file."""
    safe_srt = _safe_filename(srt_filename, suffix=".srt")
    if not srt_bytes or len(srt_bytes) > MAX_STAGE1_JSON_BYTES:
        raise HTTPException(422, "字幕 .srt 文件不能为空且不能超过 20 MB")
    return _enqueue_stage1_cli_task(
        session,
        srt_bytes=srt_bytes,
        source_filename=safe_srt,
        channel_id=channel_id,
        voice_task_id=None,
        default_title=Path(safe_srt).stem,
        source_type=source_type,
        cli_provider=cli_provider,
        auto_continue_deepseek=auto_continue_deepseek,
        project_title=project_title,
        auto_import=auto_import,
        routing_mode=routing_mode,
        batch_size=batch_size,
        concurrency=concurrency,
        max_repair_rounds=max_repair_rounds,
        execution_mode=execution_mode,
        skip_if_existing_for_voice=False,
    )


def maybe_enqueue_stage1_for_voice(voice_task_id: str) -> str | None:
    """Idempotent hook invoked when a TTS task finishes with SRT subtitles ready."""
    try:
        with Session(engine) as session:
            voice = session.get(VoiceGenerationTask, voice_task_id)
            if voice is None or voice.status != "completed" or voice.subtitle_status != "ready":
                return None
            channel, reason = channel_service.resolve_channel_for_voice_task(session, voice)
            if channel is None:
                logger.info(
                    "Skip auto Stage 1 trigger for voice task %s: channel unresolved (%s)",
                    voice_task_id,
                    reason,
                )
                return None
            if not channel.auto_trigger_stage1:
                return None
            prompt_row = channel_service.get_active_prompt_by_role(session, channel.id, "storyboard_stage1")
            if prompt_row is None or not prompt_row.content.strip():
                logger.warning(
                    "Skip auto Stage 1 trigger for voice task %s: channel %s missing storyboard_stage1 prompt",
                    voice_task_id,
                    channel.name,
                )
                return None
            try:
                task = create_stage1_cli_task(
                    session,
                    voice_task_id=voice.id,
                    channel_id=channel.id,
                    source_type="cli_auto",
                    skip_if_existing_for_voice=True,
                )
            except _DuplicateVoiceStage1Error as dup:
                logger.info(
                    "Skip duplicate auto Stage 1 trigger for voice task %s: existing storyboard task %s",
                    voice_task_id,
                    dup.existing_task_id,
                )
                return None
            except HTTPException as exc:
                logger.warning(
                    "Skip auto Stage 1 trigger for voice task %s (channel=%s): %s",
                    voice_task_id,
                    channel.name,
                    exc.detail,
                )
                return None
            logger.info(
                "Auto-enqueued Stage 1 CLI task %s for voice task %s (channel=%s)",
                task.id,
                voice.id,
                channel.name,
            )
            return task.id
    except Exception:
        logger.exception("Auto Stage 1 trigger failed for voice task %s", voice_task_id)
        return None


def continue_to_deepseek(
    session: Session,
    task_id: str,
    *,
    auto_import: bool | None = None,
    routing_mode: RoutingMode | None = None,
    batch_size: int | None = None,
    concurrency: int | None = None,
    execution_mode: DeepSeekExecutionMode | None = None,
) -> StoryboardGenerationTask:
    """Release a stage1_ready task into the DeepSeek Stage 2/3 pipeline."""
    settings = get_settings()
    if not settings.deepseek_api_key:
        raise HTTPException(400, "未配置 DeepSeek API Key，请先前往「系统设置 → 常规设置」配置。")
    preview_task = get_task_or_404(session, task_id)
    if preview_task.status != "stage1_ready":
        raise HTTPException(409, "仅已完成 Stage 1 待确认的任务可继续进入 DeepSeek 生成")
    stage1_file = Path(preview_task.stage1_path) if preview_task.stage1_path else None
    if stage1_file is None or not stage1_file.is_file():
        raise HTTPException(404, "stage1_master.json 文件不存在，无法继续 DeepSeek 生成")

    try:
        master = load_stage1_master(stage1_file)
    except ValueError as exc:
        raise HTTPException(422, f"stage1_master.json 校验失败：{exc}") from exc

    effective_batch_size = int(batch_size) if batch_size is not None else preview_task.batch_size
    effective_routing = routing_mode if routing_mode is not None else preview_task.routing_mode
    batches = plan_batches(master, batch_size=effective_batch_size, routing_mode=effective_routing)  # type: ignore[arg-type]

    session.rollback()
    begin_immediate(session)
    task = get_task_or_404(session, task_id)
    if task.status != "stage1_ready":
        session.rollback()
        raise HTTPException(409, "仅已完成 Stage 1 待确认的任务可继续进入 DeepSeek 生成")

    if auto_import is not None:
        task.auto_import = bool(auto_import)
    if routing_mode is not None:
        task.routing_mode = routing_mode
    if batch_size is not None:
        task.batch_size = int(batch_size)
    if concurrency is not None:
        task.concurrency = int(concurrency)

    options = _load_options(task)
    if execution_mode is not None:
        options["execution_mode"] = normalize_execution_mode(execution_mode)
    task.options_json = json.dumps(options, ensure_ascii=False)

    if task.batch_size != effective_batch_size or task.routing_mode != effective_routing:
        batches = plan_batches(master, batch_size=task.batch_size, routing_mode=task.routing_mode)  # type: ignore[arg-type]
    task.shots_count = len(master.shots)
    task.cues_count = len(master.cues)
    task.assets_count = len(master.assets)
    task.hero_shots_count = master.hero_count
    task.total_batches = len(batches)
    task.completed_batches = 0
    task.status = "queued"
    task.error_message = None
    task.finished_at = None
    task.updated_at = utc_now_iso()
    logs = _append_log(
        _load_logs(task),
        f"[QUEUED] 用户已确认 Stage 1，进入 DeepSeek 分镜生成队列（共 {len(batches)} 批，路由={task.routing_mode}）",
    )
    task.logs_json = json.dumps(logs, ensure_ascii=False)
    session.add(task)
    session.commit()
    session.refresh(task)
    wake_worker()
    return task


def _load_options(task: StoryboardGenerationTask) -> dict[str, Any]:
    try:
        parsed = json.loads(task.options_json or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def _task_execution_mode(task: StoryboardGenerationTask) -> DeepSeekExecutionMode:
    options = _load_options(task)
    return normalize_execution_mode(options.get("execution_mode"))


def serialize_task(
    session: Session,
    task: StoryboardGenerationTask,
    *,
    include_execution_view: bool = False,
    voice_titles: dict[str, str] | None = None,
    existing_books: set[str] | None = None,
    channel_names: dict[str, str] | None = None,
) -> dict[str, Any]:
    work_dir = task_work_dir(task)
    xlsx_path = task_xlsx_path(task)
    cli_log_path = task_cli_log_path(task)
    cli_log_exists = cli_log_path.is_file()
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
        if voice_titles is not None:
            voice_title = voice_titles.get(task.voice_task_id)
        else:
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

    if existing_books is not None:
        book_exists = bool(task.book_id and task.book_id in existing_books)
    else:
        book_exists = bool(task.book_id and session.get(ShotBook, task.book_id) is not None)

    channel_name: str | None = None
    if task.channel_id:
        if channel_names is not None:
            channel_name = channel_names.get(task.channel_id)
        else:
            channel_row = session.get(Channel, task.channel_id)
            channel_name = channel_row.name if channel_row else None
    try:
        stage1_summary = json.loads(task.stage1_summary_json) if task.stage1_summary_json else None
    except json.JSONDecodeError:
        stage1_summary = None
    stage1_exists = bool(task.stage1_path and Path(task.stage1_path).is_file())
    execution_view = (
        build_execution_view(
            task_status=task.status,
            stage1_provider=task.stage1_provider,
            logs=logs,
            cli_log_path=cli_log_path if cli_log_exists else None,
            stage1_attempts=task.stage1_attempts,
            completed_batches=task.completed_batches,
            total_batches=task.total_batches,
            waiting_for_off_peak=waiting_for_off_peak,
        )
        if include_execution_view
        else None
    )
    payload: dict[str, Any] = {
        "id": task.id,
        "source_type": task.source_type,
        "source_filename": task.source_filename,
        "project_title": task.project_title,
        "channel_id": task.channel_id,
        "channel_name": channel_name,
        "stage1_provider": task.stage1_provider,
        "auto_continue_deepseek": bool(task.auto_continue_deepseek),
        "stage1_attempts": task.stage1_attempts,
        "stage1_session_id": task.stage1_session_id,
        "stage1_summary": stage1_summary,
        "stage1_exists": stage1_exists,
        "cli_log_exists": cli_log_exists,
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
    if execution_view is not None:
        payload["execution_view"] = execution_view
    return payload


def list_tasks(session: Session, limit: int = 50) -> list[dict[str, Any]]:
    rows = session.exec(
        select(StoryboardGenerationTask)
        .order_by(StoryboardGenerationTask.created_at.desc(), StoryboardGenerationTask.id.desc())
        .limit(limit)
    ).all()
    if not rows:
        return []
    voice_ids = {row.voice_task_id for row in rows if row.voice_task_id}
    book_ids = {row.book_id for row in rows if row.book_id}
    channel_ids = {row.channel_id for row in rows if row.channel_id}

    voice_titles: dict[str, str] = {}
    if voice_ids:
        for vid, vtitle in session.exec(
            select(
                VoiceGenerationTask.id,
                func.coalesce(
                    VoiceGenerationTask.display_name,
                    func.nullif(VideoPlan.title, ""),
                    VoiceGenerationTask.output_filename,
                ),
            )
            .select_from(VoiceGenerationTask)
            .outerjoin(VideoPlan, VideoPlan.id == VoiceGenerationTask.plan_id)
            .where(VoiceGenerationTask.id.in_(voice_ids))
        ).all():
            if vtitle:
                voice_titles[str(vid)] = str(vtitle)

    existing_books: set[str] = set()
    if book_ids:
        existing_books = {
            str(bid)
            for bid in session.exec(select(ShotBook.id).where(ShotBook.id.in_(book_ids))).all()
        }

    channel_names: dict[str, str] = {}
    if channel_ids:
        for cid, cname in session.exec(
            select(Channel.id, Channel.name).where(Channel.id.in_(channel_ids))
        ).all():
            channel_names[str(cid)] = str(cname)

    return [
        serialize_task(
            session,
            row,
            voice_titles=voice_titles,
            existing_books=existing_books,
            channel_names=channel_names,
        )
        for row in rows
    ]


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
    if task.status in ("queued", "stage1_queued"):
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
    begin_immediate(session)
    task = get_task_or_404(session, task_id)
    if task.status in STORYBOARD_TASK_ACTIVE_STATUSES:
        raise HTTPException(409, "任务正在排队或运行中，无需重试")
    if task.status == "stage1_ready":
        raise HTTPException(409, "Stage 1 已就绪，请点击「继续 DeepSeek 生成」进入下一阶段")

    stage1_file = Path(task.stage1_path) if task.stage1_path else None
    stage1_missing = stage1_file is None or not stage1_file.is_file()

    # If this is a CLI-driven task whose Stage 1 hasn't produced a valid file yet,
    # clean stale sandbox artifacts and re-queue into Stage 1 CLI worker without requiring DeepSeek key upfront.
    if task.stage1_provider != "upload" and stage1_missing:
        srt_file = Path(task.srt_path) if task.srt_path else None
        if not task.channel_id or srt_file is None or not srt_file.is_file():
            raise HTTPException(404, "缺少频道或字幕文件，无法重试 Stage 1")
        run_dir = task_stage1_run_dir(task)
        now = utc_now_iso()
        task.status = "stage1_queued"
        task.cancelling = False
        task.stage1_attempts = 0
        task.stage1_session_id = None
        task.stage1_summary_json = None
        task.error_message = None
        task.finished_at = None
        task.updated_at = now
        logs = _append_log(_load_logs(task), "[RETRY] 已清理上次 Stage 1 沙箱并重新加入本地 CLI 队列…")
        task.logs_json = json.dumps(logs, ensure_ascii=False)
        session.add(task)
        session.commit()
        session.refresh(task)
        if run_dir.is_dir():
            shutil.rmtree(run_dir, ignore_errors=True)
        wake_stage1_worker()
        return task

    settings = get_settings()
    if not settings.deepseek_api_key:
        raise HTTPException(400, "未配置 DeepSeek API Key，请先前往「系统设置 → 常规设置」配置。")
    if stage1_missing:
        raise HTTPException(404, "原始 stage1_master.json 文件已丢失，请重新上传创建任务")

    cleanup_work_dir: Path | None = None
    cleanup_xlsx_path: Path | None = None
    if not resume:
        cleanup_work_dir = task_work_dir(task)
        cleanup_xlsx_path = task_xlsx_path(task)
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
    if cleanup_work_dir is not None and cleanup_work_dir.is_dir():
        shutil.rmtree(cleanup_work_dir, ignore_errors=True)
    if cleanup_xlsx_path is not None:
        cleanup_xlsx_path.unlink(missing_ok=True)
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
    if fresh.status in STORYBOARD_TASK_ACTIVE_STATUSES:
        session.rollback()
        raise HTTPException(409, "任务状态已变为排队或运行中，无法完成导入绑定。")
    fresh.book_id = book.id
    if voice_task_id is not None:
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
    """Mark tasks left in running states from an unclean shutdown as failed with checkpoints intact.

    Never auto-resubmits to local CLI or DeepSeek on restart to avoid unintended runs/billing.
    """
    stale = session.exec(
        select(StoryboardGenerationTask).where(
            StoryboardGenerationTask.status.in_(("running", "stage1_running", "stage1_validating"))
        )
    ).all()
    if not stale:
        return 0
    now = utc_now_iso()
    for task in stale:
        was_stage1 = task.status in ("stage1_running", "stage1_validating")
        task.status = "failed"
        task.cancelling = False
        task.finished_at = now
        task.updated_at = now
        task.error_message = (
            "引擎重启导致 Stage 1 本地 CLI 中断，可点击重试重新生成。"
            if was_stage1
            else "引擎重启导致任务中断，已完成批次断点已保留，可点击断点续传继续。"
        )
        logs = _load_logs(task)
        logs = _append_log(logs, "[RECOVER] 检测到上次运行异常中断，已标记为失败等待人工重试。")
        task.logs_json = json.dumps(logs, ensure_ascii=False)
        session.add(task)
    session.commit()
    return len(stale)


def wake_worker() -> None:
    _WORKER_WAKE.set()


def wake_stage1_worker() -> None:
    _STAGE1_WORKER_WAKE.set()


def request_stop() -> None:
    _WORKER_WAKE.set()
    _STAGE1_WORKER_WAKE.set()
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


def start_stage1_worker() -> tuple[threading.Event, threading.Thread]:
    stop = threading.Event()
    thread = threading.Thread(
        target=_stage1_worker_loop,
        args=(stop,),
        name="storyboard-stage1-cli-worker",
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
            select(StoryboardGenerationTask.id, StoryboardGenerationTask.options_json)
            .where(StoryboardGenerationTask.status == "queued")
            .order_by(StoryboardGenerationTask.created_at.asc(), StoryboardGenerationTask.id.asc())
        ).all()

        def _is_immediate(options_json: str | None) -> bool:
            try:
                parsed = json.loads(options_json or "{}")
            except json.JSONDecodeError:
                parsed = {}
            return normalize_execution_mode(parsed.get("execution_mode") if isinstance(parsed, dict) else None) == "immediate"

        has_runnable = any(_is_immediate(opts_json) or off_peak_now for _, opts_json in preview)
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
        template_str = extra.get("template_path")
        custom_template = (
            Path(template_str)
            if isinstance(template_str, str) and template_str and Path(template_str).is_file()
            else None
        )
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
            template_path=custom_template,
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
    # Re-check DB cancelling flag after registering cancel_event to close claim->register race window.
    with Session(engine) as check_session:
        current_row = check_session.get(StoryboardGenerationTask, task_id)
        if current_row is None or current_row.cancelling or current_row.status == "cancelled":
            cancel_event.set()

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
        try:
            with Session(engine) as progress_session:
                begin_immediate(progress_session)
                row = progress_session.get(StoryboardGenerationTask, task_id)
                if row and row.status == "running":
                    row.completed_batches = snapshot_done
                    row.logs_json = json.dumps(snapshot_logs, ensure_ascii=False)
                    row.updated_at = utc_now_iso()
                    progress_session.add(row)
                    progress_session.commit()
                else:
                    progress_session.rollback()
        except Exception as exc:
            logger.warning("Failed to flush storyboard progress for %s: %s", task_id, exc)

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

        is_smoke_test = bool(options.max_batches and result.authored_shots < result.total_shots)
        missing_shots = max(0, result.total_shots - result.authored_shots)
        if result.output_xlsx:
            verdict = "已生成可导入的 .xlsx"
        elif is_smoke_test:
            verdict = f"已完成前 {result.completed_batches} 批试跑并保存断点"
        else:
            verdict = f"批次已执行完毕，但仍有 {missing_shots} 个镜头缺失，未能组装 .xlsx"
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
            begin_immediate(finish_session)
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
                    row.error_message = (
                        None
                        if is_smoke_test
                        else f"仍有 {missing_shots} 个镜头缺失，未生成 .xlsx，请查看 QA 问题并断点续传。"
                    )
                row.logs_json = json.dumps(final_logs, ensure_ascii=False)
                finish_session.add(row)
                finish_session.commit()
            else:
                finish_session.rollback()

    except OffPeakPausedError as exc:
        logger.info("Storyboard task %s paused for DeepSeek peak window: %s", task_id, exc)
        with log_lock:
            final_logs = _append_log(list(logs_buffer), f"[WAIT] {exc}")
            snapshot_done = completed_batches
        with Session(engine) as finish_session:
            begin_immediate(finish_session)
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
            else:
                finish_session.rollback()

    except GenerationCancelledError:
        logger.info("Storyboard task %s cancelled", task_id)
        with log_lock:
            final_logs = _append_log(list(logs_buffer), "[CANCELLED] 任务已取消，已完成批次断点已保留。")
        with Session(engine) as finish_session:
            begin_immediate(finish_session)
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
            else:
                finish_session.rollback()

    except (ValueError, DeepSeekAPIError, OSError) as exc:
        logger.warning("Storyboard task %s failed: %s", task_id, exc)
        with log_lock:
            final_logs = _append_log(list(logs_buffer), f"[ERROR] {exc}")
        with Session(engine) as finish_session:
            begin_immediate(finish_session)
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
            else:
                finish_session.rollback()

    except Exception as exc:
        logger.exception("Unexpected error during storyboard task %s", task_id)
        message = f"生成过程发生异常：{exc}"
        with log_lock:
            final_logs = _append_log(list(logs_buffer), f"[ERROR] {message}")
        with Session(engine) as finish_session:
            begin_immediate(finish_session)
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
            else:
                finish_session.rollback()
    finally:
        with _RUNTIME_LOCK:
            _ACTIVE_CANCEL_EVENTS.pop(task_id, None)


def _worker_loop(stop: threading.Event) -> None:
    while not stop.is_set():
        _WORKER_WAKE.clear()
        try:
            task_id = _claim_next_task()
            if task_id is None:
                _WORKER_WAKE.wait(timeout=2.0)
                continue
            _execute_task(task_id, stop)
        except Exception:
            logger.exception("Storyboard worker loop encountered unexpected error; backing off")
            stop.wait(timeout=2.0)
    with _RUNTIME_LOCK:
        for event in _ACTIVE_CANCEL_EVENTS.values():
            event.set()


def _claim_next_stage1_task() -> str | None:
    with Session(engine) as session:
        preview = session.exec(
            select(StoryboardGenerationTask.id)
            .where(StoryboardGenerationTask.status == "stage1_queued")
            .order_by(StoryboardGenerationTask.created_at.asc(), StoryboardGenerationTask.id.asc())
            .limit(1)
        ).first()
        if preview is None:
            return None
        session.rollback()

        begin_immediate(session)
        task = session.exec(
            select(StoryboardGenerationTask)
            .where(StoryboardGenerationTask.status == "stage1_queued")
            .order_by(StoryboardGenerationTask.created_at.asc(), StoryboardGenerationTask.id.asc())
            .limit(1)
        ).first()
        if task is None:
            session.rollback()
            return None
        now = utc_now_iso()
        task.status = "stage1_running"
        task.cancelling = False
        task.started_at = task.started_at or now
        task.finished_at = None
        task.error_message = None
        task.updated_at = now
        logs = _append_log(
            _load_logs(task),
            f"[STAGE1_START] 本地 CLI Worker（{task.stage1_provider}）开始生成 stage1_master.json…",
        )
        task.logs_json = json.dumps(logs, ensure_ascii=False)
        session.add(task)
        session.commit()
        return task.id


def _execute_stage1_task(task_id: str, stop: threading.Event) -> None:
    with Session(engine) as session:
        task = session.get(StoryboardGenerationTask, task_id)
        if task is None:
            return
        if not task.channel_id:
            task.status = "failed"
            task.error_message = "任务缺少频道关联，无法抓取分镜头策划提示词。"
            task.finished_at = utc_now_iso()
            session.add(task)
            session.commit()
            return
        channel = session.get(Channel, task.channel_id)
        if channel is None:
            task.status = "failed"
            task.error_message = "关联频道已被删除，无法执行 Stage 1。"
            task.finished_at = utc_now_iso()
            session.add(task)
            session.commit()
            return
        prompt_row = channel_service.get_active_prompt_by_role(session, channel.id, "storyboard_stage1")
        if prompt_row is None or not prompt_row.content.strip():
            task.status = "failed"
            task.error_message = f"频道「{channel.name}」未启用分镜头策划 (storyboard_stage1) 提示词。"
            task.finished_at = utc_now_iso()
            session.add(task)
            session.commit()
            return

        srt_path = Path(task.srt_path) if (task.srt_path and Path(task.srt_path).is_file()) else None
        if srt_path is None:
            task.status = "failed"
            task.error_message = "任务的 SRT 字幕文件不存在，无法执行 Stage 1。"
            task.finished_at = utc_now_iso()
            session.add(task)
            session.commit()
            return

        extra = _load_options(task)
        template_str = extra.get("template_path")
        template_path = (
            Path(template_str)
            if template_str and Path(template_str).is_file()
            else channel_service.resolve_channel_template_path(channel)
        )
        style_bible_path = channel_service.channel_asset_path(channel, "style_bible")
        run_dir = task_stage1_run_dir(task)
        t_dir = task_dir(task)
        provider = task.stage1_provider or "codex"
        channel_name = channel.name
        prompt_content = prompt_row.content
        project_title = task.project_title or Path(srt_path).stem
        aspect_ratio = str(extra.get("aspect_ratio") or channel.aspect_ratio or "16:9")
        max_repairs = int(task.max_repair_rounds)
        auto_continue = bool(task.auto_continue_deepseek)
        batch_size = int(task.batch_size)
        routing_mode: RoutingMode = task.routing_mode  # type: ignore[assignment]
        initial_logs = _load_logs(task)

    cancel_event = threading.Event()
    if stop.is_set():
        cancel_event.set()
    with _RUNTIME_LOCK:
        _ACTIVE_CANCEL_EVENTS[task_id] = cancel_event
    with Session(engine) as check_session:
        current_row = check_session.get(StoryboardGenerationTask, task_id)
        if current_row is None or current_row.cancelling or current_row.status == "cancelled":
            cancel_event.set()

    log_lock = threading.Lock()
    logs_buffer = list(initial_logs)
    last_flush = 0.0

    def _flush_logs(force: bool = False) -> None:
        nonlocal last_flush
        with log_lock:
            now_mono = time.monotonic()
            if not force and (now_mono - last_flush) < _PROGRESS_FLUSH_INTERVAL_SECONDS:
                return
            last_flush = now_mono
            snapshot = list(logs_buffer)
        try:
            with Session(engine) as progress_session:
                begin_immediate(progress_session)
                row = progress_session.get(StoryboardGenerationTask, task_id)
                if row and row.status in STORYBOARD_TASK_STAGE1_STATUSES:
                    row.logs_json = json.dumps(snapshot, ensure_ascii=False)
                    row.updated_at = utc_now_iso()
                    progress_session.add(row)
                    progress_session.commit()
                else:
                    progress_session.rollback()
        except Exception as exc:
            logger.warning("Failed to flush Stage 1 logs for %s: %s", task_id, exc)

    def _on_log(line: str) -> None:
        if stop.is_set():
            cancel_event.set()
        with log_lock:
            logs_buffer[:] = _append_log(logs_buffer, line)
        _flush_logs(force=False)

    def _on_attempt(attempt: int, session_id: str | None) -> None:
        try:
            with Session(engine) as att_session:
                begin_immediate(att_session)
                row = att_session.get(StoryboardGenerationTask, task_id)
                if row:
                    row.stage1_attempts = attempt
                    if session_id:
                        row.stage1_session_id = session_id
                    row.updated_at = utc_now_iso()
                    att_session.add(row)
                    att_session.commit()
                else:
                    att_session.rollback()
        except Exception as exc:
            logger.warning("Failed to update Stage 1 attempt for %s: %s", task_id, exc)

    def _on_status(next_status: str) -> None:
        if next_status not in ("stage1_running", "stage1_validating"):
            return
        try:
            with Session(engine) as status_session:
                begin_immediate(status_session)
                row = status_session.get(StoryboardGenerationTask, task_id)
                if row and row.status in STORYBOARD_TASK_STAGE1_STATUSES and row.status != next_status:
                    row.status = next_status
                    row.updated_at = utc_now_iso()
                    status_session.add(row)
                    status_session.commit()
                else:
                    status_session.rollback()
        except Exception as exc:
            logger.warning("Failed to update Stage 1 status for %s: %s", task_id, exc)

    try:
        outcome = run_stage1_cli_session(
            run_dir=run_dir,
            provider=provider,
            channel_name=channel_name,
            channel_prompt_content=prompt_content,
            project_title=project_title,
            srt_path=srt_path,
            template_path=template_path,
            style_bible_path=style_bible_path,
            aspect_ratio=aspect_ratio,
            max_repair_rounds=max_repairs,
            cancel_event=cancel_event,
            log_callback=_on_log,
            attempt_callback=_on_attempt,
            status_callback=_on_status,
        )

        # Archive validated stage1_master.json to canonical task location
        canonical_stage1 = t_dir / "stage1_master.json"
        write_bytes_atomic(canonical_stage1, outcome.stage1_path.read_bytes())

        batches = plan_batches(outcome.master, batch_size=batch_size, routing_mode=routing_mode)
        summary = {
            "provider": provider,
            "attempts": outcome.attempts,
            "duration_seconds": outcome.duration_seconds,
            "stats": outcome.validation.get("stats") or {},
            "warnings": outcome.warnings[:20],
        }
        has_deepseek_key = bool(get_settings().deepseek_api_key)
        should_enqueue_deepseek = auto_continue and has_deepseek_key

        with log_lock:
            final_logs = list(logs_buffer)
        final_logs = _append_log(
            final_logs,
            f"[STAGE1_DONE] stage1_master.json 校验通过（镜头={len(outcome.master.shots)}，"
            f"字幕={len(outcome.master.cues)}，资产={len(outcome.master.assets)}，耗时={outcome.duration_seconds}s）",
        )
        if should_enqueue_deepseek:
            final_logs = _append_log(
                final_logs,
                f"[QUEUED] 已开启自动继续，转入 DeepSeek 分镜生成队列（共 {len(batches)} 批）",
            )
        elif auto_continue and not has_deepseek_key:
            final_logs = _append_log(
                final_logs,
                "[STAGE1_READY] 已完成 Stage 1，但未配置 DeepSeek API Key，任务暂停待确认。",
            )
        else:
            final_logs = _append_log(
                final_logs,
                "[STAGE1_READY] Stage 1 已完成，等待人工确认后点击「继续 DeepSeek 生成」。",
            )

        with Session(engine) as finish_session:
            begin_immediate(finish_session)
            row = finish_session.get(StoryboardGenerationTask, task_id)
            if row is not None:
                now = utc_now_iso()
                row.stage1_path = str(canonical_stage1)
                row.source_filename = canonical_stage1.name
                row.shots_count = len(outcome.master.shots)
                row.cues_count = len(outcome.master.cues)
                row.assets_count = len(outcome.master.assets)
                row.hero_shots_count = outcome.master.hero_count
                row.total_batches = len(batches)
                row.completed_batches = 0
                row.stage1_attempts = outcome.attempts
                row.stage1_session_id = outcome.session_id
                row.stage1_summary_json = json.dumps(summary, ensure_ascii=False)
                row.cancelling = False
                row.error_message = None
                row.updated_at = now
                row.status = "queued" if should_enqueue_deepseek else "stage1_ready"
                row.logs_json = json.dumps(final_logs, ensure_ascii=False)
                finish_session.add(row)
                finish_session.commit()
            else:
                finish_session.rollback()

        if should_enqueue_deepseek:
            wake_worker()

    except Stage1CancelledError:
        with log_lock:
            final_logs = _append_log(list(logs_buffer), "[CANCELLED] Stage 1 本地 CLI 任务已取消。")
        with Session(engine) as finish_session:
            begin_immediate(finish_session)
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
            else:
                finish_session.rollback()

    except (Stage1ExecutionError, ValueError, OSError) as exc:
        logger.warning("Stage 1 CLI task %s failed: %s", task_id, exc)
        with log_lock:
            final_logs = _append_log(list(logs_buffer), f"[STAGE1_ERROR] {exc}")
        with Session(engine) as finish_session:
            begin_immediate(finish_session)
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
            else:
                finish_session.rollback()

    except Exception as exc:
        logger.exception("Unexpected error during Stage 1 CLI task %s", task_id)
        message = f"Stage 1 本地 CLI 执行异常：{exc}"
        with log_lock:
            final_logs = _append_log(list(logs_buffer), f"[STAGE1_ERROR] {message}")
        with Session(engine) as finish_session:
            begin_immediate(finish_session)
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
            else:
                finish_session.rollback()
    finally:
        with _RUNTIME_LOCK:
            _ACTIVE_CANCEL_EVENTS.pop(task_id, None)


def _stage1_worker_loop(stop: threading.Event) -> None:
    while not stop.is_set():
        _STAGE1_WORKER_WAKE.clear()
        try:
            task_id = _claim_next_stage1_task()
            if task_id is None:
                _STAGE1_WORKER_WAKE.wait(timeout=2.0)
                continue
            _execute_stage1_task(task_id, stop)
        except Exception:
            logger.exception("Stage 1 worker loop encountered unexpected error; backing off")
            stop.wait(timeout=2.0)
    with _RUNTIME_LOCK:
        for event in _ACTIVE_CANCEL_EVENTS.values():
            event.set()
