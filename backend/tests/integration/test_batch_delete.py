from types import SimpleNamespace

import pytest
from sqlmodel import Session, create_engine, select

from app import database
from app.api import shot_books, video_productions, voice_generation
from app.models.narration import VoiceProfile
from app.models.shot_book import BookShot, ShotBook
from app.models.shot_image import ShotMediaBatch
from app.models.video_production import VideoProduction, VideoProductionEvent
from app.models.voice_generation import VoiceGenerationTask
from app.services.video_production_service import BatchDeleteInput, ProductionInput
from app.shared.time import utc_now_iso
from app.shared.errors import AppError


def _setup_engine(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + (tmp_path / "batch_delete.db").as_posix())
    monkeypatch.setattr(database, "engine", engine)
    database.create_db_and_tables()
    return engine


def test_batch_delete_video_productions(tmp_path, monkeypatch):
    engine = _setup_engine(tmp_path, monkeypatch)
    with Session(engine) as session:
        first = video_productions.create_production(ProductionInput(title="First"), session)["data"]["id"]
        second = video_productions.create_production(ProductionInput(title="Second"), session)["data"]["id"]
        keep = video_productions.create_production(ProductionInput(title="Keep"), session)["data"]["id"]

        result = video_productions.batch_delete_productions(
            BatchDeleteInput(ids=[first, second, first, "missing-id"]),
            session,
        )["data"]

        assert result["deleted"] == [first, second]
        assert result["failed"] == [{"id": "missing-id", "error": "视频制作记录不存在"}]
        remaining = session.exec(select(VideoProduction.id)).all()
        assert remaining == [keep]
        remaining_events = session.exec(
            select(VideoProductionEvent.production_id).where(
                VideoProductionEvent.production_id.in_([first, second])
            )
        ).all()
        assert remaining_events == []


def test_batch_delete_voice_generation_tasks(tmp_path, monkeypatch):
    engine = _setup_engine(tmp_path, monkeypatch)
    monkeypatch.setattr(
        "app.services.narration.voice_generation_queue.get_settings",
        lambda: SimpleNamespace(workspace_dir=tmp_path),
    )
    with Session(engine) as session:
        ref = tmp_path / "ref.wav"
        ref.touch()
        session.add(VoiceProfile(id="v1", name="Voice", reference_audio_path=str(ref)))
        session.commit()
        now = utc_now_iso()
        session.add_all([
            VoiceGenerationTask(
                id="task-completed",
                voice_profile_id="v1",
                voice_profile_name="Voice",
                text="hello",
                output_filename="a.wav",
                status="completed",
                queue_sequence=1,
                workspace=str(tmp_path),
                created_at=now,
                updated_at=now,
            ),
            VoiceGenerationTask(
                id="task-paused",
                voice_profile_id="v1",
                voice_profile_name="Voice",
                text="world",
                output_filename="b.wav",
                status="paused",
                queue_sequence=2,
                workspace=str(tmp_path),
                created_at=now,
                updated_at=now,
            ),
            VoiceGenerationTask(
                id="task-running",
                voice_profile_id="v1",
                voice_profile_name="Voice",
                text="busy",
                output_filename="c.wav",
                status="running",
                queue_sequence=3,
                workspace=str(tmp_path),
                created_at=now,
                updated_at=now,
            ),
            VoiceGenerationTask(
                id="task-keep",
                voice_profile_id="v1",
                voice_profile_name="Voice",
                text="stay",
                output_filename="d.wav",
                status="completed",
                queue_sequence=4,
                workspace=str(tmp_path),
                created_at=now,
                updated_at=now,
            ),
        ])
        session.commit()

        result = voice_generation.batch_delete_tasks(
            voice_generation.TaskBatchDelete(
                ids=["task-completed", "task-running", "task-paused", "missing-task"]
            ),
            session,
        )["data"]

        assert result["deleted"] == ["task-completed", "task-paused"]
        assert [item["id"] for item in result["failed"]] == ["task-running", "missing-task"]
        assert "尚未停止" in result["failed"][0]["error"]
        remaining = set(session.exec(select(VoiceGenerationTask.id)).all())
        assert remaining == {"task-running", "task-keep"}


def _make_book(book_id: str, title: str) -> ShotBook:
    return ShotBook(
        id=book_id,
        workbook_name=f"{book_id}.xlsx",
        project_title=title,
        schema_version="v1",
        source_kind="test",
        source_name="",
        source_sha256=book_id,
        aspect_ratio="16:9",
        style_prompt="",
        style_negative_prompt="",
    )


def test_batch_delete_shot_books_and_termination_check(tmp_path, monkeypatch):
    engine = _setup_engine(tmp_path, monkeypatch)
    with Session(engine) as session:
        session.add_all([
            _make_book("book-1", "Book One"),
            _make_book("book-2", "Book Two"),
            _make_book("book-keep", "Book Keep"),
        ])
        session.add(BookShot(
            book_id="book-1", shot_id="S01", shot_order=1,
            start_ms=0, end_ms=1000, duration_ms=1000,
            visual_source="generate_image", visual_description="d",
            image_prompt="p", motion_prompt="m",
        ))
        session.add(ShotMediaBatch(
            id="batch-active",
            book_id="book-2",
            port=8188,
            status="queued",
            items_json="[]",
            workspace=str(tmp_path),
            archive_name="book-2",
            created_at=1000.0,
        ))
        session.commit()

        with pytest.raises(AppError) as exc_info:
            shot_books.batch_delete_books(
                shot_books.BookBatchDelete(ids=["book-1", "book-2"], terminate_tasks=False),
                session,
            )
        assert exc_info.value.status_code == 409
        assert exc_info.value.code == "SHOT_DELETE_REQUIRES_TERMINATION"
        assert exc_info.value.details == {"book_ids": ["book-2"]}
        # Neither book should be deleted before confirmation.
        assert set(session.exec(select(ShotBook.id)).all()) == {"book-1", "book-2", "book-keep"}

        result = shot_books.batch_delete_books(
            shot_books.BookBatchDelete(ids=["book-1", "book-2", "missing-book"], terminate_tasks=True),
            session,
        )["data"]
        assert result["deleted"] == ["book-1", "book-2"]
        assert result["failed"] == [{"id": "missing-book", "error": "分镜生产文档不存在"}]
        assert set(session.exec(select(ShotBook.id)).all()) == {"book-keep"}
        assert session.exec(select(BookShot).where(BookShot.book_id == "book-1")).all() == []
