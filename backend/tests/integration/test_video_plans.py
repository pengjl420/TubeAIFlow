from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import event
from sqlmodel import Session, create_engine

from app import database
from app.api import standard_prompts, video_plans, voice_generation
from app.models.narration import VoiceProfile
from app.models.video_plan import TRANSCRIPT_PROMPT_KEY
from app.services.narration import voice_generation_queue as queue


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

    transcript = "  第一句。\r\n\r\n第二句！\n"

    def generate_audio(task_id, profile, texts, filename):
        assert profile.reference_audio_path == str(reference)
        assert texts == ["第一句。", "第二句！"]
        (tmp_path / filename).touch()
        segment_dir = tmp_path / "segments"
        segment_dir.mkdir()
        for index in (1, 2):
            (segment_dir / f"narration_{index:04d}.wav").touch()
        return {
            "output_path": str(tmp_path / filename),
            "duration": 4.5,
            "segments": [
                {"index": 1, "output_path": str(tmp_path / "first.wav"), "duration": 2},
                {"index": 2, "output_path": str(tmp_path / "second.wav"), "duration": 2.5},
            ],
        }

    monkeypatch.setattr(queue.tts_service, "generate_segmented_audio", generate_audio)
    srt = "1\n00:00:00,000 --> 00:00:02,000\n第一句\n"

    def align(sources, mode, language):
        assert mode == "spoken"
        assert language == "Chinese"
        assert [(path.name, text) for path, text in sources] == [
            ("narration_0001.wav", "第一句。"), ("narration_0002.wav", "第二句！")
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
            ("第一句。", None),
            ("第二句！", None),
        ]
        duplicate = video_plans.generate_plan_audio(plan_id, session)["data"]
        assert first_task["id"] == duplicate["id"]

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
        assert voice_generation.get_audio(task_id, session=session).path == tmp_path / "narration.wav"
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
