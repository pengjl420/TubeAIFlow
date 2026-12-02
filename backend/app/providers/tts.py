from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from app.config import Settings
from app.providers.runtime import ProviderRuntime
from app.providers.types import ProviderBillingMode, ProviderCostEstimate, ProviderHealth


@dataclass(frozen=True, slots=True)
class TTSInput:
    task_id: str
    reference_audio_path: Path
    engine: str = "qwen3_tts"
    language: str = "zh-CN"
    reference_text: str = ""
    cosyvoice_speed: float = 1.0
    enforce_segment_limits: bool = False


@dataclass(frozen=True, slots=True)
class TTSSegment:
    segment_id: str
    text: str


RequiredPaths = Callable[[Settings], dict[str, Path | None]]
ValidateAssets = Callable[[Settings, TTSInput], None]
SynthesizeBatch = Callable[[TTSInput, Path, list[TTSSegment], Path, Path], None]


@dataclass(frozen=True, slots=True)
class TTSProviderRuntime(ProviderRuntime):
    """Executable TTS adapter used by narration services.

    Callables keep existing, well-tested local runner implementations intact while
    moving provider selection out of business logic.  Individual adapters can later be
    promoted to standalone classes without changing consumers.
    """

    required_paths: RequiredPaths
    validate_assets: ValidateAssets
    synthesize_batch: SynthesizeBatch

    def health_check(self, settings: Settings, voice: TTSInput) -> ProviderHealth:
        try:
            self.validate_assets(settings, voice)
        except (OSError, RuntimeError, ValueError) as exc:
            return ProviderHealth(available=False, error=str(exc))
        return ProviderHealth(available=True)

    def estimate_cost(self, *, character_count: int) -> ProviderCostEstimate:
        """Current TTS adapters are local; keep cost semantics explicit."""
        return ProviderCostEstimate(
            billing=ProviderBillingMode.LOCAL,
            estimated_usd=0,
            usage={"characters": max(0, character_count)},
        )
