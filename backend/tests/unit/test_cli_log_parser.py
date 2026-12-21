"""Unit tests for local AI CLI & DeepSeek structured execution view parser."""

from __future__ import annotations

import json
from pathlib import Path

from app.services.local_ai_cli.log_parser import (
    build_execution_view,
    summarize_cli_stream_line,
)


def test_summarize_cli_stream_line_filters_noise_and_keeps_highlights() -> None:
    assert summarize_cli_stream_line('{"type":"thread.started","thread_id":"t-1"}') is None
    assert summarize_cli_stream_line('{"type":"turn.started"}') is None
    assert summarize_cli_stream_line('{"type":"item.started","item":{"id":"i1","type":"tool_call","tool":"exec"}}') is None

    agent_line = json.dumps(
        {
            "type": "item.completed",
            "item": {"id": "i2", "type": "agent_message", "text": "Plan ready for 235 shots.\nDetails here."},
        }
    )
    assert summarize_cli_stream_line(agent_line) == "[CLI_AGENT] Plan ready for 235 shots."

    cmd_line = json.dumps(
        {
            "type": "item.started",
            "item": {
                "id": "i3",
                "type": "command_execution",
                "command": '/bin/zsh -lc "python3 /tmp/qc32.py"',
            },
        }
    )
    assert summarize_cli_stream_line(cmd_line) == "[CLI_CMD] python3 /tmp/qc32.py"


def test_build_execution_view_parses_full_cli_log_and_deepseek_batches(tmp_path: Path) -> None:
    cli_log = tmp_path / "cli_output.log"
    cli_log.write_text(
        "\n".join(
            [
                "[ERR] WARNING: This thread is configured to ask a human for approval. `codex exec` runs non-interactively.",
                "[ERR] - To review requests yourself, run this turn from the TUI.",
                '[OUT] {"type":"thread.started","thread_id":"01a296d2"}',
                '[OUT] {"type":"turn.started"}',
                '[OUT] {"type":"error","message":"Reconnecting... 2/5 (request timed out)"}',
                '[OUT] {"type":"error","message":"Reconnecting... 3/5 (request timed out)"}',
                '[OUT] {"type":"item.completed","item":{"id":"item_0","type":"error","message":"Falling back from WebSockets to HTTPS transport. request timed out","severity":"warning"}}',
                '[OUT] {"type":"item.completed","item":{"id":"item_1","type":"agent_message","text":"I will inspect the staged files and build the Stage 1 plan.","phase":"commentary"}}',
                '[OUT] {"type":"item.started","item":{"id":"item_2","type":"tool_call","tool":"exec"}}',
                '[OUT] {"type":"item.started","item":{"id":"item_3","type":"command_execution","command":"/bin/zsh -lc \\"python3 /tmp/qc32.py\\""}}',
                '[OUT] {"type":"item.completed","item":{"id":"item_3","type":"command_execution","command":"/bin/zsh -lc \\"python3 /tmp/qc32.py\\"","aggregated_output":"ok 497 cues","exit_code":0,"status":"completed"}}',
                '[OUT] {"type":"item.completed","item":{"id":"item_2","type":"tool_call","tool":"exec"}}',
                '[OUT] {"type":"turn.completed","usage":{"input_tokens":564521,"cached_input_tokens":534937,"output_tokens":8410,"reasoning_output_tokens":212}}',
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    logs = [
        "[STAGE1_QUEUED] 已创建本地 CLI 分镜策划任务",
        "[STAGE1_START] 本地 CLI Worker（codex）开始生成 stage1_master.json…",
        "[STAGE1_DONE] stage1_master.json 校验通过（镜头=235，字幕=497，资产=12，耗时=548.48s）",
        "[QUEUED] 已开启自动继续，转入 DeepSeek 分镜生成队列（共 21 批）",
        "[START] 后台 Worker 开始执行 DeepSeek 分镜设计…",
        "[START] batch_01 (S000001–S000008, 8 镜) -> PRO (deepseek-v4-pro)",
    ]

    view = build_execution_view(
        task_status="running",
        stage1_provider="codex",
        logs=logs,
        cli_log_path=cli_log,
        stage1_attempts=1,
        completed_batches=0,
        total_batches=21,
    )

    s1_events = view["stage1"]["events"]
    kinds = [ev["kind"] for ev in s1_events]
    assert "notice" in kinds
    assert "warning" in kinds
    assert "agent" in kinds
    assert "command" in kinds

    # Consecutive reconnects + HTTPS fallback merged into a single warning item
    warnings = [ev for ev in s1_events if ev["kind"] == "warning"]
    assert len(warnings) == 1
    assert "HTTPS" in warnings[0]["title"]

    # Command start/complete merged into one command event with output and exit_code
    commands = [ev for ev in s1_events if ev["kind"] == "command"]
    assert len(commands) == 1
    assert commands[0]["status"] == "done"
    assert commands[0]["exit_code"] == 0
    assert "ok 497 cues" in commands[0]["output"]

    # Usage stats extracted
    usage = view["stage1"]["stats"]["usage"]
    assert usage == {
        "input_tokens": 564521,
        "cached_input_tokens": 534937,
        "output_tokens": 8410,
        "reasoning_output_tokens": 212,
    }

    # DeepSeek active batch extracted
    active_batches = view["deepseek"]["active_batches"]
    assert len(active_batches) == 1
    assert active_batches[0]["batch_id"] == "batch_01"
    assert active_batches[0]["tier"] == "pro"
    assert "batch_01" in view["deepseek"]["current_activity"]["label"]


def test_build_execution_view_recovers_truncated_legacy_logs() -> None:
    logs = [
        "[STAGE1_START] 本地 CLI Worker（codex）开始生成 stage1_master.json…",
        '{"type":"item.completed","item":{"id":"item_14","type":"agent_message","text":"The SRT runs 30:55.172 and contains 497 cues. I found a 235-shot layout',
        '{"type":"item.started","item":{"id":"item_16","type":"command_execution","command":"/bin/zsh -lc \\"python3 /tmp/build32.py',
    ]

    view = build_execution_view(
        task_status="stage1_running",
        stage1_provider="codex",
        logs=logs,
        cli_log_path=None,
        stage1_attempts=1,
    )

    s1_events = view["stage1"]["events"]
    agents = [ev for ev in s1_events if ev["kind"] == "agent"]
    assert len(agents) == 1
    assert "497 cues" in agents[0]["text"]
    assert view["stage1"]["current_activity"]["kind"] == "command"
