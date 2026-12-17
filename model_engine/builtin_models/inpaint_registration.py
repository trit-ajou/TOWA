"""Estimate a page-specific affine map from unchanged artwork, before residual detection."""

from __future__ import annotations

import numpy as np
from PIL import Image

from ..image_metrics import boundary_steps, luma

# Search limits in working pixels, not a calibration for any one image model.
_RADIUS = 70
_SEARCH = 46
_MARGIN = _RADIUS + _SEARCH
_MIN_MATCHES = 6


def _matches(cv, source, edited, valid):
    height, width = source.shape
    for y in np.linspace(_MARGIN, height - _MARGIN, 9, dtype=int):
        for x in np.linspace(_MARGIN, width - _MARGIN, 7, dtype=int):
            region = np.s_[y - _RADIUS : y + _RADIUS, x - _RADIUS : x + _RADIUS]
            patch = source[region]
            weights = valid[region].astype(np.float32)
            area = weights.sum()
            if area < 500 or patch[weights > 0].std() < 14:
                continue
            window = edited[y - _MARGIN : y + _MARGIN, x - _MARGIN : x + _MARGIN]
            centered = weights * (patch - (patch * weights).sum() / area)

            # Masked normalized correlation keeps removed lettering out of the fit.
            def correlate(image, kernel):
                return cv.matchTemplate(image, kernel, cv.TM_CCORR)

            energy = correlate(window * window, weights) - correlate(window, weights) ** 2 / area
            scores = correlate(window, centered) / np.sqrt(np.maximum(energy, 1) * (centered**2).sum())
            j, i = np.unravel_index(scores.argmax(), scores.shape)
            dx, dy = i - _SEARCH, j - _SEARCH
            if scores[j, i] >= 0.56 and max(abs(dx), abs(dy)) < _SEARCH:
                yield x, y, x + dx, y + dy


def align_page(
    original: Image.Image, generated: Image.Image, mask: Image.Image
) -> tuple[Image.Image, dict[str, str | int | float]]:
    """Return the unchanged provider image unless the mask neighborhood supports the fit."""
    metrics: dict[str, str | int | float] = {}

    def skip(reason):
        return generated, {**metrics, "registration": reason}

    if not mask.getbbox():
        return skip("empty_mask")
    try:
        import cv2 as cv
    except ModuleNotFoundError as exc:
        if exc.name != "cv2":
            raise
        # Lightweight contract-test installations do not include the inference stack.
        return skip("unavailable")

    width, height = original.size
    scale = min(1.0, 1600 / max(width, height))
    size = round(width * scale), round(height * scale)
    if min(size) < 2 * _MARGIN + 10:
        return skip("small_page")

    # Reserve the exterior four pixels for an independent check at original resolution.
    inside = np.asarray(mask) > 0
    excluded = cv.dilate(inside.astype(np.uint8), np.ones((9, 9), np.uint8))
    ring = (excluded > 0) & ~inside
    if not ring.any():
        return skip("no_context")
    valid = cv.resize(excluded.astype(np.float32), size, interpolation=cv.INTER_AREA) == 0
    a, b = [np.asarray(im.convert("L").resize(size), dtype=np.float32) for im in (original, generated)]
    pairs = np.array(list(_matches(cv, a, b, valid)), dtype=np.float32)
    metrics["registration_matches"] = len(pairs)
    if len(pairs) < _MIN_MATCHES:
        return skip("insufficient_matches")
    fit, keep = cv.estimateAffine2D(pairs[:, :2].copy(), pairs[:, 2:].copy(), ransacReprojThreshold=5)
    if fit is None or not np.isfinite(fit).all():
        return skip("unstable_fit")
    support = pairs[keep.ravel() > 0, :2]
    metrics["registration_inliers"] = len(support)
    if len(support) < _MIN_MATCHES or np.any(np.ptp(support, axis=0) < np.array(size) / 4):
        return skip("limited_support")
    if np.max(np.abs(fit[:, :2] - np.eye(2))) >= 0.12:
        return skip("excessive_deformation")

    # Convert pixel centers back to full resolution. fit maps original -> provider.
    sx, sy = size[0] / width, size[1] / height
    shrink = np.array([[sx, 0, (sx - 1) / 2], [0, sy, (sy - 1) / 2], [0, 0, 1]])
    matrix = (np.linalg.inv(shrink) @ np.vstack([fit, [0, 0, 1]]) @ shrink)[:2]
    if np.allclose(matrix, np.eye(2, 3), atol=1e-6):
        return skip("identity")
    flags = cv.INTER_LINEAR | cv.WARP_INVERSE_MAP
    coverage = cv.warpAffine(np.full(inside.shape, 255, np.uint8), matrix, original.size, flags=flags)
    if np.any(coverage[excluded > 0] != 255):
        return skip("out_of_bounds")
    moved = Image.fromarray(
        cv.warpAffine(np.asarray(generated), matrix, original.size, flags=flags, borderMode=cv.BORDER_REPLICATE)
    )
    reference = np.asarray(original.convert("RGB"))[ring].astype(np.float32)

    def error(image):
        return float(np.abs(reference - np.asarray(image.convert("RGB"))[ring]).mean())

    before, after = error(generated), error(moved)
    metrics.update(registration_error_before=before, registration_error_after=after)
    if after >= before:
        return skip("no_improvement")

    # A page-wide fit can line up the surroundings but cut across a local ink line.
    # Preserve genuine high-contrast edges already present in the original.
    def boundary(image):
        gray = luma(np.asarray(image.convert("RGB"), dtype=np.float32))
        return float(boundary_steps(inside, gray).mean())

    def composite(image):
        return Image.composite(image.convert("RGB"), original.convert("RGB"), mask)

    current, proposed = boundary(composite(generated)), boundary(composite(moved))
    metrics.update(registration_seam_before=current, registration_seam_after=proposed)
    if proposed > max(current, boundary(original)):
        return skip("worse_boundary")
    return moved, {**metrics, "registration": "applied"}
