"""A picture of one window, for apps that do not list their controls."""
from __future__ import annotations

import subprocess

from .hypr import Client
from .types import Window

WIDTH = 1280  # enough to read labels, small enough to send quickly


def take(window: Window) -> bytes | None:
    """JPEG of just this window: nothing in front of it, such as our own popup, is in it."""
    if not isinstance(window, Client) or not window.capture_id:
        return None
    import gi
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf, GLib
    try:
        raw = subprocess.run(["grim", "-T", window.capture_id, "-t", "ppm", "-"], capture_output=True,
                             check=True, timeout=3).stdout
        loader = GdkPixbuf.PixbufLoader()
        loader.write(raw)
        loader.close()
        image = loader.get_pixbuf()
        if image.get_width() > WIDTH:
            height = round(WIDTH * image.get_height() / image.get_width())
            image = image.scale_simple(WIDTH, height, GdkPixbuf.InterpType.BILINEAR)
        ok, data = image.save_to_bufferv("jpeg", ["quality"], ["75"])
    except (OSError, subprocess.SubprocessError, GLib.Error):
        return None
    return bytes(data) if ok else None


def size(window: Window) -> tuple[int, int]:
    """Of the picture take() makes, for models that answer in pixels."""
    return WIDTH, round(WIDTH * window.height / max(1, window.width))


SPOT, DIFFERENT = 28, 14  # pixels around a point; mean difference of brightness, of 255. JPEG alone makes about 2


def same_spot(old: bytes, new: bytes, across: float, down: float) -> bool:
    """Whether two pictures of a window look alike around one point, given as parts of its size."""
    import gi
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf, GLib
    spots: list[bytes] = []
    try:
        for data in (old, new):
            loader = GdkPixbuf.PixbufLoader()
            loader.write(data)
            loader.close()
            image = loader.get_pixbuf()
            wide, high = image.get_width(), image.get_height()
            x, y = int(across * wide), int(down * high)
            left, top = max(0, x - SPOT), max(0, y - SPOT)
            part = image.new_subpixbuf(left, top, min(wide, x + SPOT) - left, min(high, y + SPOT) - top)
            # The mouse pointer is not in these pictures. A small, soft copy forgives antialiasing.
            spots.append(bytes(part.scale_simple(14, 14, GdkPixbuf.InterpType.BILINEAR).copy().get_pixels()))
    except (GLib.Error, TypeError, AttributeError):
        return False
    return len(spots[0]) == len(spots[1]) and sum(abs(a - b) for a, b in zip(*spots)) / len(spots[0]) < DIFFERENT
