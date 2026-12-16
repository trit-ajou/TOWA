"""Provider selection and API keys for the local sample/evaluation scripts.

Scripts run in LOCAL mode and hand keys to the pipeline as per-request session
secrets keyed by provider id, the same shape the UI sends.
"""
from __future__ import annotations

import argparse
import os
from typing import Mapping, Optional

from model_engine.api.provider_routing import StageRoute, inpaint_route, translation_route
from model_engine.config.runtime_config import load_runtime_config, runtime_config_value
from model_engine.contracts.stages import ExecutionMode, StageRuntimeContext
from model_engine.credentials.resolver import provider_api_key_aliases
from model_engine.providers import BUILTIN_PROVIDERS, Capability, CredentialKind


def add_provider_argument(parser: argparse.ArgumentParser, flag: str, capability: Capability, default: str) -> None:
    choices = sorted(spec.provider_id for spec in BUILTIN_PROVIDERS.with_capability(capability))
    parser.add_argument(flag, choices=choices, default=default, help=f"Provider for {capability.value}.")


def provider_api_key(
    provider_id: str,
    *,
    api_key_env: Optional[str] = None,
    runtime_config: Optional[Mapping[str, object]] = None,
) -> Optional[str]:
    """The key for provider_id, or None for keyless providers; raises if a required key is missing."""
    spec = BUILTIN_PROVIDERS.get(provider_id)
    if spec.credential_kind is CredentialKind.CODEX_LOGIN:
        return None
    # runtime_config_value only reads its first name from the environment, so the
    # env vars a developer is likely to export are checked here explicitly.
    env_names = [api_key_env] if api_key_env else [f"TOWA_{provider_id.upper()}_API_KEY", spec.platform_key_env]
    key = next((os.environ[name] for name in env_names if os.environ.get(name)), None) or runtime_config_value(
        load_runtime_config() if runtime_config is None else runtime_config,
        spec.platform_key_env,
        aliases=provider_api_key_aliases(provider_id),
    )
    if not key and spec.credential_kind is CredentialKind.API_KEY:
        raise SystemExit(
            f"Missing {provider_id} API key. Set {' or '.join(env_names)}, "
            f"or providers.{provider_id}.api_key in runtime_config.json."
        )
    return key or None


def session_secrets(keys: Mapping[str, Optional[str]]) -> dict[str, str]:
    return {provider_id: key for provider_id, key in keys.items() if key}


_STAGE_CAPABILITIES = {"translation": Capability.TEXT_CHAT, "inpaint": Capability.IMAGE_EDIT}


def add_stage_provider_arguments(parser: argparse.ArgumentParser, stages: tuple[str, ...]) -> None:
    """`--<stage>-provider/-model-name/-api-key-env`, routed exactly like an API job."""
    for stage in stages:
        choices = sorted(spec.provider_id for spec in BUILTIN_PROVIDERS.with_capability(_STAGE_CAPABILITIES[stage]))
        parser.add_argument(
            f"--{stage}-provider",
            choices=choices,
            default=None,
            help=f"Defaults to TOWA_{stage.upper()}_PROVIDER in runtime config, then the built-in default.",
        )
        parser.add_argument(f"--{stage}-model-name", default=None, help="Defaults to the provider's model.")
        parser.add_argument(f"--{stage}-api-key-env", default=None, help="Env var holding the provider key.")
    if "translation" in stages:
        parser.add_argument(
            "--openai-compatible-base-url",
            default=None,
            help="Base URL for the openai_compatible provider (LM Studio, vLLM, ...).",
        )


def routed_local_context(
    args: argparse.Namespace,
    stages: tuple[str, ...],
    *,
    workspace_uri: str,
    requested_by: str,
) -> tuple[StageRuntimeContext, dict[str, StageRoute]]:
    runtime_config = load_runtime_config()
    metadata: dict[str, object] = {}
    for stage in stages:
        for suffix in ("provider", "model_name"):
            value = getattr(args, f"{stage}_{suffix}")
            if value:
                metadata[f"{stage}_{suffix}"] = value
    if getattr(args, "openai_compatible_base_url", None):
        metadata["openai_compatible_base_url"] = args.openai_compatible_base_url
    context = StageRuntimeContext(
        mode=ExecutionMode.LOCAL,
        workspace_uri=workspace_uri,
        requested_by=requested_by,
        metadata=metadata,
    )
    route_fns = {"translation": translation_route, "inpaint": inpaint_route}
    routes = {stage: route_fns[stage](context, runtime_config=runtime_config) for stage in stages}
    context.session_provider_secrets = session_secrets(
        {
            str(route.config["provider"]): provider_api_key(
                str(route.config["provider"]),
                api_key_env=getattr(args, f"{stage}_api_key_env"),
                runtime_config=runtime_config,
            )
            for stage, route in routes.items()
        }
    )
    return context, routes
