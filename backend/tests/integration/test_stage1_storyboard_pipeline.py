import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import (
    DEFAULT_DEEPSEEK_FLASH_MODEL,
    DEFAULT_DEEPSEEK_PRO_MODEL,
    DEFAULT_STORYBOARD_TEMPLATE_PATH,
    use_settings_snapshot,
)
from app.main import app
from app.services.shot_book_import import parse_shot_book
from app.services.storyboard_generator.deepseek_client import DeepSeekResponse, TokenUsage
from app.services.storyboard_generator.models import load_stage1_master, plan_batches
from app.services.storyboard_generator.pipeline import GenerationOptions, run_stage2_and_stage3


def _sample_stage1_dict() -> dict:
    return {
        "episode_visual_bible": {
            "enigma": "测试主题：多马福音与私下教导",
            "palette": "冷银与暗金",
            "categories": {"A": "档案与文物", "H": "历史情境重构"},
            "guardrails": "No graphic violence, no modern text.",
            "style": (
                "- `style_prompt`:\n"
                "  Dark Archival Cinema, dramatic Rembrandt lighting, 16:9 widescreen.\n"
                "- `style_negative_prompt`:\n"
                "  Bright midday sunlight, cartoon, watermark.\n"
            ),
            "direction": "保持克制与历史质感。",
        },
        "assets": [
            {
                "asset_id": "A000001",
                "entity_id": "E000001",
                "asset_type": "prop",
                "display_name": "马可福音",
                "variant_key": "mark",
                "reference_mode": "generate",
                "reference_prompt": "Tawny early Gospel leaves with a dark flax seam.",
                "source_note": "",
            },
            {
                "asset_id": "A000002",
                "entity_id": "E000002",
                "asset_type": "environment",
                "display_name": "抄写室",
                "variant_key": "archive",
                "reference_mode": "generate",
                "reference_prompt": "Lime plaster recesses, cedar desk and clay oil lamp.",
                "source_note": "",
            },
        ],
        "mini_sequences": [
            {"chapter": 1, "title": "开卷疑问", "first": 1, "last": 1, "start_ms": 0, "end_ms": 7000},
            {"chapter": 2, "title": "正典传承", "first": 2, "last": 2, "start_ms": 185000, "end_ms": 192000},
        ],
        "shots": [
            {
                "shot_id": "S000001",
                "shot_order": 1,
                "sequence": 1,
                "chapter": 1,
                "start_ms": 0,
                "end_ms": 7000,
                "duration_ms": 7000,
                "cue_ids": [1],
                "visual_source": "generate_image",
                "reuse_shot_id": "",
                "priority": "HERO_HOOK",
                "shot_size": "MACRO",
                "category": "A",
                "motion_archetype": "ENVIRONMENTAL_MOTION",
                "camera_behavior": "LATERAL_TRACK",
                "ref_assets": ["A000001", "A000002"],
                "hard_anchors": ["马可福音"],
                "anchor_context": "In the fourth chapter of Mark a small gathering listens closely.",
                "review_note": "[HERO_HOOK] 抄本示意。",
            },
            {
                "shot_id": "S000002",
                "shot_order": 2,
                "sequence": 2,
                "chapter": 2,
                "start_ms": 185000,
                "end_ms": 192000,
                "duration_ms": 7000,
                "cue_ids": [2],
                "visual_source": "generate_image",
                "reuse_shot_id": "",
                "priority": "STANDARD",
                "shot_size": "MS",
                "category": "H",
                "motion_archetype": "OBJECT_INTERACTION",
                "camera_behavior": "PAN",
                "ref_assets": ["A000002"],
                "hard_anchors": ["抄写室"],
                "anchor_context": "Scribes copied ancient manuscripts by oil lamplight.",
                "review_note": "情境重构。",
            },
        ],
        "cues": [
            {"cue_id": 1, "start_ms": 0, "end_ms": 7000, "text_original": "In the fourth chapter of Mark\na small gathering listens closely"},
            {"cue_id": 2, "start_ms": 185000, "end_ms": 192000, "text_original": "Scribes copied ancient manuscripts\nby oil lamplight"},
        ],
    }


def _valid_image_prompt(tag: str) -> str:
    return (
        f"A tactile macro study of weathered tawny papyrus leaves ({tag}) resting across a dark cedar "
        "work surface inside a dim lime-plaster archive room. Frayed fibers along the stitched flax seam "
        "catch warm oil-lamp amber from the left while blurred dark ink strokes recede softly into shadow. "
        "A shallow ceramic lamp stands out of focus in the far background, casting faint drifting dust motes "
        "across rough stone recesses and worn wood grain with authentic museum-grade restraint."
    )


def _valid_motion_prompt(tag: str) -> str:
    return (
        f"Warm flame flicker glides across the papyrus grain ({tag}) as tiny dust motes drift slowly "
        "through the narrow beam of oil lamplight. Track laterally along the dark stitched seam at a "
        "measured pace, holding the weathered edge sharp while the distant ceramic lamp settles quietly "
        "into soft background darkness."
    )


class _FakeDeepSeekClient:
    def __init__(self, fail_first_standard: bool = False) -> None:
        self.calls: list[tuple[str, str]] = []
        self._fail_first_standard = fail_first_standard
        self._failed_once = False

    def chat_json(self, *, model: str, system_prompt: str, user_prompt: str, temperature: float = 0.7, max_tokens=None):
        self.calls.append((model, user_prompt))
        if "REPAIR_FAILED_SHOTS" in user_prompt:
            return DeepSeekResponse(
                data={
                    "shots": [
                        {
                            "shot_id": "S000002",
                            "visual_description": "【历史】中景，油灯照亮抄写台；雪松木桌与石龛错层；暖光突出古卷纹理。",
                            "image_prompt": _valid_image_prompt("repaired-s2"),
                            "negative_prompt": "modern desk, readable fake script, neon light",
                            "motion_prompt": _valid_motion_prompt("repaired-s2"),
                            "ref_usage_notes": {"A000002": "抄写室 · 空间结构与暖色油灯氛围"},
                            "review_note": "情境重构。",
                        }
                    ]
                },
                model=model,
                usage=TokenUsage(prompt_tokens=300, completion_tokens=180, total_tokens=480, prompt_cache_hit_tokens=200),
                elapsed_ms=120,
            )

        if '"batch_id": "batch_01"' in user_prompt:
            shots = [
                {
                    "shot_id": "S000001",
                    "visual_description": "【档案】微距，马可福音纸莎草残页；暗色亚麻装订线居中；油灯侧光勾出纤维。",
                    "image_prompt": _valid_image_prompt("hero-s1"),
                    "negative_prompt": "legible text, modern book, bright sunlight",
                    "motion_prompt": _valid_motion_prompt("hero-s1"),
                    "ref_usage_notes": {
                        "A000001": "马可福音 · 主体残页与亚麻装订线",
                        "A000002": "抄写室 · 背景石龛与雪松木台面",
                    },
                    "review_note": "[HERO_HOOK] 抄本示意。",
                }
            ]
        else:
            img = "Too short prompt." if (self._fail_first_standard and not self._failed_once) else _valid_image_prompt("std-s2")
            if self._fail_first_standard and not self._failed_once:
                self._failed_once = True
            shots = [
                {
                    "shot_id": "S000002",
                    "visual_description": "【历史】中景，油灯照亮抄写台；雪松木桌与石龛错层；暖光突出古卷纹理。",
                    "image_prompt": img,
                    "negative_prompt": "modern desk, readable fake script",
                    "motion_prompt": _valid_motion_prompt("std-s2"),
                    "ref_usage_notes": {"A000002": "抄写室 · 空间结构与材质"},
                    "review_note": "情境重构。",
                }
            ]

        return DeepSeekResponse(
            data={"shots": shots},
            model=model,
            usage=TokenUsage(prompt_tokens=500, completion_tokens=220, total_tokens=720, prompt_cache_hit_tokens=100),
            elapsed_ms=150,
        )


def test_stage2_and_stage3_hybrid_routing_repair_resume_and_xlsx_import(tmp_path: Path):
    stage1_file = tmp_path / "stage1_master.json"
    stage1_file.write_text(json.dumps(_sample_stage1_dict(), ensure_ascii=False), encoding="utf-8")

    master = load_stage1_master(stage1_file)
    assert master.project_metadata["style_prompt"].startswith("Dark Archival Cinema")
    assert master.project_metadata["style_negative_prompt"].startswith("Bright midday sunlight")
    assert master.cues[0].cue_id == "C000001"
    assert master.shots[0].cue_ids == ["C000001"]

    batches = plan_batches(master, batch_size=15, routing_mode="hybrid")
    assert len(batches) == 2
    assert batches[0].tier == "pro"
    assert batches[0].is_hero_batch is True
    assert batches[1].tier == "flash"
    assert batches[1].is_hero_batch is False

    fake_client = _FakeDeepSeekClient(fail_first_standard=True)
    work_dir = tmp_path / "work"
    output_xlsx = tmp_path / "out.xlsx"

    result = run_stage2_and_stage3(
        stage1_file,
        work_dir=work_dir,
        output_xlsx=output_xlsx,
        options=GenerationOptions(
            routing_mode="hybrid",
            batch_size=15,
            concurrency=2,
            template_path=DEFAULT_STORYBOARD_TEMPLATE_PATH,
            pro_model=DEFAULT_DEEPSEEK_PRO_MODEL,
            flash_model=DEFAULT_DEEPSEEK_FLASH_MODEL,
            project_title="测试多马福音",
        ),
        client=fake_client,
    )

    assert result.ready_for_import is True
    assert result.error_count == 0
    assert result.output_xlsx == output_xlsx.resolve()
    assert output_xlsx.is_file()

    # Verify model routing: HERO -> Pro, STANDARD -> Flash, Repair -> Pro
    called_models = [model for model, _ in fake_client.calls]
    assert called_models == [
        DEFAULT_DEEPSEEK_PRO_MODEL,
        DEFAULT_DEEPSEEK_FLASH_MODEL,
        DEFAULT_DEEPSEEK_PRO_MODEL,
    ]

    # Verify TubeAiFolw importer accepts the generated workbook cleanly
    book, tables = parse_shot_book(output_xlsx.read_bytes(), output_xlsx.name)
    assert book.project_title == "测试多马福音"
    assert book.schema_version == "tubeaifolw.storyboard.v1"
    assert len(list(tables.values())[0]) == 2  # 2 shots

    # Verify resume skips all API calls when checkpoints exist
    fake_client_2 = _FakeDeepSeekClient()
    resumed = run_stage2_and_stage3(
        stage1_file,
        work_dir=work_dir,
        output_xlsx=output_xlsx,
        options=GenerationOptions(resume=True, template_path=DEFAULT_STORYBOARD_TEMPLATE_PATH),
        client=fake_client_2,
    )
    assert fake_client_2.calls == []
    assert resumed.ready_for_import is True
    assert all(b.resumed for b in resumed.batch_summaries)


def test_storyboard_tasks_config_and_lifecycle_api(isolated_workspace: Path, monkeypatch):
    from app.config import Settings
    from app.database import create_db_and_tables
    from app.services import storyboard_task_service as task_service

    tmp_path = isolated_workspace
    create_db_and_tables()
    fake_settings = Settings(workspace_dir=tmp_path, deepseek_api_key="sk-test")
    monkeypatch.setattr(task_service, "get_settings", lambda: fake_settings)
    monkeypatch.setattr(task_service, "wake_worker", lambda: None)

    client = TestClient(app)

    # 1. Config endpoint exposes DeepSeek models and template readiness
    resp_cfg = client.get("/api/storyboard-tasks/config")
    assert resp_cfg.status_code == 200
    cfg = resp_cfg.json()["data"]
    assert cfg["deepseek_pro_model"] == DEFAULT_DEEPSEEK_PRO_MODEL
    assert cfg["deepseek_flash_model"] == DEFAULT_DEEPSEEK_FLASH_MODEL
    assert cfg["template_exists"] is True

    # 2. Preview endpoint returns planned Pro/Flash batches without persisting
    valid_bytes = json.dumps(_sample_stage1_dict(), ensure_ascii=False).encode("utf-8")
    resp_preview = client.post(
        "/api/storyboard-tasks/preview",
        files={"file": ("stage1_master.json", valid_bytes, "application/json")},
        data={"batch_size": "15", "routing_mode": "hybrid"},
    )
    assert resp_preview.status_code == 200
    plan = resp_preview.json()["data"]
    assert plan["total_batches"] == 2
    assert plan["pro_batches"] == 1
    assert plan["flash_batches"] == 1
    assert plan["batches"][0]["model"] == DEFAULT_DEEPSEEK_PRO_MODEL
    assert plan["batches"][1]["model"] == DEFAULT_DEEPSEEK_FLASH_MODEL

    # 3. Create, cancel queued task, and verify cleanup endpoint removes cancelled while keeping queued
    resp_create = client.post(
        "/api/storyboard-tasks",
        files={"file": ("stage1_master.json", valid_bytes, "application/json")},
    )
    assert resp_create.status_code == 201
    task_id = resp_create.json()["data"]["id"]

    resp_queued = client.post(
        "/api/storyboard-tasks",
        files={"file": ("stage1_keep.json", valid_bytes, "application/json")},
    )
    assert resp_queued.status_code == 201
    keep_id = resp_queued.json()["data"]["id"]

    try:
        resp_cancel = client.post(f"/api/storyboard-tasks/{task_id}/cancel")
        assert resp_cancel.status_code == 200
        assert resp_cancel.json()["data"]["status"] == "cancelled"

        resp_cleanup = client.post("/api/storyboard-tasks/cleanup")
        assert resp_cleanup.status_code == 200
        cleaned = resp_cleanup.json()["data"]
        assert task_id in cleaned["deleted_ids"]
        assert keep_id not in cleaned["deleted_ids"]
        assert not (tmp_path / "storyboard_tasks" / task_id).exists()
        assert (tmp_path / "storyboard_tasks" / keep_id).is_dir()
    finally:
        client.post(f"/api/storyboard-tasks/{keep_id}/cancel")
        client.delete(f"/api/storyboard-tasks/{keep_id}")


def test_philosophy_asset_ids_safety_qa_and_srt_sha256(tmp_path: Path):
    from hashlib import sha256
    from app.services.storyboard_generator.models import AuthoredShot
    from app.services.storyboard_generator.prompts import build_system_prompt
    from app.services.storyboard_generator.qa import validate_episode, validate_shot

    data = {
        "episode_visual_bible": {
            "burden": "Replace dependence on approval with warm selective listening.",
            "thinkers": ["Epictetus — Nicopolis", "Marcus Aurelius — Danube"],
            "lighting_arc": ["rainy indigo", "golden air"],
            "safety": "Distant clothed figures only. No facial or hand performance. Immobile stone.",
        },
        "assets": [
            {
                "asset_id": "A000001",
                "entity_id": "E000001",
                "asset_type": "environment",
                "display_name": "Ref_Marble",
                "variant_key": "baseline",
                "reference_mode": "generate",
                "reference_prompt": "Honey light on porous ivory travertine.",
                "source_note": "",
            }
        ],
        "mini_sequences": [
            {"chapter": 1, "title": "Opening", "first": 1, "last": 1, "start_ms": 0, "end_ms": 6000}
        ],
        "shots": [
            {
                "shot_id": "S000001",
                "shot_order": 1,
                "start_ms": 0,
                "end_ms": 6000,
                "duration_ms": 6000,
                "cue_ids": ["C000001"],
                "chapter": 1,
                "sequence": 1,
                "subject": "bedside silhouette framed as a stage",
                "hard_anchor": True,
                "visual_source": "generate_image",
                "reuse_shot_id": None,
                "priority": "HERO_HOOK",
                "shot_size": "WS",
                "category": "Human / practice",
                "motion_archetype": "ENVIRONMENTAL_MOTION",
                "camera_behavior": "tripod",
                "asset_ids": ["A000001"],
                "review_note": "[HERO_HOOK] Distant figure only.",
            }
        ],
        "cues": [
            {"cue_id": "C000001", "start_ms": 0, "end_ms": 6000, "text_original": "An invisible audience follows you."}
        ],
    }
    json_path = tmp_path / "phil.json"
    json_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    srt_path = tmp_path / "phil.srt"
    srt_bytes = b"1\n00:00:00,000 --> 00:00:06,000\nAn invisible audience follows you.\n"
    srt_path.write_bytes(srt_bytes)

    master = load_stage1_master(json_path)
    # 1. asset_ids bound properly
    assert master.shots[0].ref_assets == ["A000001"]
    assert master.bound_asset_links == 1
    assert master.shots[0].subject == "bedside silhouette framed as a stage"

    # 2. No Biblical style leak; philosophy safety injected
    assert "Biblical" not in master.project_metadata["style_prompt"]
    sys_prompt = build_system_prompt(master)
    assert "No facial or hand performance" in sys_prompt
    assert "Immobile stone" in sys_prompt

    # 3. Exact SRT SHA-256 when srt_path provided
    meta = master.resolved_project_metadata(srt_path=srt_path)
    assert meta["source_name"] == "phil.srt"
    assert meta["source_sha256"] == sha256(srt_bytes).hexdigest()

    # 4. Logical conflict QA catches tripod+pan and safety violations
    bad_shot = AuthoredShot(
        shot_id="S000001",
        visual_description="【人物】远景测试。",
        image_prompt=_valid_image_prompt("statue") + " A close-up of his hands rests on marble.",
        motion_prompt="The marble statue turns slowly while the camera pans right across the dim room, capturing subtle ripples of candlelight on the floor and walls until the frame settles calmly on the silent doorway.",
        review_note="[HERO_HOOK] Distant figure only.",
    )
    codes = {issue.code for issue in validate_shot(master.shots[0], bad_shot, master)}
    assert "CAMERA_BEHAVIOR_CONFLICT" in codes
    assert "SAFETY_CONFLICT" in codes

    # 5. Episode QA flags synthetic SHA256 only when srt_path is omitted
    ep_no_srt = {i.code for i in validate_episode(master, {"S000001": bad_shot}, srt_path=None)}
    ep_with_srt = {i.code for i in validate_episode(master, {"S000001": bad_shot}, srt_path=srt_path)}
    assert "SOURCE_SHA256_SYNTHETIC" in ep_no_srt
    assert "SOURCE_SHA256_SYNTHETIC" not in ep_with_srt


def test_storyboard_tasks_preview_auto_import_and_production_sync(tmp_path: Path, monkeypatch):
    import threading
    from sqlmodel import Session, select
    from app.config import Settings
    from app.database import create_db_and_tables, engine
    from app.models.narration import VoiceProfile
    from app.models.shot_book import ShotBook
    from app.models.storyboard_task import StoryboardGenerationTask
    from app.models.video_production import VideoProduction
    from app.models.voice_generation import VoiceGenerationTask
    from app.services import storyboard_task_service as task_service
    from app.services.narration.output_paths import voice_output_directory
    from app.services.video_production_service import get_production_entry

    create_db_and_tables()
    fake_settings = Settings(workspace_dir=tmp_path, deepseek_api_key="sk-test")
    monkeypatch.setattr(task_service, "get_settings", lambda: fake_settings)
    monkeypatch.setattr(task_service, "wake_worker", lambda: None)

    fake_client = _FakeDeepSeekClient()
    orig_run = task_service.run_stage2_and_stage3

    def _patched_run(stage1_path, *, work_dir, output_xlsx, options=None, on_progress=None, cancel_event=None):
        return orig_run(
            stage1_path,
            work_dir=work_dir,
            output_xlsx=output_xlsx,
            options=options,
            client=fake_client,
            on_progress=on_progress,
            cancel_event=cancel_event,
        )

    monkeypatch.setattr(task_service, "run_stage2_and_stage3", _patched_run)

    client = TestClient(app)

    # 1. Invalid JSON preview returns 422
    resp_bad = client.post(
        "/api/storyboard-tasks/preview",
        files={"file": ("broken.json", b'{"shots": [], "cues": []}', "application/json")},
    )
    assert resp_bad.status_code == 422

    # 2. Valid JSON preview returns counts and batch plan
    valid_bytes = json.dumps(_sample_stage1_dict(), ensure_ascii=False).encode("utf-8")
    resp_preview = client.post(
        "/api/storyboard-tasks/preview",
        files={"file": ("demo.json", valid_bytes, "application/json")},
    )
    assert resp_preview.status_code == 200
    preview_data = resp_preview.json()["data"]
    assert preview_data["shots"] == 2
    assert preview_data["total_batches"] == 2

    # 3. Prepare VoiceGenerationTask (with spoken .srt) + VideoProduction
    from uuid import uuid4
    suffix = uuid4().hex[:8]
    voice_id = f"vt-s1-{suffix}"
    prod_id = f"vp-s1-{suffix}"
    voice_dir = voice_output_directory(tmp_path, voice_id, "demo.wav")
    voice_dir.mkdir(parents=True, exist_ok=True)
    wav_path = voice_dir / "demo.wav"
    wav_path.write_bytes(b"RIFF")
    srt_path = voice_dir / "demo.spoken.srt"
    srt_path.write_text("1\n00:00:00,000 --> 00:00:07,000\nHello\n", encoding="utf-8")

    with Session(engine) as session:
        if session.get(VoiceProfile, "vp-stage1-test") is None:
            session.add(
                VoiceProfile(
                    id="vp-stage1-test",
                    name="Tester",
                    reference_audio_path="",
                    config_json="{}",
                )
            )
        session.add(
            VoiceGenerationTask(
                id=voice_id,
                voice_profile_id="vp-stage1-test",
                voice_profile_name="Tester",
                text="Hello",
                output_filename="demo.wav",
                display_name="自动关联测试视频",
                workspace=str(tmp_path),
                output_path=str(wav_path),
                status="completed",
                queue_sequence=1,
            )
        )
        session.add(
            VideoProduction(
                id=prod_id,
                title="自动关联测试视频",
                voice_task_id=voice_id,
            )
        )
        session.commit()

    try:
        # 4. Create task via upload linked to voice_task_id
        resp_create = client.post(
            "/api/storyboard-tasks",
            files={"file": ("demo.json", valid_bytes, "application/json")},
            data={"voice_task_id": voice_id, "auto_import": "true", "execution_mode": "immediate"},
        )
        assert resp_create.status_code == 201
        created = resp_create.json()["data"]
        task_id = created["id"]
        assert created["status"] == "queued"
        assert created["project_title"] == "自动关联测试视频"
        assert created["voice_task_id"] == voice_id
        assert created["has_srt"] is True

        # VideoProduction excel stage reflects queued storyboard task
        with Session(engine) as session:
            entry = get_production_entry(session, prod_id)
            assert entry["stages"]["excel"]["status"] == "queued"
            assert entry["stages"]["excel"]["detail"] == "storyboard_queued"
            assert entry["storyboard_task_id"] == task_id

        # 5. Claim and execute task -> QA=0 -> auto-imports ShotBook & links VideoProduction
        claimed = task_service._claim_next_task()
        assert claimed == task_id
        task_service._execute_task(task_id, threading.Event())

        resp_done = client.get(f"/api/storyboard-tasks/{task_id}")
        assert resp_done.status_code == 200
        done_data = resp_done.json()["data"]
        assert done_data["status"] == "succeeded"
        assert done_data["error_count"] == 0
        assert done_data["book_id"] is not None

        with Session(engine) as session:
            entry_after = get_production_entry(session, prod_id)
            assert entry_after["book_id"] == done_data["book_id"]
            assert entry_after["stages"]["excel"]["status"] == "completed"
            assert entry_after["stages"]["excel"]["detail"] == "imported"
    finally:
        from app.services.video_production_service import delete_production
        with Session(engine) as session:
            if session.get(VideoProduction, prod_id) is not None:
                delete_production(session, prod_id)
            book_ids = []
            for row in session.exec(
                select(StoryboardGenerationTask).where(StoryboardGenerationTask.voice_task_id == voice_id)
            ).all():
                if row.book_id:
                    book_ids.append(row.book_id)
                session.delete(row)
            session.commit()
        for bid in book_ids:
            client.delete(f"/api/shot-books/{bid}?terminate_tasks=true")
        with Session(engine) as session:
            voice = session.get(VoiceGenerationTask, voice_id)
            if voice:
                session.delete(voice)
            profile = session.get(VoiceProfile, "vp-stage1-test")
            if profile:
                session.delete(profile)
            session.commit()


def test_camera_qa_no_false_positives_and_checkpoint_tier_and_cancel(tmp_path: Path):
    import threading
    import pytest
    from app.services.storyboard_generator.models import AuthoredShot
    from app.services.storyboard_generator.pipeline import GenerationCancelledError
    from app.services.storyboard_generator.qa import validate_shot

    stage1_file = tmp_path / "stage1_master.json"
    sample = _sample_stage1_dict()
    sample["shots"][0]["camera_behavior"] = "tripod"
    stage1_file.write_text(json.dumps(sample, ensure_ascii=False), encoding="utf-8")
    master = load_stage1_master(stage1_file)

    # 1. Static camera with non-camera nouns ("scale pan", "wagon tracks") and negated phrase must pass QA
    clean_static = AuthoredShot(
        shot_id="S000001",
        visual_description="【档案】固定机位测试。",
        image_prompt=_valid_image_prompt("static-clean"),
        motion_prompt=(
            "A heavy brass scale pan settles gently beside faint wagon tracks in the courtyard dust "
            "while oil lamplight flickers across the weathered parchment; the frame holds steady "
            "without any camera pan or tilt until the dust motes come to rest."
        ),
        review_note="[HERO_HOOK] 固定机位。",
    )
    codes = {i.code for i in validate_shot(master.shots[0], clean_static, master)}
    assert "CAMERA_BEHAVIOR_CONFLICT" not in codes

    # 2. Switching routing_mode from all_flash -> all_pro must not reuse flash checkpoints as pro
    stage1_normal = tmp_path / "stage1_normal.json"
    stage1_normal.write_text(json.dumps(_sample_stage1_dict(), ensure_ascii=False), encoding="utf-8")
    work_dir = tmp_path / "work_tier"
    out_xlsx = tmp_path / "tier.xlsx"
    flash_client = _FakeDeepSeekClient()
    run_stage2_and_stage3(
        stage1_normal,
        work_dir=work_dir,
        output_xlsx=out_xlsx,
        options=GenerationOptions(routing_mode="all_flash", template_path=DEFAULT_STORYBOARD_TEMPLATE_PATH),
        client=flash_client,
    )
    assert len(flash_client.calls) == 2

    pro_client = _FakeDeepSeekClient()
    pro_res = run_stage2_and_stage3(
        stage1_normal,
        work_dir=work_dir,
        output_xlsx=out_xlsx,
        options=GenerationOptions(routing_mode="all_pro", resume=True, template_path=DEFAULT_STORYBOARD_TEMPLATE_PATH),
        client=pro_client,
    )
    assert len(pro_client.calls) == 2
    assert all(not b.resumed for b in pro_res.batch_summaries)

    # 3. Cancellation stops before remaining batches and preserves completed checkpoint
    cancel_event = threading.Event()
    work_cancel = tmp_path / "work_cancel"
    out_cancel = tmp_path / "cancel.xlsx"

    class _CancelAfterFirstClient(_FakeDeepSeekClient):
        def chat_json(self, **kwargs):
            resp = super().chat_json(**kwargs)
            cancel_event.set()
            return resp

    cancel_client = _CancelAfterFirstClient()
    with pytest.raises(GenerationCancelledError):
        run_stage2_and_stage3(
            stage1_normal,
            work_dir=work_cancel,
            output_xlsx=out_cancel,
            options=GenerationOptions(concurrency=1, template_path=DEFAULT_STORYBOARD_TEMPLATE_PATH),
            client=cancel_client,
            cancel_event=cancel_event,
        )
    assert len(cancel_client.calls) == 1
    assert (work_cancel / "batch_01.json").is_file()
    assert not (work_cancel / "batch_02.json").exists()


def test_storyboard_task_qa_gate_force_import_recovery_and_from_file_hook(tmp_path: Path, monkeypatch):
    from sqlmodel import Session, select
    from app.api import storyboard_tasks as api_module
    from app.config import Settings
    from app.database import create_db_and_tables, engine
    from app.models.storyboard_task import StoryboardGenerationTask
    from app.services import storyboard_task_service as task_service

    create_db_and_tables()
    fake_settings = Settings(workspace_dir=tmp_path, deepseek_api_key="sk-test")
    monkeypatch.setattr(task_service, "get_settings", lambda: fake_settings)
    monkeypatch.setattr(api_module, "get_settings", lambda: fake_settings)
    monkeypatch.setattr(task_service, "wake_worker", lambda: None)

    client = TestClient(app)
    valid_bytes = json.dumps(_sample_stage1_dict(), ensure_ascii=False).encode("utf-8")

    # 1. Missing template rejects task creation with 400
    monkeypatch.setattr(task_service, "DEFAULT_STORYBOARD_TEMPLATE_PATH", tmp_path / "missing.xlsx")
    resp_missing = client.post(
        "/api/storyboard-tasks",
        files={"file": ("qa_gate.json", valid_bytes, "application/json")},
    )
    assert resp_missing.status_code == 400
    assert "模板" in (resp_missing.json().get("error") or resp_missing.json().get("detail") or "")

    monkeypatch.setattr(task_service, "DEFAULT_STORYBOARD_TEMPLATE_PATH", DEFAULT_STORYBOARD_TEMPLATE_PATH)

    # 2. Automation /from-file hook rejects paths outside workspace (403) and accepts workspace files (201)
    outside = tmp_path.parent / "outside_stage1.json"
    resp_outside = client.post("/api/storyboard-tasks/from-file", json={"stage1_path": str(outside)})
    assert resp_outside.status_code == 403

    local_ai_file = tmp_path / "local_ai_output" / "stage1_master.json"
    local_ai_file.parent.mkdir(parents=True, exist_ok=True)
    local_ai_file.write_bytes(valid_bytes)
    resp_from_file = client.post(
        "/api/storyboard-tasks/from-file",
        json={"stage1_path": str(local_ai_file), "source_type": "local_ai"},
    )
    assert resp_from_file.status_code == 201
    task_id = resp_from_file.json()["data"]["id"]
    assert resp_from_file.json()["data"]["source_type"] == "local_ai"

    try:
        # 3. Simulate QA errors -> import-book returns 409 unless force=True
        with Session(engine) as session:
            task = session.get(StoryboardGenerationTask, task_id)
            assert task is not None
            task.status = "needs_review"
            task.error_count = 2
            Path(task.output_xlsx_path).write_bytes(b"placeholder")
            session.add(task)
            session.commit()

        resp_blocked = client.post(f"/api/storyboard-tasks/{task_id}/import-book", json={"force": False})
        assert resp_blocked.status_code == 409
        assert "QA 错误" in (resp_blocked.json().get("error") or resp_blocked.json().get("detail") or "")

        # 4. Restart recovery marks running tasks as failed without re-queuing
        with Session(engine) as session:
            task = session.get(StoryboardGenerationTask, task_id)
            assert task is not None
            task.status = "running"
            session.add(task)
            session.commit()
            recovered = task_service.recover_tasks(session)
            assert recovered >= 1
            session.refresh(task)
            assert task.status == "failed"
            assert "断点" in (task.error_message or "")
    finally:
        with Session(engine) as session:
            task = session.get(StoryboardGenerationTask, task_id)
            if task:
                session.delete(task)
                session.commit()


def test_storyboard_task_deepseek_off_peak_queue_run_now_and_mid_run_pause(tmp_path: Path, monkeypatch):
    from datetime import datetime
    import pytest
    from sqlmodel import Session
    from app.api import storyboard_tasks as api_module
    from app.config import Settings
    from app.database import create_db_and_tables, engine
    from app.models.storyboard_task import StoryboardGenerationTask
    from app.services import storyboard_task_service as task_service
    from app.services.storyboard_generator import pipeline as pipeline_module
    from app.services.storyboard_generator.schedule import BEIJING_TZ, get_deepseek_window_status

    create_db_and_tables()
    fake_settings = Settings(workspace_dir=tmp_path, deepseek_api_key="sk-test")

    monkeypatch.setattr(task_service, "get_settings", lambda: fake_settings)
    monkeypatch.setattr(api_module, "get_settings", lambda: fake_settings)
    monkeypatch.setattr(task_service, "wake_worker", lambda: None)

    peak_time = datetime(2026, 5, 6, 10, 0, tzinfo=BEIJING_TZ)  # Wed 10:00 Beijing (peak)
    peak_status = get_deepseek_window_status(peak_time)
    assert peak_status.is_off_peak is False

    monkeypatch.setattr(task_service, "is_deepseek_off_peak", lambda now=None: False)
    monkeypatch.setattr(task_service, "next_off_peak_start", lambda now=None: datetime(2026, 5, 6, 12, 0, tzinfo=BEIJING_TZ))
    monkeypatch.setattr(task_service, "get_deepseek_window_status", lambda now=None: peak_status)
    monkeypatch.setattr(api_module, "get_deepseek_window_status", lambda now=None: peak_status)

    client = TestClient(app)
    valid_bytes = json.dumps(_sample_stage1_dict(), ensure_ascii=False).encode("utf-8")

    # 1. Config exposes current DeepSeek peak/off-peak window
    cfg = client.get("/api/storyboard-tasks/config").json()["data"]
    assert cfg["deepseek_window"]["is_off_peak"] is False

    created_ids: list[str] = []
    try:
        # 2. Default task created during peak hours waits for off-peak and is NOT claimed
        resp_default = client.post(
            "/api/storyboard-tasks",
            files={"file": ("off_peak_default.json", valid_bytes, "application/json")},
            data={"auto_import": "false"},
        )
        assert resp_default.status_code == 201
        task_default = resp_default.json()["data"]
        created_ids.append(task_default["id"])
        assert task_default["execution_mode"] == "off_peak"
        assert task_default["waiting_for_off_peak"] is True
        assert task_default["next_off_peak_at"] is not None
        assert task_service._claim_next_task() is None

        # 3. Task created with execution_mode=immediate IS claimed during peak hours
        resp_imm = client.post(
            "/api/storyboard-tasks",
            files={"file": ("immediate_task.json", valid_bytes, "application/json")},
            data={"auto_import": "false", "execution_mode": "immediate"},
        )
        assert resp_imm.status_code == 201
        task_imm = resp_imm.json()["data"]
        created_ids.append(task_imm["id"])
        assert task_imm["execution_mode"] == "immediate"
        assert task_imm["waiting_for_off_peak"] is False
        assert task_service._claim_next_task() == task_imm["id"]

        # 4. Calling /run-now switches queued off-peak task to immediate so worker can claim it
        resp_run_now = client.post(f"/api/storyboard-tasks/{task_default['id']}/run-now")
        assert resp_run_now.status_code == 200
        switched = resp_run_now.json()["data"]
        assert switched["execution_mode"] == "immediate"
        assert switched["waiting_for_off_peak"] is False
        assert task_service._claim_next_task() == task_default["id"]

        # 5. Mid-run transition from off-peak into peak pauses task cleanly and preserves checkpoint
        stage1_multi = tmp_path / "stage1_pause.json"
        stage1_multi.write_text(json.dumps(_sample_stage1_dict(), ensure_ascii=False), encoding="utf-8")
        work_pause = tmp_path / "work_pause"
        out_pause = tmp_path / "pause.xlsx"

        off_peak_flag = {"value": True}
        monkeypatch.setattr(pipeline_module, "is_deepseek_off_peak", lambda now=None: off_peak_flag["value"])
        monkeypatch.setattr(
            pipeline_module,
            "next_off_peak_start",
            lambda now=None: datetime(2026, 5, 6, 12, 0, tzinfo=BEIJING_TZ),
        )

        class _FlipToPeakAfterFirstBatch(_FakeDeepSeekClient):
            def chat_json(self, **kwargs):
                resp = super().chat_json(**kwargs)
                off_peak_flag["value"] = False
                return resp

        pause_client = _FlipToPeakAfterFirstBatch()
        with pytest.raises(pipeline_module.OffPeakPausedError):
            run_stage2_and_stage3(
                stage1_multi,
                work_dir=work_pause,
                output_xlsx=out_pause,
                options=GenerationOptions(
                    concurrency=1,
                    enforce_off_peak=True,
                    template_path=DEFAULT_STORYBOARD_TEMPLATE_PATH,
                ),
                client=pause_client,
            )
        assert len(pause_client.calls) == 1
        assert (work_pause / "batch_01.json").is_file()
        assert not (work_pause / "batch_02.json").exists()
    finally:
        with Session(engine) as session:
            for tid in created_ids:
                row = session.get(StoryboardGenerationTask, tid)
                if row:
                    session.delete(row)
            session.commit()


def test_duplicate_import_transaction_safety_and_production_excel_stage_mapping(tmp_path: Path, monkeypatch):
    from uuid import uuid4
    from sqlmodel import Session
    from app.api import shot_books as shot_books_api
    from app.config import Settings
    from app.database import create_db_and_tables, engine
    from app.models.narration import VoiceProfile
    from app.models.shot_book import ShotBook
    from app.models.storyboard_task import StoryboardGenerationTask
    from app.models.video_production import VideoProduction
    from app.models.voice_generation import VoiceGenerationTask
    from app.services import storyboard_task_service as task_service
    from app.services.video_production_service import delete_production, get_production_entry

    create_db_and_tables()
    fake_settings = Settings(workspace_dir=tmp_path, deepseek_api_key="sk-test")
    monkeypatch.setattr(task_service, "get_settings", lambda: fake_settings)
    monkeypatch.setattr(shot_books_api, "get_settings", lambda: fake_settings)
    monkeypatch.setattr(task_service, "wake_worker", lambda: None)

    stage1_file = tmp_path / "dup.json"
    stage1_file.write_text(json.dumps(_sample_stage1_dict(), ensure_ascii=False), encoding="utf-8")
    out_xlsx = tmp_path / "dup_out.xlsx"
    run_stage2_and_stage3(
        stage1_file,
        work_dir=tmp_path / "work_dup",
        output_xlsx=out_xlsx,
        options=GenerationOptions(template_path=DEFAULT_STORYBOARD_TEMPLATE_PATH),
        client=_FakeDeepSeekClient(),
    )
    xlsx_bytes = out_xlsx.read_bytes()

    suffix = uuid4().hex[:8]
    voice_id = f"vt-dup-{suffix}"
    prod_id = f"vp-dup-{suffix}"
    task_id = f"sb-dup-{suffix}"
    created_book_id: str | None = None

    with Session(engine) as session:
        if session.get(VoiceProfile, "vp-dup-test") is None:
            session.add(
                VoiceProfile(id="vp-dup-test", name="DupTester", reference_audio_path="", config_json="{}")
            )
        session.add(
            VoiceGenerationTask(
                id=voice_id,
                voice_profile_id="vp-dup-test",
                voice_profile_name="DupTester",
                text="Hello",
                output_filename="dup.wav",
                display_name="重复导入测试",
                workspace=str(tmp_path),
                status="completed",
                queue_sequence=1,
            )
        )
        session.flush()
        session.add(VideoProduction(id=prod_id, title="重复导入测试", voice_task_id=voice_id))
        t_dir = task_service.tasks_root_dir(tmp_path) / task_id
        t_dir.mkdir(parents=True, exist_ok=True)
        task_xlsx = t_dir / "dup_TubeAiFolw.xlsx"
        task_xlsx.write_bytes(xlsx_bytes)
        session.add(
            StoryboardGenerationTask(
                id=task_id,
                source_filename="dup.json",
                project_title="重复导入测试",
                voice_task_id=voice_id,
                workspace=str(tmp_path),
                stage1_path=str(stage1_file),
                output_xlsx_path=str(task_xlsx),
                status="needs_review",
                completed_batches=1,
                total_batches=2,
                options_json=json.dumps({"max_batches": 1}),
            )
        )
        session.commit()

    try:
        # 1. Pre-import the exact same workbook, then call import_task_book with voice_task_id
        # Must NOT fail with SQLite nested BEGIN IMMEDIATE OperationalError.
        with Session(engine) as session:
            first_book = shot_books_api.import_workbook_bytes(session, xlsx_bytes, "dup.xlsx")
            created_book_id = first_book.id
            task_after, book_after = task_service.import_task_book(session, task_id, voice_task_id=voice_id)
            assert book_after.id == first_book.id
            assert task_after.status == "succeeded"
            assert task_after.book_id == first_book.id

        # 2. Succeeded storyboard task with no linked book_id on VideoProduction must NOT show as failed
        with Session(engine) as session:
            entry = get_production_entry(session, prod_id)
            assert entry["stages"]["excel"]["status"] == "waiting"

        # 3. Cancelled storyboard task must NOT override an explicit manual excel stage status
        with Session(engine) as session:
            prod = session.get(VideoProduction, prod_id)
            task = session.get(StoryboardGenerationTask, task_id)
            assert prod is not None and task is not None
            prod.manual_json = json.dumps({"excel": {"status": "completed", "source": "manual"}})
            task.status = "cancelled"
            session.add(prod)
            session.add(task)
            session.commit()
            entry_manual = get_production_entry(session, prod_id)
            assert entry_manual["stages"]["excel"]["status"] == "completed"
            assert entry_manual["stages"]["excel"]["source"] == "manual"

        # 4. retry_task(resume=True) after a max_batches smoke test clears max_batches
        with Session(engine) as session:
            retried = task_service.retry_task(session, task_id, resume=True)
            assert retried.status == "queued"
            assert "max_batches" not in json.loads(retried.options_json)
    finally:
        with Session(engine) as session:
            if session.get(VideoProduction, prod_id) is not None:
                delete_production(session, prod_id)
            task_row = session.get(StoryboardGenerationTask, task_id)
            if task_row:
                session.delete(task_row)
            session.commit()
        if created_book_id:
            TestClient(app).delete(f"/api/shot-books/{created_book_id}?terminate_tasks=true")
        with Session(engine) as session:
            voice_row = session.get(VoiceGenerationTask, voice_id)
            if voice_row:
                session.delete(voice_row)
            profile_row = session.get(VoiceProfile, "vp-dup-test")
            if profile_row:
                session.delete(profile_row)
            session.commit()


def test_continuity_fields_layered_prompts_and_static_camera_gates(tmp_path: Path):
    from app.services.local_ai_cli.stage1_validator import validate_stage1_file
    from app.services.storyboard_generator.models import AuthoredShot
    from app.services.storyboard_generator.prompts import build_batch_user_prompt, build_system_prompt
    from app.services.storyboard_generator.qa import validate_episode, validate_shot

    sample = _sample_stage1_dict()
    sample["mini_sequences"][0].update(
        {
            "location_anchor": "Tel Dan Area A basalt gate plaza trench",
            "time_and_weather": "Mid-morning dry Mediterranean sun, 45-degree directional light",
            "color_anchor": "Sun-bleached limestone, dark basalt, khaki shade canvas",
            "visual_progression": "MACRO fragment -> MS excavation grid",
            "era_mode": "MODERN_FIELD_EXCAVATION",
        }
    )
    sample["shots"][0].update(
        {
            "cut_transition": "ESTABLISH",
            "scene_layers": {
                "foreground": "Taut excavation grid cord and wooden metric scale",
                "midground": "Archaeologist brushing basalt inscription grooves",
                "background": "Canvas shade canopy and crew sifting soil buckets",
            },
            "secondary_motion": "Dry morning breeze fluttering the canvas canopy edge and lifting fine dust",
        }
    )
    sample["shots"][1].update(
        {
            "cut_transition": "ACTION_CONTINUATION",
            "camera_behavior": "TRIPOD",
        }
    )

    stage1_path = tmp_path / "stage1_rich.json"
    stage1_path.write_text(json.dumps(sample, ensure_ascii=False), encoding="utf-8")
    master = load_stage1_master(stage1_path)
    batches = plan_batches(master, batch_size=15, routing_mode="hybrid")

    sys_prompt = build_system_prompt(master)
    assert "THREE-LAYER SCENE RICHNESS" in sys_prompt
    assert "LAYERED PHYSICAL MOTION" in sys_prompt
    assert "75–125 words" in sys_prompt

    b0_prompt = build_batch_user_prompt(master, batches[0], prev_tail=None, next_shot=batches[1].shots[0])
    assert "Tel Dan Area A basalt gate plaza trench" in b0_prompt
    assert "Taut excavation grid cord and wooden metric scale" in b0_prompt
    assert "next_shot_preview" in b0_prompt
    assert "ACTION_CONTINUATION" in b0_prompt

    # Concurrent fallback: prev_tail with AuthoredShot=None still passes Stage 1 continuity skeleton
    b1_prompt = build_batch_user_prompt(master, batches[1], prev_tail=[(batches[0].shots[0], None)])
    assert "previous_batch_tail_for_continuity" in b1_prompt
    assert "S000001" in b1_prompt

    # Expanded image_prompt (~115 words) passes QA cleanly
    rich_img = (
        "Wide documentary frame across the shaded Tel Dan basalt gate trench under crisp mid-morning "
        "Mediterranean sunlight. In the immediate foreground, a taut white excavation grid cord and a "
        "weathered wooden metric scale anchor the lower corner beside stacked pottery trays. At midground, "
        "a field archaeologist in a dusty khaki shirt kneels beside an exposed dark basalt wall seam, "
        "guiding a wooden measuring rod along carved grooves while a canvas tool roll rests nearby. "
        "Across the background, two crew members sift ochre earth through a standing wooden screen beneath "
        "a taut khaki canvas shade canopy with dry terraced hills rising under a pale blue sky."
    )
    rich_mot = (
        "Static tripod frame: the archaeologist slides the wooden measuring rod steadily along the "
        "weathered basalt seam while chalk dust lifts from the grooves into the angled morning beam. "
        "Overhead, the khaki canvas shade cloth ripples in a dry breeze as distant crew members shake "
        "a wooden soil screen in steady rhythm through the cut."
    )
    authored_ok = AuthoredShot(
        shot_id="S000002",
        visual_description="【发掘】中景，考古队员测量玄武岩刻痕；前景网格线与标尺，背景筛土队员；上午侧光延续。",
        image_prompt=rich_img,
        negative_prompt="modern text, blurred background",
        motion_prompt=rich_mot,
        review_note="情境重构。",
    )
    assert validate_shot(master.shots[1], authored_ok, master) == []

    # Episode QA warns when >25% of >=10 shots use repetitive stop-ending clichés
    shots_20 = []
    cues_20 = []
    authored_20: dict[str, AuthoredShot] = {}
    for i in range(1, 21):
        sid = f"S{i:06d}"
        cid = f"C{i:06d}"
        cues_20.append({"cue_id": cid, "cue_order": i, "start_ms": (i - 1) * 6000, "end_ms": i * 6000, "text_original": f"Cue {i}"})
        shots_20.append(
            {
                "shot_id": sid,
                "shot_order": i,
                "sequence": 1,
                "chapter": 1,
                "start_ms": (i - 1) * 6000,
                "end_ms": i * 6000,
                "duration_ms": 6000,
                "cue_ids": [cid],
                "visual_source": "generate_image",
                "reuse_shot_id": "",
                "priority": "HERO_HOOK" if (i - 1) * 6000 < 180000 else "STANDARD",
                "shot_size": "MS" if i % 2 else "WS",
                "motion_archetype": "HUMAN_ACTION",
                "camera_behavior": "LATERAL_TRACK",
                "ref_assets": [],
                "hard_anchors": [],
                "review_note": "[HERO_HOOK] note" if (i - 1) * 6000 < 180000 else "note",
            }
        )
        authored_20[sid] = AuthoredShot(
            shot_id=sid,
            visual_description=f"【测试】镜头 {i}。",
            image_prompt=_valid_image_prompt(f"shot-{i}"),
            motion_prompt=(
                f"Field worker adjusts the surveying tripod on line {i} while fine dust drifts across "
                "the limestone blocks in morning sunlight; the lateral track follows smoothly across the "
                "trench edge and then settles."
            ),
            review_note="[HERO_HOOK] note" if (i - 1) * 6000 < 180000 else "note",
        )

    all_moving_path = tmp_path / "all_moving.json"
    all_moving_path.write_text(
        json.dumps(
            {
                "project": {"project_title": "Moving Test"},
                "episode_visual_bible": {"theme": "Test"},
                "assets": [],
                "mini_sequences": [{"chapter": 1, "title": "Seq 1", "first": 1, "last": 20, "start_ms": 0, "end_ms": 120000}],
                "cues": cues_20,
                "shots": shots_20,
            }
        ),
        encoding="utf-8",
    )
    report = validate_stage1_file(all_moving_path)
    assert report["passed"] is False
    assert any("STATIC_CAMERA_RATIO_TOO_LOW" in err for err in report["errors"])
    assert any("CONSECUTIVE_MOVING_CAMERA" in w for w in report["warnings"])

    master_20 = load_stage1_master(all_moving_path)
    ep_issues = validate_episode(master_20, authored_20)
    assert any(i.code == "REPETITIVE_MOTION_STOP_ENDING" for i in ep_issues)


def test_invalid_storyboard_retries_splits_and_resumes(tmp_path, monkeypatch):
    import httpx
    from app.services.storyboard_generator import deepseek_client as ds

    sample = _sample_stage1_dict()
    sample["shots"][1]["priority"] = "HERO_HOOK"
    source = tmp_path / "input.json"
    source.write_text(json.dumps(sample), encoding="utf-8")
    calls = []

    def respond(request):
        prompt = json.loads(request.content)["messages"][1]["content"]
        payload, _ = json.JSONDecoder().raw_decode(prompt[prompt.index("{"):])
        ids = [shot["shot_id"] for shot in payload["shots_to_author"]]
        calls.append(ids)
        shots = [dict(shot_id=key, visual_description="中景，自然光。",
                      image_prompt=_valid_image_prompt(key), motion_prompt=_valid_motion_prompt(key))
                 for key in ids]
        if len(calls) == 1:
            content = '{"shots":[{"image_prompt":broken}]}'
        else:
            if len(calls) == 2:
                assert "Retry:" in prompt
                shots[1] = shots[0]
            content = json.dumps({"shots": shots})
        return httpx.Response(200, json={
            "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
            "usage": {"total_tokens": 12},
        })

    client = ds.DeepSeekClient(api_key="test", retry_count=1)
    monkeypatch.setattr(ds, "_wait_or_cancel", lambda *_: None)
    with httpx.Client(transport=httpx.MockTransport(respond)) as transport:
        monkeypatch.setattr(client, "_get_client", lambda: transport)
        kwargs = dict(work_dir=tmp_path / "work", output_xlsx=tmp_path / "out.xlsx",
                      options=GenerationOptions(max_repair_rounds=0, resume=True), client=client)
        result = run_stage2_and_stage3(source, **kwargs)
        assert result.pro_usage.total_tokens == 48
        run_stage2_and_stage3(source, **kwargs)
    both = ["S000001", "S000002"]
    assert calls == [both, both, both[:1], both[1:]]
