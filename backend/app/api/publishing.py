from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from sqlmodel import Session
from starlette.concurrency import run_in_threadpool

from app.database import engine, get_session
from app.services import publishing as service

router = APIRouter(prefix="/publishing", tags=["publishing"])


def result(call, *args):
    try:
        return {"success": True, "data": call(*args)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except OSError:
        raise HTTPException(409, "无法读取或保存发布文件，请检查工作目录") from None


@router.get("")
def history(channel_id: str, voice_id: str = ""):
    rows = [
        {key: task[key] for key in ("id", "title", "status", "role", "updated_at")}
        for _, task in service.records()
        if task["channel_id"] == channel_id and (not voice_id or task["voice_id"] == voice_id)
    ]
    return {"success": True, "data": sorted(rows, key=lambda r: r["updated_at"], reverse=True)}


@router.post("")
def create(
    session: Annotated[Session, Depends(get_session)],
    channel_id: Annotated[str, Form()],
    voice_id: Annotated[str, Form()] = "",
    file: Annotated[UploadFile | None, File()] = None,
):
    if bool(file) == bool(voice_id) or (
        file and not (file.filename or "").lower().endswith(".srt")
    ):
        raise HTTPException(422, "请选择一个配音任务或上传 SRT")
    return result(
        service.create,
        session,
        channel_id,
        voice_id,
        file.file.read(10 * 1024**2 + 1) if file else None,
        file.filename if file else "",
    )


@router.get("/{task_id}")
def detail(task_id: str, session: Annotated[Session, Depends(get_session)]):
    return result(service.detail, session, service.directory(task_id))


@router.post("/{task_id}/{operation}")
async def action(
    task_id: str,
    operation: Literal["edit", "retry", "thumbnail", "cancel", "reconcile", "acknowledge"],
    revision: int,
    run_id: str,
    request: Request,
):
    body = await request.body()
    if len(body) > 2 * 1024**2:
        raise HTTPException(413, "套件超过 2 MB")

    def _run_action():
        with Session(engine) as session:
            return result(service.action, session, task_id, operation, revision, run_id, body)

    return await run_in_threadpool(_run_action)


@router.get("/{task_id}/images/{image_id}")
def image(task_id: str, image_id: str, download: bool = False):
    try:
        path = service.directory(task_id)
        entry = next((row for row in service.load(path)["images"] if row["id"] == image_id), None)
        file = path / (image_id + ".png")
        if not entry or not service.is_safe_path(file, path) or not file.is_file():
            raise HTTPException(404, "封面不存在")
        data = file.read_bytes()
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except OSError:
        raise HTTPException(409, "无法读取或保存发布文件，请检查工作目录") from None
    if service.digest(data) != entry["sha256"]:
        raise HTTPException(409, "封面文件已变化")
    headers = {"X-Content-Type-Options": "nosniff"}
    if download:
        headers["Content-Disposition"] = 'attachment; filename="thumbnail.png"'
    return Response(data, media_type="image/png", headers=headers)
