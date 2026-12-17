from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from model_engine.builtin_models.inpaint import (
    INPAINT_DEFAULT_PROMPT,
    INPAINT_MODEL_ID,
    register_inpaint_model,
    run_inpaint,
)
from model_engine.contracts.artifacts import ArtifactDescriptor, ArtifactStatus
from model_engine.contracts.credentials import (
    BillingMode,
    CredentialBinding,
    CredentialSource,
    ResolvedCredential,
)
from model_engine.contracts.document_ir import DocumentIR
from model_engine.contracts.models import StageKind
from model_engine.contracts.stages import (
    ExecutionMode,
    StageRequest,
    StageRuntimeContext,
    StageStatus,
)
from model_engine.contracts.text_regions import TextRegion, TextRegionsPayload
from model_engine.models import ModelRegistry
from model_engine.providers import (
    CredentialKind,
    ImageEditRequest,
    ImageEditSupport,
    ProviderRegistry,
    ProviderSpec,
    UnknownProviderError,
)
from model_engine.stages import AdapterBackedStage, run_mask_or_erase_planning


def _png(image: Image.Image) -> bytes:
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _paint_green(request: ImageEditRequest, *, api_key: str | None) -> bytes:
    source = Image.open(BytesIO(request.image_png))
    return _png(Image.new("RGBA", source.size, color=(0, 255, 0, 255)))


def _paint_one_pixel(request: ImageEditRequest, *, api_key: str | None) -> bytes:
    edited = Image.open(BytesIO(request.image_png)).convert("RGBA")
    edited.putpixel((5, 5), (0, 255, 0, 255))
    return _png(edited)


def _return_smaller_page(request: ImageEditRequest, *, api_key: str | None) -> bytes:
    return _png(Image.new("RGBA", (8, 8), color=(10, 200, 20, 255)))


def _stall(request: ImageEditRequest, *, api_key: str | None) -> bytes:
    raise TimeoutError("provider stalled")


def _providers(edit, *, default_model: str | None = "fake-image-model") -> ProviderRegistry:
    from model_engine.contracts.stages import ExecutionMode as Mode

    return ProviderRegistry(
        [
            ProviderSpec(
                provider_id="fake",
                display_name="Fake",
                credential_kind=CredentialKind.API_KEY,
                modes=frozenset({Mode.LOCAL, Mode.SAAS}),
                image_edit=ImageEditSupport(edit=edit, default_model=default_model),
            )
        ]
    )


def _no_text(page: Image.Image) -> list[list[tuple[float, float]]]:
    return []


def _role(response, role: str) -> ArtifactDescriptor:
    return next(d for d in response.artifacts.values() if d.metadata.get("role") == role)


def _open(descriptor: ArtifactDescriptor) -> Image.Image:
    return Image.open(Path(descriptor.uri.removeprefix("file://"))).convert("RGBA")


class MaskPlanningTests(unittest.TestCase):
    def test_mask_or_erase_planning_creates_tasks_and_masks(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            response = run_mask_or_erase_planning(_planning_request(Path(tmpdir)))

            self.assertEqual(StageStatus.SUCCEEDED, response.status)
            task_artifacts = [d for d in response.artifacts.values() if d.kind == "inpaint_tasks"]
            mask_artifacts = [d for d in response.artifacts.values() if d.kind == "erase_mask"]
            self.assertEqual(1, len(task_artifacts))
            self.assertEqual(1, len(mask_artifacts))
            task_path = Path(task_artifacts[0].uri.removeprefix("file://"))
            payload = json.loads(task_path.read_text(encoding="utf-8"))
            self.assertEqual("layer_inpainting", payload["target_layer_id"])
            self.assertEqual(1, len(payload["tasks"]))
            self.assertIn(
                "/transactions/pipe_inpaint/mask_or_erase_planning/pipe_inpaint_mask_or_erase_planning_1/",
                task_path.as_posix(),
            )


class InpaintStageTests(unittest.TestCase):
    def test_composites_only_the_task_region(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            planning = run_mask_or_erase_planning(_planning_request(Path(tmpdir)))

            response = run_inpaint(_inpaint_request(Path(tmpdir), planning.artifacts), providers=_providers(_paint_green), detect_text=_no_text)

            self.assertEqual(StageStatus.SUCCEEDED, response.status)
            self.assertEqual(2, len(response.artifacts))
            layer = _role(response, "inpainting_layer_bitmap")
            output_image = _open(layer)
            self.assertEqual((0, 255, 0, 255), output_image.getpixel((5, 5)))
            self.assertEqual((0, 0, 0, 0), output_image.getpixel((0, 0)))
            self.assertEqual("add_layer", response.patches[0].op.value)
            self.assertEqual("full_page_single_call", response.stage_report.metrics["provider_call_mode"])
            self.assertEqual((0, 255, 0, 255), _open(_role(response, "provider_output_bitmap")).getpixel((0, 0)))
            self.assertIn("/transactions/pipe_inpaint/inpaint/pipe_inpaint_inpaint_1/", layer.uri)

    def test_calls_the_configured_provider_with_the_shared_prompt(self) -> None:
        captured: dict[str, object] = {}

        def _capture(request: ImageEditRequest, *, api_key: str | None) -> bytes:
            captured.update(prompt=request.prompt, model=request.model, api_key=api_key, mask=request.mask_png)
            return _paint_green(request, api_key=api_key)

        with tempfile.TemporaryDirectory() as tmpdir:
            planning = run_mask_or_erase_planning(_planning_request(Path(tmpdir)))
            response = run_inpaint(_inpaint_request(Path(tmpdir), planning.artifacts), providers=_providers(_capture), detect_text=_no_text)

        self.assertEqual(StageStatus.SUCCEEDED, response.status)
        self.assertIn(INPAINT_DEFAULT_PROMPT, captured["prompt"])
        self.assertIn("exactly 10x10 pixels", captured["prompt"])
        self.assertIn("Do not crop, pad, rotate, stretch, zoom", captured["prompt"])
        self.assertEqual("fake-image-model", captured["model"])
        self.assertEqual("test-key", captured["api_key"])
        self.assertIsNone(captured["mask"])
        metrics = response.stage_report.metrics
        self.assertEqual("fake", metrics["provider"])
        self.assertEqual("fake-image-model", metrics["model_name"])
        self.assertEqual("10x10", metrics["prompt_output_size"])
        self.assertEqual("no", metrics["provider_mask_guide"])
        self.assertEqual("fake", response.patches[1].payload["value"]["engine"])

    def test_stage_config_model_name_overrides_the_provider_default(self) -> None:
        captured: dict[str, object] = {}

        def _capture(request: ImageEditRequest, *, api_key: str | None) -> bytes:
            captured["model"] = request.model
            return _paint_green(request, api_key=api_key)

        with tempfile.TemporaryDirectory() as tmpdir:
            planning = run_mask_or_erase_planning(_planning_request(Path(tmpdir)))
            run_inpaint(
                _inpaint_request(Path(tmpdir), planning.artifacts, stage_config={"model_name": "pinned"}),
                providers=_providers(_capture),
            )
        self.assertEqual("pinned", captured["model"])

    def test_unknown_provider_fails_before_any_call(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            planning = run_mask_or_erase_planning(_planning_request(Path(tmpdir)))
            with self.assertRaises(UnknownProviderError):
                run_inpaint(
                    _inpaint_request(Path(tmpdir), planning.artifacts, provider="nope"),
                    providers=_providers(_paint_green),
                )

    def test_registry_runs_the_single_builtin_inpaint_model(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            planning = run_mask_or_erase_planning(_planning_request(Path(tmpdir)))
            registry = ModelRegistry()
            register_inpaint_model(registry)
            stage = AdapterBackedStage(
                "inpaint",
                stage_kind=StageKind.INPAINT,
                registry=registry,
                preferred_model_id=INPAINT_MODEL_ID,
                config={"provider": "fake"},
            )
            with patch("model_engine.builtin_models.inpaint.BUILTIN_PROVIDERS", _providers(_paint_green)), patch(
                "model_engine.builtin_models.inpaint._detect_text_with_craft", _no_text
            ):
                response = stage.run(_inpaint_request(Path(tmpdir), planning.artifacts))

        self.assertEqual(StageStatus.SUCCEEDED, response.status)
        self.assertEqual(INPAINT_MODEL_ID, response.stage_report.metrics["model_id"])

    def test_bitmap_only_inpaint_writes_diff_overlay_for_ui_layer(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            workspace_dir = Path(tmpdir)
            _write_base_image(workspace_dir / "page.png")

            response = run_inpaint(_inpaint_request(workspace_dir, {}), providers=_providers(_paint_one_pixel), detect_text=_no_text)

            self.assertEqual(StageStatus.SUCCEEDED, response.status)
            self.assertEqual("pixel_diff", response.stage_report.metrics["composite_mask_mode"])
            self.assertEqual(1, response.stage_report.metrics["diff_changed_pixel_count"])
            self.assertEqual("0", str(response.stage_report.metrics["task_count"]))
            output_image = _open(_role(response, "inpainting_layer_bitmap"))
            provider_image = _open(_role(response, "provider_output_bitmap"))
            self.assertEqual((0, 0, 0, 0), output_image.getpixel((0, 0)))
            self.assertEqual((0, 255, 0, 255), output_image.getpixel((5, 5)))
            self.assertEqual((0, 0, 255, 255), provider_image.getpixel((0, 0)))
            self.assertEqual((0, 255, 0, 255), provider_image.getpixel((5, 5)))

    def test_resizes_provider_output_to_base_size(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            planning = run_mask_or_erase_planning(_planning_request(Path(tmpdir)))

            response = run_inpaint(
                _inpaint_request(Path(tmpdir), planning.artifacts), providers=_providers(_return_smaller_page), detect_text=_no_text
            )

            self.assertEqual(StageStatus.SUCCEEDED, response.status)
            self.assertEqual("yes", response.stage_report.metrics["provider_output_resized"])
            self.assertTrue(response.stage_report.warnings)
            output_image = _open(_role(response, "inpainting_layer_bitmap"))
            self.assertEqual((10, 200, 20, 255), output_image.getpixel((5, 5)))
            self.assertEqual((10, 10), output_image.size)

    def test_retains_failure_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            planning = run_mask_or_erase_planning(_planning_request(Path(tmpdir)))

            response = run_inpaint(_inpaint_request(Path(tmpdir), planning.artifacts), providers=_providers(_stall), detect_text=_no_text)

            self.assertEqual(StageStatus.FAILED, response.status)
            self.assertEqual("provider_timeout", response.stage_report.error_code)
            self.assertEqual("yes", response.stage_report.metrics["snapshot_retained"])
            self.assertEqual(2, len(response.artifacts))
            partial_bitmap = _role(response, "partial_inpainting_snapshot")
            self.assertEqual(ArtifactStatus.FAILED, partial_bitmap.status)
            self.assertEqual((0, 0, 0, 0), _open(partial_bitmap).getpixel((0, 0)))
            snapshot = _role(response, "failure_snapshot")
            payload = json.loads(Path(snapshot.uri.removeprefix("file://")).read_text(encoding="utf-8"))
            self.assertEqual("provider_timeout", payload["error_code"])
            self.assertEqual(partial_bitmap.artifact_ref, payload["partial_bitmap_ref"])


GREEN = (0, 255, 0, 255)
BLACK = (0, 0, 0, 255)
# A 20x20 text box at (10, 10) on a 40x40 page; the provider repaints the page green but
# leaves a 4x4 black "glyph" at (18, 18) inside the box.
RESIDUAL_GLYPH = (18, 18, 22, 22)


def _green_page_with_leftover_glyph(request: ImageEditRequest, *, api_key: str | None) -> bytes:
    page = Image.new("RGBA", Image.open(BytesIO(request.image_png)).size, color=GREEN)
    left, top, right, bottom = RESIDUAL_GLYPH
    page.paste(Image.new("RGBA", (right - left, bottom - top), color=BLACK), (left, top))
    return _png(page)


def _detects(*polygons: list[tuple[float, float]]):
    seen: list[tuple[int, int]] = []

    def detect(page: Image.Image) -> list[list[tuple[float, float]]]:
        seen.append(page.size)
        return list(polygons)

    detect.seen = seen  # type: ignore[attr-defined]
    return detect


def _box(left: int, top: int, right: int, bottom: int) -> list[tuple[float, float]]:
    return [(left, top), (right, top), (right, bottom), (left, bottom)]


def _opencv_available() -> bool:
    try:
        import cv2  # noqa: F401
    except Exception:
        return False
    return True


@unittest.skipUnless(_opencv_available(), "OpenCV is needed for the residual Telea cleanup")
class ResidualTextCleanupTests(unittest.TestCase):
    def test_registration_precedes_redetection_but_preserves_provider_artifact(self):
        import numpy as np

        def edit(request, *, api_key):
            source = Image.open(BytesIO(request.image_png)).convert("RGBA")
            source.putpixel((240, 240), GREEN)
            output = Image.new("RGBA", source.size)
            output.paste(source, (12, -7))
            return _png(output)

        seen = []
        def detect(image):
            seen.append(image.getpixel((240, 240)))
            return []

        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir)
            planning = run_mask_or_erase_planning(_planning_request(path, size=480, text_box=(180, 180, 120, 120)))
            Image.fromarray(np.random.default_rng(9).integers(0, 256, (480, 480), dtype=np.uint8)).save(path / "page.png")
            response = run_inpaint(_inpaint_request(path, planning.artifacts, size=480),
                                   providers=_providers(edit), detect_text=detect)
            self.assertEqual(response.stage_report.metrics["registration"], "applied")
            self.assertEqual(seen, [GREEN])
            self.assertEqual(_open(_role(response, "provider_output_bitmap")).getpixel((252, 233)), GREEN)
            layer = _open(_role(response, "inpainting_layer_bitmap"))
            self.assertEqual(layer.getpixel((240, 240)), GREEN)
            self.assertEqual(layer.getpixel((20, 20))[3], 0)

    def _run(self, detect) -> object:
        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)
            planning = run_mask_or_erase_planning(_planning_request(workspace, size=40, text_box=(10, 10, 20, 20)))
            response = run_inpaint(
                _inpaint_request(workspace, planning.artifacts, size=40, stage_config={"output_mask_dilate_radius": 2}),
                providers=_providers(_green_page_with_leftover_glyph),
                detect_text=detect,
            )
            self.assertEqual(StageStatus.SUCCEEDED, response.status)
            return response, _open(_role(response, "inpainting_layer_bitmap"))

    def test_keeps_the_provider_pixels_where_no_text_remains(self) -> None:
        detect = _detects()
        response, layer = self._run(detect)
        self.assertEqual([(40, 40)], detect.seen)
        self.assertEqual(GREEN, layer.getpixel((12, 12)))
        # Nothing was detected, so even the leftover glyph is the provider's pixel.
        self.assertEqual(BLACK, layer.getpixel((20, 20)))
        self.assertEqual("no_residual_text", response.stage_report.metrics["local_text_cleanup"])
        self.assertEqual(0, response.stage_report.metrics["residual_region_count"])

    def test_repaints_only_where_text_remains(self) -> None:
        response, layer = self._run(_detects(_box(*RESIDUAL_GLYPH)))
        self.assertEqual(GREEN, layer.getpixel((12, 12)))
        self.assertEqual(GREEN, layer.getpixel((27, 27)))
        red, green, blue, alpha = layer.getpixel((20, 20))
        self.assertGreater(green, 200, "the leftover glyph should be filled from its green surroundings")
        self.assertEqual(255, alpha)
        metrics = response.stage_report.metrics
        self.assertEqual("residual_only", metrics["local_text_cleanup"])
        self.assertEqual(1, metrics["residual_region_count"])
        self.assertGreater(metrics["residual_mask_pixel_count"], 0)

    def test_ignores_text_detected_outside_the_layer_mask(self) -> None:
        response, layer = self._run(_detects(_box(1, 1, 5, 5)))
        self.assertEqual(BLACK, layer.getpixel((20, 20)))
        self.assertEqual((0, 0, 0, 0), layer.getpixel((2, 2)))
        self.assertEqual("no_residual_text", response.stage_report.metrics["local_text_cleanup"])


def _planning_request(workspace_dir: Path, *, size: int = 10, text_box: tuple[int, int, int, int] = (4, 4, 2, 2)) -> StageRequest:
    image_path = workspace_dir / "page.png"
    _write_base_image(image_path, size=size)
    text_regions_path = workspace_dir / "text_regions.json"
    text_regions_path.write_text(
        json.dumps(
            TextRegionsPayload(
                schema_version="v1",
                detector="craft",
                source_artifact_ref="artifact://sample/input_bitmap",
                image_width=size,
                image_height=size,
                regions=[
                    TextRegion(
                        region_id="region_0001",
                        polygon=[],
                        bbox=dict(zip(("x", "y", "width", "height"), text_box)),
                        confidence=0.99,
                    )
                ],
                metadata={},
            ).to_dict(),
            ensure_ascii=True,
            indent=2,
        ),
        encoding="utf-8",
    )
    return StageRequest(
        schema_version="v1",
        pipeline_id="pipe_inpaint",
        job_id="job_inpaint",
        stage_name="mask_or_erase_planning",
        stage_run_id="pipe_inpaint:mask_or_erase_planning:1",
        document=DocumentIR(id="doc_inpaint", name="inpaint", width=size, height=size),
        artifacts={
            "artifact://sample/input_bitmap": ArtifactDescriptor(
                artifact_ref="artifact://sample/input_bitmap",
                kind="bitmap",
                media_type="image/png",
                uri=image_path.resolve().as_uri(),
                width=size,
                height=size,
            ),
            "artifact://sample/text_regions": ArtifactDescriptor(
                artifact_ref="artifact://sample/text_regions",
                kind="text_regions",
                media_type="application/json",
                uri=text_regions_path.resolve().as_uri(),
            ),
        },
        stage_config={
            "input_artifact_ref": "artifact://sample/input_bitmap",
            "text_regions_artifact_ref": "artifact://sample/text_regions",
            "padding": 0,
            "target_layer_id": "layer_inpainting",
        },
        runtime_context=StageRuntimeContext(
            mode=ExecutionMode.LOCAL,
            workspace_uri=workspace_dir.resolve().as_uri(),
        ),
    )


def _inpaint_request(
    workspace_dir: Path,
    planning_artifacts: dict[str, ArtifactDescriptor],
    *,
    provider: str = "fake",
    stage_config: dict[str, object] | None = None,
    size: int = 10,
) -> StageRequest:
    artifacts = dict(planning_artifacts)
    image_path = workspace_dir / "page.png"
    artifacts["artifact://sample/input_bitmap"] = ArtifactDescriptor(
        artifact_ref="artifact://sample/input_bitmap",
        kind="bitmap",
        media_type="image/png",
        uri=image_path.resolve().as_uri(),
        width=size,
        height=size,
    )
    binding = CredentialBinding(
        provider=provider,
        credential_source=CredentialSource.USER_PERSONAL_SESSION,
        credential_id=f"session/{provider}/active",
        credential_version="session",
        billing_mode=BillingMode.USER_DIRECT,
    )
    return StageRequest(
        schema_version="v1",
        pipeline_id="pipe_inpaint",
        job_id="job_inpaint",
        stage_name="inpaint",
        stage_run_id="pipe_inpaint:inpaint:1",
        stage_config={"provider": provider, **(stage_config or {})},
        document=DocumentIR(id="doc_inpaint", name="inpaint", width=size, height=size),
        artifacts=artifacts,
        credential_bindings={"primary_provider": binding},
        resolved_credentials={
            "primary_provider": ResolvedCredential(binding=binding, secrets={"api_key": "test-key"})
        },
        runtime_context=StageRuntimeContext(
            mode=ExecutionMode.LOCAL,
            workspace_uri=workspace_dir.resolve().as_uri(),
        ),
    )


def _write_base_image(path: Path, *, size: int = 10) -> None:
    Image.new("RGBA", (size, size), color=(0, 0, 255, 255)).save(path)


if __name__ == "__main__":
    unittest.main()
