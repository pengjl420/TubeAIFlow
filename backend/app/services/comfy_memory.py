"""Best-effort cleanup on the single visual dispatch thread."""
import logging
from dataclasses import dataclass
from time import monotonic

from app.integrations import comfyui, ssh_tunnel

logger = logging.getLogger(__name__)
last_request = {}


def container_memory(port):
    try:
        return ssh_tunnel.tunnels.container_memory(port)
    except Exception:
        # Forward-only SSH accounts and hosts without cgroup v2 are supported.
        return None


def counts(http):
    response = http.get("/queue", timeout=3)
    response.raise_for_status()
    data = response.json()
    running, pending = data["queue_running"], data["queue_pending"]
    if not isinstance(running, list) or not isinstance(pending, list):
        raise ValueError("Invalid queue")
    return len(running), len(pending)


def snapshot(http, port):
    info = comfyui.health(http)
    running, pending = counts(http)
    memory = container_memory(port)
    system = info.get("system", {})
    used, total = memory or (None, None)
    if not memory and isinstance(system.get("ram_total"), int) and isinstance(system.get("ram_free"), int):
        total = system["ram_total"]
        used = total - system["ram_free"]
    return dict(used=used, total=total, container=bool(memory), running=running, pending=pending,
                devices=[{key: d.get(key) for key in ("name", "vram_total", "vram_free")}
                         for d in info["devices"] if isinstance(d, dict)],
                requested_at=last_request.get(port))


@dataclass
class Activity:
    kind: str
    checked: float
    idle_since: float | None = None
    due: bool = False


class MemoryManager:
    def __init__(self, connect):
        self.connect = connect
        self.active = {}

    def submitted(self, port, kind):
        previous = self.active.get(port)
        self.active[port] = Activity(kind, previous.checked if previous else monotonic(),
                                     due=bool(previous and previous.due))

    def before_submit(self, port, kind, http):
        state = self.active.get(port)
        if state and (state.kind != kind or state.due):
            state.due = True
            self._try_free(port, http)

    def _try_free(self, port, http):
        from app.shared.time import utc_now_iso
        try:
            if counts(http) != (0, 0):
                return
            http.post("/free", json={"unload_models": True, "free_memory": True},
                      timeout=3).raise_for_status()
            last_request[port] = utc_now_iso()
            self.active.pop(port, None)
            logger.info("ComfyUI accepted cache cleanup port=%s", port)
        except Exception as exc:
            logger.warning("ComfyUI cleanup skipped port=%s cause=%s", port, type(exc).__name__)
            self.active.pop(port, None)

    def release(self, session, port):
        self.active[port] = Activity("", monotonic(), due=True)
        self._check(session, port)

    def tick(self, session):
        for port, state in list(self.active.items()):
            if monotonic() - state.checked >= 15:
                self._check(session, port)

    def _check(self, session, port):
        state = self.active[port]
        state.checked = monotonic()
        try:
            with self.connect(session, port) as http:
                if not state.due:
                    memory = container_memory(port)
                    state.due = bool(memory and memory[0] >= memory[1] * 0.8)
                if not state.due:
                    if counts(http) != (0, 0):
                        state.idle_since = None
                        return
                    if state.idle_since is None:
                        state.idle_since = monotonic()
                    if monotonic() - state.idle_since < 300:
                        return
                self._try_free(port, http)
        except Exception as exc:
            logger.warning("ComfyUI memory check skipped port=%s cause=%s", port, type(exc).__name__)
            self.active.pop(port, None)
