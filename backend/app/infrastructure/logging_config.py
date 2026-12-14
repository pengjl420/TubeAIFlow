from __future__ import annotations

import logging
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from logging.handlers import RotatingFileHandler
from pathlib import Path


_task_id: ContextVar[str | None] = ContextVar("audio_task_id", default=None)


@contextmanager
def task_log_context(task_id: str) -> Iterator[None]:
    """Bind a persisted task ID to this execution, including nested service calls."""
    token = _task_id.set(task_id)
    try:
        yield
    finally:
        _task_id.reset(token)


def current_task_id() -> str | None:
    return _task_id.get()


def format_task_log(value: object, task_id: str | None = None) -> str:
    """Tag every physical line, including runner output and exception tracebacks."""
    text = redact_sensitive(value)
    identifier = task_id or current_task_id()
    if not identifier:
        return text
    prefix = f"[task_id={identifier}] "
    return "".join(prefix + line for line in text.splitlines(keepends=True))


class TaskLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return format_task_log(super().format(record), getattr(record, "task_id", None))


_SECRET_NAME = (
    r"authorization|x-api-key|api[_-]?key|(?:api|media|access|refresh)[_-]?token|"
    r"private[_-]?key|public[_-]?key|signature|password|cookie|secret"
)
_SECRET_KEY = re.compile(rf"(?:^|[_-])(?:{_SECRET_NAME}|token)$", re.I)
_REDACTIONS = (
    # JSON and repr(dict) may already have been embedded in a message or traceback.
    re.compile(
        rf"""(["'](?:[\w-]+[_-])?(?:{_SECRET_NAME}|token)["']\s*:\s*)"""
        r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')""", re.I,
    ),
    re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s,;]+"),
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+"),
    re.compile(r"(?i)([?&]api_token=)[^&\s#]+"),
    re.compile(
        rf"((?:{_SECRET_NAME})\s*[:=]\s*)[^\s,;&]+", re.I,
    ),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"),
)


def _mask_fields(value: object, depth: int = 0) -> object:
    if depth >= 16:
        return "[REDACTED]"
    if isinstance(value, Mapping):
        return {
            key: "[REDACTED]" if _SECRET_KEY.search(str(key)) else _mask_fields(item, depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        items = [_mask_fields(item, depth + 1) for item in value]
        return tuple(items) if isinstance(value, tuple) else items
    return value


def redact_sensitive(value: object) -> str:
    text = str(_mask_fields(value))
    for pattern in _REDACTIONS:
        text = pattern.sub(
            lambda match: f"{match.group(1) if match.lastindex else ''}[REDACTED]",
            text,
        )
    return text


class SensitiveDataFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "task_id"):
            record.task_id = current_task_id()
        # Format first so that masking "password=%s" doesn't remove a placeholder.
        if record.args:
            record.args = _mask_fields(record.args)
        record.msg = redact_sensitive(record.getMessage() if record.args else record.msg)
        record.args = ()
        return True


def configure_logging(workspace_dir: Path, *, level: int = logging.INFO) -> Path:
    """Configure one rotating local engine log and return its path."""
    log_dir = workspace_dir.expanduser().resolve() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "engine.log"

    root = logging.getLogger()
    if any(getattr(handler, "_tubeaifolw_engine_handler", False) for handler in root.handlers):
        return log_path

    handler = RotatingFileHandler(
        log_path,
        maxBytes=10 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    handler._tubeaifolw_engine_handler = True  # type: ignore[attr-defined]
    handler.setLevel(level)
    handler.setFormatter(
        TaskLogFormatter(
            "%(asctime)s %(levelname)s %(name)s %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S%z",
        )
    )
    handler.addFilter(SensitiveDataFilter())
    root.addHandler(handler)
    if root.level == logging.NOTSET or root.level > level:
        root.setLevel(level)
    return log_path
