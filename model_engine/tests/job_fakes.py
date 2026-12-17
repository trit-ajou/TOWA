import time
from datetime import datetime, timezone

from model_engine.api.job_types import (
    JobExecutionRequest,
    JobExecutionResult,
    JobExecutor,
    ModelJobStatus,
)
from model_engine.contracts.patches import PatchOperation
from model_engine.contracts.stages import StageReport, StageStatus

OPERATION_STAGE_NAMES = {
    "pipeline": ["text_detection", "ocr", "translation", "mask_or_erase_planning", "inpaint"],
    "detect": ["text_detection", "ocr"],
    "inpaint": ["text_detection", "mask_or_erase_planning", "inpaint"],
    "translate": ["translation"],
}
OPERATION_META_KEYS = {
    "pipeline": "pipeline",
    "detect": "text_detection",
    "inpaint": "inpaint",
    "translate": "translation",
}


class PlaceholderJobExecutor(JobExecutor):
    def __init__(self, *, sleep_seconds: float = 0.05) -> None:
        self._sleep_seconds = sleep_seconds

    def execute(self, request: JobExecutionRequest) -> JobExecutionResult:
        active_document = request.document.clone()
        stage_reports: list[StageReport] = []
        stage_names = OPERATION_STAGE_NAMES[request.operation_kind]

        for index, stage_name in enumerate(stage_names, start=1):
            if self._sleep_seconds:
                time.sleep(self._sleep_seconds)
            started_at = datetime.now(timezone.utc)
            finished_at = datetime.now(timezone.utc)
            stage_reports.append(
                StageReport(
                    stage_name=stage_name,
                    stage_run_id=f"{request.pipeline_id}:{stage_name}:{index}",
                    status=StageStatus.SUCCEEDED,
                    metrics={
                        "executor": "placeholder",
                        "operation_kind": request.operation_kind,
                        "request_ref": request.request_ref,
                    },
                    started_at=started_at,
                    finished_at=finished_at,
                )
            )

        active_document.stage_meta[OPERATION_META_KEYS[request.operation_kind]] = {
            "status": "done",
            "executor": "placeholder",
            "job_id": request.job_id,
            "pipeline_id": request.pipeline_id,
            "stage_count": len(stage_reports),
        }
        document_patch = [
            PatchOperation(
                op="set_stage_meta",
                payload={
                    "key": OPERATION_META_KEYS[request.operation_kind],
                    "value": dict(active_document.stage_meta[OPERATION_META_KEYS[request.operation_kind]]),
                },
            )
        ]

        return JobExecutionResult(
            status=ModelJobStatus.SUCCEEDED,
            document=active_document,
            artifacts=dict(request.artifacts),
            document_patch=document_patch,
            stage_reports=stage_reports,
        )
