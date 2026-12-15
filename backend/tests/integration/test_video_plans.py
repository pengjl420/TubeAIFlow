from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import event
from sqlmodel import Session, create_engine

from app import database
from app.api import shot_books, standard_prompts, video_plans, voice_generation
from app.models.narration import VoiceProfile
from app.models.video_plan import TRANSCRIPT_PROMPT_KEY
from app.models.voice_generation import VoiceGenerationTask
from app.services.narration import voice_generation_queue as queue
from app.services.narration.output_paths import voice_output_directory


def test_unsnapshotted_wav_keeps_its_managed_root_across_settings_changes(tmp_path, monkeypatch):
    from app.config import Settings
    from app.services.settings import system_settings_service as settings

    engine = create_engine(f"sqlite:///{tmp_path / 'roots.db'}")
    monkeypatch.setattr(database, "engine", engine)
    database.create_db_and_tables()
    current = Settings(workspace_dir=tmp_path / "current", index_tts_root=None,
                       index_tts_python=None, moss_tts_root=None, moss_tts_python=None)
    monkeypatch.setattr(settings, "get_settings", lambda: current)
    monkeypatch.setattr(queue, "get_settings", lambda: current)
    old = (tmp_path / "original").resolve()
    wav = voice_output_directory(old, "a123456789", "voice.wav") / "voice.wav"
    wav.parent.mkdir(parents=True)
    wav.touch()
    wav.with_suffix(".spoken.srt").touch()
    try:
        with Session(engine) as session:
            session.add(VoiceProfile(id="v", name="voice", reference_audio_path="ref"))
            session.commit()
            task = VoiceGenerationTask(
                id="a123456789", voice_profile_id="v", voice_profile_name="voice", text="text",
                output_filename=wav.name, output_path=str(wav), status="completed", queue_sequence=1,
            )
            session.add(task)
            session.commit()
            assert voice_generation.get_audio(task.id, session=session).path == wav
            settings.save_settings(session, {"workspace_dir": str(tmp_path / "next")})
            current.workspace_dir = tmp_path / "next"
            assert voice_generation.download_task_subtitles(task.id, session=session).path == wav.with_suffix(".spoken.srt")
            task.workspace = str(current.workspace_dir)
            session.commit()
            with pytest.raises(HTTPException) as denied:
                voice_generation.get_audio(task.id, session=session)
            assert denied.value.status_code == 403
            task.workspace = None
            task.output_path = str(old / "unmanaged.wav")
            (old / "unmanaged.wav").touch()
            with pytest.raises(HTTPException) as denied:
                voice_generation.get_audio(task.id, session=session)
            assert denied.value.status_code == 403
    finally:
        engine.dispose()


def test_rename_historical_voice_task_after_upgrade(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(queue, "get_settings", lambda: SimpleNamespace(workspace_dir=tmp_path))
    database._apply_migrations(target_version=53)
    wav = tmp_path / "original.wav"
    wav.write_bytes(b"RIFF")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO voice_generation_tasks "
            "(id, voice_profile_id, voice_profile_name, text, output_filename, output_path, "
            "status, queue_sequence, attempt_count, created_at, updated_at) "
            "VALUES ('old', 'voice', 'Narrator', 'Script', ?, ?, 'completed', 1, 1, '', '')",
            (wav.name, str(wav)),
        )
    database._apply_migrations()

    with pytest.raises(ValidationError):
        voice_generation.TaskRename(display_name="  ")
    payload = voice_generation.TaskRename(display_name="  新名称  ")
    with Session(engine) as session:
        assert voice_generation.list_tasks(limit=100, session=session)["data"][0]["display_name"] == wav.name
        with pytest.raises(HTTPException) as error:
            voice_generation.rename_task("missing", payload, session)
        assert error.value.status_code == 404
        session.rollback()
        assert voice_generation.rename_task("old", payload, session)["data"]["display_name"] == "新名称"

    with Session(engine) as session:
        task = voice_generation.list_tasks(limit=100, session=session)["data"][0]
        assert (task["display_name"], task["output_filename"], task["status"]) == ("新名称", wav.name, "completed")
        assert shot_books.list_voice_tasks(session)["data"] == [{"id": "old", "title": "新名称"}]
        audio = voice_generation.get_audio("old", download=True, session=session)
        assert audio.path.read_bytes() == b"RIFF"
        assert audio.headers["content-disposition"] == 'attachment; filename="original.wav"'


@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("subtitle_error", [None, "缺少字幕对齐依赖"])
def test_plan_feeds_tts_queue_and_keeps_segment_results(tmp_path, monkeypatch, direct, subtitle_error):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'plans.db'}", connect_args={"check_same_thread": False}
    )
    event.listen(engine, "connect", database._enable_sqlite_foreign_keys)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(queue, "engine", engine)
    monkeypatch.setattr(queue, "get_settings", lambda: SimpleNamespace(workspace_dir=tmp_path))
    monkeypatch.setattr(queue, "wake_worker", lambda: None)
    database.create_db_and_tables()
    reference = tmp_path / "reference.wav"
    reference.touch()
    with Session(engine) as session:
        session.add(VoiceProfile(id="voice", name="Narrator", reference_audio_path=str(reference)))
        session.commit()

    lines = [char * 199 + "。" for char in "甲乙丙丁戊"]
    second = "己" * 799 + "！"
    transcript = "  " + "\r\n\r\n".join([*lines, second]) + "\n"
    expected_texts = ["\n".join(lines) + "\n", second]
    final_texts = [expected_texts[0][:-20], expected_texts[0][-20:] + second]

    def generate_audio(task_id, profile, texts, filename, *, enforce_segment_limits):
        assert profile.reference_audio_path == str(reference)
        assert enforce_segment_limits
        assert texts == expected_texts
        (tmp_path / filename).touch()
        segment_dir = tmp_path / "segments"
        segment_dir.mkdir()
        for index in (1, 2):
            (segment_dir / f"narration_{index:04d}.wav").touch()
        return {
            "output_path": str(tmp_path / filename),
            "duration": 4.5,
            "segments": [
                {"index": 1, "text": final_texts[0], "output_path": str(tmp_path / "first.wav"), "duration": 2},
                {"index": 2, "text": final_texts[1], "output_path": str(tmp_path / "second.wav"), "duration": 2.5},
            ],
        }

    monkeypatch.setattr(queue.tts_service, "generate_segmented_audio", generate_audio)
    srt = "1\n00:00:00,000 --> 00:00:02,000\n第一句\n"

    def align(sources, mode, language):
        assert mode == "spoken"
        assert language == "Chinese"
        assert [(path.name, text) for path, text in sources] == [
            ("narration_0001.wav", final_texts[0]), ("narration_0002.wav", final_texts[1])
        ]
        if subtitle_error:
            raise RuntimeError(subtitle_error)
        return srt

    monkeypatch.setattr(queue.forced_subtitles, "generate_srt", align)
    with Session(engine) as session:
        payload = video_plans.VideoPlanRequest(
            title="视频标题",
            original_transcript=transcript,
            voice_profile_id="voice",
            output_filename="narration.mp4",
        )
        preview = video_plans.preview_transcript(payload)["data"]
        assert [row["text"] for row in preview["segments"]] == expected_texts
        assert [row["character_count"] for row in preview["segments"]] == [1000, 800]
        for length in (1150, 50001):
            long_payload = video_plans.VideoPlanRequest(**{**payload.model_dump(), "original_transcript": "字" * length})
            rows = video_plans.preview_transcript(long_payload)["data"]["segments"]
            assert "".join(row["text"] for row in rows) == long_payload.original_transcript
        if direct:
            reference.unlink()
            with pytest.raises(HTTPException) as error:
                video_plans.create_plan_and_generate_audio(payload, session)
            assert error.value.status_code == 400
            assert video_plans.list_plans(session)["data"] == []
            assert queue.list_tasks(session) == []
            reference.touch()
            first_task = video_plans.create_plan_and_generate_audio(payload, session)["data"]
            saved = video_plans.list_plans(session)["data"][0]
            assert saved["task_id"] == first_task["id"]
        else:
            saved = video_plans.save_plan(payload, session)["data"]
            assert saved["task_id"] is None
            first_task = video_plans.generate_plan_audio(saved["id"], session)["data"]
        assert saved["voice_profile_name"] == "Narrator"
        assert saved["output_filename"] == "narration.wav"
        plan_id = saved["id"]
        assert len(plan_id) == 10
        detail = video_plans.get_plan(plan_id, session)["data"]
        assert detail["original_transcript"] == transcript
        assert [(row.text, row.audio_path) for row in detail["segments"]] == [
            (text, None) for text in expected_texts
        ]
        assert first_task["segment_count"] == 2
        assert [row["text"] for row in first_task["segments"]] == expected_texts
        duplicate = video_plans.generate_plan_audio(plan_id, session)["data"]
        assert first_task["id"] == duplicate["id"]
        if not direct:
            # Simulate a queued plan saved with the previous 1300-character ceiling.
            saved_segments = queue.plan_segments(session, plan_id)
            saved_segments[0].text = expected_texts[0] + second[:200]
            saved_segments[1].text = second[200:]
            # Keep saved boundaries even when a segment exceeds the current split target.
            expected_texts = [row.text for row in saved_segments]
            session.commit()

    with Session(engine) as session:
        assert queue.process_next_task()
        task_id = first_task["id"]
        assert len(task_id) == 10
        assert queue.list_tasks(session)[0]["subtitle_status"] == "pending"
        with pytest.raises(HTTPException) as error:
            voice_generation.download_task_subtitles(task_id, session)
        assert error.value.status_code == 404
        assert queue.recover_interrupted_tasks(session) == 0
        session.rollback()
        assert queue.process_next_subtitle()
        session.expire_all()
        completed = queue.list_tasks(session)[0]
        assert completed["status"] == "completed"
        assert completed["display_name"] == payload.title
        renamed = voice_generation.rename_task(
            task_id, voice_generation.TaskRename(display_name="新配音名称"), session
        )["data"]
        assert renamed["display_name"] == "新配音名称"
        assert renamed["video_title"] == payload.title
        assert [row["text"] for row in completed["segments"]] == final_texts
        # A settings change must not break downloads for an existing task.
        other = SimpleNamespace(workspace_dir=tmp_path / "other")
        monkeypatch.setattr(queue, "get_settings", lambda: other)
        monkeypatch.setattr(voice_generation, "get_settings", lambda: other)
        assert "workspace" not in completed
        assert voice_generation.get_audio(task_id, session=session).path == tmp_path / "narration.wav"
        assert voice_generation.get_segment_audio(task_id, 1, session=session).path == (
            tmp_path / "segments" / "narration_0001.wav"
        )
        assert completed["subtitle_error"] == subtitle_error
        if subtitle_error:
            assert completed["subtitle_status"] == "failed"
            assert completed["subtitle_url"] is None
        else:
            assert completed["subtitle_status"] == "ready"
            assert completed["subtitle_url"] == f"/api/tools/voice-generation/tasks/{task_id}/subtitles"
            download = voice_generation.download_task_subtitles(task_id, session)
            assert download.headers["content-disposition"] == 'attachment; filename="narration.spoken.srt"'
            assert (tmp_path / download.filename).read_text(encoding="utf-8") == srt
        assert not queue.process_next_subtitle()
        transcript_path = tmp_path / "voice_generations" / f"narration__{task_id}" / "narration.txt"
        assert transcript_path.read_bytes().decode("utf-8") == transcript
        detail = video_plans.get_plan(plan_id, session)["data"]
        assert [(row.audio_path, row.audio_duration) for row in detail["segments"]] == [
            (str(tmp_path / "first.wav"), 2),
            (str(tmp_path / "second.wav"), 2.5),
        ]
        assert video_plans.list_plans(session)["data"][0] == {
            **saved,
            "task_id": first_task["id"],
        }

        assert standard_prompts.list_prompts(session)["data"][0].key == TRANSCRIPT_PROMPT_KEY
        new_prompt = "保留原文，每行一句。"
        update = standard_prompts.PromptUpdate(content=new_prompt)
        assert standard_prompts.update_prompt(TRANSCRIPT_PROMPT_KEY, update, session)["success"]
        database._apply_migrations()
        session.expire_all()
        assert standard_prompts.list_prompts(session)["data"][0].content == new_prompt
    engine.dispose()
