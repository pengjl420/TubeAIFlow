import sys
import threading
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException, Request
from sqlmodel import Session, create_engine

from app import database
from app.api import youtube_downloads as api
from app.models.youtube_download import YouTubeDownloadTask
from app.services import youtube_download as downloads


VIDEO_ID = "a1B2c3D4e5F"


@pytest.fixture
def download_db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'app.db'}", connect_args={"check_same_thread": False})
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(downloads, "engine", engine)
    database._apply_migrations(target_version=57)
    with engine.begin() as connection:
        # v57's create step uses current model metadata. Reproduce the deployed v57 columns.
        for name in ("started_at", "finished_at", "output_filename", "published_filename"):
            connection.exec_driver_sql(f"ALTER TABLE youtube_download_tasks DROP COLUMN {name}")
        connection.exec_driver_sql(
            "INSERT INTO youtube_download_tasks (id, video_id, quality, workspace, status, staging_generation, title, created_at) "
            "VALUES ('legacy', ?, 720, ?, 'completed', 0, '旧标题', '2026-11-25T00:00:00+00:00')",
            (VIDEO_ID, str(tmp_path)),
        )
    database._apply_migrations()
    yield engine
    engine.dispose()


@pytest.mark.parametrize("url", [
    f"https://www.youtube.com/watch?v={VIDEO_ID}&list=PL_example",
    f"https://youtu.be/{VIDEO_ID}?si=discarded",
    f"https://www.youtube.com/shorts/{VIDEO_ID}",
])
def test_normalizes_single_video(url):
    assert downloads.parse_video_id(url) == VIDEO_ID


@pytest.mark.parametrize("url", [
    f"https://youtube.com.example.com/watch?v={VIDEO_ID}",
    f"https://youtube.com@127.0.0.1/watch?v={VIDEO_ID}",
    f"https://www.youtube.com/watch?v={VIDEO_ID}&v={VIDEO_ID}",
    "https://www.youtube.com/playlist?list=PL_example",
])
def test_rejects_unsupported_url(url):
    with pytest.raises(ValueError):
        downloads.parse_video_id(url)


@pytest.mark.parametrize("existing_file", [False, True])
def test_download_publishes_probe_verified_output(tmp_path, monkeypatch, download_db, existing_file):
    engine = download_db
    output_dir = tmp_path / "youtube-downloads"
    original = output_dir / "测试视频_第一集.mp4"
    if existing_file:
        output_dir.mkdir()
        original.write_bytes(b"existing-video")
    script = """
import json
from pathlib import Path

path = Path('a1B2c3D4e5F.mp4')
print('TAF_TITLE ' + json.dumps('测试视频:第一集'))
print('TAF_PROGRESS {"downloaded_bytes": 12, "total_bytes": 24}')
print('TAF_POSTPROCESS')
path.write_bytes(b'fake-video')
print('TAF_FILE ' + json.dumps(str(path)))
"""
    monkeypatch.setattr(downloads, "_command", lambda task: [sys.executable, "-X", "utf8", "-c", script])
    monkeypatch.setattr(downloads.ffmpeg, "probe_media", lambda *args, **kwargs: {
        "video_stream_count": 1, "audio_stream_count": 1, "duration_ms": 1000,
        "width": 1280, "height": 720, "format_name": "mov,mp4",
    })
    monkeypatch.setattr(api, "get_settings", lambda: SimpleNamespace(workspace_dir=tmp_path))
    with Session(engine) as session:
        task_id = api.create_task(api.DownloadRequest(url=f"https://youtu.be/{VIDEO_ID}", quality=720), session)["data"]["id"]

    assert downloads.process_next(threading.Event())
    with Session(engine) as session:
        task = next(item for item in api.list_tasks(session)["data"] if item["id"] == task_id)
        assert task["status"] == "completed", task["error"]
        assert task["title"] == "测试视频:第一集"
        assert task["height"] == 720
        assert task["created_at"] <= task["started_at"] <= task["completed_at"]
        assert task["elapsed_seconds"] >= 0
        output = downloads.output_file(session.get(YouTubeDownloadTask, task_id))
        assert output == (output_dir / "测试视频_第一集 (2).mp4" if existing_file else original)
        assert task["output_path"] == str(output)
        assert output.read_bytes() == b"fake-video"
        assert not any(path.is_dir() for path in output_dir.iterdir())
        assert not (tmp_path / ".youtube-download-staging" / task_id).exists()
        if existing_file:
            assert original.read_bytes() == b"existing-video"


def test_batch_validates_all_urls_before_creating_tasks(tmp_path, monkeypatch, download_db):
    monkeypatch.setattr(api, "get_settings", lambda: SimpleNamespace(workspace_dir=tmp_path))
    first = f"https://youtu.be/{VIDEO_ID}"
    second = "https://www.youtube.com/watch?v=Z9y8X7w6V5u"

    app = FastAPI()
    app.include_router(api.router)
    assert "post" in app.openapi()["paths"]["/tools/youtube-downloads/tasks/batch"]
    with Session(download_db) as session:
        with pytest.raises(HTTPException) as error:
            api.create_batch(api.BatchDownloadRequest(urls=[first, "invalid"]), session)
        assert "第 2 个链接" in error.value.detail["error"]
        legacy, = api.list_tasks(session)["data"]
        assert legacy["started_at"] is legacy["completed_at"] is legacy["elapsed_seconds"] is None
        assert legacy["output_path"] == str(tmp_path / "youtube-downloads" / "legacy" / f"{VIDEO_ID}.mp4")

        tasks = api.create_batch(api.BatchDownloadRequest(urls=[first, second], quality=480), session)["data"]
        assert [task["video_id"] for task in tasks] == [VIDEO_ID, "Z9y8X7w6V5u"]
        assert all(task["status"] == "queued" and task["quality"] == 480 for task in tasks)
        assert len(api.list_tasks(session)["data"]) == 3


def test_recover_cancel_and_retry_preserve_task_identity(tmp_path, download_db):
    engine = download_db
    with Session(engine) as session:
        task = YouTubeDownloadTask(video_id=VIDEO_ID, quality=1080, workspace=str(tmp_path), status="running")
        session.add(task)
        session.commit()
        task_id = task.id
        downloads.recover_tasks(session)

        assert api.list_tasks(session)["data"][0]["status"] == "interrupted"
        assert session.get(YouTubeDownloadTask, task_id).staging_generation == 1
        assert api.retry_task(task_id, session)["data"]["status"] == "queued"
        assert api.cancel_task(task_id, session)["data"]["status"] == "cancelled"
        assert api.retry_task(task_id, session)["data"]["id"] == task_id


def test_rejects_cross_origin_request():
    request = Request({
        "type": "http", "path": "/api/tools/youtube-downloads/tasks",
        "scheme": "http", "server": ("127.0.0.1", 18080), "client": ("127.0.0.1", 50000),
        "headers": [(b"origin", b"https://example.com")],
    })
    with pytest.raises(HTTPException) as error:
        api.require_local(request)
    assert error.value.status_code == 403


def test_probe_rejects_video_without_audio(tmp_path, monkeypatch):
    monkeypatch.setattr(downloads.ffmpeg, "probe_media", lambda *args, **kwargs: {
        "video_stream_count": 1, "audio_stream_count": 0, "duration_ms": 1000,
        "width": 1280, "height": 720, "format_name": "mov,mp4",
    })
    with pytest.raises(ValueError, match="音视频轨道"):
        downloads._probe(tmp_path / "video.mp4", 720)


def test_running_download_can_be_cancelled(tmp_path, monkeypatch, download_db):
    engine = download_db
    script = "import time; print('TAF_TITLE \"example\"', flush=True); time.sleep(30)"
    monkeypatch.setattr(downloads, "_command", lambda task: [sys.executable, "-c", script])
    started = threading.Event()
    original = downloads._progress

    def record_progress(*args, **kwargs):
        original(*args, **kwargs)
        started.set()

    monkeypatch.setattr(downloads, "_progress", record_progress)
    with Session(engine) as session:
        task = YouTubeDownloadTask(video_id=VIDEO_ID, quality=1080, workspace=str(tmp_path))
        session.add(task)
        session.commit()
        task_id = task.id

    worker = threading.Thread(target=downloads.process_next, args=(threading.Event(),))
    worker.start()
    try:
        assert started.wait(5)
        with Session(engine) as session:
            api.cancel_task(task_id, session)
        worker.join(5)
        assert not worker.is_alive()
        with Session(engine) as session:
            assert api.list_tasks(session)["data"][0]["status"] == "cancelled"
    finally:
        if worker.is_alive():
            downloads.stop_worker()
            worker.join(10)


@pytest.mark.parametrize("action", ["success", "collision", "cancel"])
def test_publish_copy_releases_writer_and_never_replaces_another_file(
    tmp_path, monkeypatch, download_db, action,
):
    import errno
    from pathlib import Path

    source = tmp_path / "source.mp4"
    source.write_bytes(b"download")
    destination = tmp_path / "youtube-downloads" / "title.mp4"
    with Session(download_db) as session:
        session.add(YouTubeDownloadTask(id="copy", video_id=VIDEO_ID, quality=720,
                                        workspace=str(tmp_path), title="title", status="running"))
        session.commit()

    def cross_device(*_):
        raise OSError(errno.EXDEV, "different volumes")

    def copy_file(src, temp):
        with Session(download_db) as writer:
            writer.connection().exec_driver_sql("PRAGMA busy_timeout=1")
            database.begin_immediate(writer)
            if action == "cancel":
                writer.get(YouTubeDownloadTask, "copy").status = "cancelling"
            writer.commit()
        temp.write_bytes(src.read_bytes())
        if action == "collision":
            destination.write_bytes(b"other")

    args = dict(source=source, media={"width": 1280, "height": 720})
    with monkeypatch.context() as copy_patch:
        if sys.platform == "win32":
            rename = Path.rename
            copy_patch.setattr(Path, "rename", lambda path, target: (
                cross_device() if path == source else rename(path, target)
            ))
        else:
            copy_patch.setattr(Path, "hardlink_to", cross_device)
        copy_patch.setattr(downloads.shutil, "copy2", copy_file)
        if action == "collision":
            with pytest.raises(ValueError, match="同名"):
                downloads._finish("copy", threading.Event(), **args)
        else:
            downloads._finish("copy", threading.Event(), **args)
    if action == "collision":
        assert destination.read_bytes() == b"other"
    elif action == "success":
        assert destination.read_bytes() == b"download"
    else:
        assert not destination.exists()
        destination.write_bytes(b"other")
        with Session(download_db) as session:
            task = session.get(YouTubeDownloadTask, "copy")
            assert task.status == "cancelled" and task.published_filename is None
            api.retry_task(task.id, session)
        _retry_with_fake_video(monkeypatch, download_db, "copy", b"new download")
        assert destination.read_bytes() == b"other"
        assert destination.with_name("title (2).mp4").read_bytes() == b"new download"
    assert source.exists() == (action != "success")
    assert not list(destination.parent.glob("*.tmp"))


def _retry_with_fake_video(monkeypatch, engine, task_id, expected):
    def download(task, staging):
        path = staging / f"{task.video_id}.mp4"
        path.write_bytes(b"new download")
        return path.name

    monkeypatch.setattr(downloads, "_run_download", download)
    monkeypatch.setattr(downloads, "_probe", lambda *_: {"width": 1280, "height": 720})
    assert downloads.process_next(threading.Event())
    with Session(engine) as session:
        task = session.get(YouTubeDownloadTask, task_id)
        assert task.status == "completed"
        assert downloads.output_file(task).read_bytes() == expected


@pytest.mark.parametrize("replace", [False, True])
def test_retry_verifies_file_after_crash_before_completion(tmp_path, monkeypatch, download_db, replace):
    with Session(download_db) as session:
        session.add(YouTubeDownloadTask(id="crash", video_id=VIDEO_ID, quality=720,
                                        workspace=str(tmp_path), title="title", status="running"))
        session.commit()

    source = tmp_path / "source.mp4"
    source.write_bytes(b"original")
    publish = downloads._publish

    def publish_then_crash(*args):
        publish(*args)
        raise RuntimeError("crash")

    with monkeypatch.context() as interrupted:
        interrupted.setattr(downloads, "_publish", publish_then_crash)
        with pytest.raises(RuntimeError, match="crash"):
            downloads._finish("crash", threading.Event(), source=source, media={"width": 1280, "height": 720})
    final = tmp_path / "youtube-downloads" / "title.mp4"
    assert final.read_bytes() == b"original"
    if replace:
        final.write_bytes(b"replaced")
    with Session(download_db) as session:
        downloads.recover_tasks(session)
        api.retry_task("crash", session)
    _retry_with_fake_video(monkeypatch, download_db, "crash", b"new download" if replace else b"original")
    assert final.read_bytes() == (b"replaced" if replace else b"original")
