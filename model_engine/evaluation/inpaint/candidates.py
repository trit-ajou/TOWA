"""Hold the input, generated bitmap and compositor mask fixed across variants."""

from types import SimpleNamespace

from PIL import Image, ImageDraw

from model_engine.builtin_models.inpaint_compositing import cleanup_residual_text

from .metrics import telea_only


def detection_mask(size, polygons):
    mask = Image.new("L", size)
    for points in polygons:
        ImageDraw.Draw(mask).polygon(list(map(tuple, points)), fill=255)
    return mask


def variants(original, generated, mask, aligned, residual):
    def paste(image):
        return Image.composite(image.convert("RGB"), original.convert("RGB"), mask)

    selective, _, warning = cleanup_residual_text(
        SimpleNamespace(stage_config={}),
        aligned,
        mask,
        lambda _: [list(map(tuple, p)) for p in residual],
    )
    if warning:
        raise RuntimeError(warning)
    return {
        "raw": generated.convert("RGB"),
        "telea": telea_only(original, mask).convert("RGB"),
        "composite": paste(generated),
        "legacy": paste(telea_only(generated, mask)),
        "selective": paste(selective),
    }
