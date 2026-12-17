import time

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.database import get_session
from app.integrations import comfyui, ssh_tunnel
from app.models.cloud_gpu import CloudGPUInstance
from app.models.cloud_tts import CloudTTSTest
from app.models.cloud_voice_batch import CloudVoiceBatch
from app.models.compute import ComputeConnection
from app.models.shot_image import ShotImageConnection, ShotImageJob, ShotMediaBatch
from app.services import cloud_gpu
from app.services.compute_power_scheduler import INTERRUPTED_SECONDS


router = APIRouter(prefix="/cloud-gpu-instances", tags=["cloud-gpu-instances"])


class InstanceConfig(BaseModel):
    compute_connection_id: str = Field(min_length=1, max_length=128)
    instance_id: str = Field(min_length=1, max_length=100)
    gpu_uuid: str = Field(pattern=r"^GPU-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")
    narration_local_port: int = Field(default=18191, ge=1024, le=65535)
    narration_remote_port: int = Field(default=8191, ge=1024, le=65535)


def _public(row: CloudGPUInstance) -> dict:
    return {**row.model_dump(exclude={"transition", "lease_until", "retry_at", "visual_batch_id", "visual_phase",
                                       "first_dispatch", "power_requested_at"}),
            "switching": bool(row.transition and row.lease_until > time.time())}


def _visual_work_blocks_binding(session: Session, port: int, *, first_binding: bool) -> bool:
    jobs = select(ShotImageJob.id).where(
        ShotImageJob.port == port, ShotImageJob.status.not_in(("succeeded", "failed", "closed")),
    )
    batches = select(ShotMediaBatch.id).where(
        ShotMediaBatch.port == port, ShotMediaBatch.status.in_(("queued", "images", "videos")),
    )
    if first_binding:
        paused_batch = select(ShotMediaBatch.id).where(
            ShotMediaBatch.id == ShotImageJob.batch_id, ShotMediaBatch.port == port,
            ShotMediaBatch.status.in_(("queued", "images", "videos")), ShotMediaBatch.paused.is_(True),
        ).exists()
        jobs = jobs.where(~(
            paused_batch & ShotImageJob.status.in_(("queued", "pending", "waiting_references"))
            & (ShotImageJob.prompt_id == "") & ShotImageJob.remote_cancel_requested.is_(False)
        ))
        batches = batches.where(ShotMediaBatch.paused.is_(False))
    return (session.exec(jobs.limit(1)).first() is not None
            or session.exec(batches.limit(1)).first() is not None)


@router.get("")
def list_instances(session: Session = Depends(get_session)):
    rows = session.exec(select(CloudGPUInstance).order_by(CloudGPUInstance.visual_port)).all()
    return {"success": True, "data": [_public(row) for row in rows]}


@router.put("/{visual_port}")
def save_instance(visual_port: int, payload: InstanceConfig, session: Session = Depends(get_session)):
    from app.services.compute_service import get_instance

    compute = session.get(ComputeConnection, payload.compute_connection_id)
    if compute is None:
        raise HTTPException(404, "云平台连接不存在。")
    platform_instance = get_instance(compute, payload.instance_id)
    if platform_instance.gpu_count > 1:
        raise HTTPException(422, "当前共享调度只支持单卡实例。")
    cloud_gpu.lock_database(session)
    visual = session.get(ShotImageConnection, visual_port)
    if visual is None or not visual.ssh_host or not visual.ssh_user:
        raise HTTPException(422, "请选择已保存的应用内 SSH 图视频连接。")
    if payload.narration_remote_port == visual.remote_port or session.get(ShotImageConnection, payload.narration_local_port):
        raise HTTPException(409, "配音端口与现有图视频端口冲突。")
    if session.exec(select(ShotImageConnection.port).where(
        func.lower(ShotImageConnection.ssh_host) == visual.ssh_host.lower(),
        ShotImageConnection.ssh_port == visual.ssh_port, ShotImageConnection.port != visual_port,
    )).first() is not None:
        raise HTTPException(409, "此 SSH 主机有多个图视频连接，请先统一入口。")
    row = session.get(CloudGPUInstance, visual_port)
    values = payload.model_dump()
    values["gpu_uuid"] = "GPU-" + payload.gpu_uuid[4:].lower()
    if row is not None and all(getattr(row, name) == value for name, value in values.items()):
        session.rollback()
        return {"success": True, "data": _public(row)}
    if _visual_work_blocks_binding(session, visual_port, first_binding=row is None):
        message = ("还有图视频任务正在处理。首次绑定可先暂停批次，等已提交的任务结束并归档后再保存。"
                   if row is None else "还有图视频任务未结束，请完成后再修改已有绑定。")
        raise HTTPException(409, message)
    if (row and (row.power_state or row.lease_until > time.time())) or any((
        session.exec(select(CloudTTSTest.id).where(CloudTTSTest.connection_port == visual_port,
                     CloudTTSTest.status.not_in(("succeeded", "failed"))).limit(1)).first(),
        session.exec(select(CloudVoiceBatch.id).where(CloudVoiceBatch.port == visual_port,
                     CloudVoiceBatch.status.not_in(("done", "failed"))).limit(1)).first(),
    )):
        raise HTTPException(409, "实例仍有待处理任务、服务切换或启停操作，请完成后再修改绑定。")
    if row is None:
        row = CloudGPUInstance(visual_port=visual_port, **values)
        session.add(row)
        previous_endpoint = (payload.narration_local_port, 8191)
    else:
        previous_endpoint = (row.narration_local_port, row.narration_remote_port)
        row.sqlmodel_update(values)
        row.owner = row.message = row.visual_batch_id = row.visual_phase = row.transition = ""
        row.first_dispatch = False
        row.lease_until = row.retry_at = 0
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "该实例、GPU UUID 或配音本地端口已绑定。") from exc
    if previous_endpoint != (row.narration_local_port, row.narration_remote_port):
        previous_local, previous_remote = previous_endpoint
        ssh_tunnel.tunnels.release(previous_local, ssh_tunnel.Target(
            visual.ssh_host, visual.ssh_user, visual.ssh_port, previous_remote,
        ))
    return {"success": True, "data": _public(row)}


@router.post("/{visual_port}/check")
def check_instance(visual_port: int, session: Session = Depends(get_session)):
    row = session.get(CloudGPUInstance, visual_port)
    if row is None:
        raise HTTPException(404, "请先保存实例的调度配置。")
    try:
        with cloud_gpu.services(session, row) as http:
            return {"success": True, "data": cloud_gpu.capabilities(http, row.gpu_uuid)}
    except (comfyui.ComfyError, ssh_tunnel.TunnelError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "无法检测图视频或配音服务，请检查远端服务、端口及托管配音节点。") from exc


@router.post("/{visual_port}/ensure-narration")
def ensure_service(visual_port: int, session: Session = Depends(get_session)):
    from uuid import uuid4

    cloud_gpu.lock_database(session)
    row = session.get(CloudGPUInstance, visual_port, populate_existing=True)
    if row is None:
        raise HTTPException(404, "调度配置不存在。")
    if row.power_state or row.lease_until > time.time() or cloud_gpu.occupied(session):
        raise HTTPException(409, "实例启停、切换或任务执行中，请稍后重试。")
    claim = uuid4().hex
    row.transition, row.lease_until = claim, time.time() + 180
    session.commit()
    try:
        with cloud_gpu.services(session, row) as http:
            cloud_gpu.ensure_narration(http, row, manual=True)
        message = "配音服务已就绪，GPU 身份已确认。"
    except cloud_gpu.InstanceBusy as exc:
        message = str(exc)
    except (httpx.HTTPError, comfyui.ComfyError, ssh_tunnel.TunnelError, ValueError, OSError) as exc:
        raise HTTPException(422, "检测失败，请检查 SSH、图视频服务和 GPU 绑定。") from exc
    finally:
        session.rollback()
        cloud_gpu.lock_database(session)
        current = session.get(CloudGPUInstance, visual_port, populate_existing=True)
        if current and current.transition == claim:
            current.transition, current.lease_until = "", 0
        session.commit()
    return {"success": True, "data": {"message": message}}


@router.post("/{visual_port}/resume")
def resume_instance(visual_port: int, session: Session = Depends(get_session)):
    from app.services.compute_service import get_instance

    row = session.get(CloudGPUInstance, visual_port)
    if row is None:
        raise HTTPException(404, "调度配置不存在。")
    if not row.power_state:
        return {"success": True, "data": _public(row)}
    requested = row.power_requested_at
    if time.time() < requested + INTERRUPTED_SECONDS:
        raise HTTPException(409, "关机结果仍待确认。请等待平台状态稳定后重试。")
    connection = session.get(ComputeConnection, row.compute_connection_id)
    if get_instance(connection, row.instance_id).state != "Running":
        raise HTTPException(409, "云平台尚未确认实例运行。")
    try:
        with cloud_gpu.services(session, row) as http:
            cloud_gpu.ensure_narration(http, row)
            cloud_gpu.capabilities(http, row.gpu_uuid)
    except cloud_gpu.InstanceBusy as exc:
        raise HTTPException(409, str(exc)) from exc
    except (httpx.HTTPError, comfyui.ComfyError, ssh_tunnel.TunnelError, ValueError, OSError) as exc:
        raise HTTPException(422, "请检查图视频和配音服务的托管配置。") from exc
    cloud_gpu.lock_database(session)
    row = session.get(CloudGPUInstance, visual_port, populate_existing=True)
    if row is None or row.power_requested_at != requested:
        raise HTTPException(409, "实例状态已变化，请刷新后重试。")
    row.power_state = row.message = ""
    row.power_requested_at = 0
    row.owner = row.visual_batch_id = row.visual_phase = ""
    row.first_dispatch = False
    row.lease_until = row.retry_at = 0
    session.commit()
    return {"success": True, "data": _public(row)}


@router.get("/schedule")
def schedule(session: Session = Depends(get_session)):
    from app.services.cloud_gpu_monitor import snapshot

    return {"success": True, "data": snapshot(session)}
