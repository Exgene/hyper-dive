from __future__ import annotations

import argparse
import asyncio
import sys

from . import hypr, probe
from .agent import Agent, Eyes, Talk
from .config import Config, config_path, export_provider_settings
from .hands import DryHands, RealHands
from .providers import load_providers
from .screen import observe
from .stop import StopWatch, watch
from .types import ProviderError

ICONS = {"act": "→", "say": "💬", "deny": "✋", "error": "!", "time": "·"}


def emit(kind: str, text: str) -> None:
    if kind in {"target", "note", "plan", "secret"}:
        return
    print(f"{ICONS.get(kind, ' ')} {text}", flush=True)


async def ask(prompt: str) -> str:
    return (await asyncio.to_thread(input, prompt)).strip()


async def speak(text: str, volume: float) -> float:
    from .audio import play
    from .providers import speech
    speaker = load_providers().speaker
    if speaker is None:
        raise ProviderError("speech is turned off (HYPERDIVE_SPEAK=0)")
    try:
        return await play(speech(speaker, text), volume=volume)
    finally:
        await speaker.aclose()


async def do(args) -> int:
    config = Config.load()
    ai = load_providers()
    hands = RealHands() if args.real else DryHands()
    home = hypr.active_address()
    stop, watcher = StopWatch(config.stop_on_mouse), None

    async def approve(label: str, why: str) -> bool:
        if config.approve == "never" and not hands.dry:
            return True
        if hands.dry:
            emit("deny", f"would ask you first: {label} ({why})")
            return True
        # Answering needs this terminal, so pause the stop watcher and come back afterwards.
        nonlocal watcher
        was = hypr.active_address()
        watcher.cancel()
        hypr.focus(home)
        yes = (await ask(f"? {label} — {why}. Allow? [y/N] ")).lower() in {"y", "yes", "haan", "हाँ", "ಹೌದು"}
        if was:
            hypr.focus(was)
            await asyncio.sleep(0.2)
        arm()
        return yes

    async def reply(question: str) -> str:
        nonlocal watcher
        if watcher:
            watcher.cancel()
        if not hands.dry:
            hypr.focus(home)
        answer = await ask(f"? {question}\n> ")
        if not hands.dry:
            arm()
        return answer

    def arm() -> None:
        nonlocal watcher
        watcher = asyncio.create_task(watch(stop, task.cancel))
        watcher.add_done_callback(
            lambda t: task.cancel() if not t.cancelled() and t.exception() else None)

    try:
        goal = " ".join(args.goal)
        if args.voice:
            from .voice import microphone
            print("Listening…", flush=True)
            async for heard in ai.transcriber.listen(microphone(), args.lang or config.language, config.pause_ms):
                print(f"\r\033[K{heard.text}", end="\n" if heard.kind == "final" else "", flush=True)
                goal = heard.text
        if not goal:
            print("Nothing to do.")
            return 2
        if hands.dry:
            print("Dry run: nothing will be clicked or typed. Add --real to act.")
        else:
            print("Live. Press Esc twice or move the mouse to stop.")
        agent = Agent(ai.planner, ai.judge, hands, emit, approve, reply, max_steps=1 if hands.dry else 15,
                      talk=Talk(config.answers_in), terminal=config.terminal,
                      eyes=Eyes(ai.vision, aim=ai.aim, fps=config.vision_fps,
                                pixels=config.vision_coordinates == "pixels")
                      if ai.vision else None, auto=config.approve == "auto", never=config.approve == "never")
        task = asyncio.create_task(agent.run(goal))
        if not hands.dry:
            arm()
        try:
            print(f"✓ {await task}")
        except asyncio.CancelledError:
            why = stop.reason
            if not why and watcher and watcher.done() and not watcher.cancelled():
                why = str(watcher.exception())
            print(f"■ Stopped: {why or 'cancelled'}")
            return 130
        return 0
    finally:
        if watcher:
            watcher.cancel()
        hands.close()
        for p in (ai.planner, ai.judge, ai.transcriber, ai.speaker, ai.vision, ai.aim):
            if p:
                await p.aclose()


def main() -> None:
    p = argparse.ArgumentParser(prog="hyperdive", description="Control your computer in Indian languages.")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("app", help="start the popup, or open/stop it if already running (default)")
    sub.add_parser("serve", help="run only the core server, without a UI")
    sub.add_parser("ui", help="run only the popup and connect it to the server")
    sub.add_parser("toggle", help="open or stop, for a hotkey")
    d = sub.add_parser("do", help="carry out a request (dry run unless --real)")
    d.add_argument("goal", nargs="*")
    d.add_argument("--voice", action="store_true", help="speak the request")
    d.add_argument("--lang", help="speech language, e.g. hi-IN, kn-IN (default: from the settings file)")
    d.add_argument("--real", action="store_true", help="really use the mouse and keyboard")
    v = sub.add_parser("speak", help="say something aloud, to try the voice")
    v.add_argument("text", nargs="+")
    v.add_argument("--volume", type=float, default=1.0)
    sub.add_parser("config", help="show the settings in use and where they are kept")
    sub.add_parser("see", help="print what the planner would be told about your screen")
    g = sub.add_parser("log", help="show the last requests and what was done (needs keep_log = true)")
    g.add_argument("--last", type=int, default=20)
    g.add_argument("--repeats", action="store_true", help="only where something was done more than once")
    b = sub.add_parser("probe", help="measure AI speed and accuracy")
    b.add_argument("--rounds", type=int, default=5)
    args = p.parse_args()
    try:
        export_provider_settings()
        if args.cmd in (None, "app"):
            from .launcher import start
            sys.exit(start())
        elif args.cmd == "serve":
            from .server import serve
            asyncio.run(serve())
        elif args.cmd == "ui":
            from .client import popup
            popup()
        elif args.cmd == "toggle":
            from .client import toggle
            sys.exit(0 if toggle() else "error: the hyper-dive server is not running")
        elif args.cmd == "config":
            print(f"# {config_path()}")
            for name, value in Config.load().model_dump().items():
                print(f"{name} = {value!r}  # {Config.model_fields[name].description}")
        elif args.cmd == "log":
            from .journal import told
            print(told(args.last, args.repeats))
        elif args.cmd == "see":
            s = observe()
            print("(private app in front)" if s.blocked else s.text())
        elif args.cmd == "speak":
            print(f"played {asyncio.run(speak(' '.join(args.text), args.volume)):.1f} s")
        elif args.cmd == "probe":
            asyncio.run(probe.run(args.rounds))
        else:
            sys.exit(asyncio.run(do(args)))
    except ProviderError as e:
        sys.exit(f"error: {e}")
    except (KeyboardInterrupt, asyncio.CancelledError):
        sys.exit(130)
