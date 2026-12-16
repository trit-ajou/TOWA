from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Callable, Optional

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from PIL import Image

from model_engine.builtin_models import (
    CRAFT_TEXT_DETECTION_MODEL_ID,
    MANGA_OCR_MODEL_ID,
    register_craft_text_detection_model,
    register_inpaint_model,
    register_manga_ocr_model,
    register_openai_compatible_translation_model,
    register_vertex_translation_model,
)
from model_engine.contracts.artifacts import ArtifactDescriptor
from model_engine.contracts.document_ir import DocumentIR
from model_engine.contracts.models import StageKind
from model_engine.contracts.stages import StageRequest, StageResponse
from model_engine.models import ModelRegistry
from model_engine.orchestrator import PipelineOrchestrator
from model_engine.scripts.provider_cli import add_stage_provider_arguments, routed_local_context
from model_engine.stages import AdapterBackedStage, Stage, run_mask_or_erase_planning


class FunctionStage(Stage):
    """Wrap planner-like handlers so we can compose them with the orchestrator."""

    def __init__(
        self,
        stage_name: str,
        handler: Callable[[StageRequest], StageResponse],
        *,
        config: Optional[dict[str, object]] = None,
    ) -> None:
        self._stage_name = stage_name
        self._handler = handler
        self._config = dict(config or {})

    @property
    def stage_name(self) -> str:
        return self._stage_name

    def stage_config(self) -> dict[str, object]:
        return dict(self._config)

    def run(self, request: StageRequest) -> StageResponse:
        return self._handler(request)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run built-in CRAFT -> OCR -> translation -> planner -> inpaint on a sample image."
    )
    parser.add_argument(
        "--image",
        default="model_engine/samples/dlsite/sample.jpg",
        help="Path to the input image file.",
    )
    parser.add_argument(
        "--workspace",
        default="model_engine/.runtime",
        help="Directory used for generated stage artifacts.",
    )
    add_stage_provider_arguments(parser, ("translation", "inpaint"))
    parser.add_argument(
        "--source-language",
        default="Japanese",
        help="Source language label passed to the translation stage.",
    )
    parser.add_argument(
        "--target-language",
        default="Korean",
        help="Target language label passed to the translation stage.",
    )
    parser.add_argument(
        "--text-threshold",
        type=float,
        default=0.7,
        help="CRAFT text threshold.",
    )
    parser.add_argument(
        "--link-threshold",
        type=float,
        default=0.4,
        help="CRAFT link threshold.",
    )
    parser.add_argument(
        "--low-text",
        type=float,
        default=0.4,
        help="CRAFT low text threshold.",
    )
    parser.add_argument(
        "--writing-mode-hint",
        default="vertical",
        help="Default writing mode hint passed to the OCR stage.",
    )
    parser.add_argument(
        "--padding",
        type=int,
        default=12,
        help="Pixel padding added around each detected text region before inpaint.",
    )
    args = parser.parse_args()

    image_path = Path(args.image).resolve()
    if not image_path.exists():
        raise FileNotFoundError(f"Image not found: {image_path}")

    workspace_path = Path(args.workspace).resolve()
    workspace_path.mkdir(parents=True, exist_ok=True)
    runtime_context, routes = routed_local_context(
        args, ("translation", "inpaint"), workspace_uri=workspace_path.as_uri(), requested_by="run_pipeline_sample"
    )
    translation, inpaint = routes["translation"], routes["inpaint"]

    with Image.open(image_path) as image:
        width, height = image.size

    document = DocumentIR(
        id="sample_document",
        name=image_path.name,
        width=int(width),
        height=int(height),
    )
    input_artifact = ArtifactDescriptor(
        artifact_ref="artifact://sample/input_bitmap",
        kind="bitmap",
        media_type=_media_type_for_suffix(image_path.suffix),
        uri=image_path.as_uri(),
        width=int(width),
        height=int(height),
        metadata={"role": "input_page"},
    )

    registry = ModelRegistry()
    register_craft_text_detection_model(registry)
    register_manga_ocr_model(registry)
    register_vertex_translation_model(registry)
    register_openai_compatible_translation_model(registry)
    register_inpaint_model(registry)

    translation_stage = AdapterBackedStage(
        "translation",
        stage_kind=StageKind.TRANSLATION,
        registry=registry,
        preferred_model_id=translation.model_id,
        config={
            **translation.config,
            "source_language": args.source_language,
            "target_language": args.target_language,
        },
    )

    stages: list[Stage] = [
        AdapterBackedStage(
            "text_detection",
            stage_kind=StageKind.TEXT_DETECTION,
            registry=registry,
            preferred_model_id=CRAFT_TEXT_DETECTION_MODEL_ID,
            config={
                "input_artifact_ref": input_artifact.artifact_ref,
                "text_threshold": args.text_threshold,
                "link_threshold": args.link_threshold,
                "low_text": args.low_text,
            },
        ),
        AdapterBackedStage(
            "ocr",
            stage_kind=StageKind.OCR,
            registry=registry,
            preferred_model_id=MANGA_OCR_MODEL_ID,
            config={
                "input_artifact_ref": input_artifact.artifact_ref,
                "writing_mode_hint": args.writing_mode_hint,
                "region_padding": 12,
                "merge_regions": True,
                "merge_gap_px": 24,
                "merge_min_overlap_ratio": 0.25,
                "reading_order_mode": "vertical_rtl",
                "min_ocr_region_area_px": 160,
                "min_ocr_region_area_ratio": 0.00015,
                "max_text_density_per_1000_px2": 1.5,
                "small_region_long_text_area_px": 6000,
                "small_region_long_text_area_ratio": 0.004,
                "small_region_long_text_min_chars": 16,
                "hallucination_action": "mark",
            },
        ),
        translation_stage,
        FunctionStage(
            "mask_or_erase_planning",
            run_mask_or_erase_planning,
            config={
                "input_artifact_ref": input_artifact.artifact_ref,
                "padding": args.padding,
                "target_layer_id": "layer_inpainting",
            },
        ),
        AdapterBackedStage(
            "inpaint",
            stage_kind=StageKind.INPAINT,
            registry=registry,
            preferred_model_id=inpaint.model_id,
            config={
                "input_artifact_ref": input_artifact.artifact_ref,
                **inpaint.config,
                "target_layer_id": "layer_inpainting",
            },
        ),
    ]

    orchestrator = PipelineOrchestrator()
    result = orchestrator.run(
        document=document,
        stages=stages,
        runtime_context=runtime_context,
        initial_artifacts={input_artifact.artifact_ref: input_artifact},
        job_id="job_pipeline_sample",
        pipeline_id="pipe_pipeline_sample",
    )

    summary = {
        "status": result.status.value,
        "text_blocks": [
            {
                "block_id": block.block_id,
                "source_lang_text": block.source_lang_text,
                "translated_text": block.translated_text,
                "reading_order": block.reading_order,
                "writing_mode": block.writing_mode,
                "source_region_ref": block.source_region_ref,
            }
            for block in result.document.text_blocks
        ],
        "document_layers": [
            {
                "id": layer.id,
                "name": layer.name,
                "source_ref": layer.source_ref,
                "props": layer.props,
            }
            for layer in result.document.layers
        ],
        "stage_meta": result.document.stage_meta,
        "stage_reports": [
            {
                "stage_name": report.stage_name,
                "status": report.status.value,
                "metrics": report.metrics,
                "error_code": report.error_code,
                "error_message": report.error_message,
                "output_refs": report.output_refs,
            }
            for report in result.stage_reports
        ],
        "artifacts": {
            artifact_ref: {
                "kind": artifact.kind,
                "uri": artifact.uri,
                "status": artifact.status.value,
                "metadata": artifact.metadata,
            }
            for artifact_ref, artifact in result.artifacts.items()
        },
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0 if result.status.value in {"succeeded", "partial"} else 1


def _media_type_for_suffix(suffix: str) -> str:
    normalized = suffix.lower()
    if normalized in {".jpg", ".jpeg"}:
        return "image/jpeg"
    if normalized == ".webp":
        return "image/webp"
    return "image/png"


if __name__ == "__main__":
    raise SystemExit(main())
