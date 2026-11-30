import unittest

from app.providers import (
    ProviderCapability,
    ProviderCategory,
    ProviderBillingMode,
    TTSProviderRuntime,
    provider_registry,
)
from app.services.narration import tts_service  # noqa: F401 - binds executable adapters


class ProviderRegistryTests(unittest.TestCase):
    def test_builtin_tts_providers_have_stable_qualified_ids(self) -> None:
        providers = provider_registry.list(ProviderCategory.TTS)

        self.assertEqual(
            {item.id for item in providers},
            {"tts.cosyvoice", "tts.index_tts", "tts.moss_tts", "tts.qwen3_tts"},
        )
        self.assertEqual(
            provider_registry.legacy_ids(ProviderCategory.TTS),
            {"cosyvoice", "index_tts", "moss_tts", "qwen3_tts"},
        )

    def test_legacy_provider_id_resolves_during_compatibility_period(self) -> None:
        provider = provider_registry.get("cosyvoice")

        self.assertEqual(provider.id, "tts.cosyvoice")
        self.assertIn(ProviderCapability.SPEED, provider.capabilities)

    def test_unknown_provider_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "Unsupported provider"):
            provider_registry.get("tts.unknown")

    def test_builtin_tts_providers_have_executable_runtime_adapters(self) -> None:
        for provider in provider_registry.list(ProviderCategory.TTS):
            self.assertTrue(provider_registry.is_executable(provider.id))
            self.assertIsInstance(
                provider_registry.runtime(provider.id, TTSProviderRuntime),
                TTSProviderRuntime,
            )

    def test_local_provider_cost_contract_does_not_invent_cloud_cost(self) -> None:
        tts = provider_registry.runtime("tts.cosyvoice", TTSProviderRuntime)
        estimate = tts.estimate_cost(character_count=1234)

        self.assertEqual(estimate.billing, ProviderBillingMode.LOCAL)
        self.assertEqual(estimate.estimated_usd, 0)
        self.assertEqual(estimate.usage, {"characters": 1234})

if __name__ == "__main__":
    unittest.main()
