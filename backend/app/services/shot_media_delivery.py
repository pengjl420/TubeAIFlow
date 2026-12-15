import errno
from contextlib import nullcontext
import json
import logging
import subprocess
import time
from fractions import Fraction
from pathlib import Path
from threading import Event, Thread

from sqlalchemy import delete, update
from sqlmodel import Session, select

from app.database import begin_immediate, engine
from app.infrastructure import process_runner
from app.infrastructure.atomic_files import atomic_output_path, write_json_atomic, write_text_atomic
from app.infrastructure.file_storage import ensure_inside_workspace
from app.infrastructure.ffmpeg import ExportStalled, ffmpeg_executable, probe_media, run_ffmpeg, supports_movie_timescale
from app.models.shot_book import BookShot
from app.services import shot_export
from app.services.video_resolution import parse_resolution
from app.models.shot_image import PendingExportCleanup, ShotImageJob, ShotMediaBatch
from app.services.shot_image_queue import image_path, video_record
from app.services.narration.forced_subtitles import audio_duration


logger = logging.getLogger(__name__)
MERGE_FPS = 30
MAX_MISSING_FRAMES = 10


def batch_video_path(batch: ShotMediaBatch | PendingExportCleanup) -> Path:
    # Keep the original batch-specific name. Resolving an output symlink first
    # would give this batch ownership of a different batch's cache and partials.
    if not batch.workspace:
        raise ValueError("批次归档目录缺失。")
    path = Path(batch.workspace).resolve() / "shot-books"
    if batch.archive_name:
        title = batch.archive_name.rsplit("__", 1)[0]
        parts = (batch.archive_name, f"{title}__{batch.id}.mp4")
    else:
        parts = (batch.book_id, "media-batches", batch.id, "video.mp4")
    for part in parts:
        if not part or part in (".", "..") or Path(part).name != part or shot_export.redirected(path):
            raise ValueError("批次归档路径无效或已重定向。")
        path /= part
    if shot_export.redirected(path):
        raise ValueError("成片路径已重定向，请检查归档文件。")
    return path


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
                 narration: Path | None = None, low_cpu: bool | None = None,
                 expected_voice_hash: str | None = None) -> int:
    frames = merge_timing(items)
    if narration is not None:
        validate_narration(narration, items)
    inputs = shot_export.ExportInputs(process_id)
    voice_hash = inputs.capture(narration) if narration else None
    if expected_voice_hash and voice_hash != expected_voice_hash:
        raise shot_export.InputChanged("配音快照丢失或已变化，无法合并带旁白的成片。")
    inputs.capture(paths[0])
    first = video_record(paths[0], timeout=60)
    # Older MOV muxers only expose the video track clock. Keep exact frame validation below.
    timescale = ["-video_track_timescale", "90000"]
    if supports_movie_timescale(ffmpeg_executable()) is not False:
        timescale.extend(["-movie_timescale", "90000"])
    width, height = parse_resolution(items[0].get("video_resolution", "")) or tuple(
        (first[axis] + 1) // 2 * 2 for axis in ("width", "height")
    )
    scale = (f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
             f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={MERGE_FPS}")
    cache = export_cache_dir(output)
    if shot_export.redirected(cache):
        raise ValueError("导出缓存目录不能是符号链接或目录联接。")
    cache.mkdir(parents=True, exist_ok=True)
    shot_export.clear_interrupted(cache, output, process_id)
    audio_bytes = sum(frames) * 800 if narration else 0
    sizes = [p.stat().st_size for p in paths]
    hashes = []
    for index, path in enumerate(paths):
        process_runner.check_cancelled(process_id)
        shot_export.progress[process_id] = f"核对素材 {index + 1}/{len(paths)}"
        hashes.append(inputs.capture(path))
    receipt = cache / "published.json"
    executable = Path(ffmpeg_executable())
    build = shot_export.build_digest(executable, process_id)
    low = bool(items[0].get("low_cpu")) if low_cpu is None else low_cpu
    # The low-CPU preset is unchanged. Normal exports now let x264 size its pool.
    profile = [2 if low else 3, build, scale, timescale, MAX_MISSING_FRAMES]
    keys = [shot_export.digest([*profile, count, low, source_hash])
            for count, source_hash in zip(frames, hashes, strict=True)]
    batch_key = shot_export.digest([3, keys, voice_hash])
    if output.is_file() and shot_export.verified(output, batch_key, process_id, receipt):
        inputs.check_all()
        shot_export.decisions[process_id] = ("recovered", "已验证上次发布的成片，无需重新编码")
        return (sum(frames) * 1000 + MERGE_FPS // 2) // MERGE_FPS
    # Allow for MP4 packet tables, AAC packetization and container headers.
    mux_margin = 65536 + sum(frames) * (64 if narration else 32)
    overhead = audio_bytes + mux_margin
    estimate = sum(sizes) + overhead
    with shot_export.staging_directory(cache) as directory:
        reason = ""
        baseline = None
        admitted = set()
        for index, (source, count) in enumerate(zip(paths, frames, strict=True)):
            process_runner.check_cancelled(process_id)
            shot_export.progress[process_id] = f"检查镜头 {index + 1}/{len(paths)}"
            linked = directory / f"{index:06d}.mp4"
            try:
                linked.hardlink_to(source.resolve(strict=True))
            except OSError:
                reason = f"第 {index + 1} 镜无法建立硬链接"
                logger.info("Hard link unavailable at shot %s", index + 1)
                break
            identity = (hashes[index], count)
            if identity in admitted:
                continue
            reasons = []
            signature = shot_export.signature(linked, count, width, height, process_id, reasons=reasons)
            if not signature or (baseline and baseline != signature):
                detail = reasons[0] if reasons else "与前序镜头编码参数不一致"
                reason = f"第 {index + 1} 镜 · {detail}"
                logger.info("Standardizing batch at incompatible shot %s", index + 1)
                break
            admitted.add(identity)
            baseline = signature
        else:
            try:
                shot_export.check_file_limit(cache, estimate)
                shot_export.check_space(cache, estimate)
                shot_export.decisions[process_id] = ("copy", "")
                return _publish(directory, "mp4", output, process_id, frames, narration, receipt, batch_key, low, inputs)
            except (process_runner.TaskCancelledError, shot_export.InputChanged):
                raise
            except OSError as exc:
                if exc.errno not in (errno.EFBIG, errno.ENOSPC):
                    raise
                # The partial MP4 is gone. Recheck space before trying smaller clips.
                shot_export.check_space(cache, overhead)
                reason = "直拼写入超出可用空间或单文件限制"
                logger.info("Direct export hit storage limit, trying normalized clips")
            except shot_export.ExportLimitError as exc:
                reason = str(exc)
                logger.info("Direct export exceeds estimated storage limits, trying normalized clips")
            except (RuntimeError, ValueError):
                reason = "直拼封装或成片校验未通过"
                logger.info("Direct mux or validation failed, trying normalized clips", exc_info=True)

    shot_export.decisions[process_id] = ("transcode", reason)
    clips = []
    missing = []
    ready = 0
    for index, key in enumerate(keys):
        process_runner.check_cancelled(process_id)
        shot_export.progress[process_id] = f"校验缓存 {index + 1}/{len(paths)}"
        clip = cache / f"{index:06d}.mov"
        hit = shot_export.verified(clip, key, process_id, inputs=inputs)
        clips.append((clip, key, hit))
        if hit:
            ready += clip.stat().st_size
        else:
            shot_export.discard_obsolete(clip, key)
            missing.append(index)
    # Only known bytes can block a job. Sample across the timeline for an advisory projection.
    shot_export.check_space(cache, ready + overhead)
    remaining = sum(frames[i] for i in missing)
    reused = len(clips) - len(missing)
    samples = list(dict.fromkeys([missing[0], missing[len(missing) // 2], missing[-1]])) if missing else []
    order = samples + [i for i in missing if i not in samples]
    encoded_bytes = encoded_frames = 0
    for done, index in enumerate(order, 1):
        process_runner.check_cancelled(process_id)
        clip, key, _ = clips[index]
        shot_export.progress[process_id] = f"标准化 {done}/{len(order)}，复用 {reused} 镜"
        count = frames[index]
        video_filter = (f"setpts=PTS-STARTPTS,{scale},tpad=stop_mode=clone:stop={MAX_MISSING_FRAMES},"
                        f"trim=end_frame={count}")
        inputs.check(paths[index])
        with atomic_output_path(clip) as part:
            args = ["-nostdin", "-loglevel", "error", "-y", "-xerror", "-err_detect", "explode", "-filter_threads", "1",
                    "-threads", "1" if low else "2", "-i", str(paths[index]),
                    "-map", "0:v:0", "-an", "-vf", video_filter, "-c:v", "libx264", "-bf", "0",
                    "-threads", "2" if low else "0", "-preset", "veryfast", "-crf", "18",
                    "-pix_fmt", "yuv420p", *timescale, str(part)]
            try:
                run_ffmpeg(args, project_id=process_id, monitor_directory=cache)
            except process_runner.TaskCancelledError:
                raise
            except RuntimeError as exc:
                detail = str(exc).lower()
                if any(word in detail for word in ("unknown encoder", "decoder not found", "no such filter", "unrecognized option")):
                    raise ValueError("FFmpeg 缺少所需编解码器或滤镜，请检查安装版本。") from exc
                if any(word in detail for word in ("invalid data", "error while decoding", "corrupt", "invalid nal")):
                    raise ValueError(f"镜头 {items[index]['shot_id']} 解码失败，请检查归档视频是否完整。") from exc
                raise ValueError(f"镜头 {items[index]['shot_id']} 转码失败，请检查源视频、磁盘及 FFmpeg。") from exc
            stamp = inputs.stamp(part)
            inputs.verify(paths[index])
            if probe_media(part, timeout=60)["frame_count"] != count:
                raise ValueError(f"镜头 {items[index]['shot_id']} 的归档视频偏短，目标 {count} 帧。请重新生成该镜头的视频。")
            checksum = shot_export.file_hash(part, process_id)
        inputs.track_clip(clip, checksum, stamp)
        write_json_atomic(clip.with_suffix(".json"), {"key": key, "sha256": checksum})
        encoded_bytes += clip.stat().st_size
        encoded_frames += count
        remaining -= count
        required = ready + encoded_bytes + overhead
        shot_export.check_space(cache, required)
        if done >= len(samples):
            shot_export.update_forecast(cache, process_id, required, remaining, encoded_bytes, encoded_frames)
    shot_export.check_file_limit(cache, ready + encoded_bytes + overhead)
    return _publish(cache, "mov", output, process_id, frames, narration, receipt, batch_key, low, inputs)


def export_cache_dir(output: Path) -> Path:
    if shot_export.redirected(output):
        raise ValueError("成片路径已重定向，无法访问转码缓存。")
    return output.parent / (".merge-" + shot_export.digest(output.name)[:24])


def cleanup_export(output: Path, batch_id: str, partials: shot_export.PartialIndex | None = None) -> bool:
    with shot_export.claim_cleanup(batch_id) as acquired:
        if not acquired:
            return False
        if shot_export.redirected(output):
            raise ValueError("成片路径已重定向，无法清理缓存。")
        if partials is not None:
            partials.remove(output)
        return _remove_export(output, scan_output=partials is None)


def _remove_export(output: Path, *, scan_output: bool = True) -> bool:
    try:
        shot_export.remove_cache(export_cache_dir(output), output if scan_output else None)
        return True
    except (OSError, ValueError, RuntimeError):
        logger.warning("Unable to clean export cache for %s", output.name, exc_info=True)
        return False


def retry_abandoned(session: Session, ids: list[str] | None = None) -> int:
    """Forget a deletion receipt only after successful cleanup, outside the write lock."""
    query = select(PendingExportCleanup)
    if ids is not None:
        query = query.where(PendingExportCleanup.id.in_(ids))
    pending = [row.model_copy() for row in session.exec(query)]
    session.rollback()
    partials = shot_export.PartialIndex()
    done = []
    for row in pending:
        if process_runner.status(merge_process_id(row.id))["running"]:
            continue
        try:
            if not Path(row.workspace).is_dir():
                raise OSError("Archive workspace unavailable")
            if cleanup_export(batch_video_path(row), row.id, partials):
                done.append(row.id)
        except (ValueError, OSError, RuntimeError):
            logger.warning("Unable to clean deleted batch %s", row.id, exc_info=True)
    if done:
        session.exec(delete(PendingExportCleanup).where(PendingExportCleanup.id.in_(done)))
        session.commit()
    return len(pending) - len(done)


def _publish(directory, suffix, output, process_id, frames, narration, receipt, batch_key, low, inputs):
    shot_export.progress[process_id] = "极速拼接" if suffix == "mp4" else "封装成片"
    inputs.check_all()
    with atomic_output_path(output, publish_guard=process_runner.publication_guard(process_id)) as temporary:
        manifest_lines = []
        total_frames = 0
        for index, count in enumerate(frames):
            name = f"{index:06d}.{suffix}"
            start_us = round(Fraction(total_frames * 1000000, MERGE_FPS))
            total_frames += count
            end_us = round(Fraction(total_frames * 1000000, MERGE_FPS))
            manifest_lines.append(f"file '{name}'\nduration {end_us - start_us}us\n")
        manifest = directory / "clips.ffconcat"
        write_text_atomic(manifest, "".join(manifest_lines))
        args = ["-nostdin", "-loglevel", "error", "-y", "-f", "concat", "-safe", "1", "-i", str(manifest)]
        if narration is not None:
            args += ["-i", str(narration), "-map", "0:v:0", "-map", "1:a:0",
                     "-af", f"apad,atrim=duration={total_frames / MERGE_FPS:.9f}", "-c:a", "aac", "-b:a", "192k"]
        else:
            args += ["-map", "0:v:0", "-an"]
        args += ["-c:v", "copy", "-movflags", "+faststart", str(temporary)]
        if suffix == "mov":
            shot_export.progress[process_id] = "封装前核对转码缓存"
            inputs.verify_clips(directory, len(frames))
            shot_export.progress[process_id] = "封装成片"
        run_ffmpeg(args, project_id=process_id, monitor_directory=directory)
        shot_export.progress[process_id] = "校验成片"
        if suffix == "mp4":
            # Stream copy never decodes slices. Force strict decoding before publication.
            try:
                run_ffmpeg(["-nostdin", "-v", "error", "-xerror", "-err_detect", "explode",
                            "-threads", "1" if low else "2", "-filter_threads", "1", "-i", str(temporary), "-map", "0:v:0",
                            "-an", "-f", "null", "-"], project_id=process_id, monitor_directory=directory)
            except process_runner.TaskCancelledError:
                raise
            except RuntimeError as exc:
                raise ValueError("直拼成片解码失败。") from exc
        result = probe_media(temporary, timeout=60)
        duration = (total_frames * 1000 + MERGE_FPS // 2) // MERGE_FPS
        if (result["frame_count"] != total_frames or not result["time_base"] or
                result["duration_ts"] is None or
                result["duration_ts"] * Fraction(result["time_base"]) != Fraction(total_frames, MERGE_FPS)):
            raise ValueError("合并视频的实际帧数或时长与分镜时间轴不符。")
        shot_export.check_timeline(temporary, total_frames, result["time_base"], process_id)
        if narration is None and result["audio_stream_count"]:
            raise ValueError("成片含意外音轨。")
        if narration is not None and (result["audio_stream_count"] != 1 or result["audio_duration_ms"] is None
                                      or abs(result["audio_duration_ms"] - duration) > 50):
            raise ValueError("成片旁白的音轨或时长校验失败。")
        checksum = shot_export.file_hash(temporary, process_id)
        if suffix == "mp4":
            for path in inputs.hashes:
                inputs.verify(path)
        else:
            inputs.verify_clips(directory, len(frames))
            if narration:
                inputs.verify(narration)
        inputs.check_all()
        write_json_atomic(receipt, {"key": batch_key, "sha256": checksum})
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
    output = None
    batch.status = "merging"
    batch.merge_started_at = time.time()
    process_runner.begin(process_id, "shot_media_merge")
    try:
        if stop and stop.is_set():
            session.rollback()
            return False
        items = batch_timing(session, batch.book_id, json.loads(batch.items_json))
        snapshot = batch.model_copy()
        batch.items_json = json.dumps(items, ensure_ascii=False)
        session.commit()
        output = batch_video_path(snapshot)
        low_cpu = snapshot.low_cpu
        narration_hash = snapshot.voice_audio_sha256
        narration = batch_narration_path(snapshot) if narration_hash else None
        if narration is not None and not narration.is_file():
            raise ValueError("配音快照丢失或已变化，无法合并带旁白的成片。")
        paths = []
        for item in items:
            process_runner.check_cancelled(process_id)
            job = session.get(ShotImageJob, item["video_id"])
            if job is None or job.status != "succeeded":
                raise ValueError(f"镜头 {item['shot_id']} 的归档视频记录缺失。")
            paths.append(image_path(job, "01.mp4"))
        session.rollback()  # Release any read transaction before starting local FFmpeg.
        options = {"narration": narration, "expected_voice_hash": narration_hash} if narration is not None else {}
        if low_cpu is not None:
            options["low_cpu"] = low_cpu
        duration = _merge_clips(paths, output, process_id, items=items, **options)
        status, error = "succeeded", ""
    except process_runner.TaskCancelledError:
        session.rollback()
        return True
    except ValueError as exc:
        status, error, duration = "merge_failed", str(exc), None
    except ExportStalled:
        status, error, duration = "merge_failed", "FFmpeg 连续 5 分钟无进度，请检查素材和磁盘连接后重试。", None
    except subprocess.TimeoutExpired:
        status, error, duration = "merge_failed", "视频元数据检查超时，请检查磁盘连接后重试。", None
    except OSError as exc:
        logger.exception("Export filesystem failure")
        error = {errno.ETIMEDOUT: "FFprobe 视频检查超时，请检查素材和磁盘连接后重试。",
                 errno.ENOSPC: "导出磁盘空间不足，请释放空间后重试。",
                 errno.EFBIG: "成片超出文件系统大小限制，请使用 exFAT、NTFS 或 APFS。",
                 errno.EACCES: "无法写入导出目录，请检查权限或文件占用。"}.get(exc.errno, "无法访问导出文件，请检查磁盘连接后重试。")
        status, duration = "merge_failed", None
    except RuntimeError:
        logger.exception("Unable to merge shot batch %s", batch_id)
        status, error, duration = "merge_failed", "视频合并失败，请检查镜头 MP4、FFmpeg 和输出目录后重试。", None
    finally:
        method, reason = shot_export.decisions.pop(process_id, (None, None))
        shot_export.warnings.pop(process_id, None)
        shot_export.progress.pop(process_id, None)
        cancelled = process_runner.status(process_id)["cancelled"]
        process_runner.finish(process_id)
        if cancelled:
            retry_abandoned(session, [batch_id])
    updated = session.exec(update(ShotMediaBatch).where(
        ShotMediaBatch.id == batch_id, ShotMediaBatch.status == "merging",
    ).values(status=status, duration_ms=duration, error=error, finished_at=time.time(),
             merge_method=method, merge_reason=reason))
    # Claim while SQLite still excludes retries, then release SQLite before disk I/O.
    published = status == "succeeded" and updated.rowcount == 1
    with shot_export.claim_cleanup(batch_id) if published else nullcontext(False) as acquired:
        session.commit()
        if acquired:
            _remove_export(output)
    if updated.rowcount == 0:
        retry_abandoned(session, [batch_id])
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
