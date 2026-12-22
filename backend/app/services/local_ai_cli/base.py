from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol


@dataclass(slots=True)
class CliHealthStatus:
    provider: str
    available: bool
    binary_path: str
    version: str = ""
    message: str = ""
    supported: bool = True

    def to_dict(self) -> dict[str, object]:
        return {
            "provider": self.provider,
            "available": self.available,
            "binary_path": self.binary_path,
            "version": self.version,
            "message": self.message,
            "supported": self.supported,
        }


@dataclass(slots=True)
class CliCommandSpec:
    argv: list[str]
    cwd: Path
    stdin_text: str
    last_message_path: Path | None = None
    env_overrides: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class CliRunRequest:
    provider: str
    work_dir: Path
    prompt_text: str
    timeout_seconds: int = 900
    session_id: str | None = None
    model: str | None = None
    attempt: int = 1
    record_last_message: bool = True


@dataclass(slots=True)
class CliRunResult:
    exit_code: int
    stdout: str
    stderr: str
    session_id: str | None = None
    last_message: str = ""
    timed_out: bool = False
    cancelled: bool = False
    duration_seconds: float = 0.0


class LocalAICliAdapter(Protocol):
    provider_id: str

    def detect(self) -> CliHealthStatus:
        ...

    def build_command(self, request: CliRunRequest) -> CliCommandSpec:
        ...

    def extract_session_id(self, stdout: str) -> str | None:
        ...
