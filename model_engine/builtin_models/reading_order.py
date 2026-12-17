"""Geometry-only reading order for separated horizontal bands of vertical manga."""

from typing import Callable, TypeVar

T = TypeVar("T")


def vertical_rtl(items: list[T], bbox: Callable[[T], dict[str, float]]) -> list[T]:
    # A horizontal whitespace cut separates bands. Within a band keep vertical
    # columns together. This does not infer panel boundaries or speaker identity.
    def column(item):
        box = bbox(item)
        return -(box["x"] + box["width"] / 2), box["y"]

    ordered = []
    band = []
    bottom = float("-inf")
    for item in sorted(items, key=lambda item: bbox(item)["y"]):
        box = bbox(item)
        if band and box["y"] >= bottom:
            ordered.extend(sorted(band, key=column))
            band = []
        band.append(item)
        bottom = max(bottom, box["y"] + box["height"])
    return ordered + sorted(band, key=column)
