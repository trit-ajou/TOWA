"""Dataset pairs. Alpha includes partially covered anti-aliased pixels."""


def compose(clean, alpha, ink):
    image = clean.copy()
    image.paste((ink,) * 3, mask=alpha)
    return image, alpha.point(lambda x: 255 if x else 0)
