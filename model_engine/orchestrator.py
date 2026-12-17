from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional
from uuid import uuid4

from .contracts.artifacts import (
    ArtifactDescriptor,
    ArtifactRegistry,
    InMemoryArtifactRegistry,
)
from .contracts.document_ir import DocumentIR
from .contracts.patches import PatchOperation, apply_patches
from .contracts.stages import (
    StageReport,
    StageRequest,
    StageRuntimeContext,
    StageStatus,
)
from .credentials import CredentialResolver, DefaultCredentialResolver
from .logging_utils import log_event, log_exception
from .stage_artifact_dumps import StageArtifactDumper
from .stages.base import Stage

logger = logging.getLogger(__name__)

@dataclass
class PipelineRunResult:
    job_id: str
    pipeline_id: str
    status: StageStatus
    document: DocumentIR
    artifacts: dict[str, ArtifactDescriptor]
    applied_patches: list[PatchOperation] = field(default_factory=list)
    stage_reports: list[StageReport] = field(default_factory=list)


class PipelineOrchestrator:
    def __init__(
        self,
        artifact_registry: Optional[ArtifactRegistry] = None,
        credential_resolver: Optional[CredentialResolver] = None,
    ) -> None:
        self.artifact_registry = artifact_registry or InMemoryArtifactRegistry()
        self.credential_resolver = credential_resolver or DefaultCredentialResolver()

    def run(
        self,
        *,
        document: DocumentIR,
        stages: list[Stage],
        runtime_context: StageRuntimeContext,
        initial_artifacts: Optional[dict[str, ArtifactDescriptor]] = None,
        job_id: Optional[str] = None,
        pipeline_id: Optional[str] = None,
    ) -> PipelineRunResult:
        active_document = document.clone()
        job_id = job_id or f"job_{uuid4().hex}"
        pipeline_id = pipeline_id or f"pipe_{uuid4().hex}"
        applied_patches: list[PatchOperation] = []
        stage_reports: list[StageReport] = []

        for descriptor in (initial_artifacts or {}).values():
            if descriptor.artifact_ref not in self.artifact_registry.snapshot():
                self.artifact_registry.register_artifact(descriptor)

        final_status = StageStatus.SUCCEEDED
        stage_artifact_dumper = StageArtifactDumper.from_runtime_context(runtime_context)

        for index, stage in enumerate(stages, start=1):
            stage_run_id = f"{pipeline_id}:{stage.stage_name}:{index}"
            stage_config = stage.stage_config()
            request: StageRequest | None = None
            dump_dir = None
            log_event(
                logger,
                logging.INFO,
                "model_stage_started",
                job_id=job_id,
                pipeline_id=pipeline_id,
                stage_name=stage.stage_name,
                stage_run_id=stage_run_id,
                stage_index=index,
                stage_config_keys=sorted(stage_config),
            )

            try:
                credential_bindings, resolved_credentials = self.credential_resolver.resolve_for_stage(
                    stage_name=stage.stage_name,
                    runtime_context=runtime_context,
                    stage_config=stage_config,
                )
                request = StageRequest(
                    schema_version="v1",
                    pipeline_id=pipeline_id,
                    job_id=job_id,
                    stage_name=stage.stage_name,
                    stage_run_id=stage_run_id,
                    document=active_document.clone(),
                    artifacts=self.artifact_registry.snapshot(),
                    patches_applied=list(applied_patches),
                    stage_config=stage_config,
                    credential_bindings=credential_bindings,
                    resolved_credentials=resolved_credentials,
                    runtime_context=runtime_context,
                )
                dump_dir = stage_artifact_dumper.dump_input(request)
                response = stage.run(request)

                for descriptor in response.artifacts.values():
                    if descriptor.artifact_ref in self.artifact_registry.snapshot():
                        raise ValueError(
                            f"stage returned duplicate artifact_ref: {descriptor.artifact_ref}"
                        )
                    self.artifact_registry.register_artifact(descriptor)

                apply_patches(active_document, response.patches)
                applied_patches.extend(response.patches)
                stage_reports.append(response.stage_report)
                dump_dir = stage_artifact_dumper.dump_output(
                    request=request,
                    response=response,
                    artifacts_after=self.artifact_registry.snapshot(),
                    document_after=active_document,
                ) or dump_dir
            except Exception as exc:
                if request is not None:
                    dump_dir = stage_artifact_dumper.dump_exception(
                        request=request,
                        exc=exc,
                    ) or dump_dir
                log_exception(
                    logger,
                    "model_stage_exception",
                    job_id=job_id,
                    pipeline_id=pipeline_id,
                    stage_name=stage.stage_name,
                    stage_run_id=stage_run_id,
                    stage_index=index,
                    stage_artifact_dump_dir=str(dump_dir) if dump_dir else None,
                )
                raise

            log_event(
                logger,
                logging.INFO if response.status is StageStatus.SUCCEEDED else logging.ERROR,
                "model_stage_finished",
                job_id=job_id,
                pipeline_id=pipeline_id,
                stage_name=stage.stage_name,
                stage_run_id=stage_run_id,
                status=response.status.value,
                patch_count=len(response.patches),
                artifact_count=len(response.artifacts),
                warning_count=len(response.stage_report.warnings),
                error_code=response.stage_report.error_code,
                error_message=response.stage_report.error_message,
                stage_artifact_dump_dir=str(dump_dir) if dump_dir else None,
            )

            if response.status is StageStatus.FAILED:
                final_status = StageStatus.FAILED
                break
            if response.status is StageStatus.PARTIAL and final_status is not StageStatus.FAILED:
                final_status = StageStatus.PARTIAL

        return PipelineRunResult(
            job_id=job_id,
            pipeline_id=pipeline_id,
            status=final_status,
            document=active_document,
            artifacts=self.artifact_registry.snapshot(),
            applied_patches=applied_patches,
            stage_reports=stage_reports,
        )
