"""Score saved edits without network access. A page is a checkpoint."""

import argparse
import hashlib
import json
from pathlib import Path
from time import monotonic

import numpy as np
from PIL import Image, ImageFilter

from model_engine.builtin_models.craft_text_detection import detect_text_polygons
from model_engine.builtin_models.inpaint_compositing import (
    normalize_generated_page_size,
)
from model_engine.builtin_models.inpaint_registration import align_page

from .candidates import detection_mask, variants
from .generate import request_info
from .metrics import SSIM_RADIUS, boundary_steps, luma, ssim_map


def score(clean, output, truth, region, detection):
    a, b = [np.asarray(image.convert("RGB"), dtype=float) for image in (clean, output)]
    mask, expected, found = [np.asarray(image) > 0 for image in (truth, region, detection)]
    delta = np.abs(a - b)
    x, y = luma(a), luma(b)
    local = ssim_map(x, y)
    r = SSIM_RADIUS
    centers = mask[r:-r, r:-r]
    edge = boundary_steps(expected, y)
    union = (expected | found).sum()
    return dict(
        full=float(local.mean()),
        ssim=float(local[centers].mean()) if centers.any() else None,
        mae=float(delta[mask].mean()) if mask.any() else None,
        outside=float((delta.max(axis=2)[~expected] > 8).mean()) if (~expected).any() else None,
        seam=float(edge.mean()) if edge.size else None,
        clean_seam=float(boundary_steps(expected, x).mean()) if edge.size else None,
        iou=float((expected & found).sum() / union) if union else None,
    )


def detect(image, folder):
    # Identical results across arms should only incur one detector pass.
    key = hashlib.sha256(str(image.size).encode() + image.convert("RGB").tobytes()).hexdigest()
    path = folder / (key + ".json")
    if not path.exists():
        start = monotonic()
        polygons = detect_text_polygons(image)
        path.write_text(json.dumps(dict(polygons=polygons, seconds=monotonic() - start)))
    return json.loads(path.read_text())


def evaluate(root, page):
    data = root / "dataset" / page
    model = root / "provider_outputs" / page
    out = root / "predictions" / page
    out.mkdir(exist_ok=True, parents=True)
    record = json.loads((model / "request.json").read_text())
    digest, _ = request_info(data / "input.png", record["model"])
    if (
        digest != record["fingerprint"]
        or hashlib.sha256((model / "raw.png").read_bytes()).hexdigest() != record["sha256"]
    ):
        raise ValueError(f"Stale generation: {page}")
    image = Image.open(data / "input.png").convert("RGB")
    raw, _ = normalize_generated_page_size(Image.open(model / "raw.png").convert("RGBA"), image.size)
    raw = raw.convert("RGB")
    initial = detect(image, out)
    found = detection_mask(image.size, initial["polygons"])
    found.save(out / "detected.png")
    modes = {"detected": found.filter(ImageFilter.MaxFilter(5))}
    synthetic = page.startswith("synthetic-")
    if synthetic:
        clean = Image.open(data / "clean.png").convert("RGB")
        glyph = Image.open(data / "glyph_mask.png").convert("L")
        boxes = Image.open(data / "region_mask.png").convert("L")
        labels = json.loads((data / "metadata.json").read_text())
        modes["oracle"] = glyph.filter(ImageFilter.MaxFilter(5))
    else:
        clean = image
        glyph = boxes = modes["detected"]
        labels = [dict(box=[0, 0, *image.size], category="real")]
    rows = []
    for mode, mask in modes.items():
        mask.save(out / f"{mode}-mask.png")
        aligned, registration = align_page(image, raw, mask)
        residual = detect(aligned, out)
        outputs = variants(image, raw, mask, aligned, residual["polygons"])
        for name, candidate in outputs.items():
            print(f"  {page} {mode} {name}", flush=True)
            candidate.save(out / f"{mode}-{name}.png")
            final = detection_mask(image.size, detect(candidate, out)["polygons"])
            for i, label in enumerate(labels):
                box = label["box"]
                crop = [im.crop(box) for im in (clean, candidate, glyph, boxes, found)]
                scores = score(*crop)
                if not synthetic:
                    scores["iou"] = None
                area = np.asarray(boxes.crop(box)) > 0
                before = (area & (np.asarray(found.crop(box)) > 0)).sum()
                after = (area & (np.asarray(final.crop(box)) > 0)).sum()
                rows.append(
                    dict(
                        page=page,
                        sample=i,
                        category=label["category"],
                        mode=mode,
                        method=name,
                        model=record["model"],
                        registration=registration["registration"] if name == "selective" else None,
                        generation_s=record["seconds"],
                        redetection_s=residual["seconds"],
                        residual=float(after / before) if before else None,
                        **scores,
                    )
                )
    temp = out / "metrics.tmp"
    temp.write_text(json.dumps(rows, indent=2, allow_nan=False))
    temp.replace(out / "metrics.json")


def main():
    import torch

    torch.set_num_threads(4)
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--group", choices=["real", "synthetic", "all"], default="all")
    args = parser.parse_args()
    pages = sorted(
        p.name
        for p in (args.root / "dataset").iterdir()
        if p.is_dir() and (args.group == "all" or p.name.startswith(args.group + "-"))
    )
    if not pages:
        parser.error("Empty dataset")
    for i, page in enumerate(pages, 1):
        print(f"[{i}/{len(pages)}] {page}", flush=True)
        evaluate(args.root, page)


if __name__ == "__main__":
    main()
