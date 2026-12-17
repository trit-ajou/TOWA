"""Pixel measurements shared by inpaint registration and offline evaluation."""

import numpy as np


def luma(rgb: np.ndarray) -> np.ndarray:
    return rgb[..., 0] * 0.299 + rgb[..., 1] * 0.587 + rgb[..., 2] * 0.114


def boundary_steps(mask: np.ndarray, luma_image: np.ndarray) -> np.ndarray:
    """Luma differences between each mask pixel and its 4-neighbours just outside the mask."""
    pairs = (
        ((slice(None), slice(None, -1)), (slice(None), slice(1, None))),
        ((slice(None), slice(1, None)), (slice(None), slice(None, -1))),
        ((slice(None, -1), slice(None)), (slice(1, None), slice(None))),
        ((slice(1, None), slice(None)), (slice(None, -1), slice(None))),
    )
    return np.concatenate(
        [np.abs(luma_image[a] - luma_image[b])[mask[a] & ~mask[b]] for a, b in pairs]
    )
