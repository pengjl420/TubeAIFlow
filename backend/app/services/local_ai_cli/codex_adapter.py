"""Codex CLI adapter using official non-interactive `codex exec` and `codex exec resume`."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from app.config import get_settings
from app.services.local_ai_cli.base import (
    CliCommandSpec,
    CliHealthStatus,
    CliRunRequest,
)


def _windows_codex_path() -> str | None:
    app_data = Path.home() / "AppData"
    for variable, folder, relative in (
        ("LOCALAPPDATA", "Local", "Programs/OpenAI/Codex/bin/codex.exe"),
        ("APPDATA", "Roaming", "npm/codex.cmd"),
    ):
        root = os.environ.get(variable)
        roots = [app_data / folder]
        if root and Path(root).is_absolute():
            roots.insert(0, Path(root))
        for directory in dict.fromkeys(roots):
            candidate = directory / relative
            if candidate.is_file():
                return str(candidate)
    return None


class CodexCliAdapter:
    provider_id = "codex"

    def _resolve_binary(self) -> tuple[str, str | None]:
        configured = (get_settings().codex_cli_path or "codex").strip() or "codex"
        candidate = Path(configured)
        if candidate.is_file():
            return configured, str(candidate.resolve())
        resolved = shutil.which(configured)
        if not resolved and configured == "codex" and sys.platform == "win32":
            resolved = _windows_codex_path()
        return configured, resolved

    def detect(self) -> CliHealthStatus:
        configured, resolved = self._resolve_binary()
        if not resolved:
            return CliHealthStatus(
                provider=self.provider_id,
                available=False,
                binary_path=configured,
                message=f"未找到 Codex CLI 可执行文件（{configured}），请确认已安装并在系统设置中配置路径。",
            )
        try:
            proc = subprocess.run(
                [resolved, "--version"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
                check=False,
            )
            version_line = (proc.stdout or proc.stderr or "").strip().splitlines()
            version = version_line[0].strip() if version_line else ""
            if proc.returncode == 0:
                return CliHealthStatus(
                    provider=self.provider_id,
                    available=True,
                    binary_path=resolved,
                    version=version,
                    message="Codex CLI 已就绪",
                )
            return CliHealthStatus(
                provider=self.provider_id,
                available=False,
                binary_path=resolved,
                version=version,
                message=f"Codex CLI 返回退出码 {proc.returncode}：{version or '未知错误'}",
            )
        except Exception as exc:
            return CliHealthStatus(
                provider=self.provider_id,
                available=False,
                binary_path=resolved,
                message=f"检测 Codex CLI 失败：{exc}",
            )

    def build_command(self, request: CliRunRequest) -> CliCommandSpec:
        configured, resolved = self._resolve_binary()
        binary = resolved or configured
        settings = get_settings()
        model = (request.model or settings.codex_cli_model or "").strip()
        last_message_path = (
            request.work_dir / f"codex_last_message_attempt{request.attempt}.txt"
            if request.record_last_message
            else None
        )

        if request.session_id:
            argv = [
                binary,
                "exec",
                "resume",
                request.session_id,
                "--json",
            ]
        else:
            argv = [
                binary,
                "exec",
                "--cd",
                str(request.work_dir),
                "--sandbox",
                "workspace-write",
                "--skip-git-repo-check",
                "--json",
            ]

        if last_message_path is not None:
            argv.extend(["--output-last-message", str(last_message_path)])

        if model:
            argv.extend(["--model", model])
        # Pass prompt via stdin ("-") to avoid OS argv length limits and shell escaping issues.
        argv.append("-")

        return CliCommandSpec(
            argv=argv,
            cwd=request.work_dir,
            stdin_text=request.prompt_text,
            last_message_path=last_message_path,
        )

    def extract_session_id(self, stdout: str) -> str | None:
        for line in stdout.splitlines():
            text = line.strip()
            if not text.startswith("{"):
                continue
            try:
                event = json.loads(text)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            for key in ("thread_id", "session_id"):
                val = event.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
        return None
