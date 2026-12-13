import json
from contextlib import nullcontext

import httpx
import pytest

from app.services import comfy_memory as memory


@pytest.fixture
def remote(monkeypatch):
    queue = {"queue_running": [], "queue_pending": []}
    calls = []

    def respond(request):
        if request.url.path == "/queue":
            return httpx.Response(200, json=queue)
        if request.url.path == "/system_stats":
            return httpx.Response(200, json={"system": {"ram_total": 100, "ram_free": 40},
                                             "devices": [], "secret": "private"})
        calls.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200)

    monkeypatch.setattr(memory, "last_request", {})
    monkeypatch.setattr(memory, "container_memory", lambda port: None)
    with httpx.Client(base_url="http://test", transport=httpx.MockTransport(respond)) as client:
        yield memory.MemoryManager(lambda session, port: nullcontext(client)), client, queue, calls


def test_switch_and_finish(remote):
    manager, client, queue, calls = remote
    manager.submitted(1, "image")
    manager.before_submit(1, "image", client)
    assert not calls
    manager.before_submit(1, "video", client)
    manager.submitted(1, "video")
    manager.release(None, 1)
    assert calls == [("/free", {"unload_models": True, "free_memory": True})] * 2
    assert memory.last_request[1]


@pytest.mark.parametrize("field", ["queue_running", "queue_pending"])
def test_busy_defers_cleanup(remote, field):
    manager, client, queue, calls = remote
    queue[field].append([1])
    manager.release(None, 1)
    assert not calls
    queue[field].clear()
    manager.active[1].checked -= 16
    manager.tick(None)
    assert len(calls) == 1


def test_unknown_queue_never_frees(remote):
    manager, client, queue, calls = remote
    queue.clear()
    manager.release(None, 1)
    assert not calls


def test_idle(remote, monkeypatch):
    manager, client, queue, calls = remote
    now = 0
    monkeypatch.setattr(memory, "monotonic", lambda: now)
    manager.submitted(1, "video")
    for now in (15, 200, 299):
        manager.tick(None)
    assert not calls
    now = 315
    manager.tick(None)
    assert len(calls) == 1


def test_pressure_and_snapshot(remote, monkeypatch):
    manager, client, queue, calls = remote
    stats = memory.snapshot(client, 1)
    assert stats["used"] == 60 and not stats["container"] and "secret" not in stats
    monkeypatch.setattr(memory, "container_memory", lambda port: (80, 100))
    stats = memory.snapshot(client, 1)
    assert stats["container"] and stats["used"] == 80
    manager.submitted(1, "video")
    manager.active[1].checked -= 16
    manager.tick(None)
    assert len(calls) == 1
