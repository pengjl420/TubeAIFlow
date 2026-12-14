import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sqlmodel import Session, SQLModel, create_engine

from app.models.video_plan import VideoPlan
from app.models.voice_generation import VoiceGenerationTask
from app.services.narration import voice_profile_service


class VoiceProfileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.workspace = self.root / "workspace"
        self.engine = create_engine(f"sqlite:///{self.root / 'test.db'}")
        SQLModel.metadata.create_all(self.engine)
        settings = SimpleNamespace(workspace_dir=self.workspace)
        self.voice_settings_patch = patch.object(
            voice_profile_service, "get_settings", return_value=settings
        )
        self.voice_settings_patch.start()

    def tearDown(self) -> None:
        self.voice_settings_patch.stop()
        self.engine.dispose()
        self.temp_dir.cleanup()

    def test_profile_rename_moves_audio(self) -> None:
        with Session(self.engine) as session:
            voice = voice_profile_service.create_profile(
                session,
                name="旧音色",
                tts_engine="qwen3_tts",
                reference_audio_text="",
                source=io.BytesIO(b"audio"),
                original_filename="voice.wav",
            )
            old_path = Path(voice.reference_audio_path)
            voice_profile_service.update_profile(
                session,
                voice,
                name="新/音色",
                tts_engine="qwen3_tts",
                reference_audio_text="",
            )

            new_path = Path(voice.reference_audio_path)
            self.assertEqual(new_path.parent.name, "新_音色")
            self.assertTrue(new_path.is_file())
            self.assertFalse(old_path.exists())

    def test_qwen_speed_is_per_voice_and_preserved_on_edit(self):
        self.assertEqual(voice_profile_service.profile_qwen_speed({"cosyvoice_speed": 1.25}), 1)
        with Session(self.engine) as session:
            values = dict(tts_engine="qwen3_tts", language="en-US", reference_audio_text="")
            voice = voice_profile_service.create_profile(
                session, name="Slow", qwen_speed=0.85, source=io.BytesIO(b"audio"),
                original_filename="voice.wav", **values)
            copy = voice_profile_service.duplicate_profile(session, voice)
            voice_profile_service.update_profile(session, copy, name="Copy", **values)
            self.assertEqual(voice_profile_service.serialize_profile(copy)["qwen_speed"], 0.85)
            voice_profile_service.update_profile(session, copy, name="Fast", qwen_speed=1.3, **values)
            self.assertEqual(voice_profile_service.serialize_profile(copy)["qwen_speed"], 1.3)
            self.assertEqual(voice_profile_service.serialize_profile(voice)["qwen_speed"], 0.85)
            for speed in [0.65, 0.87, 1.35, float("nan")]:
                with self.assertRaises(ValueError):
                    voice_profile_service.update_profile(session, copy, name="Fast", qwen_speed=speed, **values)

    def test_cosyvoice_speed_is_stored_with_voice(self) -> None:
        with Session(self.engine) as session:
            voice = voice_profile_service.create_profile(
                session,
                name="CosyVoice 快速音色",
                tts_engine="cosyvoice",
                reference_audio_text="参考音频文字",
                cosyvoice_speed=1.25,
                source=io.BytesIO(b"audio"),
                original_filename="voice.wav",
            )
            serialized = voice_profile_service.serialize_profile(voice)
            self.assertEqual(serialized["cosyvoice_speed"], 1.25)

    def test_cosyvoice_speed_must_be_in_supported_range(self) -> None:
        with Session(self.engine) as session:
            with self.assertRaisesRegex(ValueError, "0.5 到 2.0"):
                voice_profile_service.create_profile(
                    session,
                    name="无效语速",
                    tts_engine="cosyvoice",
                    reference_audio_text="参考音频文字",
                    cosyvoice_speed=2.1,
                    source=io.BytesIO(b"audio"),
                    original_filename="voice.wav",
                )

    def test_duplicate_profile_copies_audio_and_reports_plan_usage(self) -> None:
        with Session(self.engine) as session:
            voice = voice_profile_service.create_profile(
                session,
                name="纪录片旁白",
                tts_engine="qwen3_tts",
                language="yue-HK",
                reference_audio_text="参考文字",
                tags=["旁白", "温和"],
                source=io.BytesIO(b"reference-audio"),
                original_filename="voice.wav",
            )
            session.add(VideoPlan(
                id="plan", title="Narration", original_transcript="Script", voice_profile_id=voice.id,
                voice_profile_name=voice.name, reference_audio_path=voice.reference_audio_path,
                tts_engine="qwen3_tts", language="yue-HK", reference_audio_text="Reference",
                cosyvoice_speed=1.0, output_filename="output.wav",
            ))
            session.flush()
            session.add(VoiceGenerationTask(
                id="task", plan_id="plan", voice_profile_id=voice.id, voice_profile_name=voice.name,
                text="Script", output_filename="output.wav", queue_sequence=1, status="running",
            ))
            session.commit()

            duplicate = voice_profile_service.duplicate_profile(session, voice)
            profiles = {item["id"]: item for item in voice_profile_service.list_profiles(session)}

            self.assertEqual(Path(duplicate.reference_audio_path).read_bytes(), b"reference-audio")
            self.assertNotEqual(duplicate.reference_audio_path, voice.reference_audio_path)
            self.assertEqual(
                voice_profile_service.serialize_profile(duplicate)["tags"], ["旁白", "温和"]
            )
            self.assertEqual(
                voice_profile_service.serialize_profile(duplicate)["language"], "yue-HK"
            )
            self.assertEqual(profiles[voice.id]["usage_count"], 1)
            self.assertEqual(profiles[voice.id]["running_plan_count"], 1)
            self.assertEqual(profiles[duplicate.id]["usage_count"], 0)

    def test_language_engine_migration_routes_legacy_english_profile_to_moss(self) -> None:
        with Session(self.engine) as session:
            voice = voice_profile_service.create_profile(
                session,
                name="英文-旧音色",
                tts_engine="cosyvoice",
                language="en-US",
                reference_audio_text="Reference transcript",
                source=io.BytesIO(b"audio"),
                original_filename="voice.wav",
            )
            config = voice_profile_service.load_profile_config(voice)
            config.pop("language")
            voice.config_json = json.dumps(config, ensure_ascii=False)
            session.add(voice)
            session.commit()

            migrated = voice_profile_service.migrate_profile_language_engines(session)

            session.refresh(voice)
            serialized = voice_profile_service.serialize_profile(voice)
            self.assertEqual(migrated, 1)
            self.assertEqual(serialized["language"], "en-US")
            self.assertEqual(serialized["tts_engine"], "moss_tts")


if __name__ == "__main__":
    unittest.main()
