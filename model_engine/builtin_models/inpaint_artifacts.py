"""Artifacts, document patches and failure snapshots produced by the inpaint stage."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from urllib.parse import urlparse

from PIL import Image

from ..contracts.artifacts import ArtifactDescriptor, ArtifactStatus
from ..contracts.patches import PatchOperation
from ..contracts.stages import StageReport, StageRequest, StageResponse, StageStatus
from ..storage import stage_run_slug, stage_transaction_dir


def file_path_from_uri(uri: str) -> Path:
    parsed = urlparse(uri)
    if parsed.scheme != "file":
        raise RuntimeError("Inpaint currently supports only file:// artifacts")
    return Path(parsed.path)


def write_inpainted_bitmap(
    request: StageRequest,
    image: Image.Image,
    target_layer_id: str,
) -> ArtifactDescriptor:
    stage_dir = stage_transaction_dir(request)
    run_slug = stage_run_slug(request.stage_run_id)
    output_path = stage_dir / f"{run_slug}_inpainting.png"
    image.save(output_path)
    artifact_ref = (
        f"artifact://{request.pipeline_id}/{request.stage_name}/"
        f"{run_slug}/inpainting_bitmap"
    )
    return ArtifactDescriptor(
        artifact_ref=artifact_ref,
        kind="bitmap",
        media_type="image/png",
        uri=output_path.resolve().as_uri(),
        width=image.width,
        height=image.height,
        byte_size=output_path.stat().st_size,
        producer_stage=request.stage_name,
        metadata={"target_layer_id": target_layer_id, "role": "inpainting_layer_bitmap"},
    )


def write_provider_output_bitmap(
    request: StageRequest,
    image: Image.Image,
    provider_name: str,
) -> ArtifactDescriptor:
    stage_dir = stage_transaction_dir(request)
    run_slug = stage_run_slug(request.stage_run_id)
    output_path = stage_dir / f"{run_slug}_provider_output.png"
    image.save(output_path)
    artifact_ref = (
        f"artifact://{request.pipeline_id}/{request.stage_name}/"
        f"{run_slug}/provider_output_bitmap"
    )
    return ArtifactDescriptor(
        artifact_ref=artifact_ref,
        kind="bitmap",
        media_type="image/png",
        uri=output_path.resolve().as_uri(),
        width=image.width,
        height=image.height,
        byte_size=output_path.stat().st_size,
        producer_stage=request.stage_name,
        metadata={"role": "provider_output_bitmap", "provider": provider_name},
    )


def patches_for_inpainting_layer(
    request: StageRequest,
    artifact_ref: str,
    target_layer_id: str,
    engine_name: str,
) -> list[PatchOperation]:
    existing_layer = request.document.get_layer(target_layer_id)
    if existing_layer is None:
        return [
            PatchOperation(
                op="add_layer",
                payload={
                    "layer": {
                        "id": target_layer_id,
                        "name": "Inpainting Layer",
                        "type": "graphic",
                        "left": 0,
                        "top": 0,
                        "width": request.document.width,
                        "height": request.document.height,
                        "visible": True,
                        "transparent": True,
                        "source_ref": artifact_ref,
                        "props": {"role": "inpainting_layer"},
                    }
                },
            ),
            PatchOperation(
                op="set_stage_meta",
                payload={
                    "key": "inpaint",
                    "value": {
                        "engine": engine_name,
                        "target_layer_id": target_layer_id,
                        "artifact_ref": artifact_ref,
                        "provider_output_role": "provider_output_bitmap",
                    },
                },
            ),
        ]
    return [
        PatchOperation(
            op="replace_source_ref",
            target={"layer_id": target_layer_id},
            payload={"source_ref": artifact_ref},
        ),
        PatchOperation(
            op="set_stage_meta",
            payload={
                "key": "inpaint",
                "value": {
                    "engine": engine_name,
                    "target_layer_id": target_layer_id,
                    "artifact_ref": artifact_ref,
                    "provider_output_role": "provider_output_bitmap",
                },
            },
        ),
    ]


def failed_response(
    request: StageRequest,
    *,
    started_at: datetime,
    edited_image: Image.Image,
    tasks_payload: object,
    model_name: str,
    provider_name: str,
    error: Exception,
) -> StageResponse:
    snapshot_artifacts = _write_failure_snapshot(
        request,
        edited_image=edited_image,
        tasks_payload=tasks_payload,
        model_name=model_name,
        error=error,
    )
    report = StageReport(
        stage_name=request.stage_name,
        stage_run_id=request.stage_run_id,
        status=StageStatus.FAILED,
        input_refs=sorted(request.artifacts.keys()),
        output_refs=sorted(snapshot_artifacts.keys()),
        warnings=[],
        metrics={
            "provider": provider_name,
            "model_name": model_name,
            "task_count": len(getattr(tasks_payload, "tasks", []) or []),
            "snapshot_retained": "yes",
        },
        provider=request.credential_bindings.get("primary_provider"),
        error_code=_error_code_for_exception(error),
        error_message=str(error),
        started_at=started_at,
        finished_at=datetime.now(timezone.utc),
    )
    return StageResponse(
        schema_version=request.schema_version,
        stage_name=request.stage_name,
        stage_run_id=request.stage_run_id,
        status=StageStatus.FAILED,
        patches=[],
        artifacts=snapshot_artifacts,
        stage_report=report,
    )


def _write_failure_snapshot(
    request: StageRequest,
    *,
    edited_image: Image.Image,
    tasks_payload: object,
    model_name: str,
    error: Exception,
) -> dict[str, ArtifactDescriptor]:
    stage_dir = stage_transaction_dir(request)
    run_slug = stage_run_slug(request.stage_run_id)
    partial_bitmap_path = stage_dir / f"{run_slug}_partial_inpainting.png"
    edited_image.save(partial_bitmap_path)
    partial_bitmap_ref = (
        f"artifact://{request.pipeline_id}/{request.stage_name}/{run_slug}/partial_inpainting_bitmap"
    )
    snapshot_path = stage_dir / f"{run_slug}_failure_snapshot.json"
    snapshot_path.write_text(
        json.dumps(
            {
                "schema_version": request.schema_version,
                "stage_name": request.stage_name,
                "stage_run_id": request.stage_run_id,
                "model_name": model_name,
                "error_code": _error_code_for_exception(error),
                "error_message": str(error),
                "target_layer_id": getattr(tasks_payload, "target_layer_id", "layer_inpainting"),
                "task_count": len(getattr(tasks_payload, "tasks", []) or []),
                "partial_bitmap_ref": partial_bitmap_ref,
            },
            ensure_ascii=True,
            indent=2,
        ),
        encoding="utf-8",
    )
    snapshot_ref = (
        f"artifact://{request.pipeline_id}/{request.stage_name}/{run_slug}/failure_snapshot"
    )
    return {
        partial_bitmap_ref: ArtifactDescriptor(
            artifact_ref=partial_bitmap_ref,
            kind="bitmap",
            media_type="image/png",
            uri=partial_bitmap_path.resolve().as_uri(),
            width=edited_image.width,
            height=edited_image.height,
            byte_size=partial_bitmap_path.stat().st_size,
            producer_stage=request.stage_name,
            status=ArtifactStatus.FAILED,
            metadata={"role": "partial_inpainting_snapshot"},
        ),
        snapshot_ref: ArtifactDescriptor(
            artifact_ref=snapshot_ref,
            kind="stage_snapshot",
            media_type="application/json",
            uri=snapshot_path.resolve().as_uri(),
            byte_size=snapshot_path.stat().st_size,
            producer_stage=request.stage_name,
            metadata={"role": "failure_snapshot"},
        ),
    }


def _error_code_for_exception(error: Exception) -> str:
    if isinstance(error, TimeoutError):
        return "provider_timeout"
    return "provider_error"
