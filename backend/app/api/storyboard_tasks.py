from __future__ import annotations

from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlmodel import Session

from app.config import DEFAULT_STORYBOARD_TEMPLATE_PATH, get_settings
from app.database import get_session
from app.infrastructure.file_storage import ensure_inside_workspace
from app.services import storyboard_task_service as service
from app.services.local_ai_cli.runner import check_cli_status
from app.services.storyboard_generator.models import RoutingMode
from app.services.storyboard_generator.schedule import DeepSeekExecutionMode, get_deepseek_window_status


router = APIRouter(prefix="/storyboard-tasks", tags=["storyboard-tasks"])


class StoryboardTaskFromFileRequest(BaseModel):
    """Automation ingestion contract for local AI models or scripts producing stage1_master.json."""

    stage1_path: str = Field(min_length=1)
    source_type: str = Field(default="local_ai", max_length=32)
    voice_task_id: str | None = None
    project_title: str | None = None
    srt_path: str | None = None
    auto_import: bool = True
    routing_mode: RoutingMode = "hybrid"
    batch_size: int = Field(default=15, ge=1, le=30)
    concurrency: int = Field(default=3, ge=1, le=8)
    max_repair_rounds: int = Field(default=2, ge=0, le=5)
    resume: bool = True
    max_batches: int | None = Field(default=None, ge=1, le=200)
    aspect_ratio: str | None = None
    style_prompt: str | None = None
    style_negative_prompt: str | None = None
    execution_mode: DeepSeekExecutionMode | None = None


class StoryboardTaskImportRequest(BaseModel):
    project_title: str | None = None
    voice_task_id: str | None = None
    force: bool = False


class StoryboardTaskRetryRequest(BaseModel):
    resume: bool = True
    auto_import: bool | None = None
    execution_mode: DeepSeekExecutionMode | None = None


class StoryboardTaskFromVoiceRequest(BaseModel):
    voice_task_id: str = Field(min_length=1)
    channel_id: str = Field(min_length=1)
    cli_provider: str | None = None
    auto_continue_deepseek: bool | None = None
    project_title: str | None = None
    auto_import: bool | None = None
    routing_mode: RoutingMode | None = None
    batch_size: int | None = Field(default=None, ge=1, le=30)
    concurrency: int | None = Field(default=None, ge=1, le=8)
    max_repair_rounds: int | None = Field(default=None, ge=0, le=5)
    execution_mode: DeepSeekExecutionMode | None = None


class StoryboardTaskContinueRequest(BaseModel):
    auto_import: bool | None = None
    routing_mode: RoutingMode | None = None
    batch_size: int | None = Field(default=None, ge=1, le=30)
    concurrency: int | None = Field(default=None, ge=1, le=8)
    execution_mode: DeepSeekExecutionMode | None = None


@router.get("/config")
def get_storyboard_config() -> dict:
    settings = get_settings()
    return {
        "success": True,
        "data": {
            "template_path": str(DEFAULT_STORYBOARD_TEMPLATE_PATH),
            "template_exists": DEFAULT_STORYBOARD_TEMPLATE_PATH.is_file(),
            "deepseek_configured": bool(settings.deepseek_api_key),
            "deepseek_base_url": settings.deepseek_base_url,
            "deepseek_pro_model": settings.deepseek_pro_model,
            "deepseek_flash_model": settings.deepseek_flash_model,
            "deepseek_window": get_deepseek_window_status().to_dict(),
            "local_ai_cli": check_cli_status(use_cache=True),
        },
    }


@router.get("/cli-status")
def get_cli_status(provider: str | None = Query(default=None)) -> dict:
    return {"success": True, "data": check_cli_status(provider)}


@router.post("/preview")
def preview_stage1_upload(
    file: UploadFile,
    batch_size: Annotated[int, Form(ge=1, le=30)] = 15,
    routing_mode: Annotated[RoutingMode, Form()] = "hybrid",
) -> dict:
    raw_name = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    data = file.file.read(service.MAX_STAGE1_JSON_BYTES + 1)
    preview = service.preview_stage1_bytes(
        data,
        raw_name,
        batch_size=batch_size,
        routing_mode=routing_mode,
    )
    return {"success": True, "data": preview}


@router.get("")
def list_storyboard_tasks(
    limit: int = Query(default=50, ge=1, le=200),
    session: Session = Depends(get_session),
) -> dict:
    return {"success": True, "data": service.list_tasks(session, limit=limit)}


@router.post("", status_code=201)
def create_storyboard_task(
    file: UploadFile = File(...),
    srt_file: UploadFile | None = File(default=None),
    voice_task_id: Annotated[str | None, Form()] = None,
    project_title: Annotated[str | None, Form()] = None,
    auto_import: Annotated[bool, Form()] = True,
    routing_mode: Annotated[RoutingMode, Form()] = "hybrid",
    batch_size: Annotated[int, Form(ge=1, le=30)] = 15,
    concurrency: Annotated[int, Form(ge=1, le=8)] = 3,
    max_repair_rounds: Annotated[int, Form(ge=0, le=5)] = 2,
    resume: Annotated[bool, Form()] = True,
    max_batches: Annotated[int | None, Form(ge=1, le=200)] = None,
    aspect_ratio: Annotated[str | None, Form()] = None,
    style_prompt: Annotated[str | None, Form()] = None,
    style_negative_prompt: Annotated[str | None, Form()] = None,
    execution_mode: Annotated[DeepSeekExecutionMode | None, Form()] = None,
    session: Session = Depends(get_session),
) -> dict:
    raw_name = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    data = file.file.read(service.MAX_STAGE1_JSON_BYTES + 1)
    srt_bytes: bytes | None = None
    srt_name: str | None = None
    if srt_file is not None and (srt_file.filename or "").strip():
        srt_name = (srt_file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
        srt_bytes = srt_file.file.read(service.MAX_STAGE1_JSON_BYTES + 1)

    task = service.create_task_from_json_bytes(
        session,
        data,
        raw_name,
        source_type="upload",
        voice_task_id=voice_task_id,
        project_title=project_title,
        srt_bytes=srt_bytes,
        srt_filename=srt_name,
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
    )
    return {"success": True, "data": service.serialize_task(session, task, include_execution_view=True)}


@router.post("/from-file", status_code=201)
def create_storyboard_task_from_file(
    payload: StoryboardTaskFromFileRequest,
    session: Session = Depends(get_session),
) -> dict:
    """Ingest a stage1_master.json file already generated inside the workspace (for local AI pipelines)."""
    workspace = get_settings().workspace_dir.expanduser().resolve()
    try:
        safe_stage1 = ensure_inside_workspace(Path(payload.stage1_path), workspace)
    except ValueError as exc:
        raise HTTPException(403, "Stage1 文件路径必须位于当前工作目录内") from exc

    safe_srt: Path | None = None
    if payload.srt_path:
        try:
            safe_srt = ensure_inside_workspace(Path(payload.srt_path), workspace)
        except ValueError as exc:
            raise HTTPException(403, "字幕文件路径必须位于当前工作目录内") from exc

    task = service.create_task_from_file(
        session,
        safe_stage1,
        source_type=payload.source_type,
        voice_task_id=payload.voice_task_id,
        project_title=payload.project_title,
        srt_path=safe_srt,
        auto_import=payload.auto_import,
        routing_mode=payload.routing_mode,
        batch_size=payload.batch_size,
        concurrency=payload.concurrency,
        max_repair_rounds=payload.max_repair_rounds,
        resume=payload.resume,
        max_batches=payload.max_batches,
        aspect_ratio=payload.aspect_ratio,
        style_prompt=payload.style_prompt,
        style_negative_prompt=payload.style_negative_prompt,
        execution_mode=payload.execution_mode,
    )
    return {"success": True, "data": service.serialize_task(session, task, include_execution_view=True)}


@router.post("/from-voice", status_code=201)
def create_storyboard_task_from_voice(
    payload: StoryboardTaskFromVoiceRequest,
    session: Session = Depends(get_session),
) -> dict:
    task = service.create_stage1_cli_task(
        session,
        voice_task_id=payload.voice_task_id,
        channel_id=payload.channel_id,
        source_type="cli_manual",
        cli_provider=payload.cli_provider,
        auto_continue_deepseek=payload.auto_continue_deepseek,
        project_title=payload.project_title,
        auto_import=payload.auto_import,
        routing_mode=payload.routing_mode,
        batch_size=payload.batch_size,
        concurrency=payload.concurrency,
        max_repair_rounds=payload.max_repair_rounds,
        execution_mode=payload.execution_mode,
    )
    return {"success": True, "data": service.serialize_task(session, task, include_execution_view=True)}


@router.post("/from-srt", status_code=201)
def create_storyboard_task_from_srt(
    srt_file: UploadFile = File(...),
    channel_id: Annotated[str, Form()] = ...,
    cli_provider: Annotated[str | None, Form()] = None,
    auto_continue_deepseek: Annotated[bool | None, Form()] = None,
    project_title: Annotated[str | None, Form()] = None,
    auto_import: Annotated[bool | None, Form()] = None,
    routing_mode: Annotated[RoutingMode | None, Form()] = None,
    batch_size: Annotated[int | None, Form(ge=1, le=30)] = None,
    concurrency: Annotated[int | None, Form(ge=1, le=8)] = None,
    max_repair_rounds: Annotated[int | None, Form(ge=0, le=5)] = None,
    execution_mode: Annotated[DeepSeekExecutionMode | None, Form()] = None,
    session: Session = Depends(get_session),
) -> dict:
    raw_name = (srt_file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    srt_bytes = srt_file.file.read(service.MAX_STAGE1_JSON_BYTES + 1)
    task = service.create_stage1_cli_task_from_srt(
        session,
        srt_bytes=srt_bytes,
        srt_filename=raw_name,
        channel_id=channel_id,
        source_type="cli_srt_upload",
        cli_provider=cli_provider,
        auto_continue_deepseek=auto_continue_deepseek,
        project_title=project_title,
        auto_import=auto_import,
        routing_mode=routing_mode,
        batch_size=batch_size,
        concurrency=concurrency,
        max_repair_rounds=max_repair_rounds,
        execution_mode=execution_mode,
    )
    return {"success": True, "data": service.serialize_task(session, task, include_execution_view=True)}


@router.post("/cleanup")
def cleanup_storyboard_tasks(session: Session = Depends(get_session)) -> dict:
    return {"success": True, "data": service.cleanup_finished_tasks(session)}


@router.get("/{task_id}")
def get_storyboard_task(task_id: str, session: Session = Depends(get_session)) -> dict:
    task = service.get_task_or_404(session, task_id)
    return {"success": True, "data": service.serialize_task(session, task, include_execution_view=True)}


@router.post("/{task_id}/cancel")
def cancel_storyboard_task(task_id: str, session: Session = Depends(get_session)) -> dict:
    task = service.cancel_task(session, task_id)
    return {"success": True, "data": service.serialize_task(session, task, include_execution_view=True)}


@router.post("/{task_id}/retry")
def retry_storyboard_task(
    task_id: str,
    payload: StoryboardTaskRetryRequest | None = None,
    session: Session = Depends(get_session),
) -> dict:
    task = service.retry_task(
        session,
        task_id,
        resume=payload.resume if payload else True,
        auto_import=payload.auto_import if payload else None,
        execution_mode=payload.execution_mode if payload else None,
    )
    return {"success": True, "data": service.serialize_task(session, task, include_execution_view=True)}


@router.post("/{task_id}/run-now")
def run_storyboard_task_now(task_id: str, session: Session = Depends(get_session)) -> dict:
    task = service.run_task_now(session, task_id)
    return {"success": True, "data": service.serialize_task(session, task, include_execution_view=True)}


@router.post("/{task_id}/continue-deepseek")
def continue_storyboard_task_deepseek(
    task_id: str,
    payload: StoryboardTaskContinueRequest | None = None,
    session: Session = Depends(get_session),
) -> dict:
    task = service.continue_to_deepseek(
        session,
        task_id,
        auto_import=payload.auto_import if payload else None,
        routing_mode=payload.routing_mode if payload else None,
        batch_size=payload.batch_size if payload else None,
        concurrency=payload.concurrency if payload else None,
        execution_mode=payload.execution_mode if payload else None,
    )
    return {"success": True, "data": service.serialize_task(session, task, include_execution_view=True)}


@router.get("/{task_id}/cli-log")
def download_storyboard_task_cli_log(task_id: str, session: Session = Depends(get_session)):
    task = service.get_task_or_404(session, task_id)
    cli_log_path = service.task_cli_log_path(task)
    workspace = Path(task.workspace) if task.workspace else get_settings().workspace_dir
    try:
        resolved = ensure_inside_workspace(cli_log_path, workspace)
    except ValueError as exc:
        raise HTTPException(400, "CLI 日志路径超出当前工作目录范围") from exc
    if not resolved.is_file():
        raise HTTPException(404, "尚未生成该任务的本地 CLI 原始日志")
    return FileResponse(
        path=resolved,
        filename=f"{task.id}_cli_output.log",
        media_type="text/plain; charset=utf-8",
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.get("/{task_id}/stage1")
def download_storyboard_task_stage1(task_id: str, session: Session = Depends(get_session)):
    task = service.get_task_or_404(session, task_id)
    stage1_path = Path(task.stage1_path) if task.stage1_path else None
    if stage1_path is None:
        raise HTTPException(404, "尚未生成该任务的 stage1_master.json 产物")
    workspace = Path(task.workspace) if task.workspace else get_settings().workspace_dir
    try:
        resolved = ensure_inside_workspace(stage1_path, workspace)
    except ValueError as exc:
        raise HTTPException(400, "stage1_master.json 路径超出当前工作目录范围") from exc
    if not resolved.is_file():
        raise HTTPException(404, "尚未生成该任务的 stage1_master.json 产物")
    return FileResponse(
        path=resolved,
        filename=resolved.name,
        media_type="application/json",
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.post("/{task_id}/import-book")
def import_storyboard_task_book(
    task_id: str,
    payload: StoryboardTaskImportRequest | None = None,
    session: Session = Depends(get_session),
) -> dict:
    task, book = service.import_task_book(
        session,
        task_id,
        project_title=payload.project_title if payload else None,
        voice_task_id=payload.voice_task_id if payload else None,
        force=payload.force if payload else False,
    )
    return {
        "success": True,
        "data": {
            "task": service.serialize_task(session, task, include_execution_view=True),
            "book": book,
        },
    }


@router.get("/{task_id}/output")
def download_storyboard_task_output(task_id: str, session: Session = Depends(get_session)):
    task = service.get_task_or_404(session, task_id)
    xlsx_path = service.task_xlsx_path(task)
    workspace = get_settings().workspace_dir.expanduser().resolve()
    try:
        resolved = ensure_inside_workspace(xlsx_path, workspace)
    except ValueError as exc:
        raise HTTPException(400, f"产物路径超出工作目录范围：{exc}") from exc
    if not resolved.is_file():
        raise HTTPException(404, "尚未生成该任务的 .xlsx 产物")
    return FileResponse(
        path=resolved,
        filename=resolved.name,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.delete("/{task_id}")
def delete_storyboard_task(task_id: str, session: Session = Depends(get_session)) -> dict:
    service.delete_task(session, task_id)
    return {"success": True, "data": {"deleted": task_id}}
