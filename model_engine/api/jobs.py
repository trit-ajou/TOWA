from __future__ import annotations

import hashlib
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Lock
from typing import Any, Callable
from uuid import uuid4

from ..contracts.stages import (
    ExecutionMode,
    StageRuntimeContext,
)
from ..credentials.policy import is_personal_saas, personal_provider
from ..ipc.serde import (
    document_to_data,
    patch_to_data,
    stage_report_to_data,
)
from ..logging_utils import log_event, log_exception
from ..providers import BUILTIN_PROVIDERS
from .artifact_io import (
    artifact_descriptor_to_api_data,
    artifact_download,
    runtime_context_for_job_execution,
)
from .job_types import (
    TERMINAL_JOB_STATUSES,
    JobExecutionRequest,
    JobExecutionResult,
    JobExecutor,
    JobSubmission,
    ModelJobError,
    ModelJobRecord,
    ModelJobStatus,
    error_payload,
)
from .operations import OrchestratedJobExecutor
from .service_bridge import (
    ServiceEngineBridgeClient,
    ServiceEngineHTTPError,
    ServiceEngineUnavailableError,
)

logger = logging.getLogger(__name__)


SUPPORTED_OPERATIONS = frozenset({"detect", "inpaint", "translate", "pipeline"})
USAGE_ESTIMATE_UNITS = {
    "detect": 5,
    "inpaint": 20,
    "translate": 20,
}
USAGE_ESTIMATE_UNITS["pipeline"] = sum(USAGE_ESTIMATE_UNITS[k] for k in ("detect", "translate", "inpaint"))
SERVICE_USAGE_OPERATION_KIND = {
    "pipeline": "pipeline",
    "detect": "mask",
    "inpaint": "inpaint",
    "translate": "translate",
}


class ModelJobManager:
    def __init__(
        self,
        *,
        executor: JobExecutor | None = None,
        service_client_factory: Callable[[], ServiceEngineBridgeClient] | None = None,
        max_workers: int = 4,
        retention_seconds: float = 3600,
    ) -> None:
        self._executor = executor or OrchestratedJobExecutor()
        self._service_client_factory = service_client_factory
        self._lock = Lock()
        self._admission = Lock()
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="page-job")
        self._retention = retention_seconds
        # Bound pending requests as well as execution. Reject overflow before placing a hold.
        self._capacity = max_workers * 4
        self._closed = False
        self._jobs_by_id: dict[str, ModelJobRecord] = {}
        self._job_ids_by_idempotency: dict[tuple[str, str], str] = {}

    def create_job(
        self,
        submission: JobSubmission,
        *,
        authorization: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        # Admission serializes duplicate checks and billing, without blocking polls or completion.
        with self._admission:
            try:
                if self._closed:
                    raise ModelJobError(503, "manager_closed", "Job processing has stopped", retryable=True)
                return self._accept(submission, authorization)
            finally:
                # Only accepted jobs take ownership of their upload.
                if submission.upload is not None:
                    submission.upload.cleanup()

    def _accept(self, submission: JobSubmission, authorization: str | None):
        self._validate_submission(submission, authorization=authorization)
        submission = self._normalized_submission(submission, authorization=authorization)
        owner_scope = self._owner_scope(submission, authorization=authorization)
        idempotency_scope = (owner_scope, submission.idempotency_key)
        with self._lock:
            existing_id = self._job_ids_by_idempotency.get(idempotency_scope)
            if existing_id is not None:
                existing = self._jobs_by_id[existing_id]
                self._assert_matching_idempotent_replay(existing, submission)
                code = 200 if existing.status in TERMINAL_JOB_STATUSES else 202
                return code, self._create_response(existing)
            if sum(r.expires_at is None for r in self._jobs_by_id.values()) >= self._capacity:
                raise ModelJobError(429, "job_queue_full", "Job queue is full", retryable=True)

        usage_job_id = self._authorize_usage_hold(submission)
        record = ModelJobRecord(
            job_id=f"job_{uuid4().hex}",
            pipeline_id=f"pipe_{uuid4().hex}",
            owner_scope=owner_scope,
            idempotency_key=submission.idempotency_key,
            request_fingerprint=submission.request_fingerprint,
            schema_version=submission.schema_version,
            operation_kind=submission.operation_kind,
            request_ref=submission.request_ref,
            document=submission.document,
            artifacts=submission.artifacts,
            runtime_context=submission.runtime_context,
            usage_job_id=usage_job_id,
            upload=submission.upload,
        )
        submission.upload = None
        with self._lock:
            self._jobs_by_id[record.job_id] = record
            self._job_ids_by_idempotency[idempotency_scope] = record.job_id
            create_response = self._create_response(record)

        log_event(
            logger,
            logging.INFO,
            "model_job_accepted",
            job_id=record.job_id,
            pipeline_id=record.pipeline_id,
            operation_kind=record.operation_kind,
            request_ref=record.request_ref,
            mode=record.runtime_context.mode.value,
            usage_job_id=record.usage_job_id,
        )
        self._pool.submit(self._run_job, record.job_id)
        return 202, create_response

    def reap(self, *, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        with self._lock:
            expired = [
                r
                for r in self._jobs_by_id.values()
                if r.expires_at is not None and r.expires_at <= now and not r.downloads
            ]
            for record in expired:
                del self._jobs_by_id[record.job_id]
                del self._job_ids_by_idempotency[record.owner_scope, record.idempotency_key]
        for record in expired:
            # Never derive deletion targets from a client-provided URI.
            for directory in (record.upload, record.workspace):
                if directory:
                    try:
                        directory.cleanup()
                    except OSError:
                        logger.exception("job_cleanup_failed job_id=%s", record.job_id)

    def close(self) -> None:
        with self._admission:
            self._closed = True
        self._pool.shutdown(wait=True)
        self.reap(now=float("inf"))

    def get_job(self, job_id: str, *, authorization: str | None = None) -> dict[str, Any]:
        with self._lock:
            record = self._jobs_by_id.get(job_id)
            if record is None:
                raise ModelJobError(
                    status_code=404,
                    code="model_job_not_found",
                    message=f"Unknown job_id: {job_id}",
                )
            self._assert_job_read_access(record, authorization=authorization)
            return self._detail_response(record)

    @contextmanager
    def download(
        self,
        job_id: str,
        *,
        artifact_ref: str,
        authorization: str | None = None,
    ):
        with self._lock:
            record = self._jobs_by_id.get(job_id)
            if record is None:
                raise ModelJobError(
                    status_code=404,
                    code="model_job_not_found",
                    message=f"Unknown job_id: {job_id}",
                )
            self._assert_job_read_access(record, authorization=authorization)
            descriptor = record.artifacts.get(artifact_ref)
            if descriptor is None:
                raise ModelJobError(
                    status_code=404,
                    code="model_artifact_not_found",
                    message=f"Unknown artifact_ref for job {job_id}: {artifact_ref}",
                    details={"artifact_ref": artifact_ref},
                )

            record.downloads += 1
        try:
            yield artifact_download(descriptor, artifact_ref)
        finally:
            with self._lock:
                record.downloads -= 1

    def _run_job(self, job_id: str) -> None:
        with self._lock:
            record = self._jobs_by_id[job_id]
            record.status = ModelJobStatus.RUNNING

        log_event(
            logger,
            logging.INFO,
            "model_job_started",
            job_id=record.job_id,
            pipeline_id=record.pipeline_id,
            operation_kind=record.operation_kind,
            request_ref=record.request_ref,
            mode=record.runtime_context.mode.value,
            usage_job_id=record.usage_job_id,
        )
        try:
            request = JobExecutionRequest(
                job_id=record.job_id,
                pipeline_id=record.pipeline_id,
                schema_version=record.schema_version,
                operation_kind=record.operation_kind,
                request_ref=record.request_ref,
                document=record.document.clone(),
                artifacts=dict(record.artifacts),
                runtime_context=runtime_context_for_job_execution(record),
            )

            result = self._executor.execute(request)
        except Exception as exc:  # pragma: no cover - defensive path exercised in tests via custom executor
            log_exception(
                logger,
                "model_job_exception",
                job_id=record.job_id,
                pipeline_id=record.pipeline_id,
                operation_kind=record.operation_kind,
                request_ref=record.request_ref,
                exception_type=type(exc).__name__,
            )
            result = JobExecutionResult(
                status=ModelJobStatus.FAILED,
                document=record.document.clone(),
                artifacts=dict(record.artifacts),
                document_patch=[],
                error=error_payload(
                    code="model_stage_failed",
                    message=str(exc),
                    details={"operation_kind": record.operation_kind},
                ),
            )

        try:
            billing_error = self._finalize_billing(record=record, result=result)
        except Exception:
            logger.exception("billing_finalization_failed job_id=%s", job_id)
            billing_error = error_payload(code="billing_sync_failed", message="Billing finalization failed")
        if billing_error is not None:
            log_event(
                logger,
                logging.ERROR,
                "model_job_billing_finalization_failed",
                job_id=record.job_id,
                pipeline_id=record.pipeline_id,
                operation_kind=record.operation_kind,
                request_ref=record.request_ref,
                error=billing_error,
            )
            result.error = _merge_error_payload(result.error, billing_error)
            if result.status is ModelJobStatus.SUCCEEDED:
                result.status = ModelJobStatus.PARTIAL

        with self._lock:
            stored = self._jobs_by_id[job_id]
            stored.runtime_context.service_session_key = None
            stored.runtime_context.session_provider_secrets.clear()
            stored.expires_at = time.monotonic() + self._retention
            stored.status = result.status
            stored.document = result.document
            stored.artifacts = result.artifacts
            stored.document_patch = result.document_patch
            stored.stage_reports = result.stage_reports
            stored.error = result.error

        log_event(
            logger,
            logging.INFO if result.status is ModelJobStatus.SUCCEEDED else logging.ERROR,
            "model_job_finished",
            job_id=record.job_id,
            pipeline_id=record.pipeline_id,
            operation_kind=record.operation_kind,
            request_ref=record.request_ref,
            status=result.status.value,
            stage_count=len(result.stage_reports),
            patch_count=len(result.document_patch),
            artifact_count=len(result.artifacts),
            error=result.error,
        )

    def _finalize_billing(
        self,
        *,
        record: ModelJobRecord,
        result: JobExecutionResult,
    ) -> dict[str, Any] | None:
        if record.runtime_context.mode is not ExecutionMode.SAAS or record.usage_job_id is None:
            return None

        client = self._require_service_client()
        authorization = _service_authorization(record.runtime_context)
        try:
            if result.status in {ModelJobStatus.SUCCEEDED, ModelJobStatus.PARTIAL}:
                client.post(
                    f"/usage/jobs/{record.usage_job_id}/capture",
                    body={},
                    authorization=authorization,
                )
            else:
                client.post(
                    f"/usage/jobs/{record.usage_job_id}/release",
                    body={
                        "error_code": result.error["code"] if result.error else "model_job_failed",
                        "reason": result.error["message"] if result.error else "model job failed",
                    },
                    authorization=authorization,
                )
        except ServiceEngineHTTPError as exc:
            return error_payload(
                code="billing_sync_failed",
                message="service engine billing finalization failed",
                retryable=exc.status_code >= 500,
                details={
                    "status_code": exc.status_code,
                    "payload": exc.payload,
                },
            )
        except ServiceEngineUnavailableError as exc:
            return error_payload(
                code="service_engine_unreachable",
                message=str(exc),
                retryable=True,
            )

        return None

    def _validate_submission(
        self,
        submission: JobSubmission,
        *,
        authorization: str | None,
    ) -> None:
        if submission.schema_version != "v1":
            raise ModelJobError(
                status_code=422,
                code="model_validation_error",
                message=f"Unsupported schema_version: {submission.schema_version}",
            )
        if submission.operation_kind not in SUPPORTED_OPERATIONS:
            raise ModelJobError(
                status_code=422,
                code="model_validation_error",
                message=f"Unsupported operation_kind: {submission.operation_kind}",
            )
        if submission.runtime_context.mode is ExecutionMode.SAAS and not authorization:
            raise ModelJobError(
                status_code=401,
                code="session_key_required",
                message="Authorization header is required for saas mode",
            )

    def _assert_job_read_access(
        self,
        record: ModelJobRecord,
        *,
        authorization: str | None,
    ) -> None:
        if record.runtime_context.mode is not ExecutionMode.SAAS:
            return
        if not authorization:
            raise ModelJobError(
                status_code=401,
                code="session_key_required",
                message="Authorization header is required for saas mode",
            )
        if record.owner_scope != _saas_owner_scope(authorization):
            raise ModelJobError(
                status_code=404,
                code="model_job_not_found",
                message=f"Unknown job_id: {record.job_id}",
            )

    def _assert_matching_idempotent_replay(
        self,
        record: ModelJobRecord,
        submission: JobSubmission,
    ) -> None:
        if record.request_fingerprint == submission.request_fingerprint:
            return
        raise ModelJobError(
            status_code=409,
            code="model_job_conflict",
            message="idempotency_key cannot be reused with a different request payload",
            details={"reason": "idempotency_payload_mismatch"},
        )

    def _owner_scope(
        self,
        submission: JobSubmission,
        *,
        authorization: str | None,
    ) -> str:
        if submission.runtime_context.mode is ExecutionMode.SAAS:
            if not authorization:
                raise ModelJobError(
                    status_code=401,
                    code="session_key_required",
                    message="Authorization header is required for saas mode",
                )
            return _saas_owner_scope(authorization)
        requested_by = (submission.runtime_context.requested_by or "").strip()
        return f"local:{requested_by}" if requested_by else "local"

    def _normalized_submission(
        self,
        submission: JobSubmission,
        *,
        authorization: str | None,
    ) -> JobSubmission:
        if submission.runtime_context.mode is not ExecutionMode.SAAS:
            return submission

        if is_personal_saas(submission.runtime_context) and personal_provider(submission.runtime_context) is None:
            raise ModelJobError(
                status_code=422,
                code="invalid_personal_provider",
                message=(
                    "Personal key mode requires personal_provider to be one of: "
                    + ", ".join(BUILTIN_PROVIDERS.personal_saas_ids())
                ),
            )

        service_session_key = _service_session_key_from_authorization(authorization)
        runtime_context = submission.runtime_context
        runtime_context.service_session_key = service_session_key
        return submission

    def _authorize_usage_hold(
        self,
        submission: JobSubmission,
    ) -> str | None:
        if submission.runtime_context.mode is not ExecutionMode.SAAS:
            return None
        if is_personal_saas(submission.runtime_context):
            # Personal-key jobs are billed by the user's own provider; the resolver
            # refuses to fall back to the platform key, so no platform credit hold.
            return None

        client = self._require_service_client()
        authorization = _service_authorization(submission.runtime_context)
        payload = client.post(
            "/usage/jobs",
            body={
                "idempotency_key": submission.idempotency_key,
                "operation_kind": SERVICE_USAGE_OPERATION_KIND[submission.operation_kind],
                "request_ref": submission.request_ref,
                "estimated_units": USAGE_ESTIMATE_UNITS[submission.operation_kind],
            },
            authorization=authorization,
        )
        log_event(
            logger,
            logging.INFO,
            "model_job_usage_hold_authorized",
            operation_kind=submission.operation_kind,
            request_ref=submission.request_ref,
            usage_job_id=str(payload["job_id"]),
        )
        return str(payload["job_id"])

    def _require_service_client(self) -> ServiceEngineBridgeClient:
        if self._service_client_factory is None:
            raise ModelJobError(
                status_code=502,
                code="service_engine_unreachable",
                message="service bridge is not configured",
                retryable=True,
            )
        return self._service_client_factory()

    @staticmethod
    def _create_response(record: ModelJobRecord) -> dict[str, Any]:
        return {
            "job_id": record.job_id,
            "pipeline_id": record.pipeline_id,
            "status": record.status.value,
            "operation_kind": record.operation_kind,
            "request_ref": record.request_ref,
            "status_url": f"/v1/jobs/{record.job_id}",
        }

    @staticmethod
    def _detail_response(record: ModelJobRecord) -> dict[str, Any]:
        return {
            "job_id": record.job_id,
            "pipeline_id": record.pipeline_id,
            "status": record.status.value,
            "operation_kind": record.operation_kind,
            "request_ref": record.request_ref,
            "document": document_to_data(record.document),
            "document_patch": {"patches": [patch_to_data(patch) for patch in record.document_patch]},
            "artifacts": {
                artifact_ref: artifact_descriptor_to_api_data(descriptor)
                for artifact_ref, descriptor in record.artifacts.items()
            },
            "stage_reports": [stage_report_to_data(report) for report in record.stage_reports],
            "error": record.error,
        }


def _merge_error_payload(
    primary: dict[str, Any] | None,
    secondary: dict[str, Any],
) -> dict[str, Any]:
    if primary is None:
        return secondary
    details = dict(primary.get("details") or {})
    details["billing"] = secondary
    return {
        "code": primary["code"],
        "message": primary["message"],
        "retryable": bool(primary.get("retryable", False)),
        "details": details,
    }


def _saas_owner_scope(authorization: str) -> str:
    normalized = authorization.strip()
    return f"saas:{hashlib.sha256(normalized.encode('utf-8')).hexdigest()}"


def _service_session_key_from_authorization(authorization: str | None) -> str:
    normalized = (authorization or "").strip()
    if not normalized:
        raise ModelJobError(
            status_code=401,
            code="session_key_required",
            message="Authorization header is required for saas mode",
        )

    scheme, _, token = normalized.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise ModelJobError(
            status_code=401,
            code="session_key_required",
            message="Authorization header is required for saas mode",
        )
    return token.strip()


def _service_authorization(runtime_context: StageRuntimeContext) -> str:
    session_key = (runtime_context.service_session_key or "").strip()
    if not session_key:
        raise ValueError("runtime_context.service_session_key is required for saas mode")
    return f"Bearer {session_key}"
