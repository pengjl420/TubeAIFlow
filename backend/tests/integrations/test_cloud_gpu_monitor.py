import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from app.api import cloud_gpu
from app.database import get_session
from app.models.cloud_gpu import CloudGPUInstance, GPUDispatch
from app.models.cloud_tts import CloudTTSTest
from app.models.cloud_voice_batch import CloudVoiceBatch
from app.models.shot_image import ShotImageJob, ShotMediaBatch
from app.models.voice_generation import VoiceGenerationTask
from app.services.cloud_gpu_monitor import snapshot


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'monitor.sqlite'}")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def batch(session, key, kind="image", status="pending", position=1, paused=False):
    session.add(
        ShotMediaBatch(
            id=key,
            port=8189,
            book_id=key,
            workspace="private",
            created_at=123,
            status=kind + "s",
            queue_sequence=position,
            paused=paused,
        )
    )
    session.add(
        ShotImageJob(
            id=key,
            request_id=key,
            batch_id=key,
            book_id=key,
            port=8189,
            shot_id=key,
            workflow_json="private",
            workflow_sha256="",
            output_node="9",
            media_kind=kind,
            workspace="private",
            status=status,
        )
    )


def test_local_read_only_route_and_priority(db):
    batch(db, "late", "video", position=9)
    batch(db, "early", "video", position=1)
    batch(db, "images")
    batch(db, "pause", paused=True)
    db.add(GPUDispatch(phase="video", port=8189, claim="private", expires=time.time() + 100))
    db.add(
        CloudTTSTest(
            id="test",
            request_id="private",
            connection_port=8189,
            local_port=18191,
            voice_id="v",
            voice_name="v",
            reference_extension=".wav",
            engine="Qwen3-TTS",
            language="English",
            text="private",
            workspace="private",
            created_at=1,
            updated_at=1,
        )
    )
    db.commit()
    engine = db.get_bind()
    app = FastAPI()
    app.include_router(cloud_gpu.router, prefix="/api")

    def local():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = local

    @event.listens_for(engine, "before_cursor_execute")
    def readonly(conn, cursor, statement, parameters, context, many):
        assert statement.lstrip().upper().startswith("SELECT")

    with TestClient(app) as client:
        response = client.get("/api/cloud-gpu-instances/schedule")
    assert response.status_code == 200 and "private" not in response.text
    data = response.json()["data"]
    assert data["current"] is None and data["target"] == "narration"
    assert not data["permit"] and "释放" in data["reason"]
    assert [(r["id"], r["position"], r["state"]) for r in data["items"]] == [
        ("test", 1, "ready"),
        ("early", 2, "yielded"),
        ("images", 3, "yielded"),
        ("late", 4, "yielded"),
        ("pause", None, "paused"),
    ]


@pytest.mark.parametrize("state", ["remote", "submission_unknown", "submitting", "waiting_remote"])
def test_paused_remote_continues_reconciliation(db, state):
    batch(db, "first", "video", status=state, paused=True)
    batch(db, "next")
    db.commit()
    data = snapshot(db)
    assert data["current"] == "video" and data["target"] == "image"
    assert data["items"][0]["paused"] and data["items"][0]["state"] == state
    assert ("核对" if state in ("submission_unknown", "waiting_remote") else "切组") in data[
        "reason"
    ]


def test_alignment_local_exclusion_and_backoff(db):
    for key, config in [("local", ""), ("align", '{"port":8189,"secret":"private"}')]:
        db.add(
            VoiceGenerationTask(
                id=key,
                cloud_config_json=config,
                queue_sequence=1,
                text="private",
                voice_profile_id="1",
                voice_profile_name="v",
                output_filename="a",
                status="completed" if config else "queued",
                subtitle_status="cloud_queued",
            )
        )
    db.add(
        CloudVoiceBatch(
            id="b",
            task_id="align",
            kind="alignment",
            port=8189,
            items_json="private",
            next_check=time.time() + 60,
        )
    )
    batch(db, "v", "video")
    db.add(GPUDispatch(port=8189, phase="image", pressure=True, retry_at=time.time() + 5))
    db.commit()
    data = snapshot(db)
    assert data["current"] is None and data["target"] == "video"
    assert "80%" in data["reason"] and data["retry_at"]
    assert [x["state"] for x in data["items"]] == ["ready", "retry"]
    assert data["items"][1]["kind"] == "补字幕"
    assert "private" not in json.dumps(data)


def test_power_and_archive_are_not_inference(db):
    batch(db, "v", "video", status="downloading")
    db.add(GPUDispatch(port=8189, phase="image"))
    db.commit()
    assert snapshot(db)["permit"] == "image"
    assert snapshot(db)["current"] is None and snapshot(db)["target"] is None
    db.add(
        CloudGPUInstance(
            visual_port=8189,
            compute_connection_id="c",
            instance_id="i",
            gpu_uuid="g",
            narration_local_port=18191,
            power_state="stopping",
        )
    )
    db.commit()
    data = snapshot(db)
    assert not data["permit"]
    assert "启停" in data["reason"] and data["items"][0]["state"] == "downloading"


def test_pair_is_one_batch_and_local_only_work_is_excluded(db):
    batch(db, "pair", status="remote")
    db.add(
        ShotImageJob(
            id="second",
            request_id="second",
            batch_id="pair",
            book_id="pair",
            port=8189,
            shot_id="second",
            status="remote",
            prompt_id="shared",
            workflow_json="{}",
            workflow_sha256="",
            output_node="1",
            workspace=".",
        )
    )
    db.commit()
    assert len(snapshot(db)["items"]) == 1
    db.get(ShotMediaBatch, "pair").status = "merging"
    for key in ("pair", "second"):
        db.get(ShotImageJob, key).status = "succeeded"
    db.commit()
    assert not snapshot(db)["items"]


def test_queued_same_project_and_reference_dependency(db):
    batch(db, "images", status="waiting_references")
    db.add(
        ShotMediaBatch(
            id="next",
            port=8189,
            book_id="images",
            workspace=".",
            created_at=456,
            status="queued",
            queue_sequence=2,
        )
    )
    db.commit()
    data = snapshot(db)
    assert data["target"] is None
    assert {row["state"] for row in data["items"]} == {"same_book", "waiting_references"}


def test_pending_successor_keeps_current_image_group_ahead_of_video(db):
    batch(db, "images", status="remote")
    batch(db, "videos", kind="video")
    db.add(
        ShotImageJob(
            id="later",
            request_id="later",
            batch_id="images",
            book_id="images",
            port=8189,
            shot_id="later",
            status="pending",
            workflow_json="{}",
            workflow_sha256="",
            output_node="9",
            workspace=".",
        )
    )
    db.commit()
    data = snapshot(db)
    assert data["target"] == data["current"] == "image"
    assert [row["state"] for row in data["items"]] == ["remote", "yielded"]
    db.get(ShotMediaBatch, "images").paused = True
    db.commit()
    assert snapshot(db)["target"] == "video"


def test_waiting_parent_has_no_permit_position(db):
    batch(db, "video", kind="video")
    db.add(ShotMediaBatch(id="later", book_id="later", port=8189, workspace=".",
                          created_at=456, status="queued", queue_sequence=2))
    db.commit()
    data = snapshot(db)
    assert data["target"] == "video"
    assert [(item["state"], item["position"]) for item in data["items"]] == [
        ("ready", 1), ("queued", None)
    ]


def test_active_video_batch_allows_same_kind_single_ahead_and_yields_image(db):
    batch(db, "vbatch", kind="video", position=1)
    batch(db, "ibatch", kind="image", position=2)
    db.add(ShotImageJob(id="solo-v", request_id="sv", batch_id=None, book_id="b1", port=8189,
                        shot_id="sv", workflow_json="{}", workflow_sha256="", output_node="9",
                        media_kind="video", workspace=".", status="pending"))
    db.add(ShotImageJob(id="solo-i", request_id="si", batch_id=None, book_id="b2", port=8189,
                        shot_id="si", workflow_json="{}", workflow_sha256="", output_node="9",
                        media_kind="image", workspace=".", status="pending"))
    db.commit()
    data = snapshot(db)
    assert data["target"] == "video"
    assert [(r["id"], r["position"], r["state"]) for r in data["items"]] == [
        ("solo-v", 1, "ready"),
        ("vbatch", 2, "ready"),
        ("ibatch", 3, "yielded"),
        ("solo-i", 4, "yielded"),
    ]
