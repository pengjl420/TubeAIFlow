"""Remote inference worker execution contract (data plane).

Decouples asynchronous inference execution (submit, reconcile, poll, download, cancel)
from cloud GPU instance lifecycle control (start/stop/billing).
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, Field


class RemoteJobState(StrEnum):
    QUEUED = "queued"
    SUBMITTING = "submitting"
    SUBMISSION_UNKNOWN = "submission_unknown"
    RUNNING = "running"
    DOWNLOADING = "downloading"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class RemoteArtifactRef(BaseModel):
    name: str
    media_type: str = "application/octet-stream"
    size_bytes: int = Field(default=0, ge=0)
    sha256: str = ""
    remote_uri: str = ""


class RemoteJobSpec(BaseModel):
    job_id: str = Field(min_length=1)
    idempotency_key: str = Field(min_length=1)
    capability: str = Field(min_length=1)
    payload: dict[str, Any] = Field(default_factory=dict)
    input_artifacts: list[RemoteArtifactRef] = Field(default_factory=list)


class RemoteJobSnapshot(BaseModel):
    job_id: str
    remote_task_id: str = ""
    state: RemoteJobState
    progress: float | None = Field(default=None, ge=0.0, le=1.0)
    error_code: str = ""
    error_message: str = ""
    outputs: list[RemoteArtifactRef] = Field(default_factory=list)


class RemoteExecutor(Protocol):
    """Transport-neutral contract for ComfyUI tunnels, hosted APIs, or custom GPU workers."""

    def health_check(self) -> bool: ...
    def submit(self, spec: RemoteJobSpec) -> RemoteJobSnapshot: ...
    def reconcile(self, idempotency_key: str) -> RemoteJobSnapshot | None: ...
    def poll(self, remote_task_id: str) -> RemoteJobSnapshot: ...
    def download(self, artifact: RemoteArtifactRef, destination: Path) -> Path: ...
    def cancel(self, remote_task_id: str) -> bool: ...
