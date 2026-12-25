"""The UI side of the socket. Needs no provider, key or desktop access."""
from __future__ import annotations

import os
import socket
import time
from pathlib import Path

from .types import UiEvent


def socket_path() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "hyperdive.sock"


def connect(wait: float = 0.0) -> socket.socket | None:
    """A connection to the server, or None if it does not answer within `wait` seconds."""
    until = time.monotonic() + wait
    while True:
        s = socket.socket(socket.AF_UNIX)
        try:
            s.connect(str(socket_path()))
            return s
        except OSError:
            s.close()
        if time.monotonic() >= until:
            return None
        time.sleep(0.02)


def send(s: socket.socket, event: UiEvent) -> None:
    s.sendall(event.model_dump_json().encode() + b"\n")


def toggle(wait: float = 0.0) -> bool:
    """Open or stop. False if no server is running."""
    if not (s := connect(wait)):
        return False
    with s:
        send(s, UiEvent(event="toggle"))
    return True


def popup() -> None:
    """Run the popup as a client: its line-based input and output become the socket."""
    s = connect(wait=10)
    if not s:
        raise SystemExit("error: the hyper-dive server is not running (start it with: hyperdive serve)")
    send(s, UiEvent(event="attach"))
    os.dup2(s.fileno(), 0)
    os.dup2(s.fileno(), 1)
    s.close()
    from .ui import main
    main()
