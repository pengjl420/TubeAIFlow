"""Extensible Antigravity CLI adapter (reserved for Phase 2+ expansion)."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from pathlib import Path

from app.config import get_settings
from app.services.local_ai_cli.base import (
    CliCommandSpec,
    CliHealthStatus,
    CliRunRequest,
)


class AntigravityCliAdapter:
    provider_id = "antigravity"

    def _resolve_binary(self) -> tuple[str, str | None]:
        configured = (get_settings().antigravity_cli_path or "agy").strip() or "agy"
        candidate = Path(configured)
        if candidate.is_file():
            return configured, str(candidate.resolve())
        resolved = shutil.which(configured)
        return configured, resolved

    def detect(self) -> CliHealthStatus:
        configured, resolved = self._resolve_binary()
        template = (get_settings().antigravity_cli_args_template or "").strip()
        if not resolved:
            return CliHealthStatus(
                provider=self.provider_id,
                available=False,
                binary_path=configured,
                supported=True,
                message=f"未检测到 Antigravity CLI（{configured}）。当前优先推荐使用 Codex CLI。",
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
            lines = (proc.stdout or proc.stderr or "").strip().splitlines()
            version = lines[0].strip() if lines else ""
            if proc.returncode == 0:
                note = "Antigravity CLI 已检测到"
                if not template:
                    note += "（需在系统设置配置非交互调用参数模板后启用）"
                return CliHealthStatus(
                    provider=self.provider_id,
                    available=bool(template),
                    binary_path=resolved,
                    version=version,
                    supported=True,
                    message=note,
                )
            return CliHealthStatus(
                provider=self.provider_id,
                available=False,
                binary_path=resolved,
                version=version,
                supported=True,
                message=f"Antigravity CLI 返回退出码 {proc.returncode}",
            )
        except Exception as exc:
            return CliHealthStatus(
                provider=self.provider_id,
                available=False,
                binary_path=resolved,
                supported=True,
                message=f"检测 Antigravity CLI 失败：{exc}",
            )

    def build_command(self, request: CliRunRequest) -> CliCommandSpec:
        configured, resolved = self._resolve_binary()
        binary = resolved or configured
        template = (get_settings().antigravity_cli_args_template or "").strip()
        if not template:
            raise RuntimeError(
                "Antigravity CLI 尚未配置非交互调用参数模板，请先在系统设置中配置或切换为 Codex CLI。"
            )
        try:
            rendered = template.format(
                work_dir=str(request.work_dir),
                prompt_file=str(request.work_dir / "prompt_compiled.md"),
                session_id=request.session_id or "",
            )
        except (KeyError, ValueError) as exc:
            raise RuntimeError(
                f"Antigravity CLI 参数模板格式错误（仅支持 {{work_dir}} / {{prompt_file}} / {{session_id}}）：{exc}"
            ) from exc
        if os.name == "nt":
            parts = [
                part[1:-1] if len(part) >= 2 and part[0] == part[-1] and part[0] in ("'", '"') else part
                for part in shlex.split(rendered, posix=False)
            ]
        else:
            parts = shlex.split(rendered)
        argv = [binary, *parts]
        return CliCommandSpec(
            argv=argv,
            cwd=request.work_dir,
            stdin_text=request.prompt_text,
            last_message_path=None,
        )

    def extract_session_id(self, stdout: str) -> str | None:
        return None
