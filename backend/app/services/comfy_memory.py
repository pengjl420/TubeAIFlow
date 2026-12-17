"""Monitor the persisted GPU generation and request fenced idle cleanup."""

import logging
from time import monotonic, time

from app.integrations import comfyui, ssh_tunnel

logger = logging.getLogger(__name__)

MEMORY_PRESSURE_RATIO = 0.9
MEMORY_RECOVERY_RATIO = 0.8
MEMORY_RECOVERY_PERCENT = int(round(MEMORY_RECOVERY_RATIO * 100))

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


class MemoryManager:
    def __init__(self):
        self.checked = float("-inf")
        self.generation = None
        self.idle_since = None

    def tick(self, session):
        from app.models.cloud_gpu import GPUDispatch
        from app.services import cloud_gpu

        now = monotonic()
        if now - self.checked < 15:
            return
        self.checked = now
        gate = session.get(GPUDispatch, 1, populate_existing=True)
        if not gate or not gate.port or (gate.claim and gate.expires > time()) or cloud_gpu.occupied(session):
            self.idle_since = None
            return
        if self.generation != gate.generation or self.idle_since is None:
            self.generation = gate.generation
            self.idle_since = now
        memory = container_memory(gate.port)
        high_memory = bool(memory and memory[1] > 0 and memory[0] >= memory[1] * MEMORY_PRESSURE_RATIO)
        if gate.claim or gate.error or now - self.idle_since >= 300 or high_memory:
            if high_memory:
                logger.warning(
                    "Cloud GPU container memory pressure (idle monitor): port=%s used=%.1fMiB limit=%.1fMiB ratio=%.1f%% threshold=%.0f%%",
                    gate.port,
                    memory[0] / (1024 * 1024),
                    memory[1] / (1024 * 1024),
                    memory[0] * 100 / memory[1],
                    MEMORY_PRESSURE_RATIO * 100,
                )
            role = "narration" if gate.phase == "narration" else "visual"
            cloud_gpu.prepare_dispatch(session, gate.port, role, phase=gate.phase, forward=gate.forward,
                                       cleanup_generation=self.generation)
