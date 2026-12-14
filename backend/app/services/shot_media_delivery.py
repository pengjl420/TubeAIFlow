import json
import logging
import time
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread

from sqlalchemy import update
from sqlmodel import Session, select

from app.database import begin_immediate, engine
from app.infrastructure import process_runner
from app.infrastructure.atomic_files import atomic_output_path
from app.infrastructure.file_storage import ensure_inside_workspace
from app.infrastructure.ffmpeg import ffmpeg_executable, probe_media, run_ffmpeg, supports_movie_timescale
from app.integrations.tts.runner_io import sha256_file
from app.models.shot_book import BookShot
from app.services.video_resolution import parse_resolution
from app.services.shot_output_paths import book_archive_path
from app.models.shot_image import ShotImageJob, ShotMediaBatch
from app.services.shot_image_queue import image_path, video_record
from app.services.narration.forced_subtitles import audio_duration


logger = logging.getLogger(__name__)
MERGE_FPS = 30
MAX_MISSING_FRAMES = 10


def batch_video_path(batch: ShotMediaBatch) -> Path:
    workspace = Path(batch.workspace)
    if batch.archive_name:
        title = batch.archive_name.rsplit("__", 1)[0]
        return book_archive_path(workspace, batch.archive_name, f"{title}__{batch.id}.mp4")
    return ensure_inside_workspace(workspace / "shot-books" / batch.book_id / "media-batches" / batch.id / "video.mp4",
                                   workspace)


def batch_timing(session: Session, book_id: str, items: list[dict]) -> list[dict]:
    for item in items:
        if "start_ms" in item and "end_ms" in item:
            continue
        shot = session.get(BookShot, (book_id, item["shot_id"]))
        if shot is None:
            raise ValueError(f"镜头 {item['shot_id']} 已删除，旧批次缺少该镜头的时间记录。")
        item.update(start_ms=shot.start_ms, end_ms=shot.end_ms)
    return items


def _frame_at(ms: int) -> int:
    return (ms * MERGE_FPS + 500) // 1000


def merge_timing(items: list[dict]) -> list[int]:
    frames = []
    cursor_ms = 0
    for item in items:
        start, end = item["start_ms"], item["end_ms"]
        next_ms = cursor_ms + end - start
        count = _frame_at(next_ms) - _frame_at(cursor_ms)
        if count <= 0:
            raise ValueError(f"镜头 {item['shot_id']} 的时长不足以在 {MERGE_FPS} fps 下分配一帧。")
        frames.append(count)
        cursor_ms = next_ms
    if not frames:
        raise ValueError("批次中没有可合并镜头。")
    return frames


def batch_narration_path(batch: ShotMediaBatch) -> Path:
    return ensure_inside_workspace(batch_video_path(batch).with_name(f"{batch.id}.narration.wav"), Path(batch.workspace))


def validate_narration(narration: Path, items: list[dict]) -> None:
    cursor = 0
    for item in items:
        if item["start_ms"] != cursor:
            raise ValueError("带旁白的批次需要从 0 开始且连续的完整分镜时间轴。")
        cursor = item["end_ms"]
    if abs(audio_duration(narration) - cursor / 1000) > 1:
        raise ValueError("完整旁白与分镜时间轴的时长相差超过 1 秒。")


def _merge_clips(paths: list[Path], output: Path, process_id: str, *, items: list[dict],
                 narration: Path | None = None) -> int:
    frames = merge_timing(items)
    if narration is not None:
        validate_narration(narration, items)
    first = video_record(paths[0])
    # Older MOV muxers only expose the video track clock. Keep exact frame validation below.
    timescale = ["-video_track_timescale", "90000"]
    if supports_movie_timescale(ffmpeg_executable()) is not False:
        timescale.extend(["-movie_timescale", "90000"])
    width, height = parse_resolution(items[0].get("video_resolution", "")) or tuple(
        (first[axis] + 1) // 2 * 2 for axis in ("width", "height")
    )
    scale = (f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
             f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={MERGE_FPS}")
    with atomic_output_path(output) as temporary, TemporaryDirectory(dir=output.parent) as staging:
        directory = Path(staging)
        manifest_lines = []
        total_frames = 0
        for index, (source, count, item) in enumerate(zip(paths, frames, items, strict=True)):
            process_runner.check_cancelled(process_id)
            name = f"{index:06d}.mov"
            args = ["-nostdin", "-loglevel", "error", "-y", "-i", str(source)]
            video_filter = (f"setpts=PTS-STARTPTS,{scale},tpad=stop_mode=clone:stop={MAX_MISSING_FRAMES},"
                            f"trim=end_frame={count}")
            clip = directory / name
            args += ["-map", "0:v:0", "-an", "-vf", video_filter, "-c:v", "libx264", "-bf", "0",
                     "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                     *timescale, str(clip)]
            run_ffmpeg(args, project_id=process_id)
            if probe_media(clip)["frame_count"] != count:
                raise ValueError(f"镜头 {item['shot_id']} 的归档视频偏短，目标 {count} 帧。请重新生成该镜头的视频。")
            start_us = round(Fraction(total_frames * 1000000, MERGE_FPS))
            total_frames += count
            end_us = round(Fraction(total_frames * 1000000, MERGE_FPS))
            manifest_lines.append(f"file '{name}'\nduration {end_us - start_us}us\n")
        manifest = directory / "clips.ffconcat"
        manifest.write_text("".join(manifest_lines), encoding="ascii")
        args = ["-nostdin", "-loglevel", "error", "-y", "-f", "concat", "-safe", "1", "-i", str(manifest)]
        if narration is not None:
            args += ["-i", str(narration), "-map", "0:v:0", "-map", "1:a:0",
                     "-af", f"apad,atrim=duration={total_frames / MERGE_FPS:.9f}", "-c:a", "aac", "-b:a", "192k"]
        else:
            args += ["-map", "0:v:0", "-an"]
        args += ["-c:v", "copy", "-movflags", "+faststart", str(temporary)]
        run_ffmpeg(args, project_id=process_id)
        result = probe_media(temporary)
        duration = (total_frames * 1000 + MERGE_FPS // 2) // MERGE_FPS
        if (result["frame_count"] != total_frames or not result["time_base"] or
                result["duration_ts"] is None or
                result["duration_ts"] * Fraction(result["time_base"]) != Fraction(total_frames, MERGE_FPS)):
            raise ValueError("合并视频的实际帧数或时长与分镜时间轴不符。")
        if narration is not None and (result["audio_stream_count"] != 1 or result["audio_duration_ms"] is None
                                      or abs(result["audio_duration_ms"] - duration) > 50):
            raise ValueError("成片旁白的音轨或时长校验失败。")
        process_runner.check_cancelled(process_id)
        return duration


def merge_process_id(batch_id: str) -> str:
    return f"shot-media-merge:{batch_id}"


def _process_merge(session: Session, stop: Event | None = None) -> bool:
    begin_immediate(session)
    batch = session.exec(select(ShotMediaBatch).where(
        ShotMediaBatch.status.in_(("merge_pending", "merging")), ShotMediaBatch.paused.is_(False),
    ).order_by(ShotMediaBatch.created_at)).first()
    if batch is None:
        session.rollback()
        return False
    batch_id = batch.id
    process_id = merge_process_id(batch_id)
    batch.status = "merging"
    batch.merge_started_at = time.time()
    process_runner.begin(process_id, "shot_media_merge")
    try:
        if stop and stop.is_set():
            session.rollback()
            return False
        items = batch_timing(session, batch.book_id, json.loads(batch.items_json))
        output = batch_video_path(batch)
        narration_hash = batch.voice_audio_sha256
        narration = batch_narration_path(batch) if narration_hash else None
        batch.items_json = json.dumps(items, ensure_ascii=False)
        session.commit()
        if narration is not None and (not narration.is_file() or sha256_file(narration) != narration_hash):
            raise ValueError("配音快照丢失或已变化，无法合并带旁白的成片。")
        paths = []
        for item in items:
            process_runner.check_cancelled(process_id)
            job = session.get(ShotImageJob, item["video_id"])
            if job is None or job.status != "succeeded":
                raise ValueError(f"镜头 {item['shot_id']} 的归档视频记录缺失。")
            paths.append(image_path(job, "01.mp4"))
        session.rollback()  # Release any read transaction before starting local FFmpeg.
        options = {"narration": narration} if narration is not None else {}
        duration = _merge_clips(paths, output, process_id, items=items, **options)
        status, error = "succeeded", ""
    except process_runner.TaskCancelledError:
        return True
    except ValueError as exc:
        status, error, duration = "merge_failed", str(exc), None
    except (OSError, RuntimeError):
        logger.exception("Unable to merge shot batch %s", batch_id)
        status, error, duration = "merge_failed", "视频合并失败，请检查镜头 MP4、FFmpeg 和输出目录后重试。", None
    finally:
        process_runner.finish(process_id)
    session.exec(update(ShotMediaBatch).where(
        ShotMediaBatch.id == batch_id, ShotMediaBatch.status == "merging",
    ).values(status=status, duration_ms=duration, error=error, finished_at=time.time()))
    session.commit()
    return True


def start_worker() -> tuple[Event, Thread]:
    stop = Event()

    def run() -> None:
        while not stop.is_set():
            try:
                with Session(engine) as session:
                    if _process_merge(session, stop):
                        continue
            except Exception:
                logger.exception("Shot video merge worker iteration failed")
            stop.wait(1)

    worker = Thread(target=run, name="shot-video-merge", daemon=True)
    worker.start()
    return stop, worker
