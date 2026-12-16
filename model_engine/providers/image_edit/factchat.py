from __future__ import annotations

import base64
from io import BytesIO
import json
from typing import Any, Optional
from urllib import error, request

from PIL import Image

from ..registry import ImageEditRequest

FACTCHAT_GATEWAY_BASE_URL = "https://factchat-cloud.mindlogic.ai/v1/gateway"
# OpenAI-images style gateway endpoint; the trailing slash is part of the route. It also
# serves gpt-image-* models for accounts that expose them, not only gemini-*-image.
FACTCHAT_IMAGE_GEN_URL = f"{FACTCHAT_GATEWAY_BASE_URL}/images/generate/"

_SUPPORTED_ASPECT_RATIOS = (
    ("1:1", 1.0), ("2:3", 2 / 3), ("3:2", 3 / 2),
    ("3:4", 3 / 4), ("4:3", 4 / 3), ("9:16", 9 / 16), ("16:9", 16 / 9),
)


def edit_with_factchat(request_: ImageEditRequest, *, api_key: Optional[str]) -> bytes:
    if not api_key:
        raise RuntimeError("FactChat image edit requires an API key")
    data_url = "data:image/png;base64," + base64.b64encode(request_.image_png).decode("ascii")
    width, height = Image.open(BytesIO(request_.image_png)).size
    # `input_images` (NOT `image`) is what puts the gateway into edit mode — otherwise it
    # generates a brand-new image from the prompt. aspect_ratio keeps the output near the
    # page orientation instead of the default square (the pipeline still fits it to page size).
    payload = {
        "model": request_.model,
        "prompt": request_.prompt,
        "input_images": [data_url],
        "aspect_ratio": _nearest_supported_aspect_ratio(width, height),
    }
    req = request.Request(FACTCHAT_IMAGE_GEN_URL, data=json.dumps(payload).encode("utf-8"), method="POST")
    req.add_header("Authorization", f"Bearer {api_key}")
    req.add_header("Accept", "application/json")
    req.add_header("Content-Type", "application/json")
    # Cloudflare in front of the gateway rejects Python's default UA (error 1010).
    req.add_header("User-Agent", "curl/8.7.1")
    try:
        with request.urlopen(req, timeout=180.0) as resp:
            response_payload = json.loads(resp.read().decode("utf-8"))
    except error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"FactChat image edit failed: HTTP {exc.code}: {raw}") from exc

    image_bytes = _extract_image_bytes(response_payload)
    if image_bytes is None:
        keys = sorted(response_payload.keys()) if isinstance(response_payload, dict) else []
        raise RuntimeError(f"FactChat image edit response did not include an image: keys={keys}")
    return image_bytes


def _nearest_supported_aspect_ratio(width: int, height: int) -> str:
    ratio = width / height if height else 1.0
    return min(_SUPPORTED_ASPECT_RATIOS, key=lambda item: abs(item[1] - ratio))[0]


def _extract_image_bytes(payload: Any) -> Optional[bytes]:
    if isinstance(payload, str):
        return _decode_image_value(payload)
    if isinstance(payload, list):
        for item in payload:
            image_bytes = _extract_image_bytes(item)
            if image_bytes is not None:
                return image_bytes
        return None
    if not isinstance(payload, dict):
        return None

    # The gateway has returned images under several keys across model versions.
    for key in (
        "generated_images",
        "data",
        "images",
        "output",
        "image",
        "image_bytes",
        "url",
        "b64_json",
        "base64",
        "image_url",
    ):
        image_bytes = _extract_image_bytes(payload.get(key))
        if image_bytes is not None:
            return image_bytes
    return None


def _decode_image_value(value: str) -> Optional[bytes]:
    if value.startswith("data:image/"):
        _, encoded = value.split(",", 1)
        return base64.b64decode(encoded)
    if value.startswith("http://") or value.startswith("https://"):
        with request.urlopen(value, timeout=180.0) as resp:
            return resp.read()
    try:
        return base64.b64decode(value, validate=True)
    except Exception:
        return None
