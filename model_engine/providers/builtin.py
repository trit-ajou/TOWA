from __future__ import annotations

from ..contracts.stages import ExecutionMode
from .image_edit.codex_cli import edit_with_codex_cli
from .image_edit.factchat import FACTCHAT_GATEWAY_BASE_URL, edit_with_factchat
from .image_edit.gemini import edit_with_gemini
from .image_edit.openai import OPENAI_IMAGE_EDIT_MODEL, edit_with_openai
from .registry import (
    CredentialKind,
    ImageEditSupport,
    ProviderRegistry,
    ProviderSpec,
    TextChatSupport,
)
from .text_chat import chat_with_gemini, chat_with_openai_compatible

GEMINI_IMAGE_EDIT_MODEL = "gemini-3.1-flash-image-preview"
GEMINI_TEXT_MODEL = "gemini-3.5-flash-lite"
OPENAI_COMPATIBLE_DEFAULT_BASE_URL = "http://127.0.0.1:1234/v1"
OPENAI_COMPATIBLE_DEFAULT_MODEL = "local-model"

_ANY_MODE = frozenset({ExecutionMode.LOCAL, ExecutionMode.SAAS})


def build_builtin_provider_registry() -> ProviderRegistry:
    return ProviderRegistry(
        [
            ProviderSpec(
                provider_id="gemini",
                display_name="Google Gemini",
                credential_kind=CredentialKind.API_KEY,
                modes=_ANY_MODE,
                personal_saas=True,
                image_edit=ImageEditSupport(edit=edit_with_gemini, default_model=GEMINI_IMAGE_EDIT_MODEL),
                text_chat=TextChatSupport(default_model=GEMINI_TEXT_MODEL, chat=chat_with_gemini),
            ),
            ProviderSpec(
                provider_id="factchat",
                display_name="FactChat (Mindlogic gateway)",
                credential_kind=CredentialKind.API_KEY,
                modes=_ANY_MODE,
                personal_saas=True,
                image_edit=ImageEditSupport(edit=edit_with_factchat, default_model=GEMINI_IMAGE_EDIT_MODEL),
                text_chat=TextChatSupport(
                    default_model=GEMINI_TEXT_MODEL,
                    chat=chat_with_openai_compatible,
                    base_url=FACTCHAT_GATEWAY_BASE_URL,
                ),
            ),
            ProviderSpec(
                provider_id="openai",
                display_name="OpenAI",
                credential_kind=CredentialKind.API_KEY,
                modes=_ANY_MODE,
                image_edit=ImageEditSupport(
                    edit=edit_with_openai,
                    default_model=OPENAI_IMAGE_EDIT_MODEL,
                    accepts_mask=True,
                ),
            ),
            ProviderSpec(
                provider_id="openai_compatible",
                display_name="OpenAI-compatible server",
                credential_kind=CredentialKind.OPTIONAL_API_KEY,
                modes=_ANY_MODE,
                text_chat=TextChatSupport(
                    default_model=OPENAI_COMPATIBLE_DEFAULT_MODEL,
                    chat=chat_with_openai_compatible,
                    base_url=OPENAI_COMPATIBLE_DEFAULT_BASE_URL,
                ),
            ),
            ProviderSpec(
                provider_id="codex_cli",
                display_name="Codex CLI (local ChatGPT login)",
                credential_kind=CredentialKind.CODEX_LOGIN,
                # A personal subscription on the developer's machine; never serve SaaS users with it.
                modes=frozenset({ExecutionMode.LOCAL}),
                image_edit=ImageEditSupport(edit=edit_with_codex_cli, default_model=None),
            ),
        ]
    )


BUILTIN_PROVIDERS = build_builtin_provider_registry()
