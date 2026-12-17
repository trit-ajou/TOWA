"""Text transports. Page order, translation instructions and result mapping belong to the stage."""

from __future__ import annotations

import json
from typing import Optional
from urllib import error as urlerror
from urllib import request as urlrequest

from .registry import TextChatRequest


def chat_with_openai_compatible(request: TextChatRequest, *, api_key: Optional[str]) -> str:
    body = {
        "model": request.model,
        "messages": [
            {"role": "system", "content": request.instructions},
            {"role": "user", "content": request.content},
        ],
        "temperature": request.temperature,
    }
    if request.max_tokens is not None:
        body["max_tokens"] = request.max_tokens
    if request.response_format_json:
        body["response_format"] = {"type": "json_object"}
    return _chat_completion_response_text(
        _post_chat_completions(
            base_url=request.base_url, body=body, api_key=api_key, timeout_seconds=request.timeout_seconds
        )
    )


def chat_with_gemini(request: TextChatRequest, *, api_key: Optional[str]) -> str:
    from google import genai

    client = genai.Client(vertexai=request.gemini_vertexai, api_key=api_key)
    response = client.models.generate_content(
        model=request.model,
        contents=request.content,
        config={
            "temperature": request.temperature,
            "system_instruction": request.instructions,
            "response_mime_type": "application/json",
        },
    )
    return _response_text(response)


def _response_text(response: object) -> str:
    direct_text = getattr(response, "text", None)
    if isinstance(direct_text, str) and direct_text.strip():
        return direct_text.strip()

    parts: list[str] = []
    for candidate in getattr(response, "candidates", []) or []:
        content = getattr(candidate, "content", None)
        for part in getattr(content, "parts", []) or []:
            text = getattr(part, "text", None)
            if isinstance(text, str) and text.strip():
                parts.append(text.strip())
    if parts:
        return "\n".join(parts)
    raise RuntimeError("Vertex translation response did not include text output")


def _post_chat_completions(
    *,
    base_url: str,
    body: dict[str, object],
    api_key: Optional[str],
    timeout_seconds: float,
) -> object:
    endpoint = _chat_completions_url(base_url)
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "curl/8.7.1",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urlrequest.Request(endpoint, data=payload, headers=headers, method="POST")
    try:
        with urlrequest.urlopen(request, timeout=timeout_seconds) as response:
            response_body = response.read().decode("utf-8")
    except urlerror.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"OpenAI-compatible translation request failed: status={exc.code} body={detail}"
        ) from exc
    except urlerror.URLError as exc:
        raise RuntimeError(f"OpenAI-compatible translation endpoint unavailable: {exc}") from exc
    return json.loads(response_body)


def _chat_completions_url(base_url: str) -> str:
    normalized = base_url.rstrip("/")
    if normalized.endswith("/chat/completions"):
        return normalized
    return f"{normalized}/chat/completions"


def _chat_completion_response_text(payload: object) -> str:
    if not isinstance(payload, dict):
        raise ValueError("OpenAI-compatible response must be a JSON object")
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ValueError("OpenAI-compatible response must include choices")
    choice = choices[0]
    if not isinstance(choice, dict):
        raise ValueError("OpenAI-compatible choice must be a JSON object")
    message = choice.get("message")
    if isinstance(message, dict):
        content = message.get("content")
        if isinstance(content, str) and content.strip():
            return content.strip()
    text = choice.get("text")
    if isinstance(text, str) and text.strip():
        return text.strip()
    raise RuntimeError("OpenAI-compatible response did not include text output")
