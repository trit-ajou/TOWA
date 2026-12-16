from __future__ import annotations

from types import SimpleNamespace
import unittest

from model_engine.api.jobs import ModelJobError, ModelJobManager
from model_engine.api.provider_routing import inpaint_route, translation_route
from model_engine.builtin_models import (
    INPAINT_MODEL_ID,
    OPENAI_COMPATIBLE_TRANSLATION_MODEL_ID,
    VERTEX_TRANSLATION_MODEL_ID,
)
from model_engine.contracts.credentials import BillingMode, CredentialSource
from model_engine.contracts.stages import ExecutionMode, StageRuntimeContext
from model_engine.credentials import DefaultCredentialResolver
from model_engine.credentials.resolver import CredentialResolutionError
from model_engine.providers import GEMINI_TEXT_MODEL, UnknownProviderError
from model_engine.providers.image_edit.factchat import FACTCHAT_GATEWAY_BASE_URL

# Interim policy (2026-09): a SaaS user runs AI either on the platform key
# (billed to credits) or, in personal mode, on their own key for a provider
# the registry marks personal_saas. See model_engine/credentials/policy.py.

USER_KEY = "user-own-key"
PLATFORM_ENV = {
    "TOWA_PLATFORM_PROVIDER_FACTCHAT_API_KEY": "platform-factchat",
    "TOWA_PLATFORM_PROVIDER_OPENAI_COMPATIBLE_API_KEY": "platform-openai-compatible",
}


def _ctx(mode=ExecutionMode.SAAS, secrets=None, **metadata) -> StageRuntimeContext:
    return StageRuntimeContext(
        mode=mode,
        workspace_uri="file:///tmp/towa",
        session_provider_secrets=dict(secrets or {}),
        metadata=dict(metadata),
    )


def _personal(provider: str, secrets=None) -> StageRuntimeContext:
    return _ctx(secrets=secrets, credential_mode="personal", personal_provider=provider)


def _resolve(ctx: StageRuntimeContext, provider: str, *, environ=None):
    resolver = DefaultCredentialResolver(environ=dict(PLATFORM_ENV if environ is None else environ), runtime_config={})
    return resolver.resolve_for_stage(stage_name="any", runtime_context=ctx, stage_config={"provider": provider})


def _primary(ctx: StageRuntimeContext, provider: str):
    bindings, resolved = _resolve(ctx, provider)
    return bindings["primary_provider"], resolved["primary_provider"]


class CredentialModeTests(unittest.TestCase):
    def test_platform_mode_uses_platform_key_even_if_a_user_key_is_sent(self) -> None:
        binding, resolved = _primary(_ctx(secrets={"factchat": USER_KEY}), "factchat")
        self.assertEqual(CredentialSource.PLATFORM_MANAGED, binding.credential_source)
        self.assertEqual(BillingMode.PLATFORM_CREDIT, binding.billing_mode)
        self.assertEqual("platform-factchat", resolved.secret("api_key"))

    def test_personal_mode_uses_the_user_key_under_the_provider_id(self) -> None:
        binding, resolved = _primary(_personal("factchat", {"factchat": USER_KEY}), "factchat")
        self.assertEqual(CredentialSource.USER_PERSONAL_SESSION, binding.credential_source)
        self.assertEqual(BillingMode.USER_DIRECT, binding.billing_mode)
        self.assertEqual("factchat", binding.provider)
        self.assertEqual(USER_KEY, resolved.secret("api_key"))

    def test_personal_mode_never_falls_back_to_the_platform_key(self) -> None:
        with self.assertRaises(CredentialResolutionError):
            _resolve(_personal("factchat", {}), "factchat")

    def test_personal_mode_rejects_providers_not_offered_to_saas_users(self) -> None:
        with self.assertRaises(CredentialResolutionError):
            _resolve(_personal("factchat", {"openai_compatible": USER_KEY}), "openai_compatible")

    def test_local_mode_keeps_per_request_keys(self) -> None:
        binding, resolved = _primary(_ctx(mode=ExecutionMode.LOCAL, secrets={"gemini": USER_KEY}), "gemini")
        self.assertEqual(CredentialSource.USER_PERSONAL_SESSION, binding.credential_source)
        self.assertEqual(USER_KEY, resolved.secret("api_key"))

    def test_stage_without_a_provider_needs_no_credentials(self) -> None:
        resolver = DefaultCredentialResolver(environ={}, runtime_config={})
        self.assertEqual(
            ({}, {}),
            resolver.resolve_for_stage(stage_name="inpaint", runtime_context=_ctx(), stage_config={}),
        )

    def test_unknown_provider_fails_loudly(self) -> None:
        with self.assertRaises(UnknownProviderError):
            _resolve(_ctx(), "nanobanana")

    def test_optional_key_provider_runs_without_a_key(self) -> None:
        self.assertEqual(({}, {}), _resolve(_ctx(mode=ExecutionMode.LOCAL), "openai_compatible", environ={}))

    def test_codex_cli_binds_the_machine_login_and_only_locally(self) -> None:
        binding, resolved = _primary(_ctx(mode=ExecutionMode.LOCAL), "codex_cli")
        self.assertEqual(CredentialSource.WORKER_IDENTITY, binding.credential_source)
        self.assertEqual({}, resolved.secrets)
        with self.assertRaises(CredentialResolutionError):
            _resolve(_ctx(mode=ExecutionMode.SAAS), "codex_cli")


class SaasRoutingIsServerDecidedTests(unittest.TestCase):
    """Security: in SaaS the client must not redirect the platform key."""

    def test_saas_ignores_client_supplied_translation_routing(self) -> None:
        route = translation_route(
            _ctx(
                translation_provider="openai_compatible",
                openai_compatible_base_url="https://attacker.example/v1",
                translation_model_name="attacker-model",
            ),
            runtime_config={"TOWA_TRANSLATION_PROVIDER": "factchat"},
        )
        self.assertEqual("factchat", route.config["provider"])
        self.assertEqual(FACTCHAT_GATEWAY_BASE_URL, route.config["base_url"])
        self.assertNotEqual("attacker-model", route.config["model_name"])

    def test_saas_ignores_a_client_supplied_inpaint_provider(self) -> None:
        route = inpaint_route(_ctx(inpaint_provider="openai", inpaint_model_name="attacker-model"), runtime_config={})
        self.assertEqual("gemini", route.config["provider"])
        self.assertNotEqual("attacker-model", route.config["model_name"])

    def test_local_keeps_client_overrides(self) -> None:
        route = translation_route(
            _ctx(mode=ExecutionMode.LOCAL, translation_provider="openai_compatible", openai_compatible_base_url="http://127.0.0.1:9/v1"),
            runtime_config={},
        )
        self.assertEqual("http://127.0.0.1:9/v1", route.config["base_url"])

    def test_local_client_can_pick_codex_cli_for_inpaint(self) -> None:
        route = inpaint_route(_ctx(mode=ExecutionMode.LOCAL, inpaint_provider="codex_cli"), runtime_config={})
        self.assertEqual(INPAINT_MODEL_ID, route.model_id)
        self.assertEqual({"provider": "codex_cli"}, route.config)

    def test_server_config_picks_provider_and_model(self) -> None:
        route = inpaint_route(
            _ctx(), runtime_config={"TOWA_INPAINT_PROVIDER": "factchat", "TOWA_INPAINT_MODEL_NAME": "runtime-model"}
        )
        self.assertEqual({"provider": "factchat", "model_name": "runtime-model"}, route.config)

    def test_server_model_name_applies_to_the_default_provider(self) -> None:
        route = translation_route(_ctx(), runtime_config={"TOWA_TRANSLATION_MODEL_NAME": "served-model"})
        self.assertEqual("openai_compatible", route.config["provider"])
        self.assertEqual("served-model", route.config["model_name"])

    def test_misconfigured_provider_fails_loudly(self) -> None:
        with self.assertRaises(UnknownProviderError):
            inpaint_route(_ctx(), runtime_config={"TOWA_INPAINT_PROVIDER": "nanobanana"})


class PersonalProviderRoutingTests(unittest.TestCase):
    def test_factchat_routes_every_stage_to_the_gateway(self) -> None:
        ctx = _personal("factchat", {"factchat": USER_KEY})
        translation = translation_route(ctx, runtime_config={})
        self.assertEqual(OPENAI_COMPATIBLE_TRANSLATION_MODEL_ID, translation.model_id)
        self.assertEqual("factchat", translation.config["provider"])
        self.assertEqual(FACTCHAT_GATEWAY_BASE_URL, translation.config["base_url"])
        self.assertNotIn("api_key", translation.config)
        self.assertEqual({"provider": "factchat", "model_name": "gemini-3.1-flash-image-preview"}, inpaint_route(ctx, runtime_config={}).config)

    def test_gemini_routes_to_the_gemini_developer_api(self) -> None:
        ctx = _personal("gemini", {"gemini": USER_KEY})
        translation = translation_route(ctx, runtime_config={})
        self.assertEqual(VERTEX_TRANSLATION_MODEL_ID, translation.model_id)
        self.assertEqual("gemini", translation.config["provider"])
        self.assertEqual(GEMINI_TEXT_MODEL, translation.config["model_name"])
        self.assertIs(False, translation.config["gemini_vertexai"])
        self.assertEqual("gemini", inpaint_route(ctx, runtime_config={}).config["provider"])


class PersonalModeJobTests(unittest.TestCase):
    def _manager(self) -> ModelJobManager:
        def no_service_calls():
            raise AssertionError("personal-key jobs must not call service_engine for a usage hold")

        return ModelJobManager(service_client_factory=no_service_calls)

    def test_personal_mode_skips_the_platform_credit_hold(self) -> None:
        submission = SimpleNamespace(runtime_context=_personal("factchat", {"factchat": USER_KEY}))
        self.assertIsNone(self._manager()._authorize_usage_hold(submission))

    def test_unknown_personal_provider_is_rejected(self) -> None:
        submission = SimpleNamespace(runtime_context=_personal("openrouter"))
        with self.assertRaises(ModelJobError) as caught:
            self._manager()._normalized_submission(submission, authorization="Bearer s")
        self.assertEqual("invalid_personal_provider", caught.exception.code)
        self.assertEqual(422, caught.exception.status_code)


if __name__ == "__main__":
    unittest.main()
