"""Built-in model registration helpers."""

from .craft_text_detection import (
    CRAFT_TEXT_DETECTION_MODEL_ID,
    build_craft_text_detection_adapter,
    build_craft_text_detection_manifest,
    craft_text_detection_handler,
    register_craft_text_detection_model,
)
from .manga_ocr import (
    MANGA_OCR_MODEL_ID,
    build_manga_ocr_adapter,
    build_manga_ocr_manifest,
    manga_ocr_handler,
    register_manga_ocr_model,
)
from .inpaint import (
    INPAINT_DEFAULT_PROMPT,
    INPAINT_MODEL_ID,
    build_inpaint_adapter,
    build_inpaint_manifest,
    inpaint_handler,
    register_inpaint_model,
    run_inpaint,
)
from .translation import (
    TRANSLATION_MODEL_ID,
    build_translation_adapter,
    build_translation_manifest,
    register_translation_model,
    run_translation,
    translation_handler,
)

__all__ = [
    "INPAINT_DEFAULT_PROMPT",
    "INPAINT_MODEL_ID",
    "build_inpaint_adapter",
    "build_inpaint_manifest",
    "inpaint_handler",
    "register_inpaint_model",
    "run_inpaint",
    "CRAFT_TEXT_DETECTION_MODEL_ID",
    "MANGA_OCR_MODEL_ID",
    "TRANSLATION_MODEL_ID",
    "build_craft_text_detection_adapter",
    "build_craft_text_detection_manifest",
    "build_manga_ocr_adapter",
    "build_manga_ocr_manifest",
    "build_translation_adapter",
    "build_translation_manifest",
    "craft_text_detection_handler",
    "manga_ocr_handler",
    "register_translation_model",
    "register_craft_text_detection_model",
    "register_manga_ocr_model",
    "run_translation",
    "translation_handler",
]
