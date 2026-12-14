from app.infrastructure.platform_support import reveal_file
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.config import get_settings
from app.database import get_session
from app.infrastructure import process_runner
from app.models.youtube_download import YouTubeDownloadTask
from app.services import youtube_download as downloads
from app.services.settings.system_settings_service import save_settings
from app.shared.time import elapsed_seconds


def require_local(request: Request) -> None:
    local_hosts = {"127.0.0.1", "::1", "localhost"}
    origin = request.headers.get("origin")
    if (request.url.hostname not in local_hosts or not request.client or request.client.host not in local_hosts
            or (origin and urlsplit(origin).hostname not in local_hosts)):
        raise _error(403, "YOUTUBE_LOCAL_ONLY", "请通过本机 TubeAiFolw 页面使用下载工具")


router = APIRouter(prefix="/tools/youtube-downloads", tags=["youtube-downloads"],
                   dependencies=[Depends(require_local)])


DownloadUrl = Annotated[str, Field(max_length=2048)]


class DownloadOptions(BaseModel):
    quality: Literal[480, 720, 1080] = 1080


class DownloadRequest(DownloadOptions):
    url: DownloadUrl


class BatchDownloadRequest(DownloadOptions):
    urls: list[DownloadUrl] = Field(min_length=1, max_length=100)


class ToolPaths(BaseModel):
    yt_dlp_path: str = Field(max_length=1024)
    deno_path: str = Field(max_length=1024)


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, detail={"code": code, "error": message})


def _task(session: Session, task_id: str) -> YouTubeDownloadTask:
    task = session.get(YouTubeDownloadTask, task_id)
    if not task:
        raise _error(404, "YOUTUBE_TASK_NOT_FOUND", "下载任务不存在")
    return task


def _serialize(task: YouTubeDownloadTask) -> dict:
    data = task.model_dump(exclude={"workspace", "staging_generation", "output_filename", "published_filename", "finished_at"})
    data["output_path"] = str(downloads.output_file(task)) if task.status == "completed" else None
    data["completed_at"] = task.finished_at if task.status == "completed" else None
    data["elapsed_seconds"] = (
        elapsed_seconds(task.started_at, task.finished_at)
        if task.finished_at or task.status in downloads.ACTIVE else None
    )
    return data


class DownloadSessionOptions(BaseModel):
    enabled: bool


@router.put("/browser-session")
def configure_browser_session(payload: DownloadSessionOptions, session: Session = Depends(get_session)) -> dict:
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    save_settings(session, {"youtube_firefox_session": payload.enabled})
    return {"success": True, "data": payload.enabled}


@router.get("/tools")
def get_tools() -> dict:
    return {"success": True, "data": downloads.tool_status()}


@router.put("/tools")
def configure_tools(payload: ToolPaths, session: Session = Depends(get_session)) -> dict:
    try:
        yt_dlp = downloads.tool_path(payload.yt_dlp_path, "yt-dlp")
        deno = downloads.tool_path(payload.deno_path, "deno")
        for configured, path in ((payload.yt_dlp_path, yt_dlp), (payload.deno_path, deno)):
            if configured.strip() and not Path(path).is_file():
                raise ValueError("指定的工具文件不存在")
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        save_settings(session, {"yt_dlp_path": yt_dlp if payload.yt_dlp_path.strip() else "",
                                "youtube_deno_path": deno if payload.deno_path.strip() else ""})
    except (ValueError, OSError) as exc:
        raise _error(400, "YOUTUBE_TOOL_PATH_INVALID", str(exc)) from exc
    return get_tools()


@router.get("/tasks")
def list_tasks(session: Session = Depends(get_session)) -> dict:
    task = YouTubeDownloadTask
    active = session.exec(select(task).where(task.status.in_(("queued", *downloads.ACTIVE))).order_by(
        task.created_at, task.id
    )).all()
    history = session.exec(select(task).where(task.status.not_in(("queued", *downloads.ACTIVE))).order_by(
        task.created_at.desc(), task.id.desc()
    ).limit(100)).all()
    return {"success": True, "data": [_serialize(item) for item in (*active, *history)]}


@router.post("/tasks", status_code=201)
def create_task(payload: DownloadRequest, session: Session = Depends(get_session)) -> dict:
    return {"success": True, "data": _create_tasks(session, [payload.url], payload.quality)[0]}


@router.post("/tasks/batch", status_code=201)
def create_batch(payload: BatchDownloadRequest, session: Session = Depends(get_session)) -> dict:
    return {"success": True, "data": _create_tasks(session, payload.urls, payload.quality)}


def _create_tasks(session: Session, urls: list[str], quality: int) -> list[dict]:
    video_ids = []
    for line, url in enumerate(urls, start=1):
        try:
            video_ids.append(downloads.parse_video_id(url))
        except ValueError as exc:
            raise _error(400, "YOUTUBE_URL_INVALID", f"第 {line} 个链接：{exc}") from exc
    workspace = str(get_settings().workspace_dir)
    tasks = [YouTubeDownloadTask(video_id=video_id, quality=quality, workspace=workspace) for video_id in video_ids]
    session.add_all(tasks)
    data = [_serialize(task) for task in tasks]
    session.commit()
    downloads.wake_worker()
    return data


@router.post("/tasks/{task_id}/cancel")
def cancel_task(task_id: str, session: Session = Depends(get_session)) -> dict:
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    task = _task(session, task_id)
    if task.status == "running":
        task.status = "cancelling"
        process_runner.cancel(downloads.PROCESS_KEY)
    elif task.status == "queued":
        task.status = "cancelled"
    elif task.status not in {"cancelled", "cancelling"}:
        raise _error(409, "YOUTUBE_CANCEL_CONFLICT", "当前任务无法取消")
    session.commit()
    session.refresh(task)
    downloads.wake_worker()
    return {"success": True, "data": _serialize(task)}


@router.post("/tasks/{task_id}/retry")
def retry_task(task_id: str, session: Session = Depends(get_session)) -> dict:
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    task = _task(session, task_id)
    if task.status not in downloads.RETRYABLE:
        raise _error(409, "YOUTUBE_RETRY_CONFLICT", "当前任务无法重试")
    task.status = "queued"
    task.error = None
    task.started_at = None
    task.finished_at = None
    session.commit()
    session.refresh(task)
    downloads.wake_worker()
    return {"success": True, "data": _serialize(task)}


@router.post("/tasks/{task_id}/open-folder")
def open_folder(task_id: str, session: Session = Depends(get_session)) -> dict:
    task = _task(session, task_id)
    try:
        path = downloads.output_file(task)
        if task.status != "completed" or not path.is_file():
            raise _error(404, "YOUTUBE_OUTPUT_MISSING", "下载文件已移动或不存在")
        try:
            reveal_file(path)
        except NotImplementedError:
            raise _error(400, "YOUTUBE_OPEN_UNSUPPORTED", "请按页面显示的路径打开下载目录")
    except (ValueError, OSError) as exc:
        raise _error(400, "YOUTUBE_OPEN_FAILED", "无法打开下载目录") from exc
    return {"success": True, "data": True}
