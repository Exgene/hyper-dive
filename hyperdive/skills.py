"""Notes for one app or website, written by a person: how to do there what the model gets wrong by itself.

A skill is a Markdown file that begins with the places it is for:

    ---
    name: YouTube Music
    apps: youtube-music, com.github.th_ch.youtube_music
    sites: music.youtube.com
    words: yt music
    ---
    - An album: search for it, then open the "Albums" filter ...

It is read only while such an app or site is in front, or when the request has its name or one of its words.
It guides the planner, and allows nothing: every action is still checked and asked about as always.
The user's own are in ~/.config/hyper-dive/skills, and one with the same file name replaces ours. Those in its folder `learned` were written by learn.py.
"""
from __future__ import annotations

import os
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from . import web
from .types import Window

OURS = Path(__file__).parent / "skills"
MINE = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "hyper-dive" / "skills"
LEARNED = MINE / "learned"  # found out by learn.py
LONGEST = 4000  # characters: every one of them is read again at each step
MOST = 2        # at a time


@dataclass(frozen=True)
class Skill:
    name: str
    text: str
    apps: tuple[str, ...] = ()
    sites: tuple[str, ...] = ()
    words: tuple[str, ...] = ()
    learned: bool = False  # by trying the site out, not written by a person
    here: bool = False     # what is in front is its app or site

    def is_for(self, app: str, host: str) -> bool:
        return app.casefold() in self.apps or any(host == s or host.endswith("." + s) for s in self.sites)

    def is_named(self, goal: str) -> bool:
        said = f" {_plain(goal)} "
        return any(f" {w} " in said for word in (self.name, *self.words) if (w := _plain(word)))


def _plain(text: str) -> str:
    return " ".join(re.sub(r"[^\w\u0900-\u0dff]+", " ", text.casefold()).split())  # with the vowel signs of Indian scripts


def site_of(address: str) -> str:
    """The host, without its port: a skill is for all of them."""
    return re.split(r"[/?#]", address.casefold().split("//")[-1])[0].split("@")[-1].split(":")[0].removeprefix("www.")


def parse(source: str, name: str) -> Skill | None:
    """None if it does not say what it is for."""
    found = re.match(r"\s*---\s*\n(.*?)\n---\s*\n(.*)", source.replace("\r\n", "\n"), re.DOTALL)
    if not found:
        return None
    fields = {k.strip().casefold(): v.strip() for k, colon, v in (line.partition(":") for line in re.sub(r"(^|\s)#.*", "", found[1], flags=re.MULTILINE).split("\n")) if colon}

    def several(key: str) -> tuple[str, ...]:
        return tuple(w for v in fields.get(key, "").strip("[]").split(",") if (w := v.strip(" \"'").casefold()))
    sites = tuple(host for s in several("sites") if (host := site_of(s)))
    skill = Skill(fields.get("name", "").strip("\"'") or name, found[2].strip()[:LONGEST], several("apps"), sites, several("words"), "learned" in fields)
    return skill if skill.text and (skill.apps or skill.sites or skill.words) else None


class Skills:
    """Read again when a file changes, so one can be written while it runs."""

    def __init__(self, *folders: Path) -> None:
        self.folders = folders or (OURS, LEARNED, MINE)
        self.read: dict[Path, tuple[int, Skill | None]] = {}

    def all(self) -> list[Skill]:
        files = {(p.parent.name if p.name == "SKILL.md" else p.stem): p
                 for folder in self.folders for p in sorted((*folder.glob("*.md"), *folder.glob("*/SKILL.md")))}
        found = []
        for name, path in files.items():
            try:
                changed = path.stat().st_mtime_ns
                if self.read.get(path, (0, None))[0] != changed:
                    skill = parse(path.read_text(), name)
                    self.read[path] = changed, skill
                    if not skill:
                        print(f"skill {path} is not used: it needs a head with apps, sites or words, and a text", flush=True)
            except (OSError, UnicodeDecodeError) as e:
                print(f"skill {path} could not be read: {e}", flush=True)
                continue
            if skill := self.read[path][1]:
                found.append(skill)
        return found

    def fitting(self, goal: str, window: Window | None) -> list[Skill]:
        """Those for what is in front come first, and what a person wrote before what was learned."""
        if not (skills := self.all()):
            return []
        host = ""
        if window and any(s.sites for s in skills) and web.browser_of(window):
            pages = web.pages([window])
            host = site_of(pages[0].address) if pages else ""
        found = [replace(s, here=here) for s in skills if (here := bool(window and s.is_for(window.app, host))) or s.is_named(goal)]
        return sorted(found, key=lambda s: (not s.here, s.learned))[:MOST]


def told(skills: Sequence[Skill]) -> str:
    return "\n\n".join(f"{s.name}\n{s.text}" for s in skills if not s.learned)


def found_out(skills: Sequence[Skill]) -> str:
    return "\n\n".join(f"{s.name}\n{s.text}" for s in skills if s.learned)
