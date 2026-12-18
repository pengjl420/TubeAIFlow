import errno
import hashlib
import io
import json
import re
import shutil
import socket
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from uuid import uuid4

import httpx
import paramiko
import pytest
from fastapi import UploadFile
from fastapi.testclient import TestClient
from openpyxl import Workbook
from PIL import Image
from sqlalchemy import event
from sqlmodel import Session, create_engine

from app import database
from app.api import shot_books, shot_connections, shot_images, shot_media_batches
from app.services import shot_generation_service
from app.shared.errors import AppError
from app.services import shot_media_delivery as delivery
from app.services import shot_workflows
from app.database import get_session
from app.infrastructure import ffmpeg
from app.integrations import comfyui, ssh_password, ssh_tunnel
from app.main import app
from app.models.cloud_gpu import CloudGPUInstance, GPUDispatch
from app.models.cloud_tts import CloudTTSTest
from app.models.cloud_voice_batch import CloudVoiceBatch
from app.models.shot_book import (
    BookAsset, BookAssetImage, BookCue, BookIssue, BookShot, BookShotAsset, BookShotCue, ShotBook, ShotFields,
)
from app.models.shot_image import PendingExportCleanup, ShotGenerationDefaults, ShotImageConnection, ShotImageJob, ShotMediaBatch
from app.models.video_plan import VideoPlan
from app.models.video_production import VideoProduction, VideoProductionEvent
from app.models.voice_generation import VoiceGenerationTask
from app.services import shot_image_queue as queue


@pytest.fixture
def setup(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")
    for model in (VideoPlan, VoiceGenerationTask, ShotBook, BookShot, BookAsset, BookAssetImage, BookShotAsset, BookCue, BookShotCue, BookIssue,
                  ShotImageConnection, ShotGenerationDefaults, ShotImageJob, ShotMediaBatch, PendingExportCleanup, CloudGPUInstance, GPUDispatch,
                  VideoProduction, VideoProductionEvent, CloudTTSTest, CloudVoiceBatch):
        model.__table__.create(engine)
    with Session(engine) as session:
        session.add(ShotBook(id="book", workbook_name="shots.xlsx", project_title="Example", schema_version="1",
                             source_kind="srt", source_name="example", source_sha256="x", aspect_ratio="16:9",
                             style_prompt="film grain", style_negative_prompt="blur"))
        session.add(BookShot(book_id="book", shot_id="s1", shot_order=1, start_ms=0, end_ms=1000,
                             duration_ms=1000, visual_source="generate_image", visual_description="A lighthouse",
                             image_prompt="weathered lighthouse", negative_prompt="rain"))
        session.commit()

    def sessions():
        with Session(engine) as session:
            yield session

    secrets = {}
    monkeypatch.setattr(shot_images, "get_settings", lambda: SimpleNamespace(workspace_dir=tmp_path))
    monkeypatch.setattr(shot_generation_service, "get_settings", lambda: SimpleNamespace(workspace_dir=tmp_path))
    monkeypatch.setattr(shot_media_batches, "get_settings", lambda: SimpleNamespace(workspace_dir=tmp_path))
    monkeypatch.setattr(shot_books, "get_settings", lambda: SimpleNamespace(workspace_dir=tmp_path))
    monkeypatch.setattr(queue.credential_store, "store_secret", secrets.__setitem__)
    monkeypatch.setattr(queue.credential_store, "load_secret", lambda key: secrets.get(key, ""))
    monkeypatch.setattr(queue.credential_store, "delete_secret", lambda key: secrets.pop(key, None))
    app.dependency_overrides[get_session] = sessions
    try:
        yield TestClient(app), engine
    finally:
        app.dependency_overrides.pop(get_session)
        engine.dispose()


JOBS = "/api/shot-books/book/shots/s1/image-jobs"
TOKEN = "comfy-test-token"


@pytest.mark.parametrize(("project_title", "voice_id", "expected_title"), [
    (None, None, "Video.mp4"),
    ("  自定义分镜  ", None, "自定义分镜"),
    (None, "voice", "配音.wav"),
    ("  自定义分镜  ", "voice", "自定义分镜"),
])
def test_workbook_import_archives_input_and_deduplicates_by_content(setup, tmp_path, project_title, voice_id, expected_title):
    api, engine = setup
    from app.services.shot_book_import import SHEETS

    workbook = Workbook()
    workbook.active.title = "项目"
    workbook.active.append(["key", "value"])
    for key, value in {
        "schema_version": "tubeaifolw.storyboard.v1", "project_title": "Video.mp4",
        "source_kind": "srt", "source_name": "Video.srt", "source_sha256": "a" * 64,
        "aspect_ratio": "16:9", "style_prompt": "", "style_negative_prompt": "",
    }.items():
        workbook.active.append([key, value])
    for name, model in SHEETS:
        columns = [field for field in model.model_fields if field not in {"book_id", "required"}]
        if name == "镜头字幕":
            columns = ["shot_id", "cue_id"]
        if name == "分镜":
            columns = ["shot_id", "shot_order", "start_ms", "end_ms", "duration_ms", "visual_source",
                       "visual_description", "image_prompt", "negative_prompt", "motion_prompt",
                       "review_note", "reuse_shot_id"]
        workbook.create_sheet(name).append(columns)
    for sheet, values in (
        ("原始字幕", ["C1", 1, "", 0, 1000, "Hello"]),
        ("分镜", ["S1", 1, 0, 1000, 1000, "generate_image", "Sea", "Waves"]),
        ("镜头字幕", ["S1", "C1"]),
    ):
        for column, value in enumerate(values, start=1):
            workbook[sheet].cell(row=2, column=column, value=value)
    stream = io.BytesIO()
    workbook.save(stream)
    data = stream.getvalue()

    if voice_id:
        with Session(engine) as session:
            session.add(VoiceGenerationTask(id=voice_id, voice_profile_id="profile", voice_profile_name="Voice",
                                            text="Hello", output_filename="配音.wav", queue_sequence=1))
            session.commit()
        base = "/api/shot-books"
        assert api.get(f"{base}/voice-tasks").json()["data"] == [{"id": voice_id, "title": "配音.wav"}]
        missing = api.post(f"{base}/import", files={"file": ("Storyboard.xlsx", data)},
                           data={"voice_task_id": "deleted"})
        assert missing.status_code == 422

    with Session(engine) as session:
        imported = shot_books.import_book(
            UploadFile(io.BytesIO(data), filename="Storyboard.xlsx"), session,
            project_title=project_title, voice_task_id=voice_id,
        )["data"]
        assert re.fullmatch(r"[a-z0-9]{10}", imported.id)
        assert imported.project_title == expected_title
        assert imported.voice_task_id == voice_id
        assert session.get(BookShot, (imported.id, "S1")) is not None
        archive = tmp_path / "shot-books" / f"{expected_title.removesuffix('.mp4')}__{imported.id}"
        assert (archive / "Storyboard.xlsx").read_bytes() == data
        duplicate = shot_books.import_book(
            UploadFile(io.BytesIO(data), filename="Renamed.xlsx"), session, project_title="Another title",
        )["data"]
        assert duplicate.id == imported.id
        assert duplicate.project_title == expected_title
        assert list(archive.glob("*.xlsx")) == [archive / "Storyboard.xlsx"]
        book_id = imported.id
    if voice_id:
        url = f"/api/shot-books/{book_id}"
        assert api.get(url).json()["data"]["voice_title"] == "配音.wav"
        renamed = api.patch(url, json={"project_title": "另一个分镜名称"}).json()["data"]
        assert renamed["project_title"] == "另一个分镜名称" and renamed["voice_task_id"] == voice_id
        assert (archive / "Storyboard.xlsx").is_file()


def test_book_rename_updates_list_and_preserves_archive_directory(setup):
    api, engine = setup
    url = "/api/shot-books/book"
    assert api.patch(url, json={"project_title": "   "}).status_code == 422
    response = api.patch(url, json={"project_title": "  New title  "})
    assert response.status_code == 200
    updated = response.json()["data"]
    assert updated["id"] == "book"
    assert updated["project_title"] == "New title"
    assert updated == api.get(url).json()["data"]["book"]
    assert api.patch(url, json={"project_title": "Another title"}).status_code == 200
    assert api.get("/api/shot-books").json()["data"][0]["project_title"] == "Another title"
    with Session(engine) as session:
        assert shot_books.book_archive_name(session.get(ShotBook, "book")) == "Example__book"


def test_book_list_prefers_active_then_queued_then_latest_batch(setup):
    _, engine = setup
    with Session(engine) as session:
        original = session.get(ShotBook, "book")
        session.add(ShotBook.model_validate(original.model_dump() | {"id": "empty"}))
        session.add_all([
            ShotMediaBatch(id="active", book_id="book", port=1, workspace="", status="videos", created_at=1),
            ShotMediaBatch(id="waiting", book_id="book", port=1, workspace="", status="queued", created_at=2),
            ShotMediaBatch(id="paused", book_id="book", port=1, workspace="", status="queued", paused=True, created_at=3),
            ShotMediaBatch(id="latest", book_id="book", port=1, workspace="", status="merge_failed", created_at=4),
        ])
        session.commit()

    def listed_statuses():
        with Session(engine) as session:
            result = shot_books.list_books(session)
        return {book["id"]: book["batch_status"] for book in result["data"]}

    assert listed_statuses() == {"book": {"status": "videos", "paused": False}, "empty": None}
    for finished_id, expected in [
        ("active", {"status": "queued", "paused": False}),
        ("waiting", {"status": "queued", "paused": True}),
        ("paused", {"status": "merge_failed", "paused": False}),
    ]:
        with Session(engine) as session:
            session.get(ShotMediaBatch, finished_id).status = "succeeded"
            session.commit()
        assert listed_statuses()["book"] == expected


def test_book_identifies_cue_issues_using_workbook_ids(setup):
    _, engine = setup
    with Session(engine) as session:
        session.add(BookCue(book_id="book", cue_id="line-a", cue_order=1, start_ms=0, end_ms=1000,
                            text_original="Lighthouse"))
        for order, object_id in enumerate(("s1", "line-a", "C000002"), start=1):
            session.add(BookIssue(book_id="book", issue_order=order, severity="warning", object_id=object_id,
                                  code="test", detail="Check source"))
        session.commit()
        issues = shot_books.get_book("book", session)["data"]["issues"]

    assert [(issue["object_id"], issue["is_cue"]) for issue in issues] == [
        ("s1", False), ("line-a", True), ("C000002", False),
    ]


def test_delete_shot_and_book_respect_dependencies_and_keep_local_files(setup, tmp_path):
    api, engine = setup
    engine.dispose()
    event.listen(engine, "connect", database._enable_sqlite_foreign_keys)
    archive = tmp_path / "shot-books" / "book" / "original.png"
    archive.parent.mkdir(parents=True)
    archive.write_bytes(b"archive")
    with Session(engine) as session:
        session.add(ShotImageConnection(port=8189, credential_id="test"))
        session.add(BookShot(book_id="book", shot_id="s2", shot_order=2, start_ms=1000, end_ms=2000,
                             duration_ms=1000, visual_source="reuse_shot", reuse_shot_id="s1",
                             visual_description="Reuse lighthouse"))
        session.add(BookCue(book_id="book", cue_id="c1", cue_order=1, start_ms=1000, end_ms=2000,
                            text_original="Lighthouse"))
        session.commit()
        session.add(BookShotCue(book_id="book", shot_id="s2", cue_id="c1"))
        session.add(BookIssue(book_id="book", issue_order=1, severity="warning", object_id="s2",
                              code="test", detail="Check shot"))
        session.add(ShotMediaBatch(id="batch", book_id="book", port=8189, workspace=str(tmp_path), created_at=1))
        session.commit()

    book_url = "/api/shot-books/book"
    assert api.delete(f"{book_url}/shots/s1").status_code == 409
    assert api.delete(book_url).status_code == 409
    with Session(engine) as session:
        batch = session.get(ShotMediaBatch, "batch")
        batch.status = "succeeded"
        cache = delivery.export_cache_dir(delivery.batch_video_path(batch))
        cache.mkdir(parents=True)
        stale = cache / "000000.mov"
        stale.touch()
        session.commit()

    assert api.delete(f"{book_url}/shots/s2").status_code == 200
    assert api.get(f"{book_url}/shots/s2").status_code == 404
    data = api.get(book_url).json()["data"]
    assert [(shot["shot_id"], shot["start_ms"], shot["end_ms"]) for shot in data["shots"]] == [("s1", 0, 1000)]
    assert data["issues"] == []
    with Session(engine) as session:
        assert session.get(BookShotCue, ("book", "c1")) is None
        assert session.get(BookCue, ("book", "c1")) is not None
        assert session.get(ShotMediaBatch, "batch") is not None
        session.add(ShotImageJob(id="job", request_id="request", book_id="book", shot_id="s1", port=8189,
                                 status="waiting_download", workflow_json="{}", workflow_sha256="test",
                                 output_node="1", workspace=str(tmp_path)))
        session.commit()

    assert api.delete(f"{book_url}/shots/s1").status_code == 409
    assert api.delete(book_url).status_code == 409
    with Session(engine) as session:
        session.get(ShotImageJob, "job").status = "succeeded"
        session.commit()
    assert stale.exists()
    assert api.delete(book_url).status_code == 200
    assert not stale.exists()
    assert api.get(book_url).status_code == 404
    assert api.get("/api/shot-books").json()["data"] == []
    with Session(engine) as session:
        assert session.get(BookCue, ("book", "c1")) is None
        assert session.get(ShotMediaBatch, "batch") is None
        assert session.get(ShotImageJob, "job") is None
        assert session.get(ShotImageConnection, 8189) is not None
    assert archive.read_bytes() == b"archive"


def mock_http(monkeypatch, callback, *, ports=(8189,), custom_queue=False):
    def respond(request):
        if request.url.path == "/tubeaifolw/narration/resident":
            return httpx.Response(404)
        if request.url.path == "/free":
            return httpx.Response(200)
        if request.url.path == "/queue" and request.method == "GET" and not custom_queue:
            return httpx.Response(200, json={"queue_running": [], "queue_pending": []})
        return callback(request)

    def client(port, token):
        assert port in ports
        return httpx.Client(base_url="http://127.0.0.1:8189", transport=httpx.MockTransport(respond),
                            headers={"Authorization": f"Bearer {token}"})

    monkeypatch.setattr(comfyui, "client", client)


def test_terminate_and_delete_shot_cancels_its_batch_and_late_remote_submission(setup, monkeypatch, tmp_path):
    api, engine = setup
    book_url = "/api/shot-books/book"
    monkeypatch.setattr(queue.credential_store, "load_secret", lambda _: TOKEN)
    with Session(engine) as session:
        session.add(ShotImageConnection(port=8189, credential_id="test"))
        session.add(BookShot(book_id="book", shot_id="s2", shot_order=2, start_ms=1000, end_ms=2000,
                             duration_ms=1000, visual_source="generate_image", visual_description="Other shot"))
        session.add(ShotMediaBatch(id="batch", book_id="book", port=8189, workspace=str(tmp_path), created_at=1,
                                   items_json='[{"shot_id":"s1","image_id":"job","video_id":"video"}]'))
        for job_id, shot_id in (("job", "s1"), ("other", "s2")):
            session.add(ShotImageJob(id=job_id, request_id=job_id, book_id="book", shot_id=shot_id, port=8189,
                                     batch_id="batch" if shot_id == "s1" else None, workflow_json="{}",
                                     workflow_sha256="test", output_node="1", workspace=str(tmp_path)))
        session.commit()

    requests = []

    def remote(request):
        requests.append(request.url.path)
        if request.url.path == "/system_stats":
            return httpx.Response(200, json={"devices": []})
        if request.url.path == "/prompt":
            blocked = api.delete(f"{book_url}/shots/s1")
            assert blocked.json()["code"] == "SHOT_DELETE_REQUIRES_TERMINATION"
            deleted = api.delete(f"{book_url}/shots/s1", params={"terminate_tasks": True})
            assert deleted.json()["data"] == {"unconfirmed_remote": 1}
            return httpx.Response(200, json={"prompt_id": "late-id"})
        assert request.url.path == "/api/jobs/late-id/cancel"
        return httpx.Response(200, json={"cancelled": True})

    mock_http(monkeypatch, remote)
    assert process(engine)
    assert requests == ["/system_stats", "/prompt", "/api/jobs/late-id/cancel"]
    with Session(engine) as session:
        assert session.get(BookShot, ("book", "s1")) is None
        assert session.get(ShotImageJob, "job") is None
        assert session.get(ShotImageJob, "other").status == "pending"
        assert session.get(ShotMediaBatch, "batch").status == "cancelled"


def test_legacy_remote_cancellation_does_not_interrupt_unscoped_work():
    calls = []

    def remote(request):
        calls.append((request.method, request.url.path))
        if request.url.path == "/api/jobs/running/cancel":
            return httpx.Response(404)
        if request.method == "POST":
            assert json.loads(request.content) == {"delete": ["running"]}
            return httpx.Response(200)
        return httpx.Response(200, json={"queue_running": [[0, "running"]], "queue_pending": []})

    with httpx.Client(base_url="http://127.0.0.1:8189", transport=httpx.MockTransport(remote)) as client:
        assert not comfyui.cancel_prompt(client, "running")
    assert calls == [("POST", "/api/jobs/running/cancel"), ("POST", "/queue"), ("GET", "/queue")]


def test_terminate_and_delete_book_signals_running_merge(setup, monkeypatch, tmp_path):
    api, engine = setup
    with Session(engine) as session:
        session.add(ShotImageConnection(port=8189, credential_id="test"))
        session.add(ShotMediaBatch(id="batch", book_id="book", port=8189, workspace=str(tmp_path), created_at=1,
                                   status="merge_pending", items_json='[{"shot_id":"s1","video_id":"video"}]'))
        session.add(ShotImageJob(id="video", request_id="video", book_id="book", shot_id="s1", port=8189,
                                 batch_id="batch", media_kind="video", status="succeeded", workflow_json="{}",
                                 workflow_sha256="test", output_node="1", workspace=str(tmp_path)))
        session.commit()

    def merge(_paths, _output, process_id, **_timing):
        book_url = "/api/shot-books/book"
        assert api.delete(book_url).json()["code"] == "SHOT_DELETE_REQUIRES_TERMINATION"
        assert api.delete(book_url, params={"terminate_tasks": True}).json()["data"] == {
            "unconfirmed_remote": 0, "pending_cleanup": 1,
        }
        delivery.process_runner.check_cancelled(process_id)
        pytest.fail("Merge did not receive the cancellation signal")

    monkeypatch.setattr(delivery, "_merge_clips", merge)
    with Session(engine) as session:
        assert delivery._process_merge(session)
        assert session.get(ShotBook, "book") is None
        assert session.get(ShotMediaBatch, "batch") is None
        assert session.get(ShotImageJob, "video") is None
        assert session.get(PendingExportCleanup, "batch") is None


def check(api, **extra):
    return api.post("/api/shot-image-connections/check", json={"port": 8189, "token": TOKEN, **extra})


def process(engine):
    with Session(engine) as session:
        return queue.process_archive(session) or queue.process_next(session)


def test_lost_remote_prompt_is_retried_only_after_confirmed_absence(setup, monkeypatch, tmp_path):
    _, engine = setup
    clock = SimpleNamespace(value=100)
    monkeypatch.setattr(queue, "time", SimpleNamespace(time=lambda: clock.value))
    monkeypatch.setattr(queue.credential_store, "load_secret", lambda _: TOKEN)
    state = "pending"
    submissions = []
    cancellations = []

    def respond(request):
        if request.url.path == "/history/old":
            return httpx.Response(200, json={})
        if request.url.path == "/queue":
            if state == "unavailable":
                return httpx.Response(503)
            return httpx.Response(200, json={
                "queue_running": [[0, "old"]] if state == "running" else [],
                "queue_pending": [[0, "old"]] if state == "pending" else [],
            })
        if request.url.path == "/system_stats":
            return httpx.Response(200, json={"devices": []})
        if request.url.path == "/api/jobs/old/cancel":
            cancellations.append(request.url.path)
            return httpx.Response(200, json={"cancelled": True})
        assert request.url.path == "/prompt"
        submissions.append(json.loads(request.content))
        return httpx.Response(200, json={"prompt_id": "new"})

    mock_http(monkeypatch, respond, custom_queue=True)
    with Session(engine) as session:
        session.add(ShotImageConnection(port=8189, credential_id="test"))
        session.add(ShotImageJob(id="job", book_id="book", shot_id="s1", port=8189, request_id="job",
                                 workspace=str(tmp_path), workflow_json="{}", workflow_sha256="test",
                                 output_node="1", status="waiting_remote", prompt_id="old", deadline=50))
        session.commit()

    assert process(engine)
    assert not cancellations
    state = "running"
    clock.value += queue.REMOTE_DEADLINE
    assert process(engine)
    assert len(cancellations) == 1
    clock.value += queue.REMOTE_RETRY_SECONDS
    assert process(engine)
    assert len(cancellations) == 1
    state = "missing"
    clock.value += queue.REMOTE_RETRY_SECONDS
    assert process(engine)
    state = "unavailable"
    clock.value += queue.REMOTE_MISSING_GRACE
    assert process(engine)
    state = "missing"
    clock.value += queue.REMOTE_RETRY_SECONDS
    assert process(engine)
    with Session(engine) as session:
        job = session.get(ShotImageJob, "job")
        assert (job.status, job.prompt_id, job.remote_missing_since) == ("waiting_remote", "old", clock.value)
    clock.value += queue.REMOTE_MISSING_GRACE
    assert process(engine)
    assert not process(engine)
    assert not submissions
    clock.value += queue.GENERATION_RETRY_DELAYS[0]
    assert process(engine)
    with Session(engine) as session:
        job = session.get(ShotImageJob, "job")
        assert (job.status, job.prompt_id, job.generation_retries) == ("remote", "new", 1)
    assert submissions == [{"prompt": {}, "client_id": "job-r1"}]


@pytest.mark.parametrize("kind", ["image", "video"])
def test_missing_cloud_file_retries_download_then_requeues_generation(setup, monkeypatch, tmp_path, kind):
    _, engine = setup
    clock = SimpleNamespace(value=100)
    monkeypatch.setattr(queue, "time", SimpleNamespace(time=lambda: clock.value))
    monkeypatch.setattr(queue.credential_store, "load_secret", lambda _: TOKEN)
    requests = []

    def respond(request):
        requests.append(request.url.path)
        return httpx.Response(404)

    mock_http(monkeypatch, respond)
    with Session(engine) as session:
        session.add(ShotImageConnection(port=8189, credential_id="test"))
        job = ShotImageJob(id="job", book_id="book", shot_id="s1", port=8189, request_id="job",
                           workspace=str(tmp_path), workflow_json="{}", workflow_sha256="test", output_node="1",
                           media_kind=kind, status="downloading", prompt_id="old",
                           outputs_json=json.dumps([{"filename": "missing", "type": "output", "subfolder": ""}]))
        original_path = queue.image_path(job, "01.mp4" if kind == "video" else "01.png")
        session.add(job)
        session.commit()
    for delay in queue.GENERATION_RETRY_DELAYS:
        assert process(engine)
        assert not process(engine)
        clock.value += delay
    assert process(engine)
    with Session(engine) as session:
        job = session.get(ShotImageJob, "job")
        assert (job.status, job.prompt_id, job.outputs_json) == ("pending", "", "[]")
        assert job.generation_retries == 1
        assert queue.image_path(job, original_path.name) != original_path
    assert requests == ["/view"] * (1 + len(queue.GENERATION_RETRY_DELAYS))


def test_failed_batch_retries_and_resumes_without_replaying_completed_or_unknown_jobs(setup, monkeypatch, tmp_path):
    api, engine = setup
    url = "/api/shot-books/book/media-batches/batch"
    items = [{"shot_id": f"s{i}", "image_id": f"image-{i}", "video_id": f"video-{i}"} for i in range(1, 4)]
    with Session(engine) as session:
        session.add(ShotImageConnection(port=8189, credential_id="test"))
        session.add(ShotMediaBatch(id="batch", book_id="book", port=8189, workspace=str(tmp_path),
                                   created_at=queue.time.time(), items_json=json.dumps(items)))
        for i in (2, 3):
            session.add(BookShot(book_id="book", shot_id=f"s{i}", shot_order=i, start_ms=0, end_ms=1000,
                                 duration_ms=1000, visual_source="generate_image", visual_description="Test shot"))
        for item in items:
            session.add(ShotImageJob(
                id=item["image_id"], shot_id=item["shot_id"], book_id="book", port=8189,
                request_id=item["image_id"], batch_id="batch", workspace=str(tmp_path),
                workflow_json="{}", workflow_sha256="test", output_node="1",
                status="succeeded" if item["shot_id"] == "s1" else "pending",
            ))
        session.commit()

    monkeypatch.setattr(queue.credential_store, "load_secret", lambda _: TOKEN)
    requests = []
    healthy = False

    def respond(request):
        requests.append(request.url.path)
        if request.url.path == "/system_stats" and healthy:
            return httpx.Response(200, json={"devices": []})
        raise httpx.ReadTimeout("test timeout", request=request)

    mock_http(monkeypatch, respond)
    for count, delay in enumerate(queue.DISPATCH_RETRY_DELAYS, 1):
        assert process(engine)
        assert not process(engine)
        with Session(engine) as session:
            job = session.get(ShotImageJob, "image-2")
            assert job.dispatch_retries == count
            assert job.next_check > queue.time.time() + delay - 1
            job.next_check = 0
            session.commit()
    assert process(engine)
    assert not process(engine)
    failed = api.get(url).json()["data"]
    assert failed["status"] == "failed"
    assert [item["image"]["status"] for item in failed["items"]] == ["succeeded", "failed", "batch_skipped"]

    assert api.post(f"{url}/resume").json()["data"]["status"] == "images"
    assert api.post(f"{url}/pause").json()["data"]["paused"] is True
    assert not process(engine)
    assert api.post(f"{url}/resume").json()["data"]["paused"] is False
    healthy = True
    assert process(engine)
    assert not process(engine)
    assert requests == ["/system_stats"] * (len(queue.DISPATCH_RETRY_DELAYS) + 2) + ["/prompt"]
    assert api.post(f"{url}/resume").status_code == 200
    assert not process(engine)
    resumed = api.get(url).json()["data"]
    assert [item["image"]["status"] for item in resumed["items"]] == ["succeeded", "submission_unknown", "pending"]


@pytest.mark.parametrize("status", ["merge_pending", "merging"])
def test_local_merge_allows_single_generation_on_the_same_connection(setup, tmp_path, status):
    _, engine = setup
    with Session(engine) as session:
        session.add(ShotImageConnection(port=8189, credential_id="test"))
        for batch_id, batch_status in (("current", status), ("next", "queued")):
            session.add(ShotMediaBatch(id=batch_id, book_id="book", port=8189,
                                       workspace=str(tmp_path), created_at=1, status=batch_status))
        session.commit()
        shot_images._reserve_generation(session, "other-book", 8189)
        with pytest.raises(AppError) as conflict:
            shot_images._reserve_generation(session, "book", 8189)
        assert conflict.value.status_code == 409


def test_paused_batches_release_connection_after_submitted_jobs_finish(setup):
    _, engine = setup
    with Session(engine) as session:
        for batch_id, book, status, paused in (
            ("old", "book", "images", True), ("held", "second", "queued", True),
            ("next", "third", "queued", False),
        ):
            session.add(ShotMediaBatch(id=batch_id, book_id=book, port=8189, workspace="",
                                       created_at=1, status=status, paused=paused, queue_sequence=int(batch_id == "next")))
        for status in ("pending", "waiting_references", "remote"):
            session.add(ShotImageJob(id=status, shot_id=status, batch_id="old", book_id="book", port=8189, request_id=status,
                                     workflow_json="{}", workflow_sha256="", output_node="", workspace="", status=status))
        session.flush()
        queue._start_queued_batches(session)
        assert session.get(ShotMediaBatch, "next").status == "queued"
        session.get(ShotImageJob, "remote").status = "succeeded"
        queue._start_queued_batches(session)
        assert session.get(ShotMediaBatch, "next").status == "images"
        assert session.get(ShotMediaBatch, "held").status == "queued"
        assert session.get(ShotMediaBatch, "old").paused


def test_media_batch_queue_order_is_shared_by_position_api_and_dispatch(setup, tmp_path):
    api, engine = setup
    base = "/api/shot-books"
    queue_url = f"{base}/media-batches/queue"
    with Session(engine) as session:
        template = session.get(ShotBook, "book")
        for book_id in ("second", "third", "parallel"):
            session.add(ShotBook(**{**template.model_dump(), "id": book_id, "project_title": book_id}))
        for book_id in ("book", "second", "third"):
            voice_id = f"{book_id}-voice"
            session.add(VoiceGenerationTask(id=voice_id, voice_profile_id="profile", voice_profile_name="Voice",
                                            text="Example", output_filename="voice.wav", queue_sequence=1,
                                            release_date="2026-12-05"))
            session.get(ShotBook, book_id).voice_task_id = voice_id
        session.add(VideoProduction(id="book-production", title="Book production", book_id="book",
                                    release_date="2026-12-07"))
        session.add(VideoProduction(id="voice-production", title="Voice production", voice_task_id="second-voice",
                                    release_date="2026-12-06"))
        for port in (8189, 8190):
            session.add(ShotImageConnection(port=port, credential_id="test"))
        for position, (batch_id, book_id, port) in enumerate((
            ("a", "book", 8189), ("b", "second", 8189), ("c", "third", 8189), ("d", "parallel", 8190),
        ), 1):
            session.add(ShotMediaBatch(id=batch_id, book_id=book_id, port=port, workspace=str(tmp_path),
                                       created_at=position, status="queued", queue_sequence=position,
                                       paused=batch_id == "a"))
        session.commit()

    first = api.get(queue_url).json()["data"]
    assert [item["id"] for item in first["items"]] == ["a", "b", "c", "d"]
    dates = {item["id"]: item["release_date"] for item in api.get(base).json()["data"]}
    assert [item["release_date"] for item in first["items"]] == ["2026-12-07", "2026-12-06", "2026-12-05", None]
    assert all(item["release_date"] == dates[item["book_id"]] for item in first["items"])
    assert first["items"][0]["paused"] is True
    third_url = f"{base}/third/media-batches/c"
    other_url = f"{base}/second/media-batches/b"
    assert api.patch(f"{third_url}/queue-position", json={
        "position": 5, "queue_version": first["queue_version"],
    }).status_code == 422
    moved = api.patch(f"{third_url}/queue-position", json={
        "position": 1, "queue_version": first["queue_version"],
    })
    assert moved.status_code == 200, moved.text
    assert moved.json()["data"]["queue_position"] == 1
    assert api.patch(f"{other_url}/queue-position", json={
        "position": 1, "queue_version": first["queue_version"],
    }).status_code == 409
    latest = api.get(queue_url).json()["data"]
    assert [item["id"] for item in latest["items"]] == ["c", "a", "b", "d"]
    assert api.put(queue_url, json={
        "batch_ids": ["b", "c", "d", "a"], "queue_version": first["queue_version"],
    }).status_code == 409
    assert api.put(queue_url, json={
        "batch_ids": ["b", "c", "d", "d"], "queue_version": latest["queue_version"],
    }).status_code == 422
    assert api.get(queue_url).json()["data"] == latest
    assert api.put(queue_url, json={
        "batch_ids": ["b", "d", "a", "c"], "queue_version": latest["queue_version"],
    }).status_code == 200
    reordered = api.get(queue_url).json()["data"]
    assert [item["id"] for item in reordered["items"]] == ["b", "d", "a", "c"]
    assert api.put(queue_url, json={
        "batch_ids": ["c", "a", "b", "d"], "queue_version": reordered["queue_version"],
    }).status_code == 200
    assert api.get(third_url).json()["data"]["queue_position"] == 1
    assert api.get(f"{base}/book/media-batches").json()["data"][0]["queue_position"] == 2

    engine.dispose()  # Force the worker to load the saved order through a new database connection.
    with Session(engine) as session:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        queue._start_queued_batches(session)
        session.commit()
    assert api.get(third_url).json()["data"]["queue_position"] is None
    assert api.get(f"{base}/parallel/media-batches/d").json()["data"]["status"] == "queued"
    assert api.patch(f"{third_url}/queue-position", json={
        "position": 1, "queue_version": latest["queue_version"],
    }).status_code == 409
    assert api.get(other_url).json()["data"]["status"] == "queued"
    paused_url = f"{base}/book/media-batches/a"
    remaining = api.get(queue_url).json()["data"]
    assert api.patch(f"{paused_url}/queue-position", json={
        "position": 2, "queue_version": remaining["queue_version"],
    }).json()["data"]["paused"] is True
    with Session(engine) as session:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        finished = session.get(ShotMediaBatch, "c")
        finished.status = "succeeded"
        session.flush()
        queue._start_queued_batches(session)
        session.commit()
    assert api.get(other_url).json()["data"]["status"] == "images"
    assert api.get(paused_url).json()["data"]["queue_position"] == 1
    with Session(engine) as session:
        session.add(ShotMediaBatch(id="extra", book_id="book", port=8189, workspace=str(tmp_path),
                                   created_at=5, status="queued", queue_sequence=99))
        session.add(ShotMediaBatch(id="merging", book_id="book", port=8189, workspace=str(tmp_path),
                                   created_at=6, status="merging"))
        session.commit()
    books = api.get(base).json()["data"]
    book = next(item for item in books if item["id"] == "book")
    assert book["batch_status"]["status"] == "merging"
    assert book["queued_batches"] == [
        {"id": "a", "paused": True, "queue_position": 1},
        {"id": "extra", "paused": False, "queue_position": 3},
    ]


def test_batch_keeps_remote_queue_filled_while_archive_is_blocked(setup, monkeypatch, tmp_path):
    _, engine = setup
    job_ids = [f"job-{index}" for index in range(1, 5)]
    with Session(engine) as session:
        session.add(ShotImageConnection(port=8189, credential_id="test"))
        session.add(ShotMediaBatch(
            id="batch", book_id="book", port=8189, workspace=str(tmp_path), created_at=queue.time.time(),
            items_json=json.dumps([{"image_id": job_id, "shot_id": job_id} for job_id in job_ids]),
        ))
        for index, job_id in enumerate(job_ids, start=2):
            session.add(BookShot(book_id="book", shot_id=job_id, shot_order=index, start_ms=0,
                                 end_ms=1000, duration_ms=1000, visual_source="generate_image",
                                 visual_description="Test shot"))
            session.add(ShotImageJob(id=job_id, shot_id=job_id, book_id="book", port=8189,
                                     request_id=job_id, batch_id="batch", workspace=str(tmp_path),
                                     workflow_json="{}", workflow_sha256="test", output_node="1"))
        session.commit()

    submitted = []
    completed = set()

    def remote(request):
        if request.url.path == "/system_stats":
            return httpx.Response(200, json={"devices": []})
        if request.url.path == "/prompt":
            job_id = json.loads(request.content)["client_id"]
            submitted.append(job_id)
            return httpx.Response(200, json={"prompt_id": job_id})
        job_id = request.url.path.removeprefix("/history/")
        history = {job_id: {"status": {"completed": True}, "outputs": {"1": {"images": [
            {"filename": job_id + ".png", "subfolder": "", "type": "output"},
        ]}}}} if job_id in completed else {}
        return httpx.Response(200, json=history)

    def schedule():
        with Session(engine) as session:
            return queue.process_next(session)

    def complete(job_id):
        completed.add(job_id)
        with Session(engine) as session:
            session.get(ShotImageJob, job_id).next_check = 0
            session.commit()
        assert schedule()

    mock_http(monkeypatch, remote)
    monkeypatch.setattr(queue.credential_store, "load_secret", lambda _: TOKEN)
    monkeypatch.setattr(queue, "IMAGE_POLL_SECONDS", 60)
    archive_started, release_archive = Event(), Event()

    def download(_session, job):
        archive_started.set()
        if release_archive.wait(10):
            job.status = "succeeded"

    def archive():
        with Session(engine) as session:
            queue.process_archive(session)

    monkeypatch.setattr(queue, "_download", download)
    assert schedule() and schedule()
    assert not schedule()
    assert submitted == job_ids[:1]
    complete(job_ids[0])
    worker = Thread(target=archive)
    worker.start()
    try:
        assert archive_started.wait(5)
        assert schedule() and schedule()
        complete(job_ids[1])
        assert schedule()  # Submit the third job while the first download is still blocked.
        assert schedule()  # Poll the third job once.
        assert submitted == job_ids[:3]
        complete(job_ids[2])
        assert not schedule()  # Three outstanding archives apply backpressure.
    finally:
        release_archive.set()
        worker.join(5)
    assert not worker.is_alive()
    assert schedule()
    assert submitted == job_ids


def image_workflow_spec(reference_count=0):
    nodes = [str(index + 10) for index in range(reference_count)]
    workflow = {
        "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "positive"}},
        "2": {"class_type": "UNETLoader", "inputs": {"unet_name": "selected_model.safetensors"}},
        "3": {"class_type": "EmptyLatentImage", "inputs": {"width": 1280, "height": 720}},
        "9": {"class_type": "SaveImage", "inputs": {
            "images": ["1", 0], "model": ["2", 0], "latent": ["3", 0], "filename_prefix": "test",
        }},
    }
    for node in nodes:
        workflow[node] = {"class_type": "LoadImage", "inputs": {"image": "default.png"}}
        workflow["9"]["inputs"][f"reference_{node}"] = [node, 0]
    return shot_workflows.SavedImageWorkflow(
        workflow=json.dumps(workflow), remote_path="selected.api.json",
        positive_node="1", output_node="9", reference_nodes=nodes,
    )


def save_test_image_workflow(engine, reference_count=0):
    with Session(engine) as session:
        session.get(ShotImageConnection, 8189).image_workflow_json = (
            image_workflow_spec(reference_count).model_dump_json()
        )
        session.commit()


def test_existing_references_are_used_without_approval_and_pinned_at_enqueue(setup, monkeypatch):
    api, engine = setup
    uploaded = []

    def png(color):
        buffer = io.BytesIO()
        Image.new("RGB", (8, 4), color).save(buffer, "PNG")
        return buffer.getvalue()

    person, scene = png("red"), png("blue")

    def remote(request):
        if request.url.path == "/system_stats":
            return httpx.Response(200, json={"devices": [{"name": "GPU"}]})
        if request.url.path == "/upload/image":
            name = re.search(rb'filename="([^"]+)"', request.content)[1].decode()
            uploaded.append(name)
            assert (person, scene)[len(uploaded) - 1] in request.content
            return httpx.Response(200, json={"name": name, "subfolder": "", "type": "input"})
        assert request.url.path == "/prompt"
        graph = json.loads(request.content)["prompt"]
        assert [graph[node]["inputs"]["image"] for node in ("10", "11")] == uploaded
        assert "参考图 2 Palace" in graph["1"]["inputs"]["text"]
        return httpx.Response(200, json={"prompt_id": "references-1"})

    mock_http(monkeypatch, remote)
    assert check(api).status_code == 200
    save_test_image_workflow(engine, reference_count=2)
    with Session(engine) as session:
        for order, (asset_id, name) in enumerate([("person", "Emperor"), ("scene", "Palace")]):
            session.add(BookAsset(book_id="book", asset_id=asset_id, asset_type=asset_id,
                                  entity_id=asset_id, variant_key="v1", display_name=name,
                                  reference_mode="generate", reference_prompt=name))
            session.add(BookShotAsset(book_id="book", shot_id="s1", asset_id=asset_id,
                                      ref_order=order, usage_note=f"Match {name}"))
        session.commit()
    request = {"port": 8189, "request_id": str(uuid4())}
    assert api.put("/api/shot-books/book/shots/s1/references/scene", json={"required": False}).status_code == 200
    asset_path = "/api/shot-books/book/assets"
    for asset_id, data in [("person", person), ("scene", scene)]:
        path = f"{asset_path}/{asset_id}/image"
        uploaded_asset = api.put(path, files={"file": ("ref.png", data, "image/png")}).json()["data"]
        assert uploaded_asset["image_status"] == "approved"
    with Session(engine) as session:
        legacy_image = session.get(BookAssetImage, ("book", "person"))
        legacy_image.approved = False
        session.commit()
    response = api.post(JOBS, json={**request, "expected_reference_hashes": []})
    assert response.status_code == 409
    job = api.post(JOBS, json=request).json()["data"]
    assert [ref["sha256"] for ref in job["references"]] == [
        hashlib.sha256(data).hexdigest() for data in (person, scene)
    ]
    assert api.put(f"{asset_path}/person/image", files={"file": ("new.png", png("green"), "image/png")}).status_code == 200
    assert process(engine)
    assert api.get(JOBS).json()["data"][0]["prompt_id"] == "references-1"


def test_selecting_archived_asset_image_automatically_enables_it(setup, monkeypatch):
    api, engine = setup
    mock_http(monkeypatch, lambda _: httpx.Response(200, json={"devices": []}))
    assert check(api).status_code == 200
    save_test_image_workflow(engine)
    base = "/api/shot-books/book/assets/person"
    with Session(engine) as session:
        session.add(BookAsset(book_id="book", asset_id="person", asset_type="character", entity_id="person",
                              variant_key="young", display_name="Emperor", reference_mode="generate",
                              reference_prompt="Portrait of the young emperor"))
        session.commit()
    response = api.post(base + "/image-jobs", json={"port": 8189, "request_id": str(uuid4())})
    assert response.status_code == 202
    job_id = response.json()["data"]["id"]
    with Session(engine) as session:
        job = session.get(ShotImageJob, job_id)
        assert job.shot_id is None and job.asset_id == "person"
        assert "young emperor" in job.workflow_json
        path = queue.image_path(job, "01.png")
        path.parent.mkdir(parents=True)
        Image.new("RGB", (8, 4), "red").save(path)
        job.status, job.images_json = "succeeded", '[{"filename": "01.png"}]'
        session.commit()
    assert api.get(f"{base}/image-jobs/{job_id}/images/01.png").status_code == 200
    assert api.get(f"{JOBS}/{job_id}/images/01.png").status_code == 404
    response = api.post(base + "/image/from-job", json={"job_id": job_id, "filename": "01.png"})
    assert response.json()["data"]["image_status"] == "approved"


@pytest.mark.parametrize("source", ["saved_image_input", "saved_text_to_image", "imported_text_to_image"])
def test_missing_reference_is_generated_once_for_two_shots_and_used_after_download_recovery(
    setup, monkeypatch, source,
):
    api, engine = setup
    image = io.BytesIO()
    Image.new("RGB", (8, 4), "red").save(image, "PNG")
    image_bytes = image.getvalue()
    sha256 = hashlib.sha256(image_bytes).hexdigest()
    now = SimpleNamespace(value=100.0)
    monkeypatch.setattr(queue, "time", SimpleNamespace(time=lambda: now.value))
    prompts = []
    uploads = []
    fail_download = True

    def remote(request):
        if request.url.path == "/system_stats":
            return httpx.Response(200, json={"devices": []})
        if request.url.path == "/prompt":
            graph = json.loads(request.content)["prompt"]
            prompts.append(graph)
            return httpx.Response(200, json={"prompt_id": f"prompt-{len(prompts)}"})
        if request.url.path.startswith("/history/"):
            prompt_id = request.url.path.rsplit("/", 1)[1]
            return httpx.Response(200, json={prompt_id: {"status": {"completed": True}, "outputs": {
                "9": {"images": [{"filename": "ref.png", "subfolder": "", "type": "output"}]},
            }}})
        if request.url.path == "/view":
            return httpx.Response(500) if fail_download else httpx.Response(
                200, content=image_bytes, headers={"content-type": "image/png"},
            )
        assert request.url.path == "/upload/image"
        assert image_bytes in request.content
        name = re.search(rb'filename="([^"]+)"', request.content)[1].decode()
        uploads.append(name)
        return httpx.Response(200, json={"name": name, "subfolder": "", "type": "input"})

    mock_http(monkeypatch, remote)
    assert check(api).status_code == 200
    if source == "imported_text_to_image":
        workflow_input = image_workflow_spec().model_dump(exclude={"remote_path"})
    else:
        save_test_image_workflow(engine, reference_count=int(source == "saved_image_input"))
        workflow_input = {"use_saved_workflow": True}
    with Session(engine) as session:
        session.add(BookShot(book_id="book", shot_id="s2", shot_order=2, start_ms=1000, end_ms=2000,
                             duration_ms=1000, visual_source="generate_image", visual_description="Palace",
                             image_prompt="Wide shot of the palace"))
        session.add(BookAsset(book_id="book", asset_id="person", asset_type="character", entity_id="person",
                              variant_key="young", display_name="Emperor", reference_mode="source",
                              source_note="Wearing ceremonial red robes"))
        session.add(BookAssetImage(book_id="book", asset_id="person", sha256="0" * 64, extension="png",
                                   workspace=str(shot_images.get_settings().workspace_dir), approved=True))
        for shot_id in ("s1", "s2"):
            session.add(BookShotAsset(book_id="book", shot_id=shot_id, asset_id="person",
                                      ref_order=1, usage_note="Match the red robes"))
        session.commit()
    second = JOBS.replace("/s1/", "/s2/")
    for endpoint in (JOBS, second):
        payload = {"port": 8189, "request_id": str(uuid4()), **workflow_input}
        response = api.post(endpoint, json=payload)
        assert response.status_code == 202
        assert response.json()["data"]["status"] == "waiting_references"
        assert api.post(endpoint, json=payload).json() == response.json()
        assert api.post(endpoint, json={**payload, "request_id": str(uuid4())}).status_code == 409
    asset_jobs = "/api/shot-books/book/assets/person/image-jobs"
    assert len(api.get(asset_jobs).json()["data"]) == 1
    for _ in range(5):
        assert process(engine)
    dependency = api.get(asset_jobs).json()["data"][0]
    assert dependency["status"] == "waiting_download"
    assert len(prompts) == 1
    assert "ceremonial red robes" in prompts[0]["1"]["inputs"]["text"]
    assert not uploads
    fail_download = False
    assert api.post(f"{asset_jobs}/{dependency['id']}/resume").status_code == 200
    now.value += 4
    while process(engine):
        pass
    assert len(prompts) == 3
    assert {prompt["2"]["inputs"]["unet_name"] for prompt in prompts} == {"selected_model.safetensors"}
    if source != "saved_image_input":
        assert not uploads
        assert all("ceremonial red robes" in prompt["1"]["inputs"]["text"] for prompt in prompts[1:])
    else:
        assert [prompt["10"]["inputs"]["image"] for prompt in prompts[1:]] == uploads
    for endpoint in (JOBS, second):
        job, = api.get(endpoint).json()["data"]
        assert job["media_kind"] == "image"
        assert job["status"] == "succeeded"
        assert job["references"][0]["sha256"] == sha256
    with Session(engine) as session:
        stored = session.get(BookAssetImage, ("book", "person"))
        assert stored.approved and stored.sha256 == sha256


def test_archives_only_formal_output_and_retries_temporary_download_failure(setup, monkeypatch):
    api, engine = setup
    clock = SimpleNamespace(value=100)
    monkeypatch.setattr(queue, "time", SimpleNamespace(time=lambda: clock.value))
    counts = {"submit": 0, "history": 0, "view": 0}
    png = io.BytesIO()
    Image.new("RGB", (8, 4), "red").save(png, "PNG")

    def remote(request):
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        if request.url.path == "/system_stats":
            return httpx.Response(200, json={"devices": [{"name": "GPU"}]})
        if request.url.path == "/prompt":
            counts["submit"] += 1
            payload = json.loads(request.content)
            latent = payload["prompt"]["3"]["inputs"]
            assert (latent["width"], latent["height"]) == (1280, 720)
            assert payload["prompt"]["1"]["inputs"]["text"] == "film grain\n\nweathered lighthouse"
            assert payload["prompt"]["9"]["inputs"]["filename_prefix"] == f"TubeAiFolw/{payload['client_id']}"
            return httpx.Response(200, json={"prompt_id": "remote-1"})
        if request.url.path == "/history/remote-1":
            counts["history"] += 1
            messages = [
                ["execution_start", {"timestamp": 105000}],
                ["execution_success", {"timestamp": 107500}],
            ]
            return httpx.Response(200, json={"remote-1": {"status": {"completed": True, "messages": messages}, "outputs": {
                "9": {"images": [{"filename": "name #1.png", "subfolder": "TubeAiFolw", "type": "output"}]},
                "preview": {"images": [{"filename": "wrong.png", "type": "temp"}]},
            }}})
        assert request.url.path == "/view"
        assert request.url.params["filename"] == "name #1.png"
        counts["view"] += 1
        if counts["view"] == 1:
            return httpx.Response(503)
        return httpx.Response(200, content=png.getvalue(), headers={"Content-Type": "image/png"})

    mock_http(monkeypatch, remote)
    ensure = []
    monkeypatch.setattr(ssh_tunnel.tunnels, "ensure", lambda port, target: ensure.append((port, target)))
    assert check(api, ssh_host="gpu.example", ssh_user="root", ssh_port=23).status_code == 200
    assert TOKEN not in api.get("/api/shot-image-connections").text
    assert check(api, ssh_host="different.example", ssh_user="root").status_code == 409
    save_test_image_workflow(engine)
    request = {"port": 8189, "request_id": str(uuid4())}
    first = api.post(JOBS, json=request)
    assert first.status_code == 202
    job_id = first.json()["data"]["id"]
    assert api.post(JOBS, json=request).json()["data"]["id"] == job_id
    assert api.post(JOBS, json={**request, "request_id": str(uuid4())}).status_code == 409
    assert process(engine)
    assert api.get(JOBS).json()["data"][0]["prompt_id"] == "remote-1"
    # A fresh database session can query the existing remote job without resubmitting.
    assert process(engine)
    assert process(engine)
    assert api.get(JOBS).json()["data"][0]["status"] == "waiting_download"
    assert not process(engine)
    clock.value += queue.ARCHIVE_RETRY_DELAYS[0]
    assert process(engine)
    result = api.get(JOBS).json()["data"][0]
    assert result["status"] == "succeeded"
    assert result["images"][0]["width"] == 8
    with Session(engine) as session:
        assert session.get(ShotImageJob, job_id).remote_elapsed_ms == 2500
    assert len(result["images"][0]["sha256"]) == 64
    assert api.get(f"{JOBS}/{job_id}/images/01.png").content == png.getvalue()
    assert api.get(f"{JOBS}/{job_id}/images/wrong.png").status_code == 404
    assert counts == {"submit": 1, "history": 1, "view": 2}
    assert all(target.host == "gpu.example" and port == 8189 for port, target in ensure)


def test_video_waits_for_archived_image_and_regeneration_uses_latest_image(setup, monkeypatch):
    api, engine = setup
    with Session(engine) as session:
        session.get(ShotBook, "book").video_resolution = ""
        shot = session.get(BookShot, ("book", "s1"))
        shot.motion_prompt = "Dolly toward the lighthouse"
        shot.duration_ms = 14160
        shot.end_ms = shot.start_ms + shot.duration_ms
        session.commit()

    images = []
    for color in ("red", "blue"):
        buffer = io.BytesIO()
        Image.new("RGB", (8, 4), color).save(buffer, "PNG")
        images.append(buffer.getvalue())
    submitted = []
    uploaded = []
    dimensions = [2560, 1408, "20:11"]
    remote_path = "视频/镜头.api.json"
    workflow = {
        "1": {"class_type": "LoadImage", "inputs": {"image": "placeholder.png"}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "placeholder"}},
        "3": {"class_type": "SaveVideo", "inputs": {"video": ["4", 0], "filename_prefix": "video"}},
        "4": {"class_type": "ImageToVideo", "inputs": {"image": ["1", 0], "positive": ["2", 0],
                                                      "negative": ["5", 0], "duration": ["6", 0]}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"text": "negative"}},
        "6": {"class_type": "PrimitiveInt", "inputs": {"value": 5}},
    }

    def remote(request):
        if request.url.path == "/system_stats":
            return httpx.Response(200, json={"devices": []})
        if request.url.path == "/userdata":
            assert dict(request.url.params) == {"dir": "workflows", "recurse": "true"}
            return httpx.Response(200, json=[remote_path, "../private.json", "画布.json", "readme.txt"])
        if request.url.path == "/userdata/workflows/画布.json":
            return httpx.Response(200, json={"nodes": [], "links": []})
        if request.url.path == f"/userdata/workflows/{remote_path}":
            assert b"workflows%2F" in request.url.raw_path
            return httpx.Response(200, json=workflow)
        if request.url.path == "/upload/image":
            filename = re.search(rb'filename="([^"]+)"', request.content).group(1).decode()
            uploaded.append(request.content)
            return httpx.Response(200, json={"name": filename, "subfolder": "", "type": "input"})
        if request.url.path == "/prompt":
            submitted.append(json.loads(request.content)["prompt"])
            return httpx.Response(200, json={"prompt_id": str(len(submitted))})
        if request.url.path.startswith("/history/"):
            prompt_id = request.url.path.rsplit("/", 1)[1]
            video = submitted[int(prompt_id) - 1].get("3", {}).get("class_type") == "SaveVideo"
            output = "3" if video else "9"
            filename = f"{prompt_id}.mp4" if video else f"{prompt_id}.png"
            key = "gifs" if video else "images"
            return httpx.Response(200, json={prompt_id: {"status": {"completed": True}, "outputs": {
                output: {key: [{"filename": filename, "subfolder": "", "type": "output"}]},
            }}})
        filename = request.url.params["filename"]
        if filename.endswith(".mp4"):
            return httpx.Response(200, content=b"test mp4", headers={"Content-Type": "video/mp4"})
        index = 0 if filename == "1.png" else 1
        return httpx.Response(200, content=images[index], headers={"Content-Type": "image/png"})

    monkeypatch.setattr(queue, "probe_media", lambda _: {
        "width": dimensions[0], "height": dimensions[1], "duration_ms": 1000,
        "sample_aspect_ratio": "1:1", "display_aspect_ratio": dimensions[2], "format_name": "mov,mp4",
    })
    mock_http(monkeypatch, remote)
    assert check(api).status_code == 200
    connection = "/api/shot-image-connections/8189"
    assert set(api.get(f"{connection}/workflows").json()["data"]) == {remote_path, "画布.json"}
    preview_url = f"{connection}/video-workflow/preview"
    assert api.get(preview_url, params={"path": "../private.json"}).status_code == 422
    assert api.get(preview_url, params={"path": "画布.json"}).status_code == 422
    preview = api.get(preview_url, params={"path": remote_path}).json()["data"]
    output, = preview["outputs"]
    assert output["suggested_prompt"] == "2"
    assert [node["id"] for node in output["inputs"]] == ["1"]
    assert [node["id"] for node in output["durations"]] == ["6"]
    config = {"path": remote_path, "sha256": preview["sha256"], "input_node": "1",
              "positive_node": "2", "output_node": "3"}
    select_url = f"{connection}/video-workflow/select"
    workflow["2"]["inputs"]["text"] = "updated"
    assert api.put(select_url, json=config).status_code == 409
    workflow["2"]["inputs"]["text"] = "placeholder"
    assert api.put(select_url, json=config).status_code == 200
    assert api.put(select_url, json={**config, "duration_node": "5"}).status_code == 422
    response = api.put(select_url, json={**config, "duration_node": "6"})
    assert response.status_code == 200
    saved = response.json()["data"]
    assert saved == {"video_configured": True, "video_workflow_path": remote_path,
                     "video_input_node": "1", "video_positive_node": "2",
                     "video_output_node": "3", "video_duration_node": "6"}
    public = api.get("/api/shot-image-connections").json()["data"][0]
    assert {key: public[key] for key in saved} == saved
    assert "video_workflow_json" not in public

    def enqueue(path=JOBS, **extra):
        response = api.post(path, json={"request_id": str(uuid4()), **extra})
        assert response.status_code == 202, response.text
        return response.json()["data"]["id"]

    save_test_image_workflow(engine)
    first_image = enqueue(generate_video=True)
    assert process(engine) and process(engine)
    assert len(submitted) == 1 and not uploaded
    assert process(engine)
    jobs = api.get(JOBS).json()["data"]
    first_video = jobs[0]["id"]
    assert jobs[0]["source_image_job_id"] == first_image
    assert jobs[0]["status"] == "pending" and jobs[1]["status"] == "succeeded"
    assert process(engine) and process(engine) and process(engine)
    assert images[0] in uploaded[0]
    assert submitted[1]["2"]["inputs"]["text"] == "Dolly toward the lighthouse"
    assert submitted[1]["5"]["inputs"]["text"] == "negative"
    assert submitted[1]["6"]["inputs"]["value"] == 15
    assert api.get(JOBS).json()["data"][0]["videos"] == [
        {"filename": "01.mp4", "width": 2560, "height": 1408, "duration_ms": 1000}
    ]
    assert api.get(f"{JOBS}/{first_video}/videos/01.mp4").content == b"test mp4"

    second_image = enqueue()
    assert process(engine) and process(engine) and process(engine)
    assert not process(engine)
    invalid_video = enqueue(f"{JOBS}/video")
    dimensions[:] = [1080, 1920, "9:16"]
    assert process(engine) and process(engine) and process(engine)
    jobs = api.get(JOBS).json()["data"]
    assert jobs[0]["id"] == invalid_video and jobs[0]["status"] == "failed"
    assert jobs[0]["source_image_job_id"] == second_image
    assert images[1] in uploaded[-1]
    assert submitted[-1]["6"]["inputs"]["value"] == 15
    assert next(job for job in jobs if job["videos"])["id"] == first_video
    assert api.get(f"{JOBS}/{invalid_video}/videos/01.mp4").status_code == 404

    dimensions[:] = [1920, 1080, "16:9"]
    imported = {"workflow": json.dumps(workflow), "input_node": "1", "positive_node": "2", "output_node": "3"}
    assert api.put(f"{connection}/video-workflow", json=imported).status_code == 200
    second_video = enqueue(f"{JOBS}/video")
    assert process(engine) and process(engine) and process(engine)
    assert submitted[-1]["6"]["inputs"]["value"] == 5
    assert next(job for job in api.get(JOBS).json()["data"] if job["videos"])["id"] == second_video


def test_global_default_can_switch_connections_and_use_an_imported_image_workflow(setup, monkeypatch):
    api, engine = setup
    default_url = "/api/shot-image-connections/default"
    request = {"request_id": str(uuid4())}
    assert api.get(default_url).json()["data"] is None
    assert api.post(JOBS, json=request).status_code == 422
    assert api.put(default_url, json={"port": 8190}).status_code == 404

    mock_http(monkeypatch, lambda _: httpx.Response(200, json={"devices": []}), ports=(8189, 8190))
    assert check(api).status_code == 200
    assert check(api, port=8190).status_code == 200
    assert api.get(default_url).json()["data"]["port"] == 8189
    assert api.put(default_url, json={"port": 8190}).status_code == 200

    path = Path(__file__).resolve().parents[3] / "examples" / "flux3_klein_production_api.json"
    response = api.put("/api/shot-image-connections/8190/image-workflow", json={
        "filename": path.name, "workflow": path.read_text(encoding="utf-8"),
    })
    assert response.status_code == 200, response.text
    state = api.get(default_url).json()["data"]
    assert state["image_workflow_path"] == path.name
    assert state["image_output_node"] == "9"
    assert "credential_id" not in state and "image_workflow_json" not in state

    response = api.post(JOBS, json=request)
    assert response.status_code == 202, response.text
    job = response.json()["data"]
    assert job["port"] == 8190

    assert api.put(default_url, json={"port": 8189}).status_code == 200
    assert api.post(JOBS, json=request).json()["data"]["id"] == job["id"]
    with Session(engine) as session:
        assert session.get(ShotImageJob, job["id"]).port == 8190


def test_select_remote_image_workflow_and_snapshot_for_new_jobs(setup, monkeypatch):
    api, engine = setup
    path = "image/Z-Image-Turbo FP8.api.json"
    workflow = {
        "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "positive"}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "negative"}},
        "3": {"class_type": "UNETLoader", "inputs": {"unet_name": "z_image_turbo_fp8.safetensors"}},
        "4": {"class_type": "KSampler", "inputs": {"positive": ["1", 0], "negative": ["2", 0], "model": ["3", 0]}},
        "5": {"class_type": "SaveImage", "inputs": {"images": ["4", 0], "filename_prefix": "old"}},
        "6": {"class_type": "SaveImage", "inputs": {"images": ["4", 0]}},
    }

    def remote(request):
        if request.url.path == "/system_stats":
            return httpx.Response(200, json={"devices": []})
        assert request.url.path == f"/userdata/workflows/{path}"
        return httpx.Response(200, json=workflow)

    mock_http(monkeypatch, remote)
    assert check(api).status_code == 200
    request = {"port": 8189, "request_id": str(uuid4()), "use_saved_workflow": True}
    assert api.post(JOBS, json=request).status_code == 422
    url = "/api/shot-image-connections/8189/image-workflow"
    response = api.get(f"{url}/preview", params={"path": path})
    assert response.status_code == 200, response.text
    preview = response.json()["data"]
    assert [item["id"] for item in preview["outputs"]] == ["5", "6"]
    output = preview["outputs"][0]
    assert (output["suggested_prompt"], output["suggested_negative"]) == ("1", "2")
    config = {"path": path, "sha256": preview["sha256"], "output_node": "5",
              "positive_node": "1", "negative_node": "2"}
    assert api.put(f"{url}/select", json={**config, "reference_nodes": ["3"]}).status_code == 422
    workflow["1"]["inputs"]["text"] = "changed"
    assert api.put(f"{url}/select", json=config).status_code == 409
    workflow["1"]["inputs"]["text"] = "positive"
    response = api.put(f"{url}/select", json=config)
    assert response.status_code == 200
    saved = response.json()["data"]
    assert saved == {"image_workflow_path": path, "image_output_node": "5",
                     "image_positive_node": "1", "image_negative_node": "2",
                     "image_reference_nodes": [], "image_sampling": None}
    public = api.get("/api/shot-image-connections").json()["data"][0]
    assert {key: public[key] for key in saved} == saved
    assert "image_workflow_json" not in public

    workflow["3"]["inputs"]["unet_name"] = "changed-after-save.safetensors"
    response = api.post(JOBS, json=request)
    assert response.status_code == 202, response.text
    with Session(engine) as session:
        job = session.get(ShotImageJob, response.json()["data"]["id"])
        compiled = json.loads(job.workflow_json)
        assert job.workflow_sha256 == preview["sha256"]
        assert job.output_node == "5" and "6" not in compiled
        assert compiled["1"]["inputs"]["text"] == "film grain\n\nweathered lighthouse"
        assert compiled["2"]["inputs"]["text"] == "blur\n\nrain"
        assert compiled["3"]["inputs"]["unet_name"] == "z_image_turbo_fp8.safetensors"


@pytest.mark.parametrize("count", [0, 1, 2, 3, 4])
def test_flux3_template_submits_only_mapped_reference_inputs(count):
    path = Path(__file__).resolve().parents[3] / "examples" / "image_flux3_klein_base_1280x720_api.json"
    raw = path.read_text(encoding="utf-8")
    output, = shot_connections._workflow_node_choices(json.loads(raw), image=True)
    assert (output["id"], output["suggested_prompt"], output["suggested_negative"]) == ("9", "18:17", "18:5")
    nodes = [str(index) for index in range(101, 105)]
    assert [item["id"] for item in output["inputs"]] == nodes
    references = [
        {"display_name": f"Asset {index}", "variant_key": "main", "usage_note": "Match the subject"}
        for index in range(count)
    ]
    request = shot_workflows.ImageRequest(
        port=8189, request_id=uuid4(), workflow=raw, positive_node="18:17", negative_node="18:5",
        output_node="9", reference_nodes=nodes, use_saved_workflow=True,
    )
    compiled, _, _ = shot_workflows.compile_workflow(
        request, SimpleNamespace(style_prompt="", style_negative_prompt=""),
        ShotFields(visual_description="Shot", image_prompt="Lighthouse", negative_prompt="Blur"),
        "job", references,
    )
    workflow = json.loads(compiled)
    assert workflow["18:17"]["inputs"]["value"].startswith("Lighthouse")
    assert workflow["18:5"]["inputs"]["text"] == "Blur"
    assert workflow["18:6"]["inputs"] == {"width": 1280, "height": 720, "batch_size": 1}
    assert [reference["node"] for reference in references] == nodes[:count]
    assert [node for node in nodes if node in workflow] == nodes[:count]
    for consumer, start in (("105", 0), ("18:11", 1)):
        links = {key: value for key, value in workflow[consumer]["inputs"].items() if key.startswith("images.")}
        assert links == {f"images.image{index}": [node, 0] for index, node in enumerate(nodes[:count], start)}


FLUX_PRODUCTION_PATH = Path(__file__).resolve().parents[3] / "examples" / "flux3_klein_production_api.json"


def test_saved_flux_sampling_defaults_and_overrides_reach_comfyui(setup, monkeypatch):
    _, engine = setup
    spec = shot_workflows.SavedImageWorkflow(
        workflow=FLUX_PRODUCTION_PATH.read_text(encoding="utf-8"),
        remote_path=FLUX_PRODUCTION_PATH.name, positive_node="4", negative_node="5", output_node="9",
    )
    with Session(engine) as session:
        connection = ShotImageConnection(
            port=8189, credential_id="test", image_workflow_json=spec.model_dump_json(exclude={"sampling"}),
        )
        session.add(connection)
        session.commit()
        assert shot_connections._public_image_workflow(connection)["image_sampling"] == {"cfg": 1.0, "steps": 8}

        monkeypatch.setattr(queue.credential_store, "load_secret", lambda _: TOKEN)
        request = shot_workflows.ImageRequest(port=8189, request_id=uuid4(), use_saved_workflow=True)
        result = shot_images.enqueue_shot("book", "s1", request, session)["data"]
        job = session.get(ShotImageJob, result["id"])

        saved = shot_connections.save_image_sampling(8189, shot_workflows.ImageSampling(cfg=1.5, steps=12), session)
        assert saved["data"]["image_sampling"] == {"cfg": 1.5, "steps": 12}
        assert json.loads(job.workflow_json)["7"]["inputs"]["steps"] == 8

        resolved = shot_workflows._resolve_image_workflow(request, connection)
        new_graph, _, _ = shot_workflows.compile_workflow(
            resolved, session.get(ShotBook, "book"), session.get(BookShot, ("book", "s1")), "new-job", [],
        )
        sampler = json.loads(new_graph)["7"]["inputs"]
        assert (sampler["cfg"], sampler["steps"]) == (1.5, 12)

        def remote(http_request):
            if http_request.url.path == "/system_stats":
                return httpx.Response(200, json={"devices": []})
            assert http_request.url.path == "/prompt"
            graph = json.loads(http_request.content)["prompt"]
            assert graph["5"]["inputs"]["text"] == "blur\n\nrain"
            assert graph["7"]["inputs"]["cfg"] == 1.0
            assert graph["7"]["inputs"]["steps"] == 8
            return httpx.Response(200, json={"prompt_id": "sampling-test"})

        mock_http(monkeypatch, remote)
        assert queue.process_next(session)
        assert session.get(ShotImageJob, job.id).prompt_id == "sampling-test"


@pytest.mark.parametrize("count", range(6))
def test_flux_production_compiles_reference_slots_and_sampling_defaults(count, monkeypatch):
    def seed(bits):
        assert bits == 63
        return 2**62

    monkeypatch.setattr(shot_workflows.secrets, "randbits", seed)
    raw = FLUX_PRODUCTION_PATH.read_text(encoding="utf-8")
    payload = shot_workflows.ImageRequest(port=8189, request_id=uuid4(), workflow=raw)
    references = [
        {"display_name": f"Asset {index}", "variant_key": "main", "usage_note": "Match subject"}
        for index in range(count)
    ]
    compiled, output, template_hash = shot_workflows.compile_workflow(
        payload, SimpleNamespace(style_prompt="Film grain", style_negative_prompt=""),
        ShotFields(visual_description="Shot", image_prompt="Lighthouse",
                   negative_prompt="Blur" if count else ""),
        "job", references, vary_seed=True,
    )
    graph = json.loads(compiled)
    sampler = graph["7"]["inputs"]
    assert output == "9"
    assert template_hash == hashlib.sha256(raw.encode()).hexdigest()
    assert graph["6"]["inputs"] == {"width": 1280, "height": 720, "batch_size": 1}
    assert (sampler["steps"], sampler["cfg"], sampler["seed"]) == (16, 1.5 if count else 1, 2**62)
    assert graph["4"]["inputs"]["text"].startswith("Film grain\n\nLighthouse")
    assert graph["5"]["inputs"]["text"] == ("Blur" if count else "")
    nodes = [str(31 + index) for index in range(count)]
    assert [key for key, node in graph.items() if node["class_type"] == "LoadImage"] == nodes
    assert [item["node"] for item in references] == nodes
    if count:
        assert (sampler["positive"], sampler["negative"]) == (["17", 0], ["17", 1])
        assert graph["17"] == {"class_type": "ReferenceMultiLatent", "inputs": {
            "positive": ["4", 0], "negative": ["5", 0], "vae": ["3", 0],
            "resolution": "resize", "resolution.megapixels": 1.0,
            **{f"images.image{index}": [node, 0] for index, node in enumerate(nodes)},
        }}
    else:
        assert "17" not in graph
        assert (sampler["positive"], sampler["negative"]) == (["4", 0], ["5", 0])


def test_flux_production_remote_selection_uploads_five_references(setup, monkeypatch):
    api, engine = setup
    graph = json.loads(FLUX_PRODUCTION_PATH.read_text(encoding="utf-8"))
    uploaded = []

    def remote(request):
        if request.url.path == "/system_stats":
            return httpx.Response(200, json={"devices": []})
        if request.url.path == "/userdata/workflows/flux3_klein_production_api.json":
            return httpx.Response(200, json=graph)
        if request.url.path == "/upload/image":
            name = re.search(rb'filename="([^"]+)"', request.content)[1].decode()
            uploaded.append(name)
            return httpx.Response(200, json={"name": name, "subfolder": "", "type": "input"})
        assert request.url.path == "/prompt"
        prompt = json.loads(request.content)["prompt"]
        assert [prompt[str(node)]["inputs"]["image"] for node in range(31, 36)] == uploaded
        assert "参考图 5 Asset 4" in prompt["4"]["inputs"]["text"]
        assert prompt["5"]["inputs"]["text"] == "blur\n\nrain"
        return httpx.Response(200, json={"prompt_id": "flux-production-5"})

    mock_http(monkeypatch, remote)
    assert check(api).status_code == 200
    path = "flux3_klein_production_api.json"
    url = "/api/shot-image-connections/8189/image-workflow"
    preview = api.get(f"{url}/preview", params={"path": path}).json()["data"]
    output, = preview["outputs"]
    assert (output["id"], output["suggested_prompt"], output["suggested_negative"]) == ("9", "4", "5")
    assert output["dynamic_reference_capacity"] == 5 and output["inputs"] == []
    response = api.put(f"{url}/select", json={
        "path": path, "sha256": preview["sha256"], "output_node": "9", "positive_node": "4",
    })
    assert response.status_code == 200, response.text
    assert response.json()["data"]["image_dynamic_reference_capacity"] == 5
    with Session(engine) as session:
        for index in range(5):
            asset_id = f"ref-{index}"
            session.add(BookAsset(book_id="book", asset_id=asset_id, asset_type="person", entity_id=asset_id,
                                  variant_key="main", display_name=f"Asset {index}", reference_mode="manual"))
            session.add(BookShotAsset(book_id="book", shot_id="s1", asset_id=asset_id, ref_order=index,
                                      usage_note="Match subject"))
        session.commit()
    buffer = io.BytesIO()
    Image.new("RGB", (8, 4), "red").save(buffer, "PNG")
    for index in range(5):
        response = api.put(f"/api/shot-books/book/assets/ref-{index}/image",
                           files={"file": ("ref.png", buffer.getvalue(), "image/png")})
        assert response.status_code == 200, response.text
    response = api.post(JOBS, json={"port": 8189, "request_id": str(uuid4()), "use_saved_workflow": True})
    assert response.status_code == 202, response.text
    assert process(engine)
    assert len(uploaded) == 5
    assert api.get(JOBS).json()["data"][0]["prompt_id"] == "flux-production-5"


def test_media_batch_waits_for_every_image_and_preserves_order_through_merge(setup, monkeypatch):
    monkeypatch.setattr(queue.cloud_gpu, "_release_legacy", lambda *_: None)
    api, engine = setup
    workflow = {
        "1": {"class_type": "LoadImage", "inputs": {"image": "placeholder.png"}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "placeholder"}},
        "3": {"class_type": "SaveVideo", "inputs": {"video": ["4", 0], "filename_prefix": "video"}},
        "4": {"class_type": "ImageToVideo", "inputs": {"image": ["1", 0], "positive": ["2", 0]}},
    }
    with Session(engine) as session:
        session.get(ShotBook, "book").video_resolution = ""
        first = session.get(BookShot, ("book", "s1"))
        first.shot_order = 2
        first.start_ms, first.end_ms = 1000, 2000
        first.motion_prompt = "second video"
        session.add(BookShot(book_id="book", shot_id="s2", shot_order=1, start_ms=0, end_ms=1000,
                             duration_ms=1000, visual_source="generate_image", visual_description="First shot",
                             image_prompt="first image", motion_prompt="first video"))
        session.add(BookAsset(book_id="book", asset_id="ref", entity_id="tower", asset_type="object",
                              display_name="Tower", variant_key="default", reference_mode="generate"))
        session.add(BookShotAsset(book_id="book", shot_id="s1", asset_id="ref", ref_order=1, usage_note="Background"))
        spec = shot_workflows.VideoWorkflow(workflow=json.dumps(workflow), input_node="1",
                                         positive_node="2", output_node="3")
        image = shot_workflows.SavedImageWorkflow(
            workflow=json.dumps({
                "1": {"class_type": "LoadImage", "inputs": {"image": "placeholder.png"}},
                "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "placeholder"}},
                "3": {"class_type": "SaveImage", "inputs": {"images": ["4", 0]}},
                "4": {"class_type": "ImageSampler", "inputs": {"image": ["1", 0], "positive": ["2", 0]}},
            }), remote_path="image.api.json", positive_node="2", output_node="3", reference_nodes=["1"],
        )
        session.add(ShotImageConnection(port=8189, credential_id="batch-token",
                                        video_workflow_json=spec.model_dump_json(),
                                        image_workflow_json=image.model_dump_json()))
        session.commit()
    monkeypatch.setattr(queue.credential_store, "load_secret", lambda _: TOKEN)
    dispatch_to_comfyui = queue._dispatch
    calls = []
    archived_videos = []

    def dispatch(session, job):
        if job.book_id == "next-book":
            job.status, job.prompt_id, job.next_check = "remote", "next-remote", queue.time.time() + 3600
            session.commit()
            return
        calls.append((job.shot_id or job.asset_id, "reference" if job.asset_id else job.media_kind))
        if job.media_kind == "image":
            compiled = json.loads(job.workflow_json)
            assert compiled["3"]["class_type"] == "SaveImage"
            if job.shot_id == "s1":
                reference, = json.loads(job.references_json)
                assert reference["node"] == "1"
        job.status = "downloading"
        job.started_at = queue.time.time()
        job.remote_elapsed_ms = 2000 if job.media_kind == "video" else 1000
        session.commit()

    download_interrupted = True

    def download(session, job):
        nonlocal download_interrupted
        if job.asset_id is not None:
            job.images_json = json.dumps([{"filename": "01.png", "sha256": "reference-hash"}])
        if job.shot_id == "s2" and job.media_kind == "image" and download_interrupted:
            download_interrupted = False
            job.status = "waiting_download"
            return
        if job.media_kind == "video":
            source = session.get(ShotImageJob, json.loads(job.video_json)["source_image_job_id"])
            assert source.shot_id == job.shot_id and source.status == "succeeded"
            archived_videos.append(queue.image_path(job, "01.mp4"))
        job.status = "succeeded"

    monkeypatch.setattr(queue, "_dispatch", dispatch)
    monkeypatch.setattr(queue, "_download", download)
    url = "/api/shot-books/book/media-batches"
    default_url = "/api/shot-image-connections/default"
    assert api.put(default_url, json={"port": 8189}).status_code == 200
    request = {"request_id": str(uuid4())}
    response = api.post(url, json=request)
    assert response.status_code == 202, response.text
    batch_id = response.json()["data"]["id"]
    assert len(batch_id) == 10
    batch_url = f"{url}/{batch_id}"
    assert api.post(url, json=request).json()["data"]["id"] == batch_id
    assert api.post(JOBS, json={**request, "request_id": str(uuid4())}).status_code == 409

    def pause_during_health_check(request):
        assert request.url.path == "/system_stats"
        assert api.post(f"{batch_url}/pause").json()["data"]["paused"] is True
        return httpx.Response(200, json={"devices": []})

    with monkeypatch.context() as patch:
        mock_http(patch, pause_during_health_check)
        patch.setattr(queue, "_dispatch", dispatch_to_comfyui)
        assert process(engine)
    assert api.get(batch_url).json()["data"]["paused"] is True
    assert not process(engine)
    assert api.post(JOBS, json={**request, "request_id": str(uuid4())}).status_code == 409
    queued_request = {"request_id": str(uuid4()), "shot_ids": ["s1"]}
    queued_response = api.post(url, json=queued_request)
    assert queued_response.status_code == 202, queued_response.text
    queued = queued_response.json()["data"]
    assert queued["status"] == "queued"
    assert queued["queue_position"] == 1
    assert api.post(url, json=queued_request).json()["data"]["id"] == queued["id"]
    queued_url = f"{url}/{queued['id']}"
    assert api.post(f"{queued_url}/pause").json()["data"]["paused"] is True
    assert api.post(f"{queued_url}/resume").json()["data"]["status"] == "queued"
    with Session(engine) as session:
        session.add(ShotBook(**session.get(ShotBook, "book").model_dump(exclude={"id"}),
                             id="next-book"))
        session.add(BookShot(**session.get(BookShot, ("book", "s1")).model_dump(exclude={"book_id"}),
                             book_id="next-book"))
        session.commit()
    next_url = url.replace("/book/", "/next-book/")
    next_response = api.post(next_url, json={"request_id": str(uuid4())})
    assert next_response.status_code == 202, next_response.text
    next_id = next_response.json()["data"]["id"]
    # Explicitly hold the other book until this merge. A paused book no longer reserves its port.
    assert api.post(f"{next_url}/{next_id}/pause").status_code == 200
    assert not process(engine)
    assert api.post(f"{batch_url}/resume").json()["data"]["paused"] is False

    assert process(engine)
    assert api.post(f"{batch_url}/pause").status_code == 200
    assert process(engine)  # Archive the reference that was already in flight.
    assert not process(engine)
    assert calls == [("ref", "reference")]
    assert api.post(f"{batch_url}/resume").status_code == 200
    assert process(engine) and process(engine)
    assert process(engine)  # Prepare the next shot's references while the previous download is paused.
    assert not process(engine)
    details = api.get(f"{url}/{batch_id}").json()["data"]
    assert [item["shot_id"] for item in details["items"]] == ["s2", "s1"]
    assert details["items"][0]["image"]["status"] == "waiting_download"
    assert all(item["video"] is None for item in details["items"])
    first_jobs = JOBS.replace("/s1/", "/s2/")
    image_id = api.get(first_jobs).json()["data"][0]["id"]
    assert api.post(f"{first_jobs}/{image_id}/resume").status_code == 200
    for _ in range(20):
        process(engine)
    assert calls == [("ref", "reference"), ("s2", "image"), ("s1", "image"), ("s2", "video"), ("s1", "video")]
    assert api.post(f"{batch_url}/pause").json()["data"]["status"] == "merge_pending"
    assert api.get(queued_url).json()["data"]["items"][0]["image"]["status"] == "queued"
    assert api.post(f"{next_url}/{next_id}/resume").status_code == 200
    assert process(engine)
    assert api.get(f"{next_url}/{next_id}").json()["data"]["items"][0]["image"]["status"] == "remote"
    with Session(engine) as session:
        assert not delivery._process_merge(session)
    assert api.post(f"{batch_url}/resume").status_code == 200

    def failed_merge(_paths, _output, _process_id, **_timing):
        raise RuntimeError("test merge error")

    monkeypatch.setattr(delivery, "_merge_clips", failed_merge)
    with Session(engine) as session:
        assert delivery._process_merge(session)
    assert api.get(f"{url}/{batch_id}").json()["data"]["status"] == "merge_failed"
    assert not api.get(batch_url).json()["data"]["video_available"]
    assert api.get(f"{batch_url}/video").status_code == 404
    with Session(engine) as session:
        cache = delivery.export_cache_dir(delivery.batch_video_path(session.get(ShotMediaBatch, batch_id)))
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "000000.mov").write_bytes(b"cached")
    (cache / "notes.txt").touch()
    assert api.get(batch_url).json()["data"]["has_cache"]
    assert api.get(batch_url).json()["data"]["cache_bytes"] == 6
    with monkeypatch.context() as patch:
        def broken_path(_batch):
            raise ValueError("invalid archive")
        patch.setattr(delivery, "batch_video_path", broken_path)
        assert api.get(batch_url).json()["data"]["cache_bytes"] is None
        assert api.delete(f"{batch_url}/export-cache").status_code == 409
    with monkeypatch.context() as patch:
        remove = delivery.shot_export.remove_cache
        def while_cleaning(directory, output):
            with Session(engine) as writer:
                database.begin_immediate(writer)
                writer.rollback()
            assert api.post(f"{batch_url}/merge").status_code == 409
            assert api.delete(f"{batch_url}/export-cache").status_code == 409
            remove(directory, output)
        patch.setattr(delivery.shot_export, "remove_cache", while_cleaning)
        assert api.delete(f"{batch_url}/export-cache").status_code == 200
    assert api.get(batch_url).json()["data"]["cache_bytes"] == 0
    assert (cache / "notes.txt").exists() and not (cache / "000000.mov").exists()
    (cache / "notes.txt").unlink()
    assert api.post(f"{batch_url}/merge", json={"low_cpu": True}).status_code == 200
    assert api.delete(f"{batch_url}/export-cache").status_code == 409
    assert api.get(batch_url).json()["data"]["low_cpu"]

    def merge(paths, output, _process_id, *, items, low_cpu=None):
        assert low_cpu is True
        delivery.shot_export.decisions[_process_id] = ("transcode", "第 1 镜视频含 B 帧")
        assert api.get(batch_url).json()["data"]["merge_method"] == "transcode"
        assert paths == archived_videos
        assert output.name == f"Example__{batch_id}.mp4"
        assert {path.parent for path in paths} == {output.parent / "视频"}
        assert [(item["start_ms"], item["end_ms"]) for item in items] == [(0, 1000), (1000, 2000)]
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"merged mp4")
        return 2000

    monkeypatch.setattr(delivery, "_merge_clips", merge)
    with monkeypatch.context() as patch, Session(engine) as session:
        patch.setattr(delivery.shot_export, "remove_cache", while_cleaning)
        assert delivery._process_merge(session)
    details = api.get(f"{url}/{batch_id}").json()["data"]
    assert details["status"] == "succeeded" and details["duration_ms"] == 2000
    assert details["merge_method"] == "transcode" and "B 帧" in details["merge_reason"]
    assert details["video_available"]
    assert api.post(f"{batch_url}/pause").status_code == 409
    assert details["elapsed_ms"] >= details["merge_elapsed_ms"] >= 0
    assert details["image_elapsed_ms"] == 3000
    assert details["video_elapsed_ms"] == 4000
    assert all(item["image"]["elapsed_ms"] == 1000 and item["video"]["elapsed_ms"] == 2000
               for item in details["items"])
    assert api.get(f"{url}/{batch_id}/video").content == b"merged mp4"
    with Session(engine) as session:
        legacy = session.get(ShotMediaBatch, batch_id)
        legacy.narration_id = "missing-file"
        session.commit()
    assert api.post(f"{batch_url}/merge").status_code == 200

    assert api.get(batch_url).json()["data"]["merge_method"] is None
    with monkeypatch.context() as patch, Session(engine) as session:
        patch.setattr(delivery, "_merge_clips", failed_merge)
        assert delivery._process_merge(session)
    failed = api.get(batch_url).json()["data"]
    assert failed["status"] == "merge_failed" and failed["video_available"]
    assert api.get(f"{batch_url}/video").content == b"merged mp4"
    assert api.post(f"{batch_url}/merge").status_code == 200

    def superseded(paths, output, project, *, items, low_cpu=None):
        cache = delivery.export_cache_dir(output)
        cache.mkdir(exist_ok=True)
        with Session(engine) as other:
            batch = other.get(ShotMediaBatch, batch_id)
            batch.status = "merge_pending"
            other.commit()
        return 2000

    monkeypatch.setattr(delivery, "_merge_clips", superseded)
    with Session(engine) as session:
        assert delivery._process_merge(session)
        cache = delivery.export_cache_dir(delivery.batch_video_path(session.get(ShotMediaBatch, batch_id)))
        assert cache.is_dir()
    monkeypatch.setattr(delivery, "_merge_clips", merge)
    with Session(engine) as session:
        assert delivery._process_merge(session)
    assert not cache.exists()
    assert api.get(f"{batch_url}/video").content == b"merged mp4"
    assert api.post(f"{queued_url}/pause").json()["data"]["paused"] is True
    assert not process(engine)
    assert api.get(f"{next_url}/{next_id}").json()["data"]["status"] == "images"
    assert api.post(f"{queued_url}/resume").status_code == 200
    assert not process(engine)
    assert api.get(queued_url).json()["data"]["status"] == "queued"


def test_merge_timing_quantizes_boundaries_for_all_or_selected_shots():
    items = [{"shot_id": "a", "start_ms": 0, "end_ms": 1017},
             {"shot_id": "b", "start_ms": 1017, "end_ms": 2034},
             {"shot_id": "c", "start_ms": 2034, "end_ms": 3051}]
    assert delivery.merge_timing(items) == [31, 30, 31]
    assert delivery.merge_timing(items[::2]) == [31, 30]


def test_merge_clips_preserves_frame_boundaries_and_removes_audio(tmp_path, monkeypatch):
    settings = ffmpeg.get_settings()
    if not all(shutil.which(path) for path in (settings.ffmpeg_path, settings.ffprobe_path)):
        pytest.skip("FFmpeg and ffprobe are required for media validation")
    paths = [tmp_path / "source-a.mp4", tmp_path / "source-b.mp4"]
    ffmpeg.run_ffmpeg(["-f", "lavfi", "-i", "color=red:s=96x64:r=25:d=2",
                       "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-c:v", "libx264", str(paths[0])])
    ffmpeg.run_ffmpeg(["-f", "lavfi", "-i", "color=blue:s=96x64:r=25:d=2", "-c:v", "libx264", str(paths[1])])
    assert ffmpeg.probe_media(paths[0])["audio_stream_count"] == 1
    items = [{"shot_id": "a", "start_ms": 0, "end_ms": 1017},
             {"shot_id": "b", "start_ms": 1017, "end_ms": 2034}]
    monkeypatch.setattr(delivery.process_runner, "check_cancelled", lambda _: None)
    output = tmp_path / "video.mp4"
    assert delivery._merge_clips(paths, output, "test", items=items) == 2033
    media = ffmpeg.probe_media(output)
    assert media["frame_count"] == 61
    assert media["audio_stream_count"] == 0
    narration = tmp_path / "narration.wav"
    ffmpeg.run_ffmpeg(["-f", "lavfi", "-i", "sine=frequency=440:duration=2", str(narration)])
    for item in items:
        item["video_resolution"] = "320x180"
    narrated = tmp_path / "narrated.mp4"
    assert delivery._merge_clips(paths, narrated, "test", items=items, narration=narration) == 2033
    with_voice = ffmpeg.probe_media(narrated)
    assert (with_voice["width"], with_voice["height"]) == (320, 180)
    assert with_voice["audio_stream_count"] == 1 and with_voice["frame_count"] == 61
    with pytest.raises(ValueError, match="连续"):
        delivery.validate_narration(narration, [items[0], {**items[1], "start_ms": 1050}])
    padded = [{**items[0], "end_ms": 2333}]
    padded_output = tmp_path / "padded.mp4"
    assert delivery._merge_clips(paths[:1], padded_output, "test", items=padded) == 2333
    assert ffmpeg.probe_media(padded_output)["frame_count"] == 70
    short = [{**items[0], "end_ms": 2367}]
    with pytest.raises(ValueError, match="镜头 a 的归档视频偏短"):
        delivery._merge_clips(paths[:1], output, "test", items=short)
    assert ffmpeg.probe_media(output)["frame_count"] == 61


def test_ambiguous_submission_never_posts_again(setup, monkeypatch):
    api, engine = setup
    submits = []

    def remote(request):
        if request.url.path == "/system_stats":
            return httpx.Response(200, json={"devices": []})
        assert request.url.path == "/prompt"
        submits.append(request)
        raise httpx.ReadTimeout("response lost", request=request)

    mock_http(monkeypatch, remote)
    assert check(api).status_code == 200
    payload = {"port": 8189, "request_id": str(uuid4())}
    bad = api.post(JOBS, json={**payload, "workflow": '{"nodes":[]}'})
    assert bad.status_code == 422
    save_test_image_workflow(engine)
    job_id = api.post(JOBS, json=payload).json()["data"]["id"]
    assert process(engine)
    assert api.get(JOBS).json()["data"][0]["status"] == "submission_unknown"
    assert not process(engine)
    assert len(submits) == 1
    assert api.post(f"{JOBS}/{job_id}/resume").status_code == 409
    assert api.post(f"{JOBS}/{job_id}/resolve-unknown").json()["data"]["status"] == "closed"


@pytest.mark.parametrize("location", ["queue", "history"])
def test_ambiguous_submission_recovers_original_result(setup, monkeypatch, location):
    api, engine = setup
    clock = SimpleNamespace(value=100)
    monkeypatch.setattr(queue, "time", SimpleNamespace(time=lambda: clock.value))
    submissions = []
    state = "offline"
    image = io.BytesIO()
    Image.new("RGB", (16, 9)).save(image, format="PNG")

    def remote(request):
        path = request.url.path
        if path == "/system_stats":
            return httpx.Response(200, json={"devices": []})
        if path == "/prompt":
            submissions.append(json.loads(request.content)["client_id"])
            raise httpx.ReadTimeout("response lost", request=request)
        if path == "/queue" and not submissions:
            return httpx.Response(200, json={"queue_pending": [], "queue_running": []})
        prompt = [0, "original", {}, {"client_id": submissions[0]}, ["9"]]
        if path == "/queue":
            if state == "offline":
                return httpx.Response(503)
            pending = [prompt] if state == "visible" and location == "queue" else []
            return httpx.Response(200, json={"queue_pending": pending, "queue_running": []})
        entry = {"prompt": prompt, "status": {"completed": True}, "outputs": {
            "9": {"images": [{"filename": "original.png", "subfolder": "", "type": "output"}]},
        }}
        if path == "/history":
            return httpx.Response(200, json={"original": entry} if state == "visible" else {})
        if path == "/history/original":
            return httpx.Response(200, json={"original": entry})
        assert path == "/view"
        return httpx.Response(200, content=image.getvalue(), headers={"content-type": "image/png"})

    mock_http(monkeypatch, remote, custom_queue=True)
    assert check(api).status_code == 200
    save_test_image_workflow(engine)
    job_id = api.post(JOBS, json={"port": 8189, "request_id": str(uuid4())}).json()["data"]["id"]
    assert process(engine)
    # A failed lookup and an empty lookup must both leave the original submission intact.
    clock.value += queue.REMOTE_RETRY_SECONDS
    assert process(engine)
    assert not process(engine)
    state = "missing"
    clock.value += queue.SUBMISSION_LOOKUP_INTERVAL
    assert process(engine)
    assert api.get(JOBS).json()["data"][0]["status"] == "submission_unknown"
    state = "visible"
    clock.value += queue.SUBMISSION_LOOKUP_INTERVAL
    assert process(engine)
    assert process(engine)
    assert process(engine)
    job = api.get(JOBS).json()["data"][0]
    assert (job["status"], job["prompt_id"], submissions) == ("succeeded", "original", [job_id])


def test_restart_preserves_an_interrupted_submission_as_unknown(setup, monkeypatch):
    api, engine = setup
    mock_http(monkeypatch, lambda request: httpx.Response(200, json={"devices": []}))
    assert check(api).status_code == 200
    save_test_image_workflow(engine)
    payload = {"port": 8189, "request_id": str(uuid4())}
    job_id = api.post(JOBS, json=payload).json()["data"]["id"]
    with Session(engine) as session:
        session.get(ShotImageJob, job_id).status = "submitting"
        session.commit()
    monkeypatch.setattr(queue, "engine", engine)
    stop, thread = queue.start_worker()
    stop.set()
    thread.join(5)
    assert not thread.is_alive()
    assert api.get(JOBS).json()["data"][0]["status"] == "submission_unknown"


def test_saved_password_is_private_and_reused_by_worker(setup, monkeypatch):
    api, engine = setup
    attempts = []
    password = "  ssh password  "

    def ensure(port, target, **options):
        attempts.append(options)
        if options.get("password") == "wrong":
            raise ssh_tunnel.TunnelError("SSH 密码认证失败")

    monkeypatch.setattr(ssh_tunnel.tunnels, "ensure", ensure)
    mock_http(monkeypatch, lambda request: httpx.Response(200, json={
        "devices": [{"name": f"GPU {password} {TOKEN}"}],
    }))
    settings = {"ssh_host": "gpu.example", "ssh_user": "root", "ssh_auth": "password"}
    assert check(api, **settings).status_code == 422
    response = check(api, ssh_password=password, **settings)
    assert response.status_code == 200
    assert password not in response.text and TOKEN not in response.text
    connections = api.get("/api/shot-image-connections").json()["data"]
    assert connections[0]["ssh_auth"] == "password"
    assert "ssh_password_credential_id" not in connections[0]
    assert check(api, ssh_password="wrong", **settings).status_code == 422
    assert check(api, token=None, **settings).status_code == 200
    assert attempts[-1] == {"password": password, "verify_password": False}
    with Session(engine) as session, queue.open_connection(session, 8189):
        assert attempts[-1] == {"password": password}
    assert attempts[0] == {"password": password, "verify_password": True}


def test_workspace_upgrade_preserves_connection_and_remote_job(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'v66.sqlite'}")
    monkeypatch.setattr(database, "engine", engine)
    try:
        database._apply_migrations(target_version=66)
        with engine.begin() as connection:
            connection.exec_driver_sql("ALTER TABLE voice_generation_tasks DROP COLUMN workspace")
        with Session(engine) as session:
            session.add(ShotBook(id="book", workbook_name="shots.xlsx", project_title="Example", schema_version="1",
                                 source_kind="srt", source_name="example", source_sha256="x", aspect_ratio="16:9",
                                 style_prompt="", style_negative_prompt=""))
            session.add(ShotImageConnection(port=8189, credential_id="saved-token"))
            session.flush()
            session.add(BookShot(book_id="book", shot_id="s1", shot_order=1, start_ms=0, end_ms=1000,
                                 duration_ms=1000, visual_source="generate_image", visual_description="A lighthouse"))
            session.flush()
            session.add(ShotGenerationDefaults(id=1, port=8189))
            session.add(ShotImageJob(
                id="old", book_id="book", shot_id="s1", port=8189, request_id="request",
                workflow_json="{}", workflow_sha256="hash", output_node="9", workspace="workspace",
                status="remote", prompt_id="remote-1",
            ))
            session.commit()
        database.create_db_and_tables()
        with Session(engine) as session:
            assert session.get(ShotImageConnection, 8189).credential_id == "saved-token"
            assert session.get(ShotGenerationDefaults, 1).port == 8189
            assert session.get(ShotImageJob, "old").prompt_id == "remote-1"
            session.connection().exec_driver_sql("SELECT workspace FROM voice_generation_tasks")
    finally:
        engine.dispose()


@pytest.mark.parametrize("missing_column", [True, False])
def test_v50_repairs_v49_shot_jobs(tmp_path, monkeypatch, missing_column):
    engine = create_engine(f"sqlite:///{tmp_path / 'v49.sqlite'}")
    monkeypatch.setattr(database, "engine", engine)
    try:
        database._apply_migrations(target_version=49)
        if missing_column:
            with engine.begin() as connection:
                connection.exec_driver_sql("ALTER TABLE shot_image_jobs DROP COLUMN remote_cancel_requested")

        database.create_db_and_tables()
        database.create_db_and_tables()

        with Session(engine) as session:
            assert shot_images.list_shot_jobs("book", "s1", session)["data"] == []
    finally:
        engine.dispose()


def test_password_tunnel_verifies_host_and_forwards_tcp(tmp_path, monkeypatch):
    key = paramiko.RSAKey.generate(2048)
    received = []

    class Server(paramiko.ServerInterface):
        def check_auth_password(self, username, password):
            return paramiko.AUTH_SUCCESSFUL if (username, password) == ("root", "test password") else paramiko.AUTH_FAILED

        def check_channel_direct_tcpip_request(self, chanid, origin, destination):
            received.append(destination)
            return paramiko.OPEN_SUCCEEDED

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(8)
        ssh_port = listener.getsockname()[1]
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        hosts = tmp_path / ".ssh" / "known_hosts"
        hosts.parent.mkdir()
        hosts.write_text(f"[127.0.0.1]:{ssh_port} {key.get_name()} {key.get_base64()}\n", encoding="utf-8")

        def serve():
            connection, _ = listener.accept()
            with paramiko.Transport(connection) as transport:
                transport.add_server_key(key)
                transport.start_server(server=Server())
                with transport.accept(8) as channel:
                    channel.settimeout(8)
                    channel.sendall(channel.recv(4096).upper())
                    channel.shutdown_write()

        server = Thread(target=serve, daemon=True)
        server.start()
        client = ssh_password.authenticate("127.0.0.1", ssh_port, "root", "test password")
        tunnel = ssh_password.PasswordTunnel(client, 0, 8188)
        try:
            with socket.create_connection(tunnel.server.server_address, timeout=8) as local:
                local.sendall(b"comfyui tunnel")
                assert local.recv(4096) == b"COMFYUI TUNNEL"
            assert received == [("127.0.0.1", 8188)]
        finally:
            tunnel.close()
            server.join(8)
        assert not server.is_alive()


def test_tunnel_checks_successful_bind_and_only_stops_owned_process(monkeypatch):
    launch = []

    class Process:
        def __init__(self, stderr):
            self.stderr = io.BytesIO(stderr)
            self.code = None

        def poll(self):
            return self.code

        def terminate(self):
            self.code = 1

        def wait(self, timeout=None):
            return self.code

    def spawn(command, **kwargs):
        assert "StrictHostKeyChecking=yes" in command
        assert "127.0.0.1:8189:127.0.0.1:8188" in command
        stderr = b"debug1: Local forwarding listening on 127.0.0.1 port 8189.\n"
        stderr += (b"debug1: channel 0: new port-listener [port listener]\n" if launch else
                   b"bind [127.0.0.1]:8189: Address already in use\n")
        launch.append(Process(stderr))
        return launch[-1]

    monkeypatch.setattr(ssh_tunnel.shutil, "which", lambda name: "ssh")
    monkeypatch.setattr(ssh_tunnel.subprocess, "Popen", spawn)
    manager = ssh_tunnel.TunnelManager()
    target = ssh_tunnel.Target("gpu.example", "root", 23, 8188)
    with pytest.raises(ssh_tunnel.TunnelError, match="端口已占用"):
        manager.ensure(8189, target)
    manager.ensure(8189, target)
    manager.ensure(8189, target)
    assert len(launch) == 2
    assert launch[1].poll() is None
    manager.stop()
    assert launch[1].poll() == 1


def test_reuse_shot_batch_and_single_video_generation(setup, monkeypatch, tmp_path):
    monkeypatch.setattr(queue.cloud_gpu, "_release_legacy", lambda *_: None)
    api, engine = setup
    video_wf = {
        "1": {"class_type": "LoadImage", "inputs": {"image": "placeholder.png"}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "placeholder"}},
        "3": {"class_type": "SaveVideo", "inputs": {"video": ["4", 0], "filename_prefix": "video"}},
        "4": {"class_type": "ImageToVideo", "inputs": {"image": ["1", 0], "positive": ["2", 0]}},
    }
    image_wf = {
        "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "placeholder"}},
        "2": {"class_type": "SaveImage", "inputs": {"images": ["3", 0]}},
        "3": {"class_type": "ImageSampler", "inputs": {"positive": ["1", 0]}},
    }
    with Session(engine) as session:
        session.get(ShotBook, "book").video_resolution = ""
        first = session.get(BookShot, ("book", "s1"))
        first.motion_prompt = "first camera move"
        session.add(BookShot(
            book_id="book", shot_id="s2", shot_order=2, start_ms=1000, end_ms=2000, duration_ms=1000,
            visual_source="reuse_shot", reuse_shot_id="s1", visual_description="Reuse lighthouse",
            image_prompt="", motion_prompt="slow tilt down",
        ))
        spec = shot_workflows.VideoWorkflow(workflow=json.dumps(video_wf), input_node="1",
                                            positive_node="2", output_node="3")
        image = shot_workflows.SavedImageWorkflow(
            workflow=json.dumps(image_wf), remote_path="image.api.json", positive_node="1", output_node="2",
        )
        session.add(ShotImageConnection(port=8189, credential_id="reuse-token",
                                        video_workflow_json=spec.model_dump_json(),
                                        image_workflow_json=image.model_dump_json()))
        session.commit()
    monkeypatch.setattr(queue.credential_store, "load_secret", lambda _: TOKEN)
    assert api.put("/api/shot-image-connections/default", json={"port": 8189}).status_code == 200

    # 1. Single-shot image generation on reuse_shot without image_prompt is rejected cleanly.
    res = api.post("/api/shot-books/book/shots/s2/image-jobs", json={"request_id": str(uuid4())})
    assert res.status_code == 422
    assert "复用 s1" in res.json()["error"]

    # 2. Single-shot video on reuse_shot before source image exists returns 409.
    res = api.post("/api/shot-books/book/shots/s2/image-jobs/video", json={"request_id": str(uuid4())})
    assert res.status_code == 409
    assert "s1" in res.json()["error"]

    # 3. Partial batch containing only reuse_shot fails when source has no archived image yet.
    res = api.post("/api/shot-books/book/media-batches", json={"request_id": str(uuid4()), "shot_ids": ["s2"]})
    assert res.status_code == 422
    assert "复用镜头 s2 依赖 s1" in res.json()["error"]

    # 4. Full batch including s1 (generate_image) and s2 (reuse_shot, empty image_prompt) succeeds.
    res = api.post("/api/shot-books/book/media-batches", json={"request_id": str(uuid4())})
    assert res.status_code == 202, res.text
    batch_id = res.json()["data"]["id"]
    detail = api.get(f"/api/shot-books/book/media-batches/{batch_id}").json()["data"]
    assert [item["shot_id"] for item in detail["items"]] == ["s1", "s2"]
    assert detail["items"][1]["reuse_shot_id"] == "s1"
    assert detail["items"][1]["image"]["status"] == "queued"

    # Run image phase: only s1 should be dispatched for image generation.
    dispatched = []
    uploaded_sources = []

    def fake_dispatch(session, job):
        dispatched.append((job.shot_id, job.media_kind))
        if job.media_kind == "video":
            workflow = json.loads(job.workflow_json)
            queue._upload_video_source(session, None, job, workflow)
            uploaded_sources.append((job.shot_id, workflow["1"]["inputs"]["image"]))
        job.status = "downloading"
        job.started_at = queue.time.time()
        session.commit()

    def fake_download(session, job):
        if job.media_kind == "image":
            png_bytes = b"fake-png-bytes"
            out_path = queue.image_path(job, "01.png")
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(png_bytes)
            job.images_json = json.dumps([{"filename": "01.png", "sha256": hashlib.sha256(png_bytes).hexdigest(),
                                           "width": 1280, "height": 720}])
        else:
            job.images_json = json.dumps([{"filename": "01.mp4", "width": 1280, "height": 720, "duration_ms": 1000}])
        job.status = "succeeded"

    monkeypatch.setattr(queue, "_dispatch", fake_dispatch)
    monkeypatch.setattr(queue, "_download", fake_download)
    monkeypatch.setattr(comfyui, "upload_reference", lambda http, filename, data: filename)

    from unittest.mock import Mock
    release = Mock()
    monkeypatch.setattr(queue.cloud_gpu, "_release_legacy", release)
    with Session(engine) as session:
        assert queue.process_next(session) is True  # starts batch and dispatches s1 image
        release.assert_not_called()
        assert queue.process_archive(session) is True  # archives s1 image
        assert queue.process_next(session) is False  # advances batch to videos
        release.assert_not_called()
        assert queue.process_next(session) is True  # dispatches s1 video

    detail = api.get(f"/api/shot-books/book/media-batches/{batch_id}").json()["data"]
    assert detail["status"] == "videos"
    assert detail["items"][0]["image"]["status"] == "succeeded"
    assert detail["items"][1]["image"]["status"] == "reused"

    # Finish s1 video and s2 video.
    with Session(engine) as session:
        assert queue.process_archive(session) is True  # archives s1 video
        assert queue.process_next(session) is True  # dispatches s2 video using s1's image
        assert queue.process_archive(session) is True  # archives s2 video
        release.assert_called_once()
        assert queue.process_next(session) is False  # advances batch to merge_pending
        release.assert_called_once()

    assert dispatched == [("s1", "image"), ("s1", "video"), ("s2", "video")]
    assert len(uploaded_sources) == 2
    assert uploaded_sources[1][0] == "s2"

    # Verify failed batch recovery also works when reuse_shot is present.
    with Session(engine) as session:
        batch = session.get(ShotMediaBatch, batch_id)
        batch.status = "failed"
        batch.error = "simulated"
        items = json.loads(batch.items_json)
        s2_video = session.get(ShotImageJob, items[1]["video_id"])
        s2_video.status = "failed"
        session.commit()
    res = api.post(f"/api/shot-books/book/media-batches/{batch_id}/resume")
    assert res.status_code == 200, res.text
    assert res.json()["data"]["status"] == "videos"

    # Mark batch succeeded so we can test single-shot video & reuse-only partial batch.
    with Session(engine) as session:
        batch = session.get(ShotMediaBatch, batch_id)
        batch.status = "succeeded"
        s2_video = session.get(ShotImageJob, json.loads(batch.items_json)[1]["video_id"])
        s2_video.status = "succeeded"
        session.commit()

    # 5. Single-shot video on reuse_shot succeeds now that s1 has an archived image.
    res = api.post("/api/shot-books/book/shots/s2/image-jobs/video", json={"request_id": str(uuid4())})
    assert res.status_code == 202, res.text
    s2_single_video = res.json()["data"]
    assert s2_single_video["media_kind"] == "video"
    assert s2_single_video["source_image_job_id"] is not None

    with Session(engine) as session:
        job = session.get(ShotImageJob, s2_single_video["id"])
        job.status = "succeeded"
        session.commit()

    # 6. Partial batch containing only reuse_shot s2 now succeeds by reusing s1's archived image.
    res = api.post("/api/shot-books/book/media-batches", json={"request_id": str(uuid4()), "shot_ids": ["s2"]})
    assert res.status_code == 202, res.text
    reuse_batch_id = res.json()["data"]["id"]
    detail = api.get(f"/api/shot-books/book/media-batches/{reuse_batch_id}").json()["data"]
    assert detail["items"][0]["reuse_shot_id"] == "s1"
    assert detail["items"][0]["image"]["status"] == "reused"
    with Session(engine) as session:
        assert queue.process_next(session) is False  # starts batch and advances straight to videos
        batch = session.get(ShotMediaBatch, reuse_batch_id)
        assert batch.status == "videos"
        assert queue.process_next(session) is True  # dispatches s2 video using s1's archived image



def test_project_resolution_can_change_and_reset(setup):
    api, engine = setup
    url = "/api/shot-books/book"
    with Session(engine) as session:
        original = session.get(ShotBook, "book")
        assert original.video_resolution == "1280x720"
        session.add(ShotBook.model_validate(original.model_dump() | {"id": "other"}))
        session.commit()
    for size in ("1920x1080", "2560x1408", "", "1280x720"):
        assert api.patch(url + "/video-resolution", json={"video_resolution": size}).status_code == 200
        assert api.patch(url + "/video-resolution", json={"video_resolution": "721x480"}).status_code == 422
        assert api.get(url).json()["data"]["book"]["video_resolution"] == size
        assert api.get("/api/shot-books/other").json()["data"]["book"]["video_resolution"] == "1280x720"


def test_video_resolution_syncs_pending_jobs_and_batches(setup, monkeypatch):
    api, engine = setup
    video_wf = {
        "1": {"class_type": "LoadImage", "inputs": {"image": "placeholder.png"}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "placeholder"}},
        "3": {"class_type": "SaveVideo", "inputs": {"video": ["4", 0], "filename_prefix": "video"}},
        "4": {"class_type": "ImageToVideo", "inputs": {"image": ["1", 0], "positive": ["2", 0],
                                                      "width": ["5", 0], "height": ["6", 0]}},
        "5": {"class_type": "PrimitiveInt", "inputs": {"value": 1280}},
        "6": {"class_type": "PrimitiveInt", "inputs": {"value": 720}},
    }
    image_wf = {
        "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "placeholder"}},
        "2": {"class_type": "SaveImage", "inputs": {"images": ["3", 0]}},
        "3": {"class_type": "ImageSampler", "inputs": {"positive": ["1", 0]}},
    }
    with Session(engine) as session:
        book = session.get(ShotBook, "book")
        assert book.video_resolution == "1280x720"
        book.video_resolution = "1920x1080"
        first = session.get(BookShot, ("book", "s1"))
        first.motion_prompt = "first camera move"
        session.add(BookShot(
            book_id="book", shot_id="s2", shot_order=2, start_ms=1000, end_ms=2000, duration_ms=1000,
            visual_source="reuse_shot", reuse_shot_id="s1", visual_description="Reuse lighthouse",
            image_prompt="", motion_prompt="slow tilt down",
        ))
        spec = shot_workflows.VideoWorkflow(
            workflow=json.dumps(video_wf), input_node="1", positive_node="2",
            output_node="3", width_node="5", height_node="6",
        )
        image = shot_workflows.SavedImageWorkflow(
            workflow=json.dumps(image_wf), remote_path="image.api.json", positive_node="1", output_node="2",
        )
        session.add(ShotImageConnection(port=8189, credential_id="res-token",
                                        video_workflow_json=spec.model_dump_json(),
                                        image_workflow_json=image.model_dump_json()))
        session.commit()
    monkeypatch.setattr(queue.credential_store, "load_secret", lambda _: TOKEN)
    assert api.put("/api/shot-image-connections/default", json={"port": 8189}).status_code == 200

    res = api.post("/api/shot-books/book/media-batches", json={"request_id": str(uuid4())})
    assert res.status_code == 202, res.text
    batch_id = res.json()["data"]["id"]

    # Before changing resolution, queued batch items and embedded video jobs are 1920x1080.
    with Session(engine) as session:
        batch = session.get(ShotMediaBatch, batch_id)
        items = json.loads(batch.items_json)
        assert items[0]["video_resolution"] == "1920x1080"
        s1_img = session.get(ShotImageJob, items[0]["image_id"])
        s1_vid_wf = json.loads(json.loads(s1_img.video_json)["workflow_json"])
        assert (s1_vid_wf["5"]["inputs"]["value"], s1_vid_wf["6"]["inputs"]["value"]) == (1920, 1080)
        s2_vid_wf = json.loads(json.loads(items[1]["video_job_json"])["workflow_json"])
        assert (s2_vid_wf["5"]["inputs"]["value"], s2_vid_wf["6"]["inputs"]["value"]) == (1920, 1080)

    # Change book resolution to 1280x720 while batch is queued -> syncs items + embedded follow-up video jobs.
    assert api.patch("/api/shot-books/book/video-resolution", json={"video_resolution": "1280x720"}).status_code == 200
    with Session(engine) as session:
        batch = session.get(ShotMediaBatch, batch_id)
        items = json.loads(batch.items_json)
        assert all(item["video_resolution"] == "1280x720" for item in items)
        s1_img = session.get(ShotImageJob, items[0]["image_id"])
        s1_vid_wf = json.loads(json.loads(s1_img.video_json)["workflow_json"])
        assert (s1_vid_wf["5"]["inputs"]["value"], s1_vid_wf["6"]["inputs"]["value"]) == (1280, 720)
        s2_vid_wf = json.loads(json.loads(items[1]["video_job_json"])["workflow_json"])
        assert (s2_vid_wf["5"]["inputs"]["value"], s2_vid_wf["6"]["inputs"]["value"]) == (1280, 720)

        # Simulate transitioning to videos with s1 succeeded and s2 pending.
        batch.status = "videos"
        s1_vid = ShotImageJob.model_validate_json(s1_img.video_json)
        s1_vid.batch_id = batch.id
        s1_vid.status = "succeeded"
        s2_vid = ShotImageJob.model_validate_json(items[1]["video_job_json"])
        s2_vid.batch_id = batch.id
        s2_vid.status = "pending"
        session.add(s1_vid)
        session.add(s2_vid)
        session.commit()
        s1_vid_id, s2_vid_id = s1_vid.id, s2_vid.id

    # Change resolution to 1920x1080 mid-videos -> updates pending s2 + batch items, leaves succeeded s1 untouched.
    assert api.patch("/api/shot-books/book/video-resolution", json={"video_resolution": "1920x1080"}).status_code == 200
    with Session(engine) as session:
        batch = session.get(ShotMediaBatch, batch_id)
        assert all(item["video_resolution"] == "1920x1080" for item in json.loads(batch.items_json))
        s1_vid_wf = json.loads(session.get(ShotImageJob, s1_vid_id).workflow_json)
        s2_vid_wf = json.loads(session.get(ShotImageJob, s2_vid_id).workflow_json)
        assert (s1_vid_wf["5"]["inputs"]["value"], s1_vid_wf["6"]["inputs"]["value"]) == (1280, 720)
        assert (s2_vid_wf["5"]["inputs"]["value"], s2_vid_wf["6"]["inputs"]["value"]) == (1920, 1080)


def test_export_stream_copy_and_resume(tmp_path, monkeypatch):
    settings = ffmpeg.get_settings()
    if not all(shutil.which(path) for path in (settings.ffmpeg_path, settings.ffprobe_path)):
        pytest.skip("FFmpeg and ffprobe required")
    source = tmp_path / "中文 '镜头.mp4"
    ffmpeg.run_ffmpeg(["-f", "lavfi", "-i", "testsrc2=s=96x64:r=30", "-frames:v", "30",
                       "-c:v", "libx264", "-bf", "0", str(source)])
    items = [dict(start_ms=i*1000, end_ms=(i+1)*1000, shot_id=str(i)) for i in range(2)]
    calls = []
    def track(args, project_id, **kwargs):
        if "null" in args:
            assert args[args.index("-threads") + 1] == ("1" if items[0].get("low_cpu") else "2")
        if "libx264" in args:
            expected = ["1", "2"] if items[0].get("low_cpu") else ["2", "0"]
            assert [args[i + 1] for i, opt in enumerate(args) if opt == "-threads"] == expected
        if "-c:v" in args:
            calls.append(args[args.index("-c:v")+1])
        ffmpeg.run_ffmpeg(args, project_id=project_id, **kwargs)
    monkeypatch.setattr(delivery, "run_ffmpeg", track)
    output = tmp_path / "成片.mp4"
    def render():
        return delivery._merge_clips([source, source], output, "shot-media-merge:resume", items=items)
    assert render() == 2000
    # Older FFprobe builds cannot prove progressive scan for this fixture.
    # Exercise the native fallback, then supply only that known fixture property
    # to exercise the full copy/resume path with the same real FFmpeg.
    if calls != ["copy"]:
        assert calls == ["libx264", "libx264", "copy"]
        assert "逐行扫描" in delivery.shot_export.decisions["shot-media-merge:resume"][1]
        def progressive_rows(*args, **kwargs):
            from contextlib import closing
            with closing(ffmpeg.media_rows(*args, **kwargs)) as rows:
                for kind, row in rows:
                    if kind == "stream" and row.get("field_order") in ("unknown", None):
                        row["field_order"] = "progressive"
                    yield kind, row
        monkeypatch.setattr(delivery.shot_export, "media_rows", progressive_rows)
        delivery.shot_export.remove_cache(delivery.export_cache_dir(output), output)
        output.unlink()
        calls.clear()
        assert render() == 2000
    assert calls == ["copy"]
    assert delivery.shot_export.decisions["shot-media-merge:resume"] == ("copy", "")
    original_publish = delivery._publish
    for error in (errno.EFBIG, errno.ENOSPC, errno.EACCES, errno.EIO):
        def storage_failure(directory, suffix, *args):
            if suffix == "mp4":
                raise OSError(error, "storage failure")
            return original_publish(directory, suffix, *args)

        output.unlink(missing_ok=True)
        with monkeypatch.context() as patch:
            patch.setattr(delivery, "_publish", storage_failure)
            if error in (errno.EFBIG, errno.ENOSPC):
                assert render() == 2000
            else:
                with pytest.raises(OSError) as failure:
                    render()
                assert failure.value.errno == error
    items[0]["low_cpu"] = True
    calls.clear()
    assert render() == 2000
    assert calls == ["copy"]


    def reject_direct(directory, suffix, *args):
        if suffix == "mp4":
            raise RuntimeError("unsupported packet layout")
        return original_publish(directory, suffix, *args)

    with monkeypatch.context() as patch:
        patch.setattr(delivery, "_publish", reject_direct)
        items[0]["low_cpu"] = True
        calls.clear()
        output.unlink()
        assert render() == 2000
        assert calls == ["libx264", "libx264", "copy"]
    # Enough space for actual MOVs, far less than twice the source size.
    from types import SimpleNamespace
    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=(2 << 30) + 500_000))
    with source.open("ab") as stream:
        stream.write((1_000_000).to_bytes(4, "big") + b"free" + bytes(999_992))
    calls.clear()
    items[0]["low_cpu"] = True
    assert render() == 2000
    assert calls == ["libx264", "libx264", "copy"]
    items[0]["video_resolution"] = "320x180"
    items[0]["low_cpu"] = True
    calls.clear()
    def interrupted(args, project_id, **kwargs):
        if calls:
            raise delivery.process_runner.TaskCancelledError()
        track(args, project_id, **kwargs)
    monkeypatch.setattr(delivery, "run_ffmpeg", interrupted)
    with pytest.raises(delivery.process_runner.TaskCancelledError):
        render()
    assert ffmpeg.probe_media(output)["width"] == 96
    monkeypatch.setattr(delivery, "run_ffmpeg", track)
    calls.clear()
    assert render() == 2000
    assert calls == ["libx264", "copy"]
    calls.clear()
    assert render() == 2000 and not calls  # published before database commit
    output.unlink()
    (delivery.export_cache_dir(output) / "000000.mov").write_bytes(b"broken")
    calls.clear()
    assert render() == 2000
    assert calls == ["libx264", "copy"]

    items[0]["low_cpu"] = False
    calls.clear()
    assert render() == 2000
    assert calls == ["libx264", "libx264", "copy"]


def test_export_cache_polling(tmp_path, monkeypatch):
    export = delivery.shot_export
    clip = tmp_path / "000000.mov"
    clip.write_bytes(b"123")
    from types import SimpleNamespace
    clock = SimpleNamespace(monotonic=lambda: 1)
    monkeypatch.setattr(export, "time", clock)
    scans = []
    original = export.cache_files
    def observe(path):
        scans.append(path)
        return original(path)
    monkeypatch.setattr(export, "cache_files", observe)
    assert export.cache_info(tmp_path)[0] == export.cache_info(tmp_path)[0] == 3
    assert scans == [tmp_path]
    clip.write_bytes(b"12345")
    clock.monotonic = lambda: 32
    assert export.cache_info(tmp_path)[0] == 5
    clip.unlink()
    clock.monotonic = lambda: 63
    assert export.cache_info(tmp_path)[0] == 0


def test_export_dynamic_forecast(tmp_path, monkeypatch):
    from types import SimpleNamespace
    export = delivery.shot_export
    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=(2 << 30) + 1000))
    export.update_forecast(tmp_path, "forecast", 400, 100, 400, 100)
    assert "forecast" in export.warnings
    export.update_forecast(tmp_path, "forecast", 450, 50, 450, 150)
    assert "forecast" not in export.warnings
    export.update_forecast(tmp_path, "forecast", 400, 3600, 1 << 30, 1800)
    assert export.warnings.pop("forecast")


def test_export_space_guard(tmp_path, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=3 << 30))
    delivery.shot_export.check_space(tmp_path, 1 << 30)
    with pytest.raises(ValueError, match="空间不足"):
        delivery.shot_export.check_space(tmp_path, 2 << 30)


def test_export_corrupt_slice_and_rotation(tmp_path):
    settings = ffmpeg.get_settings()
    if not all(shutil.which(path) for path in (settings.ffmpeg_path, settings.ffprobe_path)):
        pytest.skip("FFmpeg and ffprobe required")
    source = tmp_path / "shot.mp4"
    rotated = tmp_path / "rotated.mp4"
    output = tmp_path / "result.mp4"
    output.write_bytes(b"previous")
    project = "shot-media-merge:strict"
    export = delivery.shot_export
    ffmpeg.run_ffmpeg(["-f", "lavfi", "-i", "testsrc2=s=96x64:r=30", "-frames:v", "30",
                       "-c:v", "libx264", "-bf", "0", str(source)])
    try:
        ffmpeg.run_ffmpeg(["-display_rotation", "90", "-i", str(source), "-c", "copy", str(rotated)])
    except RuntimeError:
        ffmpeg.run_ffmpeg(["-y", "-i", str(source), "-c", "copy", "-metadata:s:v:0", "rotate=90", str(rotated)])
    reasons = []
    if not export.signature(source, 30, 96, 64, project, reasons=reasons):
        assert "逐行扫描" in reasons[0]
    reasons.clear()
    assert not export.signature(rotated, 30, 96, 64, project, reasons=reasons)
    assert "旋转" in reasons[0]
    packet = list(ffmpeg.media_rows(source, "packet=pos,size", project))[10][1]
    with source.open("r+b") as f:
        f.seek(int(packet["pos"]) + 5)
        f.write(bytes(int(packet["size"]) - 5))
    with pytest.raises(ValueError, match="shot-11"):
        delivery._merge_clips([source], output, project,
                              items=[dict(start_ms=0, end_ms=1000, shot_id="shot-11")])
    assert output.read_bytes() == b"previous"
    assert not (delivery.export_cache_dir(output) / "published.json").exists()


def test_export_cleanup_and_hash_cancel(tmp_path, monkeypatch):
    output = tmp_path / "film[1].mp4"
    cache = delivery.export_cache_dir(output)
    staging = cache / "tmpabcdefgh"
    staging.mkdir(parents=True)
    stale = [staging / "000000.mp4", cache / ".000001.deadbeef.partial.mov",
             tmp_path / ".film[1].deadbeef.partial.mp4"]
    retained = [cache / "000001.mov", tmp_path / ".other.deadbeef.partial.mp4", staging / "user.txt"]
    for path in stale + retained:
        path.touch()
    delivery.shot_export.clear_interrupted(cache, output, "test")
    assert all(p.exists() for p in retained)
    assert not any(p.exists() for p in stale)
    output.write_bytes(bytes(3 << 20))
    checks = []

    def cancel(project):
        checks.append(project)
        if len(checks) == 2:
            raise delivery.process_runner.TaskCancelledError()

    monkeypatch.setattr(delivery.process_runner, "check_cancelled", cancel)
    with pytest.raises(delivery.process_runner.TaskCancelledError):
        delivery.shot_export.file_hash(output, "test")


def test_export_cancel_before_replace(tmp_path):
    runner = delivery.process_runner
    project = delivery.merge_process_id("cancel-before-replace")
    output = tmp_path / "film.mp4"
    output.write_bytes(b"old")
    runner.begin(project, "shot_media_merge")
    ready = Event()
    errors = []

    def publish():
        try:
            with delivery.atomic_output_path(output, publish_guard=runner.publication_guard(project)) as part:
                part.write_bytes(b"new")
                ready.set()
        except runner.TaskCancelledError:
            errors.append("cancelled")

    try:
        with runner.publication_lock(project):
            worker = Thread(target=publish)
            worker.start()
            assert ready.wait(5)
            runner.cancel(project)
        worker.join(5)
        assert not worker.is_alive() and errors == ["cancelled"]
        assert output.read_bytes() == b"old"
        assert list(tmp_path.iterdir()) == [output]
    finally:
        runner.finish(project)


def test_export_partial_size_and_cleanup(tmp_path):
    export = delivery.shot_export
    output = tmp_path / "film.mp4"
    cache = delivery.export_cache_dir(output)
    part = tmp_path / ".film.deadbeef.partial.mp4"
    part.write_bytes(b"123")
    assert export.cache_info(cache, output)[0] == 3
    staging = cache / "tmpabcdefgh"
    staging.mkdir(parents=True)
    source = tmp_path / "original.mp4"
    source.write_bytes(b"original")
    (staging / "000001.mp4").hardlink_to(source)
    part.unlink()
    assert export.cache_info(cache, output) == (0, True)
    part.write_bytes(b"123")
    (cache / ".000001.deadbeef.partial.mov").write_bytes(b"1234")
    (cache / ".000001.json.deadbeef.tmp").write_bytes(b"12")
    (staging / ".clips.ffconcat.deadbeef.tmp").write_bytes(b"1")
    notes = cache / ".notes.deadbeef.tmp"
    notes.write_bytes(b"keep")
    assert export.cache_info(cache, output)[0] == 10
    export.remove_cache(cache, output)
    assert not part.exists() and not staging.exists()
    assert export.cache_info(cache, output)[0] == 0
    assert source.read_bytes() == b"original" and notes.read_bytes() == b"keep"


def test_export_build_digest_reuse(tmp_path, monkeypatch):
    export = delivery.shot_export
    tool = tmp_path / "ffmpeg"
    tool.write_bytes(b"first")
    calls = []
    original = export.file_hash

    def track(path, project):
        calls.append(project)
        return original(path, project)

    monkeypatch.setattr(export, "file_hash", track)
    first = export.build_digest(tool, "a")
    assert first == export.build_digest(tool, "b")
    tool.write_bytes(b"second")
    assert first != export.build_digest(tool, "c")
    assert calls == ["a", "c"]


def test_export_probe_stall_and_cancel(tmp_path, monkeypatch):
    import sys
    import subprocess
    runner = delivery.process_runner
    spawn = subprocess.Popen
    for cancel in (False, True):
        project = f"probe-stall-{cancel}"
        started = Event()
        errors = []
        processes = []

        def stalled(command, **kwargs):
            if "-show_entries" not in command:
                return spawn(command, **kwargs)
            proc = spawn([sys.executable, "-c", "import time; time.sleep(30)"], **kwargs)
            processes.append(proc)
            started.set()
            return proc

        def read():
            try:
                list(ffmpeg.media_rows(tmp_path, "packet=pts", project, idle_timeout=5 if cancel else 0.1))
            except Exception as exc:
                errors.append(exc)

        monkeypatch.setattr(subprocess, "Popen", stalled)
        runner.begin(project, "shot_media_merge")
        try:
            worker = Thread(target=read)
            worker.start()
            assert started.wait(3)
            if cancel:
                runner.cancel(project)
            worker.join(15)
            assert not worker.is_alive() and processes[0].poll() is not None
            assert isinstance(errors[0], runner.TaskCancelledError if cancel else TimeoutError)
        finally:
            runner.finish(project)


def test_export_discard_only_obsolete(tmp_path):
    export = delivery.shot_export
    clip = tmp_path / "000000.mov"
    receipt = clip.with_suffix(".json")
    clip.write_bytes(b"old")
    receipt.write_text("{}")
    export.discard_obsolete(clip, "a" * 64)
    assert clip.exists()
    receipt.write_text(json.dumps({"key": "a" * 64}))
    export.discard_obsolete(clip, "a" * 64)
    assert clip.exists()
    export.discard_obsolete(clip, "b" * 64)
    assert not clip.exists() and not receipt.exists()


def test_export_windows_volume_limits(tmp_path, monkeypatch):
    import ctypes
    import sys
    from types import SimpleNamespace

    class Volume:
        filesystem = "FAT32"

        def GetVolumePathNameW(self, path, volume, size):
            volume.value = path
            return True

        def GetVolumeInformationW(self, path, label, size, serial, length, flags, name, capacity):
            name.value = self.filesystem
            return True

    kernel = Volume()
    export = delivery.shot_export
    with monkeypatch.context() as patch:
        patch.setattr(sys, "platform", "win32")
        patch.setattr(ctypes, "windll", SimpleNamespace(kernel32=kernel), raising=False)
        export.check_file_limit(tmp_path, (1 << 32) - 1)
        with pytest.raises(export.ExportLimitError):
            export.check_file_limit(tmp_path, 1 << 32)
        for kernel.filesystem in ("exFAT", "NTFS"):
            export.check_file_limit(tmp_path, 1 << 32)


@pytest.mark.parametrize("rate", [24, 30])
def test_export_changed_source_never_commits_wrong_video(tmp_path, monkeypatch, rate):
    settings = ffmpeg.get_settings()
    if not all(shutil.which(path) for path in (settings.ffmpeg_path, settings.ffprobe_path)):
        pytest.skip("FFmpeg and ffprobe required")
    source = tmp_path / "source.mp4"
    replacement = tmp_path / "replacement.mp4"
    output = tmp_path / "film.mp4"
    output.write_bytes(b"old")
    for path, color in ((source, "red"), (replacement, "blue")):
        ffmpeg.run_ffmpeg(["-f", "lavfi", "-i", f"color={color}:s=96x64:r={rate}:d=1",
                           "-c:v", "libx264", "-bf", "0", str(path)])
    original = source.read_bytes()
    can_copy = delivery.shot_export.signature(source, 30, 96, 64, "swap") is not None
    calls = []

    def swap(args, **kwargs):
        calls.append(args[args.index("-c:v") + 1] if "-c:v" in args else "decode")
        if len(calls) == 1:
            source.write_bytes(replacement.read_bytes())
        ffmpeg.run_ffmpeg(args, **kwargs)

    items = [dict(shot_id="a", start_ms=0, end_ms=1000)]
    with monkeypatch.context() as patch:
        patch.setattr(delivery, "run_ffmpeg", swap)
        with pytest.raises(delivery.shot_export.InputChanged):
            delivery._merge_clips([source], output, "swap", items=items)
    assert calls == (["copy", "decode"] if can_copy else ["libx264"])
    assert output.read_bytes() == b"old"
    assert not list(delivery.export_cache_dir(output).glob("*.json"))
    source.write_bytes(original)
    assert delivery._merge_clips([source], output, "swap", items=items) == 1000


def test_export_staging_cleanup_failure_preserves_success(tmp_path, monkeypatch, caplog):
    settings = ffmpeg.get_settings()
    if not all(shutil.which(path) for path in (settings.ffmpeg_path, settings.ffprobe_path)):
        pytest.skip("FFmpeg and ffprobe required")
    source = tmp_path / "source.mp4"
    output = tmp_path / "film.mp4"
    ffmpeg.run_ffmpeg(["-f", "lavfi", "-i", "color=red:s=96x64:r=30:d=1",
                       "-c:v", "libx264", "-bf", "0", str(source)])

    def locked(_self):
        raise PermissionError("locked staging")

    monkeypatch.setattr(delivery.shot_export.TemporaryDirectory, "cleanup", locked)
    assert delivery._merge_clips([source], output, "locked",
                                 items=[dict(shot_id="a", start_ms=0, end_ms=1000)]) == 1000
    assert "Unable to remove export staging files" in caplog.text
    assert ffmpeg.probe_media(output)["frame_count"] == 30
    assert (delivery.export_cache_dir(output) / "published.json").is_file()


def test_export_progress_stall_terminates_child(tmp_path):
    import subprocess
    import sys

    command = "import time\nwhile True:\n print('frame=1', flush=True)\n time.sleep(.02)"
    with subprocess.Popen([sys.executable, "-c", command], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True) as child:
        with pytest.raises(ffmpeg.ExportStalled):
            ffmpeg._wait_for_export(child, tmp_path, None, idle_timeout=0.2)
        assert child.poll() is not None


def test_export_rejects_redirected_cache_and_staging(tmp_path, monkeypatch):
    export = delivery.shot_export
    output = tmp_path / "film.mp4"
    cache = delivery.export_cache_dir(output)
    staging = cache / "tmpabcdefgh"
    staging.mkdir(parents=True)
    files = [cache / "000001.mov", staging / "000001.mp4"]
    for path in files:
        path.write_bytes(b"keep")
    monkeypatch.setattr(Path, "is_junction", lambda path: path in (cache, staging), raising=False)
    with pytest.raises(ValueError, match="重定向"):
        export.remove_cache(cache, output)
    assert export.cache_info(cache, output) == (0, False)
    assert all(path.exists() for path in files)
    monkeypatch.setattr(Path, "is_junction", lambda path: path == staging)
    export.remove_cache(cache, output)
    assert not files[0].exists() and files[1].read_bytes() == b"keep"


def test_export_bulk_cleanup_scans_archive_once(tmp_path, monkeypatch):
    index = delivery.shot_export.PartialIndex()
    scans = []
    original = Path.iterdir

    def observe(path):
        if path == tmp_path:
            scans.append(path)
        return original(path)

    monkeypatch.setattr(Path, "iterdir", observe)
    for stem in ("a", "b", "unrelated"):
        (tmp_path / f".{stem}.deadbeef.partial.mp4").touch()
    for stem in ("a", "b"):
        output = tmp_path / f"{stem}.mp4"
        cache = delivery.export_cache_dir(output)
        cache.mkdir()
        (cache / "000001.mov").touch()
        delivery.cleanup_export(output, stem, index)
        assert not cache.exists() and not (tmp_path / f".{stem}.deadbeef.partial.mp4").exists()
    assert scans == [tmp_path]
    assert (tmp_path / ".unrelated.deadbeef.partial.mp4").exists()


@pytest.mark.parametrize("reuse", [False, True])
def test_export_substituted_clip_does_not_publish(tmp_path, monkeypatch, reuse):
    settings = ffmpeg.get_settings()
    if not all(shutil.which(path) for path in (settings.ffmpeg_path, settings.ffprobe_path)):
        pytest.skip("FFmpeg and ffprobe required")
    source = tmp_path / "red.mp4"
    replacement = tmp_path / "blue.mov"
    output = tmp_path / "result.mp4"
    cache = delivery.export_cache_dir(output)
    for path, color, rate in ((source, "red", 24), (replacement, "blue", 30)):
        ffmpeg.run_ffmpeg(["-f", "lavfi", "-i", f"color={color}:s=96x64:r={rate}:d=1",
                           "-c:v", "libx264", "-bf", "0", "-video_track_timescale", "90000", str(path)])

    def render():
        return delivery._merge_clips([source], output, "clip-swap", items=[
            dict(shot_id="a", start_ms=0, end_ms=1000),
        ])

    if reuse:
        assert render() == 1000
        (cache / "published.json").unlink()
    output.write_bytes(b"previous")
    with monkeypatch.context() as patch:
        if reuse:
            original_publish = delivery._publish

            def swap_before(*args):
                replacement.replace(cache / "000000.mov")
                return original_publish(*args)

            patch.setattr(delivery, "_publish", swap_before)
            patch.setattr(delivery, "run_ffmpeg", lambda *a, **kw: pytest.fail("must stop before mux"))
        else:
            def swap_during(args, **kwargs):
                if "concat" in args:
                    replacement.replace(cache / "000000.mov")
                ffmpeg.run_ffmpeg(args, **kwargs)

            patch.setattr(delivery, "run_ffmpeg", swap_during)
        with pytest.raises(delivery.shot_export.InputChanged):
            render()
    assert output.read_bytes() == b"previous"
    assert not (cache / "published.json").exists()
    assert render() == 1000


@pytest.mark.parametrize("archive", ["Example__book", ""])
def test_export_output_link_cannot_redirect_cleanup(setup, tmp_path, archive):
    api, engine = setup
    a, b = [ShotMediaBatch(id=name, book_id="book", workspace=str(tmp_path), port=8189,
                           created_at=1, status="merge_failed", archive_name=archive) for name in ("a", "b")]
    output = delivery.batch_video_path(a)
    target = delivery.batch_video_path(b)
    output.parent.mkdir(parents=True, exist_ok=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"previous")
    try:
        output.symlink_to(target)
    except OSError:
        pytest.skip("File symlinks not available")
    cache = delivery.export_cache_dir(target)
    cache.mkdir()
    other = cache / "000000.mov"
    other.write_bytes(b"keep")
    with Session(engine) as session:
        session.add(a)
        session.commit()
    url = "/api/shot-books/book/media-batches/a"
    assert api.get(url).json()["data"]["cache_bytes"] is None
    assert api.get(url + "/video").status_code == 404
    assert api.delete(url + "/export-cache").status_code == 409
    assert api.delete("/api/shot-books/book").json()["data"]["pending_cleanup"] == 1
    assert api.post("/api/shot-books/export-cache/abandoned/retry").json()["data"] == 1
    output.unlink()
    assert api.post("/api/shot-books/export-cache/abandoned/retry").json()["data"] == 0
    assert other.read_bytes() == b"keep"
    assert target.read_bytes() == b"previous"


def test_export_abandoned_cleanup_survives_failed_deletion(setup, tmp_path, monkeypatch):
    api, engine = setup
    batch = ShotMediaBatch(id="deleted", book_id="book", workspace=str(tmp_path), port=8189,
                           created_at=1, status="succeeded", archive_name="Example__book")
    output = delivery.batch_video_path(batch)
    cache = delivery.export_cache_dir(output)
    cache.mkdir(parents=True)
    output.write_bytes(b"previous")
    (cache / "000000.mov").touch()
    (cache / "notes").touch()
    with Session(engine) as session:
        session.add(batch)
        session.commit()

    def locked(*args):
        raise PermissionError("busy")

    with monkeypatch.context() as patch:
        patch.setattr(delivery.shot_export, "remove_cache", locked)
        assert api.delete("/api/shot-books/book").json()["data"]["pending_cleanup"] == 1
        assert api.get("/api/shot-books/export-cache/abandoned").json()["data"] == 1
        assert api.post("/api/shot-books/export-cache/abandoned/retry").json()["data"] == 1
    assert api.post("/api/shot-books/export-cache/abandoned/retry").json()["data"] == 0
    assert api.get("/api/shot-books/export-cache/abandoned").json()["data"] == 0
    assert not (cache / "000000.mov").exists()
    assert (cache / "notes").exists()
    assert output.read_bytes() == b"previous"


def _klein_graph(seed, refs=0):
    from app.integrations import flux_pair

    graph = {str(i): {"class_type": name, "inputs": {}} for i, name in flux_pair.BASE.items()}
    graph["1"]["inputs"]["unet_name"] = "flux3-image-klein-int8-convrot.safetensors"
    graph["2"]["inputs"]["type"] = "flux3"
    for k in ("4", "5"):
        graph[k]["inputs"] = {"text": f"prompt-{seed}-{k}", "clip": ["2", 0]}
    graph["6"]["inputs"] = dict(width=1280, height=720, batch_size=1)
    graph["7"]["inputs"] = dict(model=["1", 0], positive=["4", 0], negative=["5", 0], latent_image=["6", 0],
                               steps=8, cfg=1, sampler_name="euler", scheduler="simple", seed=seed, denoise=1)
    graph["8"]["inputs"] = dict(samples=["7", 0], vae=["3", 0])
    graph["9"]["inputs"] = dict(images=["8", 0], filename_prefix=f"shot-{seed}")
    shot_workflows._prepare_flux_klein(graph, refs, vary_seed=False)
    return graph


def test_flux_pair_reference_isolation():
    from app.integrations import flux_pair

    a, b = _klein_graph(1, 2), _klein_graph(2, 2)
    graph = flux_pair.combine(a, b)
    assert graph["117"]["inputs"]["images.image1"] == ["132", 0]
    assert graph["17"]["inputs"]["images.image1"] == ["32", 0]
    assert graph["7"]["inputs"]["positive_b"] == ["117", 0]
    assert graph["7"]["inputs"]["negative_b"] == ["117", 1]
    assert graph["109"]["inputs"]["images"] == ["108", 0]
    assert b == _klein_graph(2, 2)
    for incompatible in (_klein_graph(3), _klein_graph(3, 1)):
        with pytest.raises(ValueError):
            flux_pair.combine(a, incompatible)
    b["7"]["inputs"]["cfg"] = 2
    assert flux_pair.signature(b) is None


@pytest.mark.parametrize("mode", ["normal", "unknown", "oom", "no_node", "paused"])
def test_flux_pair_dispatch_and_recovery(setup, monkeypatch, tmp_path, mode):
    _, engine = setup
    with Session(engine) as session:
        session.add(ShotImageConnection(port=8189, credential_id="test"))
        session.add(ShotMediaBatch(id="pair", book_id="book", port=8189, workspace=str(tmp_path), created_at=1,
                                   items_json=json.dumps([dict(image_id=i, shot_id=i) for i in ("a", "b")])))
        for seed, key in enumerate(("a", "b"), 2):
            session.add(BookShot(book_id="book", shot_id=key, shot_order=seed, start_ms=0, end_ms=1000,
                                 duration_ms=1000, visual_source="generate_image", visual_description=key))
            session.add(ShotImageJob(id=key, shot_id=key, book_id="book", port=8189, request_id=key,
                                     batch_id="pair", workspace=str(tmp_path), output_node="9", created_at=key,
                                     workflow_json=json.dumps(_klein_graph(seed)), workflow_sha256="test"))
        session.commit()
    posts = []

    def remote(request):
        path = request.url.path
        if path == "/system_stats":
            return httpx.Response(200, json={"devices": []})
        if path.startswith("/object_info/"):
            if mode == "paused":
                with Session(engine) as session:
                    session.get(ShotMediaBatch, "pair").paused = True
                    session.commit()
            return httpx.Response(200, json={} if mode == "no_node" else {"TubeAiFolwFluxPairV1": {}})
        if path == "/prompt":
            posts.append(json.loads(request.content))
            if mode == "unknown":
                raise httpx.ReadTimeout("timeout")
            return httpx.Response(200, json={"prompt_id": "shared"})
        if path == "/queue" and not posts:
            return httpx.Response(200, json={"queue_pending": [], "queue_running": []})
        if path == "/queue":
            return httpx.Response(200, json={"queue_running": [[0, "shared", {}, {"client_id": posts[0]["client_id"]}]],
                                             "queue_pending": []})
        assert path == "/history/shared"
        status = {"completed": True}
        if mode == "oom":
            status = {"messages": [["execution_error", {"exception_type": "OutOfMemoryError"}]]}
        return httpx.Response(200, json={"shared": {"status": status, "outputs": {
            node: {"images": [dict(filename=node + ".png", subfolder="", type="output")]} for node in ("9", "109")
        }}})

    mock_http(monkeypatch, remote, custom_queue=True)
    monkeypatch.setattr(queue.credential_store, "load_secret", lambda _: TOKEN)
    with Session(engine) as session:
        assert queue.process_next(session)
    with Session(engine) as session:
        jobs = [session.get(ShotImageJob, k) for k in ("a", "b")]
        if mode == "paused":
            assert not posts and all(j.status == "pending" for j in jobs)
            return
        if mode == "no_node":
            assert posts[0]["prompt"]["7"]["class_type"] == "KSampler"
            assert jobs[1].status == "pending"
            return
        inputs = posts[0]["prompt"]["7"]["inputs"]
        assert (inputs["seed_a"], inputs["seed_b"]) == (2, 3)
        assert jobs[0].remote_client_id == jobs[1].remote_client_id == posts[0]["client_id"]
        if mode == "unknown":
            for j in jobs:
                assert j.status == "submission_unknown"
                j.next_check = 0
            session.commit()
            queue._recover_submission(session, jobs[0])
            session.commit()
            assert jobs[1].status == "remote"
        for j in jobs:
            assert j.prompt_id == "shared"
            queue._poll(session, j)
            session.commit()
        assert len(posts) == 1
        if mode == "oom":
            assert all(j.status == "pending" and j.archive_attempt == 1 and not j.remote_client_id for j in jobs)
        else:
            assert [json.loads(j.outputs_json)[0]["filename"] for j in jobs] == ["9.png", "109.png"]
