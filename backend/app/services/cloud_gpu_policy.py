"""Pure single-GPU policy. A decision never reserves a workflow slot."""

from dataclasses import dataclass
from datetime import datetime
from enum import IntEnum


class Group(IntEnum):
    NARRATION = 1
    IMAGE = 2
    VIDEO = 3


@dataclass(frozen=True)
class Candidate:
    """One pending inference unit. Preserve parent order across stages and yields.

    The caller checks inputs (including reuse files and archived images), and
    exposes only the next eligible step within each parent. Exclude downloads,
    local work, terminal jobs and accepted prompts from the candidate list.
    """

    id: str
    group: Group
    position: int
    created_at: datetime
    dependencies_ready: bool = True
    paused: bool = False
    retry_at: datetime | None = None
    yielded: bool = False


@dataclass(frozen=True)
class Snapshot:
    now: datetime
    candidates: tuple[Candidate, ...]
    # Cleared for first dispatch or verified release. This is permission state,
    # not evidence that weights have been loaded.
    current: Group | None = None
    # Count unique remote workflows, including submissions in progress.
    in_flight: int = 0
    unresolved: bool = False
    # Power, lease, external queue, memory or release verification barrier.
    blocked_by: str | None = None


@dataclass(frozen=True)
class Decision:
    target: Group | None
    can_submit: bool
    reason: str
    candidate_id: str | None


def _order(job: Candidate):
    return job.group, job.position, job.created_at, job.id


def decide(snapshot: Snapshot) -> Decision:
    ready = (
        job
        for job in snapshot.candidates
        if not job.paused
        and job.dependencies_ready
        and (job.retry_at is None or job.retry_at <= snapshot.now)
    )
    job = min(ready, key=_order, default=None)
    target = job.group if job else None

    def deny(reason: str) -> Decision:
        return Decision(target, False, reason, job.id if job else None)

    if snapshot.unresolved:
        return deny("reconcile")
    if snapshot.blocked_by:
        return deny(snapshot.blocked_by)
    if snapshot.in_flight:
        return deny("capacity" if target and target == snapshot.current else "drain")
    if job is None:
        return deny("idle")
    if snapshot.current is not None and snapshot.current != target:
        return deny("handoff")
    return Decision(target, True, "start" if snapshot.current is None else "reuse", job.id)
