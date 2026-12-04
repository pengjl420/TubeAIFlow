"""Manual and scheduled compute control."""
import json
import time
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.database import get_session
from app.infrastructure import credential_store
from app.integrations.compshare import CompShareClient
from app.models.compute import ComputeConnection, ComputePowerSchedule
from app.providers.compute import ComputeError
from app.services import cloud_gpu
from app.services.compute_power_scheduler import GRACE_SECONDS, MISSED_RESULT

router = APIRouter(prefix="/compute/connections", tags=["compute"])


class ConnectionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    region: str = Field(default="", max_length=100)
    zone: str = Field(default="", max_length=100)
    project_id: str = Field(default="", max_length=100)
    public_key: SecretStr
    private_key: SecretStr


class InstanceBinding(BaseModel):
    instance_id: str = Field(min_length=1, max_length=100)


class PowerScheduleCreate(InstanceBinding):
    start_at: AwareDatetime | None = None
    stop_at: AwareDatetime | None = None


def _connection(session, connection_id):
    row = session.get(ComputeConnection, connection_id)
    if row is None:
        raise HTTPException(404, detail={"code": "COMPUTE_CONNECTION_NOT_FOUND", "error": "连接不存在"})
    return row


def _public(row):
    return {**row.model_dump(exclude={"credential_id"}), "management_mode": "manual"}


def _client(row):
    try:
        value = json.loads(credential_store.load_secret(row.credential_id))
        return CompShareClient(value["public_key"], value["private_key"])
    except (ValueError, KeyError, TypeError):
        raise ComputeError("COMPUTE_AUTH_FAILED") from None


def _query(row, **kwargs):
    try:
        return _client(row).list_instances(region=row.region, zone=row.zone,
                                           project_id=row.project_id, **kwargs)
    except ComputeError as exc:
        raise HTTPException(502, detail={"code": exc.code, "error": "云 GPU 查询失败，请检查凭证、网络和实例配置"}) from None


@router.post("")
def create_connection(payload: ConnectionCreate, session: Session = Depends(get_session)):
    if not payload.public_key.get_secret_value().strip() or not payload.private_key.get_secret_value().strip():
        raise HTTPException(422, detail="公私钥不能为空")
    connection_id = uuid4().hex
    credential_id = "compshare-" + uuid4().hex
    try:
        credential_store.store_secret(credential_id, json.dumps({
            "public_key": payload.public_key.get_secret_value(),
            "private_key": payload.private_key.get_secret_value(),
        }))
    except (OSError, RuntimeError):
        raise HTTPException(503, detail={"code": "COMPUTE_CREDENTIAL_STORE_FAILED", "error": "安全凭证存储不可用"}) from None
    row = ComputeConnection(id=connection_id, credential_id=credential_id,
                            **payload.model_dump(exclude={"public_key", "private_key"}))
    try:
        session.add(row)
        session.commit()
        session.refresh(row)
    except Exception:
        session.rollback()
        credential_store.delete_secret(credential_id)
        raise
    return {"success": True, "data": _public(row)}


@router.get("")
def list_connections(session: Session = Depends(get_session)):
    return {"success": True, "data": [_public(row) for row in session.exec(select(ComputeConnection)).all()]}


@router.get("/{connection_id}/instances")
def list_instances(connection_id: str, offset: int = Query(0, ge=0),
                   limit: int = Query(20, ge=1, le=100), session: Session = Depends(get_session)):
    page = _query(_connection(session, connection_id), offset=offset, limit=limit)
    return {"success": True, "data": page.model_dump()}


@router.put("/{connection_id}/instance")
def bind_instance(connection_id: str, payload: InstanceBinding, session: Session = Depends(get_session)):
    row = _connection(session, connection_id)
    page = _query(row, instance_id=payload.instance_id)
    if not any(item.instance_id == payload.instance_id for item in page.instances):
        raise HTTPException(404, detail="指定实例不存在")
    row.instance_id = payload.instance_id
    row.config_version += 1
    session.add(row)
    session.commit()
    session.refresh(row)
    return {"success": True, "data": _public(row)}


@router.post("/{connection_id}/check")
def check_connection(connection_id: str, session: Session = Depends(get_session)):
    row = _connection(session, connection_id)
    if not row.instance_id:
        raise HTTPException(409, detail="请先绑定实例")
    page = _query(row, instance_id=row.instance_id)
    instance = next((item for item in page.instances if item.instance_id == row.instance_id), None)
    if instance is None:
        raise HTTPException(404, detail="绑定实例已不可用")
    return {"success": True, "data": {"instance": instance.model_dump(), "worker_ready": False,
                                      "management_mode": "manual"}}


def _instance(row, instance_id):
    page = _query(row, instance_id=instance_id)
    instance = next((item for item in page.instances if item.instance_id == instance_id), None)
    if instance is None:
        raise HTTPException(404, detail={"code": "COMPUTE_INSTANCE_NOT_FOUND", "error": "指定实例不可用"})
    return instance


def _power_connection(connection_id, payload, session, *, start, deadline_at=None):
    row = _connection(session, connection_id)
    instance = _instance(row, payload.instance_id)
    if deadline_at is not None:
        if time.time() >= deadline_at:
            return "missed", MISSED_RESULT
        if instance.state == ("Running" if start else "Stopped"):
            return "skipped", "实例已处于目标状态"
    if instance.state != ("Stopped" if start else "Running") or (not start and instance.is_spot):
        raise HTTPException(409, detail={"code": "COMPUTE_STATE_CONFLICT", "error": "当前状态不允许此操作，抢占式实例不支持主动关机"})
    try:
        client = _client(row)
        if not start:
            try:
                port = cloud_gpu.reserve_shutdown(session, instance.instance_id)
            except cloud_gpu.InstanceBusy as exc:
                if deadline_at is not None:
                    return "deferred", str(exc)
                raise HTTPException(409, detail={"code": "COMPUTE_INSTANCE_BUSY", "error": str(exc)}) from exc
            if deadline_at is not None and time.time() >= deadline_at:
                if port is not None:
                    cloud_gpu.set_power_state(session, port, "")
                return "missed", MISSED_RESULT
        operation = client.start_instance if start else client.stop_instance
        operation(region=instance.region or row.region, zone=instance.zone or row.zone,
                  project_id=row.project_id, instance_id=instance.instance_id)
    except ComputeError as exc:
        raise HTTPException(502, detail={"code": exc.code,
            "error": "启停请求未确认成功，请先检查实例状态，不要直接重复提交"}) from None
    if start and (binding := cloud_gpu.instance_binding(session, instance.instance_id)) is not None:
        cloud_gpu.set_power_state(session, binding.visual_port, "")
    if deadline_at is not None:
        return "accepted", "平台已受理，请查看实例状态"
    return {"success": True, "data": {"instance_id": instance.instance_id,
            "accepted": True, "expected_state": "Starting" if start else "Stopping"}}


@router.post("/{connection_id}/start")
def start_instance(connection_id: str, payload: InstanceBinding, session: Session = Depends(get_session)):
    return _power_connection(connection_id, payload, session, start=True)


@router.post("/{connection_id}/stop")
def stop_instance(connection_id: str, payload: InstanceBinding, session: Session = Depends(get_session)):
    return _power_connection(connection_id, payload, session, start=False)


@router.get("/{connection_id}/power-schedules")
def list_power_schedules(connection_id: str, instance_id: str = Query(min_length=1, max_length=100),
                         session: Session = Depends(get_session)):
    _connection(session, connection_id)
    schedule = ComputePowerSchedule
    instance_schedules = select(schedule).where(
        schedule.connection_id == connection_id, schedule.instance_id == instance_id,
    )
    is_active = schedule.status.in_(("pending", "running"))
    active = session.exec(instance_schedules.where(is_active).order_by(schedule.scheduled_at, schedule.id)).all()
    history = session.exec(instance_schedules.where(~is_active).order_by(
        schedule.finished_at.desc(), schedule.id,
    ).limit(50)).all()
    return {"success": True, "data": [*active, *history]}


@router.post("/{connection_id}/power-schedules", status_code=201)
def create_power_schedules(connection_id: str, payload: PowerScheduleCreate,
                           session: Session = Depends(get_session)):
    times = {action: int(moment.timestamp()) for action, moment in
             (("start", payload.start_at), ("stop", payload.stop_at)) if moment is not None}
    if not times:
        raise HTTPException(422, detail="请至少指定一个开机或关机时间")
    if "start" in times and "stop" in times and times["start"] >= times["stop"]:
        raise HTTPException(422, detail="关机时间必须晚于开机时间")
    if min(times.values()) <= time.time():
        raise HTTPException(422, detail="计划时间必须晚于当前时间")
    instance = _instance(_connection(session, connection_id), payload.instance_id)
    if instance.is_spot and "stop" in times:
        raise HTTPException(409, detail="抢占式实例不支持定时关机")
    if min(times.values()) <= time.time():
        raise HTTPException(422, detail="所选时间已到，请重新设置")
    for action, scheduled_at in times.items():
        deadline = scheduled_at + GRACE_SECONDS
        if action == "start" and "stop" in times:
            deadline = min(deadline, times["stop"])
        session.add(ComputePowerSchedule(id=uuid4().hex, connection_id=connection_id,
                    instance_id=payload.instance_id, action=action, scheduled_at=scheduled_at, deadline_at=deadline))
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        if "compute_power_schedule_time_conflict" not in str(exc.orig):
            raise
        raise HTTPException(409, detail="该实例在这个时间已有启停计划，请选择其他时间") from None
    return {"success": True, "data": None}


@router.delete("/{connection_id}/power-schedules/{schedule_id}")
def cancel_power_schedule(connection_id: str, schedule_id: str, session: Session = Depends(get_session)):
    schedule = ComputePowerSchedule
    changed = session.exec(update(schedule).where(
        schedule.id == schedule_id, schedule.connection_id == connection_id, schedule.status == "pending",
    ).values(status="cancelled", finished_at=int(time.time()), result="已手动取消")).rowcount
    session.commit()
    if not changed:
        raise HTTPException(409, detail="计划已开始执行、已结束或不存在")
    return {"success": True, "data": None}


def execute_schedule(session: Session, row: ComputePowerSchedule) -> tuple[str, str]:
    try:
        return _power_connection(row.connection_id, InstanceBinding(instance_id=row.instance_id), session,
                                 start=row.action == "start", deadline_at=row.deadline_at)
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, dict) else {"error": str(exc.detail)}
        status = "unknown" if detail.get("code") == "COMPUTE_OPERATION_UNKNOWN" else "failed"
        return status, detail["error"]
