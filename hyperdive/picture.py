"""A picture of one window, for apps that do not list their controls."""
from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

from .hypr import Client
from .types import Window

if TYPE_CHECKING:
    from gi.repository import GdkPixbuf

SIDE = 1280  # enough to read labels, small enough to send quickly


def take(window: Window) -> bytes | None:
    """JPEG of just this window: nothing in front of it, such as our own popup, is in it.
    It is square, with the window in the top left corner."""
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
        ok, data = square(loader.get_pixbuf()).save_to_bufferv("jpeg", ["quality"], ["75"])
    except (OSError, subprocess.SubprocessError, GLib.Error):
        return None
    return bytes(data) if ok else None


def square(image: GdkPixbuf.Pixbuf) -> GdkPixbuf.Pixbuf:
    """Models misjudge heights in wide pictures: they hit 6 of 18 buttons, and all 18 in a square."""
    from gi.repository import GdkPixbuf
    factor = SIDE / max(image.get_width(), image.get_height())
    wide, high = (max(1, round(n * factor)) for n in (image.get_width(), image.get_height()))
    full = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, SIDE, SIDE)
    full.fill(0x808080ff)
    small = image.scale_simple(wide, high, GdkPixbuf.InterpType.BILINEAR)
    small.composite(full, 0, 0, wide, high, 0, 0, 1, 1, GdkPixbuf.InterpType.NEAREST, 255)
    return full


def to_desktop(window: Window, across: float, down: float) -> tuple[int, int] | None:
    """Where a point of the picture, in parts of its side, is on the desktop. None if that is outside the window."""
    side = max(window.width, window.height)
    x, y = round(across * side), round(down * side)
    return (window.x + x, window.y + y) if 0 <= x < window.width and 0 <= y < window.height else None


def to_picture(window: Window, x: int, y: int) -> tuple[float, float]:
    side = max(window.width, window.height)
    return (x - window.x) / side, (y - window.y) / side


SPOT, DIFFERENT = 28, 14  # pixels around a point; mean difference of brightness, of 255. JPEG alone makes about 2


def same_spot(old: bytes, new: bytes, across: float, down: float) -> bool:
    """Whether two pictures of a window look alike around one point, given in parts of its side."""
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
