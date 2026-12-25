"""Hyprland over its IPC socket (0.57+, Lua dispatch syntax). About 0.5 ms a request, not 15 ms."""
from __future__ import annotations

import os
import re
import socket
from dataclasses import dataclass

from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from .types import Window

ADDRESS = re.compile(r"0x[0-9a-f]+")


@dataclass(frozen=True)
class Client(Window):
    first_app: str = ""  # the class it started with, so an app cannot rename itself past the block list


class _Active(BaseModel):
    address: str = ""  # Hyprland answers {} when nothing has focus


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


_CLIENTS = TypeAdapter(list[_Client])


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
        listed, _, front = _request("[[BATCH]]j/clients;j/activewindow").partition("\n\n\n")
        clients = _CLIENTS.validate_json(listed)
        address = _Active.model_validate_json(front).address if active is None else active
    except ValidationError as e:
        raise RuntimeError(f"unexpected answer from Hyprland: {e.errors()[0]['msg']}") from e
    return [Client(c.address, c.app, c.title, c.pid, *c.at, *c.size, c.address == address, c.first_app)
            for c in sorted(clients, key=lambda c: c.recent) if c.mapped]


def active_address() -> str:
    try:
        return _Active.model_validate_json(_request("j/activewindow")).address
    except ValidationError as e:
        raise RuntimeError("unexpected answer from Hyprland") from e


def move_cursor(x: int, y: int) -> None:
    dispatch(f"hl.dsp.cursor.move({{ x = {int(x)}, y = {int(y)} }})")


def focus(address: str) -> None:
    if not ADDRESS.fullmatch(address):
        raise ValueError("bad window address")
    dispatch(f'hl.dsp.focus({{ window = "address:{address}" }})')
