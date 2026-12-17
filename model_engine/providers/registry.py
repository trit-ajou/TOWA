"""First-class registry of AI providers.

A provider is a vendor account/gateway (gemini, factchat, openai, ...), not a pipeline
stage. Stages ask the registry for a capability (image edit, text chat) of a provider id,
and credentials are keyed by the same id, so one user key serves every stage it can.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Iterable, Optional, Protocol

from ..contracts.stages import ExecutionMode


class Capability(str, Enum):
    IMAGE_EDIT = "image_edit"
    TEXT_CHAT = "text_chat"


class CredentialKind(str, Enum):
    API_KEY = "api_key"
    # Local OpenAI-compatible servers (LM Studio, vLLM) often run without auth.
    OPTIONAL_API_KEY = "optional_api_key"
    # Uses the machine's signed-in Codex CLI session; there is no key to resolve.
    CODEX_LOGIN = "codex_login"


class UnknownProviderError(LookupError):
    """Raised for an unregistered provider id or a capability the provider lacks."""


@dataclass(frozen=True)
class ImageEditRequest:
    image_png: bytes
    prompt: str
    model: Optional[str]
    # Providers that cannot take a mask ignore it; callers still composite with their own mask.
    mask_png: Optional[bytes] = None


class ImageEditFn(Protocol):
    def __call__(self, request: ImageEditRequest, *, api_key: Optional[str]) -> bytes: ...


@dataclass(frozen=True)
class ImageEditSupport:
    edit: ImageEditFn
    # None lets the provider pick (Codex CLI chooses its own image model).
    default_model: Optional[str]
    accepts_mask: bool = False


@dataclass(frozen=True)
class TextChatRequest:
    model: str
    instructions: str
    content: str
    base_url: str = ""
    temperature: float = 0.1
    timeout_seconds: float = 120
    max_tokens: Optional[int] = None
    response_format_json: bool = False
    gemini_vertexai: bool = False


class TextChatFn(Protocol):
    def __call__(self, request: TextChatRequest, *, api_key: Optional[str]) -> str: ...


@dataclass(frozen=True)
class TextChatSupport:
    default_model: str
    chat: TextChatFn
    base_url: str = ""


@dataclass(frozen=True)
class ProviderSpec:
    provider_id: str
    display_name: str
    credential_kind: CredentialKind
    modes: frozenset[ExecutionMode]
    # Offered to signed-in SaaS users who bring their own key.
    personal_saas: bool = False
    image_edit: Optional[ImageEditSupport] = None
    text_chat: Optional[TextChatSupport] = None

    @property
    def platform_key_env(self) -> str:
        return f"TOWA_PLATFORM_PROVIDER_{self.provider_id.upper()}_API_KEY"

    def supports(self, capability: Capability) -> bool:
        if capability is Capability.IMAGE_EDIT:
            return self.image_edit is not None
        return self.text_chat is not None


class ProviderRegistry:
    def __init__(self, specs: Iterable[ProviderSpec] = ()) -> None:
        self._specs: dict[str, ProviderSpec] = {}
        for spec in specs:
            self.register(spec)

    def register(self, spec: ProviderSpec) -> None:
        if spec.provider_id in self._specs:
            raise ValueError(f"Duplicate provider registration: {spec.provider_id}")
        self._specs[spec.provider_id] = spec

    def get(self, provider_id: str) -> ProviderSpec:
        try:
            return self._specs[provider_id]
        except KeyError as exc:
            known = ", ".join(sorted(self._specs))
            raise UnknownProviderError(f"Unknown provider: {provider_id} (known: {known})") from exc

    def require(self, provider_id: str, capability: Capability) -> ProviderSpec:
        spec = self.get(provider_id)
        if not spec.supports(capability):
            raise UnknownProviderError(f"Provider {provider_id} does not support {capability.value}")
        return spec

    def all(self) -> list[ProviderSpec]:
        return list(self._specs.values())

    def with_capability(self, capability: Capability) -> list[ProviderSpec]:
        return [spec for spec in self._specs.values() if spec.supports(capability)]

    def personal_saas_ids(self) -> tuple[str, ...]:
        return tuple(sorted(spec.provider_id for spec in self._specs.values() if spec.personal_saas))
