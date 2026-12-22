from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlmodel import Session

from app.config import DEFAULT_STORYBOARD_TEMPLATE_PATH, Settings, get_settings
from app.database import create_db_and_tables, engine
from app.main import app
from app.models.channel import Channel, ChannelPrompt, ChannelTopic
from app.models.narration import VoiceProfile
from app.models.storyboard_task import StoryboardGenerationTask
from app.models.voice_generation import VoiceGenerationTask
from app.services import channel_service, storyboard_task_service
from app.services.local_ai_cli.stage1_validator import validate_stage1_file


SAMPLE_SRT = """1
00:00:00,000 --> 00:00:03,200
In the quiet hour before dawn, the mind often replays yesterday.

2
00:00:03,200 --> 00:00:06,400
Marcus Aurelius wrote to himself by candlelight on the Danube frontier.

3
00:00:06,400 --> 00:00:09,600
He reminded himself that peace is built inside, never borrowed from a crowd.

4
00:00:09,600 --> 00:00:12,800
Step back from the noise and notice what truly lies within your command.
"""


def _valid_stage1_payload() -> dict:
    return {
        "project": {
            "project_title": "The Quiet Citadel Ep01",
            "source_kind": "srt_file",
            "source_name": "source.srt",
            "aspect_ratio": "16:9",
            "style_prompt": "Classical Sunlit and Dusk Contemplative Cinema, 16:9.",
            "style_negative_prompt": "",
        },
        "episode_visual_bible": {
            "burden": "Modern restlessness and approval-seeking",
            "palette": "Warm travertine ivory and twilight slate",
        },
        "cues": [
            {"cue_id": "C000001", "cue_order": 1, "source_label": "1", "start_ms": 0, "end_ms": 3200, "text_original": "In the quiet hour before dawn, the mind often replays yesterday."},
            {"cue_id": "C000002", "cue_order": 2, "source_label": "2", "start_ms": 3200, "end_ms": 6400, "text_original": "Marcus Aurelius wrote to himself by candlelight on the Danube frontier."},
            {"cue_id": "C000003", "cue_order": 3, "source_label": "3", "start_ms": 6400, "end_ms": 9600, "text_original": "He reminded himself that peace is built inside, never borrowed from a crowd."},
            {"cue_id": "C000004", "cue_order": 4, "source_label": "4", "start_ms": 9600, "end_ms": 12800, "text_original": "Step back from the noise and notice what truly lies within your command."},
        ],
        "assets": [
            {
                "asset_id": "A000001",
                "entity_id": "E000001",
                "asset_type": "environment",
                "display_name": "Danube Dawn Tent",
                "variant_key": "default",
                "reference_mode": "generate",
                "reference_prompt": "Weathered canvas tent in pale dawn mist, warm oil lamp glow",
                "source_note": "",
            }
        ],
        "mini_sequences": [
            {"chapter": 1, "title": "The Quiet Burden", "first": 1, "last": 2, "start_ms": 0, "end_ms": 12800}
        ],
        "shots": [
            {
                "shot_id": "S000001",
                "shot_order": 1,
                "sequence": 1,
                "chapter": 1,
                "start_ms": 0,
                "end_ms": 6400,
                "duration_ms": 6400,
                "cue_ids": ["C000001", "C000002"],
                "visual_source": "generate_image",
                "reuse_shot_id": "",
                "motion_archetype": "ENVIRONMENTAL_MOTION",
                "shot_size": "WS",
                "priority": "HERO_HOOK",
                "ref_assets": ["A000001"],
                "hard_anchors": ["Danube military tent"],
            },
            {
                "shot_id": "S000002",
                "shot_order": 2,
                "sequence": 1,
                "chapter": 1,
                "start_ms": 6400,
                "end_ms": 12800,
                "duration_ms": 6400,
                "cue_ids": ["C000003", "C000004"],
                "visual_source": "generate_image",
                "reuse_shot_id": "",
                "motion_archetype": "ENVIRONMENTAL_MOTION",
                "shot_size": "MS",
                "priority": "HERO_HOOK",
                "ref_assets": ["A000001"],
                "hard_anchors": [],
            },
        ],
        "audit": {"verdict": "PASS"},
    }


def _write_executable_python_script(target: Path, body: str) -> Path:
    if sys.platform == "win32":
        py_file = target.with_suffix(".py")
        py_file.write_text(body, encoding="utf-8")
        cmd_file = target.with_suffix(".cmd")
        cmd_file.write_text(f'@echo off\r\n"{sys.executable}" "{py_file}" %*\r\n', encoding="utf-8")
        return cmd_file
    target.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    target.chmod(target.stat().st_mode | stat.S_IXUSR)
    return target


def _write_fake_codex_script(target: Path, *, fail_first_attempt: bool = False) -> Path:
    valid_json = json.dumps(_valid_stage1_payload(), ensure_ascii=False)
    invalid_payload = _valid_stage1_payload()
    invalid_payload["shots"][0]["end_ms"] = 12000  # > 10s violation
    invalid_payload["shots"][0]["duration_ms"] = 12000
    invalid_json = json.dumps(invalid_payload, ensure_ascii=False)

    body = f"""import json, pathlib, sys

args = sys.argv[1:]
if "--version" in args:
    print("codex-cli 0.99.0-test")
    sys.exit(0)

is_resume = "resume" in args
prompt_text = sys.stdin.read()
cwd = pathlib.Path.cwd()
work = cwd / "work"
work.mkdir(parents=True, exist_ok=True)

print(json.dumps({{"type": "thread.started", "thread_id": "thr_test_123"}}))
if {fail_first_attempt!r} and not is_resume:
    (work / "stage1_master.json").write_text({invalid_json!r}, encoding="utf-8")
    print("first attempt wrote invalid json")
else:
    (work / "stage1_master.json").write_text({valid_json!r}, encoding="utf-8")
    print("wrote valid stage1_master.json")
sys.exit(0)
"""
    return _write_executable_python_script(target, body)


class ChannelsAndStage1CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self._tmp.name) / "workspace"
        self.workspace.mkdir(parents=True, exist_ok=True)
        self._fake_settings = Settings(
            workspace_dir=self.workspace,
            deepseek_api_key="sk-test-key",
        )
        self._patches = [
            patch("app.config.get_settings", lambda: self._fake_settings),
            patch("app.services.channel_service.get_settings", lambda: self._fake_settings),
            patch("app.services.storyboard_task_service.get_settings", lambda: self._fake_settings),
            patch("app.api.storyboard_tasks.get_settings", lambda: self._fake_settings),
            patch("app.services.local_ai_cli.codex_adapter.get_settings", lambda: self._fake_settings),
            patch("app.services.local_ai_cli.runner.get_settings", lambda: self._fake_settings),
        ]
        for p in self._patches:
            p.start()
        create_db_and_tables()
        self.client = TestClient(app)
        self._created_channel_ids: list[str] = []
        self._created_voice_profile_ids: list[str] = []
        self._created_voice_task_ids: list[str] = []
        self._created_task_ids: list[str] = []

    def tearDown(self) -> None:
        with Session(engine) as session:
            for tid in self._created_task_ids:
                row = session.get(StoryboardGenerationTask, tid)
                if row:
                    session.delete(row)
            for vid in self._created_voice_task_ids:
                row = session.get(VoiceGenerationTask, vid)
                if row:
                    session.delete(row)
            for cid in self._created_channel_ids:
                row = session.get(Channel, cid)
                if row:
                    session.delete(row)
            for vpid in self._created_voice_profile_ids:
                row = session.get(VoiceProfile, vpid)
                if row:
                    session.delete(row)
            session.commit()
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def _create_voice_profile(self, name: str = "Test Voice") -> VoiceProfile:
        ref_wav = self.workspace / f"{name.replace(' ', '_')}.wav"
        ref_wav.write_bytes(b"RIFF0000WAVE")
        with Session(engine) as session:
            vp = VoiceProfile(
                id=f"vp_{len(self._created_voice_profile_ids) + 1}_{os.getpid()}",
                name=name,
                reference_audio_path=str(ref_wav),
            )
            session.add(vp)
            session.commit()
            session.refresh(vp)
            self._created_voice_profile_ids.append(vp.id)
            return vp

    def _create_completed_voice_task(
        self,
        voice_profile_id: str,
        *,
        channel_id: str | None = None,
        name: str = "ep01_philosophy",
    ) -> VoiceGenerationTask:
        out_dir = self.workspace / "voices" / name
        out_dir.mkdir(parents=True, exist_ok=True)
        wav_path = out_dir / f"{name}.wav"
        wav_path.write_bytes(b"RIFF0000WAVE")
        srt_path = out_dir / f"{name}.spoken.srt"
        srt_path.write_text(SAMPLE_SRT, encoding="utf-8")
        with Session(engine) as session:
            task = VoiceGenerationTask(
                id=f"vt_{len(self._created_voice_task_ids) + 1}_{os.getpid()}",
                channel_id=channel_id,
                voice_profile_id=voice_profile_id,
                voice_profile_name="Test Voice",
                text="Sample transcript",
                output_filename=f"{name}.wav",
                display_name="The Quiet Citadel Ep01",
                workspace=str(self.workspace),
                output_path=str(wav_path),
                status="completed",
                subtitle_status="ready",
                queue_sequence=9000 + len(self._created_voice_task_ids),
            )
            session.add(task)
            session.commit()
            session.refresh(task)
            self._created_voice_task_ids.append(task.id)
            return task

    def test_v1_bundle_import_standardization_and_multi_channel_voice_binding(self) -> None:
        vp = self._create_voice_profile("Shared Female Stoic")
        v1_bundle = {
            "format": "tubeaiflow-prompt-categories",
            "version": 1,
            "categories": [
                {
                    "name": "哲学1_test",
                    "prompts": [
                        {"title": "内容大纲策划", "usage_notes": "上传圣经", "content": "Outline prompt"},
                        {"title": "第1-3章生成", "usage_notes": "", "content": "Ch 1-3 prompt"},
                        {"title": "第4-6章生成", "usage_notes": "", "content": "Ch 4-6 prompt"},
                        {"title": "第7-9章生成", "usage_notes": "", "content": "Ch 7-9 prompt"},
                        {"title": "口语化优化", "usage_notes": "TTS断句", "content": "Spoken polish"},
                        {"title": "分镜头策划", "usage_notes": "上传srt与8表xlsx", "content": "Storyboard stage1_master.json prompt"},
                        {"title": "发布套件生成", "usage_notes": "", "content": "Publish kit prompt"},
                        {"title": "封面生成", "usage_notes": "", "content": "Thumbnail prompt"},
                    ],
                }
            ],
        }

        preview = self.client.post("/api/channels/import-preview", json={"bundle": v1_bundle})
        self.assertEqual(preview.status_code, 200)
        preview_prompts = preview.json()["data"]["channels"][0]["prompts"]
        roles = [p["role"] for p in preview_prompts]
        self.assertEqual(
            roles,
            [
                "outline_plan",
                "script_batch_1_3",
                "script_batch_4_6",
                "script_batch_7_9",
                "spoken_polish",
                "storyboard_stage1",
                "publish_kit",
                "thumbnail_gen",
            ],
        )

        imported = self.client.post("/api/channels/import", json={"bundle": v1_bundle})
        self.assertEqual(imported.status_code, 201)
        ch1 = imported.json()["data"]["channels"][0]
        self._created_channel_ids.append(ch1["id"])
        self.assertTrue(ch1["storyboard_prompt_ready"])
        self.assertEqual(ch1["prompts_count"], 8)

        # Bind voice profile to ch1 and a second channel ch2 (same voice shared!)
        upd1 = self.client.put(f"/api/channels/{ch1['id']}", json={"voice_profile_id": vp.id})
        self.assertEqual(upd1.status_code, 200)
        self.assertEqual(upd1.json()["data"]["shared_voice_channel_count"], 1)

        ch2_resp = self.client.post(
            "/api/channels",
            json={"name": "哲学2_test", "voice_profile_id": vp.id},
        )
        self.assertEqual(ch2_resp.status_code, 201)
        ch2 = ch2_resp.json()["data"]
        self._created_channel_ids.append(ch2["id"])
        self.assertEqual(ch2["shared_voice_channel_count"], 2)

        # Upload & preview style bible asset
        upload = self.client.post(
            f"/api/channels/{ch1['id']}/assets/style_bible",
            files={"file": ("哲学频道风格圣经.txt", "Style Bible V2.0 content".encode("utf-8"), "text/plain")},
        )
        self.assertEqual(upload.status_code, 200)
        self.assertTrue(upload.json()["data"]["has_style_bible"])

        preview_asset = self.client.get(f"/api/channels/{ch1['id']}/assets/style_bible?preview=true")
        self.assertEqual(preview_asset.status_code, 200)
        self.assertIn("Style Bible V2.0", preview_asset.json()["data"]["content"])

        # Export v2 bundle
        exported = self.client.get(f"/api/channels/{ch1['id']}/export")
        self.assertEqual(exported.status_code, 200)
        bundle_v2 = exported.json()["data"]
        self.assertEqual(bundle_v2["format"], "tubeaiflow-channel-bundle")
        self.assertEqual(bundle_v2["version"], 2)

        # Shared voice without explicit channel_id is ambiguous; explicit channel_id resolves cleanly
        vt_ambiguous = self._create_completed_voice_task(vp.id, channel_id=None, name="ep_ambig")
        vt_explicit = self._create_completed_voice_task(vp.id, channel_id=ch1["id"], name="ep_explicit")
        with Session(engine) as session:
            ch, reason = channel_service.resolve_channel_for_voice_task(session, vt_ambiguous)
            self.assertIsNone(ch)
            self.assertEqual(reason, "ambiguous_voice_profile")

            ch, reason = channel_service.resolve_channel_for_voice_task(session, vt_explicit)
            self.assertIsNotNone(ch)
            self.assertEqual(ch.id, ch1["id"])
            self.assertEqual(reason, "explicit")

    def test_stage1_cli_execution_pause_switch_and_auto_repair(self) -> None:
        self.assertTrue(DEFAULT_STORYBOARD_TEMPLATE_PATH.is_file())
        fake_codex = _write_fake_codex_script(self.workspace / "fake_codex.py", fail_first_attempt=True)

        self._fake_settings.codex_cli_path = str(fake_codex)
        if True:
            vp = self._create_voice_profile("Codex Test Voice")
            ch_resp = self.client.post(
                "/api/channels",
                json={
                    "name": "Codex测试频道",
                    "voice_profile_id": vp.id,
                    "cli_provider": "codex",
                    "auto_trigger_stage1": True,
                    "auto_continue_deepseek": False,
                },
            )
            self.assertEqual(ch_resp.status_code, 201)
            ch_id = ch_resp.json()["data"]["id"]
            self._created_channel_ids.append(ch_id)

            pr_resp = self.client.post(
                f"/api/channels/{ch_id}/prompts",
                json={
                    "role": "storyboard_stage1",
                    "title": "分镜头策划",
                    "content": "Create stage1_master.json following Quiet Citadel rules.",
                    "required_inputs": ["srt_file", "xlsx_template"],
                    "output_contract": "stage1_master_json",
                },
            )
            self.assertEqual(pr_resp.status_code, 201)

            vt = self._create_completed_voice_task(vp.id, channel_id=ch_id, name="ep_codex_01")

            # Auto-trigger hook is idempotent
            with patch.object(storyboard_task_service, "wake_stage1_worker"):
                first_id = storyboard_task_service.maybe_enqueue_stage1_for_voice(vt.id)
                second_id = storyboard_task_service.maybe_enqueue_stage1_for_voice(vt.id)
            self.assertIsNotNone(first_id)
            self.assertIsNone(second_id)
            self._created_task_ids.append(first_id)  # type: ignore[arg-type]

            # Execute Stage 1 worker synchronously (fail attempt 1 -> auto repair attempt 2 -> stage1_ready)
            claimed = storyboard_task_service._claim_next_stage1_task()
            self.assertEqual(claimed, first_id)
            stop_ev = __import__("threading").Event()
            storyboard_task_service._execute_stage1_task(claimed, stop_ev)  # type: ignore[arg-type]

            detail = self.client.get(f"/api/storyboard-tasks/{first_id}").json()["data"]
            self.assertEqual(detail["status"], "stage1_ready")
            self.assertEqual(detail["stage1_attempts"], 2)
            self.assertEqual(detail["stage1_session_id"], "thr_test_123")
            self.assertTrue(detail["stage1_exists"])
            self.assertEqual(detail["shots_count"], 2)

            # Download stage1_master.json works
            dl = self.client.get(f"/api/storyboard-tasks/{first_id}/stage1")
            self.assertEqual(dl.status_code, 200)
            self.assertEqual(len(dl.json()["shots"]), 2)

            # User clicks "Continue to DeepSeek"
            with patch.object(storyboard_task_service, "wake_worker"):
                cont = self.client.post(
                    f"/api/storyboard-tasks/{first_id}/continue-deepseek",
                    json={"routing_mode": "hybrid", "auto_import": True},
                )
            self.assertEqual(cont.status_code, 200)
            self.assertEqual(cont.json()["data"]["status"], "queued")

    def test_publish_and_thumbnail(self):
        from queue import Queue

        from app.services import publishing

        with (
            patch.object(publishing, "get_settings", lambda: self._fake_settings),
            patch.object(publishing, "_queue", Queue()),
        ):
            self._exercise_publishing(publishing)

    def _exercise_publishing(self, service):
        import threading

        bundle = (
            Path(__file__).resolve().parents[3] / "docs/architecture/publishing/quiet-citadel.json"
        )
        prompts = json.loads(bundle.read_text())["channels"][0]["prompts"]
        cid = self.client.post("/api/channels", json={"name": "Publish test"}).json()["data"]["id"]
        self._created_channel_ids.append(cid)
        for prompt in prompts:
            response = self.client.post(
                f"/api/channels/{cid}/prompts", json={**prompt, "is_enabled": True}
            )
            assert response.status_code == 201, response.text
        url = "/api/publishing"
        upload = {
            "data": {"channel_id": cid},
            "files": {"file": ("source.srt", SAMPLE_SRT.encode())},
        }
        assert self.client.post(url, **upload).status_code == 409
        self.client.post(
            f"/api/channels/{cid}/assets/style_bible", files={"file": ("bible.txt", b"warm light")}
        )
        content = prompts[0]["content"]
        kit = json.JSONDecoder().raw_decode(content[content.index("{") :])[0]
        kit["chapters"].append({"cue_order": 2, "start_ms": 3200, "title": "Second"})
        script = _write_executable_python_script(
            self.workspace / "mock_cli",
            f"""import sys, json
from pathlib import Path
if '--version' in sys.argv: sys.exit(0)
prompt = sys.stdin.read()
if Path('inputs/source.srt').exists():
    assert Path('inputs/style_bible.txt').read_text(encoding='utf-8') == 'warm light'
    Path('work/publish_kit.json').write_text({json.dumps(kit)!r} if 'Repair work/' in prompt else '{{}}', encoding='utf-8')
else:
    from PIL import Image
    assert json.loads(Path('inputs/thumbnail_concept.json').read_text(encoding='utf-8'))['typography']['text'] == 'OWN YOUR TIME'
    Image.new('RGB',(1280,720)).save('work/thumbnail.png')
""",
        )
        self._fake_settings.codex_cli_path = str(script)
        voice = self._create_completed_voice_task(self._create_voice_profile().id, channel_id=cid)
        queued = self.client.post(url, data={"voice_id": voice.id, "channel_id": cid}).json()[
            "data"
        ]

        def post(job, op, body=None):
            return self.client.post(
                f"{url}/{job['id']}/{op}",
                params={"revision": job["revision"], "run_id": job["run_id"]},
                json=body,
            )

        assert post(queued, "cancel").json()["data"]["status"] == "cancelled"
        service.process(service._queue.get_nowait(), threading.Event())
        first = self.client.post(url, **upload).json()["data"]
        detail = url + "/" + first["id"]
        service.process(service._queue.get_nowait(), threading.Event())
        job = self.client.get(detail).json()["data"]
        assert job["status"] == "completed", job
        assert job["kit"] == kit
        kit["chapters"][1]["start_ms"] = 3201
        assert post(job, "edit", kit).status_code == 422
        kit["chapters"][1]["start_ms"] = 3200
        kit["thumbnail_concept"]["typography"]["text"] = "OWN YOUR TIME"
        edited = post(job, "edit", kit).json()["data"]
        assert post(job, "thumbnail").status_code == 409
        image = post(edited, "thumbnail").json()["data"]
        assert post(image, "thumbnail").status_code == 409
        path = service._queue.get_nowait()
        service.process(path, threading.Event())
        done = self.client.get(detail).json()["data"]
        assert done["status"] == "completed", done
        assert self.client.get(detail + "/images/" + image["run_id"]).content.startswith(b"\x89PNG")
        again = post(done, "thumbnail").json()["data"]
        again["status"] = "running"
        service.save(path, again)
        service.recover()
        assert service.load(path)["status"] == "uncertain"
        assert post(again, "thumbnail").status_code == 409
        assert post(again, "reconcile").status_code == 422
        assert post(again, "acknowledge").status_code == 200
        self.client.post(
            f"/api/channels/{cid}/assets/style_bible", files={"file": ("bible.txt", b"changed")}
        )
        assert self.client.get(detail).json()["data"]["stale"]
        assert post(again, "thumbnail").status_code == 409

    def test_stage1_validator_catches_errors(self) -> None:
        srt_path = self.workspace / "sample.srt"
        srt_path.write_text(SAMPLE_SRT, encoding="utf-8")
        bad = _valid_stage1_payload()
        bad["shots"][1]["visual_source"] = "reuse_shot"
        bad["shots"][1]["reuse_shot_id"] = "S000001"
        bad_path = self.workspace / "bad.json"
        bad_path.write_text(json.dumps(bad), encoding="utf-8")
        report = validate_stage1_file(bad_path, srt_path)
        self.assertFalse(report["passed"])
        self.assertTrue(any("HERO_REUSE_FORBIDDEN" in err for err in report["errors"]))

    def test_high_and_medium_fixes_regression(self) -> None:
        from app.services import video_production_service
        from app.services.local_ai_cli import runner as cli_runner

        # 1. execution_mode="off_peak" is preserved in channel storyboard_defaults
        vp = self._create_voice_profile("Regression Voice")
        ch_resp = self.client.post(
            "/api/channels",
            json={
                "name": "回归测试频道",
                "voice_profile_id": vp.id,
                "storyboard_defaults": {"execution_mode": "off_peak", "batch_size": 12},
            },
        )
        self.assertEqual(ch_resp.status_code, 201)
        ch_data = ch_resp.json()["data"]
        self._created_channel_ids.append(ch_data["id"])
        self.assertEqual(ch_data["storyboard_defaults"]["execution_mode"], "off_peak")
        self.assertEqual(ch_data["storyboard_defaults"]["batch_size"], 12)

        # 2. VideoProduction maps Stage 1 statuses without falling through to 'failed'
        for st, expected_status, expected_detail in (
            ("stage1_queued", "queued", "storyboard_stage1_queued"),
            ("stage1_running", "running", "storyboard_stage1_running"),
            ("stage1_validating", "running", "storyboard_stage1_validating"),
            ("stage1_ready", "waiting", "storyboard_stage1_ready"),
        ):
            dummy = StoryboardGenerationTask(
                id="sb_dummy",
                source_filename="subtitle.srt",
                status=st,
            )
            stage = video_production_service._storyboard_stage(dummy)
            self.assertEqual(stage["status"], expected_status)
            self.assertEqual(stage["detail"], expected_detail)

        # 3. stage1_ready cannot bypass continue-deepseek via /retry; path outside workspace rejected on /stage1
        pr_resp = self.client.post(
            f"/api/channels/{ch_data['id']}/prompts",
            json={
                "role": "storyboard_stage1",
                "title": "分镜头策划",
                "content": "Generate stage1_master.json",
                "output_contract": "stage1_master_json",
            },
        )
        self.assertEqual(pr_resp.status_code, 201)
        vt = self._create_completed_voice_task(vp.id, channel_id=ch_data["id"], name="ep_reg_01")
        with patch.object(storyboard_task_service, "wake_stage1_worker"):
            created = self.client.post(
                "/api/storyboard-tasks/from-voice",
                json={"voice_task_id": vt.id, "channel_id": ch_data["id"], "auto_continue_deepseek": False},
            )
        self.assertEqual(created.status_code, 201)
        task_id = created.json()["data"]["id"]
        self._created_task_ids.append(task_id)

        outside_file = Path(self._tmp.name) / "outside.json"
        outside_file.write_text("{}", encoding="utf-8")
        with Session(engine) as session:
            row = session.get(StoryboardGenerationTask, task_id)
            assert row is not None
            row.status = "stage1_ready"
            row.stage1_path = str(outside_file)
            session.add(row)
            session.commit()

        retry_ready = self.client.post(f"/api/storyboard-tasks/{task_id}/retry", json={"resume": True})
        self.assertEqual(retry_ready.status_code, 409)

        dl_outside = self.client.get(f"/api/storyboard-tasks/{task_id}/stage1")
        self.assertEqual(dl_outside.status_code, 400)

        # 4. Failed Stage 1 retry cleans stage1_run and resets attempts/session_id
        with Session(engine) as session:
            row = session.get(StoryboardGenerationTask, task_id)
            assert row is not None
            run_dir = storyboard_task_service.task_stage1_run_dir(row)
            (run_dir / "work").mkdir(parents=True, exist_ok=True)
            (run_dir / "work" / "stage1_master.json").write_text("{bad", encoding="utf-8")
            row.status = "failed"
            row.stage1_path = ""
            row.stage1_attempts = 3
            row.stage1_session_id = "old_sess"
            session.add(row)
            session.commit()

        with patch.object(storyboard_task_service, "wake_stage1_worker"):
            retried = self.client.post(f"/api/storyboard-tasks/{task_id}/retry", json={"resume": True})
        self.assertEqual(retried.status_code, 200)
        retried_data = retried.json()["data"]
        self.assertEqual(retried_data["status"], "stage1_queued")
        self.assertEqual(retried_data["stage1_attempts"], 0)
        self.assertIsNone(retried_data["stage1_session_id"])
        self.assertFalse(run_dir.exists())

        # 5. check_cli_status(use_cache=True) avoids repeated subprocess detection within TTL
        cli_runner._CLI_STATUS_CACHE.clear()
        with patch.object(cli_runner._ADAPTERS["codex"], "detect", wraps=cli_runner._ADAPTERS["codex"].detect) as mock_detect:
            cli_runner.check_cli_status(use_cache=True)
            cli_runner.check_cli_status(use_cache=True)
            self.assertEqual(mock_detect.call_count, 1)

    def test_stage1_cli_from_uploaded_srt_and_retry(self) -> None:
        fake_codex = _write_fake_codex_script(self.workspace / "fake_codex_srt.py", fail_first_attempt=False)
        self._fake_settings.codex_cli_path = str(fake_codex)

        ch_resp = self.client.post("/api/channels", json={"name": "哲学SRT测试频道", "cli_provider": "codex"})
        self.assertEqual(ch_resp.status_code, 201)
        ch_id = ch_resp.json()["data"]["id"]
        self._created_channel_ids.append(ch_id)

        pr_resp = self.client.post(
            f"/api/channels/{ch_id}/prompts",
            json={
                "role": "storyboard_stage1",
                "title": "分镜头策划",
                "content": "Generate stage1_master.json from source.srt",
                "output_contract": "stage1_master_json",
            },
        )
        self.assertEqual(pr_resp.status_code, 201)

        # Non-SRT upload rejected
        bad_resp = self.client.post(
            "/api/storyboard-tasks/from-srt",
            files={"srt_file": ("notes.txt", b"hello", "text/plain")},
            data={"channel_id": ch_id},
        )
        self.assertEqual(bad_resp.status_code, 400)

        # Valid SRT upload creates stage1_queued task without voice_task_id
        with patch.object(storyboard_task_service, "wake_stage1_worker"):
            created = self.client.post(
                "/api/storyboard-tasks/from-srt",
                files={"srt_file": ("stoic_ep01.srt", SAMPLE_SRT.encode("utf-8"), "application/x-subrip")},
                data={
                    "channel_id": ch_id,
                    "cli_provider": "codex",
                    "auto_continue_deepseek": "false",
                    "project_title": "斯多葛手动测试",
                },
            )
        self.assertEqual(created.status_code, 201)
        task_data = created.json()["data"]
        task_id = task_data["id"]
        self._created_task_ids.append(task_id)
        self.assertEqual(task_data["status"], "stage1_queued")
        self.assertEqual(task_data["source_type"], "cli_srt_upload")
        self.assertEqual(task_data["source_filename"], "stoic_ep01.srt")
        self.assertEqual(task_data["project_title"], "斯多葛手动测试")
        self.assertEqual(task_data["channel_id"], ch_id)
        self.assertIsNone(task_data["voice_task_id"])
        self.assertTrue(task_data["has_srt"])

        # Simulate Stage 1 failure and verify retry works without voice_task_id
        with Session(engine) as session:
            row = session.get(StoryboardGenerationTask, task_id)
            assert row is not None
            row.status = "failed"
            row.stage1_path = ""
            row.error_message = "simulated cli failure"
            session.add(row)
            session.commit()

        with patch.object(storyboard_task_service, "wake_stage1_worker"):
            retried = self.client.post(f"/api/storyboard-tasks/{task_id}/retry", json={"resume": True})
        self.assertEqual(retried.status_code, 200)
        self.assertEqual(retried.json()["data"]["status"], "stage1_queued")

        # Execute Stage 1 worker directly with fake Codex CLI and verify stage1_ready + downloadable JSON
        import threading

        claimed = storyboard_task_service._claim_next_stage1_task()
        self.assertEqual(claimed, task_id)
        storyboard_task_service._execute_stage1_task(task_id, threading.Event())

        detail = self.client.get(f"/api/storyboard-tasks/{task_id}")
        self.assertEqual(detail.status_code, 200)
        after = detail.json()["data"]
        self.assertEqual(after["status"], "stage1_ready")
        self.assertEqual(after["shots_count"], 2)
        self.assertEqual(after["cues_count"], 4)
        self.assertTrue(after["stage1_exists"])

        dl = self.client.get(f"/api/storyboard-tasks/{task_id}/stage1")
        self.assertEqual(dl.status_code, 200)
        parsed = json.loads(dl.content.decode("utf-8"))
        self.assertEqual(len(parsed["shots"]), 2)


if __name__ == "__main__":
    unittest.main()
