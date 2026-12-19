import io
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException, UploadFile
from app.shared.errors import AppError
from pydantic import ValidationError
from sqlmodel import Session, create_engine, select

from app import database
from app.api import shot_books, shot_media_batches, video_plans, video_productions as productions
from app.api import voice_generation
from app.models.narration import VoiceProfile
from app.models.shot_book import BookShot, ShotBook
from app.models.shot_image import ShotImageConnection, ShotImageJob, ShotMediaBatch
from app.models.video_production import VideoProduction, VideoProductionEvent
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
            release_date="20261205",
        )
        task = video_plans.create_plan_and_generate_audio(payload, session)["data"]
        assert task["release_date"] == "20261205"
        assert video_plans.generate_plan_audio(task["plan_id"], session)["data"]["id"] == task["id"]
        plan = video_plans.save_plan(payload.model_copy(update={"title": "Do not track"}), session)["data"]
        standalone = video_plans.generate_plan_audio(
            plan["id"], session, video_plans.ExecutionRequest(track_production=False, release_date="20261207"),
        )["data"]
        assert standalone["release_date"] == "20261207"
        rows = productions.list_productions(session)["data"]
        assert len(rows) == 1
        assert rows[0]["voice_task_id"] == task["id"]
        assert rows[0]["release_date"] == "20261205"
        assert rows[0]["stages"]["voice"]["status"] == "queued"
        assert rows[0]["voice_duration"] is None
        record_id = rows[0]["id"]

        voice = session.get(VoiceGenerationTask, task["id"])
        voice.started_at = utc_now_iso()
        voice.finished_at = utc_now_iso()
        voice.status = "completed"
        voice.duration = 125.75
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
        assert productions.list_productions(session)["data"][0]["voice_duration"] == 125.75
        listed_book = shot_books.list_books(session)["data"][0]
        assert listed_book["release_date"] == "20261205"
        assert listed_book["voice_duration"] == 125.75
        assert shot_books.get_book(book_id, session)["data"]["voice_duration"] == 125.75
        for value in ("20261206", None):
            result = productions.update_release_date(record_id, productions.ReleaseDateInput(release_date=value), session)
            assert result["data"]["release_date"] == value
            assert productions.list_productions(session)["data"][0]["release_date"] == value
            assert shot_books.list_books(session)["data"][0]["release_date"] == value
            tasks = {item["id"]: item for item in voice_generation.list_tasks(limit=100, session=session)["data"]}
            assert tasks[task["id"]]["release_date"] == value
            assert tasks[standalone["id"]]["release_date"] == "20261207"

        for invalid in ("2026-12-06", "20260229", "20261301"):
            with pytest.raises(ValidationError, match="YYYYMMDD"):
                productions.ReleaseDateInput(release_date=invalid)

        def date_input(value):
            return productions.ReleaseDateInput(release_date=value)

        voice_generation.update_task_release_date(task["id"], date_input("20261208"), session)
        assert shot_books.list_books(session)["data"][0]["release_date"] == "20261208"
        shot_books.update_book_release_date(book_id, date_input(None), session)
        assert voice_generation.get_task(task["id"], session)["data"]["release_date"] is None
        events = productions.get_production(record_id, session)["data"]["events"]
        assert any(event.action == "release_date_updated" and event.note == "20261208" for event in events)

        for book_id_suffix, voice_task_id in (("independent", None), ("voice-only", standalone["id"])):
            book_row = ShotBook(**{
                **book.model_dump(), "id": book_id_suffix, "workbook_sha256": None, "voice_task_id": voice_task_id,
            })
            session.add(book_row)
            session.commit()
            for value in ("20261209", None):
                shot_books.update_book_release_date(book_id_suffix, date_input(value), session)
                with Session(engine) as reader:
                    dates = {item["id"]: item["release_date"] for item in shot_books.list_books(reader)["data"]}
                    assert dates[book_id_suffix] == value
                    if voice_task_id:
                        assert voice_generation.get_task(voice_task_id, reader)["data"]["release_date"] == value
        result = voice_generation.update_task_release_date(standalone["id"], date_input("20261210"), session)
        assert result["data"]["release_date"] == "20261210"
        dates = {item["id"]: item["release_date"] for item in shot_books.list_books(session)["data"]}
        assert dates["voice-only"] == "20261210"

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
        # The input WAV belongs to the voice task, while the snapshot belongs to the new batch.
        voice_root = tmp_path / "previous"
        wav = voice_root / "voice_generations" / voice.id / "narration.wav"
        wav.parent.mkdir(parents=True)
        wav.write_bytes(b"narration")
        voice.workspace = str(voice_root)
        voice.output_path = str(wav)
        session.commit()
        delivery = shot_media_batches.shot_media_delivery
        monkeypatch.setattr(delivery, "audio_duration", lambda _: 2.0)
        narrated = shot_media_batches.MediaBatchRequest(
            request_id=uuid4(), use_linked_narration=True, link_production=False,
        )
        narrated_id = shot_media_batches.create_media_batch(book_id, narrated, session)["data"]["id"]
        snapshot = delivery.batch_narration_path(session.get(ShotMediaBatch, narrated_id))
        assert snapshot.read_bytes() == wav.read_bytes()
        assert snapshot.is_relative_to(tmp_path.resolve()) and not snapshot.is_relative_to(voice_root.resolve())
        voice.workspace = str(tmp_path)
        session.commit()
        with pytest.raises(HTTPException, match="无法归档关联配音"):
            shot_media_batches.create_media_batch(book_id, narrated.model_copy(update={"request_id": uuid4()}), session)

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
        with pytest.raises(AppError, match="上传标记按钮"):
            productions.update_progress(record_id, productions.ProgressInput(stage="upload", status="completed"), session)
        session.rollback()
        with pytest.raises(AppError, match="有效的 YouTube"):
            productions.publish(record_id, productions.PublishInput(url="https://example.com/123"), session)
        marked = productions.publish(record_id, productions.PublishInput(), session)["data"]
        assert marked["status"] == "published"
        assert marked["youtube_url"] is None
        assert productions.undo_publication(record_id, session)["data"]["published_at"] is None
        published = productions.publish(
            record_id, productions.PublishInput(url="https://youtu.be/dQw4w9WgXcQ"), session,
        )["data"]
        assert published["status"] == "published"
        assert published["youtube_url"] == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        updated = productions.publish(
            record_id, productions.PublishInput(url="https://www.youtube.com/shorts/aqz-KE-bpKQ"), session,
        )["data"]
        assert updated["status"] == "published"
        assert updated["published_at"] == published["published_at"]
        assert updated["events"][0].action == "youtube_link_updated"

        reverted = productions.undo_publication(record_id, session)["data"]
        assert reverted["active_stage"] == "edit"
        assert reverted["status"] == "waiting"
        assert reverted["youtube_url"] is None
        assert reverted["published_at"] is None
        assert reverted["stages"]["batch"] == published["stages"]["batch"]
        for stage in ("edit", "upload"):
            assert reverted["stages"][stage]["status"] == "waiting"
            assert reverted["stages"][stage]["finished_at"] is None

        entry = productions.update_progress(
            record_id, productions.ProgressInput(stage="edit", status="completed"), session,
        )["data"]
        assert entry["active_stage"] == "upload"

        historical = productions.create_production(productions.ProductionInput(title="Historical video"), session)["data"]
        historical_id = historical["id"]
        productions.publish(historical_id, productions.PublishInput(url=published["youtube_url"]), session)
        reopened = productions.undo_publication(historical_id, session)["data"]
        assert reopened["active_stage"] == "edit"
        assert reopened["stages"]["voice"] == historical["stages"]["voice"]
        entry = productions.update_progress(
            historical_id, productions.ProgressInput(stage="edit", status="completed"), session,
        )["data"]
        assert entry["active_stage"] == "upload"
        productions.delete_production(record_id, session)
        assert session.get(VideoProduction, record_id) is None
        assert session.exec(select(VideoProductionEvent).where(
            VideoProductionEvent.production_id == record_id
        )).all() == []
        assert session.get(VideoProduction, historical_id) is not None
    engine.dispose()


def test_rename_voice_task_syncs_shot_books_and_productions(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + (tmp_path / "rename_sync.db").as_posix())
    monkeypatch.setattr(database, "engine", engine)
    database.create_db_and_tables()
    ref = tmp_path / "reference.wav"
    ref.touch()

    with Session(engine) as session:
        session.add(VoiceProfile(id="test-voice", name="Narrator", reference_audio_path=str(ref)))
        session.commit()

        payload = video_plans.VideoPlanRequest(
            title="Initial Title",
            original_transcript="A test transcript.",
            voice_profile_id="test-voice",
            output_filename="narration.wav",
        )
        task = video_plans.create_plan_and_generate_audio(payload, session)["data"]
        production_id = productions.list_productions(session)["data"][0]["id"]

        other_plan = video_plans.save_plan(
            payload.model_copy(update={"title": "Unrelated Title"}), session
        )["data"]
        other_task = video_plans.generate_plan_audio(
            other_plan["id"], session, video_plans.ExecutionRequest(track_production=False)
        )["data"]

        linked_book = ShotBook(
            id="book-linked-001",
            workbook_name="Storyboard.xlsx",
            project_title="Initial Title",
            voice_task_id=task["id"],
            schema_version="v1",
            source_kind="test",
            source_name="",
            source_sha256="",
            aspect_ratio="16:9",
            style_prompt="",
            style_negative_prompt="",
        )
        unrelated_book = ShotBook(
            id="book-other-002",
            workbook_name="Other.xlsx",
            project_title="Unrelated Title",
            voice_task_id=other_task["id"],
            schema_version="v1",
            source_kind="test",
            source_name="",
            source_sha256="",
            aspect_ratio="16:9",
            style_prompt="",
            style_negative_prompt="",
        )
        session.add_all([linked_book, unrelated_book])
        session.commit()

        expected_archive_name = shot_books.book_archive_name(linked_book)
        renamed = voice_generation.rename_task(
            task["id"], voice_generation.TaskRename(display_name="Synced Title"), session
        )["data"]
        assert renamed["display_name"] == "Synced Title"

        refreshed_book = session.get(ShotBook, linked_book.id)
        assert refreshed_book.project_title == "Synced Title"
        assert refreshed_book.archive_name == expected_archive_name
        assert session.get(ShotBook, unrelated_book.id).project_title == "Unrelated Title"

        production_entry = productions.get_production(production_id, session)["data"]
        assert production_entry["title"] == "Synced Title"
        rename_events = [e for e in production_entry["events"] if e.action == "renamed"]
        assert len(rename_events) == 1
        assert rename_events[0].note == "Synced Title"

        # Repeating the same name should not append duplicate rename events.
        voice_generation.rename_task(
            task["id"], voice_generation.TaskRename(display_name="Synced Title"), session
        )
        production_entry = productions.get_production(production_id, session)["data"]
        assert len([e for e in production_entry["events"] if e.action == "renamed"]) == 1

        # Voice task without a production record still syncs its linked shot book.
        voice_generation.rename_task(
            other_task["id"], voice_generation.TaskRename(display_name="Standalone Renamed"), session
        )
        assert session.get(ShotBook, unrelated_book.id).project_title == "Standalone Renamed"

        # A shot book linked only through VideoProduction.book_id also syncs when its voice task is renamed.
        bridged_plan = video_plans.save_plan(
            payload.model_copy(update={"title": "Bridged Voice"}), session
        )["data"]
        bridged_task = video_plans.generate_plan_audio(
            bridged_plan["id"], session, video_plans.ExecutionRequest(track_production=False)
        )["data"]
        bridged_book = ShotBook(
            id="book-bridged-003",
            workbook_name="Bridged.xlsx",
            project_title="Old Bridged Book",
            voice_task_id=None,
            schema_version="v1",
            source_kind="test",
            source_name="",
            source_sha256="",
            aspect_ratio="16:9",
            style_prompt="",
            style_negative_prompt="",
        )
        session.add(bridged_book)
        session.commit()
        bridged_prod = productions.create_production(
            productions.ProductionInput(
                title="Old Bridged Production",
                voice_task_id=bridged_task["id"],
                book_id=bridged_book.id,
            ),
            session,
        )["data"]
        voice_generation.rename_task(
            bridged_task["id"], voice_generation.TaskRename(display_name="Bridged Synced"), session
        )
        assert session.get(ShotBook, bridged_book.id).project_title == "Bridged Synced"
        assert productions.get_production(bridged_prod["id"], session)["data"]["title"] == "Bridged Synced"
    engine.dispose()


