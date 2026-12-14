"""Persist admission and service handoffs for one physical GPU per instance."""

import time
from contextlib import ExitStack, contextmanager
from uuid import uuid4

import httpx
from sqlmodel import Session, select

from app.database import begin_immediate
from app.integrations import comfyui, ssh_tunnel
from app.models.cloud_gpu import CloudGPUInstance
from app.models.cloud_tts import CloudTTSTest
from app.models.cloud_voice_batch import CloudVoiceBatch
from app.models.shot_image import ShotImageJob, ShotMediaBatch
from app.models.voice_generation import VoiceGenerationTask


VISUAL_REMOTE = ("submitting", "remote", "waiting_remote", "submission_unknown")
NARRATION_REMOTE = ("submitting", "remote", "submission_unknown")
RETRY_SECONDS = 5
IDLE_VRAM_MIB = 2048


class InstanceBusy(Exception):
    pass


def lock_database(session: Session) -> None:
    begin_immediate(session)


def _has(session, model, *criteria) -> bool:
    return session.exec(select(model.id).where(*criteria).limit(1)).first() is not None


def busy(session: Session, port: int, role: str, *, include_archive: bool = False) -> bool:
    if role == "visual":
        statuses = (*VISUAL_REMOTE, "downloading", "waiting_download") if include_archive else VISUAL_REMOTE
        return _has(session, ShotImageJob, ShotImageJob.port == port, ShotImageJob.status.in_(statuses))
    statuses = (*NARRATION_REMOTE, "downloading") if include_archive else NARRATION_REMOTE
    return (_has(session, CloudTTSTest, CloudTTSTest.connection_port == port, CloudTTSTest.status.in_(statuses))
            or _has(session, CloudVoiceBatch, CloudVoiceBatch.port == port, CloudVoiceBatch.status.in_(statuses)))


def _visual_stage(session: Session, instance: CloudGPUInstance) -> bool:
    batch = session.get(ShotMediaBatch, instance.visual_batch_id) if instance.visual_batch_id else None
    return bool(batch and batch.status == instance.visual_phase and not batch.paused)


def _opposite_waiting(session: Session, port: int, role: str) -> bool:
    if role == "visual":
        active_task = select(VoiceGenerationTask.id).where(
            VoiceGenerationTask.id == CloudVoiceBatch.task_id,
            VoiceGenerationTask.status.in_(("queued", "running")) | (
                (VoiceGenerationTask.status == "completed") & (VoiceGenerationTask.subtitle_status == "cloud_queued")
            ),
        ).exists()
        return (_has(session, CloudTTSTest, CloudTTSTest.connection_port == port, CloudTTSTest.status == "queued")
                or _has(session, CloudVoiceBatch, CloudVoiceBatch.port == port,
                        CloudVoiceBatch.status == "queued", active_task))
    batch_ready = select(ShotMediaBatch.id).where(
        ShotMediaBatch.id == ShotImageJob.batch_id,
        ShotMediaBatch.status.in_(("images", "videos")), ShotMediaBatch.paused.is_(False),
    ).exists()
    return _has(session, ShotImageJob, ShotImageJob.port == port, ShotImageJob.status == "pending",
                ShotImageJob.batch_id.is_(None) | batch_ready)


def can_submit_locked(session: Session, port: int, role: str, batch_id: str | None = None) -> bool:
    """Recheck in the same SQLite transaction that marks a prompt as submitting."""
    instance = session.get(CloudGPUInstance, port, populate_existing=True)
    if instance is None:
        return True
    if instance.owner != role or instance.transition or instance.power_state:
        return False
    opposite = "narration" if role == "visual" else "visual"
    if busy(session, port, opposite) or (role == "narration" and busy(session, port, role)):
        return False
    if _opposite_waiting(session, port, role) and not instance.first_dispatch:
        if role != "visual" or instance.visual_batch_id != batch_id or not _visual_stage(session, instance):
            return False
    instance.message = ""
    instance.first_dispatch = False
    if role == "visual":
        batch = session.get(ShotMediaBatch, batch_id) if batch_id else None
        instance.visual_batch_id = batch_id or ""
        instance.visual_phase = batch.status if batch else ""
    return True


@contextmanager
def services(session: Session, instance: CloudGPUInstance):
    from app.services import shot_image_queue
    from app.services.narration import cloud_tts

    with ExitStack() as stack:
        visual = stack.enter_context(shot_image_queue.open_connection(session, instance.visual_port))
        narration = stack.enter_context(cloud_tts.open_connection(
            session, instance.visual_port, instance.narration_local_port,
        ))
        yield {"visual": visual, "narration": narration}


def require_empty_queue(http: httpx.Client) -> None:
    response = http.get("/queue")
    response.raise_for_status()
    queue = response.json()
    if not isinstance(queue, dict) or any(not isinstance(queue.get(key), list)
                                         for key in ("queue_pending", "queue_running")):
        raise ValueError("ComfyUI 返回的队列状态无效。")
    if queue["queue_pending"] or queue["queue_running"]:
        raise InstanceBusy("云端还有排队或运行中的任务，等待队列排空。")


_require_empty_queue = require_empty_queue


def _cuda_device(stats: dict) -> dict:
    devices = [row for row in stats["devices"] if isinstance(row, dict) and row.get("type") == "cuda"]
    if len(devices) != 1:
        raise ValueError("每个服务必须报告一张 CUDA 显卡。")
    return devices[0]


def _gpu_memory(http: httpx.Client, gpu_uuid: str) -> int:
    response = http.get("/tubeaifolw/narration/gpu")
    response.raise_for_status()
    data = response.json()
    used = data.get("vram_used_mib") if isinstance(data, dict) else None
    if type(used) is not int or used < 0 or data.get("gpu_uuid") != gpu_uuid:
        raise ValueError("云配音未确认绑定的单卡 GPU UUID，请检查托管模式及实例配置。")
    return used


def capabilities(http: dict, gpu_uuid: str) -> dict:
    from app.services.narration import cloud_tts

    visual = _cuda_device(comfyui.health(http["visual"]))
    narration = cloud_tts.readiness(http["narration"])
    if not narration["cuda_visible"]:
        raise ValueError("云配音服务未报告 CUDA 设备。")
    return {"visual": str(visual.get("name", "")), "narration": narration,
            "vram_used_mib": _gpu_memory(http["narration"], gpu_uuid)}


def _handoff(session: Session, instance: CloudGPUInstance) -> None:
    with services(session, instance) as http:
        _cuda_device(comfyui.health(http["visual"]))
        _cuda_device(comfyui.health(http["narration"]))
        _gpu_memory(http["narration"], instance.gpu_uuid)
        for client in http.values():
            _require_empty_queue(client)
        for client in http.values():
            client.post("/free", json={"unload_models": True, "free_memory": True}).raise_for_status()

        for _ in range(5):
            if _gpu_memory(http["narration"], instance.gpu_uuid) <= IDLE_VRAM_MIB:
                for client in http.values():
                    _require_empty_queue(client)
                return
            time.sleep(1)
    raise InstanceBusy("云端显存尚未释放，等待后重试。")


def prepare_dispatch(session: Session, port: int, role: str, batch_id: str | None = None) -> bool:
    if session.get(CloudGPUInstance, port) is None:
        return True
    lock_database(session)
    row = session.get(CloudGPUInstance, port, populate_existing=True)
    if row is None:
        session.rollback()
        return True
    now = time.time()
    if row.transition and row.lease_until <= now:
        row.transition = ""
        row.lease_until = 0
        session.commit()
        return False
    if row.owner == role or row.power_state or row.lease_until > now or row.retry_at > now:
        allowed = can_submit_locked(session, port, role, batch_id)
        # Keep the final submission transaction as the sole writer of admission state.
        session.rollback()
        return allowed
    if (row.owner and ((row.first_dispatch and _opposite_waiting(session, port, role))
                       or busy(session, port, row.owner)
                       or (row.owner == "visual" and _visual_stage(session, row)))):
        session.rollback()
        return False

    claim = uuid4().hex
    row.transition = claim
    row.lease_until = now + 180
    row.message = "正在核对队列和显存"
    session.commit()
    error = ""
    try:
        _handoff(session, row)
    except (httpx.HTTPError, comfyui.ComfyError, ssh_tunnel.TunnelError, InstanceBusy, ValueError) as exc:
        error = "无法检测云端服务，等待重试。" if isinstance(exc, httpx.HTTPError) else str(exc)

    lock_database(session)
    row = session.get(CloudGPUInstance, port, populate_existing=True)
    if row is None or row.transition != claim:
        session.rollback()
        return False
    row.transition = ""
    row.lease_until = 0
    row.retry_at = time.time() + RETRY_SECONDS if error else 0
    row.message = error or "已切换，等待首个任务提交"
    if not error:
        row.owner = role
        row.first_dispatch = True
        row.visual_batch_id = row.visual_phase = ""
    session.commit()
    return not error


def instance_binding(session: Session, instance_id: str) -> CloudGPUInstance | None:
    return session.exec(select(CloudGPUInstance).where(CloudGPUInstance.instance_id == instance_id)).first()


def reserve_shutdown(session: Session, instance_id: str) -> int | None:
    if instance_binding(session, instance_id) is None:
        return None
    lock_database(session)
    row = instance_binding(session, instance_id)
    if row is None:
        session.rollback()
        return None
    port = row.visual_port
    if row.power_state or row.lease_until > time.time() or any(
        busy(session, port, role, include_archive=True) for role in ("visual", "narration")
    ):
        session.rollback()
        raise InstanceBusy("有云端任务或归档正在进行，暂缓关机。")
    row.power_state = "stopping"
    row.power_requested_at = time.time()
    session.commit()
    try:
        with services(session, row) as http:
            _gpu_memory(http["narration"], row.gpu_uuid)
            for client in http.values():
                _require_empty_queue(client)
    except (httpx.HTTPError, comfyui.ComfyError, ssh_tunnel.TunnelError, InstanceBusy, ValueError) as exc:
        set_power_state(session, port, "")
        raise InstanceBusy("远端仍有任务或队列状态无法确认，暂缓关机。") from exc
    return port


def set_power_state(session: Session, port: int, state: str) -> None:
    lock_database(session)
    row = session.get(CloudGPUInstance, port, populate_existing=True)
    if row is not None:
        row.power_state = state
        row.power_requested_at = time.time() if state else 0
        row.owner = row.transition = row.visual_batch_id = row.visual_phase = ""
        row.first_dispatch = False
        row.lease_until = row.retry_at = 0
        row.message = "已暂停 GPU 提交，等待实例重新开机。" if state else ""
    session.commit()
