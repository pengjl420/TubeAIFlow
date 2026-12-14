"""Commercial licensing & feature-gate abstraction (offline-first).

Local heavy compute (TTS, FFmpeg, local editing) must never hard-fail simply
because the cloud license endpoint is temporarily unreachable.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel, Field

from app.shared.errors import AppError


class LicenseTier(StrEnum):
    COMMUNITY = "community"
    PRO = "pro"
    STUDIO = "studio"


class FeatureFlag(StrEnum):
    LOCAL_TTS = "local_tts"
    STORYBOARD_CLOUD = "storyboard_cloud"
    CLOUD_GPU_SCHEDULER = "cloud_gpu_scheduler"
    YOUTUBE_DOWNLOAD = "youtube_download"
    BATCH_PRODUCTION = "batch_production"
    MULTI_WORKER_CLUSTER = "multi_worker_cluster"


class LicenseStatus(BaseModel):
    tier: LicenseTier = LicenseTier.COMMUNITY
    active: bool = True
    offline_grace: bool = True
    holder: str = ""
    expires_at: str | None = None
    enabled_features: frozenset[FeatureFlag] = Field(
        default_factory=lambda: frozenset(FeatureFlag)
    )


class LicenseProvider(Protocol):
    def current_status(self) -> LicenseStatus: ...
    def is_enabled(self, feature: FeatureFlag) -> bool: ...


class LocalDefaultLicenseService:
    """Default local-first implementation used until cloud account/billing is enabled."""

    def current_status(self) -> LicenseStatus:
        return LicenseStatus()

    def is_enabled(self, feature: FeatureFlag) -> bool:
        return feature in self.current_status().enabled_features


_active_license_service: LicenseProvider = LocalDefaultLicenseService()


def get_license_service() -> LicenseProvider:
    return _active_license_service


def set_license_service(provider: LicenseProvider) -> None:
    global _active_license_service
    _active_license_service = provider


def require_feature(feature: FeatureFlag) -> None:
    if not _active_license_service.is_enabled(feature):
        raise AppError(
            "LICENSE_FEATURE_REQUIRED",
            f"当前授权版本未开启功能：{feature.value}",
            status_code=403,
            details={"feature": feature.value},
        )
