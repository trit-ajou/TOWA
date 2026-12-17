from __future__ import annotations

import base64
import json
import os
from typing import Optional
from urllib import error, request

from ..registry import ImageEditRequest

OPENAI_DEFAULT_BASE_URL = "https://api.openai.com/v1"
OPENAI_IMAGE_EDIT_MODEL = "gpt-image-2.6-sunburst"


def edit_with_openai(request_: ImageEditRequest, *, api_key: Optional[str]) -> bytes:
    if not api_key:
        raise RuntimeError("OpenAI image edit requires an API key")
    payload: dict[str, object] = {
        "model": request_.model,
        "prompt": request_.prompt,
        "images": [{"image_url": _data_url(request_.image_png)}],
    }
    if request_.mask_png is not None:
        # GPT Image treats the mask as guidance only; callers still composite with their own mask.
        payload["mask"] = {"image_url": _data_url(request_.mask_png)}

    base_url = os.environ.get("TOWA_OPENAI_BASE_URL") or OPENAI_DEFAULT_BASE_URL
    req = request.Request(
        base_url.rstrip("/") + "/images/edits",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
    )
    req.add_header("Authorization", f"Bearer {api_key}")
    req.add_header("Content-Type", "application/json")
    try:
        with request.urlopen(req, timeout=300.0) as resp:
            response_payload = json.loads(resp.read().decode("utf-8"))
    except error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"OpenAI image edit failed: HTTP {exc.code}: {raw}") from exc

    data = response_payload.get("data") if isinstance(response_payload, dict) else None
    encoded = data[0].get("b64_json") if isinstance(data, list) and data and isinstance(data[0], dict) else None
    if not encoded:
        raise RuntimeError("OpenAI image edit response did not include data[0].b64_json")
    return base64.b64decode(encoded)


def _data_url(png: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")
