import json
from contextlib import nullcontext

import httpx
import pytest
from sqlmodel import Session, SQLModel, create_engine

from app.models.cloud_gpu import GPUDispatch
from app.services import cloud_gpu, shot_image_queue
from app.services import comfy_memory as memory


@pytest.fixture
def remote(monkeypatch, tmp_path):
    queue = {"queue_running": [], "queue_pending": []}
    calls = []

    def respond(request):
        if request.url.path == "/queue":
            return httpx.Response(200, json=queue)
        if request.url.path == "/tubeaifolw/narration/resident":
            return httpx.Response(404)
        if request.url.path == "/system_stats":
            return httpx.Response(200, json={"system": {"ram_total": 100, "ram_free": 40},
                                             "devices": [], "secret": "private"})
        calls.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200)

    engine = create_engine(f"sqlite:///{tmp_path / 'memory.db'}")
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(memory, "last_request", {})
    monkeypatch.setattr(memory, "container_memory", lambda port: None)
    with httpx.Client(base_url="http://test", transport=httpx.MockTransport(respond)) as client, Session(engine) as session:
        monkeypatch.setattr(shot_image_queue, "open_connection", lambda *_: nullcontext(client))
        session.add(GPUDispatch(port=1, phase="image", generation=1))
        session.commit()
        yield session, client, queue, calls


def release(session, generation=1):
    return cloud_gpu.prepare_dispatch(session, 1, "visual", phase="image", cleanup_generation=generation)


def test_switch_and_finish(remote):
    session, _, _, calls = remote
    assert cloud_gpu.prepare_dispatch(session, 1, "visual", phase="image")
    assert not calls
    assert cloud_gpu.prepare_dispatch(session, 1, "visual", phase="video")
    assert not release(session)  # Old image timer cannot free the new video.
    assert len(calls) == 1
    assert cloud_gpu.prepare_dispatch(session, 1, "visual", phase="video", cleanup_generation=2)
    assert calls == [("/free", {"unload_models": True, "free_memory": True})] * 2
    assert memory.last_request[1]


@pytest.mark.parametrize("field", ["queue_running", "queue_pending"])
def test_busy_defers_cleanup(remote, field):
    session, _, queue, calls = remote
    queue[field].append([1])
    assert not release(session)
    assert not calls
    queue[field].clear()
    gate = session.get(GPUDispatch, 1)
    assert gate.error and gate.retry_at
    gate.retry_at = 0
    session.commit()
    memory.MemoryManager().tick(session)
    assert len(calls) == 1


def test_unknown_queue_never_frees(remote):
    session, _, queue, calls = remote
    queue.clear()
    assert not release(session)
    assert not calls


def test_idle(remote, monkeypatch):
    session, _, _, calls = remote
    manager = memory.MemoryManager()
    monkeypatch.setattr(memory, "monotonic", lambda: now)
    for now in (15, 200, 299):
        manager.tick(session)
    assert not calls
    now = 315
    manager.tick(session)
    assert len(calls) == 1


def test_pressure_and_snapshot(remote, monkeypatch):
    session, client, _, calls = remote
    stats = memory.snapshot(client, 1)
    assert stats["used"] == 60 and not stats["container"] and "secret" not in stats
    reading = (89, 100)
    monkeypatch.setattr(memory, "container_memory", lambda port: reading)
    assert cloud_gpu.prepare_dispatch(session, 1, "visual")
    assert not calls
    reading = (90, 100)
    stats = memory.snapshot(client, 1)
    assert stats["container"] and stats["used"] == 90
    memory.MemoryManager().tick(session)
    assert len(calls) == 1
    for reading in (None, (80, 100), (79, 100)):
        gate = session.get(GPUDispatch, 1)
        assert gate.pressure and gate.error
        gate.retry_at = 0
        session.commit()
        assert cloud_gpu.prepare_dispatch(session, 1, "visual") == (reading == (79, 100))


def test_parse_cgroup_memory_excludes_reclaimable_file_cache():
    from app.integrations.ssh_tunnel import _parse_cgroup_memory

    raw = b"\n".join([
        b"80000",
        b"100000",
        b"anon 35000",
        b"file 43000",
        b"active_file 30000",
        b"inactive_file 10000",
        b"shmem 3000",
        b"slab_reclaimable 1500",
        b"slab_unreclaimable 500",
    ])
    # 80000 - (30000 + 10000 + 1500) = 38500 (retains anon, shmem, unreclaimable slab)
    assert _parse_cgroup_memory(raw) == (38500, 100000)
    # Falls back to raw memory.current when memory.stat is unavailable
    assert _parse_cgroup_memory(b"80000\n100000\n") == (80000, 100000)
    # Unlimited cgroup ("max") returns None
    assert _parse_cgroup_memory(b"80000\nmax\n") is None
    # Clamps at 0 if non-atomic stat read exceeds current
    assert _parse_cgroup_memory(b"1000\n10000\ninactive_file 2000\n") == (0, 10000)


def test_idle_recovers_expired_claim_only(remote):
    session, _, _, calls = remote
    gate = session.get(GPUDispatch, 1)
    gate.claim, gate.expires = "old", 9999999999
    session.commit()
    memory.MemoryManager().tick(session)
    assert not calls
    gate.expires = 1
    session.commit()
    memory.MemoryManager().tick(session)
    assert len(calls) == 1 and not gate.claim and not gate.port
