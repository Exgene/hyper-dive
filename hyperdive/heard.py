"""Names that speech recognition wrote as other words, such as "TeamX" for tmux. Nothing is replaced: whoever plans is told."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from itertools import pairwise

SAME = (("ph", "f"), ("ck", "k"), ("c", "k"), ("q", "k"), ("z", "s"))
ENOUGH = 3  # consonants: shorter names sound like too much


def _sound(word: str) -> str:
    """Its consonants, which survive a wrong spelling best."""
    word = unicodedata.normalize("NFKD", word.casefold())
    for spelt, sounds in SAME:
        word = word.replace(spelt, sounds)
    return re.sub(r"(.)\1+", r"\1", re.sub(r"[^b-df-gj-np-tvxz0-9]", "", word))


def meant(text: str, names: Iterable[str]) -> dict[str, str]:
    """Which of these names a word of the text may stand for. Only words written like a name, as recognition does with what
    it takes for one: "could" is not Claude, but "Cloud" in the middle of a sentence may be."""
    by_sound = {s: n for n in names if len(s := _sound(n)) >= ENOUGH}
    known = {n.casefold() for n in by_sound.values()}
    words = re.findall(r"[^\W_]+", text)
    single = [w for i, w in enumerate(words) if i and w != w.lower() or w[1:] != w[1:].lower()]
    double = [f"{a} {b}" for a, b in pairwise(words) if len(a) == 1 or len(b) == 1 and b.isupper()]
    return {w: by_sound[s] for w in (*single, *double) if w.casefold() not in known and (s := _sound(w)) in by_sound}
