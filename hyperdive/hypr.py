"""Hyprland over its IPC socket (0.57+, Lua dispatch syntax). About 0.5 ms a request, not 15 ms."""
from __future__ import annotations

import os
import re
import socket
from dataclasses import dataclass

from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from .types import Window, Workspace

ADDRESS = re.compile(r"0x[0-9a-f]+")
DIRECTIONS = {"left": "l", "right": "r", "up": "u", "down": "d"}
# What the planner may say, and what Hyprland calls it.
RELATIVE = {"next": "e+1", "previous": "e-1", "last": "previous", "empty": "empty"}
SPECIAL = "special"


@dataclass(frozen=True)
class Client(Window):
    first_app: str = ""  # the class it started with, so an app cannot rename itself past the block list
    capture_id: str = ""


class _Active(BaseModel):
    address: str = ""  # Hyprland answers {} when nothing has focus


class _Place(BaseModel):
    name: str = ""


class _Workspace(_Place):
    monitor: str = ""
    windows: int = 0


class _Monitor(BaseModel):
    id: int = -1
    name: str
    scale: float = 0.0
    focused: bool = False
    shown: _Place = Field(_Place(), alias="activeWorkspace")
    overlay: _Place = Field(_Place(), alias="specialWorkspace")


class _Client(BaseModel):
    address: str
    app: str = Field("", alias="class")
    first_app: str = Field("", alias="initialClass")
    title: str = ""
    pid: int
    at: tuple[int, int]
    size: tuple[int, int]
    mapped: bool = True
    recent: int = Field(99, alias="focusHistoryID")
    workspace: _Place = _Place()
    floating: bool = False
    fullscreen: int = 0
    capture_id: str = Field("", alias="stableId")
    monitor: int = -1


_CLIENTS = TypeAdapter(list[_Client])
_WORKSPACES, _MONITORS = TypeAdapter(list[_Workspace]), TypeAdapter(list[_Monitor])


def _request(message: str) -> str:
    try:
        path = "{XDG_RUNTIME_DIR}/hypr/{HYPRLAND_INSTANCE_SIGNATURE}/.socket.sock".format_map(os.environ)
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(3)
            s.connect(path)
            s.sendall(message.encode())
            reply = b"".join(iter(lambda: s.recv(65536), b""))
    except KeyError as e:
        raise RuntimeError(f"Hyprland is not running ({e.args[0]} is not set)") from e
    except OSError as e:
        raise RuntimeError(f"Hyprland did not answer: {e}") from e
    return reply.decode(errors="replace")


def dispatch(lua: str) -> None:
    out = _request(f"/dispatch {lua}").strip()
    if out != "ok":
        raise RuntimeError(f"Hyprland refused: {out[:200]}")


def windows(active: str | None = None) -> list[Client]:
    """Most recently used first. `active` overrides which one counts as being in front."""
    try:
        listed, front, monitors = _request("[[BATCH]]j/clients;j/activewindow;j/monitors").split("\n\n\n")[:3]
        clients = _CLIENTS.validate_json(listed)
        scales = {m.id: m.scale for m in _MONITORS.validate_json(monitors)}
        address = _Active.model_validate_json(front).address if active is None else active
    except ValidationError as e:
        raise RuntimeError(f"unexpected answer from Hyprland: {e.errors()[0]['msg']}") from e
    return [Client(c.address, c.app, c.title, c.pid, *c.at, *c.size, c.address == address, c.workspace.name,
                   c.floating, c.fullscreen > 0, scales.get(c.monitor, 0.0), c.first_app, c.capture_id)
            for c in sorted(clients, key=lambda c: c.recent) if c.mapped]


def workspaces() -> list[Workspace]:
    try:
        listed, _, monitors = _request("[[BATCH]]j/workspaces;j/monitors").partition("\n\n\n")
        found, screens = _WORKSPACES.validate_json(listed), _MONITORS.validate_json(monitors)
    except ValidationError as e:
        raise RuntimeError(f"unexpected answer from Hyprland: {e.errors()[0]['msg']}") from e
    shown = {name for m in screens for name in (m.shown.name, m.overlay.name) if name}
    current = {m.overlay.name or m.shown.name for m in screens if m.focused}
    return [Workspace(w.name, w.monitor, w.windows, w.name in shown, w.name in current)
            for w in sorted(found, key=lambda w: (not w.name.isdecimal(), w.name.zfill(4)))]


def active_address() -> str:
    try:
        return _Active.model_validate_json(_request("j/activewindow")).address
    except ValidationError as e:
        raise RuntimeError("unexpected answer from Hyprland") from e


def cursor() -> tuple[int, int]:
    x, _, y = _request("cursorpos").partition(",")
    return int(x), int(y)


def move_cursor(x: int, y: int) -> None:
    dispatch(f"hl.dsp.cursor.move({{ x = {int(x)}, y = {int(y)} }})")


def _window(address: str) -> str:
    if not ADDRESS.fullmatch(address):
        raise ValueError("bad window address")
    return f'window = "address:{address}"'


def _workspace(target: str) -> str:
    if target != SPECIAL and target not in RELATIVE and not re.fullmatch(r"[1-9][0-9]{0,2}", target):
        raise ValueError(f"no workspace {target!r}")
    return f'workspace = "{RELATIVE.get(target, target)}"'


def focus(address: str) -> None:
    dispatch(f"hl.dsp.focus({{ {_window(address)} }})")


def go_to(target: str) -> None:
    """Show a workspace: a number, a word from RELATIVE, or the special (scratchpad) one."""
    where = _workspace(target)
    try:
        screen = next((m for m in _MONITORS.validate_json(_request("j/monitors")) if m.focused), None)
    except ValidationError as e:
        raise RuntimeError(f"unexpected answer from Hyprland: {e.errors()[0]['msg']}") from e
    if screen and target == screen.shown.name:
        # Asking for the workspace one is on leads away from it, with binds.workspace_back_and_forth.
        if screen.overlay.name:
            dispatch(f'hl.dsp.workspace.toggle_special("{screen.overlay.name.removeprefix("special:").removeprefix("special")}")')
        return
    if screen and target == SPECIAL and screen.overlay.name in {SPECIAL, f"{SPECIAL}:{SPECIAL}"}:
        return  # it is shown already, and once more would hide it
    dispatch("hl.dsp.workspace.toggle_special()" if target == SPECIAL else f"hl.dsp.focus({{ {where} }})")


def send_to(address: str, target: str) -> None:
    """Move a window to a workspace without following it."""
    dispatch(f"hl.dsp.window.move({{ {_workspace(target)}, follow = false, {_window(address)} }})")


def shift(address: str, direction: str) -> None:
    dispatch(f'hl.dsp.window.move({{ direction = "{DIRECTIONS[direction]}", {_window(address)} }})')


def toggle_floating(address: str) -> None:
    dispatch(f'hl.dsp.window.float({{ action = "toggle", {_window(address)} }})')


def toggle_fullscreen(address: str) -> None:
    dispatch(f"hl.dsp.window.fullscreen({{ {_window(address)} }})")


def close(address: str) -> None:
    """Ask the window to close, as its own close button would."""
    dispatch(f"hl.dsp.window.close({{ {_window(address)} }})")
