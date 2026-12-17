"""AI provider registry: vendors, their capabilities, and how to call them."""

from .builtin import (
    BUILTIN_PROVIDERS,
    GEMINI_IMAGE_EDIT_MODEL,
    GEMINI_TEXT_MODEL,
    OPENAI_COMPATIBLE_DEFAULT_BASE_URL,
    OPENAI_COMPATIBLE_DEFAULT_MODEL,
    build_builtin_provider_registry,
)
from .registry import (
    Capability,
    TextChatRequest,
    TextChatFn,
    CredentialKind,
    ImageEditFn,
    ImageEditRequest,
    ImageEditSupport,
    ProviderRegistry,
    ProviderSpec,
    TextChatSupport,
    UnknownProviderError,
)

__all__ = [
    "BUILTIN_PROVIDERS",
    "Capability",
    "TextChatRequest",
    "TextChatFn",
    "CredentialKind",
    "GEMINI_IMAGE_EDIT_MODEL",
    "GEMINI_TEXT_MODEL",
    "ImageEditFn",
    "ImageEditRequest",
    "ImageEditSupport",
    "OPENAI_COMPATIBLE_DEFAULT_BASE_URL",
    "OPENAI_COMPATIBLE_DEFAULT_MODEL",
    "ProviderRegistry",
    "ProviderSpec",
    "TextChatSupport",
    "UnknownProviderError",
    "build_builtin_provider_registry",
]
