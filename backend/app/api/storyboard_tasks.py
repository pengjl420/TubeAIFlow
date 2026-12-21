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
        },
    }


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
    return {"success": True, "data": service.serialize_task(session, task)}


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
    return {"success": True, "data": service.serialize_task(session, task)}


@router.post("/cleanup")
def cleanup_storyboard_tasks(session: Session = Depends(get_session)) -> dict:
    return {"success": True, "data": service.cleanup_finished_tasks(session)}


@router.get("/{task_id}")
def get_storyboard_task(task_id: str, session: Session = Depends(get_session)) -> dict:
    task = service.get_task_or_404(session, task_id)
    return {"success": True, "data": service.serialize_task(session, task)}


@router.post("/{task_id}/cancel")
def cancel_storyboard_task(task_id: str, session: Session = Depends(get_session)) -> dict:
    task = service.cancel_task(session, task_id)
    return {"success": True, "data": service.serialize_task(session, task)}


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
    return {"success": True, "data": service.serialize_task(session, task)}


@router.post("/{task_id}/run-now")
def run_storyboard_task_now(task_id: str, session: Session = Depends(get_session)) -> dict:
    task = service.run_task_now(session, task_id)
    return {"success": True, "data": service.serialize_task(session, task)}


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
            "task": service.serialize_task(session, task),
            "book": book,
        },
    }


@router.get("/{task_id}/output")
def download_storyboard_task_output(task_id: str, session: Session = Depends(get_session)):
    task = service.get_task_or_404(session, task_id)
    xlsx_path = service.task_xlsx_path(task)
    if not xlsx_path.is_file():
        raise HTTPException(404, "尚未生成该任务的 .xlsx 产物")
    return FileResponse(
        path=xlsx_path,
        filename=xlsx_path.name,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.delete("/{task_id}")
def delete_storyboard_task(task_id: str, session: Session = Depends(get_session)) -> dict:
    service.delete_task(session, task_id)
    return {"success": True, "data": {"deleted": task_id}}
