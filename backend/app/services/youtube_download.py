import errno
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from app.infrastructure.platform_support import find_tool

from sqlalchemy import update
from sqlmodel import Session, select

from app.config import DEFAULT_WORKSPACE_DIR, get_settings
from app.database import begin_immediate, engine
from app.infrastructure import ffmpeg, process_runner
from app.infrastructure.atomic_files import write_text_atomic
from app.infrastructure.file_storage import ensure_inside_workspace
from app.infrastructure.output_names import safe_file_stem
from app.models.youtube_download import YouTubeDownloadTask
from app.shared.time import utc_now_iso


logger = logging.getLogger(__name__)
ACTIVE = ("running", "cancelling")
RETRYABLE = ("failed", "cancelled", "interrupted")
PROCESS_KEY = "youtube-download-worker"
WINDOW_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_wake = threading.Event()
_video_id = re.compile(r"[A-Za-z0-9_-]{11}")


def parse_video_id(value: str) -> str:
    try:
        url = urlsplit(value.strip())
        if url.scheme not in {"http", "https"} or url.username or url.password or url.port is not None:
            raise ValueError
        if url.hostname == "youtu.be":
            candidate = url.path.removeprefix("/")
        elif url.hostname in {"youtube.com", "www.youtube.com", "m.youtube.com"}:
            if url.path == "/watch":
                candidates = parse_qs(url.query).get("v", [])
                candidate = candidates[0] if len(candidates) == 1 else ""
            else:
                candidate = url.path.removeprefix("/shorts/") if url.path.startswith("/shorts/") else ""
        else:
            candidate = ""
        if _video_id.fullmatch(candidate):
            return candidate
    except ValueError:
        pass
    raise ValueError("请输入有效的 YouTube 单个视频、短链接或 Shorts 链接")


def tool_path(value: str, name: str) -> str:
    value = value.strip()
    expected = f"{name}.exe" if os.name == "nt" else name
    if not value:
        installed = DEFAULT_WORKSPACE_DIR / "tools" / "youtube" / expected
        if installed.is_file() and (os.name != "posix" or os.access(installed, os.X_OK)):
            return str(installed.resolve())
        found = find_tool(expected)
        return str(Path(found).resolve()) if found else ""
    path = Path(value).expanduser()
    if not path.is_absolute() or path.name.lower() != expected or str(path).startswith(("\\\\", "//")):
        raise ValueError(f"请选择本地 {expected} 的完整路径")
    return str(path)


def _tools() -> tuple[str, str, str]:
    settings = get_settings()
    paths = []
    for value, name in ((settings.yt_dlp_path, "yt-dlp"), (settings.youtube_deno_path, "deno")):
        path = tool_path(value, name)
        if not path or not Path(path).is_file() or (os.name == "posix" and not os.access(path, os.X_OK)):
            raise ValueError(f"未找到 {name}，请安装并配置工具路径")
        paths.append(path)
    try:
        ffmpeg.ensure_ffmpeg_available()
    except RuntimeError as exc:
        raise ValueError("未找到 FFmpeg 或 ffprobe，请在系统设置中安装或配置") from exc
    return paths[0], paths[1], ffmpeg.ffmpeg_executable()


def tool_status() -> dict:
    settings = get_settings()
    result = {"firefox_session": settings.youtube_firefox_session, "yt_dlp_path": settings.yt_dlp_path, "deno_path": settings.youtube_deno_path,
              "yt_dlp_version": None, "deno_version": None, "error": None}
    try:
        yt_dlp, deno, _ = _tools()
        for path, name, key in ((yt_dlp, "yt-dlp", "yt_dlp_version"), (deno, "Deno", "deno_version")):
            args = ["--ignore-config", "--no-plugin-dirs", "--version"] if name == "yt-dlp" else ["--version"]
            try:
                output = subprocess.run(
                    [path, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                    check=True, timeout=8, creationflags=WINDOW_FLAGS,
                )
                result[key] = next(iter(output.stdout.splitlines()), "")[:100]
                version = result[key]
                if not version:
                    raise ValueError(f"{name} 未返回版本")
                if name == "Deno":
                    parsed = re.match(r"deno (\d+)\.(\d+)\.(\d+)", version)
                    if not parsed or tuple(map(int, parsed.groups())) < (2, 3, 0):
                        raise ValueError("YouTube 下载需要 Deno 2.3.0 或更新版本")
            except (OSError, subprocess.SubprocessError) as exc:
                raise ValueError(f"无法运行 {name}，请检查工具路径和版本") from exc
    except (OSError, ValueError) as exc:
        result["error"] = str(exc)
    return result


def _download_directory(task: YouTubeDownloadTask) -> Path:
    workspace = Path(task.workspace)
    return ensure_inside_workspace(workspace / "youtube-downloads", workspace)


def _legacy_directory(task: YouTubeDownloadTask) -> Path:
    downloads = _download_directory(task)
    return ensure_inside_workspace(downloads / task.id, downloads)


def output_file(task: YouTubeDownloadTask) -> Path:
    if task.published_filename:
        directory = _download_directory(task)
        path = directory / task.published_filename
        ensure_inside_workspace(path, directory)
        return path
    directory = _legacy_directory(task)
    return ensure_inside_workspace(directory / (task.output_filename or f"{task.video_id}.mp4"), directory)


def _title_stem(task: YouTubeDownloadTask) -> str:
    title = task.title or ""
    if title.lower().endswith(".mp4"):
        title = title[:-4]
    return safe_file_stem(title, task.video_id, limit=100)


def _reserve_filename(session: Session, task: YouTubeDownloadTask) -> str:
    directory = _download_directory(task)
    directory.mkdir(parents=True, exist_ok=True)
    reserved = {name.casefold() for name in session.exec(select(YouTubeDownloadTask.published_filename).where(
        YouTubeDownloadTask.workspace == task.workspace, YouTubeDownloadTask.published_filename.is_not(None),
    ))}
    stem = _title_stem(task)
    filename = f"{stem}.mp4"
    number = 2
    while filename.casefold() in reserved or os.path.lexists(directory / filename):
        filename = f"{stem} ({number}).mp4"
        number += 1
    return filename


def _staging_directory(task: YouTubeDownloadTask) -> Path:
    workspace = Path(task.workspace)
    return ensure_inside_workspace(workspace / ".youtube-download-staging" / task.id / str(task.staging_generation), workspace)


def _publication_digest(task: YouTubeDownloadTask) -> Path:
    # Keep the receipt across staging generations until the completion commit.
    workspace = Path(task.workspace)
    directory = ensure_inside_workspace(workspace / ".youtube-download-staging" / task.id, workspace)
    return directory / "publish.sha256"


def _video_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            process_runner.check_cancelled(PROCESS_KEY)
            digest.update(chunk)
    return digest.hexdigest()


def wake_worker() -> None:
    _wake.set()


def recover_tasks(session: Session) -> None:
    # A child may outlive a hard shutdown. Give the next attempt its own staging directory.
    for old, new in (("running", "interrupted"), ("cancelling", "cancelled")):
        session.execute(update(YouTubeDownloadTask).where(YouTubeDownloadTask.status == old).values(
            status=new, stage=None, progress=None,
            published_filename=None if old == "cancelling" else YouTubeDownloadTask.published_filename,
            staging_generation=YouTubeDownloadTask.staging_generation + 1,
        ))
    session.commit()


def start_worker() -> tuple[threading.Event, threading.Thread]:
    stop = threading.Event()
    thread = threading.Thread(target=_worker, args=(stop,), name="youtube-download", daemon=True)
    thread.start()
    return stop, thread


def stop_worker() -> None:
    process_runner.cancel(PROCESS_KEY)
    wake_worker()


def _worker(stop: threading.Event) -> None:
    while not stop.is_set():
        _wake.clear()
        try:
            if process_next(stop):
                continue
        except Exception:
            logger.exception("YouTube download worker failed")
        _wake.wait(1)


def _claim_task(stop: threading.Event) -> YouTubeDownloadTask | None:
    with Session(engine, expire_on_commit=False) as session:
        begin_immediate(session)
        if stop.is_set() or session.exec(select(YouTubeDownloadTask.id).where(
            YouTubeDownloadTask.status.in_(ACTIVE)
        )).first():
            return None
        task = session.exec(select(YouTubeDownloadTask).where(
            YouTubeDownloadTask.status == "queued"
        ).order_by(YouTubeDownloadTask.created_at, YouTubeDownloadTask.id).limit(1)).first()
        if task:
            task.status = "running"
            task.stage = "preparing"
            task.started_at = utc_now_iso()
            session.commit()
        return task


def process_next(stop: threading.Event) -> bool:
    # Register before the claim becomes visible so cancellation can also stop preparation.
    process_runner.begin(PROCESS_KEY, "youtube_download")
    try:
        task = _claim_task(stop)
        if not task:
            return False
        try:
            if stop.is_set():
                raise process_runner.TaskCancelledError()
            source, media = _prepare_output(task)
            _finish(task.id, stop, source=source, media=media)
        except Exception as exc:
            if not isinstance(exc, (ValueError, RuntimeError, OSError, subprocess.SubprocessError)):
                logger.exception("Could not complete YouTube download %s", task.id)
            _finish(task.id, stop, error=str(exc)[:400] or "视频下载失败")
    finally:
        process_runner.finish(PROCESS_KEY)
    return True


def _publish_copy(temporary: Path, destination: Path) -> None:
    """Atomically publish on the destination volume without overwriting another file."""
    if sys.platform == "darwin":
        import ctypes

        rename = ctypes.CDLL(None, use_errno=True).renamex_np
        rename.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
        if rename(os.fsencode(temporary), os.fsencode(destination), 0x00000004):  # RENAME_EXCL
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), str(destination))
    elif os.name == "nt":
        temporary.rename(destination)  # Windows rename fails if destination exists.
    else:
        os.link(temporary, destination)


def _publish(session: Session, task: YouTubeDownloadTask, source: Path,
             destination: Path, stop: threading.Event) -> None:
    try:
        if os.name == "nt":
            source.rename(destination)
            return
        destination.hardlink_to(source)
    except OSError as exc:
        if exc.errno not in {errno.EXDEV, errno.EPERM, errno.EOPNOTSUPP} and getattr(exc, "winerror", None) != 17:
            raise
        # The filename reservation is durable. Do not hold SQLite's only writer
        # while copying a large file. Re-check cancellation before publishing.
        session.commit()
        with tempfile.NamedTemporaryFile(dir=destination.parent, suffix=".tmp", delete=False) as file:
            temporary = Path(file.name)
        try:
            shutil.copy2(source, temporary)
            begin_immediate(session)
            session.refresh(task)
            if stop.is_set() or task.status != "running":
                task.published_filename = None
                return
            _publish_copy(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
    source.unlink()


def _finish(task_id: str, stop: threading.Event, *, source: Path | None = None,
            media: dict | None = None, error: str | None = None) -> None:
    with Session(engine, expire_on_commit=False) as session:
        begin_immediate(session)
        task = session.get(YouTubeDownloadTask, task_id)
        if (task.status == "running" and not stop.is_set() and source is not None
                and media is not None and not task.published_filename):
            # Hash outside SQLite's write lock. A filename alone cannot prove ownership.
            receipt = _publication_digest(task)
            task.published_filename = _reserve_filename(session, task)
            session.commit()
            write_text_atomic(receipt, _video_digest(source))
            begin_immediate(session)
            session.refresh(task)
            if stop.is_set() or task.status != "running":
                task.published_filename = None
        if task.status == "running" and not stop.is_set() and source is not None and media is not None:
            destination = output_file(task)
            if source != destination:
                try:
                    _publish(session, task, source, destination, stop)
                except FileExistsError:
                    task.published_filename = None
                    session.commit()
                    raise ValueError("保存时出现同名文件，请重试") from None
        if task.status == "cancelling":
            task.published_filename = None
            task.status = "cancelled"
        elif stop.is_set():
            task.status = "interrupted"
        elif source is not None and media is not None:
            task.status = "completed"
            task.width = media["width"]
            task.height = media["height"]
        else:
            task.status = "failed"
            task.error = error
        task.stage = None
        task.progress = None
        task.finished_at = utc_now_iso()
        staging = _staging_directory(task) if task.status == "completed" else None
        session.commit()
    if staging is not None or not task.published_filename:
        try:
            _publication_digest(task).unlink(missing_ok=True)
        except (OSError, ValueError):
            logger.warning("Could not remove download receipt for %s", task_id)
    if staging is not None:
        for directory in (staging, staging.parent):
            try:
                directory.rmdir()
            except FileNotFoundError:
                continue
            except OSError:
                break


def _progress(task_id: str, stage: str, progress: float | None = None, title: str | None = None) -> None:
    values = {"stage": stage, "progress": progress}
    if title:
        values["title"] = title[:300]
    with Session(engine) as session:
        session.execute(update(YouTubeDownloadTask).where(
            YouTubeDownloadTask.id == task_id, YouTubeDownloadTask.status == "running"
        ).values(**values))
        session.commit()


def _prepare_output(task: YouTubeDownloadTask) -> tuple[Path, dict]:
    process_runner.check_cancelled(PROCESS_KEY)
    # Publishing can succeed just before the application loses its database transaction.
    if task.published_filename:
        final = output_file(task)
        receipt = _publication_digest(task)
        if final.is_file() and not receipt.is_symlink() and receipt.is_file() and receipt.stat().st_size == 64:
            if receipt.read_bytes() == _video_digest(final).encode("ascii"):
                return final, _probe(final, task.quality)
        # Leave unverified files untouched and reserve a fresh name when ready.
        with Session(engine) as session:
            session.execute(update(YouTubeDownloadTask).where(
                YouTubeDownloadTask.id == task.id, YouTubeDownloadTask.status == "running",
            ).values(published_filename=None))
            session.commit()
        task.published_filename = None
    legacy = _legacy_directory(task)
    legacy_title = ensure_inside_workspace(legacy / f"{_title_stem(task)}.mp4", legacy)
    legacy_video = ensure_inside_workspace(legacy / (task.output_filename or f"{task.video_id}.mp4"), legacy)
    for final in (legacy_title, legacy_video):
        if final.is_file():
            return final, _probe(final, task.quality)
    staging = _staging_directory(task)
    staging.mkdir(parents=True, exist_ok=True)
    reported = _run_download(task, staging)
    path = ensure_inside_workspace(staging / reported, staging)
    if path != staging / f"{task.video_id}.mp4" or not path.is_file():
        raise ValueError("下载工具未返回预期的 MP4 文件")
    process_runner.check_cancelled(PROCESS_KEY)
    _progress(task.id, "verifying")
    try:
        return path, _probe(path, task.quality)
    except (ValueError, RuntimeError):
        path.unlink()
        raise


def _probe(path: Path, quality: int) -> dict:
    media = ffmpeg.probe_media(path, timeout=15)
    if not (media["video_stream_count"] and media["audio_stream_count"] and media["duration_ms"]
            and media["duration_ms"] > 0 and media["width"] and media["height"]
            and min(media["width"], media["height"]) <= quality
            and "mp4" in (media["format_name"] or "").split(",")):
        raise ValueError("下载结果缺少有效的 MP4 音视频轨道，或画质超出所选上限")
    return media


def _command(task: YouTubeDownloadTask) -> list[str]:
    yt_dlp, deno, ffmpeg_path = _tools()
    video = f"[ext=mp4][vcodec^=avc1][height<={task.quality}]"
    # For portrait videos, the width is the short edge used by the quality preset.
    portrait = f"[ext=mp4][vcodec^=avc1][width<={task.quality}][height>{task.quality}]"
    audio = "[ext=m4a][acodec^=mp4a]"
    selector = (
        f"bv{portrait}+ba{audio}/b{portrait}[acodec^=mp4a]/"
        f"bv{video}+ba{audio}/b{video}[acodec^=mp4a]"
    )
    return [
        yt_dlp, "--ignore-config", "--no-plugin-dirs", "--no-remote-components",
        *(["--cookies-from-browser", "firefox"] if get_settings().youtube_firefox_session else []),
        "--no-js-runtimes", "--js-runtimes", f"deno:{deno}", "--encoding", "utf-8",
        "--no-playlist", "--use-extractors", "youtube", "--no-cache-dir",
        "--match-filters", "live_status = not_live", "--match-filters", "live_status = was_live",
        "--continue", "--abort-on-unavailable-fragments", "--socket-timeout", "15",
        "--retries", "3", "--fragment-retries", "3", "--ffmpeg-location", ffmpeg_path,
        "--no-simulate", "--newline", "--progress", "--progress-delta", "1",
        "--progress-template", "download:TAF_PROGRESS %(progress)j",
        "--progress-template", "postprocess:TAF_POSTPROCESS",
        "--print", "before_dl:TAF_TITLE %(title)j",
        "--print", "after_move:TAF_FILE %(filepath)j",
        "--format", selector, "--merge-output-format", "mp4",
        "--output", "%(id)s.%(ext)s",
        "--", f"https://www.youtube.com/watch?v={task.video_id}",
    ]


def _run_download(task: YouTubeDownloadTask, staging: Path) -> str:
    command = _command(task)
    process_runner.check_cancelled(PROCESS_KEY)
    with subprocess.Popen(
        command, start_new_session=os.name == "posix", cwd=staging, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", creationflags=WINDOW_FLAGS, shell=False,
    ) as child:
        process_runner.register_process(PROCESS_KEY, child)
        reported = ""
        error = ""
        try:
            for line in child.stdout:
                process_runner.check_cancelled(PROCESS_KEY)
                kind, _, payload = line.strip().partition(" ")
                if kind == "TAF_FILE":
                    reported = json.loads(payload)
                elif kind == "TAF_TITLE":
                    _progress(task.id, "downloading", title=json.loads(payload))
                elif kind == "TAF_PROGRESS":
                    progress = json.loads(payload)
                    total = progress.get("total_bytes") or progress.get("total_bytes_estimate")
                    downloaded = progress.get("downloaded_bytes")
                    percent = min(100, round(downloaded * 100 / total, 1)) if total and downloaded is not None else None
                    _progress(task.id, "downloading", percent)
                elif kind == "TAF_POSTPROCESS":
                    _progress(task.id, "merging")
                elif line.startswith("ERROR:"):
                    error = payload
            process_runner.check_cancelled(PROCESS_KEY)
            if child.wait() or not reported:
                raise ValueError(_download_error(error))
        except Exception:
            process_runner.cancel(PROCESS_KEY)
            raise
        finally:
            process_runner.unregister_process(PROCESS_KEY, child)
    return reported


def _download_error(error: str) -> str:
    detail = error.lower()
    if "requested format is not available" in detail:
        return "没有符合所选画质的 MP4 音视频轨道，请选择其他画质后重新创建任务"
    if "sign in" in detail or "private video" in detail:
        return "请确认 Firefox 中的账号可以播放此视频，启用 Firefox 登录态后重试"
    if "no space left" in detail or "not enough space" in detail:
        return "磁盘空间不足，请释放空间后重试"
    if any(reason in detail for reason in ("timed out", "unable to download", "network", "http error")):
        return "下载请求失败，请检查网络、视频可用性和 yt-dlp 版本后重试"
    return "未能下载此视频，请确认链接可用、视频已发布，并检查 yt-dlp 版本"
