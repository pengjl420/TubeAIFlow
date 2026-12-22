"""Structured log & event parser for local AI CLI (Stage 1) and DeepSeek (Stage 2/3)."""

from __future__ import annotations

from collections import OrderedDict
import copy
import json
import re
import threading
from pathlib import Path
from typing import Any

_MAX_CLI_LOG_READ_BYTES = 8 * 1024 * 1024
_CLI_LOG_PARSE_CACHE_MAX = 32
_CLI_LOG_PARSE_CACHE_LOCK = threading.Lock()
_CLI_LOG_PARSE_CACHE: OrderedDict[
    tuple[str, int, int], tuple[list[dict[str, Any]], dict[str, Any]]
] = OrderedDict()


def _read_cli_log_lines_bounded(path: Path) -> list[str]:
    with path.open("rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        if size > _MAX_CLI_LOG_READ_BYTES:
            fh.seek(size - _MAX_CLI_LOG_READ_BYTES)
            chunk = fh.read(_MAX_CLI_LOG_READ_BYTES)
            # Drop potentially partial first line after mid-file seek
            nl = chunk.find(b"\n")
            if nl != -1:
                chunk = chunk[nl + 1 :]
        else:
            fh.seek(0)
            chunk = fh.read()
    return chunk.decode("utf-8", errors="replace").splitlines()


def _parse_cli_log_file_cached(
    cli_log_path: Path, fallback_raw: list[str]
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    try:
        st = cli_log_path.stat()
        key = (str(cli_log_path), st.st_mtime_ns, st.st_size)
    except OSError:
        return _parse_cli_raw_lines(fallback_raw)

    with _CLI_LOG_PARSE_CACHE_LOCK:
        cached = _CLI_LOG_PARSE_CACHE.get(key)
        if cached is not None:
            _CLI_LOG_PARSE_CACHE.move_to_end(key)
            return copy.deepcopy(cached[0]), copy.deepcopy(cached[1])

    try:
        raw_source = _read_cli_log_lines_bounded(cli_log_path)
    except OSError:
        return _parse_cli_raw_lines(fallback_raw)

    parsed = _parse_cli_raw_lines(raw_source)
    with _CLI_LOG_PARSE_CACHE_LOCK:
        _CLI_LOG_PARSE_CACHE[key] = (copy.deepcopy(parsed[0]), copy.deepcopy(parsed[1]))
        _CLI_LOG_PARSE_CACHE.move_to_end(key)
        while len(_CLI_LOG_PARSE_CACHE) > _CLI_LOG_PARSE_CACHE_MAX:
            _CLI_LOG_PARSE_CACHE.popitem(last=False)
    return parsed


_STAGE1_PREFIXES = (
    "[STAGE1_QUEUED]",
    "[STAGE1_START]",
    "[STAGE1_DONE]",
    "[STAGE1_READY]",
    "[STAGE1_ERROR]",
    "[codex]",
    "[antigravity]",
    "[校验未通过]",
)

_APPROVAL_WARNING_MARKERS = (
    "This thread is configured to ask a human for approval.",
    "To review requests yourself, run this turn from the TUI.",
    "To change the thread's saved reviewer",
    "To disable approval prompts for this and future turns",
)

_RECONNECT_RE = re.compile(r"Reconnecting\.{0,3}\s*(\d+)\s*/\s*(\d+)(?:\s*\(([^)]+)\))?", re.IGNORECASE)
_BATCH_START_RE = re.compile(
    r"^\[START\]\s+(batch_\w+)\s+\(([^,]+),\s*(\d+)\s*镜\)\s*->\s*(PRO|FLASH)\s*\(([^)]+)\)",
    re.IGNORECASE,
)
_BATCH_DONE_RE = re.compile(
    r"^\[(DONE|RESUME)\]\s+(batch_\w+)\b(.*)$",
    re.IGNORECASE,
)
_BATCH_REPAIR_RE = re.compile(
    r"^\[REPAIR[^\]]*\]\s*(.*)$",
    re.IGNORECASE,
)


def summarize_cli_stream_line(raw_line: str) -> str | None:
    """Convert a raw CLI stdout/stderr line into a concise readable log line for task.logs_json.

    Returns None for noisy structural events (e.g. tool_call start/end wrappers) so logs_json
    stays clean and informative even without reading cli_output.log.
    """
    text = (raw_line or "").strip()
    if not text:
        return None

    if text.startswith("{"):
        try:
            event = json.loads(text)
        except json.JSONDecodeError:
            return text[:320]
        if not isinstance(event, dict):
            return text[:320]

        ev_type = str(event.get("type") or "")
        if ev_type in ("thread.started", "turn.started"):
            return None
        if ev_type == "error":
            msg = str(event.get("message") or "").strip()
            return f"[CLI_WARN] {msg}" if msg else None
        if ev_type == "turn.completed":
            usage = event.get("usage")
            if isinstance(usage, dict):
                try:
                    inp = int(usage.get("input_tokens") or 0)
                    cached = int(usage.get("cached_input_tokens") or 0)
                    out = int(usage.get("output_tokens") or 0)
                except (TypeError, ValueError):
                    return None
                return f"[CLI_USAGE] input={inp}, cached={cached}, output={out}"
            return None
        if ev_type in ("item.started", "item.completed"):
            item = event.get("item")
            if not isinstance(item, dict):
                return None
            item_type = str(item.get("type") or "")
            if item_type == "tool_call":
                return None
            if item_type == "agent_message" and ev_type == "item.completed":
                msg = str(item.get("text") or "").strip()
                if not msg:
                    return None
                first_line = msg.splitlines()[0].strip()
                return f"[CLI_AGENT] {first_line[:360]}"
            if item_type == "error" and ev_type == "item.completed":
                msg = str(item.get("message") or "").strip()
                return f"[CLI_WARN] {msg[:320]}" if msg else None
            if item_type == "command_execution":
                if ev_type == "item.started":
                    cmd = _summarize_command(str(item.get("command") or ""))
                    return f"[CLI_CMD] {cmd}"
                return None
            return None

    # Keep non-JSON plain lines concise
    return text[:320]


def _summarize_command(command: str) -> str:
    """Produce a short, human-readable summary of a shell command string."""
    raw = (command or "").strip()
    if not raw:
        return "执行本地命令"
    # Strip leading /bin/zsh -lc "..." or bash -lc '...'
    stripped = re.sub(r"^/(?:usr/)?bin/(?:z?sh|bash)\s+-[a-z]*c\s+", "", raw).strip()
    if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in ("'", '"'):
        stripped = stripped[1:-1]
    stripped = stripped.replace("\\n", "\n")
    first_line = next((ln.strip() for ln in stripped.splitlines() if ln.strip()), stripped)
    first_line = re.sub(r"\s+", " ", first_line)
    if len(first_line) > 110:
        return first_line[:107] + "…"
    return first_line


def _is_stage1_log(line: str) -> bool:
    if any(line.startswith(prefix) for prefix in _STAGE1_PREFIXES):
        return True
    if line.startswith(("[CLI_", "WARNING:", "- To ", "{")):
        return True
    return False


def _parse_cli_raw_lines(raw_lines: list[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Parse full raw lines from cli_output.log (or fallback JSONL lines from task.logs)."""
    events: list[dict[str, Any]] = []
    cmd_index_by_id: dict[str, int] = {}
    approval_lines: list[str] = []
    reconnect_count = 0
    command_count = 0
    agent_message_count = 0
    usage_total: dict[str, int] | None = None

    def _flush_approval_notice() -> None:
        nonlocal approval_lines
        if not approval_lines:
            return
        events.append(
            {
                "id": f"notice_{len(events)}",
                "kind": "notice",
                "status": "info",
                "title": "Codex 非交互模式提示",
                "text": "\n".join(approval_lines),
                "output": "",
                "exit_code": None,
                "meta": {"collapsed_by_default": True},
            }
        )
        approval_lines = []

    def _push_reconnect(message: str, current: int | None = None, total: int | None = None, reason: str = "") -> None:
        nonlocal reconnect_count
        reconnect_count += 1
        # Merge consecutive reconnect warnings into one updating card
        if events and events[-1]["kind"] == "warning" and events[-1].get("meta", {}).get("warning_type") == "reconnect":
            prev = events[-1]
            prev_meta = prev["meta"]
            prev_meta["attempts"] = max(prev_meta.get("attempts", 1), current or (prev_meta.get("attempts", 1) + 1))
            if total:
                prev_meta["total"] = total
            if reason:
                prev_meta["reason"] = reason
            label_ratio = f"{prev_meta['attempts']}/{prev_meta['total']}" if prev_meta.get("total") else f"{prev_meta['attempts']} 次"
            prev["title"] = f"网络超时重连（{label_ratio}）"
            prev["text"] = message
            return

        label_ratio = f"{current}/{total}" if (current and total) else "重试中"
        events.append(
            {
                "id": f"warn_reconnect_{len(events)}",
                "kind": "warning",
                "status": "warning",
                "title": f"网络超时重连（{label_ratio}）",
                "text": message,
                "output": "",
                "exit_code": None,
                "meta": {
                    "warning_type": "reconnect",
                    "attempts": current or 1,
                    "total": total,
                    "reason": reason,
                },
            }
        )

    for raw in raw_lines:
        line = raw.rstrip("\r\n")
        if line.startswith("[OUT] ") or line.startswith("[ERR] "):
            line = line[6:]
        text = line.strip()
        if not text:
            continue

        if any(marker in text for marker in _APPROVAL_WARNING_MARKERS):
            approval_lines.append(text)
            continue

        # Try JSONL event
        if text.startswith("{"):
            try:
                ev = json.loads(text)
            except json.JSONDecodeError:
                # Truncated JSONL from legacy logs_json: try best-effort regex extraction
                ev = _recover_truncated_json_event(text)
            if isinstance(ev, dict):
                _flush_approval_notice()
                ev_type = str(ev.get("type") or "")
                if ev_type in ("thread.started", "turn.started"):
                    cmd_index_by_id.clear()
                    continue
                if ev_type == "error":
                    msg = str(ev.get("message") or "").strip()
                    m = _RECONNECT_RE.search(msg)
                    if m:
                        _push_reconnect(msg, int(m.group(1)), int(m.group(2)), m.group(3) or "")
                    elif msg:
                        events.append(
                            {
                                "id": f"err_{len(events)}",
                                "kind": "error",
                                "status": "error",
                                "title": "CLI 错误",
                                "text": msg,
                                "output": "",
                                "exit_code": None,
                                "meta": {},
                            }
                        )
                    continue
                if ev_type == "turn.completed":
                    usage = ev.get("usage")
                    if isinstance(usage, dict):
                        if usage_total is None:
                            usage_total = {
                                "input_tokens": 0,
                                "cached_input_tokens": 0,
                                "output_tokens": 0,
                                "reasoning_output_tokens": 0,
                            }
                        usage_total["input_tokens"] += int(usage.get("input_tokens") or 0)
                        usage_total["cached_input_tokens"] += int(usage.get("cached_input_tokens") or 0)
                        usage_total["output_tokens"] += int(usage.get("output_tokens") or 0)
                        usage_total["reasoning_output_tokens"] += int(usage.get("reasoning_output_tokens") or 0)
                    continue
                if ev_type in ("item.started", "item.completed"):
                    item = ev.get("item")
                    if not isinstance(item, dict):
                        continue
                    item_type = str(item.get("type") or "")
                    item_id = str(item.get("id") or f"item_{len(events)}")

                    if item_type == "tool_call":
                        continue

                    if item_type == "agent_message":
                        if ev_type != "item.completed":
                            continue
                        msg = str(item.get("text") or "").strip()
                        if not msg:
                            continue
                        agent_message_count += 1
                        events.append(
                            {
                                "id": item_id,
                                "kind": "agent",
                                "status": "done",
                                "title": "助手进展汇报",
                                "text": msg,
                                "output": "",
                                "exit_code": None,
                                "meta": {"phase": item.get("phase") or ""},
                            }
                        )
                        continue

                    if item_type == "error":
                        msg = str(item.get("message") or "").strip()
                        severity = str(item.get("severity") or "warning").lower()
                        if "Falling back from WebSockets to HTTPS" in msg:
                            if (
                                events
                                and events[-1]["kind"] == "warning"
                                and events[-1].get("meta", {}).get("warning_type") == "reconnect"
                            ):
                                events[-1]["title"] += " → 已切换 HTTPS 传输"
                                events[-1]["text"] = msg
                                events[-1]["meta"]["fallback"] = "https"
                                continue
                        events.append(
                            {
                                "id": item_id,
                                "kind": "warning" if severity == "warning" else "error",
                                "status": "warning" if severity == "warning" else "error",
                                "title": "传输降级提示" if "Falling back" in msg else "CLI 警告",
                                "text": msg,
                                "output": "",
                                "exit_code": None,
                                "meta": {"severity": severity},
                            }
                        )
                        continue

                    if item_type == "command_execution":
                        cmd_full = str(item.get("command") or "")
                        cmd_summary = _summarize_command(cmd_full)
                        output_text = str(item.get("aggregated_output") or "").strip()
                        exit_code = item.get("exit_code")
                        is_done = ev_type == "item.completed" or str(item.get("status") or "") == "completed"
                        cmd_status = "running"
                        if is_done:
                            cmd_status = "error" if (exit_code is not None and exit_code != 0) else "done"

                        if item_id in cmd_index_by_id:
                            target = events[cmd_index_by_id[item_id]]
                            target["status"] = cmd_status
                            if cmd_full:
                                target["text"] = cmd_full[:2000]
                                target["title"] = cmd_summary
                            if output_text:
                                target["output"] = output_text[:1500]
                            target["exit_code"] = exit_code
                        else:
                            command_count += 1
                            cmd_index_by_id[item_id] = len(events)
                            events.append(
                                {
                                    "id": item_id,
                                    "kind": "command",
                                    "status": cmd_status,
                                    "title": cmd_summary,
                                    "text": cmd_full[:2000],
                                    "output": output_text[:1500],
                                    "exit_code": exit_code,
                                    "meta": {"index": command_count},
                                }
                            )
                        continue
                continue

        # Non-JSON plain lines from CLI output
        if text.startswith("[CLI_AGENT] "):
            _flush_approval_notice()
            agent_message_count += 1
            events.append(
                {
                    "id": f"agent_{len(events)}",
                    "kind": "agent",
                    "status": "done",
                    "title": "助手进展汇报",
                    "text": text[12:].strip(),
                    "output": "",
                    "exit_code": None,
                    "meta": {},
                }
            )
            continue
        if text.startswith("[CLI_CMD] "):
            _flush_approval_notice()
            command_count += 1
            events.append(
                {
                    "id": f"cmd_{len(events)}",
                    "kind": "command",
                    "status": "done",
                    "title": text[10:].strip(),
                    "text": text[10:].strip(),
                    "output": "",
                    "exit_code": None,
                    "meta": {"index": command_count},
                }
            )
            continue
        if text.startswith("[CLI_WARN] "):
            _flush_approval_notice()
            msg = text[11:].strip()
            m = _RECONNECT_RE.search(msg)
            if m:
                _push_reconnect(msg, int(m.group(1)), int(m.group(2)), m.group(3) or "")
            else:
                events.append(
                    {
                        "id": f"warn_{len(events)}",
                        "kind": "warning",
                        "status": "warning",
                        "title": "CLI 警告",
                        "text": msg,
                        "output": "",
                        "exit_code": None,
                        "meta": {},
                    }
                )
            continue
        if text.startswith("[CLI_USAGE] "):
            continue

    _flush_approval_notice()

    stats = {
        "command_count": command_count,
        "agent_message_count": agent_message_count,
        "reconnect_count": reconnect_count,
        "usage": usage_total,
    }
    return events, stats


def _recover_truncated_json_event(text: str) -> dict[str, Any] | None:
    """Best-effort recovery for legacy logs_json lines truncated at 260 chars."""
    if '"type":"tool_call"' in text:
        return {"type": "item.completed", "item": {"type": "tool_call"}}
    if '"type":"agent_message"' in text:
        m = re.search(r'"text":"((?:[^"\\]|\\.)*)', text)
        if m:
            raw_msg = m.group(1)
            try:
                decoded = json.loads(f'"{raw_msg}"')
            except json.JSONDecodeError:
                decoded = raw_msg.replace("\\n", "\n")
            return {
                "type": "item.completed",
                "item": {
                    "id": _extract_item_id(text),
                    "type": "agent_message",
                    "text": decoded,
                },
            }
    if '"type":"command_execution"' in text:
        ev_type = "item.completed" if '"type":"item.completed"' in text else "item.started"
        m = re.search(r'"command":"((?:[^"\\]|\\.)*)', text)
        cmd = ""
        if m:
            try:
                cmd = json.loads(f'"{m.group(1)}"')
            except json.JSONDecodeError:
                cmd = m.group(1)
        return {
            "type": ev_type,
            "item": {
                "id": _extract_item_id(text),
                "type": "command_execution",
                "command": cmd,
                "status": "completed" if ev_type == "item.completed" else "in_progress",
            },
        }
    return None


def _extract_item_id(text: str) -> str:
    m = re.search(r'"id":"([^"]+)"', text)
    return m.group(1) if m else ""


def _parse_deepseek_logs(lines: list[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse Stage 2/3 DeepSeek logs into structured events and active batch list."""
    events: list[dict[str, Any]] = []
    batch_state: dict[str, dict[str, Any]] = {}
    batch_order: list[str] = []

    for idx, raw in enumerate(lines):
        text = raw.strip()
        if not text:
            continue

        m_start = _BATCH_START_RE.match(text)
        if m_start:
            batch_id, shot_range, shot_count, tier, model = m_start.groups()
            info = {
                "batch_id": batch_id,
                "shot_range": shot_range.strip(),
                "shot_count": int(shot_count),
                "tier": tier.lower(),
                "model": model.strip(),
                "status": "running",
            }
            batch_state[batch_id] = info
            if batch_id not in batch_order:
                batch_order.append(batch_id)
            events.append(
                {
                    "id": f"ds_start_{batch_id}_{idx}",
                    "kind": "batch",
                    "status": "running",
                    "title": f"{batch_id}（{shot_range.strip()}，{shot_count} 镜）",
                    "text": text,
                    "meta": info,
                }
            )
            continue

        m_done = _BATCH_DONE_RE.match(text)
        if m_done:
            tag, batch_id, rest = m_done.groups()
            info = batch_state.get(batch_id, {"batch_id": batch_id, "tier": "", "model": "", "shot_range": "", "shot_count": 0})
            info["status"] = "done"
            batch_state[batch_id] = info
            # Update matching running event if present
            updated = False
            for ev in reversed(events):
                if ev["kind"] == "batch" and ev.get("meta", {}).get("batch_id") == batch_id and ev["status"] == "running":
                    ev["status"] = "done"
                    ev["text"] = text
                    if rest.strip():
                        ev["meta"] = {**ev["meta"], "status": "done", "summary": rest.strip()}
                    updated = True
                    break
            if not updated:
                events.append(
                    {
                        "id": f"ds_done_{batch_id}_{idx}",
                        "kind": "batch",
                        "status": "done",
                        "title": f"{batch_id}（{'复用断点' if tag.upper() == 'RESUME' else '已完成'}）",
                        "text": text,
                        "meta": {**info, "status": "done"},
                    }
                )
            continue

        if text.startswith(("[ERROR]", "[FAIL]")):
            events.append(
                {
                    "id": f"ds_err_{idx}",
                    "kind": "error",
                    "status": "error",
                    "title": "执行异常",
                    "text": text,
                    "meta": {},
                }
            )
        elif text.startswith(("[WARN]", "[WAIT]", "[RECOVER]")):
            events.append(
                {
                    "id": f"ds_warn_{idx}",
                    "kind": "warning",
                    "status": "warning",
                    "title": "告警 / 等待提示",
                    "text": text,
                    "meta": {},
                }
            )
        elif _BATCH_REPAIR_RE.match(text):
            events.append(
                {
                    "id": f"ds_repair_{idx}",
                    "kind": "warning",
                    "status": "warning",
                    "title": "QA 自动修复",
                    "text": text,
                    "meta": {},
                }
            )
        elif text.startswith(("[QUEUED]", "[START]", "[FINISH]", "[IMPORT]", "[SCHEDULE]", "[RETRY]", "[CANCEL]", "[CANCELLED]")):
            status = "done" if text.startswith(("[FINISH]", "[IMPORT]")) else "info"
            if text.startswith(("[CANCEL]", "[CANCELLED]")):
                status = "warning"
            events.append(
                {
                    "id": f"ds_ms_{idx}",
                    "kind": "milestone",
                    "status": status,
                    "title": _milestone_title(text),
                    "text": text,
                    "meta": {},
                }
            )
        else:
            events.append(
                {
                    "id": f"ds_info_{idx}",
                    "kind": "info",
                    "status": "info",
                    "title": "执行日志",
                    "text": text,
                    "meta": {},
                }
            )

    active_batches = [batch_state[bid] for bid in batch_order if batch_state[bid].get("status") == "running"]
    return events, active_batches


def _milestone_title(line: str) -> str:
    mapping = (
        ("[STAGE1_QUEUED]", "创建 Stage 1 任务"),
        ("[STAGE1_START]", "启动本地 CLI"),
        ("[STAGE1_DONE]", "Stage 1 校验通过"),
        ("[STAGE1_READY]", "Stage 1 等待确认"),
        ("[STAGE1_ERROR]", "Stage 1 执行失败"),
        ("[校验未通过]", "Stage 1 校验未通过"),
        ("[QUEUED]", "进入 DeepSeek 队列"),
        ("[START]", "开始 DeepSeek 生成"),
        ("[FINISH]", "DeepSeek 生成完成"),
        ("[IMPORT]", "分镜入库"),
        ("[SCHEDULE]", "调度变更"),
        ("[RETRY]", "重试任务"),
        ("[CANCEL]", "取消请求"),
        ("[CANCELLED]", "任务已取消"),
    )
    for prefix, title in mapping:
        if line.startswith(prefix):
            return title
    return "阶段里程碑"


def build_execution_view(
    *,
    task_status: str,
    stage1_provider: str,
    logs: list[str],
    cli_log_path: Path | None = None,
    stage1_attempts: int = 0,
    completed_batches: int = 0,
    total_batches: int = 0,
    waiting_for_off_peak: bool = False,
) -> dict[str, Any]:
    """Build structured Stage 1 + DeepSeek execution view from task logs and cli_output.log."""
    is_cli_task = bool(stage1_provider and stage1_provider != "upload")

    stage1_milestones_pre: list[dict[str, Any]] = []
    stage1_milestones_post: list[dict[str, Any]] = []
    stage1_fallback_raw: list[str] = []
    deepseek_raw: list[str] = []

    entered_deepseek = not is_cli_task
    passed_stage1_done = False

    for idx, line in enumerate(logs):
        text = str(line or "").strip()
        if not text:
            continue

        if not entered_deepseek and text.startswith(("[QUEUED]", "[START]", "[FINISH]", "[IMPORT]", "[SCHEDULE]", "[WAIT]")):
            entered_deepseek = True

        if entered_deepseek and not text.startswith(_STAGE1_PREFIXES):
            deepseek_raw.append(text)
            continue

        # Stage 1 line
        if text.startswith(("[STAGE1_DONE]", "[STAGE1_READY]", "[STAGE1_ERROR]")):
            passed_stage1_done = True
            st = "done" if text.startswith("[STAGE1_DONE]") else ("error" if text.startswith("[STAGE1_ERROR]") else "warning")
            stage1_milestones_post.append(
                {
                    "id": f"s1_post_{idx}",
                    "kind": "error" if st == "error" else "milestone",
                    "status": st,
                    "title": _milestone_title(text),
                    "text": text,
                    "output": "",
                    "exit_code": None,
                    "meta": {},
                }
            )
        elif text.startswith(("[STAGE1_QUEUED]", "[STAGE1_START]", "[codex]", "[antigravity]", "[校验未通过]")):
            bucket = stage1_milestones_post if passed_stage1_done else stage1_milestones_pre
            is_err = text.startswith("[校验未通过]")
            bucket.append(
                {
                    "id": f"s1_ms_{idx}",
                    "kind": "warning" if is_err else "milestone",
                    "status": "warning" if is_err else "info",
                    "title": _milestone_title(text),
                    "text": text,
                    "output": "",
                    "exit_code": None,
                    "meta": {},
                }
            )
        else:
            stage1_fallback_raw.append(text)

    # Prefer full cli_output.log on disk when available so messages & commands are never truncated
    cli_events: list[dict[str, Any]] = []
    cli_stats: dict[str, Any] = {
        "command_count": 0,
        "agent_message_count": 0,
        "reconnect_count": 0,
        "usage": None,
    }
    if is_cli_task:
        if cli_log_path is not None and cli_log_path.is_file():
            cli_events, cli_stats = _parse_cli_log_file_cached(cli_log_path, stage1_fallback_raw)
        else:
            cli_events, cli_stats = _parse_cli_raw_lines(stage1_fallback_raw)

    stage1_events = [*stage1_milestones_pre, *cli_events, *stage1_milestones_post]
    deepseek_events, active_batches = _parse_deepseek_logs(deepseek_raw)

    # Compute current_activity for Stage 1
    stage1_activity: dict[str, str] | None = None
    if task_status == "stage1_queued":
        stage1_activity = {"kind": "queued", "label": "等待本地 CLI Worker 调度", "detail": ""}
    elif task_status == "stage1_validating":
        stage1_activity = {"kind": "validating", "label": "正在强校验 stage1_master.json 与字幕覆盖率", "detail": ""}
    elif task_status == "stage1_running":
        stage1_activity = _infer_stage1_activity(cli_events, stage1_provider, stage1_attempts)
    elif task_status == "stage1_ready":
        stage1_activity = {"kind": "ready", "label": "Stage 1 策划已完成，等待确认进入 DeepSeek", "detail": ""}

    # Compute current_activity for DeepSeek
    deepseek_activity: dict[str, str] | None = None
    if task_status == "queued":
        deepseek_activity = {
            "kind": "waiting_off_peak" if waiting_for_off_peak else "queued",
            "label": "等待 DeepSeek 空闲时段（半价）" if waiting_for_off_peak else "DeepSeek 分镜队列等待中",
            "detail": "",
        }
    elif task_status == "running":
        if active_batches:
            first = active_batches[0]
            tier_label = (first.get("tier") or "").upper()
            extra_cnt = f" 等 {len(active_batches)} 批并发" if len(active_batches) > 1 else ""
            deepseek_activity = {
                "kind": "batch",
                "label": f"正在生成 {first['batch_id']}（{first['shot_range']}）· {tier_label}{extra_cnt}",
                "detail": first.get("model") or "",
            }
        else:
            deepseek_activity = {
                "kind": "running",
                "label": f"DeepSeek 分镜生成中（{completed_batches}/{total_batches or 0} 批）",
                "detail": "",
            }

    return {
        "stage1": {
            "events": stage1_events,
            "stats": cli_stats,
            "current_activity": stage1_activity,
        },
        "deepseek": {
            "events": deepseek_events,
            "active_batches": active_batches,
            "current_activity": deepseek_activity,
        },
    }


def _infer_stage1_activity(
    cli_events: list[dict[str, Any]],
    provider: str,
    attempts: int,
) -> dict[str, str]:
    for ev in reversed(cli_events):
        if ev["kind"] == "command" and ev["status"] == "running":
            idx = ev.get("meta", {}).get("index")
            prefix = f"步骤 #{idx}：" if idx else ""
            return {
                "kind": "command",
                "label": f"本地 CLI ({provider}) 正在执行脚本",
                "detail": f"{prefix}{ev['title']}",
            }
        if ev["kind"] == "warning" and ev.get("meta", {}).get("warning_type") == "reconnect":
            return {
                "kind": "warning",
                "label": ev["title"],
                "detail": ev["text"],
            }
        if ev["kind"] == "agent":
            first_line = ev["text"].splitlines()[0].strip() if ev["text"] else ""
            return {
                "kind": "agent",
                "label": f"本地 CLI ({provider}) 正在思考与规划",
                "detail": first_line[:160],
            }
        if ev["kind"] == "command":
            idx = ev.get("meta", {}).get("index")
            return {
                "kind": "thinking",
                "label": f"本地 CLI ({provider}) 正在继续策划（已完成 {idx or 1} 次工具调用）",
                "detail": ev["title"],
            }
    return {
        "kind": "starting",
        "label": f"本地 CLI ({provider}) 启动中（第 {max(1, attempts)} 轮）",
        "detail": "正在读取字幕与频道策划提示词…",
    }
