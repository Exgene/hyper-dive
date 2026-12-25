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
BESIDE, TILE = 160, 40    # a label can be much wider than the spot; it is compared in tiles, so a word is not lost in them
FAINT, FEW = 40, 10       # an unchanged picture has no pixel that differs by more; one more letter changes about 40
AROUND, ZOOM = (100, 46), 4  # of a point, in the picture; and how much larger it is shown
CARET = 3                 # a text cursor is not wider


def marked(data: bytes, across: float, down: float) -> bytes | None:
    """The part around a point, larger, with a red square around the point: to ask what is there."""
    from gi.repository import GdkPixbuf, GLib
    try:
        image = _open(data)
        wide, high = image.get_width(), image.get_height()
        x, y = int(across * wide), int(down * high)
        part = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 2 * AROUND[0], 2 * AROUND[1])
        part.fill(0x808080ff)
        left, top = max(0, x - AROUND[0]), max(0, y - AROUND[1])
        width, height = min(wide, x + AROUND[0]) - left, min(high, y + AROUND[1]) - top
        image.copy_area(left, top, width, height, part, left - x + AROUND[0], top - y + AROUND[1])
        part = part.scale_simple(2 * AROUND[0] * ZOOM, 2 * AROUND[1] * ZOOM, GdkPixbuf.InterpType.BILINEAR)
        middle, arm, thick = (AROUND[0] * ZOOM, AROUND[1] * ZOOM), 34, 3
        for box in ((-arm, -arm, 2 * arm, thick), (-arm, arm - thick, 2 * arm, thick), (-arm, -arm, thick, 2 * arm), (arm - thick, -arm, thick, 2 * arm)):
            part.new_subpixbuf(middle[0] + box[0], middle[1] + box[1], box[2], box[3]).fill(0xff0000ff)
        ok, made = part.save_to_bufferv("jpeg", ["quality"], ["85"])
    except (GLib.Error, TypeError, AttributeError):
        return None
    return bytes(made) if ok else None


def _open(data: bytes) -> GdkPixbuf.Pixbuf:
    import gi
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf
    loader = GdkPixbuf.PixbufLoader()
    loader.write(data)
    loader.close()
    return loader.get_pixbuf()


def same_spot(old: bytes, new: bytes, across: float, down: float) -> bool:
    """After a click: whether it looks about the same there. Forgives the highlight of a button under the pointer."""
    import gi
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf, GLib
    spots: list[bytes] = []
    try:
        for data in (old, new):
            image = _open(data)
            wide, high = image.get_width(), image.get_height()
            x, y = int(across * wide), int(down * high)
            left, top = max(0, x - SPOT), max(0, y - SPOT)
            part = image.new_subpixbuf(left, top, min(wide, x + SPOT) - left, min(high, y + SPOT) - top)
            # The mouse pointer is not in these pictures. A small, soft copy forgives antialiasing.
            spots.append(bytes(part.scale_simple(14, 14, GdkPixbuf.InterpType.BILINEAR).copy().get_pixels()))
    except (GLib.Error, TypeError, AttributeError):
        return False
    return len(spots[0]) == len(spots[1]) and sum(abs(a - b) for a, b in zip(*spots)) / len(spots[0]) < DIFFERENT


def changed_tiles(old: bytes, new: bytes, across: float, down: float) -> set[int] | None:
    """Before a click: which parts of the strip around the point are not what they were, counted from the
    point: 0 is the spot itself, -1 and 1 are beside it. Strict: another word on the same button counts.
    None if the pictures cannot be compared."""
    from gi.repository import GLib
    try:
        a, b = _open(old), _open(new)
    except (GLib.Error, TypeError, AttributeError):
        return None
    if (a.get_width(), a.get_height()) != (b.get_width(), b.get_height()):
        return None
    wide, high, n, row = a.get_width(), a.get_height(), a.get_n_channels(), a.get_rowstride()
    if (b.get_n_channels(), b.get_rowstride()) != (n, row):
        return None
    before, after = a.get_pixels(), b.get_pixels()
    x, y = int(across * wide), int(down * high)
    top, bottom = max(0, y - SPOT), min(high, y + SPOT)
    edges = {0: (x - SPOT, x + SPOT)}
    for i in range((BESIDE - SPOT) // TILE):
        edges[i + 1] = x + SPOT + i * TILE, x + SPOT + (i + 1) * TILE
        edges[-i - 1] = x - SPOT - (i + 1) * TILE, x - SPOT - i * TILE
    found: set[int] = set()
    for tile, (left, right) in edges.items():
        left, right = max(0, left), min(wide, right)
        if left >= right:
            continue
        differ = [c for r in range(top, bottom) for c in range(left, right)
                  if any(abs(before[r * row + c * n + k] - after[r * row + c * n + k]) > FAINT for k in range(3))]
        if len(differ) > FEW and len(set(differ)) > CARET:
            found.add(tile)
    return found
