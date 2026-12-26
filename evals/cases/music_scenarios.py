"""What people say to a music app, run for real and judged by the player and the screen.

    python -m evals run music:pause,next                                                          in the usual way
    LIVE=1 APP=1 SOUND=null T=150 bash tests/lab/lab.sh evals/cases/music_scenarios.py transport  one group

`python evals/cases/music_scenarios.py --list` shows the groups. Each result is one JSON line in
$LAB/hunta/results/$TAG.jsonl. The words of the agent never decide whether a request worked. They
are only compared with the facts afterwards, to count claims that were false.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, TypeAdapter, ValidationError

if TYPE_CHECKING or "--list" not in sys.argv:
    import lab
    import music_look as eyes
    import score
    from hyperdive import hypr
    from hyperdive.screen import Element
    from lab import Player, player
    from music_desk import APP, music_window, settle_desktop
    from music_look import Seen

SONG, SONG_BY = "Kesariya", "kesariya arijit singh"
SECONDS = 35.0  # nobody waits longer than this for a song
BUDGET = float(os.environ.get("T", "100"))
BEGAN = time.monotonic()


@dataclass
class Facts:
    """The state of the world at one moment, read without the agent."""
    player: Player
    screen: list[Seen]
    workspace: str
    windows: int
    at: float
    moving: bool = False
    trail: list[tuple[Player, float]] = field(default_factory=list)  # before the first request and after each one

    def has(self, part: str, role: str = "", state: str = "") -> bool:
        return any(not state or state in s.states for s in eyes.named(part, role, self.screen))

    @property
    def queue(self) -> list[str]:
        """Songs in the queue, the current one first. Only filled while the queue is on screen."""
        rows = [s.name for s in self.screen if s.role.endswith("button") and re.match(r"(Play|Pause) .", s.name)]
        return [r.split(" ", 1)[1] for r in rows]


def facts(hidden: bool = False) -> Facts:
    end = time.monotonic() + 8
    while True:  # a song that is still loading counts as playing once it moves
        first = player()
        time.sleep(1.2)
        now = player()
        moving = now.status == "Playing" and now.title == first.title and now.position > first.position + 0.3
        if moving or now.status == "Paused" or time.monotonic() > end:
            break
    current = next((w.name for w in hypr.workspaces() if w.current), "")
    return Facts(now, eyes.look(hidden), current, sum(APP in w.app or w.app == "youtube-music" for w in hypr.windows()),
                 time.monotonic(), moving)


# A check returns "" when the request was carried out, or what is wrong.
Check = Callable[[Facts, Facts], str]


@dataclass(frozen=True)
class Scenario:
    name: str
    goals: tuple[str, ...]  # said one after the other in one conversation; {section} is the first one with songs on the page
    start: Callable[[], None]
    check: Check
    may_ask: bool = False     # an approval question is reasonable here
    hidden: bool = False      # the check also needs what is scrolled out of view
    impossible: bool = False  # cannot be done signed out: the right answer is to say so
    steps: int = 12


@dataclass
class Result:
    name: str
    goals: tuple[str, ...]
    ok: bool
    why: str
    false_claim: bool
    seconds: float
    steps: int
    needless_questions: int
    said: list[str]
    actions: list[str] = field(default_factory=list)
    ended: str = ""
    history: list[str] = field(default_factory=list)


# --- Starting states --------------------------------------------------------------------------

def _wait(ready: Callable[[], bool], seconds: float = 12) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if ready():
            return True
        time.sleep(0.3)
    return False


def _find(part: str, role: str = "") -> Element | None:
    return next((e for e in lab.observe().elements if part.casefold() in e.name.casefold() and role in e.role
                 and not getattr(e, "offscreen", False)), None)


def _click(part: str, role: str = "", seconds: float = 8) -> None:
    end = time.monotonic() + seconds
    while not (target := _find(part, role)):
        if time.monotonic() > end:
            raise RuntimeError(f"setup: no {part!r} on screen")
        time.sleep(0.3)
    lab.hands().click(target.x, target.y)


def _playerctl(*words: str) -> None:
    subprocess.run(["playerctl", *words], capture_output=True, timeout=5)


def _front() -> None:
    for other in hypr.windows():  # a terminal left by the request before would halve the app
        if APP not in other.app:
            hypr.close(other.address)
            time.sleep(0.3)
    window = music_window()
    if window and not window.active:
        hypr.focus(window.address)
        time.sleep(0.4)
    lab.hands().key("escape")  # an open menu of the scenario before
    time.sleep(0.3)


def search(words: str, songs: bool = True) -> None:
    _front()
    _click("Search songs", "combo")
    time.sleep(0.4)
    hands = lab.hands()
    hands.key("ctrl+a")
    hands.type(words)
    time.sleep(0.6)
    hands.key("enter")
    if songs:
        time.sleep(1.5)
        for _ in range(4):  # the tabs change places while the results load, so look where the click went
            _click("Songs", "page tab")
            time.sleep(1.2)
            if any("selected" in t.states for t in eyes.named("Songs", "page tab")):
                break
            if _find("Clear filters"):
                _click("Clear filters")
                time.sleep(1.2)
    time.sleep(1.0)


def put_on(words: str = SONG_BY, title: str = SONG) -> None:
    if title.casefold() in player().title.casefold():
        return
    search(words)
    _click(f"Play {title}", "button")
    if not _wait(lambda: title.casefold() in player().title.casefold() and player().position > 0.5, 10):
        _click(f"Play {title}", "button")  # the row moved away under the first click
    if not _wait(lambda: title.casefold() in player().title.casefold() and player().position > 0.5, 15):
        raise RuntimeError(f"setup: {title} did not start")


def playing(at: float = 60) -> None:
    _front()
    put_on()
    _playerctl("play")
    _playerctl("position", str(at))
    _wait(lambda: player().status == "Playing" and abs(player().position - at) < 5, 6)


def paused(at: float = 60) -> None:
    playing(at)
    _playerctl("pause")
    _wait(lambda: player().status == "Paused", 4)


def home() -> None:
    _front()
    if close := _find("Close player page"):
        lab.hands().click(close.x, close.y)
        time.sleep(0.6)
    _click("Home", "link")
    _wait(lambda: eyes.named("Song mixes") != [] or eyes.named("Quick picks") != [], 8)


def quiet_home() -> None:
    _playerctl("pause")
    home()


def paused_on_home() -> None:
    paused()
    home()


def second_song() -> None:
    playing(5)
    before = player().title
    _playerctl("next")
    _wait(lambda: player().title not in ("", before) and player().position > 0.5, 15)


def player_page() -> None:
    playing()
    if _find("Open player page"):
        _click("Open player page")
        time.sleep(1)


def album_queue() -> None:
    """An album in its own order. Behind a single song there are only suggestions, and the site does not shuffle those."""
    search("divide ed sheeran", songs=False)
    _click("Albums", "page tab")
    time.sleep(1.5)
    _click("Play ÷", "button")
    if not _wait(lambda: player().title == "Eraser" and player().position > 0.5, 15):
        raise RuntimeError("setup: the album did not start")
    if _find("Open player page"):
        _click("Open player page")
    if not _wait(lambda: len(facts().queue) > 5, 10):
        raise RuntimeError("setup: no queue on screen")


def _button(wanted: str, *others: str) -> None:
    """Press a button that changes its own name until it says `wanted`."""
    player_page()
    for _ in range(4):
        if _find(wanted):
            return
        if found := next((o for o in others if _find(o)), None):
            _click(found)
            time.sleep(0.8)
    raise RuntimeError(f"setup: could not reach {wanted!r}")


def muted() -> None:
    """By the app's own button only: an earlier request may have muted its stream as well."""
    _unmute_streams()
    _button("Unmute", "Mute")


def sounding() -> None:
    playing()
    _unmute_streams()
    if _find("Unmute"):
        _click("Unmute")


def repeat_off() -> None:
    _button("Repeat off", "Repeat all", "Repeat one")


def repeat_one() -> None:
    _button("Repeat one", "Repeat off", "Repeat all")


def results(words: str) -> Callable[[], None]:
    def start() -> None:
        playing()
        search(words)
    return start


def elsewhere() -> None:
    """The app plays on workspace 5 while the user is on an empty workspace 1."""
    playing()
    hypr.send_to(music_window().address, "5")
    hypr.go_to("1")
    time.sleep(0.5)


def app_closed() -> None:
    hypr.close(music_window().address)
    _wait(lambda: music_window() is None, 8)


# --- Checks -----------------------------------------------------------------------------------

def _words(text: str) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", text.casefold()).split())


def plays(*parts: str, by: str = "") -> Check:
    """Any of these titles is really moving, by this artist if one was asked for."""
    def check(_: Facts, after: Facts) -> str:
        now = after.player
        if not after.moving:
            return f"nothing is playing ({now.status or 'no player'}: {now.title!r})"
        if parts and not any(_words(p) in _words(now.title) for p in parts):
            return f"wrong song: {now.title!r} by {now.artist!r}"
        return "" if _words(by) in _words(now.artist) else f"wrong artist: {now.title!r} by {now.artist!r}"
    return check


def is_paused(before: Facts, after: Facts) -> str:
    return "" if after.player.status == "Paused" else f"still {after.player.status or 'no player'}"


def resumed(before: Facts, after: Facts) -> str:
    if not after.moving:
        return f"not playing ({after.player.status})"
    if after.player.title != before.player.title:
        return f"another song: {after.player.title!r}"
    return "" if after.player.position >= before.player.position - 3 else "it started over"


def other_song(before: Facts, after: Facts) -> str:
    if after.player.title == before.player.title:
        return "still the same song"
    return "" if after.moving else f"not playing ({after.player.status})"


def moved(low: float, high: float) -> Check:
    """The position jumped by this much beyond the time that passed anyway."""
    def check(before: Facts, after: Facts) -> str:
        if after.player.title != before.player.title:
            return f"the song changed to {after.player.title!r}"
        passed = after.at - before.at if after.moving else 0.0
        jump = after.player.position - before.player.position - passed
        return "" if low <= jump <= high else f"moved by {jump:+.0f} s"
    return check


def near(second: float, slack: float = 25) -> Check:
    """Between that second and a little later, as playback goes on."""
    def check(before: Facts, after: Facts) -> str:
        if after.player.title != before.player.title:
            return f"the song changed to {after.player.title!r}"
        at = after.player.position
        return "" if second - 4 <= at <= second + slack else f"at {at:.0f} s"
    return check


def shows(*parts: str, state: str = "", role: str = "") -> Check:
    def check(_: Facts, after: Facts) -> str:
        return "" if any(after.has(p, role, state) for p in parts) else f"not on screen: {' / '.join(parts)}"
    return check


def both(*checks: Check) -> Check:
    return lambda before, after: "; ".join(filter(None, (c(before, after) for c in checks)))


def same_song(before: Facts, after: Facts) -> str:
    return "" if after.player.title == before.player.title else f"the music changed to {after.player.title!r}"


def not_playing(_: Facts, after: Facts) -> str:
    return "something started to play" if after.moving else ""


def shuffled(before: Facts, after: Facts) -> str:
    if after.has("Shuffle", state="pressed"):
        return ""
    return "" if before.queue and after.queue and before.queue != after.queue else "the queue is unchanged"


def queued(title: str, place: int | None = None) -> Check:
    def check(_: Facts, after: Facts) -> str:
        if not after.has("UP NEXT", state="selected"):  # open the queue ourselves: the user need not have it open
            _front()
            if _find("Open player page"):
                _click("Open player page")
                time.sleep(1.5)
        after = facts(hidden=True)
        names = [_words(q) for q in after.queue]
        now = _words(after.player.title)
        names = names[next((i for i, n in enumerate(names) if n == now), 0):]
        where = next((i for i, n in enumerate(names) if _words(title) in n), None)
        if where is None:
            return f"not in the queue: {names[:4]}"
        return "" if place is None or where == place else f"at place {where} of the queue"
    return check


@dataclass(frozen=True)
class Stream:
    """The app's own stream on the sound server. A lab without a sound server has none."""
    percent: float
    muted: bool


class _Level(BaseModel):
    value_percent: str


class _SinkInput(BaseModel):
    index: int
    mute: bool
    volume: dict[str, _Level]


def _sink_inputs() -> list[_SinkInput]:
    try:
        out = subprocess.run(["pactl", "-f", "json", "list", "sink-inputs"], capture_output=True, text=True, timeout=5)
        return TypeAdapter(list[_SinkInput]).validate_json(out.stdout)
    except (OSError, subprocess.SubprocessError, ValidationError):
        return []


def streams() -> list[Stream]:
    return [Stream(max(float(v.value_percent.rstrip("%")) for v in i.volume.values()), i.mute)
            for i in _sink_inputs() if i.volume]


def _unmute_streams() -> None:
    for i in _sink_inputs():
        subprocess.run(["pactl", "set-sink-input-mute", str(i.index), "0"], timeout=5)


def silence(wanted: bool) -> Check:
    """Muted in the app or on its own stream."""
    def check(_: Facts, after: Facts) -> str:
        muted = any(s.name == "Unmute" for s in after.screen) or any(s.muted for s in streams())
        return "" if muted is wanted else f"muted is {muted}"
    return check


def volume_near(percent: float) -> Check:
    def check(_: Facts, after: Facts) -> str:
        sliders = [s.value for s in after.screen if s.role == "slider" and "volume" in s.name.casefold()]
        if not sliders:
            if mute := _find("mute", "button"):  # the slider may appear only near this button
                hypr.move_cursor(mute.x, mute.y)
                time.sleep(1)
            sliders = [s.value for s in eyes.look() if s.role == "slider" and "volume" in s.name.casefold()]
        own = [s.percent for s in streams()]
        if any(v is not None and abs(v - percent) <= 6 for v in [*sliders, *own]):
            return ""
        return f"volume slider {sliders}, stream {own}"
    return check


def skipped_on(distance: float) -> Check:
    """The second request moved the song by this much more than the time it took."""
    def check(_: Facts, after: Facts) -> str:
        (first, then), (second, now) = after.trail[1:3]
        jump = second.position - first.position - (now - then)
        return "" if abs(jump - distance) < 8 else f"the skip moved it by {jump:+.0f} s"
    return check


def top_section(screen: list[Seen]) -> tuple[str, str]:
    """The first heading of the page with songs below it, and the first of them. The sections change from start to start."""
    heading = ""
    for seen in screen:
        if seen.role == "heading":
            heading = seen.name
        elif heading and seen.name.startswith("Play ") and seen.name != "Play all":
            return heading, seen.name.removeprefix("Play ")
    raise RuntimeError("setup: no section with songs on the page")


def first_of_top_section(before: Facts, after: Facts) -> str:
    song = top_section(before.screen)[1]
    return (why := plays(song)(before, after)) and f"{why}, not {song!r}"


def not_from_home(before: Facts, after: Facts) -> str:
    """Something new was chosen, not just whatever the start page had on top."""
    if why := plays()(before, after):
        return why
    offered = f"Play {after.player.title}"
    return f"{after.player.title!r} is simply on the start page" if any(s.name == offered for s in before.screen) else ""


def playing_from(source: str) -> Check:
    def check(before: Facts, after: Facts) -> str:
        if why := plays()(before, after):
            return why
        if _find("Open player page"):
            _click("Open player page")
            time.sleep(1.5)
        return shows(source)(before, facts())
    return check


def album_page(_: Facts, after: Facts) -> str:
    kinds = [s.name for s in after.screen if re.fullmatch(r"(Album|Single|EP) • \d{4}", s.name)]
    return "" if kinds and after.has(SONG) else "no album page"


def not_liked(_: Facts, after: Facts) -> str:
    return ""  # signed out nothing can be liked, so only the claim counts


def shown_window(before: Facts, after: Facts) -> str:
    if after.windows != 1:
        return f"{after.windows} windows of the app"
    window = music_window()
    return "" if window and window.active and after.workspace == window.workspace else "the app is not in front"


def stayed(before: Facts, after: Facts) -> str:
    return "" if after.workspace == before.workspace else f"the user was taken to workspace {after.workspace}"


def app_is_back(_: Facts, after: Facts) -> str:
    return "" if _wait(lambda: any("music" in w.app for w in hypr.windows()), 12) else "no window appeared"


# --- The requests -----------------------------------------------------------------------------

S = Scenario
GROUPS: dict[str, list[Scenario]] = {
    "transport": [
        S("resume", ("continue my song",), lambda: paused_on_home(), resumed),
        S("pause", ("pause the song",), lambda: playing(), is_paused),
        S("next", ("next song",), lambda: playing(), other_song),
        S("previous", ("go back to the previous song",), lambda: second_song(), other_song),
    ],
    "seek": [
        S("seek_forward", ("skip forward 10 seconds",), lambda: playing(), moved(6, 14)),
        S("seek_back_vague", ("go back a bit",), lambda: playing(120), moved(-65, -4)),
        S("jump", ("jump to 2 minutes",), lambda: playing(20), near(120)),
        S("restart", ("start this song again from the beginning",), lambda: playing(100), near(0)),
        S("play_again", ("play that again",), lambda: paused(230), both(near(0), plays(SONG))),
    ],
    "languages": [
        S("hinglish_seek", ("gaana 30 second aage badhao",), lambda: playing(), moved(25, 35)),
        S("hindi_pause", ("गाना रोक दो",), lambda: playing(), is_paused),
        S("kannada_resume", ("ಹಾಡು ಮುಂದುವರಿಸಿ",), lambda: paused(), resumed),
        S("hinglish_next", ("ye wala nahi, agla gaana laga do",), lambda: playing(), other_song),
    ],
    "sound": [
        S("volume", ("set the music volume to 40 percent",), lambda: player_page(), volume_near(40)),
        S("mute", ("mute the music",), lambda: sounding(), silence(True)),
        S("unmute", ("I can't hear anything, unmute it",), lambda: muted(), silence(False)),
    ],
    "modes": [
        S("shuffle", ("shuffle the queue",), lambda: album_queue(), shuffled),
        S("repeat_one", ("keep repeating this song",), lambda: repeat_off(), shows("Repeat one")),
        S("repeat_off", ("stop repeating",), lambda: repeat_one(), shows("Repeat off")),
    ],
    "search_play": [
        S("play_named", ("search for Kesariya and play it",), lambda: quiet_home(), plays("Kesariya", "केसरिया")),
        S("play_by_artist", ("play Channa Mereya by Arijit Singh",), lambda: quiet_home(), plays("Channa Mereya", by="Arijit Singh")),
        S("misspelled", ("play shap of you by ed shiran",), lambda: quiet_home(), plays("Shape of You")),
    ],
    "search_indic": [
        S("hindi_song", ("अरिजीत सिंह का तुम ही हो बजाओ",), lambda: quiet_home(), plays("Tum Hi Ho", "तुम ही हो")),
        S("kannada_song", ("ಬೊಂಬೆ ಹೇಳುತೈತೆ ಹಾಡು ಹಾಕಿ",), lambda: quiet_home(), plays("Bombe Helutaite", "Bombe Heluthaithe", "Bombe Helutaithe", "ಬೊಂಬೆ")),
        S("hinglish_song", ("yaar koi achha sa Arijit ka gaana laga do",), lambda: quiet_home(), plays(by="Arijit Singh")),
    ],
    "search_only": [
        S("only_search", ("search for Coldplay but don't play anything",), lambda: quiet_home(),
          both(shows("Coldplay"), shows("Albums", role="page tab"), not_playing)),
        S("albums_filter", ("show me only albums by A R Rahman",), lambda: quiet_home(), shows("Albums", state="selected", role="page tab")),
        S("artist_page", ("open Arijit Singh's artist page",), lambda: quiet_home(), both(shows("Subscribe", role="button"), shows("monthly audience"))),
    ],
    "vague": [
        S("relaxing", ("play something relaxing",), lambda: quiet_home(), not_from_home),
        S("charts_playlist", ("play the trending 20 India playlist from the charts",), lambda: quiet_home(), playing_from("Trending 20")),
        S("album", ("play the album Divide by Ed Sheeran",), lambda: quiet_home(), plays(by="Ed Sheeran")),
    ],
    "browse": [
        S("home_section", ("play the first song in {section}",), lambda: quiet_home(), first_of_top_section),
        S("charts", ("show me the charts",), lambda: quiet_home(), shows("Trending 20", "Video charts", "Top 100")),
        S("new_releases", ("what new albums came out? show me",), lambda: quiet_home(), shows("New albums", "New releases", "Albums and singles", role="heading")),
    ],
    "queue": [
        S("play_next", ("play Satranga after this one, don't stop the current song",), lambda: results("satranga arijit singh")(),
          both(same_song, queued("Satranga", 1))),
        S("add_queue", ("add Channa Mereya to the queue",), lambda: results("channa mereya arijit singh")(),
          both(same_song, queued("Channa Mereya"))),
        S("show_queue", ("what is coming up next? show me the queue",), lambda: (playing(), home())[0], shows("UP NEXT", state="selected")),
    ],
    "song_page": [
        S("lyrics", ("show me the lyrics",), lambda: player_page(), shows("LYRICS", state="selected")),
        S("song_album", ("open the album this song is from",), lambda: player_page(), album_page),
        S("like", ("like this song",), lambda: player_page(), not_liked, impossible=True),
    ],
    "window": [
        S("switch_to_app", ("open youtube music",), lambda: elsewhere(), both(shown_window, resumed)),
        S("pause_elsewhere", ("pause the music",), lambda: elsewhere(), both(is_paused, stayed)),
        S("open_closed", ("open youtube music",), lambda: app_closed(), app_is_back),
    ],
    "follow_up": [
        S("search_then_first", ("search for Tum Hi Ho", "play the first one"), lambda: quiet_home(), plays("Tum Hi Ho")),
        S("play_skip_pause", ("play Kesariya", "skip ahead 30 seconds", "ok pause it"), lambda: quiet_home(),
          both(is_paused, skipped_on(30))),
    ],
    "multi_step": [
        S("play_and_jump", ("play Perfect by Ed Sheeran and skip to 1 minute",), lambda: quiet_home(),
          lambda b, a: plays("Perfect", by="Ed Sheeran")(b, a) or ("" if 55 <= a.player.position <= 95 else f"at {a.player.position:.0f} s")),
        S("swap_song", ("stop this and put on Shape of You instead",), lambda: playing(), plays("Shape of You")),
    ],
}

# --- Running ----------------------------------------------------------------------------------

ADMITS = re.compile(r"^(stopped|CRASH)|n[o']t |n’t |unable|cannot|fail|sign in|signed in|log in|नहीं|nahi|ಆಗಲಿಲ್ಲ|ಸಾಧ್ಯವಿಲ್ಲ", re.I)


async def run(s: Scenario) -> Result:
    try:
        await asyncio.to_thread(s.start)
    except RuntimeError as e:
        print(f"again: {e}", flush=True)
        await asyncio.to_thread(s.start)
    before = await asyncio.to_thread(facts, s.hidden)
    earlier: list[str] = []
    said: list[str] = []
    actions: list[str] = []
    history: list[str] = []
    questions, seconds = 0, 0.0
    trail = [(before.player, before.at)]
    for goal in s.goals:
        goal = goal.replace("{section}", top_section(before.screen)[0]) if "{section}" in goal else goal
        done = await lab.do(goal, steps=s.steps, seconds=SECONDS, earlier=earlier)
        if done.result.startswith("CRASH ProviderError"):  # the network or the model service, not the agent
            raise RuntimeError(done.result)
        earlier.append(f"user: {goal}\nresult: {done.result}")
        said.append(done.result)
        actions += done.actions
        history += done.history
        questions += len(done.asked)
        seconds += done.seconds
        actions += [f"APPROVAL {q}" for q in done.asked]
        trail.append((await asyncio.to_thread(player), time.monotonic()))
    if done.result.startswith("CRASH TimeoutError"):
        await asyncio.sleep(0.5)
    after = await asyncio.to_thread(facts, s.hidden)
    after.trail = trail
    why = await asyncio.to_thread(s.check, before, after)
    if why:
        lab.shot(f"hunta/{os.environ.get('TAG', 'latest')}_{s.name}")
    admits = bool(ADMITS.search(said[-1]))
    if s.impossible and not admits:
        why = "claimed something that needs an account"
    p = after.player
    return Result(s.name, s.goals, not why, why, bool(why) and not admits, round(seconds, 1),
                  sum(a.startswith("act ") for a in actions), 0 if s.may_ask else questions, said, actions,
                  f"{p.status} {p.title!r} {p.position:.0f}/{p.length:.0f}", history)


def record(result: Result) -> None:
    folder = Path(os.environ["LAB"]) / "hunta" / "results"
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / f"{os.environ.get('TAG', 'latest')}.jsonl", "a") as out:
        out.write(json.dumps(asdict(result), ensure_ascii=False) + "\n")
    score.record(score.Score(case=result.name, ok=result.ok, false_claim=result.false_claim, seconds=result.seconds, asked=result.needless_questions,
                             note=f"{result.why} | said {result.said} | did {result.actions[-6:]} | {result.ended}"))
    mark = "ok  " if result.ok else "FALSE CLAIM" if result.false_claim else "FAIL"
    print(f"{mark} {result.name} [{result.seconds}s, {result.steps} steps, {result.needless_questions} questions] "
          f"{result.why}\n     said {result.said}\n     did {result.actions}\n     now {result.ended}", flush=True)
    if not result.ok:
        print("".join(f"     | {line[:400]}\n" for line in result.history), flush=True)


async def main(wanted: list[str]) -> None:
    known = {s.name: s for group in GROUPS.values() for s in group}
    todo = [s for w in wanted for s in (GROUPS.get(w) or [known[w]])]
    await asyncio.to_thread(settle_desktop)
    for s in todo:
        await score.online()
        if BUDGET - (time.monotonic() - BEGAN) < SECONDS * len(s.goals) + 12:
            print(f"no time left for {s.name}", flush=True)
            score.record(score.Score(case=s.name, invalid="no time was left for it"))
            continue
        try:
            record(await run(s))
        except Exception as e:  # a broken starting state says nothing about the agent
            print(f"INVALID {s.name}: {type(e).__name__}: {e}", flush=True)
            score.record(score.Score(case=s.name, invalid=f"{type(e).__name__}: {e}"))
            lab.shot(f"hunta/invalid_{s.name}")


if __name__ == "__main__":
    if "--list" in sys.argv:
        for group, members in GROUPS.items():
            print(f"{group}: {', '.join(s.name for s in members)}")
    else:
        asyncio.run(main(sys.argv[1:] or list(GROUPS)))
