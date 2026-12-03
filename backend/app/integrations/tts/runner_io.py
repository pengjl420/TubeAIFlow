import hashlib
import json
import os
import time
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
