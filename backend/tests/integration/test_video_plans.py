from types import SimpleNamespace

from sqlalchemy import event
from sqlmodel import Session, create_engine

from app import database
from app.api import standard_prompts, video_plans
from app.models.narration import VoiceProfile
from app.models.video_plan import TRANSCRIPT_PROMPT_KEY
from app.services.narration import voice_generation_queue as queue


def test_saved_plan_feeds_tts_queue_and_keeps_segment_results(tmp_path, monkeypatch):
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
        return {
            "output_path": str(tmp_path / filename),
            "duration": 4.5,
            "segments": [
                {"index": 1, "output_path": str(tmp_path / "first.wav"), "duration": 2},
                {"index": 2, "output_path": str(tmp_path / "second.wav"), "duration": 2.5},
            ],
        }

    monkeypatch.setattr(queue.tts_service, "generate_segmented_audio", generate_audio)
    with Session(engine) as session:
        payload = video_plans.VideoPlanRequest(
            title="视频标题",
            original_transcript=transcript,
            voice_profile_id="voice",
            output_filename="narration.mp4",
        )
        saved = video_plans.save_plan(payload, session)["data"]
        assert saved["task_id"] is None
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
        first_task = video_plans.generate_plan_audio(plan_id, session)["data"]
        duplicate = video_plans.generate_plan_audio(plan_id, session)["data"]
        assert first_task["id"] == duplicate["id"]

    with Session(engine) as session:
        assert queue.process_next_task()
        task_id = first_task["id"]
        assert len(task_id) == 10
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
