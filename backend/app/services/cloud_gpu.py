"""Persist admission and service handoffs for one physical GPU per instance."""

import logging
import time
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from uuid import uuid4

import httpx
from sqlmodel import Session, select

from app.database import begin_immediate
from app.integrations import comfyui, ssh_tunnel
from app.models.cloud_gpu import CloudGPUInstance, GPUDispatch
from app.models.cloud_tts import CloudTTSTest
from app.models.cloud_voice_batch import CloudVoiceBatch
from app.models.shot_image import ShotImageJob, ShotMediaBatch
from app.models.voice_generation import VoiceGenerationTask
from app.services.cloud_gpu_policy import Candidate, Group, Snapshot, decide

VISUAL_REMOTE = ("submitting", "remote", "waiting_remote", "submission_unknown")
NARRATION_REMOTE = ("submitting", "remote", "submission_unknown")
RETRY_SECONDS = 5
IDLE_VRAM_MIB = 2048

logger = logging.getLogger(__name__)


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


def power_blocked(port):
    return select(CloudGPUInstance.visual_port).where(
        CloudGPUInstance.visual_port == port, CloudGPUInstance.power_state != "",
    ).exists()


def phase_allowed(session: Session, phase: str, *, permit: GPUDispatch | None = None) -> bool:
    """Global production order. Recheck under BEGIN IMMEDIATE before claiming work."""
    job = ShotImageJob
    # Pausing a parent does not withdraw an already accepted prompt.
    if _has(session, job, job.status.in_(VISUAL_REMOTE), job.media_kind != phase):
        return False
    now = datetime.now(UTC)
    requested = Group[phase.upper()]
    # Workers own ordering within a phase. Collapse each higher priority queue
    # to one representative; the final transaction rechecks the actual task.
    candidates = [Candidate(phase, requested, 0, now)]
    voice, remote = VoiceGenerationTask, CloudVoiceBatch
    if requested != Group.NARRATION:
        from app.services.narration.cloud_voice import _queue_heads
        unavailable = select(remote.id).where(
            remote.task_id == voice.id,
            (remote.status == "downloading") |
            ((remote.status == "queued") & ~remote.preparing & (remote.next_check > now.timestamp())),
        ).exists()
        if (_has(session, voice, voice.id.in_(_queue_heads(session, exclude_stopped=True)), ~unavailable,
                 voice.status.in_(("queued", "running")) |
                 ((voice.status == "completed") & (voice.subtitle_status == "cloud_queued")))
                or _has(session, remote, remote.status.in_(NARRATION_REMOTE))
                or _has(session, CloudTTSTest, CloudTTSTest.status.in_(NARRATION_REMOTE) |
                        ((CloudTTSTest.status == "queued") & ~power_blocked(CloudTTSTest.connection_port)
                         & (CloudTTSTest.preparing | (CloudTTSTest.next_check <= now.timestamp()))))):
            candidates.append(Candidate("narration", Group.NARRATION, 0, now))
    if requested != Group.NARRATION:
        from app.services.shot_image_queue import active_visual_batch, ready_visual_ids

        active = active_visual_batch(session)
        if active is not None:
            active_phase = "video" if active.status == "videos" else "image"
            if phase != active_phase:
                return False
        elif requested == Group.VIDEO and ready_visual_ids(session, now.timestamp(), "image"):
            candidates.append(Candidate("image", Group.IMAGE, 0, now))
    # The final claim also needs an idle slot and a valid, matching group permit.
    snapshot = Snapshot(now, tuple(candidates))
    if permit is not None:
        snapshot = Snapshot(
            now, tuple(candidates), current=Group[permit.phase.upper()],
            in_flight=int(occupied(session)),
            blocked_by="handoff" if permit.claim or permit.error or permit.pressure else None,
        )
    decision = decide(snapshot)
    return decision.can_submit and decision.target == requested


def occupied(session):
    return (_has(session, ShotImageJob, ShotImageJob.status.in_(VISUAL_REMOTE))
            or _has(session, CloudTTSTest, CloudTTSTest.status.in_(NARRATION_REMOTE))
            or _has(session, CloudVoiceBatch, CloudVoiceBatch.status.in_(NARRATION_REMOTE)))


def _phase(session, role, batch_id, phase):
    if phase:
        return phase
    if role == "narration":
        return "narration"
    batch = session.get(ShotMediaBatch, batch_id) if batch_id else None
    return "video" if batch and batch.status == "videos" else "image"


def can_submit_locked(session: Session, port: int, role: str, batch_id: str | None = None,
                      *, phase=None, forward=0) -> bool:
    """Consume the prepared generation in the transaction that claims the workflow."""
    phase = _phase(session, role, batch_id, phase)
    gate = session.get(GPUDispatch, 1, populate_existing=True)
    if (not gate
            or session.info.get("gpu_deadline", 0) <= time.monotonic()
            or (gate.port, gate.phase, gate.forward) != (port, phase, forward)
            or session.info.get("gpu_generation") != gate.generation
            or not phase_allowed(session, phase, permit=gate)):
        return False
    if role == "visual" and batch_id is not None:
        parent = session.get(ShotMediaBatch, batch_id, populate_existing=True)
        if not parent or parent.paused or parent.port != port or parent.status != phase + "s":
            return False
    instance = session.get(CloudGPUInstance, port, populate_existing=True)
    if instance is None:
        gate.generation += 1
        return True
    if instance.owner != role or instance.transition or instance.power_state:
        return False
    gate.generation += 1
    instance.message = ""
    instance.first_dispatch = False
    if role == "visual":
        instance.visual_batch_id = batch_id or ""
        instance.visual_phase = phase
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


def verify_submission_queue(session, port, role, http):
    from app.services import shot_image_queue
    from app.services.narration import cloud_tts

    instance = session.get(CloudGPUInstance, port, populate_existing=True)
    try:
        if instance:
            other = (cloud_tts.open_connection(session, port, instance.narration_local_port)
                     if role == "visual" else shot_image_queue.open_connection(session, port))
            with other as peer:
                require_empty_queue(peer)
        require_empty_queue(http)
    except (httpx.HTTPError, ValueError, comfyui.ComfyError, ssh_tunnel.TunnelError, OSError) as exc:
        raise InstanceBusy("云端队列状态未知，等待重试。") from exc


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


RESIDENT_PATH = "/tubeaifolw/narration/resident"


def release_resident(client):
    """Only a missing route denotes a legacy service. Fail closed on ambiguous replies."""
    response = client.get(RESIDENT_PATH)
    if response.status_code == 404:
        return
    response.raise_for_status()
    state = response.json()
    if not isinstance(state, dict) or state.get("protocol") != 1 or state.get("busy") is not False:
        raise InstanceBusy("无法确认常驻配音进程空闲，等待重试。")
    if state.get("loaded") is False and state.get("error") in (None, "", "incompatible_runner"):
        return
    client.post(RESIDENT_PATH + "/release", timeout=20).raise_for_status()
    check = client.get(RESIDENT_PATH)
    check.raise_for_status()
    state = check.json()
    if (not isinstance(state, dict) or state.get("protocol") != 1 or state.get("busy") is not False
            or state.get("loaded") is not False or state.get("error")):
        raise InstanceBusy("常驻配音进程尚未确认退出，等待重试。")


def ensure_narration(http, instance, *, recover=True, manual=False):
    _cuda_device(comfyui.health(http["visual"]))
    try:
        _cuda_device(comfyui.health(http["narration"]))
    except httpx.TransportError:
        if not recover:
            raise
        require_empty_queue(http["visual"])
        try:
            message = ssh_tunnel.tunnels.start_narration(
                instance.narration_local_port, instance.gpu_uuid, instance.narration_remote_port, manual=manual,
            )
        except ssh_tunnel.TunnelError as exc:
            raise InstanceBusy(str(exc)) from exc
        raise InstanceBusy(message) from None
    _gpu_memory(http["narration"], instance.gpu_uuid)


def _handoff(session: Session, instance: CloudGPUInstance) -> None:
    with services(session, instance) as http:
        ensure_narration(http, instance, recover=session.info.get("recover_narration_port") == instance.visual_port)
        for client in http.values():
            _require_empty_queue(client)
        for client in http.values():
            release_resident(client)
        for client in http.values():
            client.post("/free", json={"unload_models": True, "free_memory": True}).raise_for_status()

        for _ in range(5):
            if _gpu_memory(http["narration"], instance.gpu_uuid) <= IDLE_VRAM_MIB:
                for client in http.values():
                    _require_empty_queue(client)
                return
            time.sleep(1)
    raise InstanceBusy("云端显存尚未释放，等待后重试。")


def _release_legacy(session, port, forward):
    from app.services import shot_image_queue
    from app.services.narration import cloud_tts

    connection = (cloud_tts.open_connection(session, port, forward) if forward
                  else shot_image_queue.open_connection(session, port))
    with connection as http:
        require_empty_queue(http)
        release_resident(http)
        http.post("/free", json={"unload_models": True, "free_memory": True}).raise_for_status()
        require_empty_queue(http)


def _release_previous(session, previous):
    if not previous.power_state:
        _handoff(session, previous)
        return
    # A stop request alone is not proof that the GPU is off.
    from app.models.compute import ComputeConnection
    from app.services.compute_service import get_instance
    from app.shared.errors import AppError

    connection = session.get(ComputeConnection, previous.compute_connection_id)
    try:
        if connection and get_instance(connection, previous.instance_id).state == "Stopped":
            return
    except AppError:
        pass
    raise InstanceBusy("旧实例尚未确认关机，请检查平台状态，若已运行请恢复调度。")


def _check_narration_peer(session, row):
    from app.services.narration import cloud_tts

    with cloud_tts.open_connection(session, row.visual_port, row.narration_local_port) as peer:
        _cuda_device(comfyui.health(peer))
        _gpu_memory(peer, row.gpu_uuid)


def prepare_dispatch(session: Session, port: int, role: str, batch_id: str | None = None,
                     *, phase=None, forward=0, cleanup_generation=None) -> bool:
    from app.services.comfy_memory import (
        MEMORY_PRESSURE_RATIO,
        MEMORY_RECOVERY_PERCENT,
        MEMORY_RECOVERY_RATIO,
        container_memory,
    )

    session.info.pop("gpu_generation", None)
    session.info["gpu_deadline"] = time.monotonic() + 180
    phase = _phase(session, role, batch_id, phase)
    memory = container_memory(port)
    lock_database(session)
    gate = session.get(GPUDispatch, 1, populate_existing=True)
    if gate is None:
        gate = GPUDispatch()
        session.add(gate)
    row = session.get(CloudGPUInstance, port, populate_existing=True)
    now = time.time()
    if (gate.expires > now or gate.retry_at > now or (row and row.retry_at > now)
            or occupied(session) or (row and ((row.power_state and cleanup_generation is None) or row.lease_until > now))
            or (cleanup_generation is None and not phase_allowed(session, phase))):
        session.rollback()
        return False
    old = (gate.port, gate.phase, gate.forward)
    target = (port, phase, forward)
    pressure = bool(memory and memory[1] > 0 and memory[0] >= memory[1] * MEMORY_PRESSURE_RATIO)
    if cleanup_generation is not None and (old != target or gate.generation != cleanup_generation):
        session.rollback()
        return False
    if (cleanup_generation is None and old == target and not gate.claim and not gate.error and not pressure
            and not gate.pressure
            and (not row or (row.owner == role and not row.transition))):
        generation = gate.generation
        session.rollback()
        if row:
            try:
                _check_narration_peer(session, row)
            except (httpx.HTTPError, comfyui.ComfyError, ssh_tunnel.TunnelError, ValueError, OSError):
                lock_database(session)
                gate = session.get(GPUDispatch, 1, populate_existing=True)
                if gate and gate.generation == generation and not gate.claim:
                    gate.error = "云配音服务未就绪，正在重新检查。"
                    session.commit()
                else:
                    session.rollback()
                return False
        session.info["gpu_generation"] = generation
        return True
    if pressure and memory:
        logger.warning(
            "Cloud GPU container memory pressure before dispatch: port=%s phase=%s used=%.1fMiB limit=%.1fMiB ratio=%.1f%% threshold=%.0f%%",
            port,
            phase,
            memory[0] / (1024 * 1024),
            memory[1] / (1024 * 1024),
            memory[0] * 100 / memory[1],
            MEMORY_PRESSURE_RATIO * 100,
        )
    claim = uuid4().hex
    # Remember the first endpoint even if the process dies before publishing a permit.
    if not old[0]:
        gate.port, gate.phase, gate.forward = target
    gate.claim, gate.expires = claim, now + 180
    gate.generation += 1
    gate.pressure = gate.pressure or pressure
    if row:
        row.transition, row.lease_until = claim, gate.expires
        row.message = "正在核对队列和显存"
    session.commit()
    error = ""
    try:
        if old[0] and old[0] != port:
            previous = session.get(CloudGPUInstance, old[0])
            if previous:
                _release_previous(session, previous)
            else:
                _release_legacy(session, old[0], old[2])
        if row:
            if cleanup_generation is None:
                session.info["recover_narration_port"] = port
            try:
                _release_previous(session, row)
            finally:
                session.info.pop("recover_narration_port", None)
        elif old[0] == port or pressure:
            _release_legacy(session, port, old[2] if old[0] == port else forward)
        stopped = row and row.power_state and cleanup_generation is not None
        memory = None if stopped else container_memory(port)
        high = memory and memory[1] > 0 and memory[0] >= memory[1] * MEMORY_PRESSURE_RATIO
        if high or (not stopped and gate.pressure and (not memory or memory[1] <= 0 or memory[0] >= memory[1] * MEMORY_RECOVERY_RATIO)):
            raise InstanceBusy(f"容器内存未确认降至 {MEMORY_RECOVERY_PERCENT}% 以下，暂停提交。")
    except (httpx.HTTPError, comfyui.ComfyError, ssh_tunnel.TunnelError, InstanceBusy, ValueError, OSError) as exc:
        error = str(exc) if isinstance(exc, InstanceBusy) else "无法验证云端释放状态，等待重试。"

    lock_database(session)
    gate = session.get(GPUDispatch, 1, populate_existing=True)
    current = session.get(CloudGPUInstance, port, populate_existing=True)
    if (not gate or gate.claim != claim or gate.expires <= time.time() or occupied(session)
            or bool(current) != bool(row) or (current and current.transition != claim)
            or (current and current.power_state and cleanup_generation is None)):
        session.rollback()
        return False
    gate.claim, gate.expires = "", 0
    gate.retry_at = time.time() + RETRY_SECONDS if error else 0
    gate.error = error
    if memory and memory[1] > 0 and memory[0] >= memory[1] * MEMORY_PRESSURE_RATIO:
        gate.pressure = True
    selected = cleanup_generation is None and not error and phase_allowed(session, phase)
    if not error:
        gate.port, gate.phase, gate.forward = target if selected else (0, "", 0)
        gate.pressure = False
        if selected:
            session.info["gpu_generation"] = gate.generation
    if current:
        current.transition, current.lease_until = "", 0
        current.retry_at = gate.retry_at
        current.message = error or "已切换，等待首个任务提交"
        if not error:
            current.owner = role if selected else ""
            current.first_dispatch = selected
            if not selected:
                current.message = "实例已关机，等待重新开机。" if current.power_state else ""
            current.visual_batch_id = current.visual_phase = ""
    session.commit()
    if not error and (row or old[0] or pressure):
        from app.services.comfy_memory import last_request
        from app.shared.time import utc_now_iso
        last_request[old[0] or port] = utc_now_iso()
    return selected or (cleanup_generation is not None and not error)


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
    gate = session.get(GPUDispatch, 1)
    if (gate and gate.expires > time.time()) or row.power_state or row.lease_until > time.time() or any(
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
        gate = session.get(GPUDispatch, 1, populate_existing=True)
        if gate and gate.port == port and not gate.claim:
            gate.generation += 1
        row.power_state = state
        row.power_requested_at = time.time() if state else 0
        row.owner = row.transition = row.visual_batch_id = row.visual_phase = ""
        row.first_dispatch = False
        row.lease_until = row.retry_at = 0
        row.message = "已暂停 GPU 提交，等待实例重新开机。" if state else ""
    session.commit()
