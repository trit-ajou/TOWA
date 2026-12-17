from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from ..builtin_models import (
    CRAFT_TEXT_DETECTION_MODEL_ID,
    MANGA_OCR_MODEL_ID,
    register_craft_text_detection_model,
    register_inpaint_model,
    register_manga_ocr_model,
    register_translation_model,
)
from ..config.runtime_config import load_runtime_config
from ..contracts.artifacts import ArtifactDescriptor
from ..contracts.models import StageKind
from ..contracts.patches import PatchOp, apply_patches
from ..contracts.stages import StageReport, StageRequest, StageResponse, StageStatus
from ..models import ModelRegistry
from ..orchestrator import PipelineOrchestrator, PipelineRunResult
from ..stages import AdapterBackedStage, Stage, run_mask_or_erase_planning
from .job_types import (
    JobExecutionRequest,
    JobExecutionResult,
    JobExecutor,
    ModelJobStatus,
    error_payload,
)
from .provider_routing import inpaint_route, translation_route

RUNTIME_CONFIG = load_runtime_config()


class FunctionStage(Stage):
    """Wrap deterministic planner handlers so API jobs can compose them with model stages."""

    def __init__(
        self,
        stage_name: str,
        handler: Callable[[StageRequest], StageResponse],
        *,
        config: dict[str, object] | None = None,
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


def _build_builtin_registry() -> ModelRegistry:
    registry = ModelRegistry()
    register_craft_text_detection_model(registry)
    register_manga_ocr_model(registry)
    register_inpaint_model(registry)
    register_translation_model(registry)
    return registry


def _build_operation_stages(request: JobExecutionRequest, *, registry: ModelRegistry) -> list[Stage]:
    kind = request.operation_kind
    stages = []
    if kind in {"detect", "inpaint", "pipeline"}:
        source = _resolve_primary_bitmap_artifact_ref(request.artifacts)
        stages.append(
            AdapterBackedStage(
                "text_detection",
                stage_kind=StageKind.TEXT_DETECTION,
                registry=registry,
                preferred_model_id=CRAFT_TEXT_DETECTION_MODEL_ID,
                config=_common_detection_config(source),
            )
        )
    if kind in {"detect", "pipeline"}:
        stages.append(
            AdapterBackedStage(
                "ocr",
                stage_kind=StageKind.OCR,
                registry=registry,
                preferred_model_id=MANGA_OCR_MODEL_ID,
                config=_manga_ocr_stage_config(source),
            )
        )
    if kind in {"translate", "pipeline"}:
        route = translation_route(request.runtime_context, runtime_config=RUNTIME_CONFIG)
        stages.append(
            AdapterBackedStage(
                "translation",
                stage_kind=StageKind.TRANSLATION,
                registry=registry,
                preferred_model_id=route.model_id,
                config={**route.config, "source_language": "Japanese", "target_language": "Korean"},
            )
        )
    if kind in {"inpaint", "pipeline"}:
        route = inpaint_route(request.runtime_context, runtime_config=RUNTIME_CONFIG)
        common = {"input_artifact_ref": source, "target_layer_id": "layer_inpainting"}
        stages.append(
            FunctionStage("mask_or_erase_planning", run_mask_or_erase_planning, config={**common, "padding": 12})
        )
        stages.append(
            AdapterBackedStage(
                "inpaint",
                stage_kind=StageKind.INPAINT,
                registry=registry,
                preferred_model_id=route.model_id,
                config={
                    **common,
                    "output_mask_mode": "mask_artifact",
                    "output_mask_dilate_radius": 2,
                    **route.config,
                },
            )
        )
    if not stages:
        raise ValueError(f"Unsupported operation_kind: {kind}")
    return stages


def run_page(
    request: JobExecutionRequest, stages: list[Stage], orchestrator: PipelineOrchestrator
) -> PipelineRunResult:
    by_name = {stage.stage_name: stage for stage in stages}
    context = dict(runtime_context=request.runtime_context, job_id=request.job_id, pipeline_id=request.pipeline_id)
    base = orchestrator.run(
        document=request.document,
        stages=[by_name["text_detection"]],
        initial_artifacts=request.artifacts,
        **context,
    )
    results = [base]
    if base.status is StageStatus.SUCCEEDED:
        # Each branch owns its document and artifact registry. Only the input snapshot is shared.
        def branch(steps):
            return PipelineOrchestrator(credential_resolver=orchestrator.credential_resolver).run(
                document=base.document,
                initial_artifacts=base.artifacts,
                stages=steps,
                **context,
            )

        with ThreadPoolExecutor(max_workers=1) as pool:
            image = pool.submit(branch, [by_name["mask_or_erase_planning"], by_name["inpaint"]])
            results.extend([branch([by_name["ocr"], by_name["translation"]]), image.result()])

    reports = [report for result in results for report in result.stage_reports]
    if any(result.status is not StageStatus.SUCCEEDED for result in results):
        return PipelineRunResult(
            request.job_id,
            request.pipeline_id,
            StageStatus.FAILED,
            request.document.clone(),
            request.artifacts,
            stage_reports=reports,
        )

    # Editors materialize each replacement as layers. Publish only the translated text.
    patches = [p for result in results for p in result.applied_patches]
    final_text = next(p for p in reversed(patches) if p.op == PatchOp.REPLACE_TEXT_BLOCKS)
    patches = [p for p in patches if p.op != PatchOp.REPLACE_TEXT_BLOCKS or p is final_text]
    artifacts = dict(base.artifacts)
    for result in results[1:]:
        for key, artifact in result.artifacts.items():
            if key in base.artifacts:
                continue
            if key in artifacts:
                raise ValueError(f"Duplicate page artifact: {key}")
            artifacts[key] = artifact
    return PipelineRunResult(
        request.job_id,
        request.pipeline_id,
        StageStatus.SUCCEEDED,
        apply_patches(request.document.clone(), patches),
        artifacts,
        patches,
        reports,
    )


def _common_detection_config(input_artifact_ref: str) -> dict[str, object]:
    return {
        "input_artifact_ref": input_artifact_ref,
        "text_threshold": 0.7,
        "link_threshold": 0.4,
        "low_text": 0.4,
    }


def _manga_ocr_stage_config(input_artifact_ref: str) -> dict[str, object]:
    return {
        "input_artifact_ref": input_artifact_ref,
        "writing_mode_hint": "vertical",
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
    }


def _resolve_primary_bitmap_artifact_ref(artifacts: dict[str, ArtifactDescriptor]) -> str:
    for artifact_ref, descriptor in artifacts.items():
        if descriptor.kind == "bitmap":
            return artifact_ref
    raise ValueError("Model jobs require at least one bitmap artifact")


class OrchestratedJobExecutor(JobExecutor):
    def __init__(
        self,
        *,
        registry: ModelRegistry | None = None,
        orchestrator: PipelineOrchestrator | None = None,
    ) -> None:
        self._registry = registry or _build_builtin_registry()
        self._orchestrator = orchestrator

    def execute(self, request: JobExecutionRequest) -> JobExecutionResult:
        stages = _build_operation_stages(request, registry=self._registry)
        orchestrator = self._orchestrator or PipelineOrchestrator()
        result = (
            run_page(request, stages, orchestrator)
            if request.operation_kind == "pipeline"
            else orchestrator.run(
                document=request.document,
                stages=stages,
                runtime_context=request.runtime_context,
                initial_artifacts=request.artifacts,
                job_id=request.job_id,
                pipeline_id=request.pipeline_id,
            )
        )
        return JobExecutionResult(
            status=_job_status_from_stage_status(result.status),
            document=result.document,
            artifacts=result.artifacts,
            document_patch=list(result.applied_patches),
            stage_reports=result.stage_reports,
            error=_error_from_stage_reports(result.stage_reports),
        )


def _job_status_from_stage_status(status: StageStatus) -> ModelJobStatus:
    if status is StageStatus.SUCCEEDED:
        return ModelJobStatus.SUCCEEDED
    if status is StageStatus.PARTIAL:
        return ModelJobStatus.PARTIAL
    return ModelJobStatus.FAILED


def _error_from_stage_reports(stage_reports: list[StageReport]) -> dict[str, Any] | None:
    for report in reversed(stage_reports):
        if report.status is StageStatus.FAILED:
            return error_payload(
                code=report.error_code or "model_stage_failed",
                message=report.error_message or f"{report.stage_name} failed",
                details={"stage_name": report.stage_name},
            )
    return None
