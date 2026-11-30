import hashlib
import json
import re
import secrets
import time
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.config import get_settings
from app.database import get_session
from app.infrastructure import credential_store
from app.infrastructure.atomic_files import atomic_output_path
from app.integrations import comfy_ltx23, comfyui, ssh_tunnel
from app.integrations.comfyui import output_dependencies as _output_dependencies
from app.models.shot_book import BookAsset, BookAssetImage, BookShot, ShotBook, ShotFields
from app.models.shot_image import (
    ACTIVE_ASSET_STATUSES, ShotGenerationDefaults, ShotImageConnection, ShotImageJob, ShotMediaBatch,
)
from app.services import shot_image_queue
from app.services.shot_references import MAX_REFERENCES, image_status, load_references


router = APIRouter(tags=["shot-images"])
JOBS = "/shot-books/{book_id}/shots/{shot_id}/image-jobs"
ASSET_JOBS = "/shot-books/{book_id}/assets/{asset_id}/image-jobs"
BATCHES = "/shot-books/{book_id}/media-batches"
Scope = Literal["shots", "assets"]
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


class ImageSampling(BaseModel):
    cfg: float = Field(default=1.0, ge=0, le=100)
    steps: int = Field(default=8, ge=1, le=10000)


class ImageRequest(BaseModel):
    port: int | None = Field(default=None, ge=1024, le=65535)
    request_id: UUID
    workflow: str | None = Field(default=None, max_length=2 * 1024 * 1024)
    positive_node: str = Field(default="", max_length=128)
    negative_node: str = Field(default="", max_length=128)
    output_node: str = Field(default="", max_length=128)
    reference_nodes: list[str] = Field(default_factory=list, max_length=MAX_REFERENCES)
    skip_optional_assets: set[str] = Field(default_factory=set, max_length=256)
    expected_reference_hashes: list[str] | None = Field(default=None, max_length=MAX_REFERENCES)
    generate_video: bool = False
    use_saved_workflow: bool = False
    sampling: ImageSampling | None = None


class ImageNodeMapping(BaseModel):
    positive_node: str = Field(min_length=1, max_length=128)
    negative_node: str = Field(default="", max_length=128)
    output_node: str = Field(min_length=1, max_length=128)
    reference_nodes: list[str] = Field(default_factory=list, max_length=MAX_REFERENCES)


class SavedImageWorkflow(ImageNodeMapping):
    workflow: str = Field(min_length=1, max_length=2 * 1024 * 1024)
    remote_path: str = Field(min_length=1, max_length=512)
    sampling: ImageSampling = Field(default_factory=ImageSampling)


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


class VideoWorkflow(BaseModel):
    workflow: str = Field(min_length=1, max_length=2 * 1024 * 1024)
    input_node: str = Field(min_length=1, max_length=128)
    positive_node: str = Field(min_length=1, max_length=128)
    output_node: str = Field(min_length=1, max_length=128)
    duration_node: str = Field(default="", max_length=128)
    remote_path: str = Field(default="", max_length=512)


class RemoteVideoWorkflow(BaseModel):
    path: str = Field(min_length=1, max_length=512)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    input_node: str = Field(min_length=1, max_length=128)
    positive_node: str = Field(min_length=1, max_length=128)
    output_node: str = Field(min_length=1, max_length=128)
    duration_node: str = Field(default="", max_length=128)


class VideoRequest(BaseModel):
    port: int | None = Field(default=None, ge=1024, le=65535)
    request_id: UUID


class DefaultConnectionRequest(BaseModel):
    port: int = Field(ge=1024, le=65535)


class MediaBatchRequest(ImageRequest):
    shot_ids: list[str] | None = Field(default=None, min_length=1)
    narration_id: UUID | None = None


class MediaMergeRequest(BaseModel):
    narration_id: UUID | None = None
    use_latest_videos: bool = False


def _public(job: ShotImageJob) -> dict:
    video = job.media_kind == "video"
    media = json.loads(job.images_json)
    return {"id": job.id, "port": job.port, "status": job.status, "error": job.error,
            "prompt_id": job.prompt_id, "created_at": job.created_at, "media_kind": job.media_kind,
            "elapsed_ms": shot_image_queue.elapsed_ms(job.started_at, job.finished_at),
            "images": [] if video else media, "videos": media if video else [],
            "source_image_job_id": json.loads(job.video_json).get("source_image_job_id") if video else None,
            "references": [
                {key: value for key, value in reference.items()
                 if key not in {"workspace", "extension", "node", "dependency_id", "description"}}
                for reference in json.loads(job.references_json)
            ]}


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


def _generation_connection(session: Session, port: int | None) -> ShotImageConnection:
    connection = session.get(ShotImageConnection, port) if port is not None else _default_connection(session)
    if connection is None:
        raise HTTPException(422, "请在云 GPU 平台保存默认 ComfyUI 连接。")
    return connection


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


def _parse_workflow(raw: str) -> dict:
    if len(raw.encode("utf-8")) > comfyui.MAX_WORKFLOW_BYTES:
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
    return workflow


def _vary_seeds(workflow: dict) -> None:
    for node in workflow.values():
        for key in ("seed", "noise_seed"):
            if type(node["inputs"].get(key)) is int:
                node["inputs"][key] = secrets.randbits(32)


def _is_flux_klein_production(workflow: dict, output: str) -> bool:
    if output != "9" or any(node in workflow for node in ("17", "31", "32", "33", "34", "35")):
        return False
    classes = ("UNETLoader", "CLIPLoader", "VAELoader", "CLIPTextEncode", "CLIPTextEncode",
               "EmptyFlux2LatentImage", "KSampler", "VAEDecode", "SaveImage")
    if any(workflow.get(str(index), {}).get("class_type") != name
           for index, name in enumerate(classes, 1)):
        return False
    sampler = workflow["7"]["inputs"]
    decoder = workflow["8"]["inputs"]
    return (
        workflow["1"]["inputs"].get("unet_name") == "flux3-image-klein-int8-convrot.safetensors"
        and workflow["2"]["inputs"].get("type") == "flux3"
        and sampler.get("model") == ["1", 0]
        and sampler.get("positive") == ["4", 0]
        and sampler.get("negative") == ["5", 0]
        and sampler.get("latent_image") == ["6", 0]
        and decoder.get("samples") == ["7", 0]
        and decoder.get("vae") == ["3", 0]
        and workflow["9"]["inputs"].get("images") == ["8", 0]
    )


def _prepare_flux_klein(workflow: dict, count: int, *, vary_seed: bool) -> list[str]:
    size = workflow["6"]["inputs"]
    if any(type(value) is not int or value < 16 or value % 16
           for value in (size.get("width"), size.get("height"))):
        raise ValueError("FLUX 3 Klein 的宽和高必须为 16 的正整数倍。")
    sampler = workflow["7"]["inputs"]
    steps = sampler.setdefault("steps", 16)
    if type(steps) is not int or not 1 <= steps <= 10000:
        raise ValueError("FLUX 3 Klein 的采样步数必须为 1 至 10000 的整数。")
    cfg = sampler.setdefault("cfg", 1)
    if type(cfg) not in (int, float) or not 0 <= cfg <= 100:
        raise ValueError("FLUX 3 Klein 的 CFG 必须为 0 至 100 的数值。")
    if vary_seed or "seed" not in sampler:
        sampler["seed"] = secrets.randbits(63)
    elif type(sampler["seed"]) is not int or not 0 <= sampler["seed"] < 2**64:
        raise ValueError("FLUX 3 Klein 的种子必须为无符号 64 位整数。")

    nodes = [str(31 + index) for index in range(count)]
    if nodes:
        inputs = {"positive": ["4", 0], "negative": ["5", 0], "vae": ["3", 0],
                  "resolution": "resize", "resolution.megapixels": 1.0}
        for index, node_id in enumerate(nodes):
            # The queue replaces this value with the uploaded filename before submission.
            workflow[node_id] = {"class_type": "LoadImage", "inputs": {"image": ""}}
            inputs[f"images.image{index}"] = [node_id, 0]
        workflow["17"] = {"class_type": "ReferenceMultiLatent", "inputs": inputs}
        sampler.update(positive=["17", 0], negative=["17", 1])
    return nodes


def _compile_video(payload: VideoWorkflow, prompt: str, job_id: str,
                   duration_ms: int | None = None) -> tuple[str, bool]:
    workflow = _parse_workflow(payload.workflow)
    if payload.output_node not in workflow:
        raise ValueError("视频正式输出节点不存在。")
    dependencies = _output_dependencies(workflow, payload.output_node)
    loader = workflow.get(payload.input_node, {})
    if (payload.input_node not in dependencies or loader.get("class_type") != "LoadImage"
            or not isinstance(loader["inputs"].get("image"), str)):
        raise ValueError("视频输入须使用接入正式输出的 LoadImage 节点。")
    if payload.positive_node not in dependencies:
        raise ValueError("视频提示词节点须接入正式输出。")
    ltx23 = comfy_ltx23.matches(workflow, payload.output_node)
    if ltx23:
        if (payload.input_node, payload.positive_node, payload.duration_node) != (
            comfy_ltx23.SOURCE_NODE, comfy_ltx23.PROMPT_NODE, "",
        ):
            raise ValueError("LTX 2.3 工作流须选择源图 400 和提示词 303，时长节点留空以自动跟随分镜。")
        comfy_ltx23.configure_video(workflow, duration_ms)
    elif payload.duration_node:
        duration = workflow.get(payload.duration_node, {})
        if (payload.duration_node not in dependencies or duration.get("class_type") != "PrimitiveInt"
                or type(duration["inputs"].get("value")) is not int):
            raise ValueError("时长节点须使用接入正式输出且 value 为整数的 PrimitiveInt（单位为秒）。")
        if duration_ms is not None:
            if duration_ms <= 0:
                raise ValueError("分镜时长须大于零。")
            duration["inputs"]["value"] = (duration_ms + 999) // 1000
    _inject(workflow, payload.positive_node, prompt)
    workflow = {node_id: node for node_id, node in workflow.items() if node_id in dependencies}
    output_inputs = workflow[payload.output_node]["inputs"]
    if isinstance(output_inputs.get("filename_prefix"), str):
        output_inputs["filename_prefix"] = f"TubeAiFolw/{job_id}"
    _vary_seeds(workflow)
    return json.dumps(workflow, ensure_ascii=False, allow_nan=False), ltx23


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


def _new_video_job(connection: ShotImageConnection, shot: BookShot, request_id: str, workspace: str) -> ShotImageJob:
    if not connection.video_workflow_json:
        raise ValueError("请先为此连接保存图生视频工作流。")
    if not shot.motion_prompt.strip():
        raise ValueError("请先保存镜头的视频生成提示词。")
    spec = VideoWorkflow.model_validate_json(connection.video_workflow_json)
    job_id = uuid4().hex
    workflow, ltx23 = _compile_video(spec, shot.motion_prompt, job_id, shot.duration_ms)
    video = {"input_node": spec.input_node}
    if ltx23:
        video["ltx23_compatibility"] = True
    return ShotImageJob(
        id=job_id, book_id=shot.book_id, shot_id=shot.shot_id, media_kind="video",
        port=connection.port, request_id=request_id, workspace=workspace,
        workflow_json=workflow, output_node=spec.output_node,
        workflow_sha256=hashlib.sha256(spec.workflow.encode()).hexdigest(),
        video_json=json.dumps(video),
    )


def _remove_unused_optional_references(workflow: dict, mapped: set[str]) -> None:
    unused = {
        node_id for node_id, node in workflow.items()
        if node["class_type"] == "LoadImage" and node_id not in mapped
        and isinstance(node.get("_meta"), dict)
        and node["_meta"].get("tubeaifolw_optional_reference") is True
    }
    if not unused:
        return
    for node in workflow.values():
        inputs = node["inputs"]
        for field, value in list(inputs.items()):
            if (not isinstance(value, list) or len(value) != 2
                    or not isinstance(value[0], str) or value[0] not in unused):
                continue
            if (node["class_type"] not in {"ReferenceMultiLatent", "TextGenerateV2"}
                    or not re.fullmatch(r"images\.image[0-9]+", field) or value[1] != 0):
                raise ValueError(f"可选参考图节点 {value[0]} 必须连接到受支持的可选图片输入。")
            del inputs[field]
    for node_id in unused:
        del workflow[node_id]


def compile_workflow(payload: ImageRequest, book: ShotBook, fields: ShotFields, job_id: str,
                     references: list[dict], *, vary_seed: bool = False) -> tuple[str, str, str]:
    raw = payload.workflow
    if raw is None:
        raise ValueError("请先为云端连接保存图片工作流。")
    workflow = _parse_workflow(raw)
    positive, negative, output = payload.positive_node, payload.negative_node, payload.output_node
    production = _is_flux_klein_production(workflow, output or "9")
    if production:
        if positive not in {"", "4"} or negative not in {"", "5"} or any(payload.reference_nodes):
            raise ValueError("FLUX 3 Klein 生产工作流自动分配参考图，正向节点为 4，负向节点为 5。")
        positive, negative, output = "4", "5", "9"
    if not positive or positive == negative or output not in workflow:
        raise ValueError("请填写正向文本节点和正式输出节点，正负向节点须不同。")
    positive_text = "\n\n".join(filter(None, (book.style_prompt, fields.image_prompt)))
    negative_text = "\n\n".join(filter(None, (book.style_negative_prompt, fields.negative_prompt)))
    nodes = payload.reference_nodes[:len(references)]
    if production:
        if len(references) > MAX_REFERENCES:
            raise ValueError(f"FLUX 3 Klein 最多使用 {MAX_REFERENCES} 张参考图。")
        nodes = _prepare_flux_klein(workflow, len(references), vary_seed=vary_seed)
        sampler = workflow["7"]["inputs"]
        if payload.sampling is not None:
            sampler.update(payload.sampling.model_dump())
        elif negative_text.strip() and sampler["cfg"] == 1:
            sampler["cfg"] = 1.5
    elif vary_seed:
        _vary_seeds(workflow)
    mapped = {node for node in nodes if node}
    if references:
        if len(mapped) != sum(bool(node) for node in nodes):
            raise ValueError("请为每张参考图填写不同的 LoadImage 节点 ID。")
        if mapped and not mapped.issubset(_output_dependencies(workflow, output)):
            raise ValueError("参考图 LoadImage 节点必须接入正式输出工作流。")
        for index, reference in enumerate(references):
            node = nodes[index] if index < len(nodes) else ""
            label = f"{reference['display_name']} · {reference['variant_key']}"
            if node:
                loader = workflow[node]
                if loader.get("class_type") != "LoadImage" or not isinstance(loader["inputs"].get("image"), str):
                    raise ValueError(f"参考图节点 {node} 必须是带图片字段的 LoadImage。")
                reference["node"] = node
                positive_text += f"\n参考图 {index + 1} {label}。{reference['usage_note']}"
            else:
                guidance = "\n".join(filter(None, (reference["description"], reference["usage_note"])))
                positive_text += f"\n参考资产 {label}。{guidance}"
    _inject(workflow, positive, positive_text)
    if negative:
        _inject(workflow, negative, negative_text)
    _remove_unused_optional_references(workflow, mapped)
    output_inputs = workflow[output]["inputs"]
    if isinstance(output_inputs.get("filename_prefix"), str):
        output_inputs["filename_prefix"] = f"TubeAiFolw/{job_id}"
    if payload.use_saved_workflow:
        required_nodes = _output_dependencies(workflow, output)
        workflow = {node_id: node for node_id, node in workflow.items() if node_id in required_nodes}
    return json.dumps(workflow, ensure_ascii=False, allow_nan=False), output, hashlib.sha256(raw.encode()).hexdigest()


def _resolve_image_workflow(payload: ImageRequest, connection: ShotImageConnection) -> ImageRequest:
    if payload.workflow is not None:
        return payload
    if not connection.image_workflow_json:
        raise ValueError("请先为云端连接保存图片工作流。")
    spec = SavedImageWorkflow.model_validate_json(connection.image_workflow_json)
    return payload.model_copy(update={
        **spec.model_dump(exclude={"remote_path", "sampling"}),
        "sampling": spec.sampling,
        "use_saved_workflow": True,
    })


@router.post(JOBS, status_code=202)
def enqueue_shot(book_id: str, shot_id: str, payload: ImageRequest, session: Session = Depends(get_session)):
    return enqueue(book_id, "shots", shot_id, payload, session)


@router.post(ASSET_JOBS, status_code=202)
def enqueue_asset(book_id: str, asset_id: str, payload: ImageRequest, session: Session = Depends(get_session)):
    return enqueue(book_id, "assets", asset_id, payload, session)


@router.post(JOBS + "/video", status_code=202)
def enqueue_video(book_id: str, shot_id: str, payload: VideoRequest, session: Session = Depends(get_session)):
    shot = session.get(BookShot, (book_id, shot_id))
    if shot is None:
        raise HTTPException(404, "镜头不存在。")
    request_id = str(payload.request_id)
    existing = _existing_request(session, request_id, book_id, shot_id, None, "video")
    if existing:
        return {"success": True, "data": _public(existing)}
    connection = _generation_connection(session, payload.port)
    _reserve_generation(session, book_id, connection.port)
    try:
        job = _new_video_job(connection, shot, request_id, str(get_settings().workspace_dir.resolve()))
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, str(exc)) from exc
    try:
        session.add(job)
        session.flush()
        source = session.exec(select(ShotImageJob).where(
            ShotImageJob.book_id == book_id, ShotImageJob.shot_id == shot_id,
            ShotImageJob.status == "succeeded", ShotImageJob.media_kind == "image",
        ).order_by(ShotImageJob.created_at.desc(), ShotImageJob.id)).first()
        if source is None:
            session.rollback()
            raise HTTPException(409, "请先完成镜头图片生成。")
        shot_image_queue.bind_video_source(job, source)
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        existing = _existing_request(session, request_id, book_id, shot_id, None, "video")
        if existing:
            return {"success": True, "data": _public(existing)}
        raise HTTPException(409, "此镜头已有待完成的生成任务。") from exc
    return {"success": True, "data": _public(job)}


def _existing_request(session: Session, request_id: str, book_id: str, shot_id: str | None,
                      asset_id: str | None, kind: str = "image") -> ShotImageJob | None:
    job = session.exec(select(ShotImageJob).where(ShotImageJob.request_id == request_id)).first()
    if job and (job.book_id, job.shot_id, job.asset_id, job.media_kind) != (book_id, shot_id, asset_id, kind):
        raise HTTPException(409, "请求 ID 已用于其他生成任务。")
    return job


def _queue_reference(session: Session, book: ShotBook, asset: BookAsset, payload: ImageRequest, workspace: str,
                     batch_id: str | None = None) -> str:
    job_id = uuid4().hex
    prompt = asset.reference_prompt.strip() or (
        f"Create a clear reference image focused on {asset.display_name}. "
        f"Asset type: {asset.asset_type}. Variant: {asset.variant_key}.\n{asset.source_note}"
    )
    workflow, output, template_hash = compile_workflow(
        payload, book,
        ShotFields(visual_description=asset.display_name, image_prompt=prompt), job_id, [], vary_seed=True,
    )
    session.exec(insert(ShotImageJob).values(**ShotImageJob(
        id=job_id, book_id=book.id, asset_id=asset.asset_id, port=payload.port, request_id=str(uuid4()),
        workspace=workspace, workflow_json=workflow, output_node=output, workflow_sha256=template_hash,
        batch_id=batch_id,
    ).model_dump()).on_conflict_do_nothing())
    return session.exec(select(ShotImageJob.id).where(
        ShotImageJob.book_id == book.id, ShotImageJob.asset_id == asset.asset_id,
        ShotImageJob.status.in_(ACTIVE_ASSET_STATUSES),
    )).one()


def _reserve_generation(session: Session, book_id: str, port: int) -> None:
    # Serialize admission with a batch's reservation of the book and port.
    session.exec(update(ShotImageConnection).where(ShotImageConnection.port == port).values(
        port=ShotImageConnection.port,
    ))
    batch = session.exec(select(ShotMediaBatch.id).where(
        ShotMediaBatch.status.in_(("images", "videos")),
        (ShotMediaBatch.book_id == book_id) | (ShotMediaBatch.port == port),
    )).first()
    if batch:
        raise HTTPException(409, "此视频或云端连接正在执行批量生成。")


def _shot_references(session: Session, shot: BookShot, payload: ImageRequest):
    references = []
    missing = []
    enable_images = []
    for asset, link, image in load_references(session, shot.book_id, shot.shot_id):
        if not link.required and asset.asset_id in payload.skip_optional_assets:
            continue
        reference = {**asset.model_dump(include={"asset_id", "display_name", "variant_key"}),
                     "usage_note": link.usage_note,
                     "description": asset.reference_prompt.strip() or asset.source_note.strip()}
        if image_status(image) != "missing" and image is not None:
            reference.update(image.model_dump(include={"sha256", "workspace", "extension"}))
            references.append(reference)
            if not image.approved:
                enable_images.append(image)
        elif link.required:
            reference["sha256"] = ""
            references.append(reference)
            missing.append((asset, reference))
    if len(references) > MAX_REFERENCES:
        raise HTTPException(422, f"每次最多使用 {MAX_REFERENCES} 张参考图。请调整本镜头启用的参考。")
    if payload.expected_reference_hashes is not None and payload.expected_reference_hashes != [
        reference["sha256"] for reference in references if reference["sha256"]
    ]:
        raise HTTPException(409, "参考图已变化，请刷新分镜并核对后再生成。")
    return references, missing, enable_images


def enqueue(book_id: str, scope: Scope, subject_id: str, payload: ImageRequest, session: Session,
            *, batch: ShotMediaBatch | None = None):
    shot_id, asset_id = (subject_id, None) if scope == "shots" else (None, subject_id)
    book = session.get(ShotBook, book_id)
    model = BookShot if scope == "shots" else BookAsset
    subject = session.get(model, (book_id, subject_id))
    if subject is None or book is None:
        raise HTTPException(404, "镜头或参考资产不存在。")
    request_id = str(payload.request_id)
    existing = _existing_request(session, request_id, book_id, shot_id, asset_id)
    if existing:
        return {"success": True, "data": _public(existing)}
    references = []
    missing = []
    enable_images = []
    if isinstance(subject, BookShot):
        if not subject.image_prompt.strip():
            raise HTTPException(422, "请先保存镜头的图片生成提示词。")
        fields = subject
        references, missing, enable_images = _shot_references(session, subject, payload)
    else:
        if subject.reference_mode != "generate" or not subject.reference_prompt.strip():
            raise HTTPException(422, "该资产需要人工提供参考图。")
        fields = ShotFields(visual_description=subject.display_name, image_prompt=subject.reference_prompt)
    connection = _generation_connection(session, payload.port)
    payload = payload.model_copy(update={"port": connection.port})
    if batch is None:
        _reserve_generation(session, book_id, payload.port)
    job_id = uuid4().hex
    workspace = str(get_settings().workspace_dir.resolve())
    followup = "{}"
    try:
        payload = _resolve_image_workflow(payload, connection)
        workflow, output, template_hash = compile_workflow(
            payload, book, fields, job_id, references, vary_seed=True,
        )
        token = credential_store.load_secret(connection.credential_id)
        if not token:
            raise ValueError("请重新保存 ComfyUI Token。")
        if payload.workflow and len(token) >= 8 and token in payload.workflow:
            raise ValueError("请先将 Token 从工作流中移除。")
        if payload.generate_video:
            if not isinstance(subject, BookShot):
                raise ValueError("只有镜头图片可以继续生成视频。")
            followup = _new_video_job(connection, subject, str(uuid4()), workspace).model_dump_json()
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, str(exc)) from exc
    job = ShotImageJob(id=job_id, book_id=book_id, shot_id=shot_id, asset_id=asset_id, port=payload.port,
                       request_id=request_id, workflow_json=workflow, output_node=output,
                       workflow_sha256=template_hash, workspace=workspace, video_json=followup,
                       batch_id=batch.id if batch else None)
    try:
        session.add(job)
        session.flush()
        for asset, reference in missing:
            # A shared asset can finish between the initial lookup and acquiring the SQLite write lock.
            current = session.get(BookAssetImage, (book_id, asset.asset_id), populate_existing=True)
            if image_status(current) != "missing" and current is not None:
                reference.update(current.model_dump(include={"sha256", "workspace", "extension"}))
                enable_images.append(current)
            else:
                reference["dependency_id"] = _queue_reference(session, book, asset, payload, workspace,
                                                               job.batch_id)
        for image in enable_images:
            image.approved = True
        if any("dependency_id" in reference for reference in references):
            job.status = "waiting_references"
        job.references_json = json.dumps(references, ensure_ascii=False)
        if batch is None:
            session.commit()
        else:
            session.flush()
    except IntegrityError as exc:
        if batch is not None:
            raise
        session.rollback()
        existing = _existing_request(session, request_id, book_id, shot_id, asset_id)
        if existing:
            return {"success": True, "data": _public(existing)}
        raise HTTPException(409, "此镜头或参考资产已有待完成的生成任务。") from exc
    session.refresh(job)
    return {"success": True, "data": _public(job)}


def _batch_summary(batch: ShotMediaBatch) -> dict:
    return {"id": batch.id, "port": batch.port, "status": batch.status, "error": batch.error,
            "paused": batch.paused,
            "created_at": batch.created_at, "elapsed_ms": shot_image_queue.elapsed_ms(
                batch.created_at, batch.finished_at),
            "merge_elapsed_ms": shot_image_queue.elapsed_ms(batch.merge_started_at, batch.finished_at),
            "duration_ms": batch.duration_ms, "has_narration": bool(batch.narration_id)}


def _require_batch(session: Session, book_id: str, batch_id: str) -> ShotMediaBatch:
    batch = session.get(ShotMediaBatch, batch_id)
    if batch is None or batch.book_id != book_id:
        raise HTTPException(404, "批量任务不存在。")
    return batch


@router.post(BATCHES + "/narration", status_code=201)
def upload_batch_narration(book_id: str, file: UploadFile, batch_id: str | None = None,
                           session: Session = Depends(get_session)):
    if session.get(ShotBook, book_id) is None:
        raise HTTPException(404, "视频不存在。")
    workspace = (Path(_require_batch(session, book_id, batch_id).workspace) if batch_id else
                 get_settings().workspace_dir.resolve())
    narration_id = uuid4().hex
    path = shot_image_queue.narration_path(workspace, book_id, narration_id)
    try:
        with atomic_output_path(path) as temporary:
            size = 0
            with temporary.open("wb") as stream:
                while chunk := file.file.read(1024 * 1024):
                    size += len(chunk)
                    if size > 1024 ** 3:
                        raise HTTPException(413, "完整配音文件不能超过 1 GB。")
                    stream.write(chunk)
            duration = shot_image_queue.narration_duration(temporary)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(422, "无法读取配音，请检查音频文件及本地 ffprobe 配置。") from exc
    except OSError as exc:
        raise HTTPException(500, "无法保存配音，请检查工作目录。") from exc
    return {"success": True, "data": {"id": narration_id, "duration_ms": duration}}


def _validate_batch_timing(session: Session, batch: ShotMediaBatch, items: list[dict]) -> None:
    try:
        audio_ms = None
        if batch.narration_id:
            all_shots = set(session.exec(select(BookShot.shot_id).where(BookShot.book_id == batch.book_id)))
            if all_shots != {item["shot_id"] for item in items}:
                raise ValueError("完整配音只能用于包含文档全部镜头的批次。")
            audio_ms = shot_image_queue.narration_duration(
                shot_image_queue.narration_path(Path(batch.workspace), batch.book_id, batch.narration_id)
            )
        shot_image_queue.merge_timing(items, audio_ms)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(422, "无法读取配音，请检查音频文件及本地 ffprobe 配置。") from exc


@router.post(BATCHES, status_code=202)
def create_media_batch(book_id: str, payload: MediaBatchRequest, session: Session = Depends(get_session)):
    batch_id = payload.request_id.hex
    existing = session.get(ShotMediaBatch, batch_id)
    if existing is not None:
        return {"success": True, "data": _batch_summary(_require_batch(session, book_id, batch_id))}
    if session.get(ShotBook, book_id) is None:
        raise HTTPException(404, "视频不存在。")
    connection = _generation_connection(session, payload.port)
    if not connection.video_workflow_json:
        raise HTTPException(422, "请先为云端连接保存图生视频工作流。")
    query = select(BookShot).where(BookShot.book_id == book_id).order_by(BookShot.shot_order)
    wanted = set(payload.shot_ids or [])
    shots = [shot for shot in session.exec(query) if not wanted or shot.shot_id in wanted]
    if not shots or (wanted and len(wanted) != len(shots)):
        raise HTTPException(422, "批量范围内没有可用镜头，或包含不存在的镜头。")
    missing = [shot.shot_id for shot in shots if not shot.image_prompt.strip() or not shot.motion_prompt.strip()]
    if missing:
        raise HTTPException(422, "请先补齐图片和视频提示词：" + "、".join(missing[:10])
                            + (f" 等 {len(missing)} 镜" if len(missing) > 10 else ""))
    batch = ShotMediaBatch(id=batch_id, book_id=book_id, port=connection.port,
                           workspace=str(get_settings().workspace_dir.resolve()), created_at=time.time(),
                           narration_id=payload.narration_id.hex if payload.narration_id else None)
    items = [{"shot_id": shot.shot_id, "start_ms": shot.start_ms, "end_ms": shot.end_ms} for shot in shots]
    _validate_batch_timing(session, batch, items)
    try:
        session.add(batch)
        session.flush()
        if session.exec(select(ShotImageJob.id).where(
            ShotImageJob.status.in_((*ACTIVE_ASSET_STATUSES, "waiting_references")),
            (ShotImageJob.port == batch.port) | (ShotImageJob.book_id == book_id),
        )).first():
            raise HTTPException(409, "请先完成或处理此视频和云端连接上的现有生成任务。")
        for shot, item in zip(shots, items, strict=True):
            image_payload = payload.model_copy(update={
                "port": connection.port, "generate_video": True, "request_id": uuid4(),
            })
            try:
                image_id = enqueue(book_id, "shots", shot.shot_id, image_payload, session, batch=batch)["data"]["id"]
            except HTTPException as exc:
                raise HTTPException(exc.status_code, f"{shot.shot_id} · {exc.detail}") from exc
            image = session.get(ShotImageJob, image_id)
            item.update(image_id=image_id, video_id=json.loads(image.video_json)["id"])
        batch.items_json = json.dumps(items, ensure_ascii=False)
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        if session.get(ShotMediaBatch, batch_id) is not None:
            return {"success": True, "data": _batch_summary(_require_batch(session, book_id, batch_id))}
        raise HTTPException(409, "此视频或云端连接已有批量任务。") from exc
    except HTTPException:
        session.rollback()
        raise
    return {"success": True, "data": _batch_summary(batch)}


@router.get(BATCHES)
def list_media_batches(book_id: str, session: Session = Depends(get_session)):
    batches = session.exec(select(ShotMediaBatch).where(ShotMediaBatch.book_id == book_id)
                           .order_by(ShotMediaBatch.created_at.desc()))
    return {"success": True, "data": [_batch_summary(batch) for batch in batches]}


@router.get(BATCHES + "/{batch_id}")
def get_media_batch(book_id: str, batch_id: str, session: Session = Depends(get_session)):
    batch = _require_batch(session, book_id, batch_id)
    jobs = {row.id: row for row in session.exec(select(
        ShotImageJob.id, ShotImageJob.status, ShotImageJob.error, ShotImageJob.started_at, ShotImageJob.finished_at,
    ).where(ShotImageJob.batch_id == batch.id))}
    items = []
    for item in json.loads(batch.items_json):
        shot = {"shot_id": item["shot_id"]}
        for kind in ("image", "video"):
            job = jobs.get(item[f"{kind}_id"])
            shot[kind] = None if job is None else {
                "status": job.status, "error": job.error,
                "elapsed_ms": shot_image_queue.elapsed_ms(job.started_at, job.finished_at),
            }
        items.append(shot)
    return {"success": True, "data": {**_batch_summary(batch), "items": items}}


@router.post(BATCHES + "/{batch_id}/pause")
def pause_media_batch(book_id: str, batch_id: str, session: Session = Depends(get_session)):
    return _set_media_batch_paused(book_id, batch_id, True, session)


@router.post(BATCHES + "/{batch_id}/resume")
def resume_media_batch(book_id: str, batch_id: str, session: Session = Depends(get_session)):
    return _set_media_batch_paused(book_id, batch_id, False, session)


def _set_media_batch_paused(book_id: str, batch_id: str, paused: bool, session: Session):
    batch = _require_batch(session, book_id, batch_id)
    result = session.exec(update(ShotMediaBatch).where(
        ShotMediaBatch.id == batch.id, ShotMediaBatch.status.in_(("images", "videos", "merge_pending")),
    ).values(paused=paused))
    if not result.rowcount:
        session.rollback()
        raise HTTPException(409, "当前阶段无法暂停或继续。")
    session.commit()
    return {"success": True, "data": _batch_summary(batch)}


@router.post(BATCHES + "/{batch_id}/merge")
def retry_media_merge(book_id: str, batch_id: str, payload: MediaMergeRequest | None = None,
                      session: Session = Depends(get_session)):
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    batch = _require_batch(session, book_id, batch_id)
    try:
        if batch.status not in ("succeeded", "merge_failed"):
            raise HTTPException(409, "当前任务无法重新合并。")
        items = shot_image_queue.batch_timing(session, book_id, json.loads(batch.items_json))
        if payload and payload.narration_id:
            batch.narration_id = payload.narration_id.hex
        _validate_batch_timing(session, batch, items)
        if payload and payload.use_latest_videos:
            for item in items:
                candidates = session.exec(select(ShotImageJob).where(
                    ShotImageJob.book_id == book_id, ShotImageJob.shot_id == item["shot_id"],
                    ShotImageJob.media_kind == "video", ShotImageJob.status == "succeeded",
                ).order_by(ShotImageJob.finished_at.desc(), ShotImageJob.created_at.desc(), ShotImageJob.id.desc()))
                latest = next((job for job in candidates if shot_image_queue.image_path(job, "01.mp4").is_file()), None)
                if latest is not None:
                    item["video_id"] = latest.id
        batch.items_json = json.dumps(items, ensure_ascii=False)
        batch.status = "merge_pending"
        batch.error = ""
        batch.paused = False
        batch.finished_at = batch.merge_started_at = 0
        batch.duration_ms = None
        session.commit()
    except ValueError as exc:
        session.rollback()
        raise HTTPException(422, str(exc)) from exc
    except HTTPException:
        session.rollback()
        raise
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "请先等待此视频的当前批量任务完成。") from exc
    return {"success": True, "data": _batch_summary(batch)}


@router.get(BATCHES + "/{batch_id}/video")
def get_media_batch_video(book_id: str, batch_id: str, session: Session = Depends(get_session)):
    batch = _require_batch(session, book_id, batch_id)
    path = shot_image_queue.batch_video_path(batch)
    if batch.status != "succeeded" or not path.is_file():
        raise HTTPException(404, "合并视频不可用。")
    return FileResponse(path, media_type="video/mp4", filename=f"TubeAiFolw-{batch.id}.mp4")


@router.get(JOBS)
def list_shot_jobs(book_id: str, shot_id: str, session: Session = Depends(get_session)):
    return list_jobs(book_id, "shots", shot_id, session)


@router.get(ASSET_JOBS)
def list_asset_jobs(book_id: str, asset_id: str, session: Session = Depends(get_session)):
    return list_jobs(book_id, "assets", asset_id, session)


def list_jobs(book_id: str, scope: Scope, subject_id: str, session: Session):
    subject_column = ShotImageJob.shot_id if scope == "shots" else ShotImageJob.asset_id
    jobs = session.exec(select(ShotImageJob).where(
        ShotImageJob.book_id == book_id, subject_column == subject_id,
    ).order_by(ShotImageJob.created_at.desc(), ShotImageJob.id)).all()
    return {"success": True, "data": [_public(job) for job in jobs]}


def _require_job(session: Session, book_id: str, scope: Scope, subject_id: str, job_id: str) -> ShotImageJob:
    job = session.get(ShotImageJob, job_id)
    if job is None or job.book_id != book_id or (job.shot_id if scope == "shots" else job.asset_id) != subject_id:
        raise HTTPException(404, "出图任务不存在。")
    return job


@router.post(JOBS + "/{job_id}/resume")
def resume_shot(book_id: str, shot_id: str, job_id: str, session: Session = Depends(get_session)):
    return resume(book_id, "shots", shot_id, job_id, session)


@router.post(ASSET_JOBS + "/{job_id}/resume")
def resume_asset(book_id: str, asset_id: str, job_id: str, session: Session = Depends(get_session)):
    return resume(book_id, "assets", asset_id, job_id, session)


def resume(book_id: str, scope: Scope, subject_id: str, job_id: str, session: Session):
    job = _require_job(session, book_id, scope, subject_id, job_id)
    status = {"waiting_remote": "remote", "waiting_download": "downloading"}.get(job.status)
    if status is None:
        raise HTTPException(409, "当前任务无法恢复。")
    return _transition(session, job, status)


@router.post(JOBS + "/{job_id}/resolve-unknown")
def resolve_unknown_shot(book_id: str, shot_id: str, job_id: str, session: Session = Depends(get_session)):
    return resolve_unknown(book_id, "shots", shot_id, job_id, session)


@router.post(ASSET_JOBS + "/{job_id}/resolve-unknown")
def resolve_unknown_asset(book_id: str, asset_id: str, job_id: str, session: Session = Depends(get_session)):
    return resolve_unknown(book_id, "assets", asset_id, job_id, session)


def resolve_unknown(book_id: str, scope: Scope, subject_id: str, job_id: str, session: Session):
    job = _require_job(session, book_id, scope, subject_id, job_id)
    if job.status not in ("submission_unknown", "waiting_remote"):
        raise HTTPException(409, "当前任务无需人工结束。")
    return _transition(session, job, "closed")


def _transition(session: Session, job: ShotImageJob, status: str) -> dict:
    result = session.exec(update(ShotImageJob).where(
        ShotImageJob.id == job.id, ShotImageJob.status == job.status,
    ).values(status=status, error="", next_check=0,
             finished_at=time.time() if status == "closed" else 0,
             deadline=time.time() + shot_image_queue.REMOTE_DEADLINE))
    if not result.rowcount:
        raise HTTPException(409, "任务状态已变化，请刷新后重试。")
    session.commit()
    session.refresh(job)
    return {"success": True, "data": _public(job)}


@router.get(JOBS + "/{job_id}/images/{filename}")
def get_shot_image(book_id: str, shot_id: str, job_id: str, filename: str, session: Session = Depends(get_session)):
    return get_image(book_id, "shots", shot_id, job_id, filename, session)


@router.get(ASSET_JOBS + "/{job_id}/images/{filename}")
def get_asset_image(book_id: str, asset_id: str, job_id: str, filename: str, session: Session = Depends(get_session)):
    return get_image(book_id, "assets", asset_id, job_id, filename, session)


def get_image(book_id: str, scope: Scope, subject_id: str, job_id: str, filename: str, session: Session):
    job = _require_job(session, book_id, scope, subject_id, job_id)
    if job.media_kind != "image" or not any(image["filename"] == filename for image in json.loads(job.images_json)):
        raise HTTPException(404, "图片不存在。")
    try:
        path = shot_image_queue.image_path(job, filename)
    except ValueError as exc:
        raise HTTPException(404, "图片路径无效。") from exc
    if not path.is_file():
        raise HTTPException(404, "本地图片已移除。")
    return FileResponse(path, headers={"X-Content-Type-Options": "nosniff"})


@router.get(JOBS + "/{job_id}/videos/{filename}")
def get_shot_video(book_id: str, shot_id: str, job_id: str, filename: str, session: Session = Depends(get_session)):
    job = _require_job(session, book_id, "shots", shot_id, job_id)
    if job.media_kind != "video" or job.status != "succeeded" or filename != "01.mp4":
        raise HTTPException(404, "视频不存在。")
    try:
        path = shot_image_queue.image_path(job, filename)
    except ValueError as exc:
        raise HTTPException(404, "视频路径无效。") from exc
    if not path.is_file():
        raise HTTPException(404, "本地视频已移除。")
    return FileResponse(path, media_type="video/mp4", headers={"X-Content-Type-Options": "nosniff"})
