from sqlalchemy import event
from sqlmodel import Session, create_engine

from app import database
from app.api import voice_generation
from app.models.narration import VoiceProfile
from app.models.video_plan import VideoPlan, VideoTranscriptSegment, VoiceSegmentCount
from app.models.voice_generation import VoiceGenerationTask


def test_summary_is_bounded_and_search_keeps_unicode(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'lists.db'}")
    monkeypatch.setattr(database, "engine", engine)
    database.create_db_and_tables()
    with Session(engine) as session:
        session.add(VoiceProfile(id="voice", name="voice", reference_audio_path="unused"))
        session.commit()
        for i in range(105):
            session.add(VoiceGenerationTask(
                id=str(i), voice_profile_id="voice", voice_profile_name="voice",
                text="秘密逐字稿 Straße" if i == 0 else "First\nSecond", output_filename="file.wav",
                queue_sequence=i, status="running" if i == 1 else "queued",
            ))
        session.commit()
    statements = []
    event.listen(engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
    with Session(engine) as session:
        rows = voice_generation.list_tasks(summary=True, session=session)["data"]
        assert len(statements) == 1
        assert len(rows) == 105
        assert rows[-1]["queue_position"] == 2 and rows[0]["queue_position"] == 105
        assert rows[0]["segment_count"] == 2
        assert not {"text", "segments", "cloud_config_json", "output_path"}.intersection(rows[0])
        assert voice_generation.transcript_search({"query": "STRASSE"}, session)["data"] == ["0"]
    with engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT voice FROM list_state").scalar() >= 105
    engine.dispose()


def test_upgrade_and_unclean_restart(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'upgrade.db'}")
    monkeypatch.setattr(database, "engine", engine)
    database._apply_migrations(target_version=65)
    checks = []
    validate = database._validate_database

    def tracked(connection):
        checks.append(True)
        validate(connection)

    monkeypatch.setattr(database, "_validate_database", tracked)
    database.create_db_and_tables()
    assert len(list((tmp_path / ".backup").glob("*.db"))) == 1
    database.mark_shutdown(False)
    database.mark_shutdown(True)
    database.create_db_and_tables()
    assert len(checks) == 1
    database.mark_shutdown(False)
    database.create_db_and_tables()
    assert len(checks) == 2
    with engine.connect() as connection:
        assert connection.exec_driver_sql(
            "SELECT 1 FROM sqlite_schema WHERE name='ix_shot_jobs_batch_started'"
        ).scalar() == 1
    engine.dispose()


def test_counts_follow_segment_changes_and_rollback(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'counts.db'}")
    monkeypatch.setattr(database, "engine", engine)
    database.create_db_and_tables()
    with Session(engine) as session:
        session.add(VideoPlan(id="p", title="demo", original_transcript="abc", voice_profile_id="voice",
                              voice_profile_name="demo", reference_audio_path="", tts_engine="test",
                              language="zh-CN", reference_audio_text="", cosyvoice_speed=1, output_filename="a.wav"))
        session.commit()
        first = VideoTranscriptSegment(plan_id="p", position=1, text="a")
        session.add_all([first, VideoTranscriptSegment(plan_id="p", position=2, text="bc")])
        session.commit()

        def counts():
            stats = session.get(VoiceSegmentCount, "p", populate_existing=True)
            return stats.total, stats.done

        assert counts() == (2, 0)
        first.audio_path = "1.wav"
        session.commit()
        assert counts() == (2, 1)
        session.delete(first)
        session.flush()
        assert counts() == (1, 0)
        session.rollback()
        assert counts() == (2, 1)
    engine.dispose()
