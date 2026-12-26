"""The popup's colours and font: those of the terminal, so that it looks like the rest of the desktop."""
from __future__ import annotations

import os
import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path

Rgb = tuple[float, float, float]


@dataclass(frozen=True)
class Theme:
    ground: str = "#121212"
    text: str = "#cccccc"
    accent: str = "#1bfd9c"
    second: str = "#66b2b2"
    warn: str = "#fce094"
    bad: str = "#ffc0b9"
    font: str = "monospace"

    def between(self, amount: float) -> str:
        """From the ground (0) to the text (1)."""
        return "#" + "".join(f"{round(255 * (a + (b - a) * amount)):02x}" for a, b in zip(rgb(self.ground), rgb(self.text)))


def rgb(colour: str) -> Rgb:
    r, g, b = (int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5))
    return r, g, b


def _settings(file: Path) -> Iterator[tuple[str, str]]:
    try:
        lines = file.read_text().splitlines()
    except (OSError, UnicodeDecodeError):
        return
    for line in lines:
        key, found, value = line.partition("=")
        if found and not key.lstrip().startswith("#"):
            yield key.strip(), value.strip().strip('"')


def _with(theme: Theme, file: Path) -> Theme:
    # The bright half of the palette is where themes keep their accents.
    palette = {"12": "second", "3": "warn", "1": "bad"}
    for key, value in _settings(file):
        if key == "palette":
            number, _, value = value.partition("=")
            name = palette.get(number.strip(), "")
        else:
            name = {"background": "ground", "foreground": "text", "cursor-color": "accent"}.get(key, "")
        if key == "font-family" and value:
            theme = replace(theme, font=value.replace('"', "").replace(";", ""))
        elif name and (hexed := re.fullmatch(r"#?([0-9a-fA-F]{6})", value.strip())):
            theme = replace(theme, **{name: "#" + hexed[1].lower()})
    return theme


def terminal() -> Theme:
    """As Ghostty has it. What it does not say stays as it is here."""
    home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "ghostty"
    configs = [f for f in (home / "config", home / "config.ghostty") if f.is_file()]
    chosen = [value for f in configs for key, value in _settings(f) if key == "theme"]
    theme = Theme()
    if chosen:
        dark = re.search(r"dark:([^,]+)", chosen[-1])
        name = (dark[1] if dark else chosen[-1]).strip()
        for folder in (home / "themes", Path("/usr/share/ghostty/themes")):
            if (folder / name).is_file():
                theme = _with(theme, folder / name)
                break
    for f in configs:
        theme = _with(theme, f)
    return theme
