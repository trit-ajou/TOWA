from __future__ import annotations

import unittest

from model_engine.contracts.stages import ExecutionMode
from model_engine.providers import (
    BUILTIN_PROVIDERS,
    Capability,
    CredentialKind,
    ImageEditSupport,
    ProviderRegistry,
    ProviderSpec,
    TextChatSupport,
    UnknownProviderError,
)


def _spec(provider_id: str, **overrides: object) -> ProviderSpec:
    fields: dict[str, object] = {
        "provider_id": provider_id,
        "display_name": provider_id,
        "credential_kind": CredentialKind.API_KEY,
        "modes": frozenset({ExecutionMode.LOCAL, ExecutionMode.SAAS}),
    }
    fields.update(overrides)
    return ProviderSpec(**fields)


class ProviderRegistryTests(unittest.TestCase):
    def test_unknown_provider_fails_loudly(self) -> None:
        with self.assertRaises(UnknownProviderError):
            ProviderRegistry().get("nope")

    def test_duplicate_registration_is_rejected(self) -> None:
        registry = ProviderRegistry()
        registry.register(_spec("a"))
        with self.assertRaises(ValueError):
            registry.register(_spec("a"))

    def test_capability_lookup_reports_missing_capability(self) -> None:
        registry = ProviderRegistry()
        registry.register(_spec("chat_only", text_chat=TextChatSupport(default_model="m", chat=lambda request, *, api_key: "ok")))
        with self.assertRaises(UnknownProviderError):
            registry.require("chat_only", Capability.IMAGE_EDIT)
        self.assertEqual("chat_only", registry.require("chat_only", Capability.TEXT_CHAT).provider_id)

    def test_personal_saas_ids_only_lists_opted_in_providers(self) -> None:
        registry = ProviderRegistry()
        registry.register(_spec("b", personal_saas=True))
        registry.register(_spec("a", personal_saas=True))
        registry.register(_spec("platform_only"))
        self.assertEqual(("a", "b"), registry.personal_saas_ids())

    def test_platform_key_env_is_derived_from_the_provider_id(self) -> None:
        self.assertEqual("TOWA_PLATFORM_PROVIDER_OPENAI_COMPATIBLE_API_KEY", _spec("openai_compatible").platform_key_env)


class BuiltinProviderTests(unittest.TestCase):
    def test_builtin_providers_are_registered_by_vendor_not_by_stage(self) -> None:
        ids = {spec.provider_id for spec in BUILTIN_PROVIDERS.all()}
        self.assertEqual({"gemini", "factchat", "openai", "openai_compatible", "codex_cli"}, ids)

    def test_personal_saas_providers_match_the_ui_choices(self) -> None:
        self.assertEqual(("factchat", "gemini"), BUILTIN_PROVIDERS.personal_saas_ids())

    def test_image_edit_providers(self) -> None:
        ids = {spec.provider_id for spec in BUILTIN_PROVIDERS.with_capability(Capability.IMAGE_EDIT)}
        self.assertEqual({"gemini", "factchat", "openai", "codex_cli"}, ids)

    def test_codex_cli_is_local_only_and_keyless(self) -> None:
        spec = BUILTIN_PROVIDERS.get("codex_cli")
        self.assertEqual(frozenset({ExecutionMode.LOCAL}), spec.modes)
        self.assertIs(CredentialKind.CODEX_LOGIN, spec.credential_kind)
        self.assertFalse(spec.personal_saas)

    def test_every_text_chat_capability_has_a_callable(self):
        for spec in BUILTIN_PROVIDERS.with_capability(Capability.TEXT_CHAT):
            self.assertTrue(callable(spec.text_chat.chat), spec.provider_id)

    def test_every_image_edit_capability_has_a_callable(self) -> None:
        for spec in BUILTIN_PROVIDERS.with_capability(Capability.IMAGE_EDIT):
            self.assertIsInstance(spec.image_edit, ImageEditSupport)
            self.assertTrue(callable(spec.image_edit.edit), spec.provider_id)


if __name__ == "__main__":
    unittest.main()
