"""Isolated sandbox runner for local AI CLI Stage 1 generation."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from app.config import get_settings
from app.services.local_ai_cli.antigravity_adapter import AntigravityCliAdapter
from app.services.local_ai_cli.base import (
    CliHealthStatus,
    CliRunRequest,
    CliRunResult,
    LocalAICliAdapter,
)
from app.services.local_ai_cli.codex_adapter import CodexCliAdapter
from app.services.local_ai_cli.log_parser import summarize_cli_stream_line
from app.services.local_ai_cli.prompt_compiler import (
    compile_stage1_prompt,
    compile_stage1_repair_prompt,
)
from app.services.local_ai_cli.stage1_validator import validate_stage1_file
from app.services.storyboard_generator.models import Stage1Master, load_stage1_master


class Stage1CancelledError(RuntimeError):
    """Raised when a running Stage 1 CLI job is cancelled."""


class Stage1ExecutionError(RuntimeError):
    """Raised when Stage 1 CLI generation fails after exhausting repair attempts."""


@dataclass(slots=True)
class Stage1CliOutcome:
    stage1_path: Path
    master: Stage1Master
    validation: dict[str, Any]
    attempts: int
    session_id: str | None
    duration_seconds: float
    log_path: Path
    prompt_path: Path
    last_message: str = ""
    warnings: list[str] = field(default_factory=list)


_ADAPTERS: dict[str, LocalAICliAdapter] = {
    "codex": CodexCliAdapter(),
    "antigravity": AntigravityCliAdapter(),
}

_CLI_STATUS_CACHE_TTL_SECONDS = 30.0
_CLI_STATUS_CACHE_LOCK = threading.Lock()
_CLI_STATUS_CACHE: dict[tuple[str, str, str, str, str], tuple[float, dict[str, Any]]] = {}


def _cli_status_cache_key(provider: str | None) -> tuple[str, str, str, str, str]:
    settings = get_settings()
    return (
        (provider or "").strip().lower(),
        settings.local_ai_cli_provider,
        (settings.codex_cli_path or "").strip(),
        (settings.antigravity_cli_path or "").strip(),
        (settings.antigravity_cli_args_template or "").strip(),
    )


def get_adapter(provider: str | None) -> LocalAICliAdapter:
    resolved = (provider or "").strip().lower()
    if not resolved or resolved == "inherit_global":
        resolved = get_settings().local_ai_cli_provider
    adapter = _ADAPTERS.get(resolved)
    if adapter is None:
        raise ValueError(f"不支持的本地 CLI 执行器：{resolved}")
    return adapter


def check_cli_status(provider: str | None = None, *, use_cache: bool = False) -> dict[str, Any]:
    cache_key = _cli_status_cache_key(provider)
    now = time.monotonic()
    if use_cache:
        with _CLI_STATUS_CACHE_LOCK:
            cached = _CLI_STATUS_CACHE.get(cache_key)
            if cached is not None and (now - cached[0]) < _CLI_STATUS_CACHE_TTL_SECONDS:
                return dict(cached[1])

    settings = get_settings()
    if provider:
        adapter = get_adapter(provider)
        result = adapter.detect().to_dict()
    else:
        statuses = {name: adapter.detect().to_dict() for name, adapter in _ADAPTERS.items()}
        result = {
            "default_provider": settings.local_ai_cli_provider,
            "providers": statuses,
        }

    with _CLI_STATUS_CACHE_LOCK:
        _CLI_STATUS_CACHE[cache_key] = (time.monotonic(), dict(result))
    return result


_MAX_CAPTURED_STREAM_CHARS = 2 * 1024 * 1024
_BLOCKED_ENV_PREFIXES = ("TUBE_",)
_BLOCKED_ENV_KEYS = frozenset({"DEEPSEEK_API_KEY"})


def _build_subprocess_env(overrides: dict[str, str]) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith(_BLOCKED_ENV_PREFIXES)
        and key.upper() not in _BLOCKED_ENV_KEYS
    }
    env.update(overrides)
    return env


def _terminate_process_tree(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=2.0,
                check=False,
            )
        except Exception:
            pass
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
        except Exception:
            pass
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except Exception:
            try:
                proc.terminate()
            except Exception:
                pass
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline and proc.poll() is None:
        time.sleep(0.1)
    if proc.poll() is None:
        try:
            if os.name == "nt":
                proc.kill()
            else:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def _execute_cli_once(
    adapter: LocalAICliAdapter,
    request: CliRunRequest,
    *,
    log_path: Path | None,
    cancel_event: threading.Event | None = None,
    log_callback: Callable[[str], None] | None = None,
) -> CliRunResult:
    spec = adapter.build_command(request)
    started = time.monotonic()

    env = _build_subprocess_env(spec.env_overrides)

    popen_kwargs: dict[str, Any] = {
        "cwd": str(spec.cwd),
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "env": env,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True

    try:
        proc = subprocess.Popen(spec.argv, **popen_kwargs)
    except FileNotFoundError as exc:
        raise Stage1ExecutionError(f"找不到 CLI 可执行文件：{spec.argv[0]}") from exc
    except OSError as exc:
        raise Stage1ExecutionError(f"启动 CLI 进程失败：{exc}") from exc

    stdout_chunks: list[str] = []
    stderr_chunks: list[str] = []
    log_file_lock = threading.Lock()
    log_fh = None
    if log_path is not None:
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_fh = log_path.open("a", encoding="utf-8")
        except OSError:
            log_fh = None

    def _drain(stream, bucket: list[str], label: str) -> None:
        if stream is None:
            return
        captured_chars = 0
        try:
            for line in stream:
                if log_path is None:
                    continue  # Drain without recording potentially sensitive CLI output.
                if captured_chars < _MAX_CAPTURED_STREAM_CHARS:
                    bucket.append(line)
                    captured_chars += len(line)
                if log_fh is not None:
                    try:
                        with log_file_lock:
                            log_fh.write(f"[{label}] {line}")
                            log_fh.flush()
                    except Exception:
                        pass
                if log_callback is not None:
                    try:
                        summarized = summarize_cli_stream_line(line)
                        if summarized:
                            log_callback(summarized)
                    except Exception:
                        pass
        except Exception:
            pass

    def _write_stdin() -> None:
        if proc.stdin is None:
            return
        try:
            if spec.stdin_text:
                proc.stdin.write(spec.stdin_text)
        except (BrokenPipeError, OSError):
            pass
        finally:
            try:
                proc.stdin.close()
            except (BrokenPipeError, OSError):
                pass

    t_out = threading.Thread(target=_drain, args=(proc.stdout, stdout_chunks, "OUT"), daemon=True)
    t_err = threading.Thread(target=_drain, args=(proc.stderr, stderr_chunks, "ERR"), daemon=True)
    t_in = threading.Thread(target=_write_stdin, daemon=True)
    t_out.start()
    t_err.start()
    t_in.start()

    timed_out = False
    cancelled = False
    deadline = started + max(30, int(request.timeout_seconds))

    try:
        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                _terminate_process_tree(proc)
                break
            if time.monotonic() >= deadline:
                timed_out = True
                _terminate_process_tree(proc)
                break
            time.sleep(0.2)

        join_deadline = time.monotonic() + 2.0
        for worker_thread in (t_out, t_err, t_in):
            remaining = max(0.05, join_deadline - time.monotonic())
            worker_thread.join(timeout=remaining)
    finally:
        if log_fh is not None:
            try:
                with log_file_lock:
                    log_fh.close()
            except OSError:
                pass

    stdout = "".join(stdout_chunks)
    stderr = "".join(stderr_chunks)
    last_message = ""
    if log_path is not None and spec.last_message_path and spec.last_message_path.is_file():
        try:
            last_message = spec.last_message_path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            last_message = ""

    return CliRunResult(
        exit_code=int(proc.returncode if proc.returncode is not None else -1),
        stdout=stdout,
        stderr=stderr,
        session_id=adapter.extract_session_id(stdout) or request.session_id,
        last_message=last_message,
        timed_out=timed_out,
        cancelled=cancelled,
        duration_seconds=round(time.monotonic() - started, 2),
    )


def run_artifact_cli(provider: str, directory: Path, prompt: str, cancel: threading.Event) -> CliRunResult:
    request = CliRunRequest(
        provider=provider,
        work_dir=directory,
        prompt_text=prompt,
        timeout_seconds=get_settings().codex_cli_timeout_seconds or 900,
        record_last_message=False,
    )
    return _execute_cli_once(get_adapter(provider), request, log_path=None, cancel_event=cancel)


def run_stage1_cli_session(
    *,
    run_dir: Path,
    provider: str,
    channel_name: str,
    channel_prompt_content: str,
    project_title: str,
    srt_path: Path,
    template_path: Path,
    style_bible_path: Path | None = None,
    aspect_ratio: str = "16:9",
    max_repair_rounds: int = 2,
    timeout_seconds: int | None = None,
    cancel_event: threading.Event | None = None,
    log_callback: Callable[[str], None] | None = None,
    attempt_callback: Callable[[int, str | None], None] | None = None,
    status_callback: Callable[[str], None] | None = None,
) -> Stage1CliOutcome:
    """Prepare isolated sandbox, execute local AI CLI, validate stage1_master.json, and auto-repair if needed."""
    adapter = get_adapter(provider)
    effective_timeout = int(timeout_seconds or get_settings().codex_cli_timeout_seconds or 900)

    inputs_dir = run_dir / "inputs"
    tools_dir = run_dir / "tools"
    work_dir = run_dir / "work"
    inputs_dir.mkdir(parents=True, exist_ok=True)
    tools_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    staged_srt = inputs_dir / "source.srt"
    staged_template = inputs_dir / "template.xlsx"
    shutil.copy2(srt_path, staged_srt)
    shutil.copy2(template_path, staged_template)

    has_style_bible = False
    if style_bible_path is not None and style_bible_path.is_file():
        shutil.copy2(style_bible_path, inputs_dir / "style_bible.txt")
        has_style_bible = True

    validator_src = Path(__file__).resolve().with_name("stage1_validator.py")
    shutil.copy2(validator_src, tools_dir / "validate_stage1.py")

    compiled_prompt = compile_stage1_prompt(
        channel_prompt_content,
        channel_name=channel_name,
        project_title=project_title,
        aspect_ratio=aspect_ratio,
        has_style_bible=has_style_bible,
    )
    prompt_path = run_dir / "prompt_compiled.md"
    prompt_path.write_text(compiled_prompt, encoding="utf-8")

    log_path = run_dir / "cli_output.log"
    stage1_output_path = work_dir / "stage1_master.json"
    overall_start = time.monotonic()

    session_id: str | None = None
    last_message = ""
    last_validation: dict[str, Any] = {"passed": False, "errors": [], "warnings": [], "stats": {}}
    total_attempts = 1 + max(0, int(max_repair_rounds))

    for attempt in range(1, total_attempts + 1):
        if cancel_event is not None and cancel_event.is_set():
            raise Stage1CancelledError("Stage 1 本地 CLI 任务已取消")

        prompt_text = (
            compiled_prompt
            if attempt == 1
            else compile_stage1_repair_prompt(last_validation)
        )
        if status_callback is not None:
            status_callback("stage1_running")
        if log_callback is not None:
            action = "发起本地 CLI 生成 stage1_master.json" if attempt == 1 else f"发起第 {attempt - 1} 轮自动修复"
            log_callback(f"[{adapter.provider_id}] {action}（尝试 {attempt}/{total_attempts}）")

        result = _execute_cli_once(
            adapter,
            CliRunRequest(
                provider=adapter.provider_id,
                work_dir=run_dir,
                prompt_text=prompt_text,
                timeout_seconds=effective_timeout,
                session_id=session_id if attempt > 1 else None,
                attempt=attempt,
            ),
            log_path=log_path,
            cancel_event=cancel_event,
            log_callback=log_callback,
        )
        session_id = result.session_id or session_id
        last_message = result.last_message or last_message
        if attempt_callback is not None:
            attempt_callback(attempt, session_id)

        if result.cancelled:
            raise Stage1CancelledError("Stage 1 本地 CLI 任务已取消")
        if result.timed_out:
            raise Stage1ExecutionError(
                f"本地 CLI（{adapter.provider_id}）执行超时（>{effective_timeout}s），请查看日志或调大超时配置。"
            )

        if status_callback is not None:
            status_callback("stage1_validating")
        validation = validate_stage1_file(stage1_output_path, staged_srt)
        if validation["passed"]:
            try:
                master = load_stage1_master(stage1_output_path)
            except Exception as exc:
                validation = {
                    "passed": False,
                    "errors": [f"BACKEND_PARSE_ERROR: {exc}"],
                    "warnings": validation.get("warnings") or [],
                    "stats": validation.get("stats") or {},
                }
            else:
                return Stage1CliOutcome(
                    stage1_path=stage1_output_path,
                    master=master,
                    validation=validation,
                    attempts=attempt,
                    session_id=session_id,
                    duration_seconds=round(time.monotonic() - overall_start, 2),
                    log_path=log_path,
                    prompt_path=prompt_path,
                    last_message=last_message,
                    warnings=list(validation.get("warnings") or []),
                )

        last_validation = validation
        if log_callback is not None:
            err_preview = "; ".join(validation.get("errors", [])[:3])
            log_callback(f"[校验未通过] {err_preview or f'CLI 退出码 {result.exit_code}'}")

    err_summary = "; ".join(last_validation.get("errors", [])[:5]) or "未生成合法的 work/stage1_master.json"
    raise Stage1ExecutionError(f"Stage 1 校验未通过（已尝试 {total_attempts} 次）：{err_summary}")
