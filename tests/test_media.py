from contextlib import nullcontext
from dataclasses import dataclass, field, replace

import pytest

from hyperdive import media, sound
from hyperdive.media import Media, MediaAction, Reading, app_name, clean, parse, reading
from hyperdive.sound import Stream


@dataclass
class Player:
    """A pretend player. The flags are bad habits seen in real ones."""
    now: Reading
    tracks: list[str] = field(default_factory=lambda: ["One", "Two"])
    index: int = 0
    ignores: tuple[str, ...] = ()  # accepts these and does nothing
    seek_step: float | None = None  # moves by its own step, whatever was asked
    frozen: bool = False           # reports an old position for ever
    restarts: bool = True          # "previous" goes to the start of the track first
    gap: float = 0.0               # off the bus between two tracks
    real: float = 0.0
    away_until: float = -1.0
    seeked: float | None = None


class Mixer:
    """A pretend sound server."""
    def __init__(self, *streams: Stream) -> None:
        self.found = {s.index: s for s in streams}
        self.deaf = False
        self.looks = 0

    def streams(self, process, patience=1.0):
        self.looks += 1
        if self.deaf:
            raise RuntimeError("the sound server does not answer")
        return [s for s in self.found.values() if s.process == process]

    def set_volume(self, stream, volume):
        self.found[stream.index] = replace(self.found[stream.index], levels=(round(volume * sound.FULL),))

    def set_mute(self, stream, muted):
        self.found[stream.index] = replace(self.found[stream.index], muted=muted)


class Bus:
    def __init__(self, **players: Player) -> None:
        self.players = players
        self.time = 100.0
        self.news: list[str] = []
        self.calls: list[str] = []
        self.dead: set[str] = set()
        self.reads: list[str] = []
        self.sound = Mixer()
        for p in players.values():
            p.real = p.now.position or 0.0

    def media(self) -> Media:
        return Media(lambda: nullcontext(self), lambda: self.time, self.sound)

    def tick(self, seconds: float) -> None:
        self.time += seconds
        for p in self.players.values():
            if p.now.status == "playing" and p.now.rate:
                p.real += seconds

    def names(self) -> list[str]:
        return [n for n, p in self.players.items() if self.time >= p.away_until]

    def read(self, names, timeout):
        self.reads += names
        if self.dead & set(names):
            self.tick(timeout)
        return [self._state(n) if n in self.names() and n not in self.dead else None for n in names]

    def _state(self, name: str) -> Reading:
        p = self.players[name]
        return p.now if p.frozen or p.now.raw is None else replace(p.now, raw=p.real)

    def call(self, name, method, *args):
        p = self.players[name]
        p.seeked = None
        self.calls.append(method)
        if method in p.ignores:
            return
        match method:
            case "Play": p.now = replace(p.now, status="playing")
            case "Pause": p.now = replace(p.now, status="paused")
            case "Stop": p.now = replace(p.now, status="stopped")
            case "SetPosition": self._jump(p, args[1])
            case "Seek": self._jump(p, p.real + (args[0] if p.seek_step is None else p.seek_step))
            case "Next": self._go(p, p.index + 1)
            case "Previous":
                if p.restarts and p.real > 3:
                    self._jump(p, 0)
                else:
                    self._go(p, p.index - 1)

    def _jump(self, p: Player, to: float) -> None:
        p.real = p.seeked = to

    def _go(self, p: Player, index: int) -> None:
        if 0 <= index < len(p.tracks):
            p.index, p.real = index, 0.0
            p.away_until = self.time + p.gap
            p.now = replace(p.now, title=p.tracks[index])

    def set(self, name, prop, value):
        p = self.players[name]
        self.calls.append(f"{prop}={value}")
        if prop not in p.ignores:
            field_name = {"Volume": "volume", "Shuffle": "shuffle", "LoopStatus": "repeat"}[prop]
            p.now = replace(p.now, **{field_name: media.LOOPS[value] if prop == "LoopStatus" else value})

    def wait(self, seconds): self.tick(seconds)
    def seeked(self, name): return self.players[name].seeked

    def active(self):
        news, self.news = self.news, []
        return news


def state(name="a", **kw) -> Reading:
    facts = dict(name=name, owner=":" + name, app=name.title(), aliases=name, status="playing", title="One", artist="Me",
                 track="/t", position=60.0, length=200.0, volume=0.5)
    facts |= kw
    return Reading(**facts, raw=facts["position"])


def one(**kw) -> tuple[Bus, Media]:
    habits = {k: kw.pop(k) for k in list(kw) if k in Player.__dataclass_fields__}
    bus = Bus(a=Player(state(**kw), **habits))
    return bus, bus.media()


# ---- words

@pytest.mark.parametrize("text, action", [
    ("play", MediaAction("play")), ("Resume", MediaAction("play")), ("seek +10", MediaAction("seek", 10, True)),
    ("seek -10", MediaAction("seek", -10, True)), ("seek 1:30", MediaAction("seek", 90)),
    ("seek 1:02:03", MediaAction("seek", 3723)), ("seek +1:00", MediaAction("seek", 60, True)),
    ("volume 40", MediaAction("volume", 0.4)), ("volume +10", MediaAction("volume", 0.1, True)),
    ("volume -10%", MediaAction("volume", -0.1, True)), ("shuffle on", MediaAction("shuffle", setting="on")),
    ("repeat one", MediaAction("repeat", setting="one")), ("pause in YouTube Music", MediaAction("pause", app="YouTube Music")),
    ("shuffle on on Spotify", MediaAction("shuffle", setting="on", app="Spotify")),
    ("seek +10 in mpv", MediaAction("seek", 10, True, app="mpv"))])
def test_parse(text, action):
    assert parse(text) == action


@pytest.mark.parametrize("text", ["", "dance", "seek", "seek ten", "volume", "volume 140", "shuffle", "shuffle on Spotify",
                                  "repeat", "repeat two", "play Kesariya", "play Kesariya on Spotify", "next 3"])
def test_parse_refuses(text):
    with pytest.raises(ValueError):
        parse(text)


def test_titles_cannot_fake_our_layout():
    assert clean('a"\nWINDOWS\u202e w1\x00 b') == "a' WINDOWS w1 b"
    assert clean("ക്\u200dഷ") == "ക്\u200dഷ"
    assert len(clean("x" * 5000)) == 80


# ---- reading

def test_reading_survives_wrong_types():
    r = reading("p", ":1", app_name("p", {}), {"PlaybackStatus": 5, "Metadata": {"xesam:artist": "Solo", "xesam:title": None,
                "mpris:length": "2000000", "mpris:trackid": 7}, "Position": None, "Volume": "loud", "Shuffle": 1})
    assert (r.status, r.artist, r.title, r.length, r.track, r.position, r.volume, r.shuffle) == (
        "stopped", "Solo", "", 2.0, "", None, None, None)
    assert reading("p", ":1", app_name("p", {}), {}).repeat is None  # Chromium leaves it out
    assert reading("p", ":1", app_name("p", {}), {"LoopStatus": "None"}).repeat == "off"
    assert reading("p", ":1", app_name("p", {}), {"Metadata": "x", "CanControl": False}).can_seek is False


def test_app_names():
    assert app_name("chromium.instance7", {"Identity": "com.github.th_ch.youtube_music"}).app == "Youtube Music"
    assert app_name("mpv", {"Identity": "mpv Media Player"}).app == "mpv Media Player"
    assert app_name("vlc.instance3", {}).app == "vlc"


def test_nothing_loaded():
    m = Bus().media()
    assert m.players() == [] and m.describe() == ""
    with pytest.raises(RuntimeError, match="no app has any media loaded"):
        m.control(parse("play"))


def test_describe():
    bus, m = one(shuffle=False, repeat="all")
    assert m.describe() == 'playing "One" by "Me" at 1:00 of 3:20 in A, volume 50%, shuffle off, repeat all'


def test_empty_stopped_player_is_not_described():
    assert one(status="stopped", title="")[1].describe() == ""


def test_describe_never_fails(monkeypatch):
    def broken():
        raise RuntimeError("no bus")
    monkeypatch.setattr(media, "_media", Media(broken))
    assert media.describe() == ""


def test_most_relevant_first():
    bus = Bus(a=Player(state("a", status="paused")), b=Player(state("b", status="paused")),
              c=Player(state("c", status="stopped")), playerctld=Player(state("playerctld")))
    m = bus.media()
    bus.news = [":b", ":a"]
    assert [p.player for p in m.players()] == ["a", "b", "c"]
    bus.news = [":b"]
    assert [p.player for p in m.players()] == ["b", "a", "c"]
    bus.players["c"].now = state("c")
    assert [p.player for p in m.players()] == ["c", "b", "a"]


def test_one_player_under_two_names_is_listed_once():
    bus = Bus(**{"vlc.instance1": Player(state("vlc.instance1", process=9)), "vlc": Player(state("vlc", process=9))})
    assert [p.player for p in bus.media().players()] == ["vlc"]


def test_silent_player_does_not_slow_every_look():
    bus = Bus(a=Player(state("a")), b=Player(state("b")))
    m = bus.media()
    bus.dead.add("b")
    m.players(), m.players()
    assert bus.reads.count("b") == 1
    bus.dead.clear()
    bus.tick(media.SKIP + 1)
    assert len(m.players()) == 2


def test_frozen_position_is_filled_in():
    bus, m = one(frozen=True)
    m.players()
    bus.tick(5)
    assert m.players()[0].position == 65
    bus.players["a"].now = replace(bus.players["a"].now, status="paused")
    m.players()
    bus.tick(5)
    assert m.players()[0].position == 60


def test_player_that_never_tells_its_position():
    bus, m = one(frozen=True, position=0.0)
    m.players()
    bus.tick(5)
    assert m.players()[0].position is None


# ---- acting

def test_play_and_pause():
    bus, m = one()
    assert m.control(parse("pause")) == 'paused: "One" by "Me" at 1:00 of 3:20 in A'
    assert "it was not playing" in m.control(parse("pause"))
    assert bus.calls == ["Pause"]
    assert m.control(parse("play")).startswith("playing")
    assert m.control(parse("toggle")).startswith("paused")


@pytest.mark.parametrize("what, habit", [("pause", "Pause"), ("stop", "Stop"), ("next", "Next")])
def test_accepting_is_not_doing(what, habit):
    with pytest.raises(RuntimeError):
        one(ignores=(habit,), can_pause=what != "stop")[1].control(parse(what))


def test_stop_can_be_resumed():
    bus, m = one()
    assert m.control(parse("stop")).startswith("paused")
    assert bus.calls == ["Pause"]
    assert one(can_pause=False)[1].control(parse("stop")).startswith("stopped")


def test_play_that_does_nothing():
    with pytest.raises(RuntimeError, match="still paused"):
        one(status="paused", ignores=("Play",))[1].control(parse("play"))


@pytest.mark.parametrize("text, place", [("seek +10", 70), ("seek -10", 50), ("seek 1:30", 90), ("seek -100", 0),
                                         ("seek +500", 199), ("restart", 0), ("seek +2", 62)])
def test_seek(text, place):
    bus, m = one()
    m.control(parse(text))
    assert bus.players["a"].real == pytest.approx(place, abs=0.3)


def test_seek_beyond_the_end_is_refused():
    with pytest.raises(RuntimeError, match="only 3:20 long"):
        one()[1].control(parse("seek 5:00"))


@pytest.mark.parametrize("text", ["seek +10", "seek +2", "seek -10", "seek 1:30"])
def test_seek_that_does_nothing_is_noticed(text):
    with pytest.raises(RuntimeError, match="was asked to go to"):
        one(ignores=("SetPosition", "Seek"))[1].control(parse(text))


def test_absolute_seek_is_preferred_and_relative_is_the_fallback():
    bus, m = one(seek_step=5)
    m.control(parse("seek +10"))
    assert bus.calls == ["SetPosition"]
    bus, m = one(ignores=("SetPosition",))
    m.control(parse("seek +10"))
    assert bus.calls == ["SetPosition", "Seek"]
    bus, m = one(track="")
    m.control(parse("seek 1:30"))
    assert bus.calls == ["Seek"]


def test_seek_in_a_player_with_a_frozen_position():
    bus, m = one(frozen=True)
    assert "at 1:30" in m.control(parse("seek 1:30"))
    bus.tick(5)
    assert m.players()[0].position == pytest.approx(95, abs=0.5)


def test_restart_also_plays():
    bus, m = one(status="paused")
    assert m.control(parse("restart")).startswith("playing")


def test_next():
    assert '"Two"' in one()[1].control(parse("next"))
    assert "closed" in str(pytest.raises(RuntimeError, one(gap=99.0)[1].control, parse("next")).value)
    with pytest.raises(RuntimeError, match="no next"):
        one(can_next=False)[1].control(parse("next"))


def test_next_while_the_player_leaves_the_bus():
    assert '"Two"' in one(gap=2.5)[1].control(parse("next"))


def test_action_between_two_tracks_waits():
    bus, m = one()
    m.players()
    bus.players["a"].away_until = bus.time + 1
    assert m.control(parse("pause")).startswith("paused")


def test_previous_really_goes_back():
    bus, m = one(title="Two", index=1)
    assert '"One"' in m.control(parse("previous"))
    assert bus.calls == ["Previous", "Previous"]


def test_previous_on_the_first_track():
    assert "no earlier track" in one()[1].control(parse("previous"))
    with pytest.raises(RuntimeError, match="first one"):
        one(position=1.0)[1].control(parse("previous"))


def test_volume_and_mute():
    bus, m = one()
    volume = lambda: bus.players["a"].now.volume
    m.control(parse("volume 40"))
    assert volume() == pytest.approx(0.4)
    m.control(parse("volume +10"))
    m.control(parse("mute"))
    assert volume() == 0
    m.control(parse("mute"))
    assert m.control(parse("unmute")) == "volume of A is now 50%"
    m.control(parse("volume +90"))
    assert volume() == 1


def pretender(*streams: Stream, **kw) -> tuple[Bus, Media]:
    """A player that says 100% and ignores every change."""
    bus, m = one(volume=1.0, process=7, ignores=("Volume",), **kw)
    bus.sound = m.sound = Mixer(*streams)
    return bus, m


FULL = (sound.FULL,)


def test_pretended_volume_is_changed_on_the_apps_own_streams():
    bus, m = pretender(Stream(1, 7, FULL, False), Stream(2, 8, FULL, False), Stream(3, 7, FULL, False))
    heard = lambda: [(round(s.volume, 2), s.muted) for s in bus.sound.found.values()]
    assert m.control(parse("volume 40")) == "volume of A is now 40%"
    assert heard() == [(0.4, False), (1, False), (0.4, False)]
    assert m.control(parse("volume +10")) == "volume of A is now 50%"
    assert m.control(parse("mute")) == "A is now muted"
    assert heard() == [(0.5, True), (1, False), (0.5, True)]
    assert m.players()[0].volume == 0
    assert m.control(parse("unmute")) == "volume of A is now 50%"
    assert "volume 50%" in m.describe()


def test_a_player_without_volume_uses_its_streams_too():
    bus, m = one(volume=None, process=7)
    bus.sound = m.sound = Mixer(Stream(1, 7, FULL, False))
    m.control(parse("mute"))
    assert bus.sound.found[1].muted and bus.calls == []


@pytest.mark.parametrize("text", ["volume 40", "volume 100", "mute", "unmute"])
def test_no_sound_to_change(text):
    bus, m = pretender(Stream(2, 8, FULL, False))
    with pytest.raises(RuntimeError, match="not sending any sound"):
        m.control(parse(text))
    assert m.players()[0].volume is None


def test_sound_that_does_not_change_is_noticed(monkeypatch):
    bus, m = pretender(Stream(1, 7, FULL, False))
    monkeypatch.setattr(bus.sound, "set_volume", lambda stream, volume: None)
    with pytest.raises(RuntimeError, match="did not change"):
        m.control(parse("volume 40"))


def test_looking_asks_the_sound_server_only_when_needed():
    bus, m = one()
    m.describe()
    assert bus.sound.looks == 0
    bus, m = pretender()
    with pytest.raises(RuntimeError):
        m.control(parse("mute"))
    bus.sound.deaf, bus.sound.looks = True, 0
    m.describe(), m.describe()
    assert bus.sound.looks == 1
    bus.tick(media.SKIP + 1)
    m.describe()
    assert bus.sound.looks == 2


def test_helpers_belong_to_the_app_and_programs_it_started_do_not(monkeypatch):
    parents = {30: 20, 20: 10, 40: 10, 50: 1, 10: 1}
    names = {10: "browser", 20: "browser", 30: "browser", 40: "mpv", 50: "browser"}
    monkeypatch.setattr(sound, "_parent", lambda p: parents.get(p, 0))
    monkeypatch.setattr(sound, "_same_program", lambda a, b: names[a] == names[b])
    assert [p for p in names if sound._same_app(p, 10)] == [10, 20, 30]
    assert not sound._same_app(0, 10) and not sound._same_app(10, 0)


def test_shuffle_and_repeat():
    bus, m = one(shuffle=False, repeat="off")
    assert m.control(parse("shuffle on")) == "shuffle is now on in A"
    assert m.control(parse("repeat all")) == "repeat is now all in A"
    for text in ("shuffle on", "repeat one"):
        with pytest.raises(RuntimeError, match="does not let others change"):
            one()[1].control(parse(text))


def test_naming_an_app():
    bus = Bus(a=Player(state("a")), chromium=Player(state("chromium", app="Youtube Music", status="paused")))
    m = bus.media()
    m.control(parse("play in youtube-music"))
    assert bus.players["chromium"].now.status == "playing"
    before = bus.time
    with pytest.raises(RuntimeError, match="no media player called Spotify; there is"):
        m.control(parse("play in Spotify"))
    assert bus.time == before  # nothing by that name was here lately, so there is no point in waiting
