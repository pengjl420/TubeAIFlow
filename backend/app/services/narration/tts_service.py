import hashlib
import json
import logging
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
import wave
from datetime import datetime, timezone
from pathlib import Path

from app.config import PROJECT_MODELS_DIR, PROJECT_RUNTIMES_DIR, Settings, get_settings
from app.integrations.tts.runner_io import atomic_wav, sha256_file, write_json
from app.providers import TTSProviderRuntime, provider_registry
from app.providers.tts import TTSInput, TTSSegment
from app.models.narration import VoiceProfile
from app.infrastructure import gpu_resource, process_runner as task_control
from app.infrastructure.file_storage import ensure_inside_workspace
from app.infrastructure.ffmpeg import probe_duration, run_ffmpeg
from app.infrastructure.logging_config import current_task_id, format_task_log, task_log_context
from app.services.narration.english_segments import split_english, word_count
from app.services.narration import voice_profile_service
from app.services.narration.output_paths import voice_output_directory
from app.services.narration.tts_checkpoint import TTSCheckpoint, batch_wav_path, read_json
from app.services.narration.transcript_segments import (
    MAX_WAV_SECONDS, character_count, rebalance_pair,
)


logger = logging.getLogger(__name__)
CANTONESE_ASR_MODEL_DIR = PROJECT_MODELS_DIR / "Qwen3-ASR-0.6B"
SEGMENT_PAUSE_MIN_MS = 300
SEGMENT_PAUSE_MAX_MS = 600


def generate_segmented_audio(
    task_id: str,
    profile: VoiceProfile,
    texts: list[str],
    output_filename: str,
    *,
    enforce_segment_limits: bool = False,
    fit_english: bool = False,
) -> dict:
    """Generate one WAV per planned transcript segment, then merge them in order."""
    with task_log_context(task_id):
        if not texts:
            raise ValueError("逐字稿按换行切分后没有可生成的文本")

        settings = get_settings()
        profile_config = voice_profile_service.load_profile_config(profile)
        output_dir = ensure_inside_workspace(
            voice_output_directory(settings.workspace_dir, task_id, output_filename), settings.workspace_dir
        )
        segment_dir = output_dir / "segments"
        logs_dir = output_dir / "logs"
        segment_dir.mkdir(parents=True, exist_ok=True)
        logs_dir.mkdir(parents=True, exist_ok=True)

        output_stem = Path(output_filename).stem
        voice = TTSInput(
            task_id=f"voice-generation-{task_id}",
            reference_audio_path=Path(profile.reference_audio_path),
            engine=str(profile_config.get("tts_engine") or "qwen3_tts").strip().lower(),
            language=voice_profile_service.profile_language(profile_config),
            reference_text=str(profile_config.get("reference_audio_text") or "").strip(),
            cosyvoice_speed=voice_profile_service.profile_cosyvoice_speed(profile_config),
            enforce_segment_limits=enforce_segment_limits,
        )
        segments = [
            TTSSegment(segment_id=f"{output_stem}_{index:04d}", text=content)
            for index, content in enumerate(texts, start=1)
        ]
        engine, reference_audio_path = _validate_configuration(voice, segments)
        logger.info("TTS configuration validated: provider=%s segments=%s", engine, len(segments))
        checkpoint = TTSCheckpoint(
            output_dir, _generation_signature(settings, voice, reference_audio_path, segments),
            {segment.segment_id: segment.text for segment in segments},
            verify_cantonese=voice.engine == "cosyvoice" and voice.language == "yue-HK",
        )
        checkpoint.validate_entries()
        if checkpoint.is_new:
            legacy_batch = logs_dir / "tts_batch.json"
            if legacy_batch.is_file() and reference_audio_path.stat().st_mtime_ns <= legacy_batch.stat().st_mtime_ns:
                checkpoint.collect(probe_duration, legacy=True)
        checkpoint.collect(probe_duration)
        segments = [TTSSegment(segment.segment_id, checkpoint.texts[segment.segment_id]) for segment in segments]
        pending = [segment for segment in segments if segment.segment_id not in checkpoint.segments]
        logger.info("TTS segment recovery: reused=%s pending=%s", len(segments) - len(pending), len(pending))
        if pending:
            batch_dir = checkpoint.new_batch(active=True)
            _run_tts_batch(engine, voice, reference_audio_path, pending, batch_dir, batch_dir)
            checkpoint.collect(probe_duration)
        missing = [segment.segment_id for segment in segments if segment.segment_id not in checkpoint.segments]
        if missing:
            if pending and checkpoint.verify_cantonese:
                results = read_json(batch_dir / "tts_results.json") or []
                for result in results:
                    if isinstance(result, dict) and result.get("segment_id") == missing[0] and result.get("error"):
                        raise RuntimeError(result["error"])
            raise RuntimeError(f"{_engine_label(engine)} 未生成有效的分段音频：{missing[0]}.wav")

        durations = [checkpoint.segments[segment.segment_id]["duration"] for segment in segments]
        if enforce_segment_limits:
            _fit_segment_durations(engine, voice, reference_audio_path, segments, durations, checkpoint)
        checkpoint.publish_segments()
        segment_results = []
        for index, (segment, duration) in enumerate(zip(segments, durations), start=1):
            segment_path = segment_dir / f"{segment.segment_id}.wav"
            segment_results.append(
                {
                    "index": index,
                    "text": segment.text,
                    "filename": segment_path.name,
                    "output_path": str(segment_path),
                    "duration": duration,
                }
            )
            logger.info(
                "TTS segment ready: segment=%s duration=%.3fs",
                segment.segment_id,
                segment_results[-1]["duration"],
            )

        if fit_english:
            fitted = []
            for item in segment_results:
                fitted.extend(_fit_english_output(item, engine, voice, reference_audio_path, logs_dir, 0))
            if len(fitted) != len(segment_results):
                final_dir = output_dir / "aligned-segments"
                final_dir.mkdir(exist_ok=True)
                for index, item in enumerate(fitted, 1):
                    path = final_dir / f"{output_stem}_{index:04d}.wav"
                    with atomic_wav(path) as temporary:
                        try:
                            os.link(item["output_path"], temporary)
                        except OSError:
                            shutil.copyfile(item["output_path"], temporary)
                    item.update(index=index, filename=path.name, output_path=str(path))
            segment_results = fitted
        return merge_segment_outputs(output_dir, output_filename, segment_results, voice.task_id)


def _fit_english_output(item, engine, voice, reference, parent, depth, lineage=""):
    if item["duration"] <= MAX_WAV_SECONDS:
        return [item]
    count = word_count(item["text"])
    if depth >= 3 or count < 2:
        raise RuntimeError(f"分段 {item['filename']} 重切后仍超过 300 秒，请调整逐字稿或语速")
    maximum = max(1, int(count * 240 / item["duration"]))
    texts = split_english(item["text"], maximum)
    # Each replacement batch can resume independently of unchanged original WAVs.
    lineage = f"{lineage}-{item['index']}"
    folder = parent / f"split{lineage}"
    (folder / "logs").mkdir(parents=True, exist_ok=True)
    (folder / "segments").mkdir(exist_ok=True)
    children = [TTSSegment(f"part_{i:04d}", text) for i, text in enumerate(texts, 1)]
    checkpoint = TTSCheckpoint(folder, _generation_signature(get_settings(), voice, reference, children),
                               {c.segment_id: c.text for c in children})
    checkpoint.validate_entries()
    checkpoint.collect(probe_duration)
    pending = [c for c in children if c.segment_id not in checkpoint.segments]
    if pending:
        batch = checkpoint.new_batch(active=True)
        _run_tts_batch(engine, voice, reference, pending, batch, batch)
        checkpoint.collect(probe_duration)
    if any(c.segment_id not in checkpoint.segments for c in children):
        raise RuntimeError(f"分段 {item['filename']} 重切后缺少有效音频")
    checkpoint.publish_segments()
    outputs = []
    for index, child in enumerate(children, 1):
        path = checkpoint.audio_path(child.segment_id)
        duration = checkpoint.segments[child.segment_id]["duration"]
        result = dict(index=index, text=child.text, filename=path.name, output_path=str(path), duration=duration)
        outputs.extend(_fit_english_output(result, engine, voice, reference, parent, depth + 1, lineage))
    return outputs


def _random_segment_pause_ms() -> int:
    return random.randint(SEGMENT_PAUSE_MIN_MS, SEGMENT_PAUSE_MAX_MS)


def _wav_params(path: Path) -> tuple[int, int, int] | None:
    try:
        with wave.open(str(path), "rb") as audio:
            nchannels, sampwidth, framerate, _, comptype, _ = audio.getparams()
    except (OSError, wave.Error, EOFError):
        return None
    if comptype != "NONE" or nchannels <= 0 or sampwidth <= 0 or framerate <= 0:
        return None
    return nchannels, sampwidth, framerate


def _write_silence_wav(
    path: Path, nchannels: int, sampwidth: int, framerate: int, pause_ms: int
) -> float:
    frames = round(framerate * pause_ms / 1000)
    if frames <= 0:
        return 0.0
    with wave.open(str(path), "wb") as audio:
        audio.setparams((nchannels, sampwidth, framerate, 0, "NONE", "not compressed"))
        audio.writeframes(bytes(frames * nchannels * sampwidth))
    return frames / framerate


def load_segment_pauses(output_dir: Path, expected_count: int) -> list[float]:
    if expected_count <= 0:
        return []
    manifest_path = output_dir / "segments.json"
    if not manifest_path.is_file():
        return [0.0] * expected_count
    try:
        loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return [0.0] * expected_count
    if not isinstance(loaded, list) or len(loaded) != expected_count:
        return [0.0] * expected_count
    pauses: list[float] = []
    for item in loaded:
        value = item.get("pause_after", 0.0) if isinstance(item, dict) else 0.0
        if (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            and value >= 0
        ):
            pauses.append(float(value))
        else:
            pauses.append(0.0)
    return pauses


def merge_segment_outputs(output_dir: Path, output_filename: str, segment_results: list[dict], runtime_id: str) -> dict:
    logs_dir = output_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / output_filename
    concat_path = logs_dir / "segments.txt"
    wav_params = (
        _wav_params(Path(segment_results[0]["output_path"]))
        if len(segment_results) > 1
        else None
    )
    logger.info("Audio merge started: segments=%s", len(segment_results))
    with tempfile.TemporaryDirectory(prefix="pauses-", dir=logs_dir) as pause_dir:
        concat_entries: list[Path] = []
        merged_segments: list[dict] = []
        for index, item in enumerate(segment_results):
            concat_entries.append(Path(item["output_path"]))
            pause_after = 0.0
            if wav_params is not None and index < len(segment_results) - 1:
                pause_ms = _random_segment_pause_ms()
                pause_path = Path(pause_dir) / f"pause_{index + 1:04d}.wav"
                pause_after = _write_silence_wav(pause_path, *wav_params, pause_ms)
                if pause_after > 0:
                    concat_entries.append(pause_path)
            merged_segments.append({**item, "pause_after": pause_after})
        concat_path.write_text(
            "\n".join(
                "file '" + path.as_posix().replace("'", r"'\''") + "'"
                for path in concat_entries
            ),
            encoding="utf-8",
        )
        with atomic_wav(output_path) as temporary:
            args = ["-y", "-f", "concat", "-safe", "0", "-i", str(concat_path), "-c", "copy", str(temporary)]
            if task_control.status(runtime_id)["running"]:
                run_ffmpeg(args, project_id=runtime_id)
            else:
                run_ffmpeg(args)
            duration = probe_duration(temporary)
            if not math.isfinite(duration) or duration <= 0:
                raise RuntimeError("合并后的完整音频时长无效")
            task_control.check_cancelled(runtime_id)

    result = {
        "output_path": str(output_path),
        "duration": duration,
        "segments": merged_segments,
    }
    write_json(output_dir / "segments.json", merged_segments)
    logger.info("Audio merge completed: duration=%.3fs", result["duration"])
    return result


def _generation_signature(settings, voice: TTSInput, reference: Path, segments: list[TTSSegment]) -> str:
    prefix = "qwen_tts_" if voice.engine == "qwen3_tts" else f"{voice.engine}_"
    engine_settings = {key: value for key, value in vars(settings).items() if key.startswith(prefix)}
    model_files = {}
    for key, value in engine_settings.items():
        if key.endswith(("_model_dir", "_codec_dir")) and value:
            directory = Path(value)
            files = {}
            for path in directory.rglob("*"):
                if path.is_file():
                    stat = path.stat()
                    files[path.relative_to(directory).as_posix()] = [stat.st_size, stat.st_mtime_ns]
            model_files[key] = files
    payload = {
        "segments": [(segment.segment_id, segment.text) for segment in segments],
        "engine": voice.engine, "language": voice.language, "reference_sha256": sha256_file(reference),
        "reference_text": voice.reference_text, "speed": voice.cosyvoice_speed,
        "enforce_segment_limits": voice.enforce_segment_limits,
        "engine_settings": engine_settings, "model_files": model_files,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _segment_durations(segments: list[TTSSegment], directory: Path, engine: str) -> list[float]:
    durations = []
    for segment in segments:
        path = batch_wav_path(directory, segment.segment_id)
        if not path.is_file():
            raise RuntimeError(f"{_engine_label(engine)} 未生成分段音频：{path.name}")
        duration = probe_duration(path)
        if not math.isfinite(duration) or duration <= 0:
            raise RuntimeError(f"分段音频时长无效：{path.name}")
        durations.append(duration)
    return durations


def _fit_segment_durations(
    engine: str,
    voice: TTSInput,
    reference_audio: Path,
    segments: list[TTSSegment],
    durations: list[float],
    checkpoint: TTSCheckpoint,
) -> None:
    for index, duration in enumerate(durations):
        if duration <= MAX_WAV_SECONDS:
            continue
        for start in (index, index - 1):
            if not 0 <= start < len(segments) - 1:
                continue
            left, right = segments[start:start + 2]
            texts = rebalance_pair(left.text, right.text, *durations[start:start + 2])
            if not texts:
                continue
            replacements = [
                TTSSegment(segment_id=segment.segment_id, text=text)
                for segment, text in zip((left, right), texts)
            ]
            retry_logs = checkpoint.new_batch()
            logger.info("Retrying TTS with adjusted boundary between segments %s and %s", start + 1, start + 2)
            _run_tts_batch(engine, voice, reference_audio, replacements, retry_logs, retry_logs)
            retry_durations = _segment_durations(replacements, retry_logs, engine)
            if max(retry_durations) > MAX_WAV_SECONDS:
                for segment in replacements:
                    batch_wav_path(retry_logs, segment.segment_id).unlink(missing_ok=True)
                continue
            checkpoint.commit_pair(replacements, retry_durations, retry_logs)
            segments[start:start + 2] = replacements
            durations[start:start + 2] = retry_durations
            break
        else:
            count = character_count(segments[index].text)
            raise RuntimeError(
                f"第 {index + 1} 段共 {count} 字，音频时长 {duration:.2f} 秒，超过 300 秒。"
                "请调整语速或逐字稿后重新生成"
            )


def _validate_configuration(voice: TTSInput, segments: list[TTSSegment]) -> tuple[str, Path]:
    settings = get_settings()
    if not segments:
        raise ValueError("Please create transcript segments before starting TTS")
    reference_audio_path = voice.reference_audio_path.resolve()
    if not reference_audio_path.is_file():
        raise ValueError("音色的参考音频文件不存在，请重新上传参考音频")
    engine = voice.engine
    required_paths = _required_engine_paths(settings, engine)
    for name, path in required_paths.items():
        if path is None or not path.exists():
            raise ValueError(f"{name} is not configured or does not exist: {path}")
    _validate_engine_assets(settings, voice, engine)
    return engine, reference_audio_path


def _required_engine_paths(settings: Settings, engine: str) -> dict[str, Path | None]:
    return provider_registry.runtime(engine, TTSProviderRuntime).required_paths(settings)


def _validate_engine_assets(settings: Settings, voice: TTSInput, engine: str) -> None:
    provider_registry.runtime(engine, TTSProviderRuntime).validate_assets(settings, voice)


def _validate_qwen_assets(settings: Settings) -> None:
    if not (settings.qwen_tts_root / "qwen_tts").is_dir():
        raise ValueError("Qwen3-TTS source package is missing under qwen_tts_root")
    model_config_path = settings.qwen_tts_model_dir / "config.json"
    if not model_config_path.is_file():
        raise ValueError("Qwen3-TTS model config is missing")
    try:
        model_config = json.loads(model_config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("Qwen3-TTS model config cannot be read") from exc
    if model_config.get("tts_model_type") != "base":
        raise ValueError("Qwen3-TTS voice cloning requires a Base model")


def _validate_cosyvoice_assets(settings: Settings, voice: TTSInput) -> None:
    if not (settings.cosyvoice_root / "cosyvoice").is_dir():
        raise ValueError("CosyVoice source package is missing under cosyvoice_root")
    model_configs = ("cosyvoice3.yaml", "cosyvoice2.yaml", "cosyvoice.yaml")
    if not any((settings.cosyvoice_model_dir / name).is_file() for name in model_configs):
        raise ValueError("CosyVoice model config is missing")
    if not voice.reference_text:
        raise ValueError(
            "CosyVoice zero-shot voice cloning requires the reference audio transcript"
        )
    if voice.language == "yue-HK" and not (CANTONESE_ASR_MODEL_DIR / "model.safetensors").is_file():
        raise ValueError(f"找不到粤语内容校验模型：{CANTONESE_ASR_MODEL_DIR}")


def _validate_index_assets(settings: Settings) -> None:
    if not (settings.index_tts_root / "indextts" / "infer.py").is_file():
        raise ValueError("IndexTTS source package is missing")
    for name in ("bigvgan_generator.pth", "bpe.model", "gpt.pth", "config.yaml"):
        if not (settings.index_tts_model_dir / name).is_file():
            raise ValueError(f"IndexTTS model file is missing: {name}")


def _validate_moss_assets(settings: Settings) -> None:
    if not (settings.moss_tts_root / "moss_tts_local_v1.5" / "streaming.py").is_file():
        raise ValueError("MOSS-TTS Local v1.5 source package is missing")
    if not (settings.moss_tts_model_dir / "config.json").is_file():
        raise ValueError("MOSS-TTS model config is missing")
    if not (settings.moss_tts_codec_dir / "config.json").is_file():
        raise ValueError("MOSS-TTS audio tokenizer config is missing")


def _engine_label(engine: str) -> str:
    try:
        return provider_registry.get(engine).display_name
    except ValueError:
        return engine


def _run_tts_batch(
    engine: str,
    voice: TTSInput,
    reference_audio_path: Path,
    segments: list[TTSSegment],
    audio_dir: Path,
    logs_dir: Path,
) -> None:
    logger.info("TTS batch waiting for GPU: provider=%s segments=%s", engine, len(segments))
    with gpu_resource.exclusive_gpu(f"tts:{engine}:task:{voice.task_id}"):
        logger.info("TTS batch started: provider=%s", engine)
        provider_registry.runtime(engine, TTSProviderRuntime).synthesize_batch(
            voice, reference_audio_path, segments, audio_dir, logs_dir
        )
    logger.info("TTS batch completed: provider=%s", engine)


def _run_qwen3_tts_batch(
    voice: TTSInput,
    reference_audio_path: Path,
    segments: list[TTSSegment],
    audio_dir: Path,
    logs_dir: Path,
) -> None:
    settings = get_settings()
    max_new_tokens = settings.qwen_tts_max_new_tokens
    if voice.enforce_segment_limits:
        # At 12.5 codec frames per second, 2048 frames cap audio near 164 seconds.
        # Leave enough room to measure and reject a WAV longer than five minutes.
        max_new_tokens = max(max_new_tokens, 4096)
    batch_path, result_path, progress_path = _prepare_batch_files(segments, audio_dir, logs_dir)
    runner_path = (
        Path(__file__).parents[2] / "integrations" / "tts" / "qwen3_tts_runner.py"
    ).resolve()
    command = [
        str(settings.qwen_tts_python),
        "-s",
        str(runner_path),
        "--qwen-root",
        str(settings.qwen_tts_root.resolve()),
        "--model-dir",
        str(settings.qwen_tts_model_dir.resolve()),
        "--batch-file",
        str(batch_path),
        "--voice",
        str(reference_audio_path.resolve()),
        "--reference-text",
        voice.reference_text,
        "--result-file",
        str(result_path),
        "--progress-file",
        str(progress_path),
        "--device",
        settings.qwen_tts_device,
        "--dtype",
        settings.qwen_tts_dtype,
        "--language",
        settings.qwen_tts_language,
        "--max-new-tokens",
        str(max_new_tokens),
    ]
    _execute_batch_runner(
        voice.task_id,
        command,
        settings.qwen_tts_root,
        logs_dir,
        result_path,
        "Qwen3-TTS",
        env_overrides={"HF_HUB_OFFLINE": "1"},
    )


def _run_cosyvoice_batch(
    voice: TTSInput,
    reference_audio_path: Path,
    segments: list[TTSSegment],
    audio_dir: Path,
    logs_dir: Path,
) -> None:
    settings = get_settings()
    batch_path, result_path, progress_path = _prepare_batch_files(segments, audio_dir, logs_dir)
    runner_path = (
        Path(__file__).parents[2] / "integrations" / "tts" / "cosyvoice_runner.py"
    ).resolve()
    command = [
        str(settings.cosyvoice_python),
        "-s",
        str(runner_path),
        "--cosyvoice-root",
        str(settings.cosyvoice_root.resolve()),
        "--model-dir",
        str(settings.cosyvoice_model_dir.resolve()),
        "--batch-file",
        str(batch_path),
        "--voice",
        str(reference_audio_path.resolve()),
        "--reference-text",
        voice.reference_text,
        "--result-file",
        str(result_path),
        "--progress-file",
        str(progress_path),
        "--speed",
        str(voice.cosyvoice_speed),
        "--instruction",
        settings.cosyvoice_instruction,
        "--max-attempts",
        str(settings.cosyvoice_max_attempts),
        "--seed-round",
        str(_next_cosyvoice_seed_round(logs_dir)),
        "--min-chars-per-second",
        str(settings.cosyvoice_min_chars_per_second),
        "--duration-slack-seconds",
        str(settings.cosyvoice_duration_slack_seconds),
        "--duration-outlier-ratio",
        str(settings.cosyvoice_duration_outlier_ratio),
    ]
    if settings.cosyvoice_fp16:
        command.append("--fp16")
    if voice.language == "yue-HK":
        command.extend(["--asr-python", sys.executable, "--asr-model-dir", str(CANTONESE_ASR_MODEL_DIR)])
    cosyvoice_cache = PROJECT_MODELS_DIR / "CosyVoice-cache"
    _execute_batch_runner(
        voice.task_id,
        command,
        settings.cosyvoice_root,
        logs_dir,
        result_path,
        "CosyVoice",
        env_overrides={
            "MODELSCOPE_CACHE": str(cosyvoice_cache / "modelscope"),
            "HF_HOME": str(cosyvoice_cache / "huggingface"),
            "NUMBA_CACHE_DIR": str(PROJECT_MODELS_DIR / ".cache" / "cosyvoice" / "numba"),
        },
    )


def _next_cosyvoice_seed_round(logs_dir: Path) -> int:
    """Use archived completed runs to keep retries reproducible but non-repeating."""
    if logs_dir.parent.name == "logs" and logs_dir.name.startswith("tts-"):
        return sum(1 for _ in logs_dir.parent.glob("tts_*.log")) + sum(
            1 for _ in logs_dir.parent.glob("tts-*/tts_batch.json")
        ) - 1  # The current batch file already exists.
    return len(list(logs_dir.glob("tts_*.log")))


def _run_index_tts_batch(
    voice: TTSInput,
    reference_audio_path: Path,
    segments: list[TTSSegment],
    audio_dir: Path,
    logs_dir: Path,
) -> None:
    settings = get_settings()
    batch_path, result_path, progress_path = _prepare_batch_files(segments, audio_dir, logs_dir)
    runner_path = (
        Path(__file__).parents[2] / "integrations" / "tts" / "index_tts_runner.py"
    ).resolve()
    command = [
        str(settings.index_tts_python),
        "-s",
        str(runner_path),
        "--index-root",
        str(settings.index_tts_root.resolve()),
        "--model-dir",
        str(settings.index_tts_model_dir.resolve()),
        "--batch-file",
        str(batch_path),
        "--voice",
        str(reference_audio_path.resolve()),
        "--result-file",
        str(result_path),
        "--progress-file",
        str(progress_path),
        "--max-text-tokens",
        str(settings.index_tts_max_text_tokens_per_sentence),
    ]
    _execute_batch_runner(
        voice.task_id, command, settings.index_tts_root, logs_dir, result_path, "IndexTTS"
    )


def _run_moss_tts_batch(
    voice: TTSInput,
    reference_audio_path: Path,
    segments: list[TTSSegment],
    audio_dir: Path,
    logs_dir: Path,
) -> None:
    settings = get_settings()
    if voice.language != "en-US":
        raise ValueError("MOSS-TTS is configured for English voice profiles")
    batch_path, result_path, progress_path = _prepare_batch_files(segments, audio_dir, logs_dir)
    runner_path = (
        Path(__file__).parents[2] / "integrations" / "tts" / "moss_tts_runner.py"
    ).resolve()
    command = [
        str(settings.moss_tts_python),
        "-s",
        str(runner_path),
        "--moss-root",
        str(settings.moss_tts_root.resolve()),
        "--model-dir",
        str(settings.moss_tts_model_dir.resolve()),
        "--codec-dir",
        str(settings.moss_tts_codec_dir.resolve()),
        "--batch-file",
        str(batch_path),
        "--voice",
        str(reference_audio_path.resolve()),
        "--result-file",
        str(result_path),
        "--progress-file",
        str(progress_path),
        "--device",
        settings.moss_tts_device,
        "--dtype",
        settings.moss_tts_dtype,
        "--max-new-tokens",
        str(settings.moss_tts_max_new_tokens),
    ]
    _execute_batch_runner(
        voice.task_id,
        command,
        settings.moss_tts_root,
        logs_dir,
        result_path,
        "MOSS-TTS",
        env_overrides={
            "HF_MODULES_CACHE": str(PROJECT_MODELS_DIR / ".cache" / "moss_tts" / "modules"),
            "HF_HUB_OFFLINE": "1",
            "HF_HUB_DISABLE_XET": "1",
        },
    )


def _prepare_batch_files(
    segments: list[TTSSegment], audio_dir: Path, logs_dir: Path
) -> tuple[Path, Path, Path]:
    audio_dir = audio_dir.resolve()
    logs_dir = logs_dir.resolve()
    logs_dir.mkdir(parents=True, exist_ok=True)
    batch_path = logs_dir / "tts_batch.json"
    result_path = logs_dir / "tts_results.json"
    progress_path = logs_dir / "tts_progress.json"
    result_path.unlink(missing_ok=True)
    write_json(batch_path, [
        {
            "segment_id": item.segment_id,
            "text": item.text,
            "output_path": str(batch_wav_path(audio_dir, item.segment_id)),
        }
        for item in segments
    ])
    return batch_path, result_path, progress_path


def _execute_batch_runner(
    task_id: str,
    command: list[str],
    cwd: Path,
    logs_dir: Path,
    result_path: Path,
    engine_label: str,
    env_overrides: dict[str, str] | None = None,
) -> None:
    logs_dir = logs_dir.resolve()

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    python = Path(command[0])
    if python.is_relative_to(PROJECT_RUNTIMES_DIR):
        env.pop("PYTHONHOME", None)
        env.pop("PYTHONPATH", None)
        env["PYTHONNOUSERSITE"] = "1"
        library_bin = python.parent / "Library" / "bin"
        if library_bin.is_dir():
            env["PATH"] = os.pathsep.join((str(library_bin), env.get("PATH", "")))
    if env_overrides:
        env.update(env_overrides)
    if current_task_id():
        env["TUBEAIFOLW_TASK_ID"] = current_task_id()
    logger.info("TTS runner started: provider=%s", engine_label)
    result = _run_controlled_process(
        task_id,
        command,
        cwd=cwd.resolve(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        env=env,
    )
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    stdout_log = format_task_log(result.stdout)
    (logs_dir / "tts.log").write_text(stdout_log, encoding="utf-8")
    (logs_dir / f"tts_{timestamp}.log").write_text(stdout_log, encoding="utf-8")
    if result.stderr:
        stderr_log = format_task_log(result.stderr)
        (logs_dir / "error.log").write_text(stderr_log, encoding="utf-8")
        (logs_dir / f"error_{timestamp}.log").write_text(stderr_log, encoding="utf-8")
    logger.info("TTS runner exited: provider=%s returncode=%s", engine_label, result.returncode)
    # Preserve child output before propagating a user pause/cancellation.
    task_control.check_cancelled(task_id)
    if result.returncode != 0 and not result_path.exists():
        message = result.stderr.strip() or result.stdout.strip() or f"{engine_label} batch failed"
        raise RuntimeError(message[-4000:])


def _run_controlled_process(
    task_id: str, command: list[str], **kwargs
) -> subprocess.CompletedProcess:
    if not task_control.status(task_id)["running"]:
        return subprocess.run(command, **kwargs)
    task_control.check_cancelled(task_id)
    kwargs.pop("check", None)
    if kwargs.pop("capture_output", False):
        kwargs["stdout"] = subprocess.PIPE
        kwargs["stderr"] = subprocess.PIPE
    process = subprocess.Popen(command, start_new_session=os.name == "posix", **kwargs)
    task_control.register_process(task_id, process)
    try:
        stdout, stderr = process.communicate()
    finally:
        task_control.unregister_process(task_id, process)
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def _bind_tts_provider_runtimes() -> None:
    """Bind existing local runners behind the executable provider contract."""
    adapters = {
        "tts.qwen3_tts": TTSProviderRuntime(
            required_paths=lambda settings: {
                "QWEN_TTS_ROOT": settings.qwen_tts_root,
                "QWEN_TTS_PYTHON": settings.qwen_tts_python,
                "QWEN_TTS_MODEL_DIR": settings.qwen_tts_model_dir,
            },
            validate_assets=lambda settings, _voice: _validate_qwen_assets(settings),
            synthesize_batch=lambda *args: _run_qwen3_tts_batch(*args),
        ),
        "tts.cosyvoice": TTSProviderRuntime(
            required_paths=lambda settings: {
                "COSYVOICE_ROOT": settings.cosyvoice_root,
                "COSYVOICE_PYTHON": settings.cosyvoice_python,
                "COSYVOICE_MODEL_DIR": settings.cosyvoice_model_dir,
            },
            validate_assets=_validate_cosyvoice_assets,
            synthesize_batch=lambda *args: _run_cosyvoice_batch(*args),
        ),
        "tts.index_tts": TTSProviderRuntime(
            required_paths=lambda settings: {
                "INDEX_TTS_ROOT": settings.index_tts_root,
                "INDEX_TTS_PYTHON": settings.index_tts_python,
                "INDEX_TTS_MODEL_DIR": settings.index_tts_model_dir,
            },
            validate_assets=lambda settings, _voice: _validate_index_assets(settings),
            synthesize_batch=lambda *args: _run_index_tts_batch(*args),
        ),
        "tts.moss_tts": TTSProviderRuntime(
            required_paths=lambda settings: {
                "MOSS_TTS_ROOT": settings.moss_tts_root,
                "MOSS_TTS_PYTHON": settings.moss_tts_python,
                "MOSS_TTS_MODEL_DIR": settings.moss_tts_model_dir,
                "MOSS_TTS_CODEC_DIR": settings.moss_tts_codec_dir,
            },
            validate_assets=lambda settings, _voice: _validate_moss_assets(settings),
            synthesize_batch=lambda *args: _run_moss_tts_batch(*args),
        ),
    }
    for provider_id, runtime in adapters.items():
        provider_registry.bind_runtime(provider_id, runtime)


_bind_tts_provider_runtimes()
