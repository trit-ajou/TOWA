import json
import unittest
from unittest.mock import patch

from model_engine.api.provider_routing import translation_route
from model_engine.builtin_models.manga_ocr import _sort_regions_for_reading_order
from model_engine.builtin_models.translation_common import apply_translations
from model_engine.contracts.document_ir import TextBlock
from model_engine.contracts.stages import ExecutionMode, StageRuntimeContext
from model_engine.contracts.text_regions import TextRegion


class TranslationContextTests(unittest.TestCase):
    def test_upper_band_precedes_lower_right_balloon(self):
        regions = [
            TextRegion(k, bbox=dict(x=x, y=y, width=25, height=40))
            for k, x, y in [("bottom", 300, 150), ("left", 10, 0), ("right", 150, 10)]
        ]
        ordered = _sort_regions_for_reading_order(regions, mode="vertical_rtl")
        self.assertEqual([r.region_id for r in ordered], ["right", "left", "bottom"])

    def test_wrong_or_missing_ids_never_copy_dialogue_by_position(self):
        blocks = [TextBlock("a", "one"), TextBlock("b", "two")]
        for entries in [
            [("b", "two")],
            [("a", "one"), ("a", "two")],
            [("a", "one"), ("c", "two")],
            [("a", "one"), ("b", " ")],
            [("a", "one"), ("b", None)],
        ]:
            with self.subTest(entries=entries), self.assertRaises(ValueError):
                apply_translations(
                    blocks,
                    [dict(block_id=k, translated_text=v) for k, v in entries],
                    engine="test",
                    model_name="test",
                    source_language="en",
                    target_language="ko",
                )

    def test_client_endpoint_does_not_inherit_server_model(self):
        ctx = StageRuntimeContext(mode=ExecutionMode.LOCAL, workspace_uri="file:///tmp",
                                  metadata={"openai_compatible_base_url": "http://localhost:9000/v1"})
        route = translation_route(ctx, runtime_config={"TOWA_TRANSLATION_MODEL_NAME": "private-test"})
        self.assertNotEqual(route.config["model_name"], "private-test")

    @patch.dict("os.environ", {
        "TOWA_TRANSLATION_PROVIDER": "openai_compatible",
        "TOWA_TRANSLATION_MODEL_NAME": "local-test",
        "TOWA_OPENAI_COMPATIBLE_BASE_URL": "http://localhost:9000/v1",
    })
    def test_explicit_order_guides_chat_but_output_preserves_layer_order(self):
        import tempfile
        from pathlib import Path

        from model_engine.api.job_types import ModelJobStatus
        from model_engine.api.operations import OrchestratedJobExecutor
        from model_engine.tests.test_job_executor import _job_request

        with tempfile.TemporaryDirectory() as folder:
            request = _job_request(Path(folder), operation_kind="translate")
            request.runtime_context.session_provider_secrets = {}
            request.document.text_blocks = [
                TextBlock("answer", "yes", reading_order=1, speaker="B"),
                TextBlock("empty", "", translated_text="keep"),
                TextBlock("question", "ready?", reading_order=0, speaker="A"),
            ]
            entries = [
                dict(block_id="answer", translated_text="응"),
                dict(block_id="question", translated_text="준비됐어?"),
            ]
            with patch(
                "model_engine.providers.text_chat._post_chat_completions",
                return_value={"choices": [{"message": {"content": json.dumps({"translations": entries})}}]},
            ) as post:
                result = OrchestratedJobExecutor().execute(request)
            self.assertEqual(result.status, ModelJobStatus.SUCCEEDED)
            post.assert_called_once()
            call = post.call_args.kwargs
            self.assertIsNone(call["api_key"])
            self.assertEqual(call["base_url"], "http://localhost:9000/v1")
            self.assertEqual("local-test", call["body"]["model"])
            messages = call["body"]["messages"]
            sent = json.loads(messages[1]["content"])["blocks"]
            self.assertEqual([(b["block_id"], b["speaker"]) for b in sent], [("question", "A"), ("answer", "B")])
            self.assertEqual([b.translated_text for b in result.document.text_blocks], ["응", "keep", "준비됐어?"])
            self.assertEqual(result.stage_reports[0].metrics["order_source"], "reading_order")

            self.assertEqual(result.stage_reports[0].metrics["model_name"], "local")
            self.assertNotIn("local-test", repr(result.document_patch))
            for path in Path(folder).rglob("*.json"):
                self.assertNotIn("local-test", path.read_text())

    def test_local_errors_do_not_publish_the_requested_model(self):
        from pathlib import Path

        from model_engine.builtin_models.translation import run_translation
        from model_engine.tests.test_openai_compatible_translation import _stage_request

        request = _stage_request(Path("/tmp"))
        request.stage_config.update(provider="openai_compatible", model_name="private-test")
        with patch("model_engine.providers.text_chat._post_chat_completions",
                   side_effect=TimeoutError("private-test timed out")):
            result = run_translation(request)
        self.assertEqual(result.stage_report.error_code, "provider_timeout")
        self.assertNotIn("private-test", repr(result.stage_report))

    def test_partial_output_fails_without_replacing_layers(self):
        from pathlib import Path

        from model_engine.builtin_models.translation import run_translation
        from model_engine.tests.test_openai_compatible_translation import _stage_request

        request = _stage_request(Path("/tmp"))
        with patch(
            "model_engine.providers.text_chat._post_chat_completions",
            return_value={"choices": [{"message": {"content": '{"translations":[]}'}}]},
        ):
            result = run_translation(request)
        self.assertEqual(result.stage_report.error_code, "translation_invalid_output")
        self.assertFalse(result.patches)

    def test_unordered_ocr_follows_geometry_and_flags_uncertain_text(self):
        from model_engine.builtin_models.translation import page_context

        blocks = [
            TextBlock(k, "word", bbox=dict(x=x, y=y, width=10, height=25), writing_mode="vertical")
            for k, x, y in [("later", 90, 100), ("left", 10, 10), ("right", 50, 15)]
        ]
        blocks[0].style_hint["ocr_status"] = "needs_review"
        content, mode = page_context(blocks, "Japanese", "Korean")
        sent = json.loads(content)["blocks"]
        self.assertEqual(mode, "vertical_rtl")
        self.assertEqual([b["block_id"] for b in sent], ["right", "left", "later"])
        self.assertTrue(sent[2]["ocr_needs_review"])
        self.assertNotIn("style_hint", sent[2])
