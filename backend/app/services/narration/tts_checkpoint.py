import json
import logging
import math
import os
import re
from pathlib import Path
from uuid import uuid4

from app.integrations.tts.runner_io import sha256_file, write_json


logger = logging.getLogger(__name__)
ATTEMPT_NAME = re.compile(r"tts-[0-9a-f]{12}")


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def complete_wav(path: Path) -> bool:
    """Reject a truncated RIFF container before adopting unverified audio."""
    with path.open("rb") as audio:
        header = audio.read(12)
        if header[:4] != b"RIFF" or header[8:] != b"WAVE":
            return False
        end = 8 + int.from_bytes(header[4:8], "little")
        if end > path.stat().st_size:
            return False
        while audio.tell() + 8 <= end:
            chunk = audio.read(8)
            size = int.from_bytes(chunk[4:], "little")
            if audio.tell() + size > end:
                return False
            if chunk[:4] == b"data":
                return size > 0
            audio.seek(size + size % 2, 1)
        return False


def _attempt_dir(output_dir: Path, name: str) -> Path:
    if not ATTEMPT_NAME.fullmatch(name):
        raise ValueError("配音恢复记录中的批次标识无效")
    return output_dir / "logs" / name


def batch_wav_path(directory: Path, segment_id: str) -> Path:
    # Staged WAVs use their numeric position to keep Windows paths short.
    filename = segment_id.rsplit("_", 1)[-1] if ATTEMPT_NAME.fullmatch(directory.name) else segment_id
    return directory / f"{filename}.wav"


def checkpoint_durations(output_dir: Path, total: int) -> dict[int, float | None] | None:
    state = read_json(output_dir / "logs" / "tts_checkpoint.json")
    if not isinstance(state, dict) or state.get("version") != 1:
        return None
    texts = state.get("texts")
    segments = state.get("segments")
    if not isinstance(texts, dict) or len(texts) != total or not isinstance(segments, dict):
        return None
    completed = {key: segments[key] for key in texts if key in segments}
    active = state.get("active")
    if isinstance(active, str) and ATTEMPT_NAME.fullmatch(active):
        batch = _attempt_dir(output_dir, active)
        results = read_json(batch / "tts_results.json")
        if isinstance(results, list):
            completed.update(
                (item["segment_id"], item) for item in results
                if isinstance(item, dict) and item.get("success") is True and item.get("segment_id") in texts
            )
    durations = {}
    for index, key in enumerate(texts, start=1):
        if key in completed:
            entry = completed[key]
            duration = entry.get("duration") if isinstance(entry, dict) else None
            durations[index] = duration if isinstance(duration, (int, float)) and math.isfinite(duration) and duration > 0 else None
    return durations


def checkpoint_audio_path(output_dir: Path, segment_id: str) -> Path | None:
    state = read_json(output_dir / "logs" / "tts_checkpoint.json")
    if not isinstance(state, dict) or segment_id not in (state.get("texts") or {}):
        return None
    entry = (state.get("segments") or {}).get(segment_id)
    active = state.get("active")
    if isinstance(active, str) and ATTEMPT_NAME.fullmatch(active):
        batch = _attempt_dir(output_dir, active)
        results = read_json(batch / "tts_results.json")
        if isinstance(results, list) and any(isinstance(item, dict) and item.get("success") is True
                                             and item.get("segment_id") == segment_id for item in results):
            path = batch_wav_path(batch, segment_id)
            if path.is_file():
                return path
    if isinstance(entry, dict):
        source = entry.get("source")
        if isinstance(source, str) and ATTEMPT_NAME.fullmatch(source):
            path = batch_wav_path(_attempt_dir(output_dir, source), segment_id)
            if path.is_file():
                return path
        return output_dir / "segments" / f"{segment_id}.wav"
    return None


def checkpoint_progress(output_dir: Path, total: int) -> int | None:
    durations = checkpoint_durations(output_dir, total)
    return len(durations) if durations is not None else None


class TTSCheckpoint:
    def __init__(self, output_dir: Path, signature: str, texts: dict[str, str], *, verify_cantonese=False):
        self.output_dir = output_dir
        self.verify_cantonese = verify_cantonese
        self.path = output_dir / "logs" / "tts_checkpoint.json"
        self.state = read_json(self.path)
        if self.state is None:
            if self.path.exists():
                raise RuntimeError("配音恢复记录无法读取，请检查任务目录")
            self.state = {"version": 1, "signature": signature, "texts": texts,
                          "segments": {}, "active": None}
            self.is_new = True
        else:
            if not isinstance(self.state, dict) or self.state.get("version") != 1:
                raise RuntimeError("配音恢复记录格式无效，请检查任务目录")
            if self.state.get("signature") != signature:
                raise RuntimeError("配音任务的逐字稿、音色或引擎配置已变化，请恢复原配置后重试或新建配音任务")
            saved_texts = self.state.get("texts")
            saved_segments = self.state.get("segments")
            if (not isinstance(saved_texts, dict) or saved_texts.keys() != texts.keys()
                    or not isinstance(saved_segments, dict) or not saved_segments.keys() <= texts.keys()):
                raise RuntimeError("配音恢复记录中的分段无效，请检查任务目录")
            self.is_new = False

    @property
    def texts(self) -> dict[str, str]:
        return self.state["texts"]

    @property
    def segments(self) -> dict:
        return self.state["segments"]

    def save(self) -> None:
        write_json(self.path, self.state)

    def audio_path(self, segment_id: str, source: str | None = None) -> Path:
        if source is None:
            return self.output_dir / "segments" / f"{segment_id}.wav"
        return batch_wav_path(_attempt_dir(self.output_dir, source), segment_id)

    def new_batch(self, *, active: bool = False) -> Path:
        name = f"tts-{uuid4().hex[:12]}"
        folder = _attempt_dir(self.output_dir, name)
        folder.mkdir()
        if active:
            self.state["active"] = name
            self.save()
        return folder

    def validate_entries(self) -> None:
        for segment_id, entry in list(self.segments.items()):
            if self.verify_cantonese and entry.get("cantonese_verified") is not True:
                del self.segments[segment_id]
                continue
            source = entry["source"]
            path = self.audio_path(segment_id, source)
            try:
                if sha256_file(path) == entry["sha256"]:
                    continue
            except FileNotFoundError:
                # A crash can occur after moving a staged WAV but before saving the manifest.
                if source is not None:
                    try:
                        if sha256_file(self.audio_path(segment_id)) == entry["sha256"]:
                            entry["source"] = None
                            continue
                    except FileNotFoundError:
                        pass
            del self.segments[segment_id]

    def collect(self, probe_duration, *, legacy: bool = False) -> None:
        if legacy and self.verify_cantonese:
            return
        source = self.state["active"]
        if not legacy and source is None:
            return
        folder = self.path.parent if legacy else _attempt_dir(self.output_dir, source)
        results_path = folder / "tts_results.json"
        batch_path = folder / "tts_batch.json"
        batch = read_json(batch_path)
        results = read_json(results_path)
        if isinstance(batch, list) and isinstance(results, list):
            if legacy:
                batch_time = batch_path.stat().st_mtime_ns
                results_time = results_path.stat().st_mtime_ns
            rows = {item.get("segment_id"): item for item in batch if isinstance(item, dict)}
            for result in results:
                if not isinstance(result, dict) or result.get("success") is not True:
                    continue
                if self.verify_cantonese and result.get("cantonese_verified") is not True:
                    continue
                segment_id = result.get("segment_id")
                if segment_id not in self.texts or segment_id in self.segments:
                    continue
                path = self.audio_path(segment_id, source)
                row = rows.get(segment_id, {})
                if row.get("text") != self.texts[segment_id] or row.get("output_path") != str(path):
                    continue
                try:
                    # The legacy duration-repair step could replace a WAV after the main results were written.
                    if legacy and not batch_time <= path.stat().st_mtime_ns <= results_time:
                        continue
                    if not complete_wav(path):
                        continue
                    sha256 = sha256_file(path)
                    if not legacy and result.get("sha256") != sha256:
                        continue
                    duration = probe_duration(path)
                    recorded_duration = result.get("duration")
                    if legacy and isinstance(recorded_duration, (float, int)) and abs(duration - recorded_duration) > 0.01:
                        continue
                    if math.isfinite(duration) and duration > 0:
                        entry = {"source": source, "duration": duration, "sha256": sha256}
                        if self.verify_cantonese:
                            entry["cantonese_verified"] = True
                        self.segments[segment_id] = entry
                except FileNotFoundError:
                    continue
                except (KeyError, ValueError, RuntimeError) as exc:
                    if isinstance(exc.__cause__, FileNotFoundError):
                        raise
                    logger.warning("TTS checkpoint WAV validation failed: %s: %s", path.name, exc)
        self.state["active"] = None
        self.save()

    @staticmethod
    def entry(path: Path, duration: float, source: str | None) -> dict:
        return {"source": source, "duration": duration, "sha256": sha256_file(path)}

    def commit_pair(self, replacements, durations: list[float], folder: Path) -> None:
        if self.verify_cantonese:
            results = read_json(folder / "tts_results.json") or []
            checked = {
                item.get("segment_id") for item in results
                if item.get("success") is True and item.get("cantonese_verified") is True
            }
            if any(segment.segment_id not in checked for segment in replacements):
                raise RuntimeError("重新分段的粤语配音未通过内容校验")
        previous = []
        for segment, duration in zip(replacements, durations):
            segment_id = segment.segment_id
            old_source = self.segments[segment_id]["source"]
            if old_source:
                previous.append(self.audio_path(segment_id, old_source))
            self.texts[segment_id] = segment.text
            entry = self.entry(self.audio_path(segment_id, folder.name), duration, folder.name)
            if self.verify_cantonese:
                entry["cantonese_verified"] = True
            self.segments[segment_id] = entry
        self.save()
        for path in previous:
            path.unlink(missing_ok=True)

    def publish_segments(self) -> None:
        for segment_id, entry in self.segments.items():
            if entry["source"] is None:
                continue
            source = self.audio_path(segment_id, entry["source"])
            target = self.audio_path(segment_id)
            os.replace(source, target)
            entry["source"] = None
        self.save()
