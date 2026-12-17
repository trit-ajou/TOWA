from __future__ import annotations

import unittest

import numpy as np
from PIL import Image

from model_engine.evaluation.inpaint.report import PageEvaluation, summary_payload
from model_engine.evaluation.inpaint.metrics import (
    boundary_steps,
    compare_candidates,
    ssim_map,
    text_residual,
)


def _gray(value: int, size: tuple[int, int] = (24, 24)) -> Image.Image:
    return Image.new("RGBA", size, (value, value, value, 255))


def _square_mask(size: int = 24, box: tuple[int, int, int, int] = (8, 8, 16, 16)) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    mask.paste(255, box)
    return mask


class SsimTests(unittest.TestCase):
    def test_identical_images_score_one(self) -> None:
        rng = np.random.default_rng(0)
        image = rng.uniform(0, 255, (32, 32))
        self.assertAlmostEqual(1.0, float(ssim_map(image, image).mean()), places=6)

    def test_noise_lowers_the_score(self) -> None:
        rng = np.random.default_rng(0)
        image = rng.uniform(0, 255, (32, 32))
        noisy = image + rng.normal(0, 40, image.shape)
        self.assertLess(float(ssim_map(image, noisy).mean()), 0.9)


class CompareCandidatesTests(unittest.TestCase):
    def test_a_candidate_that_only_changes_the_mask_keeps_the_outside(self) -> None:
        original = _gray(100)
        mask = _square_mask()
        composite = original.copy()
        composite.paste((150, 150, 150, 255), (8, 8, 16, 16))

        metrics = compare_candidates(
            original=original,
            candidates={"full_page": _gray(120), "composite": composite},
            mask=mask,
            changed_threshold=8,
        )

        outside = metrics["candidates"]["composite"]["outside_mask"]
        self.assertEqual(0.0, outside["mse"])
        self.assertGreater(metrics["candidates"]["full_page"]["outside_mask"]["mse"], 0.0)
        self.assertEqual(64, metrics["mask_pixel_count"])
        self.assertIsNotNone(metrics["candidates"]["composite"]["full"]["ssim"])

    def test_empty_mask_reports_none_inside(self) -> None:
        metrics = compare_candidates(
            original=_gray(10, (12, 12)),
            candidates={"same": _gray(10, (12, 12))},
            mask=Image.new("L", (12, 12), 0),
            changed_threshold=8,
        )
        self.assertEqual(0, metrics["mask_pixel_count"])
        self.assertIsNone(metrics["candidates"]["same"]["inside_mask"]["mse"])
        self.assertIsNone(metrics["candidates"]["same"]["inside_mask"]["ssim"])

    def test_reports_text_removal_against_the_original(self) -> None:
        mask = _square_mask()
        glyph = [(8, 8), (15, 8), (15, 15), (8, 15)]
        half = [(8, 8), (11, 8), (11, 15), (8, 15)]
        metrics = compare_candidates(
            original=_gray(100),
            candidates={"kept": _gray(100), "half": _gray(100), "clean": _gray(100)},
            mask=mask,
            changed_threshold=8,
            text_polygons={"original": [glyph], "kept": [glyph], "half": [half], "clean": []},
        )
        self.assertEqual(0.0, metrics["candidates"]["kept"]["text"]["removal_rate"])
        self.assertAlmostEqual(0.5, metrics["candidates"]["half"]["text"]["removal_rate"], places=2)
        self.assertEqual(1.0, metrics["candidates"]["clean"]["text"]["removal_rate"])
        self.assertEqual(1, metrics["original"]["text"]["region_count"])


class BoundaryAndTextTests(unittest.TestCase):
    def test_boundary_steps_measure_the_jump_across_the_mask_edge(self) -> None:
        mask = np.asarray(_square_mask()) > 0
        luma = np.full(mask.shape, 100.0)
        luma[mask] = 130.0
        steps = boundary_steps(mask, luma)
        self.assertEqual(4 * 8, steps.size)
        self.assertTrue(np.all(steps == 30.0))

    def test_text_residual_ignores_text_outside_the_mask(self) -> None:
        mask = np.asarray(_square_mask()) > 0
        inside = [(9, 9), (15, 9), (15, 15), (9, 15)]
        outside = [(0, 0), (4, 0), (4, 4), (0, 4)]
        residual = text_residual(mask, [inside, outside])
        self.assertEqual(1, residual["region_count"])
        self.assertGreater(residual["area_ratio"], 0.5)


class SummaryTests(unittest.TestCase):
    def test_averages_headline_metrics_per_candidate(self) -> None:
        from pathlib import Path

        def page(ssim: float) -> PageEvaluation:
            path = Path("unused")
            metrics = {"mask_coverage_ratio": 0.1, "candidates": {"towa": {"full": {"ssim": ssim}}}}
            return PageEvaluation(path, "p", path, path, path, path, path, path, path, metrics, [])

        summary = summary_payload([page(0.9), page(0.8)], [])
        self.assertAlmostEqual(0.85, summary["candidates"]["towa"]["ssim_full"])
        self.assertIsNone(summary["candidates"]["telea_only"]["ssim_full"])
        self.assertEqual(2, summary["page_count"])


if __name__ == "__main__":
    unittest.main()
