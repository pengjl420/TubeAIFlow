from __future__ import annotations

import ctypes
import json
import os
import sys
import platform
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading

from app.config import get_settings


class _MemoryStatus(ctypes.Structure):
    _fields_ = [
        ("length", ctypes.c_ulong),
        ("memory_load", ctypes.c_ulong),
        ("total_physical", ctypes.c_ulonglong),
        ("available_physical", ctypes.c_ulonglong),
        ("total_page_file", ctypes.c_ulonglong),
        ("available_page_file", ctypes.c_ulonglong),
        ("total_virtual", ctypes.c_ulonglong),
        ("available_virtual", ctypes.c_ulonglong),
        ("available_extended_virtual", ctypes.c_ulonglong),
    ]


def hardware_status(*, probe_video_encoders: bool = True) -> dict:
    settings = get_settings()
    memory = _memory_status()
    disk_path = _existing_parent(settings.workspace_dir)
    disk = shutil.disk_usage(disk_path)
    mac = sys.platform == "darwin"
    executable = _resolve_executable(settings.ffmpeg_path)
    if mac:
        if executable and probe_video_encoders and _mac_gpus_cache is None:
            with ThreadPoolExecutor(max_workers=2) as pool:
                gpu_future = pool.submit(_mac_gpus)
                encoder_future = pool.submit(_hardware_encoders, executable)
                gpus = gpu_future.result()
                encoders = encoder_future.result()
        else:
            gpus = _mac_gpus()
            encoders = _hardware_encoders(executable) if executable and probe_video_encoders else []
        cuda_version = None
    else:
        gpus, cuda_version = _nvidia_status()
        encoders = _hardware_encoders(executable) if executable and probe_video_encoders else []
    ffmpeg_available = bool(executable and _resolve_executable(settings.ffprobe_path))
    total_ram_gb = round(memory["total_bytes"] / 1024**3, 1) if memory else None
    free_disk_gb = round(disk.free / 1024**3, 1)
    if not ffmpeg_available or free_disk_gb < 5:
        rating = "limited"
    elif (total_ram_gb or 0) >= 16 and free_disk_gb >= 20:
        rating = "recommended" if (gpus and not mac) else "compatible"
    else:
        rating = "compatible"
    return {
        "rating": rating,
        "os": {
            "name": platform.system(),
            "release": platform.mac_ver()[0] if mac else platform.release(),
            "version": platform.machine() if mac else platform.version(),
        },
        "cpu": {
            "name": (_sysctl("machdep.cpu.brand_string") if mac else "") or platform.processor() or os.environ.get("PROCESSOR_IDENTIFIER", "Unknown"),
            "logical_cores": os.cpu_count(),
        },
        "memory": {**(memory or {}), "total_gb": total_ram_gb},
        "disk": {
            "path": str(disk_path),
            "total_gb": round(disk.total / 1024**3, 1),
            "free_gb": free_disk_gb,
        },
        "gpus": gpus,
        "cuda_version": cuda_version,
        "ffmpeg_available": ffmpeg_available,
        "hardware_encoders": encoders,
        "recommended_encoder": next(
            (value for value in ("h264_nvenc", "h264_qsv", "h264_amf", "h264_videotoolbox") if value in encoders),
            "libx264",
        ),
    }


_SYSCTL_STATIC_KEYS = {"hw.memsize", "machdep.cpu.brand_string"}
_sysctl_cache: dict[str, str] = {}
_mac_gpus_cache: list[dict] | None = None


def _sysctl(key: str) -> str:
    if key in _sysctl_cache:
        return _sysctl_cache[key]
    try:
        value = subprocess.check_output(["/usr/sbin/sysctl", "-n", key], text=True, timeout=3).strip()
    except (OSError, subprocess.SubprocessError):
        return ""
    if value and key in _SYSCTL_STATIC_KEYS:
        _sysctl_cache[key] = value
    return value


def _mac_gpus() -> list[dict]:
    global _mac_gpus_cache
    if _mac_gpus_cache is not None:
        return [dict(gpu) for gpu in _mac_gpus_cache]
    try:
        raw = subprocess.check_output(["/usr/sbin/system_profiler", "SPDisplaysDataType", "-json"], timeout=6)
        gpus = [{"name": gpu["sppci_model"], "index": i, "vram_total_mb": None,
                 "vram_free_mb": None, "driver_version": None}
                for i, gpu in enumerate(json.loads(raw)["SPDisplaysDataType"]) if gpu.get("sppci_model")]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return []
    _mac_gpus_cache = gpus
    return [dict(gpu) for gpu in gpus]


def _memory_status() -> dict | None:
    if sys.platform == "darwin":
        total = _integer(_sysctl("hw.memsize"))
        return {"total_bytes": total} if total else None
    if os.name != "nt":
        return None
    value = _MemoryStatus()
    value.length = ctypes.sizeof(_MemoryStatus)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(value)):
        return None
    return {
        "total_bytes": value.total_physical,
        "available_bytes": value.available_physical,
        "load_percent": value.memory_load,
    }


def _nvidia_status() -> tuple[list[dict], str | None]:
    executable = shutil.which("nvidia-smi")
    if not executable:
        return [], None
    try:
        result = subprocess.run(
            [
                executable,
                "--query-gpu=name,memory.total,memory.free,driver_version",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            check=True,
        )
        version = subprocess.run(
            [executable],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return [], None
    gpus = []
    for index, line in enumerate(result.stdout.splitlines()):
        parts = [part.strip() for part in line.split(",")]
        if len(parts) >= 4:
            gpus.append(
                {
                    "index": index,
                    "name": parts[0],
                    "vram_total_mb": _integer(parts[1]),
                    "vram_free_mb": _integer(parts[2]),
                    "driver_version": parts[3],
                }
            )
    cuda_match = re.search(r"CUDA Version:\s*([\d.]+)", version)
    return gpus, cuda_match.group(1) if cuda_match else None


def _executable_signature(executable: str) -> tuple[int, int] | None:
    try:
        stat = Path(executable).stat()
        return (stat.st_mtime_ns, stat.st_size)
    except OSError:
        return None


_encoder_cache_lock = threading.Lock()
_encoder_cache: dict[tuple[str, tuple[int, int] | None], tuple[str, ...]] = {}


def _clear_encoder_cache() -> None:
    with _encoder_cache_lock:
        _encoder_cache.clear()


def _probe_hardware_encoders(executable: str, signature: tuple[int, int] | None) -> tuple[str, ...]:
    cache_key = (executable, signature)
    with _encoder_cache_lock:
        cached = _encoder_cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        listing = subprocess.run(
            [executable, "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ()
    if listing.returncode != 0:
        return ()
    output = listing.stdout
    names = (
        "h264_nvenc",
        "hevc_nvenc",
        "h264_qsv",
        "hevc_qsv",
        "h264_amf",
        "hevc_amf",
        "h264_videotoolbox",
        "hevc_videotoolbox",
    )
    compiled = [name for name in names if name in output]
    if len(compiled) <= 1:
        probes = [_encoder_probe(executable, name) for name in compiled]
    else:
        with ThreadPoolExecutor(max_workers=len(compiled)) as pool:
            probes = list(pool.map(lambda name: _encoder_probe(executable, name), compiled))
    working = tuple(name for name, state in zip(compiled, probes) if state is True)
    if all(state is not None for state in probes):
        with _encoder_cache_lock:
            if len(_encoder_cache) >= 8:
                _encoder_cache.pop(next(iter(_encoder_cache)))
            _encoder_cache[cache_key] = working
    return working


def _hardware_encoders(configured: str) -> list[str]:
    if Path(configured).is_absolute() and os.path.isfile(configured) and (os.name != "posix" or os.access(configured, os.X_OK)):
        executable: str | None = configured
    else:
        executable = _resolve_executable(configured)
    if not executable:
        return []
    return list(_probe_hardware_encoders(executable, _executable_signature(executable)))


_hardware_encoders.cache_clear = _clear_encoder_cache  # type: ignore[attr-defined]


def _encoder_probe(executable: str, encoder: str) -> bool | None:
    """Verify that the encoder can open the current driver/device, not just that it is compiled.

    Returns True when usable, False when unsupported, and None on transient execution error/timeout.
    """
    try:
        result = subprocess.run(
            [
                executable,
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=size=64x64:rate=1",
                "-frames:v",
                "1",
                "-an",
                "-c:v",
                encoder,
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            timeout=8,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.returncode == 0


def _encoder_works(executable: str, encoder: str) -> bool:
    return _encoder_probe(executable, encoder) is True


def _resolve_executable(value: str) -> str | None:
    from app.infrastructure.platform_support import MAC, find_tool
    if MAC:
        return find_tool(value)
    path = Path(value)
    if path.is_file():
        return str(path.resolve())
    return shutil.which(path.name or value)


def _existing_parent(path: Path) -> Path:
    current = path.expanduser().resolve()
    while not current.exists() and current.parent != current:
        current = current.parent
    return current


def _integer(value: str) -> int | None:
    try:
        return int(value)
    except ValueError:
        return None
