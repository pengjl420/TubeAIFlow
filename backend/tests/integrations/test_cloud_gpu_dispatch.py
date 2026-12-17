import json
import time
from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from sqlmodel import Session, SQLModel, create_engine

from app.api import cloud_gpu as api
from app.models.cloud_gpu import CloudGPUInstance, GPUDispatch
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
        session.get(CloudTTSTest, "tts").status = "succeeded"
        session.commit()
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
        if request.url.path == "/tubeaifolw/narration/resident":
            return httpx.Response(404)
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
        session.get(CloudTTSTest, "tts").status = "succeeded"
        session.commit()
        assert not cloud_gpu.prepare_dispatch(session, 8189, "visual", "batch")
        assert not freed
        row = session.get(CloudGPUInstance, 8189)
        assert row.owner == "" and row.retry_at > time.time()
        session.get(GPUDispatch, 1).retry_at = row.retry_at = 0
        session.commit()
        state["external"] = False
        assert not cloud_gpu.prepare_dispatch(session, 8189, "visual", "batch")
        assert freed == ["visual", "narration"]
        session.get(GPUDispatch, 1).retry_at = row.retry_at = 0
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
        assert cloud_gpu.phase_allowed(session, "image")
        voice.cloud_config_json = '{"port":8189}'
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


def test_next_book_waits_until_active_video_batch_finishes_or_pauses(database, tmp_path):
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
        assert session.get(ShotMediaBatch, "batch").status == "videos"
        assert cloud_gpu.phase_allowed(session, "video")
        assert not cloud_gpu.phase_allowed(session, "image")
        current = session.get(ShotImageJob, "shot")
        current.status, current.prompt_id = "remote", "accepted"
        session.commit()
    with Session(database) as session:
        session.get(ShotMediaBatch, "batch").paused = True
        shot_image_queue._start_queued_batches(session)
        # Do not start the next batch while an accepted remote job is still in flight.
        assert session.get(ShotMediaBatch, "next").status == "queued"
        assert not cloud_gpu.phase_allowed(session, "image")
        current = session.get(ShotImageJob, "shot")
        assert current.prompt_id == "accepted"
        current.status = "downloading"
        shot_image_queue._start_queued_batches(session)
        assert session.get(ShotMediaBatch, "next").status == "images"
        assert cloud_gpu.phase_allowed(session, "image")
        assert not cloud_gpu.phase_allowed(session, "video")
        session.get(ShotMediaBatch, "next").paused = True
        assert cloud_gpu.phase_allowed(session, "video")


def test_cancelled_local_voice_does_not_hold_cloud_phase(database):
    from app.infrastructure import process_runner

    with Session(database) as session:
        session.get(CloudTTSTest, "tts").status = "succeeded"
        session.commit()
        process_runner.begin("local-voice", "tts")
        try:
            process_runner.cancel("local-voice")
            assert cloud_gpu.phase_allowed(session, "image")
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


def test_pending_single_video_holds_queued_batches_until_done(database):
    from app.services import shot_image_queue as queue

    with Session(database) as session:
        batch = session.get(ShotMediaBatch, "batch")
        batch.status = "queued"
        job = session.get(ShotImageJob, "shot")
        job.status, job.asset_id, job.shot_id = "queued", None, "s"
        session.flush()
        single = ShotImageJob(**{**job.model_dump(), "id": "single", "request_id": "solo",
                                 "batch_id": None, "status": "pending", "media_kind": "video"})
        session.add(single)
        session.add(ShotMediaBatch(id="other", book_id="other", port=8189, workspace=".",
                                   created_at=2, status="queued"))
        queue._start_queued_batches(session)
        assert batch.status == job.status == "queued"
        assert session.get(ShotMediaBatch, "other").status == "queued"
        single.status = "downloading"
        queue._start_queued_batches(session)
        assert batch.status == "queued"
        assert session.get(ShotMediaBatch, "other").status == "images"


def test_download_wait_single_does_not_block_video_without_active_batch(database):
    with Session(database) as session:
        session.get(CloudTTSTest, "tts").status = "succeeded"
        session.get(ShotMediaBatch, "batch").paused = True
        job = session.get(ShotImageJob, "shot")
        job.batch_id, job.status = None, "waiting_download"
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


def test_dispatch_across_books_preserves_video_order_and_reuses_models(database, monkeypatch):
    from unittest.mock import Mock

    from app.services import shot_image_queue as queue

    with Session(database) as session:
        session.get(CloudTTSTest, "tts").status = "succeeded"
        session.get(CloudGPUInstance, 8189).owner = "visual"
        first = session.get(ShotMediaBatch, "batch")
        template = session.get(ShotImageJob, "shot")
        for index, name in enumerate(("a", "b"), 1):
            parent = first if index == 1 else ShotMediaBatch(
                id="second", book_id="other", port=8189, workspace=".", created_at=2, status="queued",
            )
            parent.queue_sequence = index
            image = template if index == 1 else ShotImageJob(**{**template.model_dump(), "id": name, "request_id": name})
            image.asset_id, image.shot_id = None, name
            image.book_id, image.batch_id = parent.book_id, parent.id
            image.status = "succeeded" if index == 1 else "queued"
            video = image.model_copy(update={
                "id": "v" + name, "media_kind": "video", "request_id": "v" + name,
                "status": "pending", "video_json": "{}",
            })
            image.video_json = video.model_dump_json()
            parent.items_json = json.dumps([{"shot_id": name, "image_id": image.id, "video_id": video.id}])
            session.add(parent)
            session.add(image)
        session.commit()

    handoff = Mock()
    submitted = []

    def dispatch(session, job):
        assert cloud_gpu.can_submit_locked(session, job.port, "visual", job.batch_id)
        submitted.append(job.id)
        job.status = "succeeded"
        session.commit()

    monkeypatch.setattr(cloud_gpu, "_handoff", handoff)
    monkeypatch.setattr(queue, "_dispatch", dispatch)
    for expected in ([], ["va"], ["va"], ["va", "b"], ["va", "b"], ["va", "b", "vb"]):
        with Session(database) as session:
            queue.process_next(session)
            assert submitted == expected
            if not expected:
                handoff.assert_not_called()
                assert session.get(ShotMediaBatch, "batch").status == "videos"
                assert session.get(ShotMediaBatch, "second").status == "queued"
    assert handoff.call_count == 3
    with Session(database) as session:
        queue._advance_batches(session)
        assert handoff.call_count == 3
        for parent_id in ("batch", "second"):
            assert session.get(ShotMediaBatch, parent_id).status == "merge_pending"


def test_same_kind_single_job_runs_before_active_batch_without_switching_models(database, monkeypatch):
    from app.services import shot_image_queue as queue

    with Session(database) as session:
        session.get(CloudTTSTest, "tts").status = "succeeded"
        batch = session.get(ShotMediaBatch, "batch")
        template = session.get(ShotImageJob, "shot")
        template.asset_id, template.shot_id = None, "s1"
        batch.items_json = json.dumps([{"shot_id": "s1", "image_id": template.id, "video_id": "v1"}])
        # Add both an image single (same kind as active images batch) and a video single (different kind).
        session.add(ShotImageJob(**{**template.model_dump(), "id": "solo-img", "request_id": "si",
                                    "batch_id": None, "book_id": "solo1", "shot_id": "x1", "media_kind": "image"}))
        session.add(ShotImageJob(**{**template.model_dump(), "id": "solo-vid", "request_id": "sv",
                                    "batch_id": None, "book_id": "solo2", "shot_id": "x2", "media_kind": "video"}))
        session.commit()

    submitted = []

    def dispatch(session, job):
        assert cloud_gpu.can_submit_locked(session, job.port, "visual", job.batch_id, phase=job.media_kind)
        submitted.append(job.id)
        job.status = "succeeded"
        session.commit()

    monkeypatch.setattr(cloud_gpu, "_handoff", lambda *_: None)
    monkeypatch.setattr(cloud_gpu, "_check_narration_peer", lambda *_: None)
    monkeypatch.setattr(queue, "_dispatch", dispatch)
    # In images phase: same-kind single image runs before batch image; single video waits.
    with Session(database) as session:
        assert queue.process_next(session)
        assert submitted == ["solo-img"]
    with Session(database) as session:
        assert queue.process_next(session)
        assert submitted == ["solo-img", "shot"]
    # Switch batch to videos phase with a batch video job: same-kind single video runs before batch video,
    # while a new single image must wait and not switch models back.
    with Session(database) as session:
        template = session.get(ShotImageJob, "shot")
        session.get(ShotMediaBatch, "batch").status = "videos"
        session.add(ShotImageJob(**{**template.model_dump(), "id": "v1", "request_id": "v1",
                                    "batch_id": "batch", "media_kind": "video", "status": "pending"}))
        session.add(ShotImageJob(**{**template.model_dump(), "id": "solo-img-2", "request_id": "si2",
                                    "batch_id": None, "book_id": "solo3", "shot_id": "x3",
                                    "media_kind": "image", "status": "pending"}))
        session.commit()
    with Session(database) as session:
        assert queue.process_next(session)
        assert submitted == ["solo-img", "shot", "solo-vid"]
    with Session(database) as session:
        assert queue.process_next(session)
        assert submitted == ["solo-img", "shot", "solo-vid", "v1"]
    # Once the batch enters merge_pending, the waiting single image runs.
    with Session(database) as session:
        assert queue.process_next(session)
        assert submitted == ["solo-img", "shot", "solo-vid", "v1", "solo-img-2"]


def test_two_threads_consume_only_one_direct_permit(database):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    barrier = Barrier(2)
    with Session(database) as session:
        session.get(CloudTTSTest, "tts").status = "succeeded"
        session.commit()
        assert cloud_gpu.prepare_dispatch(session, 9999, "visual", phase="image")

    def submit():
        with Session(database) as session:
            assert cloud_gpu.prepare_dispatch(session, 9999, "visual", phase="image")
            barrier.wait(timeout=5)
            cloud_gpu.lock_database(session)
            accepted = cloud_gpu.can_submit_locked(session, 9999, "visual", phase="image")
            if accepted:
                job = session.get(ShotImageJob, "shot")
                job.port, job.batch_id, job.status = 9999, None, "submitting"
            session.commit()
            return accepted

    with ThreadPoolExecutor(2) as pool:
        results = [pool.submit(submit) for _ in range(2)]
        assert sorted(f.result(timeout=10) for f in results) == [False, True]
    with Session(database) as session:
        session.get(ShotImageJob, "shot").status = "submission_unknown"
        session.commit()
    with Session(database) as restarted:
        assert not cloud_gpu.prepare_dispatch(restarted, 8189, "narration")
        assert not cloud_gpu.prepare_dispatch(restarted, 9999, "visual")


def test_higher_priority_arrives_while_releasing_video(database, monkeypatch):
    def enqueue_voice(_, instance):
        with Session(database) as other:
            assert not cloud_gpu.prepare_dispatch(other, 9999, "narration")
            other.get(CloudTTSTest, "tts").status = "queued"
            other.commit()

    monkeypatch.setattr(cloud_gpu, "_handoff", enqueue_voice)
    with Session(database) as session:
        session.get(CloudTTSTest, "tts").status = "succeeded"
        session.get(CloudGPUInstance, 8189).owner = "visual"
        session.add(GPUDispatch(phase="video", port=8189))
        session.commit()
        assert not cloud_gpu.prepare_dispatch(session, 8189, "visual", phase="image")
        assert not session.get(GPUDispatch, 1).phase
        assert not session.get(CloudGPUInstance, 8189).owner


def test_expired_handoff_cannot_publish_after_takeover(database, monkeypatch):
    def replace_claim(_, instance):
        with Session(database) as other:
            gate = other.get(GPUDispatch, 1)
            gate.claim = "new-owner"
            gate.generation += 1
            other.commit()

    monkeypatch.setattr(cloud_gpu, "_handoff", replace_claim)
    with Session(database) as session:
        session.add(GPUDispatch(claim="expired", expires=1, phase="image", port=8189))
        session.commit()
        assert not cloud_gpu.prepare_dispatch(session, 8189, "narration")
        gate = session.get(GPUDispatch, 1)
        assert gate.claim == "new-owner" and gate.phase == "image"


def test_dispatch_migration_preserves_unknown_and_rolls_back(tmp_path, monkeypatch):
    from sqlalchemy import inspect

    from app import database as db

    engine = create_engine(f"sqlite:///{tmp_path / 'v74.db'}")
    monkeypatch.setattr(db, "engine", engine)
    db._apply_migrations(target_version=74)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE IF EXISTS gpu_dispatch")
    with Session(engine) as session:
        session.add(ShotImageConnection(port=8189, credential_id="test"))
        session.add(CloudTTSTest(id="unknown", request_id="original", connection_port=8189,
                                 local_port=18191, voice_id="v", voice_name="v", reference_extension=".wav",
                                 engine="IndexTTS", language="zh-CN", text="test", status="submission_unknown",
                                 workspace=str(tmp_path), created_at=1, updated_at=1))
        session.commit()

    def reject(_):
        raise RuntimeError("reject migration")

    with monkeypatch.context() as patch:
        patch.setattr(db, "_validate_database", reject)
        with pytest.raises(RuntimeError, match="reject migration"):
            db._apply_migrations()
    assert not inspect(engine).has_table("gpu_dispatch")
    with engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT MAX(version) FROM schema_migrations").scalar() == 74
    db._apply_migrations()
    with Session(engine) as session:
        assert session.get(CloudTTSTest, "unknown").request_id == "original"
        assert not cloud_gpu.prepare_dispatch(session, 8189, "visual")


def test_managed_image_video_switch_rejects_stale_preparation(database, monkeypatch):
    switches = []
    monkeypatch.setattr(cloud_gpu, "_handoff", lambda _, row: switches.append(row.owner))
    with Session(database) as old, Session(database) as new:
        old.get(CloudTTSTest, "tts").status = "succeeded"
        old.get(ShotMediaBatch, "batch").status = "succeeded"
        old.get(ShotImageJob, "shot").status = "succeeded"
        old.commit()
        assert cloud_gpu.prepare_dispatch(old, 8189, "visual", phase="image")
        assert cloud_gpu.prepare_dispatch(new, 8189, "visual", phase="video")
        assert cloud_gpu.prepare_dispatch(new, 8189, "visual", phase="image")
        assert switches == ["", "visual", "visual"]
        cloud_gpu.lock_database(old)
        assert not cloud_gpu.can_submit_locked(old, 8189, "visual", phase="image")
        old.rollback()
        cloud_gpu.lock_database(new)
        assert cloud_gpu.can_submit_locked(new, 8189, "visual", phase="image")


def test_direct_endpoints_share_admission_and_keep_original_forward(database, monkeypatch):
    releases = []
    monkeypatch.setattr(cloud_gpu, "_release_legacy", lambda _, port, forward: releases.append((port, forward)))
    with Session(database) as session:
        session.get(CloudTTSTest, "tts").status = "succeeded"
        session.commit()
        assert cloud_gpu.prepare_dispatch(session, 9001, "narration", forward=18192)
        assert cloud_gpu.prepare_dispatch(session, 9002, "visual", phase="image")
        assert releases == [(9001, 18192)]
        cloud_gpu.lock_database(session)
        assert not cloud_gpu.can_submit_locked(session, 9001, "narration", forward=18192)


@pytest.mark.parametrize("state", ["Stopped", "Stopping", "Running"])
def test_switch_requires_confirmed_shutdown(database, monkeypatch, state):
    monkeypatch.setattr(compute_service, "get_instance", lambda *_: SimpleNamespace(state=state))
    monkeypatch.setattr(cloud_gpu, "_handoff", lambda *_: pytest.fail("old endpoint is offline"))
    with Session(database) as session:
        session.add(ComputeConnection(id="platform", name="p", credential_id="ref"))
        session.get(CloudGPUInstance, 8189).power_state = "stopping"
        session.add(GPUDispatch(port=8189, phase="image"))
        session.commit()
        assert cloud_gpu.prepare_dispatch(session, 9999, "narration") == (state == "Stopped")
        assert session.get(GPUDispatch, 1).port == (9999 if state == "Stopped" else 8189)


@pytest.mark.parametrize("production", [True, False])
def test_preparing_voice_has_priority_but_backoff_yields(database, production):
    from app.models.cloud_voice_batch import CloudVoiceBatch
    from app.models.voice_generation import VoiceGenerationTask
    from app.services.cloud_gpu_monitor import snapshot

    with Session(database) as session:
        task = session.get(CloudTTSTest, "tts")
        if production:
            task.status = "succeeded"
            session.add(VoiceGenerationTask(id="v", voice_profile_id="v", voice_profile_name="v",
                        text="test", output_filename="v.wav", queue_sequence=1, cloud_config_json='{"port":8189}'))
            task = CloudVoiceBatch(id="b", task_id="v", port=8189, kind="tts", items_json="[]")
            session.add(task)
        task.next_check = time.time() + 120
        task.preparing = True
        session.commit()
        with Session(database) as competing:
            assert not cloud_gpu.phase_allowed(competing, "image")
            assert snapshot(competing)["items"][0]["state"] == "uploading"
        task.preparing = False
        session.commit()
        assert cloud_gpu.phase_allowed(session, "image")
        assert snapshot(session)["target"] == "image"


@pytest.mark.parametrize("block", ["waiting_download", "capacity", "reference", "retry"])
def test_blocked_images_keep_batch_phase_without_switching_to_video(database, block):
    from app.services.cloud_gpu_monitor import snapshot

    with Session(database) as session:
        session.get(CloudTTSTest, "tts").status = "succeeded"
        job = session.get(ShotImageJob, "shot")
        job.asset_id, job.shot_id = None, "shot"
        parent = session.get(ShotMediaBatch, "batch")
        parent.items_json = json.dumps([{"image_id": "first"}, {"image_id": "shot"}])
        for i in range(3 if block == "capacity" else 1):
            key = "first" if not i else str(i)
            session.add(ShotImageJob(**{**job.model_dump(), "id": key, "request_id": key,
                "shot_id": None if block == "reference" else key,
                "status": {"retry": "pending", "waiting_download": "waiting_download"}.get(block, "downloading"),
                "asset_id": "ref" if block == "reference" else None, "next_check": time.time() + 100}))
        session.commit()
        assert not cloud_gpu.phase_allowed(session, "video")
        assert snapshot(session)["target"] is None
        parent.paused = True
        session.commit()
        assert cloud_gpu.phase_allowed(session, "video")


@pytest.mark.parametrize("role", ["visual", "narration"])
def test_managed_reuse_checks_other_queue(database, monkeypatch, role):
    from app.services import shot_image_queue
    from app.services.narration import cloud_tts

    def client(busy):
        return httpx.Client(base_url="http://mock", transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json={"queue_running": [1] if busy else [], "queue_pending": []})))

    peer = cloud_tts if role == "visual" else shot_image_queue
    monkeypatch.setattr(peer, "open_connection", lambda *_: client(True))
    with Session(database) as session, client(False) as target, pytest.raises(cloud_gpu.InstanceBusy):
        cloud_gpu.verify_submission_queue(session, 8189, role, target)


def test_preparing_migration_rollback(tmp_path, monkeypatch):
    from sqlalchemy import inspect

    from app import database as db

    engine = create_engine(f"sqlite:///{tmp_path / 'v75.db'}")
    monkeypatch.setattr(db, "engine", engine)
    db._apply_migrations(target_version=75)
    tables = ("cloud_tts_tests", "cloud_voice_batches")
    with engine.begin() as conn:
        for table in tables:
            conn.exec_driver_sql(f"ALTER TABLE {table} DROP COLUMN preparing")
    with monkeypatch.context() as patch:
        def reject(_):
            raise RuntimeError("rollback")

        patch.setattr(db, "_validate_database", reject)
        with pytest.raises(RuntimeError, match="rollback"):
            db._apply_migrations()
    for table in tables:
        assert "preparing" not in {c["name"] for c in inspect(engine).get_columns(table)}
    db._apply_migrations()
    for table in tables:
        assert "preparing" in {c["name"] for c in inspect(engine).get_columns(table)}


def test_stopped_port_backlog_does_not_hold_other_port(database):
    with Session(database) as session:
        session.get(CloudGPUInstance, 8189).power_state = "stopping"
        session.commit()
        assert cloud_gpu.phase_allowed(session, "video")


def test_reused_permit_fails_closed_on_narration_loss(database, monkeypatch):
    monkeypatch.setattr(cloud_gpu, "_handoff", lambda *_: None)

    def offline(*args):
        raise httpx.ReadError("offline")

    monkeypatch.setattr(cloud_gpu, "_check_narration_peer", offline)
    with Session(database) as session:
        assert cloud_gpu.prepare_dispatch(session, 8189, "narration")
        assert not cloud_gpu.prepare_dispatch(session, 8189, "narration")
        assert session.get(GPUDispatch, 1).error
        assert not cloud_gpu.can_submit_locked(session, 8189, "narration")


@pytest.mark.parametrize("mode", ["offline", "busy", "auth", "cleanup", "healthy"])
def test_narration_recovery_guards(database, monkeypatch, mode):
    calls = []
    stats = {"devices": [{"type": "cuda"}]}

    def request(req):
        if req.url.host == "voice" and mode != "healthy":
            if mode == "auth":
                return httpx.Response(401)
            raise httpx.ReadError("offline")
        if req.url.path == "/queue":
            return httpx.Response(200, json={"queue_running": [1] if mode == "busy" else [], "queue_pending": []})
        if req.url.path.endswith("/gpu"):
            return httpx.Response(200, json={"gpu_uuid": "GPU-test", "vram_used_mib": 0})
        return httpx.Response(200, json=stats)

    def start(*args, manual):
        calls.append((args, manual))
        return "starting"

    monkeypatch.setattr(cloud_gpu.ssh_tunnel.tunnels, "start_narration", start)
    with Session(database) as session, (
        httpx.Client(base_url="http://visual", transport=httpx.MockTransport(request))
    ) as visual, httpx.Client(base_url="http://voice", transport=httpx.MockTransport(request)) as voice:
        row = session.get(CloudGPUInstance, 8189)
        http = {"visual": visual, "narration": voice}
        if mode == "healthy":
            cloud_gpu.ensure_narration(http, row)
        else:
            with pytest.raises((cloud_gpu.InstanceBusy, cloud_gpu.comfyui.ComfyError, httpx.ReadError)):
                cloud_gpu.ensure_narration(http, row, recover=mode != "cleanup")
        assert calls == ([((18191, "GPU-test", 8191), False)] if mode == "offline" else [])


def test_manual_narration_releases_lease(database, monkeypatch):
    @contextmanager
    def services(session, row):
        with Session(database) as other:
            with pytest.raises(HTTPException) as exc:
                api.ensure_service(8189, other)
            assert exc.value.status_code == 409
        yield {}

    def recovering(http, instance, *, manual):
        assert manual
        raise cloud_gpu.InstanceBusy("starting")

    monkeypatch.setattr(cloud_gpu, "services", services)
    monkeypatch.setattr(cloud_gpu, "ensure_narration", recovering)
    with Session(database) as session:
        assert api.ensure_service(8189, session)["data"]["message"] == "starting"
        assert not session.get(CloudGPUInstance, 8189).transition


def test_start_command_rejects_invalid_binding():
    from app.integrations.narration_start import command

    gpu = "GPU-12345678-1234-1234-1234-123456789abc"
    assert command(gpu, 8191, False).endswith("8191 auto")
    with pytest.raises(ValueError):
        command(gpu + ";exit", 8191, False)
    with pytest.raises(ValueError):
        command(gpu, 0, False)


def test_managed_start_reuses_password_transport_and_filters_output(monkeypatch):
    from io import BytesIO
    from app.integrations.ssh_tunnel import Target, TunnelManager

    gpu = "GPU-12345678-1234-1234-1234-123456789abc"
    manager = TunnelManager()
    sent = []
    outputs = iter([b"starting\n", b"private remote diagnostics\n"])

    @contextmanager
    def channel(timeout):
        yield SimpleNamespace(settimeout=lambda _: None, exec_command=sent.append,
                              makefile=lambda _: BytesIO(next(outputs)))

    transport = SimpleNamespace(open_session=channel)
    manager._password_tunnels[18191] = (Target("host", "user", 22, 8191), SimpleNamespace(transport=transport))
    assert "正在启动" in manager.start_narration(18191, gpu, 8191)
    assert "private" not in manager.start_narration(18191, gpu, 8191, manual=True)
    assert sent[0].endswith("8191 auto") and sent[1].endswith("8191 manual")


def test_managed_start_preserves_openssh_host_verification(monkeypatch):
    from app.integrations import ssh_tunnel

    manager = ssh_tunnel.TunnelManager()
    args = ["ssh", "-N", "-T", "-o", "StrictHostKeyChecking=yes", "-L", "forward", "host"]
    proc = SimpleNamespace(args=args, poll=lambda: None)
    manager._processes[18191] = (ssh_tunnel.Target("host", "user", 22, 8191), proc)

    def run(argv, **kwargs):
        assert argv[:-1] == ["ssh", "-T", "-o", "StrictHostKeyChecking=yes", "host"]
        assert kwargs["timeout"] == 15
        return SimpleNamespace(stdout=b"limited\n")

    monkeypatch.setattr(ssh_tunnel.subprocess, "run", run)
    assert "15 分钟" in manager.start_narration(18191, "GPU-12345678-1234-1234-1234-123456789abc", 8191)
    assert "-N" in args
