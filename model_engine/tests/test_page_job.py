import tempfile
import unittest
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from fastapi.testclient import TestClient

from model_engine.api.app import create_app
from model_engine.api.job_types import ModelJobStatus
from model_engine.api.jobs import ModelJobManager
from model_engine.api.operations import OrchestratedJobExecutor
from model_engine.tests.job_fakes import PlaceholderJobExecutor
from model_engine.tests.test_job_api import (
    _FakeServiceClient,
    _job_payload,
    _wait_for_terminal_job,
)
from model_engine.tests.test_job_executor import (
    _fake_detect_text,
    _fake_recognize_text,
    _fake_translate_blocks,
    _job_request,
    _providers_with_fake_gemini_edit,
)


class PageJobTests(unittest.TestCase):
    def run_page(self, fail=False):
        from model_engine.builtin_models import inpaint

        gate = Barrier(2, timeout=5)

        def translate(**kwargs):
            gate.wait()
            if fail:
                raise ValueError("translation failed")
            return _fake_translate_blocks(**kwargs)

        original = inpaint.run_inpaint

        def paint(request):
            gate.wait()
            return original(request)

        with (
            tempfile.TemporaryDirectory() as temp,
            patch(
                "model_engine.builtin_models.craft_text_detection._detect_with_craft",
                side_effect=_fake_detect_text,
            ),
            patch(
                "model_engine.builtin_models.manga_ocr._recognize_with_manga_ocr", side_effect=_fake_recognize_text
            ),
            patch("model_engine.providers.text_chat._post_chat_completions", side_effect=translate),
            patch.object(inpaint, "run_inpaint", side_effect=paint),
            patch.object(inpaint, "BUILTIN_PROVIDERS", _providers_with_fake_gemini_edit()),
        ):
            request = _job_request(Path(temp), operation_kind="pipeline")
            return OrchestratedJobExecutor().execute(request)

    def test_shared_detection_and_parallel_branches(self):
        result = self.run_page()
        self.assertEqual(result.status, ModelJobStatus.SUCCEEDED)
        self.assertCountEqual(
            [r.stage_name for r in result.stage_reports],
            ["text_detection", "ocr", "translation", "mask_or_erase_planning", "inpaint"],
        )
        self.assertEqual(len([p for p in result.document_patch if p.op == "replace_text_blocks"]), 1)
        self.assertEqual(result.document.text_blocks[0].translated_text, "세로쓰기 텍스트")
        self.assertTrue(any(p.op == "add_layer" for p in result.document_patch))

    def test_failed_branch_keeps_original(self):
        result = self.run_page(fail=True)
        self.assertEqual(result.status, ModelJobStatus.FAILED)
        self.assertFalse(result.document_patch)
        self.assertFalse(result.document.text_blocks)
        self.assertEqual(result.error["details"]["stage_name"], "translation")

    def test_one_hold_and_no_secrets_after_completion(self):
        service = _FakeServiceClient()
        manager = ModelJobManager(
            executor=PlaceholderJobExecutor(sleep_seconds=0), service_client_factory=lambda: service
        )
        client = self.enterContext(TestClient(create_app(job_manager=manager)))
        payload = _job_payload(operation_kind="pipeline", mode="saas")
        headers = {"Authorization": "Bearer demo-session"}
        payload["runtime_context"]["session_provider_secrets"] = {"gemini": "fake"}
        response = client.post("/v1/jobs", json=payload, headers=headers)
        self.assertEqual(response.status_code, 202)
        job = response.json()["job_id"]
        _wait_for_terminal_job(client, job, headers=headers)
        self.assertEqual([c["path"] for c in service.calls], ["/usage/jobs", "/usage/jobs/svc_job_1/capture"])
        self.assertEqual(service.calls[0]["body"]["estimated_units"], 45)
        ctx = manager._jobs_by_id[job].runtime_context
        self.assertIsNone(ctx.service_session_key)
        self.assertFalse(ctx.session_provider_secrets)

    def test_expiry_skips_active_download_and_preserves_external_file(self):
        from model_engine.api.artifact_io import UploadedBinaryPart, file_artifact_path
        from model_engine.api.schemas import ModelJobCreateRequest
        from model_engine.api.submissions import submission_from_api_payload

        with tempfile.TemporaryDirectory() as temp:
            external = Path(temp) / "original.png"
            external.write_bytes(b"original")
            manager = ModelJobManager(executor=PlaceholderJobExecutor(sleep_seconds=0), retention_seconds=60)
            self.addCleanup(manager.close)
            payload = _job_payload(operation_kind="detect", mode="local")
            payload["runtime_context"]["workspace_uri"] = Path(temp).as_uri()
            payload["artifacts"] = {
                "input": dict(
                    artifact_ref="input", kind="bitmap", media_type="image/png", uri="upload://primary_bitmap"
                ),
                "external": dict(
                    artifact_ref="external", kind="bitmap", media_type="image/png", uri=external.as_uri()
                ),
            }

            def upload():
                return submission_from_api_payload(
                    ModelJobCreateRequest.model_validate(payload),
                    primary_bitmap=UploadedBinaryPart("primary_bitmap", "sample.png", "image/png", b"png"),
                )

            first = upload()
            path = file_artifact_path(first.artifacts["input"])
            _, result = manager.create_job(first)
            job = result["job_id"]
            _wait_for_terminal_job(TestClient(create_app(job_manager=manager)), job)
            replay = upload()
            self.assertEqual(manager.create_job(replay)[1]["job_id"], job)
            self.assertFalse(file_artifact_path(replay.artifacts["input"]).exists())
            with manager.download(job, artifact_ref="input"):
                manager.reap(now=float("inf"))
                self.assertTrue(path.exists())
            manager.reap(now=float("inf"))
            self.assertFalse(path.exists())
            self.assertTrue(external.exists())
            self.assertFalse(manager._jobs_by_id)
            self.assertFalse(manager._job_ids_by_idempotency)

    def test_page_upload_poll_and_download_share_one_job(self):
        import json
        from io import BytesIO

        from PIL import Image

        payload = _job_payload(operation_kind="pipeline", mode="local")
        payload["document"].update(width=48, height=32)
        payload["artifacts"]["artifact://page-original"]["uri"] = "upload://primary_bitmap"
        payload["runtime_context"]["session_provider_secrets"] = {"gemini": "fake"}
        png = BytesIO()
        Image.new("RGB", (48, 32), "white").save(png, "PNG")
        files = {
            "metadata": (None, json.dumps(payload), "application/json"),
            "primary_bitmap": ("page.png", png.getvalue(), "image/png"),
        }
        with (
            patch(
                "model_engine.builtin_models.craft_text_detection._detect_with_craft",
                side_effect=_fake_detect_text,
            ),
            patch(
                "model_engine.builtin_models.manga_ocr._recognize_with_manga_ocr", side_effect=_fake_recognize_text
            ),
            patch(
                "model_engine.providers.text_chat._post_chat_completions", side_effect=_fake_translate_blocks
            ) as chat,
            patch("model_engine.builtin_models.inpaint.BUILTIN_PROVIDERS", _providers_with_fake_gemini_edit()),
            TestClient(create_app()) as client,
        ):
            response = client.post("/v1/jobs", files=files)
            self.assertEqual(response.status_code, 202)
            job = response.json()["job_id"]
            detail = _wait_for_terminal_job(client, job)
            self.assertEqual(detail["status"], "succeeded", detail["error"])
            patches = detail["document_patch"]["patches"]
            blocks = next(p["payload"]["text_blocks"] for p in patches if p["op"] == "replace_text_blocks")
            self.assertEqual(blocks[0]["translated_text"], "세로쓰기 텍스트")
            ref = next(p["payload"]["layer"]["source_ref"] for p in patches if p["op"] == "add_layer")
            image = client.get(f"/v1/jobs/{job}/artifacts", params={"artifact_ref": ref})
            self.assertEqual(image.status_code, 200)
            self.assertEqual(Image.open(BytesIO(image.content)).size, (48, 32))
            self.assertEqual(client.post("/v1/jobs", files=files).json()["job_id"], job)
            chat.assert_called_once()

    def test_queue_limits_new_work_but_replays_existing_job(self):
        from threading import Event

        from model_engine.api.job_types import ModelJobError
        from model_engine.api.schemas import ModelJobCreateRequest
        from model_engine.api.submissions import submission_from_api_payload

        gate = Event()

        class Blocked(PlaceholderJobExecutor):
            def execute(self, request):
                if not gate.wait(5):
                    raise TimeoutError("test worker was not released")
                return super().execute(request)

        manager = ModelJobManager(executor=Blocked(sleep_seconds=0), max_workers=1)
        self.addCleanup(manager.close)
        self.addCleanup(gate.set)

        def submit(index):
            payload = _job_payload(operation_kind="detect", mode="local")
            payload["idempotency_key"] = str(index)
            return manager.create_job(submission_from_api_payload(ModelJobCreateRequest.model_validate(payload)))

        jobs = [submit(i)[1]["job_id"] for i in range(4)]
        self.assertEqual(submit(0)[1]["job_id"], jobs[0])
        with self.assertRaises(ModelJobError) as error:
            submit(4)
        self.assertEqual(error.exception.status_code, 429)
        manager.reap(now=float("inf"))
        self.assertEqual(len(manager._jobs_by_id), 4)

    def test_failed_page_releases_credits_and_discards_secrets(self):
        from model_engine.tests.test_job_api import _FailingExecutor

        service = _FakeServiceClient()
        manager = ModelJobManager(executor=_FailingExecutor(), service_client_factory=lambda: service)
        with TestClient(create_app(job_manager=manager)) as client:
            payload = _job_payload(operation_kind="pipeline", mode="saas")
            payload["runtime_context"]["session_provider_secrets"] = {"gemini": "fake"}
            headers = {"Authorization": "Bearer demo-session"}
            job = client.post("/v1/jobs", json=payload, headers=headers).json()["job_id"]
            self.assertEqual(_wait_for_terminal_job(client, job, headers=headers)["status"], "failed")
            self.assertEqual([c["path"] for c in service.calls], ["/usage/jobs", "/usage/jobs/svc_job_1/release"])
            context = manager._jobs_by_id[job].runtime_context
            self.assertFalse(context.session_provider_secrets)
            self.assertIsNone(context.service_session_key)
