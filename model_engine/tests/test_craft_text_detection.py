from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import sys
from threading import Barrier, Lock
import time
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from model_engine.builtin_models import craft_text_detection as craft
from model_engine.builtin_models.craft_text_detection import (
    CRAFT_TEXT_DETECTION_MODEL_ID,
    register_craft_text_detection_model,
    run_craft_text_detection,
)
from model_engine.contracts.artifacts import ArtifactDescriptor
from model_engine.contracts.document_ir import DocumentIR
from model_engine.contracts.models import StageKind
from model_engine.contracts.stages import (
    ExecutionMode,
    StageRequest,
    StageRuntimeContext,
    StageStatus,
)
from model_engine.models import ModelRegistry
from model_engine.stages import AdapterBackedStage


class CraftReuseTests(unittest.TestCase):
    def setUp(self):
        self.package = Mock()
        modules = patch.dict(sys.modules, {"craft_text_detector": self.package})
        modules.start()
        self.addCleanup(modules.stop)
        craft._craft_detector.cache_clear()
        self.addCleanup(craft._craft_detector.cache_clear)

    def test_shared_original_is_detected_once_across_jobs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = _stage_request(root, _write_sample_image(root / "a.png"))
            second = _stage_request(root, _write_sample_image(root / "b.png"))
            second.pipeline_id = "other"
            second.stage_run_id = "other:text_detection:1"
            with patch.object(craft, "_detect_with_craft", side_effect=_fake_detect_text) as detect:
                with ThreadPoolExecutor(2) as pool:
                    results = list(pool.map(run_craft_text_detection, (first, second)))
                self.assertEqual(detect.call_count, 1)
                self.assertEqual(sorted(r.stage_report.metrics["detection_cache_hit"] for r in results), [False, True])
                self.assertNotEqual(*(next(iter(r.artifacts.values())).uri for r in results))
                second.stage_config["text_threshold"] = 0.8
                run_craft_text_detection(second)
                Image.new("RGB", (32, 24), "black").save(root / "b.png")
                run_craft_text_detection(second)
                second.runtime_context.requested_by = "other"
                run_craft_text_detection(second)
                self.assertEqual(detect.call_count, 4)

    def test_detection_and_cleanup_share_weights(self):
        self.package.Craft.return_value.detect_text = _empty_detection
        with tempfile.TemporaryDirectory() as tmp:
            page = _write_sample_image(Path(tmp) / "page.png")
            response = run_craft_text_detection(_stage_request(Path(tmp), page))
            self.assertEqual(response.status, StageStatus.SUCCEEDED)
            self.assertEqual(craft.detect_text_polygons(Image.new("RGB", (32, 24))), [])
        self.package.Craft.assert_called_once_with(output_dir=None, cuda=False)

    def test_device_specific_weights_and_request_specific_inputs(self):
        self.package.Craft.return_value.detect_text = _empty_detection
        craft._detect_with_craft("a", {})
        craft._detect_with_craft("b", {"cuda": True})
        result = craft._detect_with_craft("c", {"text_threshold": 0.8})
        self.assertEqual((result["image"], result["threshold"]), ("c", 0.8))
        self.assertEqual([c.kwargs["cuda"] for c in self.package.Craft.call_args_list], [False, True])

    def test_failed_load_can_be_retried(self):
        detector = Mock(detect_text=_empty_detection)
        self.package.Craft.side_effect = [RuntimeError("weights unavailable"), detector]
        with self.assertRaisesRegex(RuntimeError, "weights unavailable"):
            craft._detect_with_craft("a", {})
        craft._detect_with_craft("b", {})
        craft._detect_with_craft("c", {})
        self.assertEqual(self.package.Craft.call_count, 2)

    def test_concurrent_calls_do_not_overlap_on_shared_detector(self):
        start = Barrier(2)
        busy = Lock()

        def detect(image):
            self.assertTrue(busy.acquire(blocking=False))
            try:
                time.sleep(0.03)
                return {"image": image}
            finally:
                busy.release()

        def run(page):
            start.wait(timeout=5)
            return craft._detect_with_craft(page, {})["image"]

        self.package.Craft.return_value.detect_text = detect
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(run, ["a", "b"])), ["a", "b"])
        self.package.Craft.assert_called_once()


def _empty_detection(image, text_threshold=0.7):
    return {"boxes": [], "image": image, "threshold": text_threshold}


class CraftTextDetectionTests(unittest.TestCase):
    def test_run_craft_text_detection_writes_text_regions_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            image_path = _write_sample_image(Path(tmpdir) / "page.png")
            request = _stage_request(Path(tmpdir), image_path)

            response = run_craft_text_detection(
                request,
                detect_text_fn=_fake_detect_text,
            )

            self.assertEqual(StageStatus.SUCCEEDED, response.status)
            self.assertEqual("craft", response.stage_report.metrics["detector"])
            self.assertEqual(2, response.stage_report.metrics["region_count"])
            self.assertEqual(1, len(response.artifacts))
            artifact = next(iter(response.artifacts.values()))
            self.assertEqual("text_regions", artifact.kind)
            artifact_path = Path(artifact.uri.removeprefix("file://"))
            self.assertIn(
                "/transactions/pipe_craft_test/text_detection/pipe_craft_test_text_detection_1/",
                artifact_path.as_posix(),
            )
            payload = json.loads(artifact_path.read_text(encoding="utf-8"))
            self.assertEqual("craft", payload["detector"])
            self.assertEqual(2, len(payload["regions"]))
            self.assertEqual(
                "artifact://sample/input_bitmap",
                payload["source_artifact_ref"],
            )
            self.assertEqual(
                {"engine": "craft", "artifact_ref": artifact.artifact_ref, "region_count": 2},
                response.patches[0].payload["value"],
            )

    def test_run_craft_text_detection_can_emit_text_blocks_patch(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            image_path = _write_sample_image(Path(tmpdir) / "page.png")
            request = _stage_request(Path(tmpdir), image_path, emit_text_blocks=True)

            response = run_craft_text_detection(
                request,
                detect_text_fn=_fake_detect_text,
            )

            self.assertEqual(
                ["replace_text_blocks", "set_stage_meta"],
                [patch.op.value for patch in response.patches],
            )
            blocks = response.patches[0].payload["text_blocks"]
            self.assertEqual(2, len(blocks))
            self.assertEqual("block_0001", blocks[0]["block_id"])
            self.assertEqual("", blocks[0]["source_lang_text"])
            self.assertEqual("", blocks[0]["translated_text"])
            self.assertEqual(
                {"x": 1.0, "y": 1.0, "width": 9.0, "height": 5.0},
                blocks[0]["bbox"],
            )
            self.assertEqual(
                [
                    {"x": 1.0, "y": 1.0},
                    {"x": 10.0, "y": 1.0},
                    {"x": 10.0, "y": 6.0},
                    {"x": 1.0, "y": 6.0},
                ],
                blocks[0]["polygon"],
            )
            self.assertEqual(0, blocks[0]["reading_order"])
            self.assertEqual("region_0001", blocks[0]["source_region_ref"])
            self.assertEqual(
                {
                    "engine": "craft",
                    "artifact_ref": next(iter(response.artifacts)),
                    "region_count": 2,
                },
                response.patches[1].payload["value"],
            )

    def test_registry_runs_builtin_craft_stage(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            image_path = _write_sample_image(Path(tmpdir) / "page.png")
            registry = ModelRegistry()
            register_craft_text_detection_model(registry)
            stage = AdapterBackedStage(
                "text_detection",
                stage_kind=StageKind.TEXT_DETECTION,
                registry=registry,
                preferred_model_id=CRAFT_TEXT_DETECTION_MODEL_ID,
                config={
                    "input_artifact_ref": "artifact://sample/input_bitmap",
                },
            )

            with patch(
                "model_engine.builtin_models.craft_text_detection._detect_with_craft",
                side_effect=_fake_detect_text,
            ):
                response = stage.run(_stage_request(Path(tmpdir), image_path))

            self.assertEqual(StageStatus.SUCCEEDED, response.status)
            self.assertEqual(CRAFT_TEXT_DETECTION_MODEL_ID, response.stage_report.metrics["model_id"])
            self.assertEqual(
                "preferred_model_id=builtin.craft.text_detection",
                response.stage_report.metrics["selection_reason"],
            )
            artifact = next(iter(response.artifacts.values()))
            artifact_path = Path(artifact.uri.removeprefix("file://"))
            self.assertIn("/transactions/pipe_craft_test/text_detection/", artifact_path.as_posix())

    def test_registry_accepts_builtin_craft_stage_in_saas_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            image_path = _write_sample_image(Path(tmpdir) / "page.png")
            registry = ModelRegistry()
            register_craft_text_detection_model(registry)

            selection = registry.select_for_request(
                stage_kind=StageKind.TEXT_DETECTION,
                request=_stage_request(
                    Path(tmpdir),
                    image_path,
                    mode=ExecutionMode.SAAS,
                ),
                preferred_model_id=CRAFT_TEXT_DETECTION_MODEL_ID,
            )

            self.assertEqual(CRAFT_TEXT_DETECTION_MODEL_ID, selection.manifest.model_id)


def _stage_request(
    workspace_dir: Path,
    image_path: Path,
    *,
    mode: ExecutionMode = ExecutionMode.LOCAL,
    emit_text_blocks: bool = False,
) -> StageRequest:
    stage_config = {"input_artifact_ref": "artifact://sample/input_bitmap"}
    if emit_text_blocks:
        stage_config["emit_text_blocks"] = True
    return StageRequest(
        schema_version="v1",
        pipeline_id="pipe_craft_test",
        job_id="job_craft_test",
        stage_name="text_detection",
        stage_run_id="pipe_craft_test:text_detection:1",
        document=DocumentIR(id="doc_craft_test", name="craft-test", width=32, height=24),
        artifacts={
            "artifact://sample/input_bitmap": ArtifactDescriptor(
                artifact_ref="artifact://sample/input_bitmap",
                kind="bitmap",
                media_type="image/png",
                uri=image_path.resolve().as_uri(),
                width=32,
                height=24,
            )
        },
        stage_config=stage_config,
        runtime_context=StageRuntimeContext(
            mode=mode,
            workspace_uri=workspace_dir.resolve().as_uri(),
        ),
    )


def _write_sample_image(path: Path) -> Path:
    image = Image.new("RGB", (32, 24), color=(255, 255, 255))
    image.save(path)
    return path


def _fake_detect_text(image_path: str, config: dict[str, object]) -> dict[str, object]:
    _ = image_path
    _ = config
    return {
        "polys": [
            [[1, 1], [10, 1], [10, 6], [1, 6]],
            [[12, 10], [24, 10], [24, 18], [12, 18]],
        ],
        "scores": [0.98, 0.91],
    }


if __name__ == "__main__":
    unittest.main()
