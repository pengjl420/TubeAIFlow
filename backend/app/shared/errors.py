"""Shared domain exception contract mapped to structured API error responses."""

from __future__ import annotations

from typing import Any


class AppError(Exception):
    """Domain-level error that carries a stable machine-readable code and HTTP status."""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details
