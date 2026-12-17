"""Which provider, model and adapter each AI stage of a job uses.

Precedence, decided per stage:
1. SaaS personal mode: the user's chosen provider at its default model.
2. Local mode: the client's runtime metadata (`<stage>_provider`, `<stage>_model_name`,
   `openai_compatible_base_url`). SaaS ignores these so a client can never redirect
   the platform key to another endpoint or model.
3. Server runtime config (`TOWA_<STAGE>_PROVIDER`, else the built-in default; `TOWA_<STAGE>_MODEL_NAME`).
A model name only applies together with the provider chosen at the same level.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Optional

from ..builtin_models import INPAINT_MODEL_ID, TRANSLATION_MODEL_ID
from ..config.runtime_config import runtime_config_value
from ..contracts.stages import ExecutionMode, StageRuntimeContext
from ..credentials.policy import personal_provider
from ..providers import BUILTIN_PROVIDERS, Capability, ProviderRegistry
from ..providers.image_edit.gemini import gemini_use_vertex

DEFAULT_INPAINT_PROVIDER = "gemini"
DEFAULT_TRANSLATION_PROVIDER = "openai_compatible"


@dataclass(frozen=True)
class StageRoute:
    model_id: str
    config: dict[str, object]


def inpaint_route(
    runtime_context: StageRuntimeContext,
    *,
    runtime_config: Mapping[str, object],
    providers: Optional[ProviderRegistry] = None,
) -> StageRoute:
    registry = providers or BUILTIN_PROVIDERS
    provider_id, model_name = _choose(runtime_context, runtime_config, "inpaint", DEFAULT_INPAINT_PROVIDER)
    spec = registry.require(provider_id, Capability.IMAGE_EDIT)
    assert spec.image_edit is not None
    config: dict[str, object] = {"provider": provider_id}
    model_name = model_name or spec.image_edit.default_model
    if model_name:
        config["model_name"] = model_name
    return StageRoute(model_id=INPAINT_MODEL_ID, config=config)


def translation_route(
    runtime_context: StageRuntimeContext,
    *,
    runtime_config: Mapping[str, object],
    providers: Optional[ProviderRegistry] = None,
) -> StageRoute:
    registry = providers or BUILTIN_PROVIDERS
    provider_id, model_name = _choose(runtime_context, runtime_config, "translation", DEFAULT_TRANSLATION_PROVIDER)
    spec = registry.require(provider_id, Capability.TEXT_CHAT)
    chat = spec.text_chat
    assert chat is not None
    if runtime_context.mode not in spec.modes:
        raise ValueError(f"Provider {provider_id} is unavailable in {runtime_context.mode.value} mode")
    config: dict[str, object] = {"provider": provider_id, "model_name": model_name or chat.default_model}
    if provider_id == "gemini":
        config["gemini_vertexai"] = gemini_use_vertex()
    base_url = chat.base_url
    if provider_id == "openai_compatible":
        endpoint = _client_metadata(runtime_context, "openai_compatible_base_url")
        if endpoint:
            # A different endpoint must not receive the server's private model identifier.
            base_url = str(endpoint)
            config["model_name"] = _client_metadata(runtime_context, "translation_model_name") or chat.default_model
        else:
            base_url = runtime_config_value(runtime_config, "TOWA_OPENAI_COMPATIBLE_BASE_URL") or base_url
    if base_url:
        config["base_url"] = base_url
    return StageRoute(model_id=TRANSLATION_MODEL_ID, config=config)


def _choose(
    runtime_context: StageRuntimeContext,
    runtime_config: Mapping[str, object],
    stage: str,
    default_provider: str,
) -> tuple[str, Optional[str]]:
    personal = personal_provider(runtime_context)
    if personal:
        return personal, None
    client_provider = _client_metadata(runtime_context, f"{stage}_provider")
    if client_provider:
        return str(client_provider), _optional_str(_client_metadata(runtime_context, f"{stage}_model_name"))
    # The server's model setting also covers its default provider (a deployment may pin
    # only the model, e.g. the translation model of the default openai_compatible server).
    provider = runtime_config_value(runtime_config, f"TOWA_{stage.upper()}_PROVIDER") or default_provider
    return provider, _optional_str(runtime_config_value(runtime_config, f"TOWA_{stage.upper()}_MODEL_NAME"))


def _client_metadata(runtime_context: StageRuntimeContext, key: str) -> object | None:
    if runtime_context.mode is ExecutionMode.SAAS:
        return None
    return runtime_context.metadata.get(key)


def _optional_str(value: object | None) -> Optional[str]:
    return str(value) if value else None
