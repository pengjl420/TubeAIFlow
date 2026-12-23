import json
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.services.storyboard_generator.deepseek_client import DeepSeekClient, DeepSeekResponse, TokenUsage
from app.services.storyboard_generator.pipeline import GenerationOptions, run_stage2_and_stage3


def test_legacy_deepseek_settings_triple_is_migrated():
    migrated = Settings.model_validate(
        {
            "deepseek_timeout_seconds": 60.0,
            "deepseek_max_tokens": 8192,
            "deepseek_retry_count": 1,
        }
    )
    assert migrated.deepseek_timeout_seconds == 240.0
    assert migrated.deepseek_max_tokens == 16384
    assert migrated.deepseek_retry_count == 2


def test_explicit_custom_deepseek_settings_are_preserved():
    custom = Settings.model_validate(
        {
            "deepseek_timeout_seconds": 60.0,
            "deepseek_max_tokens": 16384,
            "deepseek_retry_count": 1,
        }
    )
    assert custom.deepseek_timeout_seconds == 60.0
    assert custom.deepseek_max_tokens == 16384
    assert custom.deepseek_retry_count == 1


def test_deepseek_client_sse_streaming_parses_reasoning_content_and_usage(monkeypatch):
    captured_payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_payloads.append(json.loads(request.content.decode("utf-8")))
        sse_body = "\n".join(
            [
                ": keep-alive",
                "",
                'data: {"model":"deepseek-v4-pro","choices":[{"delta":{"reasoning_content":"step 1 "}}]}',
                'data: {"model":"deepseek-v4-pro","choices":[{"delta":{"reasoning_content":"step 2"}}]}',
                'data: {"model":"deepseek-v4-pro","choices":[{"delta":{"content":"{\\"shots\\":"}}]}',
                'data: {"model":"deepseek-v4-pro","choices":[{"delta":{"content":" [{\\"shot_id\\":\\"S000001\\"}]}"}}]}',
                'data: {"model":"deepseek-v4-pro","choices":[{"delta":{},"finish_reason":"stop"}]}',
                'data: {"model":"deepseek-v4-pro","choices":[],"usage":{"prompt_tokens":100,"completion_tokens":50,"total_tokens":150,"prompt_cache_hit_tokens":80,"prompt_cache_miss_tokens":20}}',
                "data: [DONE]",
                "",
            ]
        )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream; charset=utf-8"},
            content=sse_body.encode("utf-8"),
        )

    transport = httpx.MockTransport(handler)
    real_client = httpx.Client

    def patched_client(*args, **kwargs):
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", patched_client)

    client = DeepSeekClient(api_key="sk-test", timeout_seconds=120.0, max_tokens=16384, retry_count=1)
    resp = client.chat_json(
        model="deepseek-v4-pro",
        system_prompt="sys",
        user_prompt="usr",
        max_tokens=32768,
    )

    assert captured_payloads[0]["stream"] is True
    assert captured_payloads[0]["stream_options"] == {"include_usage": True}
    assert captured_payloads[0]["max_tokens"] == 32768
    assert resp.model == "deepseek-v4-pro"
    assert resp.data == {"shots": [{"shot_id": "S000001"}]}
    assert resp.usage.prompt_tokens == 100
    assert resp.usage.completion_tokens == 50
    assert resp.usage.prompt_cache_hit_tokens == 80


def test_deepseek_client_length_truncation_doubles_up_to_65536(monkeypatch):
    seen_max_tokens: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_max_tokens.append(body["max_tokens"])
        if len(seen_max_tokens) == 1:
            sse_body = "\n".join(
                [
                    'data: {"model":"deepseek-v4-pro","choices":[{"delta":{"reasoning_content":"long thought"}}]}',
                    'data: {"model":"deepseek-v4-pro","choices":[{"delta":{"content":"{\\"shots\\": ["},"finish_reason":"length"}]}',
                    "data: [DONE]",
                ]
            )
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=sse_body.encode("utf-8"),
            )
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={
                "model": "deepseek-v4-pro",
                "choices": [{"finish_reason": "stop", "message": {"content": '{"shots": []}'}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )

    transport = httpx.MockTransport(handler)
    real_client = httpx.Client

    def patched_client(*args, **kwargs):
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", patched_client)

    client = DeepSeekClient(api_key="sk-test", timeout_seconds=120.0, max_tokens=32768, retry_count=1)
    resp = client.chat_json(model="deepseek-v4-pro", system_prompt="sys", user_prompt="usr", max_tokens=32768)

    assert seen_max_tokens == [32768, 65536]
    assert resp.data == {"shots": []}


def test_deepseek_client_retries_on_read_timeout(monkeypatch):
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ReadTimeout("The read operation timed out")
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=b'data: {"choices":[{"delta":{"content":"{\\"ok\\":true}"},"finish_reason":"stop"}]}\ndata: [DONE]\n',
        )

    transport = httpx.MockTransport(handler)
    real_client = httpx.Client

    def patched_client(*args, **kwargs):
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", patched_client)
    monkeypatch.setattr("app.services.storyboard_generator.deepseek_client.time.sleep", lambda _s: None)

    client = DeepSeekClient(api_key="sk-test", timeout_seconds=60.0, retry_count=2)
    resp = client.chat_json(model="deepseek-v4-pro", system_prompt="sys", user_prompt="usr")
    assert attempts == 2
    assert resp.data == {"ok": True}


def test_pipeline_keeps_pro_max_tokens_floor_when_options_max_tokens_is_set(tmp_path: Path):
    stage1_data = {
        "episode_visual_bible": {"enigma": "t", "palette": "p", "guardrails": "g", "direction": "d"},
        "assets": [],
        "mini_sequences": [
            {"chapter": 1, "title": "Intro", "first": 1, "last": 1, "start_ms": 0, "end_ms": 5000},
            {"chapter": 2, "title": "Body", "first": 2, "last": 2, "start_ms": 185000, "end_ms": 190000},
        ],
        "shots": [
            {
                "shot_id": "S000001",
                "shot_order": 1,
                "sequence": 1,
                "chapter": 1,
                "start_ms": 0,
                "end_ms": 5000,
                "duration_ms": 5000,
                "cue_ids": [1],
                "visual_source": "generate_image",
                "reuse_shot_id": "",
                "priority": "HERO_HOOK",
                "shot_size": "MS",
                "category": "A",
                "motion_archetype": "DELIBERATE_STILLNESS",
                "camera_behavior": "LOCKED",
                "ref_assets": [],
                "hard_anchors": [],
                "anchor_context": "a",
                "review_note": "[HERO_HOOK] x",
            },
            {
                "shot_id": "S000002",
                "shot_order": 2,
                "sequence": 2,
                "chapter": 2,
                "start_ms": 185000,
                "end_ms": 190000,
                "duration_ms": 5000,
                "cue_ids": [2],
                "visual_source": "generate_image",
                "reuse_shot_id": "",
                "priority": "STANDARD",
                "shot_size": "MS",
                "category": "A",
                "motion_archetype": "DELIBERATE_STILLNESS",
                "camera_behavior": "LOCKED",
                "ref_assets": [],
                "hard_anchors": [],
                "anchor_context": "b",
                "review_note": "y",
            },
        ],
        "cues": [
            {"cue_id": 1, "start_ms": 0, "end_ms": 5000, "text_original": "a"},
            {"cue_id": 2, "start_ms": 185000, "end_ms": 190000, "text_original": "b"},
        ],
    }
    stage1_path = tmp_path / "stage1.json"
    stage1_path.write_text(json.dumps(stage1_data), encoding="utf-8")

    recorded: list[tuple[str, int | None]] = []

    class _RecorderClient:
        def chat_json(self, *, model: str, system_prompt: str, user_prompt: str, temperature: float = 0.7, max_tokens=None):
            recorded.append((model, max_tokens))
            shot_id = "S000001" if model == "deepseek-v4-pro" else "S000002"
            return DeepSeekResponse(
                data={
                    "shots": [
                        {
                            "shot_id": shot_id,
                            "visual_description": "【档案】中景；静物；自然光。",
                            "image_prompt": "A weathered archive table.",
                            "negative_prompt": "",
                            "motion_prompt": "Hold the frame completely still on the weathered archive table while faint dust drifts softly across a muted shaft of window light, keeping the locked camera steady until the shot settles quietly.",
                            "ref_usage_notes": {},
                            "review_note": "[HERO_HOOK] x" if shot_id == "S000001" else "y",
                        }
                    ]
                },
                model=model,
                usage=TokenUsage(),
                elapsed_ms=10,
            )

    run_stage2_and_stage3(
        stage1_path,
        work_dir=tmp_path / "work",
        output_xlsx=tmp_path / "out.xlsx",
        options=GenerationOptions(
            routing_mode="hybrid",
            max_tokens=8192,
            max_repair_rounds=0,
            pro_model="deepseek-v4-pro",
            flash_model="deepseek-flash",
        ),
        client=_RecorderClient(),
    )

    assert recorded == [
        ("deepseek-v4-pro", 32768),
        ("deepseek-flash", 8192),
    ]


def test_local_json_repairs_preserve_prompt_text():
    from app.services.storyboard_generator.deepseek_client import _parse_json_object

    raw = '{"shots":[{"image_prompt":"sign reading "OPEN" today" "shot_id":"S1",},]}'
    assert _parse_json_object(raw) == {"shots": [{"image_prompt": 'sign reading "OPEN" today', "shot_id": "S1"}]}
    for invalid in ('{"shots":[{"shot_id":"S1"}', '{"shots":[],"shots":[]}', '{"shots":}'):
        with pytest.raises(ValueError):
            _parse_json_object(invalid)


def test_broken_sse_chunk_is_never_skipped():
    from app.services.storyboard_generator.deepseek_client import _read_sse_response

    response = httpx.Response(200, text="data: {broken}\n\ndata: [DONE]\n")
    with pytest.raises(ValueError, match="流式"):
        _read_sse_response(response, model="test", cancel_event=None)
