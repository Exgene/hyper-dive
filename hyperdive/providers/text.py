"""What every voice needs, whoever provides it."""
from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..types import Speaker

RATE = 24000  # Hz, mono PCM16
MAX_CHARS = 500  # in one request to a voice


# "3 < 5 and 7 > 2" has none.
TAG = re.compile(r"""</?[a-zA-Z][\w:-]*(\s+[\w:-]+(\s*=\s*("[^"]*"|'[^']*'|[^\s<>"']+)))*\s*/?>|<!--.*?-->|<https?://[^<>\s]*>""", re.DOTALL)


def speakable(text: str) -> str:
    """Drop markup the voice would read out or act on. A line of a list ends like a sentence."""
    text = re.sub(r"(?<=[^\s.!?।:;,])[ \t]*\n\s*", ". ", text.strip())
    text = re.sub(r"(?<=[^\W\d])-(?=\d)", " ", text)  # Chandrayaan-3: the voice stumbles over a hyphen before a number
    return " ".join(TAG.sub(" ", re.sub(r"\[[^\]]*\]|[*_`#]", " ", text)).split())


def pieces(text: str, size: int = MAX_CHARS) -> list[str]:
    """All of the text, in parts that a voice takes, split where a speaker would pause."""
    found = []
    text = speakable(text)
    while len(text) > size:
        part = text[:size]
        end = max((m.end() for m in re.finditer(r"[.!?।](?=\s)", part)), default=0)
        if end < size // 4:
            end = max(part.rfind(", ") + 1, part.rfind(" ") if ", " not in part else 0) or size
        found.append(text[:end].strip())
        text = text[end:].strip()
    return [*found, text] if text else found


async def speech(speaker: Speaker, text: str) -> AsyncGenerator[bytes]:
    """The whole text as sound. It is fetched as fast as it comes, not as fast as it is played, so there is
    no gap between the parts and no connection that waits for the listener."""
    ready: asyncio.Queue[bytes | Exception | None] = asyncio.Queue()

    async def fetch() -> None:
        try:
            for part in pieces(text):
                async with aclosing(speaker.stream(part)) as sound:
                    async for chunk in sound:
                        ready.put_nowait(chunk)
            ready.put_nowait(None)
        except Exception as e:  # handed to whoever listens
            ready.put_nowait(e)

    fetching = asyncio.create_task(fetch())
    try:
        while (item := await ready.get()) is not None:
            if isinstance(item, Exception):
                raise item
            yield item
    finally:
        fetching.cancel()
        await asyncio.gather(fetching, return_exceptions=True)
