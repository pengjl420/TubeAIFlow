import json
import logging
import time
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread

from sqlalchemy import update
from sqlmodel import Session, select

from app.database import engine
from app.infrastructure import process_runner
from app.infrastructure.atomic_files import atomic_output_path
from app.infrastructure.file_storage import ensure_inside_workspace
from app.infrastructure.ffmpeg import probe_media, run_ffmpeg
from app.models.shot_book import BookShot
from app.services.shot_output_paths import book_archive_path
from app.models.shot_image import ShotImageJob, ShotMediaBatch
from app.services.shot_image_queue import image_path, video_record


logger = logging.getLogger(__name__)
MERGE_FPS = 30
MAX_MISSING_FRAMES = 10
MAX_NARRATION_TAIL_MS = 1000


def batch_video_path(batch: ShotMediaBatch) -> Path:
    workspace = Path(batch.workspace)
    if batch.archive_name:
        title = batch.archive_name.rsplit("__", 1)[0]
        return book_archive_path(workspace, batch.archive_name, f"{title}__{batch.id}.mp4")
    return ensure_inside_workspace(workspace / "shot-books" / batch.book_id / "media-batches" / batch.id / "video.mp4",
                                   workspace)


def narration_directory(workspace: Path, book_id: str, archive_name: str) -> Path:
    if archive_name:
        return book_archive_path(workspace, archive_name, "旁白")
    return ensure_inside_workspace(workspace / "shot-books" / book_id / "narration", workspace)


def narration_path(batch: ShotMediaBatch) -> Path:
    workspace = Path(batch.workspace)
    identifier = batch.narration_id
    if len(identifier) == 10:
        directory = narration_directory(workspace, batch.book_id, batch.archive_name)
        matches = list(directory.glob(f"{identifier}__*"))
        if len(matches) == 1:
            return ensure_inside_workspace(matches[0], directory)
        raise ValueError("配音文件已丢失或存在同名文件，请重新上传。")
    directory = narration_directory(workspace, batch.book_id, "")
    return ensure_inside_workspace(directory / identifier, directory)


def narration_duration(path: Path) -> int:
    if not path.is_file():
        raise ValueError("配音文件已丢失，请重新上传。")
    media = probe_media(path)
    duration = media["audio_duration_ms"] or media["duration_ms"]
    if media["audio_stream_count"] != 1 or media["video_stream_count"] or not duration or duration <= 0:
        raise ValueError("请选择包含一条有效音轨的纯音频文件。")
    return duration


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


def merge_timing(items: list[dict], audio_ms: int | None = None) -> tuple[list[int], int]:
    frames = []
    cursor_ms = 0
    for item in items:
        start, end = item["start_ms"], item["end_ms"]
        if audio_ms is not None and start != cursor_ms:
            raise ValueError(f"镜头 {item['shot_id']} 的起点与上一切点不连续，请核对整片分镜时间轴。")
        next_ms = cursor_ms + end - start
        count = _frame_at(next_ms) - _frame_at(cursor_ms)
        if count <= 0:
            raise ValueError(f"镜头 {item['shot_id']} 的时长不足以在 {MERGE_FPS} fps 下分配一帧。")
        frames.append(count)
        cursor_ms = next_ms
    if not frames:
        raise ValueError("批次中没有可合并镜头。")
    if audio_ms is None:
        return frames, 0
    if (audio_ms - cursor_ms > MAX_NARRATION_TAIL_MS or
            (cursor_ms - audio_ms) * MERGE_FPS > 1000):
        raise ValueError(f"配音时长 {audio_ms} ms 与分镜结束时间 {cursor_ms} ms 差异过大，请核对配音和分镜。")
    tail_frames = _frame_at(audio_ms) - _frame_at(cursor_ms)
    if tail_frames < 0:
        if frames[-1] + tail_frames <= 0:
            raise ValueError("配音结束过早，末镜不足一帧，请核对配音和分镜。")
        frames[-1] += tail_frames
        tail_frames = 0
    return frames, tail_frames


def _merge_clips(paths: list[Path], output: Path, process_id: str, *, items: list[dict],
                 narration: Path | None = None) -> int:
    audio_ms = narration_duration(narration) if narration is not None else None
    frames, tail_frames = merge_timing(items, audio_ms)
    first = video_record(paths[0])
    width, height = ((first[axis] + 1) // 2 * 2 for axis in ("width", "height"))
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
            tail = tail_frames if index == len(paths) - 1 else 0
            if tail:
                video_filter += f",tpad=stop_mode=clone:stop={tail}"
            if narration is None:
                has_audio = probe_media(source)["audio_stream_count"] > 0
                if not has_audio:
                    args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
                samples = count * (48000 // MERGE_FPS)
                args += ["-map", "0:a:0" if has_audio else "1:a:0", "-af",
                         f"asetpts=PTS-STARTPTS,aresample=48000,apad,atrim=end_sample={samples}",
                         "-c:a", "pcm_s16le", "-ac", "2"]
            clip = directory / name
            args += ["-map", "0:v:0", "-vf", video_filter, "-c:v", "libx264", "-bf", "0",
                     "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                     "-video_track_timescale", "90000", "-movie_timescale", "90000", str(clip)]
            run_ffmpeg(args, project_id=process_id)
            if probe_media(clip)["frame_count"] != count + tail:
                raise ValueError(f"镜头 {item['shot_id']} 的归档视频偏短，目标 {count} 帧。请重新生成该镜头的视频。")
            start_us = round(Fraction(total_frames * 1000000, MERGE_FPS))
            total_frames += count + tail
            end_us = round(Fraction(total_frames * 1000000, MERGE_FPS))
            manifest_lines.append(f"file '{name}'\nduration {end_us - start_us}us\n")
        manifest = directory / "clips.ffconcat"
        manifest.write_text("".join(manifest_lines), encoding="ascii")
        args = ["-nostdin", "-loglevel", "error", "-y", "-f", "concat", "-safe", "1", "-i", str(manifest)]
        if narration is not None:
            args += ["-i", str(narration), "-af", "asetpts=PTS-STARTPTS"]
        args += ["-map", "0:v:0", "-map", "1:a:0" if narration is not None else "0:a:0",
                 "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(temporary)]
        run_ffmpeg(args, project_id=process_id)
        result = probe_media(temporary)
        duration = (total_frames * 1000 + MERGE_FPS // 2) // MERGE_FPS
        if (result["frame_count"] != total_frames or not result["time_base"] or
                result["duration_ts"] is None or
                result["duration_ts"] * Fraction(result["time_base"]) != Fraction(total_frames, MERGE_FPS)):
            raise ValueError("合并视频的实际帧数或时长与分镜时间轴不符。")
        if audio_ms is not None and (result["audio_duration_ms"] is None or
                                     abs(result["audio_duration_ms"] - audio_ms) > 34):
            raise ValueError("成片音轨时长与上传的完整配音不符。")
        process_runner.check_cancelled(process_id)
        return duration


def merge_process_id(batch_id: str) -> str:
    return f"shot-media-merge:{batch_id}"


def _process_merge(session: Session) -> bool:
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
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
        items = batch_timing(session, batch.book_id, json.loads(batch.items_json))
        output = batch_video_path(batch)
        narration = (narration_path(batch)
                     if batch.narration_id else None)
        batch.items_json = json.dumps(items, ensure_ascii=False)
        session.commit()
        paths = []
        for item in items:
            process_runner.check_cancelled(process_id)
            job = session.get(ShotImageJob, item["video_id"])
            if job is None or job.status != "succeeded":
                raise ValueError(f"镜头 {item['shot_id']} 的归档视频记录缺失。")
            paths.append(image_path(job, "01.mp4"))
        session.rollback()  # Release any read transaction before starting local FFmpeg.
        duration = _merge_clips(paths, output, process_id, items=items, narration=narration)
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
                    if _process_merge(session):
                        continue
            except Exception:
                logger.exception("Shot video merge worker iteration failed")
            stop.wait(1)

    worker = Thread(target=run, name="shot-video-merge", daemon=True)
    worker.start()
    return stop, worker
