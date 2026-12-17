from __future__ import annotations

import hashlib
import json
import importlib
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image

import model_engine.api.operations as jobs_module
from model_engine.tests.job_fakes import PlaceholderJobExecutor
from model_engine.api.job_types import JobExecutionRequest, JobExecutionResult, JobExecutor, ModelJobStatus
from model_engine.api.jobs import ModelJobManager
from model_engine.api.operations import OrchestratedJobExecutor
from model_engine.api.artifact_io import UploadedBinaryPart
from model_engine.api.submissions import submission_from_api_payload
from model_engine.contracts.artifacts import ArtifactDescriptor
from model_engine.contracts.document_ir import DocumentIR, TextBlock
from model_engine.contracts.stages import (
    ExecutionMode,
    StageReport,
    StageRequest,
    StageResponse,
    StageRuntimeContext,
    StageStatus,
)
from dataclasses import replace

from model_engine.providers import BUILTIN_PROVIDERS, ImageEditRequest, ImageEditSupport, ProviderRegistry
from model_engine.stages.base import Stage


class OrchestratedJobExecutorTests(unittest.TestCase):
    def test_reused_executor_uses_fresh_primary_bitmap_artifact_for_each_job(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)
            first_image = _write_sample_image(workspace / "first.png")
            second_image = _write_sample_image(workspace / "second.png")
            executor = OrchestratedJobExecutor()

            with patch(
                "model_engine.api.operations._build_operation_stages",
                return_value=[_RecordingInputArtifactStage()],
            ):
                first = executor.execute(
                    _inpaint_job_request(workspace, job_id="job_first", image_path=first_image)
                )
                second = executor.execute(
                    _inpaint_job_request(workspace, job_id="job_second", image_path=second_image)
                )

            self.assertEqual(ModelJobStatus.SUCCEEDED, first.status)
            self.assertEqual(ModelJobStatus.SUCCEEDED, second.status)
            self.assertEqual(first_image.resolve().as_uri(), first.stage_reports[0].metrics["input_uri"])
            self.assertEqual(second_image.resolve().as_uri(), second.stage_reports[0].metrics["input_uri"])
            self.assertNotEqual(
                first.stage_reports[0].metrics["input_uri"],
                second.stage_reports[0].metrics["input_uri"],
            )

    def test_detect_job_runs_text_detection_then_ocr(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            request = _job_request(Path(tmpdir), operation_kind="detect")
            executor = OrchestratedJobExecutor()

            with patch(
                "model_engine.builtin_models.craft_text_detection._detect_with_craft",
                side_effect=_fake_detect_text,
            ), patch(
                "model_engine.builtin_models.manga_ocr._recognize_with_manga_ocr",
                side_effect=_fake_recognize_text,
            ):
                result = executor.execute(request)

            self.assertEqual(ModelJobStatus.SUCCEEDED, result.status)
            self.assertEqual(["text_detection", "ocr"], [report.stage_name for report in result.stage_reports])
            self.assertEqual("craft", result.document.stage_meta["text_detection"]["engine"])
            self.assertEqual("manga_ocr", result.document.stage_meta["ocr"]["engine"])
            self.assertEqual(1, len(result.document.text_blocks))
            self.assertEqual("block_0001", result.document.text_blocks[0].block_id)
            self.assertEqual("縦書きテキスト", result.document.text_blocks[0].source_lang_text)
            self.assertEqual("", result.document.text_blocks[0].translated_text)
            self.assertEqual("region_0001", result.document.text_blocks[0].source_region_ref)
            self.assertEqual(
                ["set_stage_meta", "replace_text_blocks", "set_stage_meta"],
                [patch.op.value for patch in result.document_patch],
            )

    def test_translate_job_uses_existing_text_blocks_without_redetecting(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            request = _job_request(Path(tmpdir), operation_kind="translate")
            request.document.text_blocks = [_detected_text_block()]
            executor = OrchestratedJobExecutor()

            with patch(
                "model_engine.builtin_models.craft_text_detection._detect_with_craft",
                side_effect=AssertionError("translate must not run text detection"),
            ), patch(
                "model_engine.builtin_models.manga_ocr._recognize_with_manga_ocr",
                side_effect=AssertionError("translate must not run OCR"),
            ), patch(
                "model_engine.providers.text_chat._post_chat_completions",
                side_effect=_fake_translate_blocks,
            ):
                result = executor.execute(request)

            self.assertEqual(ModelJobStatus.SUCCEEDED, result.status)
            self.assertEqual(
                ["translation"],
                [report.stage_name for report in result.stage_reports],
            )
            self.assertEqual(1, len(result.document.text_blocks))
            self.assertEqual("縦書きテキスト", result.document.text_blocks[0].source_lang_text)
            self.assertEqual("세로쓰기 텍스트", result.document.text_blocks[0].translated_text)
            self.assertNotIn("ocr", result.document.stage_meta)
            self.assertNotIn("text_detection", result.document.stage_meta)
            text_block_patches = [
                patch for patch in result.document_patch if patch.op.value == "replace_text_blocks"
            ]
            self.assertEqual(1, len(text_block_patches))
            self.assertEqual(
                "縦書きテキスト",
                text_block_patches[0].payload["text_blocks"][0]["source_lang_text"],
            )
            self.assertEqual(
                "openai_compatible",
                result.document.stage_meta["translation"]["engine"],
            )

    def test_translate_job_fails_without_detected_source_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            request = _job_request(Path(tmpdir), operation_kind="translate")
            request.document.text_blocks = [TextBlock(block_id="block-empty")]
            executor = OrchestratedJobExecutor()

            with patch(
                "model_engine.providers.text_chat._post_chat_completions",
                side_effect=AssertionError("translate provider must not run without source text"),
            ):
                result = executor.execute(request)

            self.assertEqual(ModelJobStatus.FAILED, result.status)
            self.assertEqual(["translation"], [report.stage_name for report in result.stage_reports])
            self.assertEqual("translation_invalid_output", result.stage_reports[0].error_code)
            self.assertIn("source_lang_text", result.stage_reports[0].error_message or "")

    def test_inpaint_job_detects_mask_then_returns_masked_inpaint_layer(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            request = _job_request(Path(tmpdir), operation_kind="inpaint")
            request.runtime_context.metadata["inpaint_provider"] = "gemini"
            executor = OrchestratedJobExecutor()

            with patch(
                "model_engine.builtin_models.craft_text_detection._detect_with_craft",
                side_effect=_fake_detect_text,
            ), patch(
                "model_engine.builtin_models.inpaint.BUILTIN_PROVIDERS",
                _providers_with_fake_gemini_edit(),
            ):
                result = executor.execute(request)

            self.assertEqual(ModelJobStatus.SUCCEEDED, result.status)
            self.assertEqual(
                ["text_detection", "mask_or_erase_planning", "inpaint"],
                [report.stage_name for report in result.stage_reports],
            )
            self.assertEqual(
                "mask_artifact",
                result.stage_reports[-1].metrics["composite_mask_mode"],
            )
            self.assertEqual(2, result.stage_reports[-1].metrics["output_mask_dilate_radius"])
            # The fake CRAFT finds the same box again on the provider's page, so it counts as leftover text.
            self.assertEqual(
                "residual_only" if _opencv_available() else "unavailable",
                result.stage_reports[-1].metrics["local_text_cleanup"],
            )
            self.assertEqual(1, result.stage_reports[-1].metrics["residual_region_count"])
            self.assertGreater(result.stage_reports[-1].metrics["residual_mask_pixel_count"], 0)
            bitmap_artifact = next(
                descriptor
                for descriptor in result.artifacts.values()
                if descriptor.metadata.get("role") == "inpainting_layer_bitmap"
            )
            output_image = Image.open(Path(bitmap_artifact.uri.removeprefix("file://"))).convert("RGBA")
            self.assertEqual((0, 255, 0, 255), output_image.getpixel((5, 5)))
            self.assertEqual((0, 255, 0, 255), output_image.getpixel((2, 5)))
            self.assertEqual((0, 0, 0, 0), output_image.getpixel((40, 0)))

    def test_model_job_manager_defaults_to_orchestrated_executor(self) -> None:
        manager = ModelJobManager()
        self.assertIsInstance(manager._executor, OrchestratedJobExecutor)

    def test_saas_job_persists_service_session_key_for_background_billing(self) -> None:
        service_client = _RecordingServiceClient()
        manager = ModelJobManager(
            executor=PlaceholderJobExecutor(sleep_seconds=0.0),
            service_client_factory=lambda: service_client,
        )
        submission = submission_from_api_payload(
            _payload_object(_job_payload(operation_kind="translate", mode="saas"))
        )

        status_code, response = manager.create_job(
            submission,
            authorization="Bearer demo-session",
        )

        self.assertEqual(202, status_code)
        record = manager._jobs_by_id[response["job_id"]]
        manager.close()
        self.assertIsNone(record.runtime_context.service_session_key)
        self.assertEqual("Bearer demo-session", service_client.calls[-1]["authorization"])
        self.assertEqual("Bearer demo-session", service_client.calls[0]["authorization"])

    def test_multipart_submission_materializes_primary_bitmap_and_updates_fingerprint(self) -> None:
        payload = _job_payload(operation_kind="translate", mode="local")
        payload["artifacts"] = {
            "artifact://input/primary_bitmap": {
                "artifact_ref": "artifact://input/primary_bitmap",
                "kind": "bitmap",
                "media_type": "image/png",
                "uri": "upload://primary_bitmap",
            }
        }
        first = submission_from_api_payload(
            _payload_object(payload),
            primary_bitmap=UploadedBinaryPart(
                part_name="primary_bitmap",
                filename="page.png",
                media_type="image/png",
                content=b"first-image",
            ),
        )
        second = submission_from_api_payload(
            _payload_object(payload),
            primary_bitmap=UploadedBinaryPart(
                part_name="primary_bitmap",
                filename="page.png",
                media_type="image/png",
                content=b"second-image",
            ),
        )

        self.addCleanup(first.upload.cleanup)
        self.addCleanup(second.upload.cleanup)
        first_artifact = first.artifacts["artifact://input/primary_bitmap"]
        self.assertTrue(first_artifact.uri.startswith("file://"))
        self.assertEqual(
            f"sha256:{hashlib.sha256(b'first-image').hexdigest()}",
            first_artifact.checksum,
        )
        self.assertEqual(len(b"first-image"), first_artifact.byte_size)
        self.assertNotEqual(first.request_fingerprint, second.request_fingerprint)

    def test_job_detail_response_includes_document_patch(self) -> None:
        manager = ModelJobManager(
            executor=PlaceholderJobExecutor(sleep_seconds=0.0),
        )
        submission = submission_from_api_payload(
            _payload_object(_job_payload(operation_kind="detect", mode="local"))
        )

        self.addCleanup(manager.close)
        _, response = manager.create_job(submission)
        detail = _wait_for_terminal_job(manager, response["job_id"])

        self.assertEqual("succeeded", detail["status"])
        self.assertIn("document_patch", detail)
        self.assertEqual("set_stage_meta", detail["document_patch"]["patches"][0]["op"])

    def test_manager_uses_server_file_workspace_for_logical_api_workspace(self) -> None:
        executor = _CapturingExecutor()
        manager = ModelJobManager(executor=executor)
        submission = submission_from_api_payload(
            _payload_object(_job_payload(operation_kind="detect", mode="local"))
        )

        self.addCleanup(manager.close)
        _, response = manager.create_job(submission)
        detail = _wait_for_terminal_job(manager, response["job_id"])

        self.assertEqual("succeeded", detail["status"])
        self.assertEqual(1, len(executor.requests))
        execution_context = executor.requests[0].runtime_context
        self.assertTrue(execution_context.workspace_uri.startswith("file://"))
        self.assertEqual(
            "workspace://project/proj-1/page/001",
            execution_context.metadata["client_workspace_uri"],
        )

    def test_background_executor_exception_is_logged_with_job_context(self) -> None:
        manager = ModelJobManager(executor=_ExplodingExecutor())
        submission = submission_from_api_payload(
            _payload_object(_job_payload(operation_kind="detect", mode="local"))
        )

        with self.assertLogs("model_engine.api.jobs", level="ERROR") as captured:
            self.addCleanup(manager.close)
            _, response = manager.create_job(submission)
            detail = _wait_for_terminal_job(manager, response["job_id"])

        logs = "\n".join(captured.output)
        self.assertEqual("failed", detail["status"])
        self.assertIn("model_job_exception", logs)
        self.assertIn(response["job_id"], logs)
        self.assertIn("pipe_", logs)
        self.assertIn("RuntimeError: executor boom", logs)

    def test_inpaint_provider_selection_uses_runtime_config(self) -> None:
        original_config = jobs_module.RUNTIME_CONFIG
        try:
            jobs_module.RUNTIME_CONFIG = {
                "TOWA_INPAINT_PROVIDER": "factchat",
                "TOWA_INPAINT_MODEL_NAME": "runtime-model",
            }
            with tempfile.TemporaryDirectory() as tmpdir:
                request = _job_request(Path(tmpdir), operation_kind="inpaint")
                request.runtime_context.mode = ExecutionMode.SAAS
                stages = jobs_module._build_operation_stages(request, registry=jobs_module._build_builtin_registry())

            inpaint_stage = stages[-1]
            self.assertEqual("inpaint", inpaint_stage.stage_name)
            self.assertEqual("factchat", inpaint_stage.stage_config()["provider"])
            self.assertEqual("runtime-model", inpaint_stage.stage_config()["model_name"])
        finally:
            jobs_module.RUNTIME_CONFIG = original_config


def _inpaint_job_request(
    workspace_dir: Path,
    *,
    job_id: str,
    image_path: Path,
) -> JobExecutionRequest:
    document = DocumentIR(id=f"doc_{job_id}", name="page.png", width=48, height=32)
    artifact = ArtifactDescriptor(
        artifact_ref="artifact://input/primary_bitmap",
        kind="bitmap",
        media_type="image/png",
        uri=image_path.resolve().as_uri(),
        width=48,
        height=32,
        metadata={"role": "input_page"},
    )
    return JobExecutionRequest(
        job_id=job_id,
        pipeline_id=f"pipe_{job_id}",
        schema_version="v1",
        operation_kind="inpaint",
        request_ref=f"req_{job_id}",
        document=document,
        artifacts={artifact.artifact_ref: artifact},
        runtime_context=StageRuntimeContext(
            mode=ExecutionMode.LOCAL,
            workspace_uri=workspace_dir.resolve().as_uri(),
            requested_by="test_job_executor",
        ),
    )


def _job_request(workspace_dir: Path, *, operation_kind: str) -> JobExecutionRequest:
    image_path = _write_sample_image(workspace_dir / "page.png")
    document = DocumentIR(id=f"doc_{operation_kind}", name="page.png", width=48, height=32)
    artifact = ArtifactDescriptor(
        artifact_ref="artifact://sample/input_bitmap",
        kind="bitmap",
        media_type="image/png",
        uri=image_path.resolve().as_uri(),
        width=48,
        height=32,
        metadata={"role": "input_page"},
    )
    return JobExecutionRequest(
        job_id=f"job_{operation_kind}",
        pipeline_id=f"pipe_{operation_kind}",
        schema_version="v1",
        operation_kind=operation_kind,
        request_ref=f"req_{operation_kind}",
        document=document,
        artifacts={artifact.artifact_ref: artifact},
        runtime_context=StageRuntimeContext(
            mode=ExecutionMode.LOCAL,
            workspace_uri=workspace_dir.resolve().as_uri(),
            requested_by="test_job_executor",
            session_provider_secrets={
                "openai_compatible": "test-translation-key",
                "gemini": "test-gemini-key",
            },
        ),
    )


def _write_sample_image(path: Path) -> Path:
    image = Image.new("RGB", (48, 32), color=(255, 255, 255))
    image.save(path)
    return path


def _fake_detect_text(image_path: str, config: dict[str, object]) -> dict[str, object]:
    _ = image_path
    _ = config
    return {
        "polys": [
            [[4, 4], [20, 4], [20, 24], [4, 24]],
        ],
        "scores": [0.97],
    }


def _fake_recognize_text(image, config: dict[str, object]) -> str:
    _ = image
    _ = config
    return "縦書きテキスト"


def _detected_text_block() -> TextBlock:
    return TextBlock(
        block_id="block_0001",
        source_lang_text="縦書きテキスト",
        translated_text="",
        polygon=[],
        bbox={"x": 4, "y": 4, "width": 16, "height": 20},
        reading_order=1,
        writing_mode="vertical",
        source_region_ref="region_0001",
    )


def _fake_translate_blocks(*, body, **kwargs):
    blocks = json.loads(body["messages"][1]["content"])["blocks"]
    entries = [{"block_id": b["block_id"], "translated_text": "세로쓰기 텍스트"} for b in blocks]
    return {"choices":[{"message":{"content":json.dumps({"translations":entries})}}]}


def _providers_with_fake_gemini_edit() -> ProviderRegistry:
    gemini = BUILTIN_PROVIDERS.get("gemini")
    fake = replace(gemini, image_edit=ImageEditSupport(edit=_fake_generate_green_page, default_model="fake-model"))
    return ProviderRegistry([fake])


def _fake_generate_green_page(request: ImageEditRequest, *, api_key: str | None) -> bytes:
    source_image = Image.open(BytesIO(request.image_png)).convert("RGBA")
    edited = Image.new("RGBA", source_image.size, color=(0, 255, 0, 255))
    buffer = BytesIO()
    edited.save(buffer, format="PNG")
    return buffer.getvalue()


def _opencv_available() -> bool:
    try:
        importlib.import_module("cv2")
        importlib.import_module("numpy")
    except Exception:
        return False
    return True


class _RecordingInputArtifactStage(Stage):
    @property
    def stage_name(self) -> str:
        return "artifact_registry_probe"

    def run(self, request: StageRequest) -> StageResponse:
        input_ref = "artifact://input/primary_bitmap"
        input_uri = request.artifacts[input_ref].uri
        now = datetime.now(timezone.utc)
        report = StageReport(
            stage_name=request.stage_name,
            stage_run_id=request.stage_run_id,
            status=StageStatus.SUCCEEDED,
            input_refs=sorted(request.artifacts.keys()),
            output_refs=[],
            warnings=[],
            metrics={
                "input_ref": input_ref,
                "input_uri": input_uri,
            },
            provider=request.credential_bindings.get("primary_provider"),
            started_at=now,
            finished_at=now,
        )
        return StageResponse(
            schema_version=request.schema_version,
            stage_name=request.stage_name,
            stage_run_id=request.stage_run_id,
            status=StageStatus.SUCCEEDED,
            patches=[],
            artifacts={},
            stage_report=report,
        )


class _RecordingServiceClient:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def post(
        self,
        path: str,
        *,
        body: dict[str, object] | None = None,
        authorization: str | None = None,
    ) -> dict[str, object]:
        self.calls.append(
            {
                "path": path,
                "body": dict(body or {}),
                "authorization": authorization,
            }
        )
        if path == "/usage/jobs":
            return {
                "job_id": "svc_job_1",
                "status": "authorized",
                "reserved_units": 20,
                "hold_expires_at": "2026-03-25T01:00:00Z",
            }
        return {"status": "ok"}


class _CapturingExecutor(JobExecutor):
    def __init__(self) -> None:
        self.requests: list[JobExecutionRequest] = []

    def execute(self, request: JobExecutionRequest) -> JobExecutionResult:
        self.requests.append(request)
        return JobExecutionResult(
            status=ModelJobStatus.SUCCEEDED,
            document=request.document,
            artifacts=dict(request.artifacts),
            document_patch=[],
            stage_reports=[],
        )


class _ExplodingExecutor(JobExecutor):
    def execute(self, request: JobExecutionRequest) -> JobExecutionResult:
        _ = request
        raise RuntimeError("executor boom")


def _job_payload(*, operation_kind: str, mode: str) -> dict[str, object]:
    return {
        "schema_version": "v1",
        "idempotency_key": f"project:proj-1:page:001:op:{operation_kind}:v:1",
        "operation_kind": operation_kind,
        "request_ref": "project/proj-1/page/001",
        "document": {
            "id": "doc_page_001",
            "name": "page-001",
            "width": 800,
            "height": 1200,
            "layers": [
                {
                    "id": "layer_original",
                    "name": "Original",
                    "type": "graphic",
                    "left": 0,
                    "top": 0,
                    "width": 800,
                    "height": 1200,
                    "source_ref": "artifact://page-original",
                }
            ],
            "text_blocks": [],
            "stage_meta": {},
        },
        "artifacts": {
            "artifact://page-original": {
                "artifact_ref": "artifact://page-original",
                "kind": "bitmap",
                "media_type": "image/png",
                "uri": "https://storage.example.test/page-001.png",
            }
        },
        "runtime_context": {
            "mode": mode,
            "workspace_uri": "workspace://project/proj-1/page/001",
            "requested_by": "user@example.com",
            "target_regions": [],
            "selected_layer_ids": [],
        },
    }


def _payload_object(payload: dict[str, object]) -> SimpleNamespace:
    return SimpleNamespace(
        schema_version=payload["schema_version"],
        idempotency_key=payload["idempotency_key"],
        operation_kind=payload["operation_kind"],
        request_ref=payload["request_ref"],
        document=payload["document"],
        artifacts=payload["artifacts"],
        runtime_context=payload["runtime_context"],
    )


def _wait_for_terminal_job(manager: ModelJobManager, job_id: str) -> dict[str, object]:
    deadline = time.time() + 2.0
    while time.time() < deadline:
        detail = manager.get_job(job_id)
        if detail["status"] in {"succeeded", "failed", "partial"}:
            return detail
        time.sleep(0.01)
    raise AssertionError(f"Timed out waiting for job {job_id} to finish")


if __name__ == "__main__":
    unittest.main()
