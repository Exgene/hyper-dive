"""Playing audio through PipeWire. Knows nothing about where the audio came from."""
from __future__ import annotations

import asyncio
import time
from array import array
from collections.abc import AsyncIterator, Callable

from .providers import RATE
from .voice import loudness

BLOCK = RATE // 10 * 2  # 100 ms of mono PCM16


async def play(audio: AsyncIterator[bytes], level: Callable[[float], None] = lambda v: None,
               volume: float = 1.0, gain: Callable[[], float] = lambda: 1.0) -> float:
    """Play as it arrives. Returns seconds played. Cancelling silences it at once."""
    proc = await asyncio.create_subprocess_exec(
        "pw-cat", "--playback", "--raw", "--rate", str(RATE), "--channels", "1", "--format", "s16",
        "--volume", str(volume), "-", stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    start, blocks, buf = 0.0, 0, b""

    async def put(block: bytes) -> None:
        nonlocal start, blocks
        start = start or time.monotonic()
        if (now := gain()) != 1.0:
            block = array("h", (int(s * now) for s in array("h", block))).tobytes()
        proc.stdin.write(block)
        await proc.stdin.drain()
        level(loudness(block))
        blocks += 1
        # Stay about 200 ms ahead, so the orb matches the sound and stopping is instant.
        await asyncio.sleep(max(0.0, start + blocks * 0.1 - 0.2 - time.monotonic()))
    try:
        async for chunk in audio:
            buf += chunk
            while len(buf) >= BLOCK:
                await put(buf[:BLOCK])
                buf = buf[BLOCK:]
        if tail := buf[:len(buf) // 2 * 2]:
            await put(tail)
        proc.stdin.close()
        await proc.wait()
        if proc.returncode:
            raise RuntimeError("could not play audio (pw-cat failed)")
        return blocks * 0.1
    finally:
        level(0.0)
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
