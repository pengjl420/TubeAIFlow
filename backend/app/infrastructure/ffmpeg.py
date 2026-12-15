import errno
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from collections import deque
from pathlib import Path

from app.config import get_settings
from app.infrastructure import process_runner as task_control


logger = logging.getLogger(__name__)


def supports_movie_timescale(executable: str | Path) -> bool | None:
    """Inspect the MOV muxer directly, including builds without a version number."""
    try:
        result = subprocess.run(
            [str(executable), "-hide_banner", "-h", "muxer=mov"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode or "-video_track_timescale" not in result.stdout:
        return None
    return "-movie_timescale" in result.stdout


def run_ffmpeg(args: list[str], project_id: str | None = None, *, monitor_directory: Path | None = None) -> None:
    settings = get_settings()
    command = [_resolve_tool(settings.ffmpeg_path), *args]
    try:
        if not project_id:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            if result.returncode != 0:
                logger.error("FFmpeg failed: %s", result.stderr)
                raise RuntimeError(result.stderr.strip() or "FFmpeg command failed")
            return
        if monitor_directory is not None:
            command[1:1] = ["-nostats", "-progress", "pipe:1"]
        process = subprocess.Popen(
            command, start_new_session=os.name == "posix",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"FFmpeg executable was not found: {command[0]}") from exc
    task_control.register_process(project_id, process)
    try:
        if monitor_directory is not None:
            stderr = _wait_for_export(process, monitor_directory, Path(args[-1]) if args[-1] != "-" else None)
        else:
            _, stderr = process.communicate()
    finally:
        task_control.unregister_process(project_id, process)
    task_control.check_cancelled(project_id)
    if process.returncode != 0:
        logger.error("FFmpeg failed: %s", stderr)
        if monitor_directory is not None:
            for marker, code in (("no space left", errno.ENOSPC), ("file too large", errno.EFBIG),
                                 ("permission denied", errno.EACCES), ("input/output error", errno.EIO)):
                if marker in stderr.lower():
                    raise OSError(code, os.strerror(code))
        raise RuntimeError(stderr.strip() or "FFmpeg command failed")


class ExportStalled(TimeoutError):
    """FFmpeg stopped advancing during local export."""


def _wait_for_export(process, directory: Path, output: Path | None, *, idle_timeout=300) -> str:
    last_change = time.monotonic()
    errors = deque(maxlen=64)

    def read_progress():
        nonlocal last_change
        previous = {}
        with process.stdout as stream:
            for line in stream:
                key, _, value = line.strip().partition("=")
                if key in {"frame", "out_time_us", "total_size"} and previous.get(key) != value:
                    previous[key] = value
                    last_change = time.monotonic()

    def read_errors():
        with process.stderr as stream:
            for line in stream:
                errors.append(line[-2048:])

    readers = [threading.Thread(target=target, daemon=True) for target in (read_progress, read_errors)]
    for reader in readers:
        reader.start()
    last_write = None
    try:
        while True:
            try:
                process.wait(timeout=min(2, idle_timeout))
                break
            except subprocess.TimeoutExpired:
                if shutil.disk_usage(directory).free < 512 << 20:
                    raise OSError(errno.ENOSPC, "Insufficient free space during export")
                # faststart can keep rewriting a large MP4 after the last encoded frame.
                if output is not None:
                    try:
                        info = output.stat()
                        current = (info.st_size, info.st_mtime_ns)
                        if current != last_write:
                            last_change = time.monotonic()
                            last_write = current
                    except FileNotFoundError:
                        pass
                if time.monotonic() - last_change >= idle_timeout:
                    raise ExportStalled("FFmpeg export stalled")
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        for reader in readers:
            reader.join()
    return "".join(errors)


def probe_duration(audio_path: Path) -> float:
    settings = get_settings()
    command = [
        _resolve_tool(settings.ffprobe_path),
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "json",
        str(audio_path),
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"ffprobe executable was not found: {command[0]}") from exc
    if result.returncode != 0:
        logger.error("ffprobe failed for %s: %s", audio_path, result.stderr)
        raise RuntimeError(result.stderr.strip() or "ffprobe command failed")
    data = json.loads(result.stdout)
    return float(data["format"]["duration"])


def detect_silence_intervals(
    audio_path: Path,
    *,
    noise_db: float = -35,
    minimum_duration: float = 0.35,
) -> list[tuple[float, float]]:
    """Return complete silence intervals without decoding audio in business services."""
    settings = get_settings()
    command = [
        _resolve_tool(settings.ffmpeg_path),
        "-hide_banner",
        "-nostats",
        "-i",
        str(audio_path),
        "-af",
        f"silencedetect=noise={noise_db}dB:d={minimum_duration}",
        "-f",
        "null",
        "-",
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"FFmpeg executable was not found: {command[0]}") from exc
    if result.returncode != 0:
        logger.error("FFmpeg silence detection failed for %s: %s", audio_path, result.stderr)
        raise RuntimeError(result.stderr.strip() or "FFmpeg silence detection failed")

    starts = [float(value) for value in re.findall(r"silence_start:\s*([0-9.]+)", result.stderr)]
    ends = [float(value) for value in re.findall(r"silence_end:\s*([0-9.]+)", result.stderr)]
    intervals = []
    end_index = 0
    for start in starts:
        while end_index < len(ends) and ends[end_index] < start:
            end_index += 1
        if end_index >= len(ends):
            break
        intervals.append((start, ends[end_index]))
        end_index += 1
    return intervals


def analyze_audio_quality(audio_path: Path, project_id: str | None = None) -> dict:
    """Measure loudness peaks and long silence without loading audio into memory."""
    stderr = _run_ffmpeg_analysis(
        [
            "-hide_banner",
            "-nostats",
            "-i",
            str(audio_path),
            "-af",
            "volumedetect,silencedetect=noise=-35dB:d=2",
            "-f",
            "null",
            "-",
        ],
        project_id,
    )
    mean_match = re.search(r"mean_volume:\s*(-?(?:inf|[0-9.]+))\s*dB", stderr)
    max_match = re.search(r"max_volume:\s*(-?(?:inf|[0-9.]+))\s*dB", stderr)
    starts = [float(value) for value in re.findall(r"silence_start:\s*([0-9.]+)", stderr)]
    ends = [float(value) for value in re.findall(r"silence_end:\s*([0-9.]+)", stderr)]
    return {
        "mean_volume_db": _parse_db(mean_match.group(1)) if mean_match else None,
        "max_volume_db": _parse_db(max_match.group(1)) if max_match else None,
        "silence_intervals": [
            {"start": start, "end": end, "duration": end - start}
            for start, end in zip(starts, ends, strict=False)
            if end >= start
        ],
    }


def detect_video_anomalies(video_path: Path, project_id: str | None = None) -> dict:
    """Detect sustained black and frozen ranges using streaming FFmpeg filters."""
    stderr = _run_ffmpeg_analysis(
        [
            "-hide_banner",
            "-nostats",
            "-i",
            str(video_path),
            "-an",
            "-vf",
            "blackdetect=d=1:pix_th=0.10,freezedetect=n=-50dB:d=3",
            "-f",
            "null",
            "-",
        ],
        project_id,
    )
    black = [
        {"start": float(start), "end": float(end), "duration": float(duration)}
        for start, end, duration in re.findall(
            r"black_start:([0-9.]+)\s+black_end:([0-9.]+)\s+black_duration:([0-9.]+)",
            stderr,
        )
    ]
    freeze_starts = [float(value) for value in re.findall(r"freeze_start:\s*([0-9.]+)", stderr)]
    freeze_ends = [float(value) for value in re.findall(r"freeze_end:\s*([0-9.]+)", stderr)]
    frozen = [
        {"start": start, "end": end, "duration": end - start}
        for start, end in zip(freeze_starts, freeze_ends, strict=False)
        if end >= start
    ]
    return {"black_intervals": black, "freeze_intervals": frozen}


def _run_ffmpeg_analysis(args: list[str], project_id: str | None) -> str:
    settings = get_settings()
    command = [_resolve_tool(settings.ffmpeg_path), *args]
    try:
        process = subprocess.Popen(
            command, start_new_session=os.name == "posix",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"FFmpeg executable was not found: {command[0]}") from exc
    if project_id:
        task_control.register_process(project_id, process)
    try:
        _stdout, stderr = process.communicate()
    finally:
        if project_id:
            task_control.unregister_process(project_id, process)
    if project_id:
        task_control.check_cancelled(project_id)
    if process.returncode != 0:
        raise RuntimeError(stderr.strip() or "FFmpeg analysis failed")
    return stderr


def _parse_db(value: str) -> float:
    return float("-inf") if value.lower() == "-inf" else float(value)


def probe_media(media_path: Path, *, timeout: float | None = None) -> dict:
    """Read stable container and primary-video metadata with ffprobe."""
    settings = get_settings()
    command = [
        _resolve_tool(settings.ffprobe_path),
        "-v",
        "error",
        "-show_entries",
        "format=duration,format_name:stream=index,codec_type,codec_name,width,height,"
        "sample_aspect_ratio,display_aspect_ratio,pix_fmt,r_frame_rate,avg_frame_rate,"
        "time_base,duration,duration_ts,nb_frames",
        "-of",
        "json",
        str(media_path),
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"ffprobe executable was not found: {command[0]}") from exc
    if result.returncode != 0:
        logger.error("ffprobe failed for %s: %s", media_path, result.stderr)
        raise RuntimeError(result.stderr.strip() or "ffprobe command failed")

    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    video_streams = [stream for stream in streams if stream.get("codec_type") == "video"]
    audio_streams = [stream for stream in streams if stream.get("codec_type") == "audio"]
    video_stream = next(
        iter(video_streams),
        {},
    )
    raw_duration = data.get("format", {}).get("duration")
    frame_rate = video_stream.get("avg_frame_rate") or video_stream.get("r_frame_rate")
    audio_duration = audio_streams[0].get("duration") if audio_streams else None
    return {
        "duration_ms": round(float(raw_duration) * 1000) if raw_duration else None,
        "width": video_stream.get("width"),
        "height": video_stream.get("height"),
        "sample_aspect_ratio": video_stream.get("sample_aspect_ratio"),
        "display_aspect_ratio": video_stream.get("display_aspect_ratio"),
        "codec_name": video_stream.get("codec_name"),
        "pixel_format": video_stream.get("pix_fmt"),
        "frame_rate": frame_rate,
        "frame_rate_value": _parse_frame_rate(frame_rate),
        "time_base": video_stream.get("time_base"),
        "duration_ts": _parse_optional_int(video_stream.get("duration_ts")),
        "frame_count": _parse_optional_int(video_stream.get("nb_frames")),
        "video_stream_count": len(video_streams),
        "audio_stream_count": len(audio_streams),
        "audio_duration_ms": round(float(audio_duration) * 1000) if audio_duration not in (None, "N/A") else None,
        "format_name": data.get("format", {}).get("format_name"),
    }


def _parse_frame_rate(value: str | None) -> float | None:
    if not value:
        return None
    numerator, separator, denominator = value.partition("/")
    try:
        if not separator:
            return float(numerator)
        divisor = float(denominator)
        return float(numerator) / divisor if divisor else None
    except ValueError:
        return None


def _parse_optional_int(value: str | int | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _resolve_tool(configured: str) -> str:
    from app.infrastructure.platform_support import MAC, find_tool
    if MAC:
        return find_tool(configured) or configured
    configured_path = Path(configured)
    if _path_is_file(configured_path):
        return str(configured_path)

    executable_name = configured_path.name or configured
    found = shutil.which(executable_name)
    if found:
        return found

    # An installed FFmpeg version can change while the persisted setting still
    # points at the previous version. Discover another complete local install
    # before failing the render.
    install_root = get_settings().workspace_dir / "tools" / "ffmpeg" / "windows-x64"
    candidates = sorted(
        install_root.glob(f"*/bin/{executable_name}"),
        key=lambda path: path.parent.parent.name,
        reverse=True,
    )
    for candidate in candidates:
        if _path_is_file(candidate):
            return str(candidate.resolve())

    return str(configured_path) if configured_path.is_absolute() else configured


def ensure_ffmpeg_available() -> None:
    """Fail before an expensive workflow when FFmpeg tools are unavailable."""
    settings = get_settings()
    missing = []
    for label, configured in (
        ("FFmpeg", settings.ffmpeg_path),
        ("ffprobe", settings.ffprobe_path),
    ):
        resolved = _resolve_tool(configured)
        if shutil.which(resolved) is None and (os.name == "posix" or not _path_is_file(Path(resolved))):
            missing.append(f"{label}: {resolved}")
    if missing:
        raise RuntimeError(
            "Video/audio generation requires installed FFmpeg tools; missing " + ", ".join(missing)
        )


def ffmpeg_executable() -> str:
    resolved = _resolve_tool(get_settings().ffmpeg_path)
    path = Path(resolved)
    return str(path.resolve()) if path.is_absolute() or _path_is_file(path) else resolved


def _path_is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def media_rows(path: Path, entries: str, project_id: str, *, video_only=False, idle_timeout=60):
    """Stream ffprobe rows without buffering an entire feature-length packet list."""
    command = [_resolve_tool(get_settings().ffprobe_path), "-v", "error", "-protocol_whitelist", "file"]
    if video_only:
        command += ["-select_streams", "v:0"]
    command += ["-show_data_hash", "sha256", "-show_entries", entries, "-of", "compact", str(path)]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          start_new_session=os.name == "posix",
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        stopped = threading.Event()
        expired = threading.Event()
        last_row = time.monotonic()

        def watchdog():
            while not stopped.wait(min(1, idle_timeout)):
                if time.monotonic() - last_row >= idle_timeout:
                    if proc.poll() is None:
                        expired.set()
                        proc.kill()
                    return

        monitor = threading.Thread(target=watchdog, daemon=True)
        monitor.start()
        try:
            task_control.register_process(project_id, proc)
            for line in proc.stdout:
                last_row = time.monotonic()
                task_control.check_cancelled(project_id)
                kind, *fields = line.decode("utf-8", "replace").strip().split("|")
                yield kind, dict(field.split("=", 1) for field in fields)
            task_control.check_cancelled(project_id)
            try:
                code = proc.wait(timeout=5)
            except subprocess.TimeoutExpired as exc:
                raise TimeoutError(errno.ETIMEDOUT, "ffprobe exit timeout") from exc
            task_control.check_cancelled(project_id)
            if expired.is_set():
                raise TimeoutError(errno.ETIMEDOUT, "ffprobe idle timeout")
            if code:
                raise ValueError("无法验证视频时间戳。")
        finally:
            stopped.set()
            monitor.join()
            if proc.poll() is None:
                proc.kill()
            task_control.unregister_process(project_id, proc)
