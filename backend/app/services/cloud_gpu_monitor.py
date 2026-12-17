"""Read a local scheduling snapshot without polling devices or advancing jobs."""

import json
from collections import defaultdict
from datetime import UTC, datetime

from sqlmodel import Session, select

from app.models.cloud_gpu import CloudGPUInstance, GPUDispatch
from app.models.cloud_tts import CloudTTSTest
from app.models.cloud_voice_batch import CloudVoiceBatch
from app.models.shot_book import ShotBook
from app.models.shot_image import BATCH_RUNNING_STATUSES, ShotImageJob, ShotMediaBatch
from app.models.voice_generation import VoiceGenerationTask
from app.services.cloud_gpu import NARRATION_REMOTE, VISUAL_REMOTE
from app.services.cloud_gpu_policy import Candidate, Group, Snapshot, decide

REMOTE = (*VISUAL_REMOTE, "downloading", "waiting_download")
PHASES = {"narration": Group.NARRATION, "image": Group.IMAGE, "video": Group.VIDEO}


def _timestamp(value):
    try:
        return datetime.fromisoformat(value).timestamp()
    except (TypeError, ValueError):
        return 0


def _port(config):
    try:
        value = json.loads(config)["port"]
        return value if type(value) is int and 1024 <= value <= 65535 else None
    except (ValueError, KeyError, TypeError):
        return None


def _state(status, due, now):
    if status in (*REMOTE, "waiting_references"):
        return status
    return "retry" if due > now else "ready"


def _voices(session, now):
    from app.services.narration.cloud_voice import _queue_heads

    heads = _queue_heads(session)
    v, b, t = VoiceGenerationTask, CloudVoiceBatch, CloudTTSTest
    active = b.status.in_(("queued", *NARRATION_REMOTE, "downloading"))
    rows = session.exec(
        select(
            v.id,
            v.display_name,
            v.cloud_config_json,
            v.queue_sequence,
            v.created_at,
            v.status,
            b.port,
            b.kind,
            b.status.label("batch_status"),
            b.next_check,
            b.preparing,
        )
        .outerjoin(b, (v.id == b.task_id) & active)
        .where(
            (v.cloud_config_json != "")
            & (
                v.status.in_(("queued", "running", "paused"))
                | ((v.status == "completed") & (v.subtitle_status == "cloud_queued"))
            )
            | b.status.in_((*NARRATION_REMOTE, "downloading"))
        )
    )
    for row in rows:
        port = row.port or _port(row.cloud_config_json)
        alignment = row.kind == "alignment" or row.status == "completed"
        state = _state(row.batch_status, row.next_check or 0, now)
        if row.batch_status == "queued" and row.preparing and row.next_check > now:
            state = "uploading"
        if state in ("ready", "retry", "uploading") and not port:
            state = "configuration"
        elif state in ("ready", "uploading") and row.id not in heads:
            state = "waiting_turn"
        yield _item(
            row.id,
            row.display_name or "配音任务",
            "narration",
            port,
            state,
            _timestamp(row.created_at),
            row.queue_sequence,
            row.status == "paused",
            "补字幕" if alignment else "配音",
        )
    for test in session.exec(
        select(t.id, t.created_at, t.connection_port, t.status, t.next_check, t.preparing).where(
            t.status.in_(("queued", *NARRATION_REMOTE, "downloading")),
        )
    ):
        yield _item(
            test.id,
            "配音测试",
            "narration",
            test.connection_port,
            "uploading" if test.status == "queued" and test.preparing and test.next_check > now
            else _state(test.status, test.next_check, now),
            test.created_at,
            0,
            False,
            "测试",
        )


def _item(key, title, phase, port, state, created, order, paused, kind):
    return {
        "id": key,
        "title": title,
        "phase": phase,
        "port": port,
        "state": state,
        "paused": paused,
        "created_at": created,
        "sequence": order,
        "kind": kind,
        "position": None,
    }


def _visual(session, now):
    from app.services.shot_image_queue import batch_head, ready_visual_ids

    eligible = ready_visual_ids(session, now)
    j, b = ShotImageJob, ShotMediaBatch
    jobs = defaultdict(list)
    singles = set()
    for job in session.exec(
        select(
            j.id,
            j.batch_id,
            j.book_id,
            j.shot_id,
            j.asset_id,
            j.port,
            j.media_kind,
            j.created_at,
            j.status,
            j.next_check,
        )
        .where(j.status.in_((*REMOTE, "waiting_references", "pending", "queued")))
        .order_by(j.created_at, j.id)
    ):
        if job.batch_id:
            jobs[job.batch_id].append(job)
        else:
            singles.add(job.book_id)
            yield _item(
                job.id,
                job.asset_id or job.shot_id or "单镜",
                job.media_kind,
                job.port,
                _state(job.status, job.next_check, now),
                _timestamp(job.created_at),
                0,
                False,
                "参考图" if job.asset_id else "单镜",
            )
    batches = session.exec(
        select(
            b.id,
            b.book_id,
            b.items_json,
            b.status,
            b.paused,
            b.queue_sequence,
            b.created_at,
            b.port,
            ShotBook.project_title,
        )
        .outerjoin(ShotBook, ShotBook.id == b.book_id)
        .where(
            b.status.in_(("queued", *BATCH_RUNNING_STATUSES)) | b.id.in_(list(jobs)),
        )
    ).all()
    busy_books = singles | {row.book_id for row in batches if row.status in BATCH_RUNNING_STATUSES}
    for batch in batches:
        rows = jobs.pop(batch.id, [])
        active = [job for job in rows if job.status in VISUAL_REMOTE]
        if batch.status not in ("queued", "images", "videos") and not active:
            continue
        phase = (
            "video"
            if batch.status == "videos" or any(j.media_kind == "video" for j in rows)
            else "image"
        )
        if active:
            job = min(active, key=lambda j: j.status != "submission_unknown")
            phase, state = job.media_kind, job.status
        elif batch.status == "queued":
            state = "same_book" if batch.book_id in busy_books else "queued"
        else:
            first = batch_head(rows, json.loads(batch.items_json), phase)
            if any(job.status == "waiting_download" for job in rows):
                state = "waiting_download"
            elif first:
                state = _state(first.status, first.next_check, now)
                if state == "ready" and first.id not in eligible and not batch.paused:
                    state = "preparing"
            else:
                state = "downloading" if rows else "preparing"
        item = _item(
            batch.id,
            batch.project_title or "分镜批次",
            phase,
            batch.port,
            state,
            batch.created_at,
            batch.queue_sequence,
            batch.paused,
            "批次",
        )
        # One parent can have both an accepted prompt and a ready successor.
        # Keep it in the in-flight section without inventing a second batch.
        if active and not batch.paused:
            item["continues"] = any(
                job.id in eligible and job.media_kind == phase
                for job in rows
            )
        yield item


def snapshot(session: Session):
    from app.services.shot_image_queue import active_visual_batch

    now = datetime.now(UTC)
    stamp = now.timestamp()
    with session.no_autoflush:
        gate = session.get(GPUDispatch, 1)
        instances = {row.visual_port: row for row in session.exec(select(CloudGPUInstance))}
        items = [*_voices(session, stamp), *_visual(session, stamp)]
        active_batch = active_visual_batch(session)
    active_batch_id = active_batch.id if active_batch else None
    active_phase = ("video" if active_batch.status == "videos" else "image") if active_batch else None
    bound = instances.get(gate.port) if gate else None
    permit = (
        gate.phase
        if gate and gate.phase and not (gate.claim or gate.error or gate.pressure)
        else None
    )
    if bound and (
        bound.power_state
        or bound.transition
        or bound.owner != ("narration" if permit == "narration" else "visual")
    ):
        permit = None

    def _rank(item):
        if item["phase"] == "narration":
            return (0, 0, item["sequence"], item["created_at"], item["id"])
        is_single = item["kind"] in ("单镜", "参考图")
        if active_batch_id is not None:
            if is_single and item["phase"] == active_phase:
                tier = 1
            elif item["kind"] == "批次" and item["id"] == active_batch_id:
                tier = 2
            elif item["kind"] == "批次" and item["state"] != "queued":
                tier = 3
            elif is_single:
                tier = 4
            else:
                tier = 5
            return (1, tier, item["sequence"], item["created_at"], item["id"])
        return (
            1,
            PHASES[item["phase"]] if is_single else 4,
            item["sequence"],
            item["created_at"],
            item["id"],
        )

    items.sort(key=_rank)
    active = [x for x in items if x["state"] in VISUAL_REMOTE]
    for item in items:
        if item["state"] in VISUAL_REMOTE:
            continue
        instance = instances.get(item["port"])
        if item["paused"]:
            item["state"] = "paused"
        elif instance and instance.power_state and item["state"] in ("ready", "queued", "retry", "uploading", "preparing"):
            item["state"] = "power"
    ready = [x for x in items if x["state"] in ("ready", "uploading")]
    successors = [x for x in active if x.pop("continues", False)]

    def _allowed_now(item) -> bool:
        if item["phase"] == "narration":
            return True
        if active_batch_id is None:
            return True
        if item["kind"] == "批次":
            return item["id"] == active_batch_id
        return item["phase"] == active_phase

    eligible_now = [x for x in successors + ready if _allowed_now(x)]
    candidates = tuple(
        Candidate(x["id"], PHASES[x["phase"]], i, now) for i, x in enumerate(eligible_now)
    )
    target = decide(Snapshot(now, candidates)).target
    phase = target.name.lower() if target else None
    current = active[0]["phase"] if active else None
    for index, item in enumerate(ready, 1):
        item["position"] = index
        if (
            (target is not None and PHASES[item["phase"]] > target)
            or not _allowed_now(item)
            or (current and PHASES[current] < PHASES[item["phase"]] and item["phase"] != phase)
        ):
            item["state"] = "yielded"
    reason = None
    if any(x["state"] in ("submission_unknown", "waiting_remote") for x in active):
        reason = "远端提交或执行结果待核对，暂不重发"
    elif active:
        reason = "等待当前工作流结束后切组" if phase and phase != current else "已有工作流在途"
    elif gate and gate.claim:
        reason = (
            "正在核对队列并释放模型" if gate.expires > stamp else "交接租约已过期，等待重新核对"
        )
    elif gate and gate.error:
        reason = gate.error
    elif gate and gate.pressure:
        from app.services.comfy_memory import MEMORY_RECOVERY_PERCENT

        reason = f"内存保护中，等待确认容器内存低于 {MEMORY_RECOVERY_PERCENT}%"
    elif bound and bound.power_state:
        reason = "实例启停保护中，已暂停提交"
    elif bound and bound.transition:
        reason = "等待实例完成服务交接"
    elif items and not ready:
        reason = "暂无就绪任务，请查看各项状态"
    items.sort(key=lambda x: (x["state"] not in VISUAL_REMOTE, x["position"] is None))
    return {
        "current": current,
        "target": phase,
        "reason": reason,
        "permit": permit,
        "port": (gate.port or None) if gate else None,
        "retry_at": gate.retry_at if gate and gate.retry_at > stamp else None,
        "items": items,
    }
