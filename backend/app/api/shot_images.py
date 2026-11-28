import hashlib
import json
import re
import time
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.config import get_settings
from app.database import get_session
from app.infrastructure import credential_store
from app.integrations import comfyui, ssh_tunnel
from app.models.shot_book import BookShot, ShotBook
from app.models.shot_image import ShotImageConnection, ShotImageJob
from app.services import shot_image_queue


router = APIRouter(tags=["shot-images"])
JOBS = "/shot-books/{book_id}/shots/{shot_id}/image-jobs"
CONNECTIONS = "/shot-image-connections"
BUILTIN = Path(comfyui.__file__).with_name("workflows") / "flux3_klein_image.json"


class TunnelSettings(BaseModel):
    port: int = Field(ge=1024, le=65535)
    token: SecretStr | None = None
    ssh_host: str = Field(default="", max_length=253, pattern=r"^(?:[a-zA-Z0-9][a-zA-Z0-9.-]*)?$")
    ssh_user: str = Field(default="", max_length=64, pattern=r"^(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*)?$")
    ssh_port: int = Field(default=22, ge=1, le=65535)
    remote_port: int = Field(default=8188, ge=1, le=65535)
    ssh_auth: Literal["key", "password"] | None = None
    ssh_password: SecretStr | None = Field(default=None, max_length=4096)


class ImageRequest(BaseModel):
    port: int = Field(ge=1024, le=65535)
    request_id: UUID
    workflow: str | None = Field(default=None, max_length=2 * 1024 * 1024)
    positive_node: str = Field(default="", max_length=128)
    negative_node: str = Field(default="", max_length=128)
    output_node: str = Field(default="", max_length=128)


def _public(job: ShotImageJob) -> dict:
    return {"id": job.id, "port": job.port, "status": job.status, "error": job.error,
            "prompt_id": job.prompt_id, "created_at": job.created_at, "images": json.loads(job.images_json)}


@router.get(CONNECTIONS)
def list_connections(session: Session = Depends(get_session)):
    rows = session.exec(select(ShotImageConnection).order_by(
        ShotImageConnection.port,
    )).all()
    return {"success": True, "data": [{
        **row.model_dump(exclude={"credential_id", "ssh_password_credential_id"}),
        "ssh_auth": "password" if row.ssh_password_credential_id else "key",
    } for row in rows]}


@router.post(CONNECTIONS + "/check")
def check_connection(payload: TunnelSettings, session: Session = Depends(get_session)):
    row = session.get(ShotImageConnection, payload.port)
    new_token = payload.token.get_secret_value().strip() if payload.token else ""
    if bool(payload.ssh_host) != bool(payload.ssh_user):
        raise HTTPException(422, "应用内 SSH 连接需要主机和用户名。")
    target = _ssh_target(payload)
    if row and _ssh_target(row) != target:
        raise HTTPException(409, "此本地端口已关联其他 SSH 配置，请为新连接使用不同端口。")
    if new_token and not re.fullmatch(r"[!-~]{1,4096}", new_token):
        raise HTTPException(422, "ComfyUI Token 格式无效。")
    new_password = payload.ssh_password.get_secret_value() if payload.ssh_password else ""
    saved_password_id = row.ssh_password_credential_id if row else ""
    auth = payload.ssh_auth or ("password" if new_password or saved_password_id else "key")
    if auth == "password" and target is None:
        raise HTTPException(422, "SSH 密码登录需要填写 SSH 主机和用户名。")
    if saved_password_id and auth == "key":
        raise HTTPException(409, "此端口已配置 SSH 密码。使用密钥登录时请为新连接选择另一端口。")
    password = None
    if auth == "password":
        password = new_password or (credential_store.load_secret(saved_password_id) if saved_password_id else "")
        if not password:
            raise HTTPException(422, "请输入 SSH 登录密码。")
    started = False
    saved = row is not None
    try:
        token = new_token or shot_image_queue.connection_token(row)
        if target and password is not None:
            started = ssh_tunnel.tunnels.ensure(payload.port, target, password=password, verify_password=bool(new_password))
        elif target:
            started = ssh_tunnel.tunnels.ensure(payload.port, target)
        with comfyui.client(payload.port, token) as http:
            info = comfyui.health(http)
        if new_token or new_password:
            _save_credentials(session, row, payload, new_token, new_password if password is not None else "")
        saved = True
    except (comfyui.ComfyError, ssh_tunnel.TunnelError) as exc:
        raise HTTPException(422, str(exc)) from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, "无法通过 SSH 转发访问 ComfyUI，请检查本地端口、隧道和远端服务。") from exc
    finally:
        if started and target and not saved:
            ssh_tunnel.tunnels.release(payload.port, target)
    devices = [_redact(item["name"], token, password)[:200]
               for item in info["devices"] if isinstance(item, dict) and isinstance(item.get("name"), str)]
    return {"success": True, "data": {"devices": devices}}


def _redact(value: str, token: str, password: str | None) -> str:
    for secret in sorted(filter(None, (token, password)), key=len, reverse=True):
        value = value.replace(secret, "[已隐藏]")
    return value


def _save_credentials(session: Session, row: ShotImageConnection | None, payload: TunnelSettings,
                      token: str, password: str) -> None:
    if row is None:
        row = ShotImageConnection(port=payload.port, credential_id="", ssh_host=payload.ssh_host,
                                  ssh_user=payload.ssh_user, ssh_port=payload.ssh_port,
                                  remote_port=payload.remote_port)
    created, replaced = [], []
    try:
        for field, value in (("credential_id", token), ("ssh_password_credential_id", password)):
            if value:
                credential_id = f"comfyui-{uuid4().hex}"
                created.append(credential_id)
                credential_store.store_secret(credential_id, value)
                replaced.append(getattr(row, field))
                setattr(row, field, credential_id)
        session.add(row)
        session.commit()
    except Exception as exc:
        for credential_id in created:
            credential_store.delete_secret(credential_id)
        if isinstance(exc, (RuntimeError, OSError)):
            raise HTTPException(503, "无法通过 Windows DPAPI 保存连接凭证。") from exc
        raise
    for credential_id in filter(None, replaced):
        credential_store.delete_secret(credential_id)


def _ssh_target(connection: TunnelSettings | ShotImageConnection) -> ssh_tunnel.Target | None:
    if not connection.ssh_host:
        return None
    return ssh_tunnel.Target(connection.ssh_host, connection.ssh_user, connection.ssh_port, connection.remote_port)


def _inject(workflow: dict, node_id: str, value: str) -> None:
    node = workflow.get(node_id, {})
    inputs = node.get("inputs", {})
    key = "value" if node.get("class_type") == "PrimitiveStringMultiline" else "text"
    if not isinstance(inputs.get(key), str):
        raise ValueError(f"节点 {node_id} 缺少可映射的字符串字段 {key}。")
    inputs[key] = value


def compile_workflow(payload: ImageRequest, book: ShotBook, shot: BookShot, job_id: str) -> tuple[str, str, str]:
    raw = BUILTIN.read_text(encoding="utf-8") if payload.workflow is None else payload.workflow
    if len(raw.encode("utf-8")) > 2 * 1024 * 1024:
        raise ValueError("API 工作流不能超过 2 MB。")
    try:
        workflow = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise ValueError("工作流 JSON 无法解析。") from exc
    if (not isinstance(workflow, dict) or not workflow or not all(
        isinstance(node, dict) and isinstance(node.get("class_type"), str)
        and isinstance(node.get("inputs"), dict) for node in workflow.values()
    )):
        raise ValueError("请导入 ComfyUI API 格式工作流。")
    positive, negative, output = (("18:17", "", "9") if payload.workflow is None else
                                  (payload.positive_node, payload.negative_node, payload.output_node))
    if not positive or positive == negative or output not in workflow:
        raise ValueError("请填写正向文本节点和正式输出节点，正负向节点须不同。")
    _inject(workflow, positive, "\n\n".join(filter(None, (book.style_prompt, shot.image_prompt))))
    if negative:
        _inject(workflow, negative, "\n\n".join(filter(None, (book.style_negative_prompt, shot.negative_prompt))))
    output_inputs = workflow[output]["inputs"]
    if isinstance(output_inputs.get("filename_prefix"), str):
        output_inputs["filename_prefix"] = f"TubeAiFolw/{job_id}"
    return json.dumps(workflow, ensure_ascii=False, allow_nan=False), output, hashlib.sha256(raw.encode()).hexdigest()


@router.post(JOBS, status_code=202)
def enqueue(book_id: str, shot_id: str, payload: ImageRequest, session: Session = Depends(get_session)):
    shot = session.get(BookShot, (book_id, shot_id))
    book = session.get(ShotBook, book_id)
    if shot is None or book is None:
        raise HTTPException(404, "分镜不存在。")
    request_id = str(payload.request_id)
    existing = session.exec(select(ShotImageJob).where(ShotImageJob.request_id == request_id)).first()
    if existing and (existing.book_id, existing.shot_id) == (book_id, shot_id):
        return {"success": True, "data": _public(existing)}
    if shot.visual_source != "generate_image" or not shot.image_prompt.strip():
        raise HTTPException(422, "请先保存生成图片镜头的正向提示词。")
    connection = session.get(ShotImageConnection, payload.port)
    if connection is None:
        raise HTTPException(422, "请先检查并保存 SSH 隧道连接。")
    job_id = uuid4().hex
    try:
        workflow, output, template_hash = compile_workflow(payload, book, shot, job_id)
        token = credential_store.load_secret(connection.credential_id)
        if not token:
            raise ValueError("请重新保存 ComfyUI Token。")
        if payload.workflow and len(token) >= 8 and token in payload.workflow:
            raise ValueError("请先将 Token 从工作流中移除。")
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, str(exc)) from exc
    job = ShotImageJob(id=job_id, book_id=book_id, shot_id=shot_id, port=payload.port,
                       request_id=request_id, workflow_json=workflow, output_node=output,
                       workflow_sha256=template_hash, workspace=str(get_settings().workspace_dir.resolve()))
    session.add(job)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        existing = session.exec(select(ShotImageJob).where(ShotImageJob.request_id == request_id)).first()
        if existing and (existing.book_id, existing.shot_id) == (book_id, shot_id):
            return {"success": True, "data": _public(existing)}
        raise HTTPException(409, "该镜头已有待完成任务，请先处理已有任务。") from exc
    session.refresh(job)
    return {"success": True, "data": _public(job)}


@router.get(JOBS)
def list_jobs(book_id: str, shot_id: str, session: Session = Depends(get_session)):
    jobs = session.exec(select(ShotImageJob).where(
        ShotImageJob.book_id == book_id, ShotImageJob.shot_id == shot_id,
    ).order_by(ShotImageJob.created_at.desc(), ShotImageJob.id)).all()
    return {"success": True, "data": [_public(job) for job in jobs]}


def _require_job(session: Session, book_id: str, shot_id: str, job_id: str) -> ShotImageJob:
    job = session.get(ShotImageJob, job_id)
    if job is None or (job.book_id, job.shot_id) != (book_id, shot_id):
        raise HTTPException(404, "出图任务不存在。")
    return job


@router.post(JOBS + "/{job_id}/resume")
def resume(book_id: str, shot_id: str, job_id: str, session: Session = Depends(get_session)):
    job = _require_job(session, book_id, shot_id, job_id)
    status = {"waiting_remote": "remote", "waiting_download": "downloading"}.get(job.status)
    if status is None:
        raise HTTPException(409, "当前任务无法恢复。")
    return _transition(session, job, status)


@router.post(JOBS + "/{job_id}/resolve-unknown")
def resolve_unknown(book_id: str, shot_id: str, job_id: str, session: Session = Depends(get_session)):
    job = _require_job(session, book_id, shot_id, job_id)
    if job.status not in ("submission_unknown", "waiting_remote"):
        raise HTTPException(409, "当前任务无需人工结束。")
    return _transition(session, job, "closed")


def _transition(session: Session, job: ShotImageJob, status: str) -> dict:
    result = session.exec(update(ShotImageJob).where(
        ShotImageJob.id == job.id, ShotImageJob.status == job.status,
    ).values(status=status, error="", next_check=0, deadline=time.time() + shot_image_queue.REMOTE_DEADLINE))
    if not result.rowcount:
        raise HTTPException(409, "任务状态已变化，请刷新后重试。")
    session.commit()
    session.refresh(job)
    return {"success": True, "data": _public(job)}


@router.get(JOBS + "/{job_id}/images/{filename}")
def get_image(book_id: str, shot_id: str, job_id: str, filename: str, session: Session = Depends(get_session)):
    job = _require_job(session, book_id, shot_id, job_id)
    if not any(image["filename"] == filename for image in json.loads(job.images_json)):
        raise HTTPException(404, "图片不存在。")
    try:
        path = shot_image_queue.image_path(job, filename)
    except ValueError as exc:
        raise HTTPException(404, "图片路径无效。") from exc
    if not path.is_file():
        raise HTTPException(404, "本地图片已移除。")
    return FileResponse(path, headers={"X-Content-Type-Options": "nosniff"})
