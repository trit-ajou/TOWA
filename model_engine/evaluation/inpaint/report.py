"""Result files of the inpaint evaluation: per-page metrics.json, summary.json, results.csv."""
from __future__ import annotations

import csv
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Optional


# provider_raw: the provider's full page as returned. towa: the inpainting layer over the
# original, i.e. what a user sees. telea_only: the same mask filled by Telea from the
# original, with no provider call, to show what the provider actually adds.
CANDIDATES = ("provider_raw", "towa", "telea_only")


@dataclass(frozen=True)
class PageEvaluation:
    image_path: Path
    page_id: str
    workspace_dir: Path
    original_path: Path
    provider_output_path: Path
    inpainting_layer_path: Path
    experiment_composite_path: Path
    telea_only_path: Path
    mask_path: Path
    metrics: dict[str, object]
    stage_reports: list[dict[str, object]]


def write_results(
    result_dir: Path,
    evaluations: list[PageEvaluation],
    failures: list[dict[str, object]],
) -> None:
    result_dir.mkdir(parents=True, exist_ok=True)
    payload = summary_payload(evaluations, failures)
    (result_dir / "summary.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (result_dir / "results.json").write_text(
        json.dumps(
            {
                "pages": [evaluation_to_payload(evaluation) for evaluation in evaluations],
                "failures": failures,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    write_results_csv(result_dir / "results.csv", evaluations)


# (column name, path inside a candidate's metrics)
HEADLINE_METRICS = (
    ("ssim_full", ("full", "ssim")),
    ("ssim_inside_mask", ("inside_mask", "ssim")),
    ("ssim_outside_mask", ("outside_mask", "ssim")),
    ("mse_full", ("full", "mse")),
    ("changed_pixel_ratio_full", ("full", "changed_pixel_ratio")),
    ("seam_mean_step", ("seam_mean_step",)),
    ("text_removal_rate", ("text", "removal_rate")),
    ("text_residual_area_ratio", ("text", "area_ratio")),
)


def summary_payload(
    evaluations: list[PageEvaluation],
    failures: list[dict[str, object]],
) -> dict[str, object]:
    page_metrics = [evaluation.metrics for evaluation in evaluations]
    return {
        "page_count": len(evaluations),
        "failure_count": len(failures),
        "failures": failures,
        "mask_coverage_ratio_mean": _mean_nested(page_metrics, "mask_coverage_ratio"),
        "original_seam_mean_step_mean": _mean_nested(page_metrics, "original", "seam_mean_step"),
        "candidates": {
            candidate: {
                name: _mean_nested(page_metrics, "candidates", candidate, *path)
                for name, path in HEADLINE_METRICS
            }
            for candidate in CANDIDATES
        },
    }


def write_results_csv(path: Path, evaluations: list[PageEvaluation]) -> None:
    fieldnames = ["page_id", "image_path", "provider", "model_name", "mask_coverage_ratio"] + [
        f"{candidate}_{name}" for candidate in CANDIDATES for name, _ in HEADLINE_METRICS
    ]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for evaluation in evaluations:
            metrics = evaluation.metrics
            row = {key: metrics.get(key) for key in fieldnames[:5]}
            for candidate in CANDIDATES:
                for name, metric_path in HEADLINE_METRICS:
                    row[f"{candidate}_{name}"] = _nested_number(metrics, "candidates", candidate, *metric_path)
            writer.writerow(row)


def write_page_metrics(path: Path, evaluation: PageEvaluation) -> None:
    path.write_text(
        json.dumps(evaluation_to_payload(evaluation), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def evaluation_to_payload(evaluation: PageEvaluation) -> dict[str, object]:
    return {
        "image_path": str(evaluation.image_path),
        "page_id": evaluation.page_id,
        "workspace_dir": str(evaluation.workspace_dir),
        "original_path": str(evaluation.original_path),
        "provider_output_path": str(evaluation.provider_output_path),
        "inpainting_layer_path": str(evaluation.inpainting_layer_path),
        "experiment_composite_path": str(evaluation.experiment_composite_path),
        "telea_only_path": str(evaluation.telea_only_path),
        "mask_path": str(evaluation.mask_path),
        "metrics": evaluation.metrics,
        "stage_reports": evaluation.stage_reports,
    }


def read_existing_evaluation(metrics_path: Path) -> PageEvaluation:
    payload = json.loads(metrics_path.read_text(encoding="utf-8"))
    return PageEvaluation(
        image_path=Path(str(payload["image_path"])),
        page_id=str(payload["page_id"]),
        workspace_dir=Path(str(payload["workspace_dir"])),
        original_path=Path(str(payload["original_path"])),
        provider_output_path=Path(str(payload["provider_output_path"])),
        inpainting_layer_path=Path(str(payload["inpainting_layer_path"])),
        experiment_composite_path=Path(str(payload["experiment_composite_path"])),
        telea_only_path=Path(str(payload["telea_only_path"])),
        mask_path=Path(str(payload["mask_path"])),
        metrics=dict(payload["metrics"]),
        stage_reports=list(payload.get("stage_reports", [])),
    )


def _nested_number(payload: dict[str, object], *keys: str) -> Optional[float]:
    current: object = payload
    for key in keys:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return float(current) if isinstance(current, (int, float)) and not isinstance(current, bool) else None


def _round(value: float) -> float:
    return round(value, 6)


def _mean_nested(items: list[dict[str, object]], *keys: str) -> Optional[float]:
    values = [_nested_number(item, *keys) for item in items]
    numeric = [value for value in values if value is not None]
    if not numeric:
        return None
    return _round(sum(numeric) / len(numeric))
