import hashlib
import io
import json
import logging
import time
import warnings
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic

import httpx
from PIL import Image
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.database import engine
from app.infrastructure import credential_store, process_runner
from app.infrastructure.atomic_files import atomic_output_path
from app.infrastructure.file_storage import ensure_inside_workspace
from app.infrastructure.ffmpeg import probe_media, run_ffmpeg
from app.integrations import comfyui, ssh_tunnel
from app.models.shot_image import ACTIVE_ASSET_STATUSES, ShotImageConnection, ShotImageJob, ShotMediaBatch
from app.services.shot_references import reference_path, store_reference
from app.shared.time import utc_now_iso


logger = logging.getLogger(__name__)
REMOTE_DEADLINE = 30 * 60
FORMATS = {"PNG": "png", "JPEG": "jpg", "WEBP": "webp"}


def elapsed_ms(start: float, finish: float) -> int | None:
    return max(0, round(((finish or time.time()) - start) * 1000)) if start else None


def connection_token(connection: ShotImageConnection | None) -> str:
    token = credential_store.load_secret(connection.credential_id) if connection else ""
    if not token:
        raise comfyui.ConnectionError("请先为 SSH 转发端口保存 ComfyUI Token。")
    return token


def open_connection(session: Session, port: int) -> httpx.Client:
    connection = session.get(ShotImageConnection, port)
    token = connection_token(connection)
    if connection and connection.ssh_host:
        target = ssh_tunnel.Target(connection.ssh_host, connection.ssh_user, connection.ssh_port, connection.remote_port)
        try:
            if connection.ssh_password_credential_id:
                password = credential_store.load_secret(connection.ssh_password_credential_id)
                if not password:
                    raise ssh_tunnel.TunnelError("请重新保存 SSH 登录密码。")
                ssh_tunnel.tunnels.ensure(port, target, password=password)
            else:
                ssh_tunnel.tunnels.ensure(port, target)
        except ssh_tunnel.TunnelError as exc:
            raise comfyui.ConnectionError(str(exc)) from exc
    return comfyui.client(port, token)


def image_path(job: ShotImageJob, filename: str) -> Path:
    workspace = Path(job.workspace)
    subject = job.asset_id if job.asset_id is not None else job.shot_id
    subject_key = hashlib.sha256(subject.encode()).hexdigest()[:24]
    folder = "asset-images" if job.asset_id is not None else ("videos" if job.media_kind == "video" else "images")
    path = workspace / "shot-books" / job.book_id / folder / subject_key / job.id / filename
    return ensure_inside_workspace(path, workspace)


def inspect_image(data: bytes) -> tuple[str, int, int]:
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(data)) as image:
            fmt = FORMATS.get(image.format)
            if fmt is None or image.width * image.height > 24_000_000 or image.is_animated:
                raise ValueError("Unsupported image")
            image.load()
            return fmt, image.width, image.height


def archive_image(http: httpx.Client, job: ShotImageJob, index: int, output: dict,
                  check_cancelled: Callable[[], None]) -> dict:
    check_cancelled()
    for fmt in FORMATS.values():
        candidate = image_path(job, f"{index + 1:02}.{fmt}")
        if candidate.is_file() and candidate.stat().st_size <= comfyui.MAX_IMAGE_BYTES:
            try:
                data = candidate.read_bytes()
                extension, width, height = inspect_image(data)
                if extension == fmt:
                    return _image_record(candidate, data, width, height)
            except (OSError, ValueError, Image.DecompressionBombWarning, Image.DecompressionBombError):
                pass
    data = comfyui.download(http, output, check_cancelled)
    extension, width, height = inspect_image(data)
    path = image_path(job, f"{index + 1:02}.{extension}")
    with atomic_output_path(path) as temporary:
        temporary.write_bytes(data)
    return _image_record(path, data, width, height)


def _image_record(path: Path, data: bytes, width: int, height: int) -> dict:
    return {"filename": path.name, "sha256": hashlib.sha256(data).hexdigest(), "width": width, "height": height}


def _upload_references(http: httpx.Client, job: ShotImageJob, workflow: dict) -> None:
    for index, reference in enumerate(json.loads(job.references_json)):
        node = reference.get("node")
        if not node:
            continue
        sha256, extension = reference["sha256"], reference["extension"]
        path = reference_path(reference["workspace"], job.book_id, sha256, extension)
        try:
            with path.open("rb") as stream:
                data = stream.read(comfyui.MAX_IMAGE_BYTES + 1)
        except OSError as exc:
            raise comfyui.ComfyError(f"本地参考图丢失：{reference['display_name']}。") from exc
        if len(data) > comfyui.MAX_IMAGE_BYTES or hashlib.sha256(data).hexdigest() != sha256:
            raise comfyui.ComfyError(f"本地参考图内容已变化：{reference['display_name']}。")
        filename = f"tubeaifolw_{job.id}_{index + 1}.{extension}"
        workflow[node]["inputs"]["image"] = comfyui.upload_reference(http, filename, data)


def bind_video_source(job: ShotImageJob, source: ShotImageJob) -> None:
    spec = json.loads(job.video_json)
    spec["source_image_job_id"] = source.id
    job.video_json = json.dumps(spec)


def _upload_video_source(session: Session, http: httpx.Client, job: ShotImageJob, workflow: dict) -> None:
    spec = json.loads(job.video_json)
    source = session.get(ShotImageJob, spec["source_image_job_id"])
    if (source is None or source.status != "succeeded" or source.media_kind != "image"
            or (source.book_id, source.shot_id) != (job.book_id, job.shot_id)):
        raise comfyui.ComfyError("视频的源图片不可用，请重新生成镜头图片。")
    image = json.loads(source.images_json)[0]
    path = image_path(source, image["filename"])
    try:
        with path.open("rb") as stream:
            data = stream.read(comfyui.MAX_IMAGE_BYTES + 1)
    except OSError as exc:
        raise comfyui.ComfyError("视频的源图片已丢失，请重新生成镜头图片。") from exc
    if len(data) > comfyui.MAX_IMAGE_BYTES or hashlib.sha256(data).hexdigest() != image["sha256"]:
        raise comfyui.ComfyError("视频的源图片已变化，请重新生成镜头图片。")
    filename = f"tubeaifolw_{job.id}{path.suffix}"
    workflow[spec["input_node"]]["inputs"]["image"] = comfyui.upload_reference(http, filename, data)


def _dispatch(session: Session, job: ShotImageJob) -> None:
    job_id, port = job.id, job.port
    started_at = job.started_at or time.time()
    prior_status = "pending"
    try:
        with open_connection(session, job.port) as http:
            comfyui.health(http)
            workflow = json.loads(job.workflow_json)
            if job.media_kind == "video":
                _upload_video_source(session, http, job, workflow)
            else:
                _upload_references(http, job, workflow)
            # Persist the point of no safe replay before the first POST.
            try:
                claim = session.exec(update(ShotImageJob).where(
                    ShotImageJob.id == job.id, ShotImageJob.status == "pending",
                ).values(status="submitting", started_at=started_at))
                session.commit()
            except IntegrityError:
                session.rollback()
                return
            if not claim.rowcount:
                return
            prior_status = "submitting"
            prompt_id = comfyui.submit(http, workflow, job_id)
            claim = session.exec(update(ShotImageJob).where(
                ShotImageJob.id == job_id, ShotImageJob.status == "submitting",
            ).values(prompt_id=prompt_id, status="remote", deadline=time.time() + REMOTE_DEADLINE))
            session.commit()
            if not claim.rowcount:
                cancel_remote(session, port, prompt_id)
    except comfyui.SubmissionUnknown as exc:
        status, error = "submission_unknown", str(exc)
    except comfyui.ComfyError as exc:
        status, error = "failed", str(exc)
    except (httpx.HTTPError, ValueError):
        status, error = "failed", "无法通过 SSH 隧道访问 ComfyUI，请检查转发与服务状态。"
    else:
        return
    session.exec(update(ShotImageJob).where(
        ShotImageJob.id == job_id, ShotImageJob.status == prior_status,
    ).values(status=status, error=error, started_at=started_at, finished_at=time.time() if status == "failed" else 0))
    session.commit()


def cancel_remote(session: Session, port: int, prompt_id: str) -> bool:
    if not prompt_id:
        return False
    try:
        with open_connection(session, port) as http:
            return comfyui.cancel_prompt(http, prompt_id)
    except (httpx.HTTPError, comfyui.ComfyError, OSError, ValueError):
        return False


def _job_is_current(session: Session, job_id: str, status: str) -> bool:
    # Take the write lock before publishing work done outside the transaction.
    with session.no_autoflush:
        result = session.exec(update(ShotImageJob).where(
            ShotImageJob.id == job_id, ShotImageJob.status == status,
        ).values(status=status).execution_options(synchronize_session=False))
    return bool(result.rowcount)


def _poll(session: Session, job: ShotImageJob) -> None:
    try:
        with open_connection(session, job.port) as http:
            if job.media_kind == "video":
                outputs = comfyui.history(http, job.prompt_id, job.output_node, video=True)
            else:
                outputs = comfyui.history(http, job.prompt_id, job.output_node)
    except (httpx.HTTPError, comfyui.ConnectionError, ValueError, AttributeError, TypeError):
        outputs = None
        job.error = "暂时无法查询云端任务，请检查 SSH 隧道与 ComfyUI Token。"
    except comfyui.ComfyError as exc:
        job.status, job.error = "failed", str(exc)
        return
    else:
        job.error = ""
    if outputs:
        job.outputs_json = json.dumps(outputs)
        job.status = "downloading"
        job.next_check = 0
    elif time.time() >= job.deadline:
        job.status = "waiting_remote"
        job.error = "云端结果暂未确认。恢复后会继续查询原任务。"
    else:
        job.next_check = time.time() + (8 if job.error else 3)


def _download(session: Session, job: ShotImageJob) -> bool:
    job_id = job.id
    next_check = 0.0

    def check_cancelled() -> None:
        nonlocal next_check
        now = monotonic()
        if now >= next_check:
            next_check = now + 0.5
            status = session.exec(select(ShotImageJob.status).where(ShotImageJob.id == job_id)).first()
            if status != "downloading":
                raise process_runner.TaskCancelledError("下载已终止")

    if job.media_kind == "video":
        _download_video(session, job, check_cancelled)
        return False
    try:
        with open_connection(session, job.port) as http:
            images = [
                archive_image(http, job, index, output, check_cancelled)
                for index, output in enumerate(json.loads(job.outputs_json))
            ]
        if not _job_is_current(session, job.id, "downloading"):
            return False
        if job.asset_id is not None:
            first = images[0]
            path = image_path(job, first["filename"])
            with path.open("rb") as stream:
                data = stream.read(comfyui.MAX_IMAGE_BYTES + 1)
            if len(data) > comfyui.MAX_IMAGE_BYTES or hashlib.sha256(data).hexdigest() != first["sha256"]:
                raise ValueError("Asset image changed before publication")
            store_reference(session, job.book_id, job.asset_id, job.workspace, data, path.suffix.removeprefix("."))
        job.images_json = json.dumps(images)
        job.status, job.error = "succeeded", ""
    except (httpx.HTTPError, comfyui.ComfyError, OSError, ValueError,
            Image.DecompressionBombWarning, Image.DecompressionBombError):
        job.status = "waiting_download"
        job.error = "图片下载或写入失败。检查隧道和本地存储后可恢复下载。"
        return False
    followup = json.loads(job.video_json)
    if followup and job.batch_id is None:
        video = ShotImageJob(**followup)
        video.created_at = utc_now_iso()
        bind_video_source(video, job)
        job.video_json = "{}"
        # Release the active-shot slot within the same transaction as publishing the image.
        session.flush()
        session.add(video)
    return True


class InvalidVideo(ValueError):
    pass


def _video_record(path: Path) -> dict:
    media = probe_media(path)
    width, height = media["width"], media["height"]
    if (width is None or height is None or not width > height > 0
            or media["sample_aspect_ratio"] not in (None, "N/A", "1:1")
            or not media["duration_ms"] or media["duration_ms"] <= 0
            or "mp4" not in (media["format_name"] or "").split(",")):
        raise InvalidVideo("云端成片须为方形像素、有有效时长的横屏 MP4。请检查视频工作流的输出设置。")
    return {"filename": "01.mp4", "width": width, "height": height,
            "duration_ms": media["duration_ms"]}


def _download_video(session: Session, job: ShotImageJob, check_cancelled: Callable[[], None]) -> None:
    try:
        path = image_path(job, "01.mp4")
        if path.is_file():
            record = _video_record(path)
        else:
            with atomic_output_path(path) as temporary:
                with open_connection(session, job.port) as http:
                    check_cancelled()
                    comfyui.download_video(http, json.loads(job.outputs_json)[0], temporary, check_cancelled)
                check_cancelled()
                record = _video_record(temporary)
        job.images_json = json.dumps([record])
        job.status, job.error = "succeeded", ""
    except InvalidVideo as exc:
        job.status, job.error = "failed", str(exc)
    except process_runner.TaskCancelledError:
        raise
    except (httpx.HTTPError, comfyui.ComfyError, OSError, RuntimeError, ValueError):
        job.status = "waiting_download"
        job.error = "视频下载或校验失败。检查隧道、ffprobe 和本地存储后可恢复下载。"


def _prepare_references(session: Session, job: ShotImageJob) -> None:
    references = json.loads(job.references_json)
    waiting = []
    for reference in references:
        dependency_id = reference.get("dependency_id")
        if dependency_id is None:
            continue
        dependency = session.get(ShotImageJob, dependency_id)
        label = f"{reference['display_name']} · {reference['variant_key']}"
        if dependency and dependency.status in ACTIVE_ASSET_STATUSES:
            waiting.append(f"{label}（{dependency.error or '生成中'}）")
            continue
        if dependency is None or dependency.status != "succeeded":
            job.status = "failed"
            job.error = f"参考图生成失败：{label}。{dependency.error if dependency else ''}"
            return
        first = json.loads(dependency.images_json)[0]
        reference.update(sha256=first["sha256"], extension=Path(first["filename"]).suffix.removeprefix("."),
                         workspace=dependency.workspace)
        del reference["dependency_id"]
    job.references_json = json.dumps(references, ensure_ascii=False)
    if waiting:
        job.error = "正在准备参考图：" + "、".join(waiting)
        job.next_check = time.time() + 3
    else:
        job.status, job.error, job.next_check = "pending", "", 0


def _fail_batch(session: Session, batch: ShotMediaBatch, label: str, error: str) -> None:
    batch.status, batch.finished_at = "failed", time.time()
    batch.error = f"{label}：{error or '任务未成功完成。'}"
    session.exec(update(ShotImageJob).where(
        ShotImageJob.batch_id == batch.id, ShotImageJob.status.in_(("pending", "waiting_references")),
    ).values(status="batch_skipped", finished_at=batch.finished_at, error="批量任务已停止。"))


def _advance_batches(session: Session) -> tuple[set[int], set[str]]:
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    reserved_ports, runnable_ids = set(), set()
    batches = session.exec(select(ShotMediaBatch).where(ShotMediaBatch.status.in_(("images", "videos")))).all()
    for batch in batches:
        reserved_ports.add(batch.port)
        items = json.loads(batch.items_json)
        key = "image_id" if batch.status == "images" else "video_id"
        jobs = session.exec(select(ShotImageJob.id, ShotImageJob.status, ShotImageJob.asset_id)
                            .where(ShotImageJob.batch_id == batch.id)
                            .order_by(ShotImageJob.created_at, ShotImageJob.id)).all()
        if batch.status == "images":
            # Reference jobs share the built-in model even when the shot workflow is custom.
            reference = next((row for row in jobs if row.asset_id is not None and row.status != "succeeded"), None)
            if reference:
                job = session.get(ShotImageJob, reference.id)
                label = f"参考资产 {reference.asset_id}"
                if job.status in ("failed", "closed"):
                    _fail_batch(session, batch, label, job.error)
                else:
                    batch.error = f"{label}：{job.error}" if job.error else ""
                    runnable_ids.add(job.id)
                continue
            batch.error = ""
        statuses = {row.id: row.status for row in jobs}
        current = next((item for item in items if statuses.get(item[key]) != "succeeded"), None)
        if current is None:
            if batch.status == "images":
                for item in items:
                    image = session.get(ShotImageJob, item["image_id"])
                    video = ShotImageJob.model_validate_json(image.video_json)
                    video.batch_id = batch.id
                    video.created_at = utc_now_iso()
                    bind_video_source(video, image)
                    session.add(video)
                batch.status = "videos"
            else:
                batch.status = "merge_pending"
            continue
        job = session.get(ShotImageJob, current[key])
        if job is None or job.status in ("failed", "closed"):
            phase = "图片" if key == "image_id" else "视频"
            _fail_batch(session, batch, f"{current['shot_id']} · {phase}生成", job.error if job else "")
            continue
        runnable_ids.add(job.id)
    session.commit()
    return reserved_ports, runnable_ids


def process_next(session: Session) -> bool:
    now = time.time()
    job = session.exec(select(ShotImageJob).where(
        ShotImageJob.status.in_(("remote", "downloading")), ShotImageJob.next_check <= now,
    ).order_by(ShotImageJob.next_check, ShotImageJob.created_at)).first()
    if job is None:
        reserved_ports, runnable_ids = _advance_batches(session)
        allowed = (ShotImageJob.port.not_in(reserved_ports)) | ShotImageJob.id.in_(runnable_ids)
        job = session.exec(select(ShotImageJob).where(
            ShotImageJob.status == "waiting_references", ShotImageJob.next_check <= now, allowed,
        ).order_by(ShotImageJob.next_check, ShotImageJob.created_at)).first()
    if job is None:
        busy_ports = select(ShotImageJob.port).where(
            ShotImageJob.status.in_(("submitting", "remote", "waiting_remote", "submission_unknown")),
        )
        job = session.exec(select(ShotImageJob).where(
            ShotImageJob.status == "pending", ShotImageJob.port.not_in(busy_ports), allowed,
        ).order_by(ShotImageJob.created_at)).first()
    if job is None:
        return False
    if job.status == "pending":
        _dispatch(session, job)
        return True
    job_id, status = job.id, job.status
    if status == "downloading":
        try:
            locked = _download(session, job)
        except process_runner.TaskCancelledError:
            session.rollback()
            return True
    else:
        locked = False
        (_poll if status == "remote" else _prepare_references)(session, job)
    if not locked and not _job_is_current(session, job_id, status):
        session.rollback()
        return True
    if job.status in ("succeeded", "failed"):
        job.finished_at = time.time()
    session.add(job)
    session.commit()
    return True


def batch_video_path(batch: ShotMediaBatch) -> Path:
    workspace = Path(batch.workspace)
    return ensure_inside_workspace(workspace / "shot-books" / batch.book_id / "media-batches" / batch.id / "video.mp4",
                                   workspace)


def _merge_clips(paths: list[Path], output: Path, process_id: str) -> int:
    first = _video_record(paths[0])
    width, height = ((first[axis] + 1) // 2 * 2 for axis in ("width", "height"))
    scale = (f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
             f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30")
    with atomic_output_path(output) as temporary, TemporaryDirectory(dir=output.parent) as staging:
        directory = Path(staging)
        manifest_lines = []
        for index, source in enumerate(paths):
            process_runner.check_cancelled(process_id)
            name = f"{index:06d}.mov"
            args = ["-nostdin", "-loglevel", "error", "-y", "-i", str(source)]
            has_audio = probe_media(source)["audio_stream_count"] > 0
            if not has_audio:
                args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
            args += ["-map", "0:v:0", "-map", "0:a:0" if has_audio else "1:a:0",
                     "-vf", scale, "-af", "apad", "-shortest", "-c:v", "libx264",
                     "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                     "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", "-video_track_timescale", "90000",
                     str(directory / name)]
            run_ffmpeg(args, project_id=process_id)
            manifest_lines.append(f"file '{name}'\n")
        manifest = directory / "clips.ffconcat"
        manifest.write_text("".join(manifest_lines), encoding="ascii")
        run_ffmpeg(["-nostdin", "-loglevel", "error", "-y", "-f", "concat", "-safe", "1",
                    "-i", str(manifest), "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                    "-movflags", "+faststart", str(temporary)], project_id=process_id)
        duration = _video_record(temporary)["duration_ms"]
        process_runner.check_cancelled(process_id)
        return duration


def merge_process_id(batch_id: str) -> str:
    return f"shot-media-merge:{batch_id}"


def _process_merge(session: Session) -> bool:
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    batch = session.exec(select(ShotMediaBatch).where(ShotMediaBatch.status.in_(("merge_pending", "merging")))
                         .order_by(ShotMediaBatch.created_at)).first()
    if batch is None:
        session.rollback()
        return False
    batch_id = batch.id
    process_id = merge_process_id(batch_id)
    batch.status = "merging"
    batch.merge_started_at = batch.merge_started_at or time.time()
    process_runner.begin(process_id, "shot_media_merge")
    try:
        items = json.loads(batch.items_json)
        output = batch_video_path(batch)
        session.commit()
        paths = []
        for item in items:
            process_runner.check_cancelled(process_id)
            job = session.get(ShotImageJob, item["video_id"])
            if job is None or job.status != "succeeded":
                raise ValueError("已归档的镜头视频记录缺失。")
            paths.append(image_path(job, "01.mp4"))
        duration = _video_record(output)["duration_ms"] if output.is_file() else _merge_clips(paths, output, process_id)
        status, error = "succeeded", ""
    except process_runner.TaskCancelledError:
        return True
    except (OSError, ValueError, RuntimeError):
        logger.exception("Unable to merge shot batch %s", batch_id)
        status, error, duration = "merge_failed", "视频合并失败，请检查镜头 MP4、FFmpeg 和输出目录后重试。", None
    finally:
        process_runner.finish(process_id)
    session.exec(update(ShotMediaBatch).where(
        ShotMediaBatch.id == batch_id, ShotMediaBatch.status == "merging",
    ).values(status=status, duration_ms=duration, error=error, finished_at=time.time()))
    session.commit()
    return True


def start_merge_worker() -> tuple[Event, Thread]:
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


def start_worker() -> tuple[Event, Thread]:
    stop = Event()
    with Session(engine) as session:
        session.exec(update(ShotImageJob).where(ShotImageJob.status == "submitting").values(
            status="submission_unknown", error="应用在提交期间退出，请先核对云端队列。",
        ))
        session.commit()

    def run() -> None:
        while not stop.is_set():
            try:
                with Session(engine) as session:
                    if process_next(session):
                        continue
            except Exception:
                logger.exception("Shot image worker iteration failed")
            stop.wait(1)

    worker = Thread(target=run, name="shot-image-queue", daemon=True)
    worker.start()
    return stop, worker
