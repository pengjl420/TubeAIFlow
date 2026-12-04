"""Run persisted one-time GPU power operations from the local engine."""

import logging
import threading
import time
from collections.abc import Callable

from sqlalchemy import update
from sqlalchemy.orm import aliased
from sqlmodel import Session, select

from app import database
from app.models.compute import ComputePowerSchedule


logger = logging.getLogger(__name__)
GRACE_SECONDS = 300
POLL_SECONDS = 5
INTERRUPTED_SECONDS = 300
MISSED_RESULT = "已超过执行期限，未发送启停请求"
ExecuteSchedule = Callable[[Session, ComputePowerSchedule], tuple[str, str]]


def run_due(stop: threading.Event, execute: ExecuteSchedule) -> None:
    schedule = ComputePowerSchedule
    running = aliased(schedule)
    instance_busy = select(running.id).where(
        running.connection_id == schedule.connection_id, running.instance_id == schedule.instance_id,
        running.status == "running",
    ).exists()
    now = int(time.time())
    with Session(database.engine) as session:
        session.exec(update(schedule).where(
            schedule.status == "pending", schedule.deadline_at <= now,
        ).values(status="missed", finished_at=now, result=MISSED_RESULT))
        session.exec(update(schedule).where(
            schedule.status == "running", schedule.started_at <= now - INTERRUPTED_SECONDS,
        ).values(status="unknown", finished_at=now, result="执行记录中断，请检查平台实例状态"))
        session.commit()
        due = session.exec(select(schedule.id).where(
            schedule.status == "pending", schedule.scheduled_at <= now,
        ).order_by(schedule.scheduled_at, schedule.id)).all()

    for schedule_id in due:
        if stop.is_set():
            return
        now = int(time.time())
        with Session(database.engine) as session:
            # Claim durably before contacting the platform. A competing worker or
            # cancellation can win the update, and an interrupted claim is never replayed.
            claimed = session.exec(update(schedule).where(
                schedule.id == schedule_id, schedule.status == "pending", schedule.deadline_at > now,
                ~instance_busy,
            ).values(status="running", started_at=now)).rowcount
            session.commit()
            if not claimed:
                continue
            row = session.get(schedule, schedule_id)
            if row is None:
                continue
            try:
                status, result = execute(session, row)
            except Exception:
                logger.exception("Scheduled GPU operation failed: %s", schedule_id)
                status, result = "unknown", "执行异常，请检查平台实例状态"
            session.rollback()
            completion = update(schedule).where(
                schedule.id == schedule_id, schedule.status == "running",
            )
            if status == "deferred":
                session.exec(completion.values(status="pending", started_at=None, result=result))
            else:
                session.exec(completion.values(status=status, finished_at=int(time.time()), result=result))
            session.commit()


def start_worker(execute: ExecuteSchedule) -> tuple[threading.Event, threading.Thread]:
    stop = threading.Event()

    def loop() -> None:
        while not stop.is_set():
            try:
                run_due(stop, execute)
            except Exception:
                logger.exception("GPU power scheduler iteration failed")
            stop.wait(POLL_SECONDS)

    worker = threading.Thread(target=loop, name="compute-power-scheduler", daemon=True)
    worker.start()
    return stop, worker
