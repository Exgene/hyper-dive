"""Starts the server and the popup as two separate processes and keeps the popup alive."""
from __future__ import annotations

import asyncio
import contextlib
import os
import sys
from collections.abc import Mapping

from .client import toggle


def without_keys(env: Mapping[str, str]) -> dict[str, str]:
    """The environment for the popup, which never needs a provider key."""
    named = {v for k, v in env.items() if k.startswith("HYPERDIVE_") and k.endswith("_KEY_ENV")}
    return {k: v for k, v in env.items() if k not in named and not k.endswith("_API_KEY")}


async def _spawn(*args: str, env: Mapping[str, str]) -> asyncio.subprocess.Process:
    return await asyncio.create_subprocess_exec(sys.executable, "-m", "hyperdive", *args, env=env)


async def _keep_popup() -> None:
    while True:
        popup = await _spawn("ui", env=without_keys(os.environ))
        try:
            await popup.wait()
        finally:
            if popup.returncode is None:
                popup.terminate()
        print("the popup closed; starting it again", flush=True)
        await asyncio.sleep(1)


async def _both() -> int:
    server = await _spawn("serve", env=os.environ)
    popup = asyncio.create_task(_keep_popup())
    try:
        await asyncio.to_thread(toggle, 10)
        return await server.wait()
    finally:
        popup.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await popup
        if server.returncode is None:
            server.terminate()
            await server.wait()


def start() -> int:
    """Open the popup, starting everything first if needed."""
    return 0 if toggle() else asyncio.run(_both())
