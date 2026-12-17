from __future__ import annotations

from collections import OrderedDict
from dataclasses import asdict, replace
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
import inspect
import json
from pathlib import Path
from threading import Lock
from typing import Any, Callable, Optional

import numpy as np
from PIL import Image

from ..adapters.callable import CallableModelAdapter
from ..contracts.artifacts import ArtifactDescriptor, path_from_file_uri
from ..contracts.document_ir import Point, TextBlock
from ..contracts.models import ResourceProfile, StageKind, StageManifest
from ..contracts.patches import PatchOperation
from ..contracts.stages import (
    ExecutionMode,
    StageReport,
    StageRequest,
    StageResponse,
    StageStatus,
)
from ..contracts.text_regions import TextRegion, TextRegionsPayload
from ..models.registry import ModelRegistry
from ..storage import stage_run_slug, stage_transaction_dir


CRAFT_TEXT_DETECTION_MODEL_ID = "builtin.craft.text_detection"
_TEXT_REGIONS_MEDIA_TYPE = "application/json"
_DEFAULT_TEXT_THRESHOLD = 0.7
_DEFAULT_LINK_THRESHOLD = 0.4
_DEFAULT_LOW_TEXT = 0.4
_CRAFT_LOCK = Lock()
_REGION_LOCK = Lock()
_REGION_CACHE: OrderedDict[tuple, list[TextRegion]] = OrderedDict()
_MAX_CACHED_PAGES = 16


def build_craft_text_detection_manifest() -> StageManifest:
    return StageManifest(
        model_id=CRAFT_TEXT_DETECTION_MODEL_ID,
        adapter_id="adapter.builtin.craft.text_detection",
        stage_kind=StageKind.TEXT_DETECTION,
        required_artifact_kinds=["bitmap"],
        produced_artifact_kinds=["text_regions"],
        supported_modes=[ExecutionMode.LOCAL, ExecutionMode.SAAS],
        resource_profile=ResourceProfile(
            cpu_threads=2,
            memory_mb=2048,
            gpu_required=False,
            latency_tier="local_inference",
        ),
        custom_model=False,
        priority=50,
        display_name="CRAFT Text Detection",
        tags=["builtin", "craft", "text_detection"],
    )


def build_craft_text_detection_adapter() -> CallableModelAdapter:
    return CallableModelAdapter.from_import_path(
        build_craft_text_detection_manifest(),
        import_path="model_engine.builtin_models.craft_text_detection:craft_text_detection_handler",
    )


def register_craft_text_detection_model(registry: ModelRegistry) -> str:
    registry.register(build_craft_text_detection_adapter())
    return CRAFT_TEXT_DETECTION_MODEL_ID


def craft_text_detection_handler(request: StageRequest) -> StageResponse:
    return run_craft_text_detection(request)


def run_craft_text_detection(
    request: StageRequest,
    *,
    detect_text_fn: Optional[Callable[[str, dict[str, object]], dict[str, object]]] = None,
) -> StageResponse:
    started_at = datetime.now(timezone.utc)
    bitmap_artifact = _resolve_bitmap_artifact(request)
    image_path = path_from_file_uri(bitmap_artifact.uri)
    if image_path is None:
        raise RuntimeError(
            "CRAFT text detection currently supports only file:// bitmap artifacts"
        )

    image_width, image_height = _image_size(image_path)
    stage_config = dict(request.stage_config)
    if detect_text_fn is None and request.runtime_context is not None:
        regions, cache_hit = _original_regions(request, image_path, bitmap_artifact.artifact_ref)
    else:
        regions = _normalize_text_regions(
            (detect_text_fn or _detect_with_craft)(str(image_path), stage_config),
            source_artifact_ref=bitmap_artifact.artifact_ref,
        )
        cache_hit = False
    payload = TextRegionsPayload(
        schema_version=request.schema_version,
        detector="craft",
        source_artifact_ref=bitmap_artifact.artifact_ref,
        image_width=image_width,
        image_height=image_height,
        regions=regions,
        metadata={
            "text_threshold": float(stage_config.get("text_threshold", _DEFAULT_TEXT_THRESHOLD)),
            "link_threshold": float(stage_config.get("link_threshold", _DEFAULT_LINK_THRESHOLD)),
            "low_text": float(stage_config.get("low_text", _DEFAULT_LOW_TEXT)),
        },
    )
    artifact_descriptor = _write_text_regions_artifact(request, payload)
    finished_at = datetime.now(timezone.utc)
    report = StageReport(
        stage_name=request.stage_name,
        stage_run_id=request.stage_run_id,
        status=StageStatus.SUCCEEDED,
        input_refs=sorted(request.artifacts.keys()),
        output_refs=[artifact_descriptor.artifact_ref],
        warnings=[],
        metrics={
            "detector": "craft",
            "detection_cache_hit": cache_hit,
            "region_count": len(payload.regions),
            "input_artifact_ref": bitmap_artifact.artifact_ref,
        },
        provider=request.credential_bindings.get("primary_provider"),
        started_at=started_at,
        finished_at=finished_at,
    )
    patches: list[PatchOperation] = []
    if _should_emit_text_blocks(stage_config):
        blocks = _text_blocks_from_regions(payload.regions)
        patches.append(
            PatchOperation(
                op="replace_text_blocks",
                payload={"text_blocks": [asdict(block) for block in blocks]},
            )
        )

    patches.append(
        PatchOperation(
            op="set_stage_meta",
            payload={
                "key": "text_detection",
                "value": {
                    "engine": "craft",
                    "artifact_ref": artifact_descriptor.artifact_ref,
                    "region_count": len(payload.regions),
                },
            },
        )
    )

    return StageResponse(
        schema_version=request.schema_version,
        stage_name=request.stage_name,
        stage_run_id=request.stage_run_id,
        status=StageStatus.SUCCEEDED,
        patches=patches,
        artifacts={artifact_descriptor.artifact_ref: artifact_descriptor},
        stage_report=report,
    )


def _resolve_bitmap_artifact(request: StageRequest) -> ArtifactDescriptor:
    preferred_ref = request.stage_config.get("input_artifact_ref")
    if isinstance(preferred_ref, str):
        artifact = request.artifacts.get(preferred_ref)
        if artifact is None:
            raise KeyError(f"Configured input_artifact_ref not found: {preferred_ref}")
        if artifact.kind != "bitmap":
            raise ValueError(f"Configured input_artifact_ref is not a bitmap: {preferred_ref}")
        return artifact

    for artifact in request.artifacts.values():
        if artifact.kind == "bitmap":
            return artifact
    raise ValueError("CRAFT text detection requires at least one bitmap artifact")



def _image_size(image_path: Path) -> tuple[int, int]:
    with Image.open(image_path) as image:
        width, height = image.size
    return int(width), int(height)


def _original_regions(request: StageRequest, path: Path, source_ref: str) -> tuple[list[TextRegion], bool]:
    context = request.runtime_context
    assert context is not None
    # Uploads get fresh job paths. Share geometry only within the same caller and page.
    config = {k: v for k, v in request.stage_config.items() if k != "input_artifact_ref"}
    key = (
        context.mode, context.requested_by,
        str(context.metadata.get("client_workspace_uri", context.workspace_uri)),
        request.document.id, sha256(path.read_bytes()).digest(), json.dumps(config, sort_keys=True),
    )
    # Hold through inference so simultaneous detect and inpaint jobs cannot both miss.
    # The underlying CRAFT model already serializes inference.
    with _REGION_LOCK:
        hit = key in _REGION_CACHE
        if not hit:
            raw = _detect_with_craft(str(path), request.stage_config)
            _REGION_CACHE[key] = _normalize_text_regions(raw, source_artifact_ref="")
            if len(_REGION_CACHE) > _MAX_CACHED_PAGES:
                _REGION_CACHE.popitem(last=False)
        _REGION_CACHE.move_to_end(key)
        return [replace(region, source_artifact_ref=source_ref) for region in _REGION_CACHE[key]], hit


def detect_text_polygons(image: Image.Image) -> list[list[tuple[float, float]]]:
    """Text polygons on an in-memory page, with the same CRAFT settings as text_detection.

    The inpaint stage uses this to find lettering a provider left behind in its edit.
    """
    import tempfile

    with tempfile.TemporaryDirectory(prefix="towa-craft-") as scratch:
        page_path = Path(scratch) / "page.png"
        image.convert("RGB").save(page_path)
        regions = _normalize_text_regions(_detect_with_craft(str(page_path), {}), source_artifact_ref="")
    return [[(point.x, point.y) for point in region.polygon] for region in regions if region.polygon]


def _normalize_text_regions(
    raw_result: dict[str, object],
    *,
    source_artifact_ref: str,
) -> list[TextRegion]:
    polygons = raw_result.get("polys") or raw_result.get("boxes") or []
    boxes = raw_result.get("boxes") or polygons
    confidence_values = (
        raw_result.get("scores")
        or raw_result.get("score_text")
        or raw_result.get("confidences")
        or []
    )
    regions: list[TextRegion] = []
    for index, raw_polygon in enumerate(polygons):
        polygon = _normalize_polygon(raw_polygon)
        bbox = _bbox_from_polygon(polygon)
        confidence = _resolve_confidence(confidence_values, index)
        if not polygon and index < len(boxes):
            polygon = _normalize_polygon(boxes[index])
            bbox = _bbox_from_polygon(polygon)
        regions.append(
            TextRegion(
                region_id=f"region_{index + 1:04d}",
                polygon=polygon,
                bbox=bbox,
                confidence=confidence,
                reading_order=index,
                source_artifact_ref=source_artifact_ref,
                metadata={},
            )
        )
    return regions


def _should_emit_text_blocks(stage_config: dict[str, object]) -> bool:
    return stage_config.get("emit_text_blocks") is True


def _text_blocks_from_regions(regions: list[TextRegion]) -> list[TextBlock]:
    blocks: list[TextBlock] = []
    for index, region in enumerate(regions):
        blocks.append(
            TextBlock(
                block_id=f"block_{index + 1:04d}",
                source_lang_text="",
                translated_text="",
                polygon=list(region.polygon),
                bbox=dict(region.bbox),
                reading_order=region.reading_order if region.reading_order is not None else index,
                source_region_ref=region.region_id,
            )
        )
    return blocks


def _normalize_polygon(raw_polygon: object) -> list[Point]:
    if raw_polygon is None:
        return []

    points: list[Point] = []
    for raw_point in list(raw_polygon):
        x, y = _coerce_point(raw_point)
        points.append(Point(x=float(x), y=float(y)))
    return points


def _coerce_point(raw_point: object) -> tuple[float, float]:
    if isinstance(raw_point, dict):
        return float(raw_point["x"]), float(raw_point["y"])
    if hasattr(raw_point, "tolist"):
        raw_point = raw_point.tolist()
    values = list(raw_point)
    if len(values) != 2:
        raise ValueError("CRAFT polygon point must contain exactly two coordinates")
    return float(values[0]), float(values[1])


def _bbox_from_polygon(polygon: list[Point]) -> dict[str, float]:
    if not polygon:
        return {"x": 0.0, "y": 0.0, "width": 0.0, "height": 0.0}
    xs = [point.x for point in polygon]
    ys = [point.y for point in polygon]
    min_x = min(xs)
    min_y = min(ys)
    max_x = max(xs)
    max_y = max(ys)
    return {
        "x": float(min_x),
        "y": float(min_y),
        "width": float(max_x - min_x),
        "height": float(max_y - min_y),
    }


def _resolve_confidence(confidence_values: object, index: int) -> Optional[float]:
    if confidence_values is None:
        return None
    if hasattr(confidence_values, "tolist"):
        confidence_values = confidence_values.tolist()
    values = list(confidence_values)
    if index >= len(values):
        return None
    value = values[index]
    if value is None:
        return None
    return float(value)


def _write_text_regions_artifact(
    request: StageRequest,
    payload: TextRegionsPayload,
) -> ArtifactDescriptor:
    stage_dir = stage_transaction_dir(request)
    run_slug = stage_run_slug(request.stage_run_id)
    artifact_path = stage_dir / f"{run_slug}_text_regions.json"
    artifact_path.write_text(
        json.dumps(payload.to_dict(), ensure_ascii=True, indent=2),
        encoding="utf-8",
    )
    artifact_ref = (
        f"artifact://{request.pipeline_id}/{request.stage_name}/{run_slug}/text_regions"
    )
    return ArtifactDescriptor(
        artifact_ref=artifact_ref,
        kind="text_regions",
        media_type=_TEXT_REGIONS_MEDIA_TYPE,
        uri=artifact_path.resolve().as_uri(),
        width=payload.image_width,
        height=payload.image_height,
        byte_size=artifact_path.stat().st_size,
        producer_stage=request.stage_name,
        metadata={
            "detector": payload.detector,
            "region_count": len(payload.regions),
            "source_artifact_ref": payload.source_artifact_ref,
        },
    )


def _detect_with_craft(image_path: str, config: dict[str, object]) -> dict[str, object]:
    # Concurrent cache misses can load weights twice. Craft also shares model state during inference.
    with _CRAFT_LOCK:
        detector = _craft_detector(bool(config.get("cuda", False)))
        return detector.detect_text(**_craft_detect_kwargs(detector, image_path, config))


@lru_cache(maxsize=2)
def _craft_detector(cuda: bool) -> Any:
    try:
        from craft_text_detector import Craft
        from craft_text_detector import craft_utils as craft_utils_module
        from craft_text_detector import predict as predict_module
    except ImportError as exc:
        raise RuntimeError(
            "Failed to import craft_text_detector.Craft. "
            "The package may be missing, or one of its transitive dependencies may have failed to import. "
            f"Original import error: {exc!r}"
        ) from exc

    _patch_craft_adjust_result_coordinates(craft_utils_module)
    _patch_craft_predict_numpy(predict_module)
    return Craft(output_dir=None, cuda=cuda)


def _craft_detect_kwargs(
    detector: object,
    image_path: str,
    config: dict[str, object],
) -> dict[str, object]:
    signature = inspect.signature(detector.detect_text)
    supported = set(signature.parameters.keys())
    kwargs: dict[str, object] = {}

    if "image" in supported:
        kwargs["image"] = image_path
    elif "image_path" in supported:
        kwargs["image_path"] = image_path
    else:
        first_parameter = next(iter(signature.parameters.keys()), None)
        if first_parameter:
            kwargs[first_parameter] = image_path

    threshold_mappings = {
        "text_threshold": float(config.get("text_threshold", _DEFAULT_TEXT_THRESHOLD)),
        "text_thresh": float(config.get("text_threshold", _DEFAULT_TEXT_THRESHOLD)),
        "link_threshold": float(config.get("link_threshold", _DEFAULT_LINK_THRESHOLD)),
        "link_thresh": float(config.get("link_threshold", _DEFAULT_LINK_THRESHOLD)),
        "low_text": float(config.get("low_text", _DEFAULT_LOW_TEXT)),
        "low_text_score": float(config.get("low_text", _DEFAULT_LOW_TEXT)),
    }
    for key, value in threshold_mappings.items():
        if key in supported:
            kwargs[key] = value

    if "poly" in supported and "poly" not in kwargs:
        kwargs["poly"] = bool(config.get("poly", False))
    if "crop_type" in supported and "crop_type" not in kwargs:
        kwargs["crop_type"] = str(config.get("crop_type", "box"))

    return kwargs


def _patch_craft_adjust_result_coordinates(craft_utils_module: object) -> None:
    current = getattr(craft_utils_module, "adjustResultCoordinates", None)
    if current is None or getattr(current, "__name__", "") == "_safe_adjust_result_coordinates":
        return

    # Older craft-text-detector releases assume polygons can be stacked into a single ndarray.
    # Real outputs often contain ragged polygon lists or None entries, which crashes the package
    # before we can normalize the detections. Keep the return shape list-based so downstream code
    # still receives scaled polygons without forcing a homogeneous numpy array.
    def _safe_adjust_result_coordinates(
        polys: object,
        ratio_w: float,
        ratio_h: float,
        ratio_net: int = 2,
    ) -> list[object]:
        if not polys:
            return []

        scale = np.array([ratio_w * ratio_net, ratio_h * ratio_net], dtype=np.float32)
        adjusted: list[object] = []
        for poly in list(polys):
            if poly is None:
                adjusted.append(None)
                continue
            poly_array = np.asarray(poly, dtype=np.float32)
            if poly_array.size == 0:
                adjusted.append(poly_array)
                continue
            adjusted.append(poly_array * scale)
        return adjusted

    setattr(craft_utils_module, "adjustResultCoordinates", _safe_adjust_result_coordinates)


def _patch_craft_predict_numpy(predict_module: object) -> None:
    current = getattr(predict_module, "np", None)
    if current is None or getattr(current, "__class__", type(None)).__name__ == "_SafeNumpyProxy":
        return

    class _SafeNumpyProxy:
        def __init__(self, base_module: object) -> None:
            self._base_module = base_module

        def __getattr__(self, name: str) -> object:
            return getattr(self._base_module, name)

        def array(self, values: object, *args: object, **kwargs: object) -> object:
            try:
                return self._base_module.array(values, *args, **kwargs)
            except ValueError as exc:
                if "inhomogeneous shape" not in str(exc):
                    raise
                return self._base_module.array(values, dtype=object)

    setattr(predict_module, "np", _SafeNumpyProxy(np))
