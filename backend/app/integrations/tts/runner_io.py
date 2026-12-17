import hashlib
import json
import os
import re
import traceback
import sys
import time
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path


def report_device(path: str, selected_device, require_gpu: bool) -> None:
    import torch

    device = torch.device(selected_device)
    if require_gpu and device.type != "cuda":
        raise RuntimeError("TTS model selected a non-CUDA device")
    label = str(device)
    if device.type == "cuda":
        index = device.index if device.index is not None else torch.cuda.current_device()
        label = f"cuda:{index} · {torch.cuda.get_device_name(index)}"
    write_json(Path(path), label)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@contextmanager
def atomic_wav(path: Path):
    temporary = path.with_name(f".{uuid.uuid4().hex[:12]}.partial.wav")
    try:
        yield temporary
        if temporary.stat().st_size == 0:
            raise RuntimeError("TTS created an empty WAV")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def write_json(path: Path, data, *, replace_attempts: int = 12) -> None:
    """Atomically write JSON, tolerating transient Windows reader locks."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{uuid.uuid4().hex[:12]}.tmp")
    try:
        temp_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        for attempt in range(replace_attempts):
            try:
                os.replace(temp_path, path)
                return
            except PermissionError:
                if attempt + 1 >= replace_attempts:
                    raise
                time.sleep(min(0.02 * (2**attempt), 0.25))
    finally:
        temp_path.unlink(missing_ok=True)


BATCH_RUNNER_PROTOCOL = 2


def _memory_snapshot(cuda):
    try:
        free, total = cuda.mem_get_info()
        return (f"free_mib={free >> 20} total_mib={total >> 20} "
                f"allocated_mib={cuda.memory_allocated() >> 20} "
                f"reserved_mib={cuda.memory_reserved() >> 20}")
    except (AttributeError, RuntimeError, TypeError):
        return "memory=unavailable"


@contextmanager
def sample_memory(cuda, diagnostic, interval=15):
    if diagnostic is None:
        yield
        return
    stop = threading.Event()
    start = time.monotonic()
    device = cuda.current_device() if hasattr(cuda, "current_device") else None

    def sample():
        try:
            if device is not None:
                cuda.set_device(device)
            while not stop.wait(interval):
                diagnostic(f"sample seconds={time.monotonic()-start:.1f} {_memory_snapshot(cuda)}")
        except (AttributeError, RuntimeError, OSError):
            return

    worker = threading.Thread(target=sample, daemon=True)
    worker.start()
    try:
        yield
    finally:
        stop.set()
        worker.join()


def _fit_budget(pending, size, budget, length):
    if budget and size > 1:
        cost = 0
        for index, row in enumerate(pending[:size]):
            cost += length(row)
            if index and cost > budget:
                size = index
                break
    return size


def _release_cuda_fragmentation(torch, threshold_bytes: int = 2 * 1024**3) -> bool:
    import gc

    cuda = getattr(torch, "cuda", None)
    if cuda is None:
        return False
    try:
        reserved = cuda.memory_reserved()
        allocated = cuda.memory_allocated()
    except (AttributeError, RuntimeError, TypeError):
        return False
    if reserved - allocated < threshold_bytes:
        return False
    gc.collect()
    cuda.empty_cache()
    return True


def release_cuda_fragmentation(torch, threshold_bytes: int = 2 * 1024**3) -> bool:
    """Reclaim cached CUDA blocks when allocator fragmentation exceeds the threshold."""
    return _release_cuda_fragmentation(torch, threshold_bytes)


def _prepare_cuda(torch, stage, size):
    import gc

    free, total = torch.cuda.mem_get_info()
    reserve = min(4 * 1024**3, total // 5)
    if stage == "TTS" and (free < reserve and size > 1):
        # A previous long group can leave most of the card in the CUDA cache.
        gc.collect()
        torch.cuda.empty_cache()
        free, _ = torch.cuda.mem_get_info()
    elif stage == "TTS" and _release_cuda_fragmentation(torch):
        free, _ = torch.cuda.mem_get_info()
    if free < reserve:
        size = 1
    baseline = torch.cuda.memory_allocated()
    torch.cuda.reset_peak_memory_stats()
    return size, free, reserve, baseline


def _log_exception(diagnostic, cuda, exc, error, error_type):
    if diagnostic:
        # Never log arbitrary exception text, transcript lines or absolute paths.
        request = re.search(r"Tried to allocate ([\d.]+ [KMGT]?i?B)", error, re.I)
        frames = traceback.extract_tb(exc.__traceback__)[-6:]
        trace = ">".join(f"{Path(f.filename).name}:{f.lineno}:{f.name}" for f in frames)
        diagnostic(f"exception type={error_type} requested={request[1] if request else 'unknown'} "
                   f"{_memory_snapshot(cuda)} frames={trace}")


def _batch_setting(stage, enabled, default, maximum):
    setting = os.getenv(f"NARRATION_{stage}_BATCH", "auto") if enabled else "1"
    setting = setting.strip().lower()
    adaptive = setting == "auto"
    try:
        limit = default if adaptive else min(int(setting), maximum)
        if limit < 1:
            raise ValueError
    except ValueError:
        print(f"Invalid NARRATION_{stage}_BATCH, using 1", file=sys.stderr)
        limit = 1
    return adaptive, limit


def inference_batches(rows, infer, *, stage, gpu, length, budget=None, default=4, maximum=16, enabled=True, diagnostic=None, width_limit=None):
    """Yield (row, output, error) without holding exception tracebacks across retries."""
    import gc
    import torch

    if not gpu:
        diagnostic = None
    adaptive, limit = _batch_setting(stage, enabled and gpu, default, maximum)
    # Split only the failing group for non-memory errors.
    monitor = gpu and enabled and limit > 1

    def disable_monitor():
        nonlocal monitor, adaptive, limit
        monitor = adaptive = False
        limit = 1
        retries.clear()
        print(f"narration stage={stage} CUDA statistics unavailable, using 1", file=sys.stderr)

    retries = []
    # Keep the next task at the tail of a shared prompt, even on retry.
    mixed = stage == "TTS" and any(isinstance(row, dict) and row.get("second") for row in rows)
    pending = sorted(rows, key=length, reverse=True) if limit > 1 and not mixed else list(rows)
    while pending:
        size = min(limit, retries.pop() if retries else len(pending))
        requested = size
        size = _fit_budget(pending, size, budget, length)
        if width_limit and size > 1:
            size = width_limit(pending[:size])
        if monitor:
            try:
                size, free, reserve, baseline = _prepare_cuda(torch, stage, size)
            except Exception:
                disable_monitor()
                size = 1
        if size < requested and retries:
            retries.append(requested - size)
        group = pending[:size]
        if diagnostic:
            diagnostic(f"before size={size} chars={sum(map(length, group))} {_memory_snapshot(torch.cuda)}")
        start = time.monotonic()
        error = None
        status = "ok"
        outputs = None
        try:
            outputs = infer(group)
            if len(outputs) != size:
                raise ValueError("Unexpected model output count")
        except Exception as exc:
            outputs = None
            error = str(exc)
            error_type = type(exc).__name__
            oom = isinstance(exc, torch.cuda.OutOfMemoryError) or "out of memory" in error.lower()
            status = "oom" if oom else "error"
            _log_exception(diagnostic, torch.cuda, exc, error, error_type)
        if enabled:
            peak = 0
            if monitor:
                try:
                    peak_bytes = torch.cuda.max_memory_allocated()
                    peak = peak_bytes // 1024**2
                    if error is None and adaptive and size == limit:
                        working = peak_bytes - baseline
                        if min(free, torch.cuda.mem_get_info()[0]) - reserve > 2 * working:
                            limit = min(maximum, size * 2)
                except Exception:
                    disable_monitor()
            print(f"narration stage={stage} size={size} seconds={time.monotonic()-start:.3f} "
                  f"peak_allocated_mib={peak} status={status}",
                  flush=True)
        if diagnostic:
            diagnostic(f"after size={size} status={status} peak_mib={peak if enabled else 0} "
                       f"seconds={time.monotonic()-start:.3f} {_memory_snapshot(torch.cuda)}")
        if error is not None:
            if gpu and oom:
                gc.collect()
                torch.cuda.empty_cache()
            if oom:
                adaptive = False
                limit = min(limit, max(1, size // 2))
                # A costly Qwen OOM should not spend minutes probing another unsafe width.
                if diagnostic and stage == "TTS" and time.monotonic() - start >= 60:
                    limit = 1
                retries.clear()
            if size > 1:
                if not oom:
                    retries.extend([size - size // 2, size // 2])
                continue
            if enabled:
                key = "id" if stage == "ALIGN" else "segment_id"
                segment = group[0].get(key) if isinstance(group[0], dict) else None
                print(f"narration stage={stage} segment={segment} error={error_type}", file=sys.stderr)
                if isinstance(group[0], dict):
                    group[0]["failure"] = "oom" if oom else "inference"
            outputs = [None]
        del pending[:size]
        for row, output in zip(group, outputs):
            yield row, output, error
        del outputs, output
        if gpu and stage == "TTS":
            _release_cuda_fragmentation(torch)
