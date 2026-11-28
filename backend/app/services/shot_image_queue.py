import hashlib
import io
import json
import logging
import time
import warnings
from pathlib import Path
from threading import Event, Thread

import httpx
from PIL import Image
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.database import engine
from app.infrastructure import credential_store
from app.infrastructure.atomic_files import atomic_output_path
from app.infrastructure.file_storage import ensure_inside_workspace
from app.integrations import comfyui, ssh_tunnel
from app.models.shot_image import ShotImageConnection, ShotImageJob


logger = logging.getLogger(__name__)
REMOTE_DEADLINE = 30 * 60
FORMATS = {"PNG": "png", "JPEG": "jpg", "WEBP": "webp"}


def connection_token(connection: ShotImageConnection | None) -> str:
    token = credential_store.load_secret(connection.credential_id) if connection else ""
    if not token:
        raise comfyui.ConnectionError("请先为 SSH 转发端口保存 ComfyUI Token。")
    return token


def open_connection(session: Session, port: int) -> httpx.Client:
    connection = session.get(ShotImageConnection, port)
    token = connection_token(connection)
    if connection and connection.ssh_host:
        target = ssh_tunnel.Target(connection.ssh_host, connection.ssh_user, connection.ssh_port, connection.remote_port)
        try:
            if connection.ssh_password_credential_id:
                password = credential_store.load_secret(connection.ssh_password_credential_id)
                if not password:
                    raise ssh_tunnel.TunnelError("请重新保存 SSH 登录密码。")
                ssh_tunnel.tunnels.ensure(port, target, password=password)
            else:
                ssh_tunnel.tunnels.ensure(port, target)
        except ssh_tunnel.TunnelError as exc:
            raise comfyui.ConnectionError(str(exc)) from exc
    return comfyui.client(port, token)


def image_path(job: ShotImageJob, filename: str) -> Path:
    workspace = Path(job.workspace)
    shot_key = hashlib.sha256(job.shot_id.encode()).hexdigest()[:24]
    path = workspace / "shot-books" / job.book_id / "images" / shot_key / job.id / filename
    return ensure_inside_workspace(path, workspace)


def inspect_image(data: bytes) -> tuple[str, int, int]:
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(data)) as image:
            fmt = FORMATS.get(image.format)
            if fmt is None or image.width * image.height > 24_000_000 or image.is_animated:
                raise ValueError("Unsupported image")
            image.load()
            return fmt, image.width, image.height


def archive_image(http: httpx.Client, job: ShotImageJob, index: int, output: dict) -> dict:
    for fmt in FORMATS.values():
        candidate = image_path(job, f"{index + 1:02}.{fmt}")
        if candidate.is_file() and candidate.stat().st_size <= comfyui.MAX_IMAGE_BYTES:
            try:
                data = candidate.read_bytes()
                extension, width, height = inspect_image(data)
                if extension == fmt:
                    return _image_record(candidate, data, width, height)
            except (OSError, ValueError, Image.DecompressionBombWarning, Image.DecompressionBombError):
                pass
    data = comfyui.download(http, output)
    extension, width, height = inspect_image(data)
    path = image_path(job, f"{index + 1:02}.{extension}")
    with atomic_output_path(path) as temporary:
        temporary.write_bytes(data)
    return _image_record(path, data, width, height)


def _image_record(path: Path, data: bytes, width: int, height: int) -> dict:
    return {"filename": path.name, "sha256": hashlib.sha256(data).hexdigest(), "width": width, "height": height}


def _dispatch(session: Session, job: ShotImageJob) -> None:
    prior_status = "pending"
    try:
        with open_connection(session, job.port) as http:
            comfyui.health(http)
            # Persist the point of no safe replay before the first POST.
            try:
                claim = session.exec(update(ShotImageJob).where(
                    ShotImageJob.id == job.id, ShotImageJob.status == "pending",
                ).values(status="submitting"))
                session.commit()
            except IntegrityError:
                session.rollback()
                return
            if not claim.rowcount:
                return
            prior_status = "submitting"
            job.prompt_id = comfyui.submit(http, json.loads(job.workflow_json), job.id)
            job.status = "remote"
            job.deadline = time.time() + REMOTE_DEADLINE
    except comfyui.SubmissionUnknown as exc:
        status, error = "submission_unknown", str(exc)
    except comfyui.ComfyError as exc:
        status, error = "failed", str(exc)
    except (httpx.HTTPError, ValueError):
        status, error = "failed", "无法通过 SSH 隧道访问 ComfyUI，请检查转发与服务状态。"
    else:
        return
    session.exec(update(ShotImageJob).where(
        ShotImageJob.id == job.id, ShotImageJob.status == prior_status,
    ).values(status=status, error=error))


def _poll(session: Session, job: ShotImageJob) -> None:
    try:
        with open_connection(session, job.port) as http:
            outputs = comfyui.history(http, job.prompt_id, job.output_node)
    except (httpx.HTTPError, comfyui.ConnectionError, ValueError, AttributeError, TypeError):
        outputs = None
        job.error = "暂时无法查询云端任务，请检查 SSH 隧道与 ComfyUI Token。"
    except comfyui.ComfyError as exc:
        job.status, job.error = "failed", str(exc)
        return
    else:
        job.error = ""
    if outputs:
        job.outputs_json = json.dumps(outputs)
        job.status = "downloading"
        job.next_check = 0
    elif time.time() >= job.deadline:
        job.status = "waiting_remote"
        job.error = "云端结果暂未确认。恢复后会继续查询原任务。"
    else:
        job.next_check = time.time() + (8 if job.error else 3)


def _download(session: Session, job: ShotImageJob) -> None:
    try:
        with open_connection(session, job.port) as http:
            job.images_json = json.dumps([
                archive_image(http, job, index, output)
                for index, output in enumerate(json.loads(job.outputs_json))
            ])
        job.status, job.error = "succeeded", ""
    except (httpx.HTTPError, comfyui.ComfyError, OSError, ValueError,
            Image.DecompressionBombWarning, Image.DecompressionBombError):
        job.status = "waiting_download"
        job.error = "图片下载或写入失败。检查隧道和本地存储后可恢复下载。"


def process_next(session: Session) -> bool:
    now = time.time()
    job = session.exec(select(ShotImageJob).where(
        ShotImageJob.status.in_(("remote", "downloading")), ShotImageJob.next_check <= now,
    ).order_by(ShotImageJob.next_check, ShotImageJob.created_at)).first()
    if job is None:
        busy_ports = select(ShotImageJob.port).where(
            ShotImageJob.status.in_(("submitting", "remote", "waiting_remote", "submission_unknown")),
        )
        job = session.exec(select(ShotImageJob).where(
            ShotImageJob.status == "pending", ShotImageJob.port.not_in(busy_ports),
        ).order_by(ShotImageJob.created_at)).first()
    if job is None:
        return False
    handlers = {"pending": _dispatch, "remote": _poll, "downloading": _download}
    handlers[job.status](session, job)
    session.add(job)
    session.commit()
    return True


def start_worker() -> tuple[Event, Thread]:
    stop = Event()
    with Session(engine) as session:
        session.exec(update(ShotImageJob).where(ShotImageJob.status == "submitting").values(
            status="submission_unknown", error="应用在提交期间退出，请先核对云端队列。",
        ))
        session.commit()

    def run() -> None:
        while not stop.is_set():
            try:
                with Session(engine) as session:
                    if process_next(session):
                        continue
            except Exception:
                logger.exception("Shot image worker iteration failed")
            stop.wait(1)

    worker = Thread(target=run, name="shot-image-queue", daemon=True)
    worker.start()
    return stop, worker
