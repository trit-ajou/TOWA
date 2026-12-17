"""Create five matched contact sheets. Each row holds two independent backgrounds."""

import argparse
import hashlib
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .dataset import compose

W, H = 200, 120
# Pair each horizontal sample with the same word written vertically.
WORDS = ["ただいま", "あした", "ドキドキ", "ほんと", "まって"]
CATEGORIES = ("plain", "gradient", "tone", "line", "complex")


def render(clean, font_path, index):
    vertical = index % 2
    size = (16, 20, 24)[index % 3]
    word = WORDS[index // 2]
    font = ImageFont.truetype(str(font_path), size)
    alpha = Image.new("L", clean.size)
    draw = ImageDraw.Draw(alpha)
    stroke = int(index in (2, 3, 5, 6, 7))
    ink = 255 if index in (6, 7) else 0
    glyphs = list(word) if vertical else [word]
    for i, text in enumerate(glyphs):
        y = H // 2 + (i - (len(glyphs) - 1) / 2) * (size + 1)
        draw.text((W // 2, y), text, font=font, fill=255, anchor="mm", stroke_width=stroke)
    image, mask = compose(clean, alpha, 255 - ink if stroke else ink)
    if stroke:
        inside = Image.new("L", clean.size)
        for i, text in enumerate(glyphs):
            y = H // 2 + (i - (len(glyphs) - 1) / 2) * (size + 1)
            ImageDraw.Draw(inside).text((W // 2, y), text, font=font, fill=255, anchor="mm")
        image = compose(image, inside, ink)[0]
    region = Image.new("L", clean.size)
    region.paste(255, mask.getbbox())
    return (clean, image, mask, region), dict(
        text=word,
        vertical=bool(vertical),
        size=size,
        ink=ink,
        outline=stroke,
        font_sha256=hashlib.sha256(font_path.read_bytes()).hexdigest(),
    )


def build(source, root, coordinates, fonts):
    paths = sorted(source.glob("*.jpg"))
    if len(paths) != 16:
        raise ValueError("Expected the 16 original pages")
    if (root / "provider_outputs").exists():
        raise ValueError("Use a fresh dataset directory once generation has begun")
    pages = {}
    for number, path in enumerate(paths, 1):
        dest = root / "dataset" / f"real-{number:02}"
        dest.mkdir(parents=True, exist_ok=True)
        pages[number] = Image.open(path).convert("RGB")
        pages[number].convert("RGBA").save(dest / "input.png")
    used = {}
    for sheet in range(5):
        dest = root / "dataset" / f"synthetic-{sheet + 1:02}"
        dest.mkdir(parents=True, exist_ok=True)
        boards = [Image.new(mode, (2 * W, 5 * H)) for mode in ("RGB", "RGB", "L", "L")]
        labels = []
        for row, category in enumerate(CATEGORIES):
            for col in range(2):
                index = sheet * 2 + col
                page, x, y = coordinates[category][index]
                if not (0 <= x <= pages[page].width - W and 0 <= y <= pages[page].height - H):
                    raise ValueError((page, x, y))
                for u, v in used.setdefault(page, []):
                    if abs(u - x) < W and abs(v - y) < H:
                        raise ValueError(("overlap", page, x, y, u, v))
                used[page].append((x, y))
                clean = pages[page].crop((x, y, x + W, y + H))
                images, label = render(clean, fonts[sheet % 2], index)
                for board, image in zip(boards, images):
                    board.paste(image, (col * W, row * H))
                labels.append(
                    dict(
                        label,
                        category=category,
                        page=page,
                        origin=[x, y],
                        box=[col * W, row * H, (col + 1) * W, (row + 1) * H],
                    )
                )
        for name, board in zip(("clean", "input", "glyph_mask", "region_mask"), boards):
            board.save(dest / (name + ".png"))
        (dest / "metadata.json").write_text(json.dumps(labels, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("root", type=Path)
    parser.add_argument("coordinates", type=Path)
    parser.add_argument("fonts", nargs=2, type=Path)
    args = parser.parse_args()
    build(args.source, args.root, json.loads(args.coordinates.read_text()), args.fonts)
