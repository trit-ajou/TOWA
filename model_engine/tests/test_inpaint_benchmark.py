import unittest

from PIL import Image

from model_engine.evaluation.inpaint.candidates import variants
from model_engine.evaluation.inpaint.dataset import compose
from model_engine.evaluation.inpaint.generate import fingerprint


class BenchmarkTests(unittest.TestCase):
    def test_truth_is_independent_of_ink(self):
        clean = Image.new("RGB", (64, 64), "white")
        alpha = Image.new("L", clean.size)
        alpha.paste(128, (24, 24, 40, 40))
        image, mask = compose(clean, alpha, 0)
        self.assertEqual(clean.getpixel((25, 25)), (255,) * 3)
        self.assertEqual(image.getpixel((25, 25)), (127,) * 3)
        self.assertEqual(mask.getbbox(), (24, 24, 40, 40))
        self.assertEqual(mask.getpixel((25, 25)), 255)

    def test_cache_binds_input_model_and_prompt(self):
        self.assertEqual(
            4,
            len(
                {
                    fingerprint(*args)
                    for args in [(b"a", "m", "p"), (b"b", "m", "p"), (b"a", "n", "p"), (b"a", "m", "q")]
                }
            ),
        )

    def test_shared_mask_and_selective_cleanup(self):
        original = Image.new("RGB", (64, 64), "white")
        generated = Image.new("RGB", original.size, "blue")
        generated.paste("red", (30, 30, 34, 34))
        mask = Image.new("L", original.size)
        mask.paste(255, (16, 16, 48, 48))
        aligned = generated.copy()
        aligned.putpixel((31, 31), (0, 255, 0))
        outputs = variants(original, generated, mask, aligned, [])
        self.assertEqual(outputs["selective"].getpixel((31, 31)), (0, 255, 0))
        self.assertEqual(outputs["composite"].getpixel((31, 31)), (255, 0, 0))
        self.assertEqual(len(outputs), 5)
        self.assertEqual(outputs["selective"].getpixel((32, 32)), (255, 0, 0))
        self.assertLess(outputs["legacy"].getpixel((32, 32))[0], 10)
        for name, image in outputs.items():
            if name != "raw":
                self.assertEqual(image.getpixel((0, 0)), (255,) * 3)

    def test_missed_text_counts_even_with_empty_detection(self):
        from model_engine.evaluation.inpaint.run import score

        clean = Image.new("RGB", (32, 32), "white")
        mask = Image.new("L", clean.size)
        mask.paste(255, (12, 12, 20, 20))
        dirty, _ = compose(clean, mask, 0)
        missed = score(clean, dirty, mask, mask, Image.new("L", clean.size))
        self.assertEqual(missed["mae"], 255)
        self.assertEqual(missed["iou"], 0)
        self.assertEqual(score(clean, clean, mask, mask, mask)["ssim"], 1)

    def test_summary_counts_ties_and_missing_residuals(self):
        from model_engine.evaluation.inpaint.visualize import summarize

        rows = [
            dict(
                page="synthetic-01",
                mode="oracle",
                category="plain",
                sample=i,
                method=name,
                mae=error,
                ssim=1,
                residual=None,
            )
            for i in range(2)
            for name, error in (("legacy", i), ("selective", 0))
        ]
        result = summarize(rows)["oracle/all"]
        self.assertEqual(result["selective_vs_legacy"], [1, 1, 0])
        self.assertIsNone(result["methods"]["selective"]["residual"])

    def test_replay_rejects_changed_request_and_corrupt_output(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from model_engine.evaluation.inpaint.generate import collect

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            page = root / "dataset" / "real-01"
            page.mkdir(parents=True)
            source = page / "input.png"
            Image.new("RGB", (16, 16)).save(source)
            with patch(
                "model_engine.evaluation.inpaint.generate.edit_with_factchat",
                return_value=source.read_bytes(),
            ) as provider:
                collect(source, root, "a", "test")
                collect(source, root, "a", "test")
                with self.assertRaises(ValueError):
                    collect(source, root, "b", "test")
                (root / "provider_outputs" / page.name / "raw.png").write_bytes(b"broken")
                with self.assertRaises(ValueError):
                    collect(source, root, "a", "test")
                provider.assert_called_once()

    def test_partial_report_is_rejected(self):
        import tempfile
        from pathlib import Path
        from model_engine.evaluation.inpaint.visualize import publish

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "dataset" / "real-01").mkdir(parents=True)
            folder = root / "predictions" / "real-01"
            folder.mkdir(parents=True)
            (folder / "metrics.json").write_text("[]")
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                publish(root)
