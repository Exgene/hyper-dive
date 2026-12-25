"""What every voice needs, whoever provides it."""
from __future__ import annotations

import re

RATE = 24000  # Hz, mono PCM16
MAX_CHARS = 500


def speakable(text: str) -> str:
    """Drop markup the voice would read out or act on, and keep replies short."""
    text = " ".join(re.sub(r"<[^>]*>|\[[^\]]*\]|[*_`#]", " ", text).split())
    if len(text) <= MAX_CHARS:
        return text
    cut = text[:MAX_CHARS]
    end = max(cut.rfind(c) for c in ".!?।")
    return cut[:end + 1] if end > 0 else cut
