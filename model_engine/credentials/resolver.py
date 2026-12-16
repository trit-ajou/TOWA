from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Optional

from ..config.runtime_config import load_runtime_config, runtime_config_value
from ..contracts.credentials import BillingMode, CredentialBinding, CredentialSource, ResolvedCredential
from ..contracts.stages import ExecutionMode, StageRuntimeContext
from ..providers import BUILTIN_PROVIDERS, CredentialKind, ProviderRegistry, ProviderSpec
from .policy import is_personal_saas


class CredentialResolutionError(RuntimeError):
    """Raised when a stage credential cannot be resolved safely."""


class CredentialResolver(ABC):
    @abstractmethod
    def resolve_for_stage(
        self,
        *,
        stage_name: str,
        runtime_context: StageRuntimeContext,
        stage_config: dict[str, object],
    ) -> tuple[dict[str, CredentialBinding], dict[str, ResolvedCredential]]:
        raise NotImplementedError


class DefaultCredentialResolver(CredentialResolver):
    """Resolve credential bindings from the documented defaults."""

    def __init__(
        self,
        *,
        environ: Optional[dict[str, str]] = None,
        credentials_file: Optional[str] = None,
        runtime_config: Optional[dict[str, object]] = None,
        providers: Optional[ProviderRegistry] = None,
    ) -> None:
        self._providers = providers or BUILTIN_PROVIDERS
        self._environ = environ if environ is not None else dict(os.environ)
        self._runtime_config = (
            runtime_config
            if runtime_config is not None
            else load_runtime_config(environ=self._environ)
        )
        self._credentials_file = credentials_file or self._environ.get(
            "TOWA_CREDENTIALS_FILE",
            str(Path.home() / ".config" / "towa" / "model_engine" / "credentials.json"),
        )

    def resolve_for_stage(
        self,
        *,
        stage_name: str,
        runtime_context: StageRuntimeContext,
        stage_config: dict[str, object],
    ) -> tuple[dict[str, CredentialBinding], dict[str, ResolvedCredential]]:
        provider_id = stage_config.get("provider")
        if not isinstance(provider_id, str) or not provider_id:
            # Stages that call no external provider (detection, OCR, planning).
            return {}, {}
        spec = self._providers.get(provider_id)
        if runtime_context.mode not in spec.modes:
            raise CredentialResolutionError(
                f"Provider {provider_id} is not available in {runtime_context.mode.value} mode"
            )
        if spec.credential_kind is CredentialKind.CODEX_LOGIN:
            return self._worker_identity_binding(provider_id)

        session_secret = runtime_context.session_provider_secrets.get(provider_id)
        if runtime_context.mode is ExecutionMode.SAAS:
            if is_personal_saas(runtime_context):
                if not spec.personal_saas:
                    raise CredentialResolutionError(f"Personal key mode does not offer provider={provider_id}")
                # Personal-key mode skips the platform credit hold, so it must never
                # fall back to the platform key: the user's key or nothing.
                if not session_secret:
                    raise CredentialResolutionError(
                        f"Personal key mode requires your own key for provider={provider_id}"
                    )
                return self._session_binding(provider_id, session_secret)
            # Platform mode is billed to credits: always the platform key, even if
            # the request happens to carry a user key.
            return self._resolve_platform_binding(spec)

        # Local: a per-request key wins, else the locally persisted one.
        if session_secret:
            return self._session_binding(provider_id, session_secret)
        return self._resolve_local_binding(spec)

    def _worker_identity_binding(
        self,
        provider: str,
    ) -> tuple[dict[str, CredentialBinding], dict[str, ResolvedCredential]]:
        # The provider runs on this machine's own sign-in (e.g. Codex CLI); there is no secret to hand over.
        binding = CredentialBinding(
            provider=provider,
            credential_source=CredentialSource.WORKER_IDENTITY,
            credential_id=f"worker/{provider}",
            credential_version="login",
            billing_mode=BillingMode.USER_DIRECT,
        )
        return {"primary_provider": binding}, {"primary_provider": ResolvedCredential(binding=binding)}

    def _resolve_platform_binding(
        self,
        spec: ProviderSpec,
    ) -> tuple[dict[str, CredentialBinding], dict[str, ResolvedCredential]]:
        provider = spec.provider_id
        env_key = spec.platform_key_env
        secret = runtime_config_value(
            self._runtime_config,
            env_key,
            aliases=provider_api_key_aliases(provider),
            environ=self._environ,
        )
        if not secret:
            if spec.credential_kind is CredentialKind.OPTIONAL_API_KEY:
                return {}, {}
            raise CredentialResolutionError(
                f"Missing platform credential for provider={provider} env={env_key}"
            )

        version = runtime_config_value(
            self._runtime_config,
            _platform_version_env(provider),
            default=_today_version(),
            aliases=_provider_version_aliases(provider),
            environ=self._environ,
        )
        binding = CredentialBinding(
            provider=provider,
            credential_source=CredentialSource.PLATFORM_MANAGED,
            credential_id=f"platform/{provider}/default",
            credential_version=version,
            billing_mode=BillingMode.PLATFORM_CREDIT,
        )
        resolved = ResolvedCredential(binding=binding, secrets={"api_key": secret})
        return {"primary_provider": binding}, {"primary_provider": resolved}

    def _session_binding(
        self,
        provider: str,
        session_secret: str,
    ) -> tuple[dict[str, CredentialBinding], dict[str, ResolvedCredential]]:
        # A per-request user key (USER_PERSONAL_SESSION); billed to the user, never persisted.
        binding = CredentialBinding(
            provider=provider,
            credential_source=CredentialSource.USER_PERSONAL_SESSION,
            credential_id=f"session/{provider}/active",
            credential_version="session",
            billing_mode=BillingMode.USER_DIRECT,
        )
        resolved = ResolvedCredential(binding=binding, secrets={"api_key": session_secret})
        return {"primary_provider": binding}, {"primary_provider": resolved}

    def _resolve_local_binding(
        self,
        spec: ProviderSpec,
    ) -> tuple[dict[str, CredentialBinding], dict[str, ResolvedCredential]]:
        provider = spec.provider_id
        persisted = self._read_persisted_provider(provider)
        if not persisted:
            if spec.credential_kind is CredentialKind.OPTIONAL_API_KEY:
                return {}, {}
            raise CredentialResolutionError(
                f"Missing local credential for provider={provider} file={self._credentials_file}"
            )

        binding = CredentialBinding(
            provider=provider,
            credential_source=CredentialSource.USER_PERSONAL_PERSISTED,
            credential_id=f"user/local/{provider}",
            credential_version=str(persisted.get("updated_at") or "persisted"),
            billing_mode=BillingMode.USER_DIRECT,
        )
        resolved = ResolvedCredential(binding=binding, secrets={"api_key": str(persisted["api_key"])})
        return {"primary_provider": binding}, {"primary_provider": resolved}

    def _read_persisted_provider(self, provider: str) -> Optional[dict[str, object]]:
        path = Path(self._credentials_file)
        if not path.exists():
            return None
        data = json.loads(path.read_text())
        providers = data.get("providers", {})
        entry = providers.get(provider)
        if not isinstance(entry, dict):
            return None
        if not entry.get("api_key"):
            return None
        return entry


def _platform_version_env(provider: str) -> str:
    normalized = provider.upper().replace("-", "_")
    return f"TOWA_PLATFORM_PROVIDER_{normalized}_CREDENTIAL_VERSION"


def provider_api_key_aliases(provider: str) -> tuple[str, ...]:
    normalized = provider.upper().replace("-", "_")
    return (
        f"TOWA_{normalized}_API_KEY",
        f"{provider}_api_key",
        f"providers.{provider}.api_key",
    )


def _provider_version_aliases(provider: str) -> tuple[str, ...]:
    return (
        f"{provider}_credential_version",
        f"providers.{provider}.credential_version",
    )


def _today_version() -> str:
    return datetime.now(timezone.utc).date().isoformat()
