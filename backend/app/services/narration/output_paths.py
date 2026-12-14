import re
from pathlib import Path

from app.infrastructure.output_names import SHORT_ID_PATTERN, safe_file_stem
from app.models.voice_generation import VoiceGenerationTask


def voice_output_directory(workspace: Path, task_id: str, output_filename: str) -> Path:
    root = workspace / "voice_generations"
    if not re.fullmatch(r"[A-Za-z0-9_-]+", task_id):
        raise ValueError("无效的配音任务 ID")
    if not re.fullmatch(SHORT_ID_PATTERN, task_id):
        return root / task_id
    stem = safe_file_stem(Path(output_filename).stem, "配音")
    return root / f"{stem}__{task_id}"


def resolve_task_workspace(task: VoiceGenerationTask, fallback: Path) -> Path:
    """Use the saved root first. Only recognize an exact, managed WAV layout without it."""
    if task.workspace:
        return Path(task.workspace)
    if task.output_path:
        audio = Path(task.output_path)
        if (audio.is_absolute() and ".." not in audio.parts and audio.name == task.output_filename
                and audio.parent.parent.name == "voice_generations"):
            root = audio.parent.parent.parent
            expected = voice_output_directory(root, task.id, task.output_filename) / audio.name
            if audio == expected and audio.resolve() == expected:
                return root
    return fallback
