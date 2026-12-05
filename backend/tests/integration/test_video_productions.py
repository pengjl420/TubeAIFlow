import io
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException, UploadFile
from sqlmodel import Session, create_engine

from app import database
from app.api import shot_books, shot_media_batches, video_plans, video_productions as productions
from app.models.narration import VoiceProfile
from app.models.shot_book import BookShot, ShotBook
from app.models.shot_image import ShotImageConnection, ShotImageJob, ShotMediaBatch
from app.models.voice_generation import VoiceGenerationTask
from app.shared.time import utc_now_iso


def test_lifecycle(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + (tmp_path / "production.db").as_posix())
    monkeypatch.setattr(database, "engine", engine)
    database._apply_migrations(target_version=60)
    database._apply_migrations()
    ref = tmp_path / "reference.wav"
    ref.touch()

    with Session(engine) as session:
        session.add(VoiceProfile(id="test-voice", name="Narrator", reference_audio_path=str(ref)))
        session.commit()
        payload = video_plans.VideoPlanRequest(
            title="Video", original_transcript="A test transcript.",
            voice_profile_id="test-voice", output_filename="narration.wav",
        )
        task = video_plans.create_plan_and_generate_audio(payload, session)["data"]
        assert video_plans.generate_plan_audio(task["plan_id"], session)["data"]["id"] == task["id"]
        plan = video_plans.save_plan(payload.model_copy(update={"title": "Do not track"}), session)["data"]
        video_plans.generate_plan_audio(plan["id"], session, video_plans.ExecutionRequest(track_production=False))
        rows = productions.list_productions(session)["data"]
        assert len(rows) == 1
        assert rows[0]["voice_task_id"] == task["id"]
        assert rows[0]["stages"]["voice"]["status"] == "queued"
        record_id = rows[0]["id"]

        voice = session.get(VoiceGenerationTask, task["id"])
        voice.started_at = utc_now_iso()
        voice.finished_at = utc_now_iso()
        voice.status = "completed"
        session.commit()
        entry = productions.get_production(record_id, session)["data"]
        assert entry["status"] == "waiting"
        assert entry["active_stage"] == "excel"
        assert entry["events"][0].action == "completed"
        productions.update_progress(record_id, productions.ProgressInput(stage="excel", status="running"), session)

        voice_options = {item["id"]: item for item in shot_books.list_voice_tasks(session)["data"]}
        assert voice_options[task["id"]]["production"]["id"] == record_id
        assert voice_options[task["id"]]["production"]["book_id"] is None
        book = ShotBook(
            id="workbook-digest", workbook_name="Storyboard.xlsx", project_title="Storyboard",
            schema_version="v1", source_kind="test", source_name="", source_sha256="", aspect_ratio="16:9",
            style_prompt="", style_negative_prompt="",
        )
        shots = [
            dict(shot_id=shot_id, shot_order=index, start_ms=index * 1000, end_ms=(index + 1) * 1000,
                 duration_ms=1000, visual_source="generate_image", visual_description="Shot",
                 image_prompt="Image", motion_prompt="Video")
            for index, shot_id in enumerate(("s1", "s2"))
        ]
        monkeypatch.setattr(shot_books, "_read", lambda _: (book, {BookShot: shots}, b"workbook"))
        monkeypatch.setattr(shot_books, "get_settings", lambda: SimpleNamespace(workspace_dir=tmp_path))
        book_id = shot_books.import_book(
            UploadFile(io.BytesIO(b"workbook"), filename="s.xlsx"), session,
            voice_task_id=task["id"],
        )["data"].id
        association = shot_media_batches.get_production_link(book_id, session)["data"]
        assert association["id"] == record_id and association["book_id"] == book_id
        assert association["batch_id"] is None
        entry = productions.get_production(record_id, session)["data"]
        assert entry["book_id"] == book_id
        assert entry["stages"]["excel"]["status"] == "completed"
        assert entry["stages"]["excel"]["started_at"]
        assert entry["active_stage"] == "batch"

        connection = ShotImageConnection(port=8188, credential_id="test", video_workflow_json="{}")
        monkeypatch.setattr(shot_media_batches, "generation_connection", lambda *_: connection)
        monkeypatch.setattr(shot_media_batches, "get_settings", lambda: SimpleNamespace(workspace_dir=tmp_path))

        def enqueue(book_id, _, shot_id, payload, session, *, batch):
            image_id = batch.id + shot_id
            session.add(ShotImageJob(
                id=image_id, book_id=book_id, shot_id=shot_id, port=batch.port, workspace=batch.workspace,
                request_id=payload.request_id.hex, workflow_json="{}", workflow_sha256="", output_node="3",
                video_json=json.dumps({"id": image_id + "-video"}), batch_id=batch.id, status="succeeded",
            ))
            session.flush()
            return {"data": {"id": image_id}}

        monkeypatch.setattr(shot_media_batches, "enqueue", enqueue)
        partial = shot_media_batches.MediaBatchRequest(request_id=uuid4(), shot_ids=["s1"], link_production=True)
        with pytest.raises(HTTPException, match="全部镜头"):
            shot_media_batches.create_media_batch(book_id, partial, session)
        session.rollback()
        unlinked = shot_media_batches.MediaBatchRequest(request_id=uuid4(), link_production=False)
        shot_media_batches.create_media_batch(book_id, unlinked, session)
        assert productions.get_production(record_id, session)["data"]["batch_id"] is None
        full = shot_media_batches.MediaBatchRequest(request_id=uuid4(), link_production=True)
        batch_id = shot_media_batches.create_media_batch(book_id, full, session)["data"]["id"]
        assert shot_media_batches.get_production_link(book_id, session)["data"]["batch_id"] == batch_id
        with pytest.raises(HTTPException, match="无法关联此批次"):
            shot_media_batches.create_media_batch(book_id, full.model_copy(update={"request_id": uuid4()}), session)
        session.rollback()
        entry = productions.get_production(record_id, session)["data"]
        assert entry["batch_id"] == batch_id
        assert entry["batch_progress"]["total"] == 2
        batch = session.get(ShotMediaBatch, batch_id)
        batch.status = "merge_failed"
        session.commit()
        assert productions.get_production(record_id, session)["data"]["status"] == "attention"
        batch.status = "succeeded"
        batch.finished_at = 1796450000
        session.commit()

        entry = productions.update_progress(
            record_id, productions.ProgressInput(stage="edit", status="completed"), session,
        )["data"]
        assert entry["active_stage"] == "upload"
        with pytest.raises(HTTPException, match="填写 YouTube 视频链接"):
            productions.update_progress(record_id, productions.ProgressInput(stage="upload", status="completed"), session)
        session.rollback()
        with pytest.raises(HTTPException, match="有效的 YouTube"):
            productions.publish(record_id, productions.PublishInput(url="https://example.com/123"), session)
        published = productions.publish(
            record_id, productions.PublishInput(url="https://youtu.be/dQw4w9WgXcQ"), session,
        )["data"]
        assert published["status"] == "published"
        assert published["youtube_url"] == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        assert productions.undo_publication(record_id, session)["data"]["active_stage"] == "upload"
    engine.dispose()

