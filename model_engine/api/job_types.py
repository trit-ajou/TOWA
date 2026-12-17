from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from tempfile import TemporaryDirectory
from typing import Any

from ..contracts.artifacts import ArtifactDescriptor
from ..contracts.document_ir import DocumentIR
from ..contracts.patches import PatchOperation
from ..contracts.stages import StageReport, StageRuntimeContext


class ModelJobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    PARTIAL = "partial"


TERMINAL_JOB_STATUSES = frozenset(
    {
        ModelJobStatus.SUCCEEDED,
        ModelJobStatus.FAILED,
        ModelJobStatus.PARTIAL,
    }
)


@dataclass
class ModelJobError(Exception):
    status_code: int
    code: str
    message: str
    retryable: bool = False
    details: dict[str, Any] | None = None


@dataclass
class JobSubmission:
    schema_version: str
    idempotency_key: str
    operation_kind: str
    request_ref: str
    request_fingerprint: str
    document: DocumentIR
    artifacts: dict[str, ArtifactDescriptor]
    runtime_context: StageRuntimeContext
    upload: TemporaryDirectory | None = None


@dataclass
class JobExecutionRequest:
    job_id: str
    pipeline_id: str
    schema_version: str
    operation_kind: str
    request_ref: str
    document: DocumentIR
    artifacts: dict[str, ArtifactDescriptor]
    runtime_context: StageRuntimeContext


@dataclass
class JobExecutionResult:
    status: ModelJobStatus
    document: DocumentIR
    artifacts: dict[str, ArtifactDescriptor]
    document_patch: list[PatchOperation] = field(default_factory=list)
    stage_reports: list[StageReport] = field(default_factory=list)
    error: dict[str, Any] | None = None


@dataclass
class ModelJobRecord:
    job_id: str
    pipeline_id: str
    owner_scope: str
    idempotency_key: str
    request_fingerprint: str
    schema_version: str
    operation_kind: str
    request_ref: str
    document: DocumentIR
    artifacts: dict[str, ArtifactDescriptor]
    runtime_context: StageRuntimeContext
    status: ModelJobStatus = ModelJobStatus.QUEUED
    document_patch: list[PatchOperation] = field(default_factory=list)
    stage_reports: list[StageReport] = field(default_factory=list)
    error: dict[str, Any] | None = None
    usage_job_id: str | None = None
    upload: TemporaryDirectory | None = None
    workspace: TemporaryDirectory | None = None
    expires_at: float | None = None
    downloads: int = 0


class JobExecutor(ABC):
    @abstractmethod
    def execute(self, request: JobExecutionRequest) -> JobExecutionResult:
        raise NotImplementedError


def error_payload(
    *,
    code: str,
    message: str,
    retryable: bool = False,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "code": code,
        "message": message,
        "retryable": retryable,
        "details": details,
    }
