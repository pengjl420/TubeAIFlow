"""Explicit startup registration for all executable provider runtimes."""

from __future__ import annotations

from app.integrations.compshare import CompShareClient
from app.providers.compute import ComputeProviderRuntime
from app.providers.registry import provider_registry


def bootstrap_providers() -> None:
    """Bind all built-in provider runtimes deterministically at application startup."""
    # Ensure local TTS provider runtimes are attached.
    from app.services.narration import tts_service  # noqa: F401

    if not provider_registry.is_executable("compute.compshare"):
        provider_registry.bind_runtime(
            "compute.compshare",
            ComputeProviderRuntime(
                "compute.compshare",
                lambda creds: CompShareClient(creds["public_key"], creds["private_key"]),
            ),
        )
