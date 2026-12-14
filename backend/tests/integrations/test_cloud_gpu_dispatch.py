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
