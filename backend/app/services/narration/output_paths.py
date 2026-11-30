import re
from pathlib import Path

from app.infrastructure.output_names import SHORT_ID_PATTERN, safe_file_stem


def voice_output_directory(workspace: Path, task_id: str, output_filename: str) -> Path:
    root = workspace / "voice_generations"
    if not re.fullmatch(r"[A-Za-z0-9_-]+", task_id):
        raise ValueError("无效的配音任务 ID")
    if not re.fullmatch(SHORT_ID_PATTERN, task_id):
        return root / task_id
    stem = safe_file_stem(Path(output_filename).stem, "配音")
    return root / f"{stem}__{task_id}"
