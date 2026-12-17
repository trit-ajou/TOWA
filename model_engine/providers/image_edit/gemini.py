from __future__ import annotations

from io import BytesIO
import os
from typing import Optional

from ..registry import ImageEditRequest


def gemini_use_vertex() -> bool:
    # Default to the Gemini Developer API (AI Studio) key path. Vertex needs a GCP
    # project binding, so it stays opt-in for deployments that actually run on Vertex.
    return os.environ.get("TOWA_GEMINI_USE_VERTEX", "").strip().lower() in {"1", "true", "yes"}


def edit_with_gemini(request: ImageEditRequest, *, api_key: Optional[str]) -> bytes:
    if not api_key:
        raise RuntimeError("Gemini image edit requires an API key")
    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:
        raise RuntimeError(
            "google-genai is not installed. Add it to the local environment or Docker image before running Gemini image edit."
        ) from exc

    client = genai.Client(vertexai=gemini_use_vertex(), api_key=api_key)
    response = client.models.generate_content(
        model=request.model,
        contents=[types.Part.from_bytes(data=request.image_png, mime_type="image/png"), request.prompt],
        config=types.GenerateContentConfig(response_modalities=["TEXT", "IMAGE"]),
    )
    response_texts: list[str] = []
    for part in _iter_response_parts(response):
        text = getattr(part, "text", None)
        if isinstance(text, str) and text.strip():
            response_texts.append(text.strip())
        if getattr(part, "inline_data", None):
            return _image_part_to_png_bytes(part)
    raise RuntimeError(_missing_image_error(response, response_texts))


def _iter_response_parts(response: object) -> list[object]:
    direct_parts = getattr(response, "parts", None)
    if direct_parts:
        return list(direct_parts)

    parts: list[object] = []
    for candidate in getattr(response, "candidates", []) or []:
        content = getattr(candidate, "content", None)
        if content and getattr(content, "parts", None):
            parts.extend(list(content.parts))
    return parts


def _image_part_to_png_bytes(part: object) -> bytes:
    inline_data = getattr(part, "inline_data", None)
    raw_bytes = getattr(inline_data, "data", None)
    if isinstance(raw_bytes, (bytes, bytearray)) and raw_bytes:
        return bytes(raw_bytes)

    as_image = getattr(part, "as_image", None)
    if callable(as_image):
        image_object = as_image()
        pil_image = image_object if hasattr(image_object, "convert") else getattr(image_object, "_pil_image", None)
        if pil_image is not None and hasattr(pil_image, "convert"):
            buffer = BytesIO()
            pil_image.convert("RGBA").save(buffer, format="PNG")
            return buffer.getvalue()

    raise RuntimeError("Gemini image part could not be converted into PNG bytes")


def _missing_image_error(response: object, response_texts: list[str]) -> str:
    details: list[str] = ["Gemini response did not include an image"]
    finish_reasons = [
        str(candidate.finish_reason)
        for candidate in getattr(response, "candidates", []) or []
        if getattr(candidate, "finish_reason", None) is not None
    ]
    if finish_reasons:
        details.append(f"finish_reasons={','.join(finish_reasons)}")
    if response_texts:
        details.append(f"text_response={' | '.join(response_texts[:3])}")
    prompt_feedback = getattr(response, "prompt_feedback", None)
    if prompt_feedback is not None:
        details.append(f"prompt_feedback={prompt_feedback}")
    return ". ".join(details)
