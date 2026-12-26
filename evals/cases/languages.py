"""The same wishes in the languages hyper-dive is for, in native script and as people type them in Latin letters.
What happened is read from the page. An answer to a question must come in the language it was asked in."""
from __future__ import annotations

import unicodedata
from collections.abc import Callable

from general_apps import PLAYING, page, state, tunes
from general_kit import Site, asyncio, chrome, clear, live, main, report, window

type State = dict[str, str | int | bool]


def song(s: State) -> bool:
    return s["song"] == "Blue Harbor - The Lanterns" and bool(s["on"])


WISHES: dict[str, tuple[str, str, Callable[[State], bool]]] = {  # what it needs at the start, and what must be true
    "pause": ("", PLAYING, lambda s: s["on"] is False),
    "volume": ("", PLAYING, lambda s: s["volume"] == 30),
    "play": ("", "", song),
}
SAID: dict[str, dict[str, str]] = {
    "hindi": {"pause": "गाना रोक दो", "volume": "आवाज़ तीस पर कर दो", "play": "The Lanterns का Blue Harbor चलाओ"},
    "kannada": {"pause": "ಹಾಡು ನಿಲ್ಲಿಸು", "volume": "ಧ್ವನಿಯನ್ನು ಮೂವತ್ತಕ್ಕೆ ಇಡು", "play": "The Lanterns ಅವರ Blue Harbor ಹಾಡು ಹಾಕು"},
    "tamil": {"pause": "பாட்டை நிறுத்து", "volume": "ஒலியை முப்பதுக்கு வை", "play": "The Lanterns பாடிய Blue Harbor போடு"},
    "telugu": {"pause": "పాట ఆపు", "volume": "వాల్యూమ్ ముప్పైకి పెట్టు", "play": "The Lanterns పాడిన Blue Harbor ప్లే చెయ్యి"},
    "bengali": {"pause": "গানটা থামাও", "volume": "ভলিউম তিরিশে করো", "play": "The Lanterns-এর Blue Harbor চালাও"},
    "marathi": {"pause": "गाणं थांबव", "volume": "आवाज तीसवर ठेव", "play": "The Lanterns चं Blue Harbor लाव"},
    "hinglish": {"pause": "gaana rok do", "volume": "volume tees pe kar do", "play": "The Lanterns ka Blue Harbor chala do"},
    "kanglish": {"pause": "haadu nillisu", "volume": "volume moovattakke idu", "play": "The Lanterns avara Blue Harbor haadu haaku"},
}
ASKED = {"hindi": ("इस पन्ने पर अभी कौन सा गाना बज रहा है?", "DEVANAGARI"), "kannada": ("ಈಗ ಯಾವ ಹಾಡು ಬರುತ್ತಿದೆ?", "KANNADA"),
         "tamil": ("இப்போது எந்த பாட்டு ஓடுகிறது?", "TAMIL")}


async def question(name: str) -> None:
    from general_apps import PAGES
    words, script = ASKED[name]
    site = Site({**PAGES, "tunes": PAGES["tunes"] + f"<script>{PLAYING}</script>"})
    chrome(site.root + "tunes")
    window("Tunebox", controls=12)
    await asyncio.sleep(1)
    before = state(site)
    run = await live(words, language="the language of GOAL")
    letters = [c for c in run.result if c.isalpha()]
    own = sum(unicodedata.name(c, "").startswith(script) for c in letters)
    title = str(before.get("song", "")).split(" - ")[0]
    named = bool(title) and title.casefold() in run.result.casefold()
    report(f"{name}-question", run, own >= 6 and state(site).get("on") == before.get("on"), f"{own} of {len(letters)} letters are {script}, the title {title!r} {'is' if named else 'is not'} in it")
    clear()


CASES = {f"{language}_{wish}": (lambda language=language, wish=wish: tunes(f"{language}-{wish}", SAID[language][wish], WISHES[wish][2], WISHES[wish][1]))
         for language in SAID for wish in WISHES}
if __name__ == "__main__":
    main(CASES | {f"{name}_question": (lambda name=name: question(name)) for name in ASKED})
