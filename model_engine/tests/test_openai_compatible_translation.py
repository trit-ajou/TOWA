from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from model_engine.builtin_models.translation import (
    TRANSLATION_MODEL_ID,
    register_translation_model,
    run_translation,
)
from model_engine.providers.text_chat import (
    _chat_completions_url,
    _chat_completion_response_text,
    _post_chat_completions,
)
from model_engine.contracts.artifacts import ArtifactDescriptor
from model_engine.contracts.document_ir import DocumentIR, TextBlock
from model_engine.contracts.models import StageKind
from model_engine.contracts.patches import apply_patches
from model_engine.contracts.stages import ExecutionMode, StageRequest, StageRuntimeContext, StageStatus
from model_engine.models import ModelRegistry
from model_engine.stages import AdapterBackedStage


class OpenAICompatibleTranslationTests(unittest.TestCase):
    def test_run_translation_does_not_require_api_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            request = _stage_request(Path(tmpdir))

            with _mock_chat():
                response = run_translation(request)

            self.assertEqual(StageStatus.SUCCEEDED, response.status)
            self.assertEqual("openai_compatible", response.stage_report.metrics["engine"])
            self.assertEqual(2, response.stage_report.metrics["translated_count"])
            artifact = next(iter(response.artifacts.values()))
            payload = json.loads(Path(artifact.uri.removeprefix("file://")).read_text(encoding="utf-8"))
            self.assertEqual("openai_compatible", payload["engine"])
            self.assertEqual("안녕", payload["blocks"][0]["translated_text"])

            document = request.document.clone()
            apply_patches(document, response.patches)
            self.assertEqual("세계", document.text_blocks[1].translated_text)

    def test_registry_runs_builtin_openai_compatible_translation_stage(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            registry = ModelRegistry()
            register_translation_model(registry)
            stage = AdapterBackedStage(
                "translation",
                stage_kind=StageKind.TRANSLATION,
                registry=registry,
                preferred_model_id=TRANSLATION_MODEL_ID,
                config={
                    "provider": "openai_compatible",
                    "source_language": "Japanese",
                    "target_language": "Korean",
                },
            )

            with _mock_chat():
                response = stage.run(_stage_request(Path(tmpdir)))

            self.assertEqual(StageStatus.SUCCEEDED, response.status)
            self.assertEqual(
                TRANSLATION_MODEL_ID,
                response.stage_report.metrics["model_id"],
            )

    def test_chat_completion_helpers_accept_common_shapes(self) -> None:
        self.assertEqual(
            "http://127.0.0.1:1234/v1/chat/completions",
            _chat_completions_url("http://127.0.0.1:1234/v1"),
        )
        self.assertEqual(
            "hello",
            _chat_completion_response_text({"choices": [{"message": {"content": "hello"}}]}),
        )

    def test_post_chat_completions_sends_gateway_compatible_headers(self) -> None:
        class _Response:
            def __enter__(self) -> "_Response":
                return self

            def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
                return None

            def read(self) -> bytes:
                return b'{"choices":[{"message":{"content":"{\\"translations\\":[]}"}}]}'

        captured: dict[str, str] = {}

        def _fake_urlopen(request: object, timeout: float) -> _Response:
            _ = timeout
            captured.update(dict(request.header_items()))
            return _Response()

        with patch(
            "model_engine.providers.text_chat.urlrequest.urlopen",
            side_effect=_fake_urlopen,
        ):
            _post_chat_completions(
                base_url="https://factchat-cloud.mindlogic.ai/v1/gateway",
                body={"model": "gemini-3.1-flash-lite-preview", "messages": []},
                api_key="test-key",
                timeout_seconds=3,
            )

        self.assertEqual("application/json", captured["Accept"])
        self.assertEqual("application/json", captured["Content-type"])
        self.assertEqual("curl/8.7.1", captured["User-agent"])
        self.assertEqual("Bearer test-key", captured["Authorization"])


def _stage_request(workspace_dir: Path) -> StageRequest:
    return StageRequest(
        schema_version="v1",
        pipeline_id="pipe_openai_compatible_translation_test",
        job_id="job_openai_compatible_translation_test",
        stage_name="translation",
        stage_run_id="pipe_openai_compatible_translation_test:translation:1",
        document=DocumentIR(
            id="doc_translation_test",
            name="translation-test",
            width=64,
            height=32,
            text_blocks=[
                TextBlock(
                    block_id="block_0001",
                    source_lang_text="こんにちは",
                    translated_text="",
                    bbox={"x": 2, "y": 2, "width": 10, "height": 8},
                    writing_mode="vertical",
                    source_region_ref="region_0001",
                ),
                TextBlock(
                    block_id="block_0002",
                    source_lang_text="世界",
                    translated_text="",
                    bbox={"x": 16, "y": 4, "width": 8, "height": 8},
                    writing_mode="vertical",
                    source_region_ref="region_0002",
                ),
            ],
        ),
        artifacts={
            "artifact://sample/input_bitmap": ArtifactDescriptor(
                artifact_ref="artifact://sample/input_bitmap",
                kind="bitmap",
                media_type="image/png",
                uri=(workspace_dir / "page.png").resolve().as_uri(),
                width=64,
                height=32,
            )
        },
        stage_config={
            "provider": "openai_compatible",
            "base_url": "http://127.0.0.1:1234/v1",
            "source_language": "Japanese",
            "target_language": "Korean",
        },
        runtime_context=StageRuntimeContext(
            mode=ExecutionMode.LOCAL,
            workspace_uri=workspace_dir.resolve().as_uri(),
        ),
    )


def _mock_chat():
    content = json.dumps(
        {
            "translations": [
                {"block_id": "block_0002", "translated_text": "세계"},
                {"block_id": "block_0001", "translated_text": "안녕"},
            ]
        }
    )
    return patch(
        "model_engine.providers.text_chat._post_chat_completions",
        return_value={"choices": [{"message": {"content": content}}]},
    )


if __name__ == "__main__":
    unittest.main()
