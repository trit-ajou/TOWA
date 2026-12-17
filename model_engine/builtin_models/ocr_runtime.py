from functools import lru_cache
from threading import Lock
from typing import Any

from PIL import Image

_LOCK = Lock()


@lru_cache(maxsize=1)
def _recognizer() -> Any:
    try:
        from manga_ocr import MangaOcr
    except ImportError as exc:
        raise RuntimeError("Install manga-ocr to run the built-in OCR stage.") from exc
    return MangaOcr()


def recognize(image: Image.Image) -> str:
    # Serialize first load and generation on this shared model, independently of CRAFT.
    with _LOCK:
        return _recognizer()(image)
