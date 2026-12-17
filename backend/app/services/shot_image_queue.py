import hashlib
import io
import json
import logging
import time
import warnings
from uuid import uuid4
from collections.abc import Callable
from pathlib import Path
from threading import Event, Thread
from time import monotonic

import httpx
from PIL import Image
from sqlalchemy import func, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased
from sqlmodel import Session, select

from app.database import begin_immediate, engine
from app.infrastructure import credential_store, process_runner
from app.infrastructure.atomic_files import atomic_output_path
from app.infrastructure.file_storage import ensure_inside_workspace
from app.infrastructure.output_names import safe_file_stem
from app.infrastructure.ffmpeg import probe_media
from app.integrations import comfy_ltx23, comfyui, flux_pair, ssh_tunnel
from app.models.shot_book import BookShot
from app.models.shot_image import (
    ACTIVE_ASSET_STATUSES, BATCH_RUNNING_STATUSES, ShotImageConnection, ShotImageJob,
    ShotMediaBatch,
)
from app.services import cloud_gpu, comfy_memory
from app.services.shot_output_paths import book_archive_path
from app.services.shot_references import reference_path, store_reference
from app.shared.time import utc_now_iso


logger = logging.getLogger(__name__)
REMOTE_DEADLINE = 30 * 60
IMAGE_POLL_SECONDS = 0.5
VIDEO_POLL_SECONDS = 1.5
REMOTE_RETRY_SECONDS = 8
SUBMISSION_LOOKUP_INTERVAL = 30
REMOTE_MISSING_GRACE = 30
MAX_BATCH_INFLIGHT = 3
DISPATCH_RETRY_DELAYS = (3, 8, 20)
ARCHIVE_RETRY_DELAYS = (3, 8, 20, 45, 90)
GENERATION_RETRY_DELAYS = (3, 8, 20)
REMOTE_STATUSES = cloud_gpu.VISUAL_REMOTE
ARCHIVE_STATUSES = ("downloading", "waiting_download")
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
    attempt = f"{job.id}-r{job.archive_attempt}" if job.archive_attempt else job.id
    if job.archive_name:
        folder = "参考图" if job.asset_id is not None else ("视频" if job.media_kind == "video" else "图片")
        name = f"{safe_file_stem(subject, '镜头')}__{attempt}__{filename}"
        return book_archive_path(workspace, job.archive_name, folder, name)
    subject_key = hashlib.sha256(subject.encode()).hexdigest()[:24]
    folder = "asset-images" if job.asset_id is not None else ("videos" if job.media_kind == "video" else "images")
    path = workspace / "shot-books" / job.book_id / folder / subject_key / attempt / filename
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
    return {"filename": path.name.rsplit("__", 1)[-1], "sha256": hashlib.sha256(data).hexdigest(), "width": width, "height": height}


def _upload_references(http: httpx.Client, job: ShotImageJob, workflow: dict) -> None:
    for index, reference in enumerate(json.loads(job.references_json)):
        node = reference.get("node")
        if not node:
            continue
        sha256, extension = reference["sha256"], reference["extension"]
        path = reference_path(reference["workspace"], job.book_id, sha256, extension, reference.get("archive_name", ""))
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
    if spec.get("ltx23_compatibility"):
        # Use the ordered, resolved reference snapshot of the archived source image.
        references = [
            {**reference, "node": node}
            for node, reference in zip(
                comfy_ltx23.REFERENCE_NODES,
                (item for item in json.loads(source.references_json) if item.get("sha256")),
            )
        ]
        workflow = comfy_ltx23.bind_references(json.loads(job.workflow_json), len(references))
        job.workflow_json = json.dumps(workflow, ensure_ascii=False, allow_nan=False)
        job.references_json = json.dumps(references, ensure_ascii=False)
    job.video_json = json.dumps(spec)


def _upload_video_source(session: Session, http: httpx.Client, job: ShotImageJob, workflow: dict) -> None:
    spec = json.loads(job.video_json)
    source = session.get(ShotImageJob, spec["source_image_job_id"])
    shot = session.get(BookShot, (job.book_id, job.shot_id)) if job.shot_id else None
    allowed_shots = {job.shot_id}
    if shot is not None and shot.visual_source == "reuse_shot" and shot.reuse_shot_id:
        allowed_shots.add(shot.reuse_shot_id)
    if (source is None or source.status != "succeeded" or source.media_kind != "image"
            or source.book_id != job.book_id or source.shot_id not in allowed_shots):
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


def _can_start_job():
    return ShotImageJob.batch_id.is_(None) | select(ShotMediaBatch.id).where(
        ShotMediaBatch.id == ShotImageJob.batch_id,
        ((ShotMediaBatch.status == "images") & (ShotImageJob.media_kind == "image"))
        | ((ShotMediaBatch.status == "videos") & (ShotImageJob.media_kind == "video")),
        ShotMediaBatch.paused.is_(False),
    ).exists()


def _has_dispatch_capacity(count: int = 1, *, after_drain=False):
    active = aliased(ShotImageJob)
    on_port = active.port == ShotImageJob.port
    # A pair consumes two archive slots but only one remote workflow.
    free_slot = ~select(active.id).where(active.status.in_(REMOTE_STATUSES)).exists()
    same_batch = on_port & (active.batch_id == ShotImageJob.batch_id)
    archives = select(func.count()).select_from(active).where(
        same_batch, active.status.in_(ARCHIVE_STATUSES),
    ).scalar_subquery()
    blocked = select(active.id).where(same_batch, active.status == "waiting_download").exists()
    capacity = ShotImageJob.batch_id.is_(None) | ((archives <= MAX_BATCH_INFLIGHT - count) & ~blocked)
    return capacity if after_drain else free_slot & capacity


def _submission_client_id(job: ShotImageJob) -> str:
    if job.remote_client_id:
        return job.remote_client_id
    return f"{job.id}-r{job.archive_attempt}" if job.archive_attempt else job.id


def _pair_candidate(session, http, job, workflow):
    if (not job.batch_id or job.media_kind != "image" or job.output_node != "9"
            or job.archive_attempt or job.dispatch_retries):
        return None
    signature = flux_pair.signature(workflow)
    if signature is None:
        return None
    candidates = session.exec(select(ShotImageJob).where(
        ShotImageJob.batch_id == job.batch_id, ShotImageJob.book_id == job.book_id,
        ShotImageJob.port == job.port, ShotImageJob.id != job.id, ShotImageJob.media_kind == "image",
        ShotImageJob.status == "pending", ShotImageJob.output_node == "9",
        ShotImageJob.asset_id.is_(None) if job.asset_id is None else ShotImageJob.asset_id.is_not(None),
        ShotImageJob.archive_attempt == 0, ShotImageJob.dispatch_retries == 0,
        ShotImageJob.next_check <= time.time(), _has_dispatch_capacity(2),
    ).order_by(ShotImageJob.created_at, ShotImageJob.id).limit(12))
    for candidate in candidates:
        try:
            other = json.loads(candidate.workflow_json)
            if flux_pair.signature(other) != signature:
                continue
            response = http.get(f"/object_info/{flux_pair.NODE}")
            if response.status_code != 200 or not isinstance(response.json().get(flux_pair.NODE), dict):
                return None
            _upload_references(http, candidate, other)
            return candidate, flux_pair.combine(workflow, other)
        except (ValueError, TypeError, KeyError, AttributeError, httpx.HTTPError, comfyui.ComfyError, OSError):
            # An unavailable node or second reference must not fail the first shot.
            return None
    return None


def _dispatch(session: Session, job: ShotImageJob) -> None:
    job_id, port = job.id, job.port
    started_at = job.started_at or time.time()
    retries = job.dispatch_retries
    ids = [job_id]
    prior_status = "pending"
    stage = "SSH"
    try:
        with open_connection(session, job.port) as http:
            stage = "/system_stats"
            comfyui.health(http)
            stage = "inputs"
            workflow = json.loads(job.workflow_json)
            if job.media_kind == "video":
                _upload_video_source(session, http, job, workflow)
            _upload_references(http, job, workflow)
            pair = _pair_candidate(session, http, job, workflow)
            client_id = _submission_client_id(job)
            if pair:
                partner, workflow = pair
                ids.append(partner.id)
                client_id = "flux-" + uuid4().hex
            cloud_gpu.verify_submission_queue(session, port, "visual", http)
            # Persist the point of no safe replay before the first POST.
            try:
                cloud_gpu.lock_database(session)
                if not cloud_gpu.can_submit_locked(session, port, "visual", job.batch_id, phase=job.media_kind):
                    session.rollback()
                    return
                # Check both slots before changing either row. No POST on a partial claim.
                jobs = session.exec(select(ShotImageJob).where(
                    ShotImageJob.id.in_(ids), ShotImageJob.status == "pending",
                    ShotImageJob.next_check <= time.time(), _can_start_job(), _has_dispatch_capacity(len(ids)),
                ).execution_options(populate_existing=True)).all()
                if len(jobs) != len(ids):
                    session.rollback()
                    return
                for member in jobs:
                    member.status, member.started_at = "submitting", started_at
                    member.remote_client_id = client_id if pair else ""
                    member.remote_output_node = "109" if member.id != job_id else ""
                session.commit()
            except IntegrityError:
                session.rollback()
                return
            prior_status = "submitting"
            stage = "/prompt"
            prompt_id = comfyui.submit(http, workflow, client_id)
            claim = session.exec(update(ShotImageJob).where(
                ShotImageJob.id.in_(ids), ShotImageJob.status == "submitting",
            ).values(prompt_id=prompt_id, status="remote", error="", next_check=0, dispatch_retries=0,
                     deadline=time.time() + REMOTE_DEADLINE))
            session.commit()
            if not claim.rowcount:
                cancel_remote(session, port, prompt_id)
    except cloud_gpu.InstanceBusy:
        session.rollback()
        session.exec(update(ShotImageJob).where(
            ShotImageJob.id == job_id, ShotImageJob.status == "pending",
        ).values(next_check=time.time() + cloud_gpu.RETRY_SECONDS))
        session.commit()
        return
    except (comfyui.ComfyError, httpx.HTTPError, ValueError) as exc:
        status = "submission_unknown" if isinstance(exc, comfyui.SubmissionUnknown) else "failed"
        error = (str(exc) if isinstance(exc, comfyui.ComfyError)
                 else "无法通过 SSH 隧道访问 ComfyUI，请检查转发与服务状态。")
        cause = exc.__cause__ or exc
        http_status = cause.response.status_code if isinstance(cause, httpx.HTTPStatusError) else None
        logger.warning("ComfyUI dispatch interrupted: job=%s port=%s stage=%s cause=%s http_status=%s",
                       job_id, port, stage, type(cause).__name__, http_status)
        retryable = isinstance(exc, comfyui.SubmissionNotSent)
        if stage in ("/system_stats", "inputs"):
            retryable = comfyui.retryable_request(exc)
    else:
        return
    failure = update(ShotImageJob).where(ShotImageJob.id.in_(ids), ShotImageJob.status == prior_status)
    if prior_status == "pending":
        failure = failure.where(_can_start_job(), _has_dispatch_capacity())
    if len(ids) == 2 and prior_status == "submitting" and status != "submission_unknown":
        # Definitive rejection or transport failure before sending. Retry singly.
        session.exec(failure.values(status="pending", remote_client_id="", remote_output_node="",
                                    next_check=0, dispatch_retries=1, error=error))
        session.commit()
        return
    if retryable and retries < len(DISPATCH_RETRY_DELAYS):
        delay = DISPATCH_RETRY_DELAYS[retries]
        session.exec(failure.values(
            status="pending", error=f"{error} {delay} 秒后自动重试（{retries + 1}/{len(DISPATCH_RETRY_DELAYS)}）。",
            started_at=started_at, next_check=time.time() + delay, dispatch_retries=retries + 1,
        ))
        session.commit()
        return
    session.exec(failure.values(
        status=status, error=error, started_at=started_at, finished_at=time.time() if status == "failed" else 0,
        next_check=time.time() + REMOTE_RETRY_SECONDS if status == "submission_unknown" else 0,
    ))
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


def _retry_generation(job: ShotImageJob, reason: str) -> None:
    retries = job.generation_retries
    if retries >= len(GENERATION_RETRY_DELAYS):
        job.status, job.error = "failed", f"{reason} 已达到自动重新生成次数上限。"
        return
    delay = GENERATION_RETRY_DELAYS[retries]
    job.generation_retries += 1
    job.archive_attempt += 1
    job.archive_retries = job.dispatch_retries = 0
    job.remote_missing_since = job.deadline = 0
    job.remote_cancel_requested = False
    job.remote_client_id = job.remote_output_node = ""
    job.prompt_id = ""
    job.outputs_json = job.images_json = "[]"
    job.status = "pending"
    job.next_check = time.time() + delay
    job.error = f"{reason} {delay} 秒后自动重新生成（{job.generation_retries}/{len(GENERATION_RETRY_DELAYS)}）。"


def _recover_submission(session: Session, job: ShotImageJob) -> None:
    try:
        with open_connection(session, job.port) as http:
            prompt_id = comfyui.find_prompt_by_client_id(http, _submission_client_id(job))
    except (httpx.HTTPError, comfyui.ComfyError, OSError, ValueError):
        job.error = "提交响应未收到，暂时无法查询云端队列和历史，将自动重试。"
    else:
        if prompt_id:
            if job.remote_client_id:
                # Publish the shared identity atomically, preserving individual output nodes.
                session.exec(update(ShotImageJob).where(
                    ShotImageJob.port == job.port, ShotImageJob.batch_id == job.batch_id,
                    ShotImageJob.remote_client_id == job.remote_client_id,
                    ShotImageJob.id != job.id, ShotImageJob.status == "submission_unknown",
                ).values(prompt_id=prompt_id, status="remote", error="", next_check=0,
                         deadline=time.time() + REMOTE_DEADLINE, dispatch_retries=0))
            job.prompt_id = prompt_id
            job.status, job.error, job.next_check = "remote", "", 0
            job.deadline = time.time() + REMOTE_DEADLINE
            job.dispatch_retries = 0
            return
        job.error = "提交响应未收到，云端尚无可确认的任务，将继续自动查询。"
    job.next_check = time.time() + SUBMISSION_LOOKUP_INTERVAL


def _poll(session: Session, job: ShotImageJob) -> None:
    now = time.time()
    interval = VIDEO_POLL_SECONDS if job.media_kind == "video" else IMAGE_POLL_SECONDS
    queue_state = None
    cancellation_notice = ""
    try:
        with open_connection(session, job.port) as http:
            video = job.media_kind == "video"
            result = comfyui.history(http, job.prompt_id, job.remote_output_node or job.output_node, video=video)
            if result is None:
                queue_state = comfyui.prompt_queue_state(http, job.prompt_id)
                if queue_state == "pending":
                    # Time spent behind another prompt does not consume execution time.
                    job.deadline = now + REMOTE_DEADLINE
                if queue_state == "running" and now >= job.deadline and not job.remote_cancel_requested:
                    job.remote_cancel_requested = True
                    try:
                        cancelled = comfyui.request_running_prompt_cancel(http, job.prompt_id)
                    except (httpx.HTTPError, ValueError):
                        cancelled = False
                    cancellation_notice = (
                        "已请求取消超时的云端任务，正在确认结果。"
                        if cancelled else "无法确认超时任务已取消，将继续查询原任务。"
                    )
                if queue_state is None:
                    job.remote_missing_since = job.remote_missing_since or now
                    if now - job.remote_missing_since >= REMOTE_MISSING_GRACE:
                        # The prompt can finish between the history and queue reads.
                        result = comfyui.history(http, job.prompt_id, job.remote_output_node or job.output_node, video=video)
                        if result is None:
                            raise comfyui.RemoteWorkLost("云端历史和队列均已找不到原任务。")
    except comfyui.ExecutionFailed as exc:
        if job.remote_client_id:
            _retry_generation(job, str(exc))
        else:
            job.status, job.error = "failed", str(exc)
        return
    except comfyui.RemoteWorkLost as exc:
        _retry_generation(job, str(exc))
        return
    except (httpx.HTTPError, comfyui.ConnectionError, ValueError, AttributeError, TypeError):
        result = None
        job.remote_missing_since = 0
        job.error = "暂时无法查询云端任务，请检查 SSH 隧道与 ComfyUI Token。"
    except comfyui.ComfyError as exc:
        job.status, job.error = "failed", str(exc)
        return
    else:
        if result is not None or queue_state:
            job.remote_missing_since = 0
            job.error = cancellation_notice
            if result is None and job.remote_cancel_requested and not job.error:
                job.error = "已尝试取消超时的云端任务，原任务仍在队列中，将继续查询。"
        else:
            job.error = "云端历史和队列暂未找到原任务，正在确认。"
    if result is not None:
        outputs, job.remote_elapsed_ms = result
        job.outputs_json = json.dumps(outputs)
        job.status = "downloading"
        job.next_check = 0
    else:
        job.status = "waiting_remote" if now >= job.deadline else "remote"
        if job.status == "waiting_remote" and not job.error:
            job.error = "云端任务已超过预计时长，仍在云端队列中，将继续查询。"
        job.next_check = time.time() + (REMOTE_RETRY_SECONDS if job.error else interval)


def _archive_failure(job: ShotImageJob, exc: Exception, error: str) -> None:
    missing = isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (404, 410)
    retries = job.archive_retries
    if missing and retries >= len(GENERATION_RETRY_DELAYS):
        _retry_generation(job, "云端结果文件已丢失。")
        return
    job.status, job.error, job.next_check = "waiting_download", error + " 检查连接和本地存储后可恢复下载。", 0
    delays = GENERATION_RETRY_DELAYS if missing else ARCHIVE_RETRY_DELAYS
    retryable = missing or comfyui.retryable_request(exc) or isinstance(exc, comfyui.ConnectionError)
    if retryable and retries < len(delays):
        delay = delays[retries]
        job.archive_retries += 1
        job.next_check = time.time() + delay
        job.error = f"{error} {delay} 秒后自动重试下载（{job.archive_retries}/{len(delays)}）。"


def _download(session: Session, job: ShotImageJob) -> bool:
    job_id = job.id
    archive_status = job.status
    next_check = 0.0

    def check_cancelled() -> None:
        nonlocal next_check
        now = monotonic()
        if now >= next_check:
            next_check = now + 0.5
            status = session.exec(select(ShotImageJob.status).where(ShotImageJob.id == job_id)).first()
            if status != archive_status:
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
        if not _job_is_current(session, job.id, archive_status):
            return False
        if job.asset_id is not None:
            first = images[0]
            path = image_path(job, first["filename"])
            with path.open("rb") as stream:
                data = stream.read(comfyui.MAX_IMAGE_BYTES + 1)
            if len(data) > comfyui.MAX_IMAGE_BYTES or hashlib.sha256(data).hexdigest() != first["sha256"]:
                raise ValueError("Asset image changed before publication")
            store_reference(session, job.book_id, job.asset_id, job.workspace, data,
                            path.suffix.removeprefix("."), job.archive_name)
        job.images_json = json.dumps(images)
        job.status, job.error = "succeeded", ""
    except (httpx.HTTPError, comfyui.ComfyError, OSError, ValueError,
            Image.DecompressionBombWarning, Image.DecompressionBombError) as exc:
        _archive_failure(job, exc, "图片下载或写入失败。")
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


def video_record(path: Path, *, timeout: float | None = None) -> dict:
    media = probe_media(path) if timeout is None else probe_media(path, timeout=timeout)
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
            record = video_record(path)
        else:
            with atomic_output_path(path) as temporary:
                with open_connection(session, job.port) as http:
                    check_cancelled()
                    comfyui.download_video(http, json.loads(job.outputs_json)[0], temporary, check_cancelled)
                check_cancelled()
                record = video_record(temporary)
        job.images_json = json.dumps([record])
        job.status, job.error = "succeeded", ""
    except InvalidVideo as exc:
        job.status, job.error = "failed", str(exc)
    except process_runner.TaskCancelledError:
        raise
    except (httpx.HTTPError, comfyui.ComfyError, OSError, RuntimeError, ValueError) as exc:
        _archive_failure(job, exc, "视频下载或校验失败。")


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
        reference.update(archive_name=dependency.archive_name, sha256=first["sha256"], extension=Path(first["filename"]).suffix.removeprefix("."),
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


def queued_batch_order():
    return (ShotMediaBatch.queue_sequence, ShotMediaBatch.created_at, ShotMediaBatch.id)


def queued_batch_positions():
    return select(
        ShotMediaBatch.id, ShotMediaBatch.book_id, ShotMediaBatch.paused,
        func.row_number().over(order_by=queued_batch_order()).label("position"),
    ).where(ShotMediaBatch.status == "queued").subquery()


def active_visual_batch(session: Session) -> ShotMediaBatch | None:
    return session.exec(select(ShotMediaBatch).where(
        ShotMediaBatch.status.in_(("images", "videos")),
        ShotMediaBatch.paused.is_(False),
        ~cloud_gpu.power_blocked(ShotMediaBatch.port),
    ).order_by(*queued_batch_order())).first()


def _start_queued_batches(session: Session) -> None:
    # Run one visual batch to completion (images -> videos) before starting the next.
    if active_visual_batch(session) is not None:
        return
    if session.exec(select(ShotImageJob.id).where(
        ShotImageJob.status.in_(REMOTE_STATUSES)
        | (ShotImageJob.batch_id.is_(None) & ShotImageJob.status.in_(("pending", "waiting_references"))),
    ).limit(1)).first():
        return
    books = set(session.exec(select(ShotMediaBatch.book_id).where(
        ShotMediaBatch.status.in_(BATCH_RUNNING_STATUSES),
    )))
    # Single jobs can share a shot's unique active index with queued work.
    books.update(session.exec(select(ShotImageJob.book_id).where(
        ShotImageJob.batch_id.is_(None),
        ShotImageJob.status.in_((*REMOTE_STATUSES, *ARCHIVE_STATUSES, "pending", "waiting_references")),
    )))
    queued = session.exec(select(ShotMediaBatch).where(
        ShotMediaBatch.status == "queued", ShotMediaBatch.paused.is_(False),
    ).order_by(*queued_batch_order())).all()
    for batch in queued:
        if batch.book_id in books:
            continue
        jobs = session.exec(select(ShotImageJob).where(
            ShotImageJob.batch_id == batch.id, ShotImageJob.status == "queued",
        ))
        for job in jobs:
            has_dependencies = any(ref.get("dependency_id") for ref in json.loads(job.references_json))
            job.status = "waiting_references" if has_dependencies else "pending"
        has_video = session.exec(select(ShotImageJob.id).where(
            ShotImageJob.batch_id == batch.id, ShotImageJob.media_kind == "video",
        ).limit(1)).first()
        batch.status = "videos" if has_video else "images"
        break
    session.flush()


def batch_head(rows, items, phase):
    """Select the next dependency in manifest order, including a not-yet-ready head."""
    if phase == "image":
        refs = [r for r in rows if r.asset_id and r.status != "succeeded"]
        if refs:
            return next((r for r in refs if r.status == "pending"), None)
    by_id = {r.id: r for r in rows}
    key = phase + "_id"
    ordered = (by_id.get(item.get(key)) for item in items) if items else rows
    return next((r for r in ordered if r and r.status in ("pending", "waiting_references")), None)


def ready_visual_ids(session, now, phase=None):
    """Read-only equivalent of the worker's dependency and capacity checks."""
    j, b = ShotImageJob, ShotMediaBatch
    query = select(j.id, j.batch_id).where(
        j.status == "pending", j.next_check <= now, _can_start_job(), _has_dispatch_capacity(after_drain=True),
        ~cloud_gpu.power_blocked(j.port),
    )
    if phase:
        query = query.where(j.media_kind == phase)
    pending = dict(session.exec(query).all())
    parents = {key for key in pending.values() if key}
    ready = {key for key, parent in pending.items() if not parent}
    if not parents:
        return ready
    grouped = {}
    for row in session.exec(select(j.id, j.batch_id, j.status, j.asset_id).where(j.batch_id.in_(parents))
                            .order_by(j.created_at, j.id)):
        grouped.setdefault(row.batch_id, []).append(row)
    for parent in session.exec(select(b.id, b.status, b.items_json).where(b.id.in_(parents))):
        head = batch_head(grouped.get(parent.id, []), json.loads(parent.items_json), parent.status[:-1])
        if head and head.id in pending:
            ready.add(head.id)
    return ready


def _advance_batches(session: Session) -> set[str]:
    begin_immediate(session)
    _start_queued_batches(session)
    runnable_ids = set()
    batches = session.exec(select(ShotMediaBatch).where(ShotMediaBatch.status.in_(("images", "videos")))).all()
    for batch in batches:
        if batch.paused:
            continue
        items = json.loads(batch.items_json)
        key = "image_id" if batch.status == "images" else "video_id"
        jobs = session.exec(select(ShotImageJob.id, ShotImageJob.status, ShotImageJob.asset_id, ShotImageJob.error)
                            .where(ShotImageJob.batch_id == batch.id)
                            .order_by(ShotImageJob.created_at, ShotImageJob.id)).all()
        if batch.status == "images":
            # Reference jobs share the built-in model even when the shot workflow is custom.
            references = [row for row in jobs if row.asset_id is not None and row.status != "succeeded"]
            if references:
                failed = next((row for row in references if row.status in ("failed", "closed")), None)
                if failed:
                    _fail_batch(session, batch, f"参考资产 {failed.asset_id}", failed.error)
                    continue
                first = references[0]
                batch.error = f"参考资产 {first.asset_id}：{first.error}" if first.error else ""
                pending = batch_head(jobs, items, "image")
                if pending:
                    runnable_ids.add(pending.id)
                continue
        current_jobs = {row.id: row for row in jobs}
        stage_items = [item for item in items if item.get(key) is not None] if batch.status == "images" else items
        unfinished = [item for item in stage_items if item[key] not in current_jobs
                      or current_jobs[item[key]].status != "succeeded"]
        if not unfinished:
            batch.error = ""
            if batch.status == "images":
                videos: list[ShotImageJob] = []
                failed_source = None
                for item in items:
                    image_id = item.get("image_id")
                    if image_id is not None:
                        image = session.get(ShotImageJob, image_id)
                        video = ShotImageJob.model_validate_json(image.video_json)
                    else:
                        source_id = item.get("source_image_id")
                        image = session.get(ShotImageJob, source_id) if source_id else None
                        if image is None or image.status != "succeeded" or image.media_kind != "image":
                            failed_source = item
                            break
                        video = ShotImageJob.model_validate_json(item["video_job_json"])
                    video.batch_id = batch.id
                    video.created_at = utc_now_iso()
                    bind_video_source(video, image)
                    videos.append(video)
                if failed_source is not None:
                    reuse_id = failed_source.get("reuse_shot_id") or ""
                    _fail_batch(session, batch, f"{failed_source['shot_id']} · 图片复用",
                                f"复用镜头 {reuse_id} 的源图片不可用。")
                    continue
                for video in videos:
                    session.add(video)
                batch.status = "videos"
            else:
                batch.status = "merge_pending"
            continue
        failed = next((item for item in unfinished if item[key] not in current_jobs
                       or current_jobs[item[key]].status in ("failed", "closed")), None)
        phase = "图片" if key == "image_id" else "视频"
        if failed:
            job = current_jobs.get(failed[key])
            _fail_batch(session, batch, f"{failed['shot_id']} · {phase}生成", job.error if job else "")
            continue
        notice = next((item for item in unfinished if current_jobs[item[key]].error), None)
        batch.error = f"{notice['shot_id']} · {phase}生成：{current_jobs[notice[key]].error}" if notice else ""
        pending = batch_head(jobs, items, batch.status[:-1])
        if pending:
            runnable_ids.add(pending.id)
            if key == "image_id" and pending.status == "pending":
                # Resolve a second shot's asset dependencies before looking for pairs.
                waiting = next((item[key] for item in unfinished[:2]
                                if current_jobs[item[key]].status == "waiting_references"), None)
                if waiting:
                    runnable_ids.add(waiting)
    # Local merging can overlap the next book.
    session.flush()
    _start_queued_batches(session)
    session.commit()
    return runnable_ids


def process_next(session: Session, archive_ready: Event | None = None) -> bool:
    now = time.time()
    job = session.exec(select(ShotImageJob).where(
        ShotImageJob.next_check <= now,
        (ShotImageJob.status.in_(("remote", "waiting_remote")) & (ShotImageJob.prompt_id != ""))
        | (ShotImageJob.status == "submission_unknown"),
    ).order_by(ShotImageJob.next_check, ShotImageJob.created_at)).first()
    if job is None:
        runnable_ids = _advance_batches(session)
        active_batch = active_visual_batch(session)
        allowed = ShotImageJob.id.in_(runnable_ids) | ShotImageJob.batch_id.is_(None)
        job = session.exec(select(ShotImageJob).where(
            ShotImageJob.status == "waiting_references", ShotImageJob.next_check <= now, allowed,
        ).order_by(ShotImageJob.next_check, ShotImageJob.created_at)).first()
    if job is None:
        if active_batch is not None:
            active_phase = "video" if active_batch.status == "videos" else "image"
            allowed_pending = (
                ((ShotImageJob.batch_id == active_batch.id) & ShotImageJob.id.in_(runnable_ids))
                | (ShotImageJob.batch_id.is_(None) & (ShotImageJob.media_kind == active_phase))
            )
        else:
            allowed_pending = ShotImageJob.batch_id.is_(None)
        job = session.exec(select(ShotImageJob).where(
            ShotImageJob.status == "pending", ShotImageJob.next_check <= now,
            allowed_pending, _has_dispatch_capacity(),
        ).outerjoin(ShotMediaBatch, ShotMediaBatch.id == ShotImageJob.batch_id).order_by(
            ShotImageJob.batch_id.is_not(None), ShotImageJob.media_kind,
            *queued_batch_order(), ShotImageJob.created_at, ShotImageJob.id,
        )).first()
    if job is None:
        return False
    if job.status == "pending":
        if (not cloud_gpu.phase_allowed(session, job.media_kind)
                or not cloud_gpu.prepare_dispatch(session, job.port, "visual", job.batch_id, phase=job.media_kind)):
            session.exec(update(ShotImageJob).where(
                ShotImageJob.id == job.id, ShotImageJob.status == "pending", ShotImageJob.next_check <= now,
            ).values(next_check=time.time() + cloud_gpu.RETRY_SECONDS))
            session.commit()
            return True
        _dispatch(session, job)
        return True
    status = job.status
    if status == "submission_unknown":
        _recover_submission(session, job)
    elif status in ("remote", "waiting_remote"):
        _poll(session, job)
    else:
        _prepare_references(session, job)
    ready = job.status == "downloading"
    _finish_iteration(session, job, status)
    if ready and archive_ready is not None:
        archive_ready.set()
    return True


def process_archive(session: Session) -> bool:
    job = session.exec(select(ShotImageJob).where(
        (ShotImageJob.status == "downloading") | (
            (ShotImageJob.status == "waiting_download") & (ShotImageJob.next_check > 0)
            & (ShotImageJob.next_check <= time.time())
        ),
    ).order_by(ShotImageJob.started_at, ShotImageJob.created_at, ShotImageJob.id)).first()
    if job is None:
        return False
    status = job.status
    try:
        locked = _download(session, job)
    except process_runner.TaskCancelledError:
        session.rollback()
        return True
    _finish_iteration(session, job, status, locked=locked)
    return True


def _finish_iteration(session: Session, job: ShotImageJob, status: str, *, locked: bool = False) -> None:
    if not locked and not _job_is_current(session, job.id, status):
        session.rollback()
        return
    if job.status in ("succeeded", "failed"):
        job.finished_at = time.time()
    session.add(job)
    session.commit()


def start_worker() -> tuple[Event, Thread]:
    stop = Event()
    archive_ready = Event()
    scheduler_ready = Event()
    with Session(engine) as session:
        session.exec(update(ShotImageJob).where(ShotImageJob.status == "submitting").values(
            status="submission_unknown", error="应用在提交期间退出，将自动核对云端队列和历史。",
            next_check=0,
        ))
        session.commit()

    def archive() -> None:
        while not stop.is_set():
            archive_ready.clear()
            try:
                with Session(engine) as session:
                    if process_archive(session):
                        scheduler_ready.set()
                        continue
            except Exception:
                logger.exception("Shot media archive iteration failed")
            archive_ready.wait(1)

    def run() -> None:
        archive_worker = Thread(target=archive, name="shot-media-archive", daemon=True)
        manager = comfy_memory.MemoryManager()
        archive_worker.start()
        try:
            while not stop.is_set():
                scheduler_ready.clear()
                delay = 1.0
                try:
                    with Session(engine) as monitor_session:
                        manager.tick(monitor_session)
                    with Session(engine) as session:
                        if process_next(session, archive_ready):
                            continue
                        next_poll = session.exec(select(func.min(ShotImageJob.next_check)).where(
                            ShotImageJob.status.in_(("remote", "waiting_remote")),
                            ShotImageJob.prompt_id != "",
                        )).one()
                        if next_poll is not None:
                            delay = min(delay, max(0, next_poll - time.time()))
                except Exception:
                    logger.exception("Shot media scheduler iteration failed")
                scheduler_ready.wait(delay)
        finally:
            archive_ready.set()
            # The parent must remain alive until its archive child stops. The
            # application lifecycle applies a single deadline to the whole tree.
            archive_worker.join()

    worker = Thread(target=run, name="shot-image-queue", daemon=True)
    worker.start()
    return stop, worker
