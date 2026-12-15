import time
from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from sqlmodel import Session, SQLModel, create_engine

from app.api import cloud_gpu as api
from app.models.cloud_gpu import CloudGPUInstance
from app.models.cloud_tts import CloudTTSTest
from app.models.compute import ComputeConnection
from app.models.shot_image import ShotImageConnection, ShotImageJob, ShotMediaBatch
from app.services import cloud_gpu, compute_service


@pytest.fixture
def database(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'gpu.db'}")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(CloudGPUInstance(visual_port=8189, compute_connection_id="platform", instance_id="instance",
                                     gpu_uuid="GPU-test", narration_local_port=18191))
        session.add(ShotMediaBatch(id="batch", book_id="book", port=8189, workspace=str(tmp_path), created_at=1))
        session.add(CloudTTSTest(id="tts", request_id="tts", connection_port=8189, local_port=18191, voice_id="voice",
                                 voice_name="Voice", reference_extension=".wav", engine="IndexTTS", language="zh-CN",
                                 text="Hello", workspace=str(tmp_path), created_at=1, updated_at=1))
        session.add(ShotImageJob(id="shot", book_id="book", asset_id="asset", batch_id="batch", port=8189,
                                request_id="shot", workflow_json="{}", workflow_sha256="hash", output_node="1",
                                workspace=str(tmp_path)))
        session.commit()
    return engine


@pytest.mark.parametrize(("paused", "status", "prompt", "editing", "allowed"), [
    (True, "pending", "", False, True),
    (True, "waiting_references", "", False, True),
    (True, "pending", "old-prompt", False, False),
    (True, "downloading", "prompt", False, False),
    (True, "submission_unknown", "", False, False),
    (False, "pending", "", False, False),
    (True, "pending", "", True, False),
])
def test_first_binding_preserves_paused_visual_backlog(database, monkeypatch, paused, status, prompt, editing, allowed):
    monkeypatch.setattr(compute_service, "get_instance", lambda *_: SimpleNamespace(gpu_count=1))
    with Session(database) as session:
        session.add(ComputeConnection(id="platform", name="Platform", credential_id="mock"))
        session.add(ShotImageConnection(port=8189, credential_id="mock", ssh_host="example.net", ssh_user="root"))
        session.delete(session.get(CloudTTSTest, "tts"))
        if not editing:
            session.delete(session.get(CloudGPUInstance, 8189))
        batch = session.get(ShotMediaBatch, "batch")
        batch.status, batch.paused = "videos", paused
        job = session.get(ShotImageJob, "shot")
        job.status, job.prompt_id = status, prompt
        session.commit()

        payload = api.InstanceConfig(compute_connection_id="platform", instance_id="instance",
                                     gpu_uuid="GPU-11111111-1111-1111-1111-111111111111")
        if allowed:
            result = api.save_instance(8189, payload, session)["data"]
            assert result["gpu_uuid"] == payload.gpu_uuid and result["owner"] == ""
            assert batch.paused and batch.status == "videos" and job.status == status
        else:
            with pytest.raises(HTTPException) as exc:
                api.save_instance(8189, payload, session)
            assert exc.value.status_code == 409
            session.rollback()


def test_handoff_waits_for_stage_and_uncertain_prompt_but_allows_archiving(database, monkeypatch):
    switches = []

    def handoff(_, instance):
        switches.append(instance.owner)
        if not instance.owner:
            with Session(database) as competing:
                assert not cloud_gpu.prepare_dispatch(competing, 8189, "narration")

    monkeypatch.setattr(cloud_gpu, "_handoff", handoff)
    with Session(database) as session:
        assert cloud_gpu.prepare_dispatch(session, 8189, "visual", "batch")
        cloud_gpu.lock_database(session)
        assert cloud_gpu.can_submit_locked(session, 8189, "visual", "batch")
        session.get(ShotImageJob, "shot").status = "submission_unknown"
        session.commit()
    with Session(database) as session:
        session.get(ShotMediaBatch, "batch").status = "videos"
        session.commit()
        assert not cloud_gpu.prepare_dispatch(session, 8189, "narration")
        session.get(ShotImageJob, "shot").status = "downloading"
        session.commit()
        assert cloud_gpu.prepare_dispatch(session, 8189, "narration")
        assert switches == ["", "visual"]
        cloud_gpu.lock_database(session)
        assert cloud_gpu.can_submit_locked(session, 8189, "narration")
        session.get(CloudTTSTest, "tts").status = "submitting"
        session.commit()
        assert not cloud_gpu.prepare_dispatch(session, 8189, "visual", "batch")
        with pytest.raises(cloud_gpu.InstanceBusy):
            cloud_gpu.reserve_shutdown(session, "instance")


def test_external_queue_and_physical_memory_are_checked_before_handoff(database, monkeypatch):
    state = {"external": True, "used": 3000}
    freed = []

    def handler(request):
        route = request.url.path
        if route == "/system_stats":
            return httpx.Response(200, json={"devices": [{"type": "cuda"}]})
        if route == "/queue":
            return httpx.Response(200, json={"queue_pending": [1] if state["external"] else [], "queue_running": []})
        if route == "/tubeaifolw/narration/gpu":
            return httpx.Response(200, json={"gpu_uuid": "GPU-test", "vram_used_mib": state["used"]})
        assert route == "/free"
        freed.append(request.url.host)
        return httpx.Response(200)

    @contextmanager
    def services(_session, _row):
        with httpx.Client(base_url="http://visual", transport=httpx.MockTransport(handler)) as visual, \
                httpx.Client(base_url="http://narration", transport=httpx.MockTransport(handler)) as narration:
            yield {"visual": visual, "narration": narration}

    monkeypatch.setattr(cloud_gpu, "services", services)
    monkeypatch.setattr(cloud_gpu.time, "sleep", lambda _: None)
    with Session(database) as session:
        assert not cloud_gpu.prepare_dispatch(session, 8189, "visual", "batch")
        assert not freed
        row = session.get(CloudGPUInstance, 8189)
        assert row.owner == "" and row.retry_at > time.time()
        row.retry_at = 0
        session.commit()
        state["external"] = False
        assert not cloud_gpu.prepare_dispatch(session, 8189, "visual", "batch")
        assert freed == ["visual", "narration"]
        row.retry_at = 0
        session.commit()
        state["used"] = 950
        assert cloud_gpu.prepare_dispatch(session, 8189, "visual", "batch")
        assert cloud_gpu.reserve_shutdown(session, "instance") == 8189
        assert not cloud_gpu.prepare_dispatch(session, 8189, "visual", "batch")


@pytest.mark.parametrize("status", cloud_gpu.VISUAL_REMOTE)
@pytest.mark.parametrize("kind,other", [("image", "video"), ("video", "image")])
def test_submitted_visual_survives_parent_pause_and_blocks_other_phases(database, status, kind, other):
    with Session(database) as session:
        session.get(CloudTTSTest, "tts").status = "succeeded"
        session.get(ShotMediaBatch, "batch").paused = True
        job = session.get(ShotImageJob, "shot")
        job.media_kind, job.status = kind, status
        session.commit()
    with Session(database) as session:
        cloud_gpu.lock_database(session)
        assert cloud_gpu.phase_allowed(session, kind)
        assert not cloud_gpu.phase_allowed(session, other)
        assert not cloud_gpu.phase_allowed(session, "narration")


def test_global_priority_and_unknown_voice_across_ports(database):
    from app.models.cloud_voice_batch import CloudVoiceBatch
    from app.models.voice_generation import VoiceGenerationTask

    with Session(database) as session:
        assert not cloud_gpu.phase_allowed(session, "image")  # queued cloud test
        session.get(CloudTTSTest, "tts").status = "succeeded"
        voice = VoiceGenerationTask(id="voice", voice_profile_id="v", voice_profile_name="v",
                                    text="hello", output_filename="v.wav", queue_sequence=1)
        session.add(voice)
        session.commit()
        assert not cloud_gpu.phase_allowed(session, "image")
        assert not cloud_gpu.phase_allowed(session, "video")
        voice.status = "paused"
        remote = CloudVoiceBatch(id="remote", task_id=voice.id, port=9999, kind="tts",
                                 items_json="[]", status="submission_unknown")
        session.add(remote)
        session.commit()
        assert not cloud_gpu.phase_allowed(session, "image")
        remote.status = "done"
        session.commit()
        assert cloud_gpu.phase_allowed(session, "image")
        assert not cloud_gpu.phase_allowed(session, "video")
        session.get(ShotMediaBatch, "batch").paused = True
        session.commit()
        assert cloud_gpu.phase_allowed(session, "video")


def test_next_book_waits_until_video_finishes(database, tmp_path):
    from app.services import shot_image_queue

    with Session(database) as session:
        session.get(CloudTTSTest, "tts").status = "succeeded"
        session.get(ShotMediaBatch, "batch").status = "videos"
        session.get(ShotImageJob, "shot").media_kind = "video"
        session.add(ShotMediaBatch(id="next", book_id="other", port=8189, workspace=str(tmp_path),
                                   created_at=2, status="queued"))
        session.add(ShotImageJob(id="next-shot", book_id="other", shot_id="s", batch_id="next", port=8189,
                                 request_id="new", workflow_json="{}", workflow_sha256="", output_node="9",
                                 workspace=str(tmp_path), status="queued"))
        session.commit()
        cloud_gpu.lock_database(session)
        shot_image_queue._start_queued_batches(session)
        assert session.get(ShotMediaBatch, "next").status == "queued"
        assert cloud_gpu.phase_allowed(session, "video")
        assert not cloud_gpu.phase_allowed(session, "image")
        # Recover a database left by the former overlapping scheduler.
        session.get(ShotMediaBatch, "next").status = "images"
        incoming = session.get(ShotImageJob, "next-shot")
        incoming.status, incoming.prompt_id = "remote", "accepted"
        shot_image_queue._start_queued_batches(session)
        assert session.get(ShotMediaBatch, "next").status == "queued"
        assert not cloud_gpu.phase_allowed(session, "video")
        assert incoming.prompt_id == "accepted"
        incoming.status = "succeeded"
        session.get(ShotImageJob, "shot").status = "succeeded"
        session.get(ShotMediaBatch, "batch").status = "merge_pending"
        shot_image_queue._start_queued_batches(session)
        assert session.get(ShotMediaBatch, "next").status == "images"


def test_cancelled_local_voice_holds_phase_until_worker_exit(database):
    from app.infrastructure import process_runner

    with Session(database) as session:
        session.get(CloudTTSTest, "tts").status = "succeeded"
        session.commit()
        process_runner.begin("local-voice", "tts")
        try:
            process_runner.cancel("local-voice")
            assert not cloud_gpu.phase_allowed(session, "image")
        finally:
            process_runner.finish("local-voice")
        assert cloud_gpu.phase_allowed(session, "image")


def test_phase_index_upgrade_is_atomic(tmp_path, monkeypatch):
    from app import database as db
    from app.models.shot_book import ShotBook

    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    monkeypatch.setattr(db, "engine", engine)
    db._apply_migrations(target_version=71)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX ix_shot_media_batch_active_port")
        connection.exec_driver_sql("""
            CREATE UNIQUE INDEX ix_shot_media_batch_active_port ON shot_media_batches (port)
            WHERE status IN ('images','videos') AND paused = 0
        """)
    with Session(engine) as session:
        session.add(ShotImageConnection(port=8189, credential_id="test"))
        for book in ("book", "other"):
            session.add(ShotBook(id=book, workbook_name="shots.xlsx", project_title=book, schema_version="1",
                                 source_kind="srt", source_name=book, source_sha256=book, aspect_ratio="16:9",
                                 style_prompt="", style_negative_prompt=""))
        session.add(ShotMediaBatch(id="old", book_id="book", port=8189, workspace=str(tmp_path),
                                   created_at=1, status="videos"))
        session.commit()

    def fail_validation(_):
        raise RuntimeError("test rollback")

    with monkeypatch.context() as patch:
        patch.setattr(db, "_validate_database", fail_validation)
        with pytest.raises(RuntimeError, match="test rollback"):
            db._apply_migrations()
    with engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT MAX(version) FROM schema_migrations").scalar() == 71
        assert "videos" in connection.exec_driver_sql(
            "SELECT sql FROM sqlite_master WHERE name='ix_shot_media_batch_active_port'"
        ).scalar()
    db._apply_migrations()
    with Session(engine) as session:
        assert session.get(ShotMediaBatch, "old").status == "videos"
        session.add(ShotMediaBatch(id="new", book_id="other", port=8189, workspace=str(tmp_path),
                                   created_at=2, status="images"))
        session.commit()
    engine.dispose()


def test_single_video_blocks_next_batch(database):
    from app.services import shot_image_queue as queue

    with Session(database) as session:
        batch = session.get(ShotMediaBatch, "batch")
        batch.status = "queued"
        job = session.get(ShotImageJob, "shot")
        job.status, job.asset_id, job.shot_id = "queued", None, "s"
        session.flush()
        session.add(ShotImageJob(**{**job.model_dump(), "id": "single", "request_id": "solo",
                                   "batch_id": None, "status": "pending", "media_kind": "video"}))
        session.add(ShotMediaBatch(id="other", book_id="other", port=8189, workspace=".",
                                   created_at=2, status="queued"))
        queue._start_queued_batches(session)
        assert batch.status == job.status == "queued"
        assert session.get(ShotMediaBatch, "other").status == "queued"


@pytest.mark.parametrize("batch_id", [None, "batch"])
def test_download_wait_does_not_block_video(database, batch_id):
    with Session(database) as session:
        session.get(CloudTTSTest, "tts").status = "succeeded"
        job = session.get(ShotImageJob, "shot")
        job.batch_id, job.status = batch_id, "waiting_download"
        assert cloud_gpu.phase_allowed(session, "video")


def test_missing_test_prompt_requires_queue_and_history_checks(database, monkeypatch):
    from app.services.narration import cloud_tts

    def remote(request):
        if request.url.path == "/queue":
            return httpx.Response(200, json={"queue_running": [], "queue_pending": []})
        assert request.url.path == "/history/lost"
        return httpx.Response(200, json={})

    monkeypatch.setattr(cloud_tts, "open_connection", lambda *_: httpx.Client(
        base_url="http://test", transport=httpx.MockTransport(remote)))
    with Session(database) as session:
        task = session.get(CloudTTSTest, "tts")
        task.status, task.prompt_id = "remote", "lost"
        session.commit()
        assert cloud_tts.process_next(session)
        assert task.status == "remote" and task.missing_since
        task.missing_since -= 61
        task.next_check = 0
        session.commit()
        assert cloud_tts.process_next(session)
        assert task.status == "failed"
        assert cloud_gpu.phase_allowed(session, "image")


@pytest.mark.parametrize("found", [True, False])
def test_unknown_cloud_test_reconciles_without_resubmission(database, monkeypatch, found):
    from app.api.cloud_tts import resolve_unknown
    from app.services.narration import cloud_tts

    def remote(request):
        assert request.method == "GET"
        if request.url.path == "/queue":
            rows = [[0, "original", {}, {"client_id": "tts"}]] if found else []
            return httpx.Response(200, json={"queue_running": rows, "queue_pending": []})
        return httpx.Response(200, json={})

    monkeypatch.setattr(cloud_tts, "open_connection", lambda *_: httpx.Client(
        base_url="http://test", transport=httpx.MockTransport(remote)))
    with Session(database) as session:
        task = session.get(CloudTTSTest, "tts")
        task.status = "submission_unknown"
        task.missing_since = time.time() - 61
        session.commit()
        result = resolve_unknown("tts", session)["data"]
        assert result["status"] == ("remote" if found else "failed")
        assert result["prompt_id"] == ("original" if found else "")


def test_bound_narration_uses_saved_gpu_forward(database, monkeypatch):
    import json
    from app.services.narration import cloud_voice

    with Session(database) as session:
        row = ShotImageConnection(port=8189, credential_id="fixture", ssh_host="fixture", remote_port=8188)
        session.add(row)
        session.commit()
        task = SimpleNamespace(cloud_config_json=json.dumps(dict(port=8189, comfy_target=cloud_voice._target(row))))
        cloud_voice._bind_narration(session, task)
        config = json.loads(task.cloud_config_json)
        assert "comfy_target" not in config
        monkeypatch.setattr(cloud_voice.cloud_tts, "open_connection", lambda db, port, local: (port, local))
        assert cloud_voice._open_connection(session, 8189, config) == (8189, 18191)
        session.get(CloudGPUInstance, 8189).gpu_uuid = "changed"
        with pytest.raises(cloud_voice.comfyui.ConnectionError):
            cloud_voice._open_connection(session, 8189, config)
