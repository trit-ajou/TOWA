"""Pixel operations that turn a provider's full-page edit into the inpainting layer."""
from __future__ import annotations

from typing import Callable, Optional

from PIL import Image, ImageChops, ImageDraw, ImageFilter

from ..contracts.stages import StageRequest
from .inpaint_artifacts import file_path_from_uri

# Page image -> text polygons in page pixel coordinates.
TextDetector = Callable[[Image.Image], list[list[tuple[float, float]]]]


def build_composite_mask(
    request: StageRequest,
    tasks_payload: object,
    image_size: tuple[int, int],
) -> Image.Image:
    mask_mode = composite_mask_mode(request)
    composite_mask = Image.new("L", image_size, color=0)
    for task in getattr(tasks_payload, "tasks", []) or []:
        if mask_mode == "expanded_bbox":
            bbox = task.expanded_bbox
            bbox_mask = Image.new("L", (bbox["width"], bbox["height"]), color=255)
            composite_mask.paste(bbox_mask, (bbox["x"], bbox["y"]))
            continue
        if mask_mode != "mask_artifact":
            raise ValueError(f"Unsupported output_mask_mode: {mask_mode}")
        mask_artifact = request.artifacts[task.mask_artifact_ref]
        mask_path = file_path_from_uri(mask_artifact.uri)
        region_mask = Image.open(mask_path).convert("L")
        position = (task.expanded_bbox["x"], task.expanded_bbox["y"])
        composite_mask.paste(region_mask, position, region_mask)
    dilate_radius = output_mask_dilate_radius(request)
    if dilate_radius > 0:
        composite_mask = composite_mask.filter(ImageFilter.MaxFilter(dilate_radius * 2 + 1))
    return composite_mask


def output_mask_dilate_radius(request: StageRequest) -> int:
    return int(request.stage_config.get("output_mask_dilate_radius", 0))


def cleanup_residual_text(
    request: StageRequest,
    generated_page: Image.Image,
    composite_mask: Image.Image,
    detect_text: TextDetector,
) -> tuple[Image.Image, dict[str, str | int | float], Optional[str]]:
    """Repaint only the lettering the provider left inside the layer mask.

    The provider's own fill is kept everywhere else; Telea over the whole mask would
    replace it with an interpolation of the mask border.
    """
    if not bool(request.stage_config.get("local_text_cleanup", True)):
        return generated_page, {"local_text_cleanup": "disabled"}, None

    dilate_radius = int(request.stage_config.get("cleanup_text_mask_dilate_radius", 2))
    inpaint_radius = float(request.stage_config.get("cleanup_inpaint_radius", 3.0))
    residual_mask = Image.new("L", generated_page.size, color=0)
    region_count = 0
    for polygon in detect_text(generated_page):
        region = Image.new("L", generated_page.size, color=0)
        ImageDraw.Draw(region).polygon(polygon, fill=255)
        if dilate_radius > 0:
            region = region.filter(ImageFilter.MaxFilter(dilate_radius * 2 + 1))
        region = ImageChops.multiply(region, composite_mask)
        if region.getbbox() is None:
            continue  # Text outside the layer stays as the original page shows it.
        region_count += 1
        residual_mask = ImageChops.lighter(residual_mask, region)

    mask_pixel_count = generated_page.width * generated_page.height - residual_mask.histogram()[0]
    metrics: dict[str, str | int | float] = {
        "local_text_cleanup": "residual_only" if region_count else "no_residual_text",
        "residual_region_count": region_count,
        "residual_mask_pixel_count": mask_pixel_count,
        "cleanup_text_mask_dilate_radius": dilate_radius,
        "cleanup_inpaint_radius": inpaint_radius,
    }
    if region_count == 0:
        return generated_page, metrics, None

    try:
        import cv2  # type: ignore[import-not-found]
        import numpy as np
    except Exception as exc:  # pragma: no cover - exercised only in stripped runtime images
        metrics["local_text_cleanup"] = "unavailable"
        return generated_page, metrics, f"local_text_cleanup_unavailable: {type(exc).__name__}: {exc}"

    rgba = generated_page.convert("RGBA")
    cleaned_rgb = cv2.inpaint(
        np.array(rgba.convert("RGB")), np.array(residual_mask), inpaint_radius, cv2.INPAINT_TELEA
    )
    cleaned = Image.fromarray(cleaned_rgb, mode="RGB").convert("RGBA")
    cleaned.putalpha(rgba.getchannel("A"))
    return cleaned, metrics, None


def composite_mask_mode(request: StageRequest) -> str:
    return str(request.stage_config.get("output_mask_mode", "mask_artifact"))


def build_diff_overlay_image(
    request: StageRequest,
    base_image: Image.Image,
    generated_page: Image.Image,
) -> tuple[Image.Image, dict[str, str | int | float], Optional[str]]:
    threshold = int(request.stage_config.get("diff_threshold", 24))
    dilate_radius = int(request.stage_config.get("diff_dilate_radius", 1))
    large_region_ratio_threshold = float(
        request.stage_config.get("diff_large_region_ratio_threshold", 0.35)
    )

    diff = ImageChops.difference(base_image.convert("RGB"), generated_page.convert("RGB")).convert("L")
    mask = diff.point(lambda value: 255 if value > threshold else 0)
    total_pixels = base_image.width * base_image.height
    changed_pixel_count = total_pixels - mask.histogram()[0]
    changed_ratio = changed_pixel_count / total_pixels if total_pixels else 0.0
    diff_bbox = mask.getbbox()

    if dilate_radius > 0:
        kernel_size = dilate_radius * 2 + 1
        mask = mask.filter(ImageFilter.MaxFilter(kernel_size))

    overlay = Image.new("RGBA", base_image.size, color=(0, 0, 0, 0))
    overlay.paste(generated_page, (0, 0), mask)
    metrics: dict[str, str | int | float] = {
        "diff_threshold": threshold,
        "diff_dilate_radius": dilate_radius,
        "diff_changed_pixel_count": changed_pixel_count,
        "diff_changed_pixel_ratio": round(changed_ratio, 6),
        "diff_bbox": _format_bbox(diff_bbox),
    }
    warning = None
    if changed_ratio > large_region_ratio_threshold:
        warning = (
            "diff_overlay_large_changed_region: "
            f"ratio={changed_ratio:.6f} threshold={large_region_ratio_threshold:.6f}"
        )
    return overlay, metrics, warning


def _format_bbox(bbox: Optional[tuple[int, int, int, int]]) -> str:
    if bbox is None:
        return ""
    left, top, right, bottom = bbox
    return f"{left},{top},{right},{bottom}"


def normalize_generated_page_size(
    generated_page: Image.Image,
    expected_size: tuple[int, int],
) -> tuple[Image.Image, Optional[str]]:
    if generated_page.size == expected_size:
        return generated_page, None

    resampling = getattr(Image, "Resampling", Image)
    resized = generated_page.resize(expected_size, resampling.LANCZOS)
    warning = (
        "provider_output_resized: "
        f"expected={expected_size} actual={generated_page.size}"
    )
    return resized, warning
