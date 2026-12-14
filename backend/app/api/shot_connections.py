import hashlib
import json
import re
import paramiko
from contextlib import suppress
from app.integrations import ssh_trust
from typing import Literal
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import func, update
from sqlalchemy.dialects.sqlite import insert
from sqlmodel import Session, select

from app.database import get_session
from app.infrastructure import credential_store
from app.integrations import comfy_ltx23, comfyui, ssh_tunnel
from app.integrations.comfyui import output_dependencies as _output_dependencies
from app.models.cloud_gpu import CloudGPUInstance
from app.models.shot_image import ShotGenerationDefaults, ShotImageConnection
from app.services import shot_image_queue
from app.services.shot_references import MAX_REFERENCES
from app.services.shot_workflows import (
    ImageNodeMapping, ImageSampling, SavedImageWorkflow, VideoWorkflow,
    _compile_video, _is_flux_klein_production, _parse_workflow,
)

router = APIRouter(tags=["shot-image-connections"])
CONNECTIONS = "/shot-image-connections"

class TunnelSettings(BaseModel):
    port: int = Field(ge=1024, le=65535)
    token: SecretStr | None = None
    ssh_host: str = Field(default="", max_length=253, pattern=r"^(?:[a-zA-Z0-9][a-zA-Z0-9.-]*)?$")
    ssh_user: str = Field(default="", max_length=64, pattern=r"^(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*)?$")
    ssh_port: int = Field(default=22, ge=1, le=65535)
    remote_port: int = Field(default=8188, ge=1, le=65535)
    ssh_auth: Literal["key", "password"] | None = None
    ssh_password: SecretStr | None = Field(default=None, max_length=4096)


class ImportedImageWorkflow(BaseModel):
    workflow: str = Field(min_length=1, max_length=2 * 1024 * 1024)
    filename: str = Field(min_length=1, max_length=512)
    positive_node: str = Field(default="", max_length=128)
    negative_node: str = Field(default="", max_length=128)
    output_node: str = Field(default="", max_length=128)
    reference_nodes: list[str] = Field(default_factory=list, max_length=MAX_REFERENCES)


class RemoteImageWorkflow(ImageNodeMapping):
    path: str = Field(min_length=1, max_length=512)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class RemoteVideoWorkflow(BaseModel):
    path: str = Field(min_length=1, max_length=512)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    input_node: str = Field(min_length=1, max_length=128)
    positive_node: str = Field(min_length=1, max_length=128)
    output_node: str = Field(min_length=1, max_length=128)
    duration_node: str = Field(default="", max_length=128)


class DefaultConnectionRequest(BaseModel):
    port: int = Field(ge=1024, le=65535)


@router.get(CONNECTIONS)
def list_connections(session: Session = Depends(get_session)):
    rows = session.exec(select(ShotImageConnection).order_by(
        ShotImageConnection.port,
    )).all()
    return {"success": True, "data": [_public_connection(row) for row in rows]}


def _public_connection(row: ShotImageConnection) -> dict:
    return {
        **row.model_dump(exclude={"credential_id", "ssh_password_credential_id",
                                  "video_workflow_json", "image_workflow_json"}),
        **_public_image_workflow(row),
        "ssh_auth": "password" if row.ssh_password_credential_id else "key",
        **_public_video_workflow(row),
    }


def _default_connection(session: Session) -> ShotImageConnection | None:
    defaults = session.get(ShotGenerationDefaults, 1)
    return session.get(ShotImageConnection, defaults.port) if defaults else None


@router.get(CONNECTIONS + "/default")
def get_default_connection(session: Session = Depends(get_session)):
    connection = _default_connection(session)
    return {"success": True, "data": _public_connection(connection) if connection else None}


@router.put(CONNECTIONS + "/default")
def save_default_connection(payload: DefaultConnectionRequest, session: Session = Depends(get_session)):
    connection = session.get(ShotImageConnection, payload.port)
    if connection is None:
        raise HTTPException(404, "请先保存 SSH 隧道连接。")
    session.execute(insert(ShotGenerationDefaults).values(id=1, port=connection.port)
                    .on_conflict_do_update(index_elements=["id"], set_={"port": connection.port}))
    session.commit()
    return {"success": True, "data": _public_connection(connection)}


def generation_connection(session: Session, port: int | None) -> ShotImageConnection:
    connection = session.get(ShotImageConnection, port) if port is not None else _default_connection(session)
    if connection is None:
        raise HTTPException(422, "请在云 GPU 平台保存默认 ComfyUI 连接。")
    return connection


class HostCheck(BaseModel):
    host: str = Field(max_length=253, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9.-]*$")
    port: int = Field(ge=1, le=65535)
    confirmation: str = Field(default="", max_length=64)


@router.post(CONNECTIONS + "/host-key")
def check_host_key(payload: HostCheck):
    try:
        result = ssh_trust.inspect_host(payload.host, payload.port, payload.confirmation)
    except (OSError, EOFError, ValueError, paramiko.SSHException) as exc:
        raise HTTPException(422, "无法核对 SSH 主机指纹，请检查地址、端口和本机文件权限。") from exc
    return {"success": True, "data": result}


@router.post(CONNECTIONS + "/check")
def check_connection(payload: TunnelSettings, session: Session = Depends(get_session)):
    row = session.get(ShotImageConnection, payload.port)
    if row is None and session.exec(select(CloudGPUInstance.visual_port).join(ShotImageConnection).where(
        (CloudGPUInstance.narration_local_port == payload.port) | (
            (func.lower(ShotImageConnection.ssh_host) == payload.ssh_host.lower())
            & (ShotImageConnection.ssh_port == payload.ssh_port)
        ),
    )).first() is not None:
        raise HTTPException(409, "该主机或本地转发端口已用于共享 GPU 调度，请使用已保存的实例。")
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
    is_new = row is None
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
        if is_new:
            session.flush()
            another_port = session.exec(select(ShotImageConnection.port).where(
                ShotImageConnection.port != row.port,
            ).limit(1)).first()
            if another_port is None:
                session.add(ShotGenerationDefaults(port=row.port))
        session.commit()
    except Exception as exc:
        for credential_id in created:
            with suppress(RuntimeError, OSError):
                credential_store.delete_secret(credential_id)
        if isinstance(exc, (RuntimeError, OSError)):
            raise HTTPException(503, "连接验证成功，但凭证保存失败。请检查 macOS 登录钥匙串权限或 Windows DPAPI。") from exc
        raise
    for credential_id in filter(None, replaced):
        credential_store.delete_secret(credential_id)


def _ssh_target(connection: TunnelSettings | ShotImageConnection) -> ssh_tunnel.Target | None:
    if not connection.ssh_host:
        return None
    return ssh_tunnel.Target(connection.ssh_host, connection.ssh_user, connection.ssh_port, connection.remote_port)


@router.put(CONNECTIONS + "/{port}/video-workflow")
def save_video_workflow(port: int, payload: VideoWorkflow, session: Session = Depends(get_session)):
    return _save_video_workflow(port, payload.model_copy(update={"remote_path": ""}), session)


def _save_video_workflow(port: int, payload: VideoWorkflow, session: Session):
    connection = session.get(ShotImageConnection, port)
    if connection is None:
        raise HTTPException(404, "请先保存 SSH 隧道连接。")
    try:
        token = shot_image_queue.connection_token(connection)
        if len(token) >= 8 and token in payload.workflow:
            raise ValueError("请先将 Token 从工作流中移除。")
        _, ltx23 = _compile_video(payload, "", "validation")
    except (ValueError, RecursionError, comfyui.ComfyError) as exc:
        raise HTTPException(422, {"error": str(exc)}) from exc
    spec = payload.model_dump()
    if ltx23:
        spec["ltx23_compatibility"] = True
    connection.video_workflow_json = json.dumps(spec, ensure_ascii=False)
    session.commit()
    return {"success": True, "data": _public_video_workflow(connection)}


def _public_video_workflow(connection: ShotImageConnection) -> dict:
    spec = json.loads(connection.video_workflow_json or "{}")
    result = {"video_configured": bool(connection.video_workflow_json),
            "video_workflow_path": spec.get("remote_path", ""),
            "video_input_node": spec.get("input_node", ""),
            "video_positive_node": spec.get("positive_node", ""),
            "video_output_node": spec.get("output_node", ""),
            "video_duration_node": spec.get("duration_node", "")}
    if spec.get("ltx23_compatibility"):
        result["video_ltx23_compatibility"] = True
    return result


def _fetch_remote_workflow(session: Session, port: int, path: str) -> str:
    try:
        with shot_image_queue.open_connection(session, port) as http:
            raw = comfyui.read_workflow(http, path)
        document = json.loads(raw)
        if isinstance(document, dict) and isinstance(document.get("prompt"), dict):
            raw = json.dumps(document["prompt"], ensure_ascii=False)
        elif isinstance(document, dict) and isinstance(document.get("nodes"), list):
            raise ValueError("这是 ComfyUI 画布工作流。请导出 API 格式，再选择服务器上的 API JSON 或在高级配置中导入。")
        _parse_workflow(raw)
        return raw
    except (ValueError, RecursionError, comfyui.ComfyError) as exc:
        raise HTTPException(422, {"error": str(exc)}) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, {"error": "无法读取云端工作流，请检查 SSH 连接和文件是否存在。"}) from exc


def _video_node_choices(workflow: dict) -> list[dict]:
    return _workflow_node_choices(workflow, image=False)


def _workflow_node_choices(workflow: dict, *, image: bool) -> list[dict]:
    def choice(node_id: str) -> dict:
        node = workflow[node_id]
        metadata = node.get("_meta")
        title = metadata.get("title") if isinstance(metadata, dict) else None
        return {"id": node_id, "label": title[:120] if isinstance(title, str) and title.strip() else node["class_type"]}

    outputs = []
    for output_id, output in workflow.items():
        if output["class_type"] not in ({"SaveImage"} if image else {"SaveVideo", "VHS_VideoCombine"}):
            continue
        dependencies = _output_dependencies(workflow, output_id)
        inputs, prompts, durations, positive, negative = [], [], [], set(), set()
        for node_id, node in workflow.items():
            if node_id not in dependencies:
                continue
            values = node["inputs"]
            if node["class_type"] == "LoadImage" and isinstance(values.get("image"), str):
                inputs.append(choice(node_id))
            if node["class_type"] == "PrimitiveInt" and type(values.get("value")) is int:
                durations.append(choice(node_id))
            key = "value" if node["class_type"] == "PrimitiveStringMultiline" else "text"
            if isinstance(values.get(key), str):
                prompts.append(choice(node_id))
            for field, branch in (("positive", positive), ("negative", negative)):
                link = values.get(field)
                if isinstance(link, list) and len(link) == 2 and isinstance(link[0], str) and link[0] in workflow:
                    # This node carries both branches. Its own inputs are scanned separately.
                    if image and workflow[link[0]]["class_type"] == "ReferenceMultiLatent":
                        continue
                    branch.add(link[0])
        if prompts and (image or inputs):
            positive_only = _output_dependencies(workflow, *positive) - _output_dependencies(workflow, *negative)
            preferred = [item["id"] for item in prompts if item["id"] in positive_only]
            if image:
                negative_only = _output_dependencies(workflow, *negative) - _output_dependencies(workflow, *positive)
                exclusions = [item["id"] for item in prompts if item["id"] in negative_only]
                image_output = {**choice(output_id), "inputs": inputs, "prompts": prompts,
                                "suggested_prompt": preferred[0] if len(preferred) == 1 else None,
                                "suggested_negative": exclusions[0] if len(exclusions) == 1 else None}
                if _is_flux_klein_production(workflow, output_id):
                    image_output["dynamic_reference_capacity"] = MAX_REFERENCES
                outputs.append(image_output)
                continue
            if comfy_ltx23.matches(workflow, output_id):
                outputs.append({**choice(output_id), "inputs": [choice(comfy_ltx23.SOURCE_NODE)],
                                "prompts": [choice(comfy_ltx23.PROMPT_NODE)], "durations": [],
                                "suggested_prompt": comfy_ltx23.PROMPT_NODE, "ltx23_compatibility": True})
            else:
                outputs.append({**choice(output_id), "inputs": inputs, "prompts": prompts,
                                "durations": durations,
                                "suggested_prompt": preferred[0] if len(preferred) == 1 else None})
    return outputs


@router.get(CONNECTIONS + "/{port}/workflows")
def list_remote_workflows(port: int, session: Session = Depends(get_session)):
    try:
        with shot_image_queue.open_connection(session, port) as http:
            paths = comfyui.list_workflows(http)
    except (httpx.HTTPError, comfyui.ComfyError, ValueError) as exc:
        raise HTTPException(502, {"error": "无法读取 ComfyUI 工作流列表，请检查连接和工作流接口。"}) from exc
    return {"success": True, "data": paths}


@router.get(CONNECTIONS + "/{port}/video-workflow/preview")
def preview_remote_video_workflow(port: int, path: str = Query(min_length=1, max_length=512),
                                  session: Session = Depends(get_session)):
    raw = _fetch_remote_workflow(session, port, path)
    outputs = _video_node_choices(_parse_workflow(raw))
    if not outputs:
        raise HTTPException(422, {"error": "未找到连有源图和提示词的 SaveVideo 或 VHS Video Combine 节点。其他输出节点可用高级配置。"})
    return {"success": True, "data": {"sha256": hashlib.sha256(raw.encode()).hexdigest(), "outputs": outputs}}


@router.put(CONNECTIONS + "/{port}/video-workflow/select")
def select_remote_video_workflow(port: int, payload: RemoteVideoWorkflow, session: Session = Depends(get_session)):
    raw = _fetch_remote_workflow(session, port, payload.path)
    if hashlib.sha256(raw.encode()).hexdigest() != payload.sha256:
        raise HTTPException(409, {"error": "云端工作流已修改，请重新选择并核对节点。"})
    spec = VideoWorkflow(workflow=raw, remote_path=payload.path,
                         **payload.model_dump(exclude={"path", "sha256"}))
    return _save_video_workflow(port, spec, session)


def _public_image_workflow(connection: ShotImageConnection) -> dict:
    spec = json.loads(connection.image_workflow_json or "{}")
    result = {
        "image_workflow_path": spec.get("remote_path", ""),
        "image_output_node": spec.get("output_node", ""),
        "image_positive_node": spec.get("positive_node", ""),
        "image_negative_node": spec.get("negative_node", ""),
        "image_reference_nodes": spec.get("reference_nodes", []),
        "image_sampling": None,
    }
    if result["image_output_node"] == "9" and result["image_positive_node"] == "4":
        try:
            workflow = _parse_workflow(spec.get("workflow", ""))
        except ValueError:
            return result
        if _is_flux_klein_production(workflow, "9"):
            result["image_dynamic_reference_capacity"] = MAX_REFERENCES
            result["image_sampling"] = ImageSampling.model_validate(spec.get("sampling", {})).model_dump()
    return result


@router.get(CONNECTIONS + "/{port}/image-workflow/preview")
def preview_remote_image_workflow(port: int, path: str = Query(min_length=1, max_length=512),
                                  session: Session = Depends(get_session)):
    raw = _fetch_remote_workflow(session, port, path)
    outputs = _workflow_node_choices(_parse_workflow(raw), image=True)
    if not outputs:
        raise HTTPException(422, {"error": "未找到连有可编辑提示词的 SaveImage 节点。"})
    return {"success": True, "data": {"sha256": hashlib.sha256(raw.encode()).hexdigest(), "outputs": outputs}}


@router.put(CONNECTIONS + "/{port}/image-workflow/select")
def select_remote_image_workflow(port: int, payload: RemoteImageWorkflow, session: Session = Depends(get_session)):
    raw = _fetch_remote_workflow(session, port, payload.path)
    if hashlib.sha256(raw.encode()).hexdigest() != payload.sha256:
        raise HTTPException(409, {"error": "云端工作流已修改，请重新选择并核对节点。"})
    return _save_image_workflow(port, raw, payload.path, ImageNodeMapping(**payload.model_dump()), session)


@router.put(CONNECTIONS + "/{port}/image-workflow")
def save_image_workflow(port: int, payload: ImportedImageWorkflow, session: Session = Depends(get_session)):
    return _save_image_workflow(port, payload.workflow, payload.filename, payload, session)


@router.put(CONNECTIONS + "/{port}/image-workflow/sampling")
def save_image_sampling(port: int, payload: ImageSampling, session: Session = Depends(get_session)):
    connection = session.get(ShotImageConnection, port)
    if connection is None:
        raise HTTPException(404, "请先保存 SSH 隧道连接。")
    if _public_image_workflow(connection)["image_sampling"] is None:
        raise HTTPException(422, "请先保存支持采样设置的 FLUX 3 Klein 生产工作流。")
    previous = connection.image_workflow_json
    spec = SavedImageWorkflow.model_validate_json(previous)
    updated = spec.model_copy(update={"sampling": payload}).model_dump_json()
    write = session.exec(update(ShotImageConnection).where(
        ShotImageConnection.port == port, ShotImageConnection.image_workflow_json == previous,
    ).values(image_workflow_json=updated))
    if not write.rowcount:
        session.rollback()
        raise HTTPException(409, "图片工作流已更新，请刷新后重试。")
    session.commit()
    return {"success": True, "data": _public_image_workflow(connection)}


def _save_image_workflow(port: int, raw: str, path: str, payload: ImageNodeMapping | ImportedImageWorkflow, session: Session):
    connection = session.get(ShotImageConnection, port)
    if connection is None:
        raise HTTPException(404, "请先保存 SSH 隧道连接。")
    try:
        token = shot_image_queue.connection_token(connection)
        if len(token) >= 8 and token in raw:
            raise ValueError("请先将 Token 从工作流中移除。")
        workflow = _parse_workflow(raw)
        mapping = payload.model_dump(include=set(ImageNodeMapping.model_fields))
        if isinstance(payload, ImportedImageWorkflow) and _is_flux_klein_production(workflow, payload.output_node or "9"):
            mapping["positive_node"] = payload.positive_node or "4"
            mapping["output_node"] = payload.output_node or "9"
        outputs = _workflow_node_choices(workflow, image=True)
        output = next((item for item in outputs if item["id"] == mapping["output_node"]), None)
        if output is None:
            raise ValueError("请选择有效的图片保存节点。")
        prompts = {item["id"] for item in output["prompts"]}
        inputs = {item["id"] for item in output["inputs"]}
        if (mapping["positive_node"] not in prompts or mapping["positive_node"] == payload.negative_node
                or (payload.negative_node and payload.negative_node not in prompts)):
            raise ValueError("请选择不同且已接入图片输出的提示词节点。")
        if len(set(payload.reference_nodes)) != len(payload.reference_nodes) or not set(payload.reference_nodes) <= inputs:
            raise ValueError("请选择不同且已接入图片输出的 LoadImage 节点。")
        if output.get("dynamic_reference_capacity"):
            if mapping["positive_node"] != "4" or payload.negative_node not in {"", "5"} or payload.reference_nodes:
                raise ValueError("FLUX 3 Klein 生产工作流自动绑定参考图，正向节点为 4，负向节点为 5。")
            mapping["negative_node"] = "5"
        spec = SavedImageWorkflow(workflow=raw, remote_path=path, **mapping)
        if output.get("dynamic_reference_capacity") and connection.image_workflow_json:
            previous = SavedImageWorkflow.model_validate_json(connection.image_workflow_json)
            if previous.remote_path == path:
                spec.sampling = previous.sampling
    except (ValueError, RecursionError, comfyui.ComfyError) as exc:
        raise HTTPException(422, {"error": str(exc)}) from exc
    connection.image_workflow_json = spec.model_dump_json()
    session.commit()
    return {"success": True, "data": _public_image_workflow(connection)}


@router.get(CONNECTIONS + "/{port}/resources")
def connection_resources(port: int, session: Session = Depends(get_session)):
    from app.services.comfy_memory import snapshot
    generation_connection(session, port)
    try:
        with shot_image_queue.open_connection(session, port) as http:
            return {"success": True, "data": snapshot(http, port)}
    except (comfyui.ComfyError, httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(502, "无法读取 ComfyUI 资源，请检查实例和隧道连接。") from None
