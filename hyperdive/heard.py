"""Names that speech recognition wrote as other words, such as "TeamX" for tmux. The sound of a word only makes it a
candidate, as "August" also sounds like Ghostty. Whether it names a program is judged by the words around it and by what is open."""
from __future__ import annotations

import asyncio
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import pairwise

from .types import Judge

SAME = (("ph", "f"), ("ck", "k"), ("c", "k"), ("q", "k"), ("z", "s"))
ENOUGH = 3  # consonants: shorter names sound like too much
BEFORE, AFTER = 4, 3  # words around it that are judged: a long sentence drowns the one word that matters
# The mean of three questions, each with three sets of open windows. Of 15 other words none scored above 0.58;
# of 13 misheard names one scored below 0.5, once. What is between is left to whoever plans.
SURE, HARDLY = 0.6, 0.25
TIMEOUT = 1.5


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


@dataclass(frozen=True)
class Heard:
    name: str
    sure: bool


def _around(text: str, said: str) -> str:
    before, _, after = text.partition(said)
    return " ".join([*before.split()[-BEFORE:], said, *after.split()[:AFTER]])


async def judged(judge: Judge, text: str, found: dict[str, str], whats_open: str) -> dict[str, Heard]:
    """Those that name a program here, or may. If nobody can tell, all of them may."""
    async def one(said: str, name: str) -> float:
        part = _around(text, said)
        try:
            async with asyncio.timeout(TIMEOUT):
                answers = await judge.judge(f"Open on the computer: {whats_open}.\nSpeech recognition wrote this request to a computer assistant: “{part}”",
                                            [f"In this request, does “{said}” name a program, window or terminal on the user's own computer?",
                                             f"Did the user more likely say “{part.replace(said, name, 1)}”?", f"Is “{said}” here a misspelling of “{name}”?"])
            return sum(answers) / len(answers)
        except Exception:  # whatever went wrong, it is not known
            return (SURE + HARDLY) / 2
    chances = await asyncio.gather(*(one(said, name) for said, name in found.items()))
    return {said: Heard(name, chance >= SURE) for (said, name), chance in zip(found.items(), chances) if chance >= HARDLY}
