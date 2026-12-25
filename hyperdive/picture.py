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
