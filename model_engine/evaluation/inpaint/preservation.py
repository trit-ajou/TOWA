from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from typing import Callable, Optional

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from PIL import Image

from model_engine.builtin_models import (
    CRAFT_TEXT_DETECTION_MODEL_ID,
    INPAINT_MODEL_ID,
    register_craft_text_detection_model,
    register_inpaint_model,
)
from model_engine.contracts.artifacts import ArtifactDescriptor, require_file_path
from model_engine.contracts.document_ir import DocumentIR
from model_engine.contracts.models import StageKind
from model_engine.contracts.stages import ExecutionMode, StageRequest, StageResponse, StageRuntimeContext
from model_engine.models import ModelRegistry
from model_engine.orchestrator import PipelineOrchestrator
from model_engine.providers import Capability
from model_engine.evaluation.inpaint.metrics import Polygon, compare_candidates, telea_only
from model_engine.evaluation.inpaint.report import (
    PageEvaluation,
    read_existing_evaluation,
    write_page_metrics,
    write_results,
    summary_payload,
)
from model_engine.scripts.provider_cli import add_provider_argument, provider_api_key, session_secrets
from model_engine.stages import AdapterBackedStage, Stage, run_mask_or_erase_planning


IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
DEFAULT_DATASET_DIR = "_local/datasets/inpaint/original"
DEFAULT_WORKSPACE_DIR = "model_engine/.runtime/inpaint_preservation_eval"


class FunctionStage(Stage):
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
        description=(
            "Evaluate source preservation for the current manga text-removal inpaint pipeline. "
            "Baseline is the provider full-page output. Experiment is the UI-style alpha overlay "
            "composited on top of the original page."
        )
    )
    parser.add_argument("--dataset-dir", default=DEFAULT_DATASET_DIR)
    parser.add_argument("--workspace", default=DEFAULT_WORKSPACE_DIR)
    add_provider_argument(parser, "--provider", Capability.IMAGE_EDIT, default="factchat")
    parser.add_argument("--model-name", default=None)
    parser.add_argument("--api-key-env", default=None)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--resume", action="store_true", help="Skip pages that already have metrics.")
    parser.add_argument("--dry-run", action="store_true", help="List benchmark pages without provider calls.")
    parser.add_argument("--padding", type=int, default=12)
    parser.add_argument("--output-mask-dilate-radius", type=int, default=2)
    parser.add_argument("--text-threshold", type=float, default=0.7)
    parser.add_argument("--link-threshold", type=float, default=0.4)
    parser.add_argument("--low-text", type=float, default=0.4)
    parser.add_argument("--changed-threshold", type=float, default=8.0)
    parser.add_argument("--alpha-threshold", type=int, default=0)
    parser.add_argument("--write-previews", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument(
        "--text-metrics",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Run CRAFT on the original and every candidate to measure leftover lettering.",
    )
    args = parser.parse_args()

    dataset_dir = Path(args.dataset_dir).resolve()
    workspace_dir = Path(args.workspace).resolve()
    pages = _collect_images(dataset_dir)
    if args.limit is not None:
        pages = pages[: args.limit]

    if args.dry_run:
        print(
            json.dumps(
                {
                    "dataset_dir": str(dataset_dir),
                    "workspace_dir": str(workspace_dir),
                    "page_count": len(pages),
                    "pages": [str(path) for path in pages],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if not pages:
        raise RuntimeError(f"No benchmark images found in {dataset_dir}")

    api_key = provider_api_key(args.provider, api_key_env=args.api_key_env)

    workspace_dir.mkdir(parents=True, exist_ok=True)
    result_dir = workspace_dir / "results"
    page_output_dir = result_dir / "pages"
    page_output_dir.mkdir(parents=True, exist_ok=True)

    evaluations: list[PageEvaluation] = []
    failures: list[dict[str, object]] = []
    for index, image_path in enumerate(pages, start=1):
        page_id = _page_id(index, image_path)
        metrics_path = page_output_dir / page_id / "metrics.json"
        if args.resume and metrics_path.exists():
            evaluations.append(read_existing_evaluation(metrics_path))
            print(f"[skip] {page_id} already evaluated")
            continue
        try:
            print(f"[run] {index}/{len(pages)} {image_path}")
            evaluations.append(
                _evaluate_page(
                    image_path=image_path,
                    page_id=page_id,
                    workspace_root=workspace_dir,
                    output_root=page_output_dir,
                    provider=args.provider,
                    model_name=args.model_name,
                    api_key=api_key,
                    padding=args.padding,
                    output_mask_dilate_radius=args.output_mask_dilate_radius,
                    text_threshold=args.text_threshold,
                    link_threshold=args.link_threshold,
                    low_text=args.low_text,
                    changed_threshold=args.changed_threshold,
                    alpha_threshold=args.alpha_threshold,
                    write_previews=args.write_previews,
                    text_metrics=args.text_metrics,
                )
            )
        except Exception as exc:
            failure = {
                "image_path": str(image_path),
                "page_id": page_id,
                "error_type": type(exc).__name__,
                "error_message": str(exc),
            }
            failures.append(failure)
            print(f"[fail] {page_id}: {type(exc).__name__}: {exc}", file=sys.stderr)

    write_results(result_dir, evaluations, failures)
    print(json.dumps(summary_payload(evaluations, failures), ensure_ascii=False, indent=2))
    return 1 if failures and not evaluations else 0


def _evaluate_page(
    *,
    image_path: Path,
    page_id: str,
    workspace_root: Path,
    output_root: Path,
    provider: str,
    model_name: Optional[str],
    api_key: Optional[str],
    padding: int,
    output_mask_dilate_radius: int,
    text_threshold: float,
    link_threshold: float,
    low_text: float,
    changed_threshold: float,
    alpha_threshold: int,
    write_previews: bool,
    text_metrics: bool,
) -> PageEvaluation:
    page_workspace = workspace_root / "workspaces" / page_id
    page_workspace.mkdir(parents=True, exist_ok=True)
    page_output_dir = output_root / page_id
    page_output_dir.mkdir(parents=True, exist_ok=True)

    with Image.open(image_path) as image:
        original = image.convert("RGBA")
    original_path = page_output_dir / "original.png"
    original.save(original_path)
    pipeline_input_path = page_workspace / "input_page.png"
    original.save(pipeline_input_path)

    input_artifact = ArtifactDescriptor(
        artifact_ref=f"artifact://benchmark/{page_id}/input_bitmap",
        kind="bitmap",
        media_type="image/png",
        uri=pipeline_input_path.resolve().as_uri(),
        width=original.width,
        height=original.height,
        metadata={
            "role": "input_page",
            "source_path": str(image_path),
            "benchmark_input_path": str(pipeline_input_path),
        },
    )
    document = DocumentIR(
        id=f"benchmark_{page_id}",
        name=image_path.name,
        width=original.width,
        height=original.height,
    )

    registry = ModelRegistry()
    register_craft_text_detection_model(registry)
    register_inpaint_model(registry)

    stages: list[Stage] = [
        AdapterBackedStage(
            "text_detection",
            stage_kind=StageKind.TEXT_DETECTION,
            registry=registry,
            preferred_model_id=CRAFT_TEXT_DETECTION_MODEL_ID,
            config={
                "input_artifact_ref": input_artifact.artifact_ref,
                "text_threshold": text_threshold,
                "link_threshold": link_threshold,
                "low_text": low_text,
            },
        ),
        FunctionStage(
            "mask_or_erase_planning",
            run_mask_or_erase_planning,
            config={
                "input_artifact_ref": input_artifact.artifact_ref,
                "padding": padding,
                "target_layer_id": "layer_inpainting",
            },
        ),
        AdapterBackedStage(
            "inpaint",
            stage_kind=StageKind.INPAINT,
            registry=registry,
            preferred_model_id=INPAINT_MODEL_ID,
            config={
                "input_artifact_ref": input_artifact.artifact_ref,
                # None lets the provider's registry default apply.
                **({"model_name": model_name} if model_name else {}),
                "provider": provider,
                "target_layer_id": "layer_inpainting",
                "output_mask_mode": "mask_artifact",
                "output_mask_dilate_radius": output_mask_dilate_radius,
            },
        ),
    ]

    result = PipelineOrchestrator().run(
        document=document,
        stages=stages,
        runtime_context=StageRuntimeContext(
            mode=ExecutionMode.LOCAL,
            workspace_uri=page_workspace.as_uri(),
            requested_by="evaluate_inpaint_preservation",
            session_provider_secrets=session_secrets({provider: api_key}),
        ),
        initial_artifacts={input_artifact.artifact_ref: input_artifact},
        job_id=f"job_eval_{page_id}",
        pipeline_id=f"pipe_eval_{page_id}",
    )
    if result.status.value != "succeeded":
        raise RuntimeError(f"Pipeline did not succeed: status={result.status.value}")

    provider_output = _artifact_by_role(result.artifacts, "provider_output_bitmap")
    inpainting_layer = _artifact_by_role(result.artifacts, "inpainting_layer_bitmap")
    provider_output_path = _copy_image_artifact(
        provider_output,
        page_output_dir / "baseline_provider_output.png",
        original.size,
    )
    inpainting_layer_path = _copy_image_artifact(
        inpainting_layer,
        page_output_dir / "experiment_inpainting_layer.png",
        original.size,
    )

    with Image.open(provider_output_path) as image:
        provider_raw = image.convert("RGBA")
    with Image.open(inpainting_layer_path) as image:
        overlay = image.convert("RGBA")

    towa = Image.alpha_composite(original, overlay)
    experiment_composite_path = page_output_dir / "experiment_composite.png"
    towa.save(experiment_composite_path)

    mask = overlay.getchannel("A").point(lambda value: 255 if value > alpha_threshold else 0)
    mask_path = page_output_dir / "experiment_alpha_mask.png"
    mask.save(mask_path)

    control = telea_only(original, mask)
    telea_only_path = page_output_dir / "control_telea_only.png"
    control.save(telea_only_path)

    candidates = {"provider_raw": provider_raw, "towa": towa, "telea_only": control}
    text_polygons: Optional[dict[str, list[Polygon]]] = None
    if text_metrics:
        text_polygons = {
            name: detect_text_polygons(image)
            for name, image in {"original": original, **candidates}.items()
        }
    metrics = compare_candidates(
        original=original,
        candidates=candidates,
        mask=mask,
        changed_threshold=changed_threshold,
        text_polygons=text_polygons,
    )
    metrics.update(
        {
            "page_id": page_id,
            "image_path": str(image_path),
            "provider": provider,
            # The model actually used, including the provider default when none was pinned.
            "model_name": result.stage_reports[-1].metrics.get("model_name"),
            "inpaint_stage_metrics": result.stage_reports[-1].metrics,
            "image_width": original.width,
            "image_height": original.height,
            "padding": padding,
            "output_mask_dilate_radius": output_mask_dilate_radius,
            "text_threshold": text_threshold,
            "link_threshold": link_threshold,
            "low_text": low_text,
            "changed_threshold": changed_threshold,
            "alpha_threshold": alpha_threshold,
        }
    )

    if write_previews:
        _write_side_by_side_preview(
            page_output_dir / "preview_original_provider_towa_telea.png",
            [original, provider_raw, towa, control],
        )

    stage_reports = [
        {
            "stage_name": report.stage_name,
            "status": report.status.value,
            "metrics": report.metrics,
            "warnings": report.warnings,
            "error_code": report.error_code,
            "error_message": report.error_message,
            "output_refs": report.output_refs,
        }
        for report in result.stage_reports
    ]
    evaluation = PageEvaluation(
        image_path=image_path,
        page_id=page_id,
        workspace_dir=page_workspace,
        original_path=original_path,
        provider_output_path=provider_output_path,
        inpainting_layer_path=inpainting_layer_path,
        experiment_composite_path=experiment_composite_path,
        telea_only_path=telea_only_path,
        mask_path=mask_path,
        metrics=metrics,
        stage_reports=stage_reports,
    )
    write_page_metrics(page_output_dir / "metrics.json", evaluation)
    return evaluation


def _ensure_size(image: Image.Image, size: tuple[int, int]) -> Image.Image:
    return image if image.size == size else image.resize(size, Image.Resampling.LANCZOS)


def _artifact_by_role(
    artifacts: dict[str, ArtifactDescriptor],
    role: str,
) -> ArtifactDescriptor:
    for artifact in artifacts.values():
        if artifact.metadata.get("role") == role:
            return artifact
    raise RuntimeError(f"Pipeline did not produce artifact role={role}")


def _copy_image_artifact(
    artifact: ArtifactDescriptor,
    destination: Path,
    expected_size: tuple[int, int],
) -> Path:
    source = require_file_path(artifact.uri, owner="evaluate_inpaint_preservation")
    with Image.open(source) as image:
        output = _ensure_size(image.convert("RGBA"), expected_size)
        output.save(destination)
    return destination


def _write_side_by_side_preview(path: Path, images: list[Image.Image]) -> None:
    width, height = images[0].size
    preview = Image.new("RGB", (width * len(images), height), color=(255, 255, 255))
    for index, image in enumerate(images):
        preview.paste(_ensure_size(image, images[0].size).convert("RGB"), (width * index, 0))
    preview.save(path)


def _collect_images(dataset_dir: Path) -> list[Path]:
    if not dataset_dir.exists():
        return []
    return sorted(
        path
        for path in dataset_dir.rglob("*")
        if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES
    )


def _media_type_for_suffix(suffix: str) -> str:
    normalized = suffix.lower()
    if normalized in {".jpg", ".jpeg"}:
        return "image/jpeg"
    if normalized == ".webp":
        return "image/webp"
    return "image/png"


def _page_id(index: int, image_path: Path) -> str:
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", image_path.stem).strip("._-")
    if not slug:
        slug = "page"
    return f"{index:04d}_{slug}"


def detect_text_polygons(image: Image.Image) -> list[Polygon]:
    # Imported lazily: CRAFT needs torch, which only the inference environment has.
    from model_engine.builtin_models.craft_text_detection import detect_text_polygons as craft_polygons

    return craft_polygons(image)


if __name__ == "__main__":
    raise SystemExit(main())
