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
from .openai_compatible_translation import (
    OPENAI_COMPATIBLE_DEFAULT_BASE_URL,
    OPENAI_COMPATIBLE_DEFAULT_MODEL,
    OPENAI_COMPATIBLE_TRANSLATION_MODEL_ID,
    build_openai_compatible_translation_adapter,
    build_openai_compatible_translation_manifest,
    openai_compatible_translation_handler,
    register_openai_compatible_translation_model,
    run_openai_compatible_translation,
)
from .vertex_translation import (
    VERTEX_TRANSLATION_DEFAULT_MODEL,
    VERTEX_TRANSLATION_MODEL_ID,
    build_vertex_translation_adapter,
    build_vertex_translation_manifest,
    register_vertex_translation_model,
    run_vertex_translation,
    vertex_translation_handler,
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
    "OPENAI_COMPATIBLE_DEFAULT_BASE_URL",
    "OPENAI_COMPATIBLE_DEFAULT_MODEL",
    "OPENAI_COMPATIBLE_TRANSLATION_MODEL_ID",
    "VERTEX_TRANSLATION_DEFAULT_MODEL",
    "VERTEX_TRANSLATION_MODEL_ID",
    "build_craft_text_detection_adapter",
    "build_craft_text_detection_manifest",
    "build_manga_ocr_adapter",
    "build_manga_ocr_manifest",
    "build_openai_compatible_translation_adapter",
    "build_openai_compatible_translation_manifest",
    "build_vertex_translation_adapter",
    "build_vertex_translation_manifest",
    "craft_text_detection_handler",
    "manga_ocr_handler",
    "openai_compatible_translation_handler",
    "register_openai_compatible_translation_model",
    "register_vertex_translation_model",
    "register_craft_text_detection_model",
    "register_manga_ocr_model",
    "run_openai_compatible_translation",
    "run_vertex_translation",
    "vertex_translation_handler",
]
