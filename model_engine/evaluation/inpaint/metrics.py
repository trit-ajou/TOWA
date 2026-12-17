"""Metrics for the inpaint evaluation: preservation, text removal and seams.

Preservation alone rewards doing nothing (returning the original scores SSIM 1), so
every candidate is also scored on how much of the original lettering inside the mask
is still detected, and on the brightness jump across the mask edge.

SSIM follows Wang et al. (2004): 11x11 Gaussian window (sigma 1.5), K1=0.01, K2=0.03,
L=255, on BT.601 luma, averaged where the window stays inside the image. Only numpy
is used so the metrics run in the slim test image.
"""
from __future__ import annotations

import math
from typing import Mapping, Optional, Sequence

import numpy as np
from PIL import Image, ImageDraw

from model_engine.image_metrics import boundary_steps, luma

L = 255.0
C1 = (0.01 * L) ** 2
C2 = (0.03 * L) ** 2
SSIM_SIGMA = 1.5
SSIM_RADIUS = 5  # 11x11 window, scipy's truncate=3.5 at sigma 1.5
Polygon = Sequence[tuple[float, float]]


def ssim_map(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Per-pixel SSIM, cropped to where the window stays inside the image."""
    mx, my = _gaussian(x), _gaussian(y)
    vx = _gaussian(x * x) - mx * mx
    vy = _gaussian(y * y) - my * my
    cxy = _gaussian(x * y) - mx * my
    full = ((2 * mx * my + C1) * (2 * cxy + C2)) / ((mx * mx + my * my + C1) * (vx + vy + C2))
    return _crop(full)


def text_residual(mask: np.ndarray, polygons: Sequence[Polygon]) -> dict[str, object]:
    """How much detected text falls inside the mask: region count and share of the mask area."""
    height, width = mask.shape
    union = Image.new("L", (width, height), 0)
    region_count = 0
    for polygon in polygons:
        region = Image.new("L", (width, height), 0)
        ImageDraw.Draw(region).polygon([tuple(point) for point in polygon], fill=255)
        region_arr = np.asarray(region) > 0
        if not (region_arr & mask).any():
            continue
        region_count += 1
        union.paste(255, mask=region)
    covered = int((np.asarray(union) > 0)[mask].sum())
    mask_pixels = int(mask.sum())
    return {
        "region_count": region_count,
        "pixel_count": covered,
        "area_ratio": _round(covered / mask_pixels) if mask_pixels else None,
    }


def compare_candidates(
    *,
    original: Image.Image,
    candidates: Mapping[str, Image.Image],
    mask: Image.Image,
    changed_threshold: float,
    text_polygons: Optional[Mapping[str, Sequence[Polygon]]] = None,
) -> dict[str, object]:
    """Score each candidate page against the original, inside/outside the mask.

    text_polygons maps "original" and candidate names to text detected on that image.
    """
    original_rgb = _rgb(original)
    mask_arr = np.asarray(_fit(mask, original.size).convert("L")) > 0
    original_luma = luma(original_rgb)
    metrics: dict[str, object] = {
        "mask_pixel_count": int(mask_arr.sum()),
        "mask_coverage_ratio": _round(float(mask_arr.mean())),
        "original": {"seam_mean_step": _seam(mask_arr, original_luma)},
        "candidates": {},
    }
    original_text = None
    if text_polygons is not None and "original" in text_polygons:
        original_text = text_residual(mask_arr, text_polygons["original"])
        metrics["original"]["text"] = original_text

    for name, image in candidates.items():
        rgb = _rgb(_fit(image, original.size))
        smap = ssim_map(original_luma, luma(rgb))
        cropped_mask = _crop(mask_arr)
        entry: dict[str, object] = {
            "full": _region(original_rgb, rgb, None, changed_threshold, smap, None),
            "inside_mask": _region(original_rgb, rgb, mask_arr, changed_threshold, smap, cropped_mask),
            "outside_mask": _region(original_rgb, rgb, ~mask_arr, changed_threshold, smap, ~cropped_mask),
            "seam_mean_step": _seam(mask_arr, luma(rgb)),
        }
        if text_polygons is not None and name in text_polygons:
            residual = text_residual(mask_arr, text_polygons[name])
            if original_text and original_text["pixel_count"]:
                residual["removal_rate"] = _round(
                    max(0.0, 1.0 - residual["pixel_count"] / original_text["pixel_count"])
                )
            entry["text"] = residual
        metrics["candidates"][name] = entry
    return metrics


def telea_only(original: Image.Image, mask: Image.Image, radius: float = 3.0) -> Image.Image:
    """Control: fill the mask from the original page with Telea, no provider involved."""
    import cv2  # Only the evaluation run needs OpenCV; the metrics above stay numpy-only.

    rgb = np.asarray(original.convert("RGB"))
    mask_arr = (np.asarray(_fit(mask, original.size).convert("L")) > 0).astype(np.uint8) * 255
    filled = cv2.inpaint(rgb, mask_arr, radius, cv2.INPAINT_TELEA)
    return Image.fromarray(filled, mode="RGB").convert("RGBA")


def _region(
    original: np.ndarray,
    candidate: np.ndarray,
    mask: Optional[np.ndarray],
    changed_threshold: float,
    smap: np.ndarray,
    ssim_mask: Optional[np.ndarray],
) -> dict[str, object]:
    if mask is None:
        source, target = original.reshape(-1, 3), candidate.reshape(-1, 3)
    elif not mask.any():
        return {"pixel_count": 0, "mse": None, "psnr_db": None, "changed_pixel_ratio": None, "ssim": None}
    else:
        source, target = original[mask], candidate[mask]
    diff = target - source
    mse = float(np.mean(diff * diff))
    changed = np.max(np.abs(diff), axis=1) > changed_threshold
    ssim_values = smap if ssim_mask is None else smap[ssim_mask]
    return {
        "pixel_count": int(source.shape[0]),
        "mse": _round(mse),
        "psnr_db": None if mse == 0 else _round(20.0 * math.log10(L / math.sqrt(mse))),
        "changed_pixel_ratio": _round(float(changed.mean())),
        "ssim": _round(float(ssim_values.mean())) if ssim_values.size else None,
    }


def _seam(mask: np.ndarray, luma_image: np.ndarray) -> Optional[float]:
    steps = boundary_steps(mask, luma_image)
    return _round(float(steps.mean())) if steps.size else None


def _gaussian(image: np.ndarray) -> np.ndarray:
    offsets = np.arange(-SSIM_RADIUS, SSIM_RADIUS + 1)
    kernel = np.exp(-(offsets**2) / (2 * SSIM_SIGMA**2))
    kernel /= kernel.sum()
    # "symmetric" padding equals scipy.ndimage's mode="reflect".
    padded = np.pad(image, SSIM_RADIUS, mode="symmetric")
    height, width = image.shape
    rows = sum(w * padded[:, SSIM_RADIUS + o : SSIM_RADIUS + o + width] for o, w in zip(offsets, kernel))
    return sum(w * rows[SSIM_RADIUS + o : SSIM_RADIUS + o + height, :] for o, w in zip(offsets, kernel))


def _crop(array: np.ndarray) -> np.ndarray:
    return array[SSIM_RADIUS:-SSIM_RADIUS, SSIM_RADIUS:-SSIM_RADIUS]


def _rgb(image: Image.Image) -> np.ndarray:
    return np.asarray(image.convert("RGB"), dtype=np.float64)


def _fit(image: Image.Image, size: tuple[int, int]) -> Image.Image:
    return image if image.size == size else image.resize(size, Image.Resampling.LANCZOS)


def _round(value: float) -> float:
    return round(value, 6)
