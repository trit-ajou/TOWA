from importlib.util import find_spec
import unittest

import numpy as np
from PIL import Image

from model_engine.builtin_models.inpaint_registration import align_page


@unittest.skipUnless(find_spec("cv2"), "OpenCV is required for image registration")
class RegistrationTests(unittest.TestCase):
    def setUp(self):
        self.original = Image.fromarray(
            np.random.default_rng(42).integers(0, 256, (480, 480), dtype=np.uint8)
        ).convert("RGBA")
        self.mask = Image.new("L", self.original.size)
        self.mask.paste(255, (180, 180, 300, 300))

    def test_opposite_offsets_are_estimated_independently(self):
        for dx, dy in [(12, -7), (-8, 15)]:
            edited = self.original.copy()
            edited.paste("green", self.mask.getbbox())
            shifted = Image.new("RGBA", edited.size)
            shifted.paste(edited, (dx, dy))
            result, report = align_page(self.original, shifted, self.mask)
            self.assertEqual(report["registration"], "applied")
            self.assertEqual(result.crop(self.mask.getbbox()), edited.crop(self.mask.getbbox()))

    def test_already_aligned_is_not_resampled(self):
        edited = self.original.copy()
        edited.paste("white", self.mask.getbbox())
        self.assertIs(align_page(self.original, edited, self.mask)[0], edited)

    def test_blank_background_has_no_correspondences(self):
        blank = Image.new("RGB", self.mask.size, "white")
        self.assertEqual(align_page(blank, blank, self.mask)[1]["registration"], "insufficient_matches")

    def test_disagreeing_page_and_mask_neighborhood_rejects_transform(self):
        shifted = Image.new("RGBA", self.original.size)
        shifted.paste(self.original, (10, 0))
        box = (155, 155, 325, 325)
        shifted.paste(self.original.crop(box), box)
        result, report = align_page(self.original, shifted, self.mask)
        self.assertEqual(report["registration"], "no_improvement")
        self.assertIs(result, shifted)

    def test_rejects_sampling_outside_the_generated_image(self):
        shifted = Image.new("RGBA", self.original.size)
        shifted.paste(self.original, (12, 0))
        self.mask.paste(255, (470, 30, 480, 55))
        self.assertEqual(align_page(self.original, shifted, self.mask)[1]["registration"], "out_of_bounds")

    def test_rejects_new_seam_even_when_surroundings_align(self):
        mask = Image.new("L", self.mask.size)
        mask.paste(255, (210, 200, 218, 280))
        self.original.paste("white", (209, 199, 219, 281))
        shifted = Image.new("RGBA", self.original.size)
        shifted.paste(self.original, (16, 0))
        shifted.paste("white", mask.getbbox())
        shifted.paste("black", (226, 200, 234, 280))
        result, report = align_page(self.original, shifted, mask)
        self.assertEqual(report["registration"], "worse_boundary")
        self.assertIs(result, shifted)

    def test_handles_unequal_scaling(self):
        source = self.original.resize((120, 120), Image.Resampling.NEAREST).resize(self.original.size)
        mask = Image.new("L", source.size)
        mask.paste(255, (120, 120, 360, 360))
        edited = source.resize((490, 470)).crop((0, 0, 480, 480))
        result, report = align_page(source, edited, mask)
        self.assertEqual(report["registration"], "applied")
        self.assertEqual(result.size, source.size)
