from __future__ import annotations

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

from ..contracts.stages import ExecutionMode, StageRuntimeContext
from ..ipc.serde import document_from_data
from .artifact_io import UploadedBinaryPart, artifact_descriptors_from_api_payload
from .job_types import JobSubmission

if TYPE_CHECKING:
    from .schemas import ModelJobCreateRequest


def submission_from_api_payload(
    payload: ModelJobCreateRequest,
    *,
    primary_bitmap: UploadedBinaryPart | None = None,
) -> JobSubmission:
    context = runtime_context_from_api_data(payload.runtime_context)
    document = document_from_data(payload.document)
    fingerprint = {
        "schema_version": payload.schema_version,
        "operation_kind": payload.operation_kind,
        "request_ref": payload.request_ref,
        "document": payload.document,
        "artifacts": payload.artifacts,
        "runtime_context": payload.runtime_context,
    }
    checksum = None
    upload = None
    if primary_bitmap is not None:
        checksum = f"sha256:{hashlib.sha256(primary_bitmap.content).hexdigest()}"
        fingerprint["uploads"] = {"primary_bitmap": {"sha256": checksum, "media_type": primary_bitmap.media_type}}
        upload = TemporaryDirectory(prefix="towa_model_job_upload_")
    try:
        artifacts = artifact_descriptors_from_api_payload(
            payload.artifacts,
            primary_bitmap=primary_bitmap,
            primary_bitmap_checksum=checksum,
            upload_dir=Path(upload.name) if upload else None,
        )
        return JobSubmission(
            schema_version=payload.schema_version,
            idempotency_key=payload.idempotency_key,
            operation_kind=payload.operation_kind,
            request_ref=payload.request_ref,
            request_fingerprint=_request_fingerprint(fingerprint),
            document=document,
            artifacts=artifacts,
            upload=upload,
            runtime_context=context,
        )
    except Exception:
        if upload:
            upload.cleanup()
        raise


def runtime_context_from_api_data(payload: dict[str, Any]) -> StageRuntimeContext:
    return StageRuntimeContext(
        mode=ExecutionMode(payload["mode"]),
        workspace_uri=str(payload["workspace_uri"]),
        requested_by=payload.get("requested_by"),
        cancellation_token=payload.get("cancellation_token"),
        target_regions=list(payload.get("target_regions", [])),
        selected_layer_ids=list(payload.get("selected_layer_ids", [])),
        session_provider_secrets=dict(payload.get("session_provider_secrets", {})),
        metadata=dict(payload.get("metadata", {})),
        service_session_key=payload.get("service_session_key"),
    )


def _request_fingerprint(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
