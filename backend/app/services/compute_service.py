"""Domain service for cloud compute connections and power control."""

from __future__ import annotations

import json
import time

from sqlmodel import Session

from app.infrastructure import credential_store
from app.models.compute import ComputeConnection, ComputePowerSchedule
from app.providers.bootstrap import bootstrap_providers
from app.providers.compute import ComputeError, ComputeProvider, ComputeProviderRuntime
from app.providers.registry import provider_registry
from app.services import cloud_gpu
from app.services.compute_power_scheduler import MISSED_RESULT
from app.shared.errors import AppError


def get_connection(session: Session, connection_id: str) -> ComputeConnection:
    row = session.get(ComputeConnection, connection_id)
    if row is None:
        raise AppError("COMPUTE_CONNECTION_NOT_FOUND", "连接不存在", status_code=404)
    return row


def public_connection(row: ComputeConnection) -> dict:
    return {**row.model_dump(exclude={"credential_id"}), "management_mode": "manual"}


def build_client(row: ComputeConnection) -> ComputeProvider:
    try:
        provider_id = row.provider or "compute.compshare"
        if not provider_registry.is_executable(provider_id):
            bootstrap_providers()
        runtime = provider_registry.runtime(provider_id, ComputeProviderRuntime)
        value = json.loads(credential_store.load_secret(row.credential_id))
        return runtime.create_client(value)
    except (ValueError, KeyError, TypeError):
        raise ComputeError("COMPUTE_AUTH_FAILED") from None


def query_instances(row: ComputeConnection, **kwargs):
    try:
        return build_client(row).list_instances(
            region=row.region,
            zone=row.zone,
            project_id=row.project_id,
            **kwargs,
        )
    except ComputeError as exc:
        raise AppError(
            exc.code,
            "云 GPU 查询失败，请检查凭证、网络和实例配置",
            status_code=502,
        ) from None


def get_instance(row: ComputeConnection, instance_id: str):
    page = query_instances(row, instance_id=instance_id)
    instance = next((item for item in page.instances if item.instance_id == instance_id), None)
    if instance is None:
        raise AppError("COMPUTE_INSTANCE_NOT_FOUND", "指定实例不可用", status_code=404)
    return instance


def power_instance(
    connection_id: str,
    instance_id: str,
    session: Session,
    *,
    start: bool,
    deadline_at: int | None = None,
):
    row = get_connection(session, connection_id)
    instance = get_instance(row, instance_id)
    if deadline_at is not None:
        if time.time() >= deadline_at:
            return "missed", MISSED_RESULT
        if instance.state == ("Running" if start else "Stopped"):
            return "skipped", "实例已处于目标状态"
    if instance.state != ("Stopped" if start else "Running") or (not start and instance.is_spot):
        raise AppError(
            "COMPUTE_STATE_CONFLICT",
            "当前状态不允许此操作，抢占式实例不支持主动关机",
            status_code=409,
        )
    try:
        client = build_client(row)
        if not start:
            try:
                port = cloud_gpu.reserve_shutdown(session, instance.instance_id)
            except cloud_gpu.InstanceBusy as exc:
                if deadline_at is not None:
                    return "deferred", str(exc)
                raise AppError("COMPUTE_INSTANCE_BUSY", str(exc), status_code=409) from exc
            if deadline_at is not None and time.time() >= deadline_at:
                if port is not None:
                    cloud_gpu.set_power_state(session, port, "")
                return "missed", MISSED_RESULT
        operation = client.start_instance if start else client.stop_instance
        operation(
            region=instance.region or row.region,
            zone=instance.zone or row.zone,
            project_id=row.project_id,
            instance_id=instance.instance_id,
        )
    except ComputeError as exc:
        raise AppError(
            exc.code,
            "启停请求未确认成功，请先检查实例状态，不要直接重复提交",
            status_code=502,
        ) from None
    if start and (binding := cloud_gpu.instance_binding(session, instance.instance_id)) is not None:
        cloud_gpu.set_power_state(session, binding.visual_port, "")
    if deadline_at is not None:
        return "accepted", "平台已受理，请查看实例状态"
    return {
        "success": True,
        "data": {
            "instance_id": instance.instance_id,
            "accepted": True,
            "expected_state": "Starting" if start else "Stopping",
        },
    }


def execute_schedule(session: Session, row: ComputePowerSchedule) -> tuple[str, str]:
    try:
        return power_instance(
            row.connection_id,
            row.instance_id,
            session,
            start=row.action == "start",
            deadline_at=row.deadline_at,
        )
    except AppError as exc:
        status = "unknown" if exc.code == "COMPUTE_OPERATION_UNKNOWN" else "failed"
        return status, exc.message
