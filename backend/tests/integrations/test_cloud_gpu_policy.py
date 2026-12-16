from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from app.services.cloud_gpu_policy import Candidate, Decision, Group, Snapshot, decide

T, I, V = Group
NOW = datetime(2026, 12, 16, tzinfo=UTC)
LATER = NOW + timedelta(seconds=1)
VOICE = "T1 T2 T3"
IMAGES = "IA IB IC ID"
VIDEOS = "VA VB VC VD"


def unit(name):
    return Candidate(name, {"T": T, "I": I, "V": V}[name[0]], ord(name[1]), NOW)


@pytest.mark.parametrize("current", [None, T, I, V])
@pytest.mark.parametrize(
    "queue,target",
    [
        ("VA IA T1", T),
        ("VA IA", I),
        ("VA", V),
        ("", None),
    ],
)
def test_matrix(current, queue, target):
    result = decide(Snapshot(NOW, tuple(map(unit, queue.split())), current))
    assert result.target == target
    assert result.can_submit == (target is not None and current in (None, target))
    assert result.reason == (
        "idle"
        if not target
        else "start"
        if not current
        else "reuse"
        if current == target
        else "handoff"
    )


@pytest.mark.parametrize(
    "current,expected,count",
    [
        (None, f"{VOICE} {IMAGES} {VIDEOS}", 2),
        (T, f"T2 T3 {IMAGES} {VIDEOS}", 2),
        (I, f"{VOICE} IA41 IB IC ID {VIDEOS}", 3),
        (V, f"{VOICE} IB IC ID VA38 VB VC VD", 3),
        (V, "IB IC ID VA38 VB VC VD", 2),
    ],
)
def test_after_accepted_work_finishes(current, expected, count):
    pending = [replace(unit(name), yielded=name == "VA38") for name in reversed(expected.split())]
    if current:
        waiting = decide(Snapshot(NOW, tuple(pending), current, in_flight=1))
        assert not waiting.can_submit
        assert waiting.target == unit(expected.split()[0]).group
    switches = 0
    for name in expected.split():
        snapshot = Snapshot(NOW, tuple(pending), current)
        result = decide(snapshot)
        if result.reason == "handoff":
            assert not result.can_submit
            switches += 1
            result = decide(replace(snapshot, current=None))
        assert result.can_submit and result.candidate_id == name
        current = result.target
        pending = [job for job in pending if job.id != name]
    assert switches == count
    assert decide(Snapshot(NOW, (), current)).reason == "idle"


@pytest.mark.parametrize(
    "barrier,reason",
    [
        ({"unresolved": True}, "reconcile"),
        ({"in_flight": 1}, "drain"),
        ({"blocked_by": "verify_memory"}, "verify_memory"),
        ({"blocked_by": "external_queue"}, "external_queue"),
    ],
)
def test_reselect_during_release(barrier, reason):
    snapshot = Snapshot(NOW, (unit("IA"),), V, **barrier)
    assert decide(snapshot) == Decision(I, False, reason, "IA")
    jobs = snapshot.candidates + (unit("T1"),)
    assert decide(replace(snapshot, candidates=jobs)) == Decision(T, False, reason, "T1")
    assert decide(Snapshot(NOW, jobs)) == Decision(T, True, "start", "T1")


def test_paused_parent_does_not_hide_remote_work():
    snapshot = Snapshot(NOW, (replace(unit("VA"), paused=True, yielded=True),), V)
    assert decide(replace(snapshot, unresolved=True)).reason == "reconcile"
    assert decide(replace(snapshot, in_flight=1)).reason == "drain"
    assert decide(snapshot) == Decision(None, False, "idle", None)


@pytest.mark.parametrize("name", ["T1", "IA", "VA"])
def test_one_workflow_even_for_dual_image(name):
    job = unit(name)
    assert decide(Snapshot(NOW, (job,), job.group, 1)) == Decision(
        job.group, False, "capacity", name
    )


def test_alignment_retry_references_and_archives():
    alignment = replace(unit("T1-align"), dependencies_ready=False)
    retry = replace(unit("T2-test"), retry_at=LATER)
    shot = replace(unit("IA"), dependencies_ready=False)
    reference = unit("IB-reference")
    video = replace(unit("VA"), dependencies_ready=False)
    snapshot = Snapshot(NOW, (alignment, retry, shot, reference, video))
    assert decide(snapshot).candidate_id == reference.id
    assert decide(replace(snapshot, now=LATER)).candidate_id == retry.id
    assert (
        decide(Snapshot(LATER, (retry, replace(alignment, dependencies_ready=True)))).candidate_id
        == alignment.id
    )
    assert decide(Snapshot(NOW, (video,))).target is None


def test_original_position_then_time_then_id():
    a = replace(unit("VA"), yielded=True)
    jobs = (unit("VB"), replace(a, id="VA2"), replace(a, id="0", created_at=LATER), a)
    assert decide(Snapshot(NOW, jobs)).candidate_id == a.id
