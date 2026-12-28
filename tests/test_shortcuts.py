"""The user's own keys: against a real tmux that is not theirs, and settings files as people write them."""
from dataclasses import replace
import asyncio
import os
import pty
import shutil
import subprocess
import time

import pytest

from hyperdive.agent import Agent, in_terminal
from hyperdive.hands import DryHands
from hyperdive.outcome import Senses
from hyperdive import files, guard, heard, shortcuts, terminal as place, tmux
from hyperdive.commands import parse_line
from hyperdive.screen import Screen
from hyperdive.types import ProviderError, Window

KEYS = 'set -g prefix C-a\nunbind C-b\nunbind %\nbind | split-window -h\nbind \\" split-window -v\nbind g switch-client -T go\nbind -T go w new-window -n made\nbind -n M-Right next-window\n'


def until(ready):
    end = time.monotonic() + 5
    while not ready() and time.monotonic() < end:
        time.sleep(0.05)
    return ready()


@pytest.fixture
def terminal(tmp_path, monkeypatch):
    if not shutil.which("tmux"):
        pytest.skip("needs tmux")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("TMUX_TMPDIR", str(tmp_path))  # a server of its own
    monkeypatch.delenv("TMUX", raising=False)
    (tmp_path / "conf").write_text(KEYS)
    ours, theirs = pty.openpty()
    shown = subprocess.Popen(["tmux", "-f", str(tmp_path / "conf"), "new-session", "-s", "work", "-n", "first", "sleep 60"], stdin=theirs, stdout=theirs,
                             stderr=theirs, env=os.environ | {"TERM": "xterm-256color"}, start_new_session=True)
    window = Window("0x1", "com.mitchellh.ghostty", "tmux", os.getpid(), 0, 0, 800, 600, active=True)
    assert until(lambda: tmux.client(window))
    yield window, lambda typed: os.write(ours, typed)
    subprocess.run(["tmux", "kill-server"], check=False)
    shown.wait(5)
    os.close(ours), os.close(theirs)


def test_the_users_keys_are_known_and_work(terminal, monkeypatch):
    window, press = terminal
    said = shortcuts.told(window)
    assert "key ctrl+a shift+\\: split-window -h" in said and "key ctrl+a shift+': split-window -v" in said
    assert "key ctrl+a g w: new-window -n made" in said and "key alt+right: next-window" in said
    assert "ctrl+b" not in said and "shift+5" not in said and "“first” (in front, pane 0 of 1)" in said
    shown = tmux.client(window)
    before = tmux.state(shown)
    press(b"\x01gw")
    assert until(lambda: tmux.state(shown) != before) and "“made” (in front" in tmux.state(shown)
    subprocess.run(["tmux", "set", "-g", "prefix", "C-s"], check=True)  # changed while we run
    monkeypatch.setattr(tmux, "FRESH", 0.0)
    assert "key ctrl+s g w: new-window" in shortcuts.told(window) and "key ctrl+a g" not in shortcuts.told(window)


def test_a_prefix_and_its_key_are_asked_about_once_and_only_in_a_terminal(terminal):
    window, _ = terminal
    cmd = parse_line("key ctrl+a g w")
    asked = guard.rules(cmd, Screen([window], []), [], "new tmux window")
    assert asked.action == "ask" and "new-window" in asked.why
    assert not asyncio.run(guard.irreversible(cmd, Screen([window], []), None))  # so not even asked about in automatic mode
    assert asyncio.run(guard.irreversible(parse_line("key ctrl+a x"), Screen([window], []), None))  # it ends a pane
    assert asyncio.run(guard.irreversible(parse_line("key enter"), Screen([window], []), None))
    editor = Window("0x2", "org.gnome.TextEditor", "t", 1, 0, 0, 800, 600, active=True)
    assert guard.rules(cmd, Screen([editor], []), [], "").action == "deny"
    assert parse_line("key ctrl + s").arg == "ctrl+s"
    assert not shortcuts.told(Window("0x3", "kitty", "sh", 1, 0, 0, 1, 1, active=True))


@pytest.mark.parametrize("goal, says, made, questions", [
    ("open a new tmux tab", (0.04, 0.96), 1, 0),
    ("open two tmux tabs", (0.9, 0.5), 2, 0),
    ("open a new tmux tab", None, 1, 1),  # nobody can tell, so the user is asked, also in automatic mode
])
@pytest.mark.parametrize("plan", ["key ctrl+a g w\nkey ctrl+a g w", "key ctrl+a g w\nlook"])
def test_a_planner_that_presses_it_again_and_again_opens_no_more_than_asked_for(terminal, goal, says, made, questions, plan):
    window, press = terminal

    class Hands(DryHands):
        def key(self, combo): press(b"\x01gw")

    class Insists:
        looks = 0

        async def stream(self, messages):
            self.looks += 1
            yield plan if made == 1 or tmux.state(tmux.client(window)).count("“made”") < made else "done"

        async def judge(self, state, questions):
            if "Keyboard shortcut" in state and says is None:
                raise ProviderError("down")
            return list(says) if "Keyboard shortcut" in state else [0.0] * len(questions)

    asked = []

    async def confirm(label, why):
        asked.append(why)
        return False

    async def reply(question): return ""
    model = Insists()
    run = Agent(model, model, Hands(), lambda *_: None, confirm, reply, see=lambda: Screen([window], []), active=lambda: "0x1", auto=True)
    asyncio.run(asyncio.wait_for(run.run(goal), 25))
    assert tmux.state(tmux.client(window)).count("“made”") == made
    assert len(asked) == questions and all("done already" in why for why in asked)


ZED = """// mine
[{"context": "Editor && vim_mode == normal", "bindings": {
   "space g P": "git::Push", // a comment
   "ctrl-shift-x": ["pane::CloseActiveItem", {"a": 1}],
}},]"""
CODE = '[{"key": "ctrl+k ctrl+t", "command": "selectTheme", "when": "editorFocus"}, /* no */ {"key": "alt+up", "command": "-old"},]'


@pytest.mark.parametrize("app, file, text, press, does", [
    ("dev.zed.Zed", "zed/keymap.json", ZED, "space g shift+p", "git::Push"),
    ("Code", "Code/User/keybindings.json", CODE, "ctrl+k ctrl+t", "selectTheme"),
    ("cursor", "Cursor/User/keybindings.json", CODE, "ctrl+k ctrl+t", "selectTheme"),
    ("kitty", "kitty/kitty.conf", "kitty_mod ctrl+alt\nmap kitty_mod+t>n new_tab\n", "ctrl+alt+t n", "new_tab"),
])
def test_other_programs_tell_theirs_too(tmp_path, monkeypatch, app, file, text, press, does):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("TMUX_TMPDIR", str(tmp_path))
    (tmp_path / file).parent.mkdir(parents=True)
    (tmp_path / file).write_text(text)
    window = Window("0x1", app, "t", 1, 0, 0, 800, 600, active=True)
    assert f"key {press}: {does}" in shortcuts.told(window)
    asked = guard.rules(parse_line(f"key {press}"), Screen([window], []), [], "")
    assert asked.action == "ask" and does in asked.why
    assert not shortcuts.told(Window("0x2", "org.gnome.TextEditor", "t", 1, 0, 0, 800, 600, active=True))


def test_a_program_can_be_added_without_code(terminal, tmp_path):
    window, _ = terminal
    (tmp_path / "keys").write_text("# mine\nC-x>s = save\nF5 = run it\n")
    (tmp_path / "hyper-dive").mkdir()
    (tmp_path / "hyper-dive/shortcuts.toml").write_text(f"""
[Sleeper]
runs = "sleep"
file = "{tmp_path}/keys"
line = '^(?P<keys>[^#]\\S*) = (?P<does>.+)$'
between = ">"
[Broken]
runs = "sleep"
line = "nothing"
[Other]
window = "gimp"
command = ["echo", "ctrl+q quit"]
line = "(?P<keys>\\\\S+) (?P<does>.+)"
prefix = "alt+a"
""")
    said = shortcuts.told(window)  # it runs inside tmux, whose keys are told as well
    assert "KEYS OF Sleeper" in said and "key ctrl+x s: save" in said and "key f5: run it" in said and "KEYS OF tmux" in said
    assert "Broken" not in said and "Other" not in said
    assert "key alt+a ctrl+q: quit" in shortcuts.told(Window("0x4", "Gimp", "t", 1, 0, 0, 1, 1, active=True))


def test_what_was_said_in_a_terminal_is_said_once(terminal):
    window, press = terminal
    subprocess.run(["tmux", "new-session", "-d", "-s", "other", "-n", "chat", "while read -r line; do echo got $line; done"], check=True)

    class Hands(DryHands):
        def type(self, text, terminal=False): press(text.encode())
        def key(self, combo): press(b"\r")

    class Insists:
        async def stream(self, messages):
            yield "go other:0\ntype hello there\nkey enter\nlook"

        async def judge(self, state, questions):  # never sure that all is done
            return [0.0] * len(questions)

    async def yes(*_): return True
    run = Agent(Insists(), Insists(), Hands(), lambda *_: None, yes, yes, see=lambda: Screen([window], []), active=lambda: "0x1", auto=True)
    assert "go other:0    (chat" in shortcuts.told(window)
    said = asyncio.run(asyncio.wait_for(run.run("say hello there to the chat in the other session"), 25))
    shown = subprocess.run(["tmux", "capture-pane", "-p", "-t", "other:0"], capture_output=True, text=True).stdout
    assert shown.count("got hello there") == 1 and "typed and entered" in said


def test_a_program_in_a_terminal_is_found_from_elsewhere_and_by_a_misheard_name(terminal):
    window, press = terminal
    subprocess.run(["tmux", "new-session", "-d", "-s", "other", "-n", "claude", "while read -r line; do echo got $line; done"], check=True)
    chat, front, told = Window("0x9", "browser", "Claude", 2, 0, 0, 1, 1), ["0x9"], []

    class Hands(DryHands):
        def focus(self, address): front[0] = address
        def type(self, text, terminal=False): press(text.encode()) if terminal else told.append("typed in the wrong place")
        def key(self, combo): press(b"\r")

    class Model:
        async def stream(self, messages):
            told.append(messages[-1].content)
            yield "go w2 other:0\ntype hello\nkey enter\nlook" if front[0] == "0x9" else "done said" if "typed and entered" in told[-1] else "type hello\nkey enter\nlook"

        async def judge(self, state, questions):
            return [0.4 if state.startswith("Open on") else 0.0 for _ in questions]

    async def yes(*_): return True

    def see():
        return Screen([replace(w, active=w.address == front[0]) for w in (chat, window)], [])
    senses = replace(Senses.of(see), running=shortcuts.running)
    run = Agent(Model(), Model(), Hands(), lambda *_: None, yes, yes, see=see, active=lambda: front[0], never=True, senses=senses)
    asyncio.run(asyncio.wait_for(run.run("say hello to claude in TeamX"), 25))
    assert "go w2 other:0    (tmux: claude" in told[0] and "TeamX (as heard." in told[0] and "it is “tmux”, a program that is open here, in which" in told[0]
    shown = subprocess.run(["tmux", "capture-pane", "-p", "-t", "other:0"], capture_output=True, text=True).stdout
    assert shown.count("got hello") == 1 and "typed in the wrong place" not in told


@pytest.mark.parametrize("text, meant", [
    ("tell that Claude in TeamX", {"TeamX": "tmux"}), ("open it in Team X please", {"Team X": "tmux"}), ("ask Cloud Code to fix it", {"Cloud": "claude"}),
    ("could you go to tmux", {}), ("Could you play a song", {}), ("fix it in the Hyper Drive", {})])
def test_only_what_is_written_like_a_name_may_be_misheard(text, meant):
    assert heard.meant(text, ["tmux", "claude", "helium"]) == meant


def test_a_place_may_have_spaces_in_its_name():
    screen = Screen([Window("0x1", "kitty", "tmux", 1, 0, 0, 1, 1, active=True)], [])
    assert guard.rules(parse_line("go my work:0"), screen).action == "allow"
    assert guard.rules(parse_line("go w1 my work:0"), screen).action == "allow" and parse_line("go w1 my work:0").within == "w1"
    assert guard.rules(parse_line("go w7 my work:0"), screen).action == "deny"


def test_what_a_word_that_sounds_like_a_program_is_taken_for():
    class Judge:
        def __init__(self, chance): self.chance = chance
        async def judge(self, state, questions):
            if self.chance is None:
                raise ProviderError("busy")
            return [self.chance] * len(questions)
    for chance, sure in ((0.9, True), (0.4, False), (None, False)):
        assert asyncio.run(heard.judged(Judge(chance), "remind me in August", {"August": "ghostty"}, "ghostty"))["August"].sure == sure
    assert not asyncio.run(heard.judged(Judge(0.05), "remind me in August", {"August": "ghostty"}, "ghostty"))


def test_a_program_with_a_long_name_has_its_own_keys(monkeypatch):
    window = Window("0x1", "kitty", "t", 1, 0, 0, 1, 1)
    monkeypatch.setattr(shortcuts, "programs_in", lambda w: {"a-very-long-nam"})
    assert shortcuts.runs("a-very-long-name-indeed", window) and not shortcuts.runs("a-very-short", window)


def test_a_key_that_vscode_was_told_to_forget_is_not_offered(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    (tmp_path / "Code/User").mkdir(parents=True)
    (tmp_path / "Code/User/keybindings.json").write_text(
        '[{"key": "ctrl+1", "command": "one"}, {"key": "ctrl+2", "command": "two"}, {"key": "ctrl+1", "command": "-one"}, {"key": "ctrl+9", "command": "-nine"}]')
    own = shortcuts._vscode(Window("0x1", "Code", "t", 1, 0, 0, 1, 1))
    assert [(k.press, k.does) for k in own.keys] == [("ctrl+2", "two")]


def test_the_special_workspace_that_is_shown_is_not_hidden(monkeypatch):
    from hyperdive import hypr
    sent = []
    monkeypatch.setattr(hypr, "dispatch", sent.append)
    for overlay, count in (("special:special", 0), ("", 1), ("special:music", 1)):
        sent.clear()
        monkeypatch.setattr(hypr, "_request", lambda _: '[{"focused": true, "name": "DP-1", "id": 0, "x": 0, "y": 0, "width": 10, "height": 10, "scale": 1.0,'
                            f'"activeWorkspace": {{"id": 1, "name": "1"}}, "specialWorkspace": {{"id": 0, "name": "{overlay}"}}}}]')
        hypr.go_to("special")
        assert len(sent) == count


@pytest.mark.parametrize("shell", ["bash", "zsh", "fish"])
def test_a_command_runs_in_the_shell_of_the_user(shell, monkeypatch, tmp_path):
    from hyperdive import apps
    from hyperdive.hands import RealHands
    if not (path := shutil.which(shell)):
        pytest.skip(f"no {shell} here")
    monkeypatch.setenv("SHELL", path)
    monkeypatch.setattr(apps, "in_terminal", lambda command, terminal: command)
    hands, started = RealHands.__new__(RealHands), []
    hands._start = started.append
    hands.run(f"echo 'it is $5' > {tmp_path}/out", "")
    subprocess.run(started[0], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20, env=os.environ | {"HOME": str(tmp_path)})
    assert (tmp_path / "out").read_text() == "it is $5\n"


# --- Editors, and where the terminal is ---------------------------------------------------------------

MAPS = 'let mapleader = " "\nnnoremap <leader>sf :let g:found = 1<CR>\nnnoremap <C-K> <C-W>k\ninoremap jk <Esc>\nset hidden\n'


@pytest.fixture
def project(terminal, tmp_path, monkeypatch):
    """A project that the first pane is in, with things of the user's own beside it."""
    window, press = terminal
    folder = tmp_path / "work" / "tulips"
    (folder / "docs").mkdir(parents=True)
    (folder / "README.md").write_text("# Tulips\nred one\nold two\nold three\n")
    (folder / "docs" / "growing.md").write_text("water\n")
    (folder / "secret.env").write_text("KEY=1\n")
    (folder / "private.txt").write_text("mine\n")
    (folder / "private.txt").chmod(0o600)
    subprocess.run(["git", "init", "-q", str(folder)], check=True)
    (folder / ".gitignore").write_text("*.env\n")
    (tmp_path / "README.md").write_text("the wrong one\n")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("SHELL", "/bin/sh")
    for name in ("vimrc", "nvim/init.vim"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(MAPS)
    (tmp_path / ".vimrc").write_text(MAPS)

    def start(*command):
        given = [f"{k}={v}" for k, v in {"HOME": tmp_path, "XDG_CONFIG_HOME": tmp_path, "XDG_RUNTIME_DIR": tmp_path, "TERM": "xterm-256color"}.items()]
        subprocess.run(["tmux", "new-window", "-t", "work:", "-c", str(folder), "env", *given, *command], check=True)
        assert until(lambda: (now := place.front(window)) and now.directory == folder)
    return window, press, folder, start


class Typing(DryHands):
    """Presses real keys in that tmux."""
    dry = False
    CODES = {"enter": b"\r", "esc": b"\x1b", "space": b" ", "shift+;": b":", "shift+5": b"%", "ctrl+k": b"\x0b"}

    def __init__(self, press): self.press, self.log, self.ran = press, [], []

    def key(self, combo):
        self.log.append(combo)
        for one in combo.split():
            self.press(self.CODES.get(one) or (one[-1].upper() if one.startswith("shift+") and one[-1].isalpha() else one.removeprefix("shift+")).encode())

    def press_all(self, combos):
        for one in combos:
            self.key(one)

    def type(self, text, terminal=False): self.press(b"\x1b[200~" + text.encode() + b"\x1b[201~")
    def run(self, command, terminal, directory=None, beside=None): beside(["sh", "-c", f"{command}; sleep 60"], directory) if beside else self.ran.append(command)


def _asked(window, hands, goal, *plans, told=None):
    """One request, with these plans in turn."""
    waiting, seen = list(plans), told if told is not None else []

    class Model:
        async def stream(self, messages):
            seen.append(messages[-1].content)
            yield waiting.pop(0) if waiting else "done ok"

        async def judge(self, state, questions): return [0.0] * len(questions)

    async def yes(*_): return True

    def see(): return Screen([window], [])
    senses = replace(Senses.of(see), running=shortcuts.running)
    run = Agent(Model(), Model(), hands, lambda *_: None, yes, yes, see=see, active=lambda: "0x1", never=True, senses=senses)
    return asyncio.run(asyncio.wait_for(run.run(goal), 40)), "\n".join(run.history)


def _open_in(name, project):
    if not shutil.which(name):
        pytest.skip(f"needs {name}")
    window, press, folder, start = project
    start(name)
    assert until(lambda: shortcuts.inside(window))
    return window, press, folder


def test_neovim_tells_its_keys_and_files_and_does_what_it_is_told(project):
    window, press, folder = _open_in("nvim", project)
    said, hands = shortcuts.told(window), Typing(press)
    assert "key space s f: :let g:found = 1" in said and "key ctrl+k:" in said and "key j k: <Esc> (when in insert mode)" in said
    assert shortcuts.meaning(window, "space s f")
    ask = {k: guard.rules(parse_line(f"key {k}"), Screen([window], []), []).action for k in ("5 shift+g", "g g", "j", "d d", "ctrl+k", "space s f", "enter")}
    assert ask == {"5 shift+g": "allow", "g g": "allow", "j": "allow", "d d": "ask", "ctrl+k": "ask", "space s f": "ask", "enter": "ask"}
    told = []
    _, done = _asked(window, hands, "open the readme in the current directory", "find read me\nlook", "type :e README.md\nkey enter\nlook", told=told)
    assert f"{folder.name}: this is what" in told[0] and "nvim has the keyboard" in told[0] and "In it: docs/growing.md, private.txt, README.md" in told[0]
    assert files.mentioning("red ONE", folder) == ["README.md:2"] and not files.mentioning("KEY=1", folder)  # git leaves that one out
    assert "tulips: README.md" in told[1] and "wrong" not in told[1]
    assert "the file" in shortcuts.inside(window) and "tulips/README.md" in shortcuts.inside(window) and "worked" not in done.split("type :e")[0]
    press(b"i")  # and there, j is a letter; a command must not end up in the file, whatever mode it is in
    assert until(lambda: "insert mode" in shortcuts.inside(window))
    assert guard.rules(parse_line("key j"), Screen([window], []), []).action == "ask"
    _asked(window, hands, "replace old by new and save", "type :%s/old/new/g\nkey enter\ntype :w\nkey enter\nlook", "read new\nlook", told=told)
    assert (folder / "README.md").read_text() == "# Tulips\nred one\nnew two\nnew three\n"
    assert "3: new two" in told[-1]
    _, done = _asked(window, hands, "open the file nothing", "type :nosuchcommand\nkey enter\nlook")
    assert "did not work" in done and "E492" in done
    _asked(window, hands, "go to the end and write bye", "key G o\nlook", "type bye\nkey esc\nlook")
    assert until(lambda: shortcuts.read(window, "bye").endswith("5: bye"))


def test_an_editor_never_reads_out_what_is_private(project):
    window, press, folder = _open_in("nvim", project)
    for name in ("private.txt", "secret.env"):
        shortcuts.send(window, f":e {name}", None), press(b"\r")
        assert until(lambda: name in shortcuts.inside(window))
        with pytest.raises(RuntimeError, match="private"):
            shortcuts.read(window, "")


def test_vim_is_used_the_same_way(project):
    window, press, folder = _open_in("vim", project)
    said = shortcuts.told(window)
    assert "key space s f: :let g:found = 1" in said and "no file yet" in said
    press(b"i")
    _, done = _asked(window, Typing(press), "open the readme here and change old to new", "type :e README.md\nkey enter\ntype :%s/old/new/g\nkey enter\ntype :w\nkey enter\nlook")
    assert until(lambda: "new two" in (folder / "README.md").read_text())
    assert "README.md" in shortcuts.inside(window) and "2: red one" in shortcuts.read(window, "red")


def test_a_shell_says_where_it_is_and_a_command_runs_beside_it(project):
    window, press, folder, start = project
    start("sh")
    told, hands, before = [], Typing(press), len(tmux.places(tmux.client(window)))
    _asked(window, hands, "count the files here", "run ls > counted\nlook", told=told)
    assert "sh has the keyboard, a shell that takes commands" in told[0]
    assert until(lambda: (folder / "counted").exists()) and not hands.ran  # in a tab of its own, in the same place
    assert len(tmux.places(tmux.client(window))) == before + 1


def test_a_capital_is_a_key_of_its_own_only_in_a_terminal():
    assert [in_terminal(parse_line(f"key {k}").arg) for k in ("G", "gg", "ZZ", "5G", "ciw", "Ctrl+S C", "Enter", "up", "F5")] == ["shift+g", "g g", "shift+z shift+z", "5 shift+g", "c i w", "ctrl+s shift+c", "enter", "up", "f5"]


def test_a_search_goes_where_its_answer_can_be_read(project):
    window, press, folder, start = project
    start("sh")
    told, hands, before = [], Typing(press), tmux.places(tmux.client(window))
    _asked(window, hands, "which file is about water?", "run grep -rl water .\nlook", "find water\nlook", told=told)
    assert "could not read what it finds" in told[1] and "as text in these files, with the line: docs/growing.md:1" in told[2]
    assert tmux.places(tmux.client(window)).keys() == before.keys()


@pytest.mark.parametrize("script, front", [
    ("sleep 61 < /dev/null & exec sleep 60", "sleep 60"),    # a helper of its own, like the servers of an assistant
    ("sleep 60; true", "sleep 60")])                         # started by a script, like the editor of git
def test_the_program_that_gets_the_keys_is_in_front(project, script, front):
    window, press, folder, start = project
    start("sh", "-c", script)

    def words(): return open(f"/proc/{place.front(window).process.pid}/cmdline").read().replace("\0", " ").strip()
    assert until(lambda: words() == front) and not place.front(window).waits
