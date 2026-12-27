"""The core: one request at a time, from listening to the finished task.

It has no window and no socket. It reports through `show` and is driven by `toggle` and
`handle`, so any UI, or none at all in tests, can sit on the other side.
"""
from __future__ import annotations

import asyncio
import contextlib
import traceback
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine

from . import hypr
from .agent import Agent, Draft, Eyes, Talk, same_words
from .audio import play
from .commands import Command
from .config import Config
from .errand import Errand, Notes
from .journal import Journal
from .ears import Microphone, Voice, asks_nothing, asks_to_stop, interruption, only_stops
from .facts import Facts
from .hands import DryHands
from .guard import beyond_looking, in_page
from .learn import Front, Learning, Use, improve
from .longtask import LongTask, Try, goes_on, kind_of
from .media import describe
from .memory import Memory, Part
from .player import Player
from .providers import speakable, speech
from .several import Picks
from .screen import Screen, apps, observe
from .skills import site_of
from .stop import StopWatch, watch
from .types import Point, ProviderError, Providers, UiEvent, UiState, UiUpdate, Window
from .web import Page, Tab, browser_of, pages, read, tabs
from .voice import loudness


def _page() -> Page:
    """What the browser in front shows, if one is."""
    now = next((w for w in hypr.windows() if w.active), None)
    found = pages([now]) if now and browser_of(now) else []
    return found[0] if found else Page(now or Window("", "", "", 0, 0, 0, 0, 0), "")


async def _surely(work: Awaitable[object]) -> bool:
    """Tidy up to the end, also if the user presses stop once more meanwhile. Returns whether that happened."""
    tidying, stopped = asyncio.ensure_future(work), False
    while not tidying.done():
        try:
            await asyncio.wait({tidying})
        except asyncio.CancelledError:
            stopped = True
    if not tidying.cancelled() and (e := tidying.exception()):
        print(f"tidying up: {type(e).__name__}: {e}", flush=True)
    return stopped


class Core:
    def __init__(self, providers: Providers, hands: DryHands,
                 show: Callable[[UiUpdate], None]) -> None:
        self.ai, self.hands, self.show = providers, hands, show
        self.goal = ""
        self.journal = Journal()
        self.doer: Agent | LongTask | Errand | Learning | None = None  # of the request that is being carried out
        self.config = Config()
        self.earlier: list[str] = []
        self.task: asyncio.Task | None = None
        self.hearing: asyncio.Task | None = None
        self.typed: asyncio.Future | None = None
        self.answer: asyncio.Future | None = None
        self.stop = StopWatch()
        self.watcher: asyncio.Task | None = None
        self.voice: asyncio.Task | None = None
        self.saying = Voice()
        self.last_said = ""
        self.mic: Microphone | None = None
        self.draft: Draft | None = None
        self.long: LongTask | Errand | None = None    # interrupted, and can be gone on with
        self.memory = Memory()
        self.facts = Facts(providers.embedder, providers.thinker) if providers.embedder and providers.thinker else None
        self.requests: list[str] = []        # of this conversation, in the user's words
        self.learning: set[asyncio.Task[None]] = set()
        self.uses: list[Use] = []            # of sites that were learned, in this conversation
        self.improving: asyncio.Task[None] | None = None
        self.study: Tab | None = None        # the tab in which a site is being learned
        self.player: Player | None = None    # remembers its programs from one try to the next
        self.heading: str | None = None      # of the long task that is being done
        self.front = ""

    def _speak(self, text: str) -> asyncio.Task | None:
        """Say it in the background, after what is still being said. A voice failure never fails the task."""
        before = self.voice if self.voice and not self.voice.done() else None
        if self.ai.speaker is None or not (text := speakable(text)) or before and same_words(text, self.last_said):
            return before
        self.last_said = text

        async def run() -> None:
            if before:
                await before
            self.saying.say(text)
            try:
                await play(speech(self.ai.speaker, text), level=lambda v: self.ui(level=v),
                           gain=self.saying.level)
            except (ProviderError, OSError, RuntimeError) as e:
                print(f"voice: {e}", flush=True)
        self.voice = asyncio.create_task(run())
        return self.voice

    def _hush(self) -> None:
        if self.voice:
            self.voice.cancel()
            self.voice = None

    def ui(self, state: UiState | None = None, *, text: str | None = None, sub: str | None = None,
           label: str | None = None, level: float | None = None, ring: Point | None = None) -> None:
        self.show(UiUpdate(state=state, text=text, sub=sub, label=label, level=level, ring=ring))

    async def warm_up(self) -> None:
        """The first look at the screen in a process is slow, so spend it before anyone waits."""
        for r in await asyncio.gather(asyncio.to_thread(observe), asyncio.to_thread(apps),
                                      return_exceptions=True):
            if isinstance(r, Exception):  # a real request will report it to the user
                print(f"warm-up: {type(r).__name__}: {r}", flush=True)

    async def aclose(self) -> None:
        self.cancel()
        if self.improving:
            self.improving.cancel()
        if self.task:
            await asyncio.gather(self.task, return_exceptions=True)
        self._hush()
        self.hands.close()
        if self.facts:
            await self.facts.aclose()
        await asyncio.gather(*(p.aclose() for p in self._providers()), return_exceptions=True)

    def _providers(self):
        return self.ai.every()

    async def _warm(self) -> None:
        await asyncio.gather(*(p.warm() for p in self._providers() if p is not self.ai.searcher), return_exceptions=True)

    def cancel(self) -> None:
        if self.task and not self.task.done():
            self.task.cancel()

    def toggle(self) -> None:
        self._hush()  # never let the microphone hear our own voice
        if self.task and not self.task.done():
            self.cancel()
        else:
            self.task = asyncio.create_task(self._session())

    def handle(self, m: UiEvent) -> None:
        match m.event:
            case "toggle":
                self.toggle()
            case "typing":
                if self.hearing:
                    self.hearing.cancel()
            case "submit":
                if self.typed and not self.typed.done():
                    self.typed.set_result(m.text)
            case "allow" | "refuse":
                if self.answer and not self.answer.done():
                    self.answer.set_result(m.event == "allow")
            case "dismiss":
                self._hush()
                self.cancel()

    # one request, from popup to result

    async def _session(self) -> None:
        """A conversation: requests follow each other until the user is silent or stops it."""
        final = UiState.HIDDEN
        self.earlier, self.requests, self.uses = [], [], []
        if self.improving:  # it is only nice to have
            self.improving.cancel()
        warming = asyncio.create_task(self._warm())
        why = "nothing was said"
        try:
            self.config = Config.load()
            self.journal.on = self.config.keep_log
            self.journal.tidy()
            if self.facts:
                self._about(self.facts.load())
            result = ""
            since: int | None = None  # where in the sound the user began to speak
            self.mic = Microphone()
            await self.mic.open()
            while True:
                final = UiState.HIDDEN
                self._draft_from("")
                self.stop = StopWatch(self.config.stop_on_mouse)
                # Remember what was in front before our popup takes the keyboard.
                self.front = await asyncio.to_thread(hypr.active_address)
                goal = await self._get_request(result, first=not self.earlier, since=since)
                since = None
                if not goal:
                    break
                spoken = not (self.typed and self.typed.done())
                self.journal.asked(goal, "spoken" if spoken else "typed")
                if only_stops(goal) and self.earlier:
                    result = ""
                    continue
                if spoken and self.earlier and not result.rstrip().endswith("?") and asks_nothing(goal):
                    self.journal.add("note", "not taken as a request")
                    result = ""
                    continue
                self.requests.append(goal)
                result, since = await self._carry_out(goal)
                if since is not None:
                    self.earlier.append(f"user: {goal}\nresult: interrupted by the user. Done until then: {self._so_far()}")
                    result = ""
                    continue
                self.journal.add("result", result)
                final = UiState.ERROR if result.startswith("stopped") else UiState.DONE
                self.ui(final, text=result)
                self.earlier.append(f"user: {goal}\nresult: {result}\ndone for it: {self._so_far()}")
                voice = self._speak(result) if final is UiState.DONE and result != "done" else self.voice
                if not self.config.follow_up_seconds:
                    why = "finished"
                    break
                since = await self._say_out(voice, 1.2)
                why = "no further request"
        except asyncio.CancelledError:
            self._hush()
            why = self.stop.reason or "closed by the user"
            if self.stop.reason:
                final = UiState.ERROR
                self.ui(final, text="Stopped", sub=self.stop.reason)
            else:
                final = UiState.HIDDEN
        except Exception as e:  # whatever it was, the user has to hear that it ended
            if not isinstance(e, (ProviderError, OSError, RuntimeError)):
                traceback.print_exc()
            why = str(e)[:160] or type(e).__name__
            final = UiState.ERROR
            self.ui(final, text="Something went wrong", sub=why)
        finally:
            print(f"closed: {why}", flush=True)
            self.journal.add("closed", why)
            self._disarm()
            if self.facts and self.requests:
                self._about(self._learn(self.facts, self.requests))
            if self.uses:  # now nobody waits for the models
                self.improving = self._in_background(self._improve(self.uses), "skills")
            self._draft_from("")
            warming.cancel()
            self.hands.release()
            if self.mic:
                await _surely(self.mic.close())
                self.mic = None
            if final is UiState.HIDDEN:
                self.ui(final)
            else:
                asyncio.get_running_loop().create_task(self._hide_later(self.task))

    async def _say_out(self, voice: asyncio.Task | None, at_least: float = 0.0) -> int | None:
        """Let our voice finish, unless the user speaks. Returns where in the sound to listen from."""
        assert self.mic
        spoken = asyncio.ensure_future(asyncio.gather(
            asyncio.sleep(at_least), *([asyncio.wait({voice})] if voice else [])))
        heard = self._watch_for_words(lambda: False) if self.config.interrupt != "off" else None
        try:
            await asyncio.wait({spoken, heard} if heard else {spoken}, return_when=asyncio.FIRST_COMPLETED)
            if not spoken.done():
                if heard and not heard.exception():
                    self._hush()
                    return heard.result()
                await spoken
            if heard and self.saying.gain < 1:  # a sound at the very end: was it the user?
                await asyncio.wait({heard}, timeout=2.5)
                if heard.done() and not heard.exception():
                    return heard.result()
            return None
        finally:
            for t in (spoken, heard):
                if t:
                    t.cancel()
            await asyncio.gather(*(t for t in (spoken, heard) if t), return_exceptions=True)

    def _watch_for_words(self, busy: Callable[[], bool], wanted: Callable[[str], bool] = lambda text: True) -> asyncio.Task[int]:
        assert self.mic
        return asyncio.create_task(interruption(self.mic, self.ai.transcriber, self.config.language, self.saying, busy, wanted))

    def _occupied(self) -> bool:
        """While a question or an approval is open, the user's words belong to that."""
        silent = self.voice is None or self.voice.done()
        return bool(self.hearing or self.answer) or (self.config.interrupt == "speaking" and silent)

    async def _carry_out(self, goal: str) -> tuple[str, int | None]:
        """The result, or where in the sound the user interrupted."""
        self.ui(UiState.THINKING, text=goal)
        # Asked while the plan for an ordinary request is already being made, so that one does not wait.
        long, _ = await asyncio.gather(self._long_task(goal), self._focus_back())
        self.goal = goal
        self._arm()
        agent = self._agent()
        self.doer = long or agent
        work = asyncio.create_task(self._work_long(long) if long else agent.run(goal, self.draft))
        heard = self._watch_for_words(self._occupied, asks_to_stop if long else lambda text: True) if self.config.interrupt != "off" else None
        try:
            await asyncio.wait({work, heard} if heard else {work}, return_when=asyncio.FIRST_COMPLETED)
            if not work.done() and heard and not heard.exception():
                self._hush()
                print("interrupted: someone spoke", flush=True)
                self.journal.add("interrupted", "someone spoke")
                return "", heard.result()
            if not work.done() and heard:  # it ended by itself, so words stop nothing any more
                print(f"listening for an interruption ended: {heard.exception()}", flush=True)
                self.ui(UiState.ACTING, label=self.heading, text=goal, sub="I cannot hear you now. Press Esc twice to stop")
            result = await work
            if not long and self.config.improve_skills and agent.site:
                self.uses.append(Use(agent.site, goal, result, tuple(agent.on_site)))
            return result, None
        finally:
            # Nothing may go on acting after this, whether the user spoke, stopped it or it ended.
            for t in (work, heard):
                if t:
                    t.cancel()
            stopped = await _surely(asyncio.gather(*(t for t in (work, heard) if t), return_exceptions=True))
            self.hands.release()
            self._disarm()
            if stopped:
                raise asyncio.CancelledError

    def _so_far(self) -> str:
        match self.doer:  # not self.long, which is gone as soon as it is finished
            case Agent(): return self.doer.so_far()
            case Errand(): return self.doer.agent.so_far()
            case LongTask() if self.doer.parts: return self.doer.report()
        return "not known"

    def _agent(self, notes: str = "", steps: int = 15, errand: Notes | None = None) -> Agent:
        # The quick planners take the first thing that fits. In an errand it is worth a second or two more to see them all.
        return Agent(self.ai.thinker if errand and self.ai.thinker else self.ai.planner, self.ai.judge, self.hands, self._emit, self._confirm, self._reply,
                     see=observe, active=hypr.active_address, talk=self._talk(), max_steps=steps,
                     terminal=self.config.terminal, eyes=self._eyes(), auto=self.config.approve == "auto", never=self.config.approve == "never", notes=notes, errand=errand)

    async def _long_task(self, goal: str) -> LongTask | Errand | Learning | None:
        if not self.config.long_tasks or not self.ai.thinker:
            return None
        kind, resumed = await asyncio.gather(kind_of(self.ai.judge, goal), goes_on(self.ai.judge, goal, self.long.goal) if self.long else asyncio.sleep(0, False))
        if self.long and resumed:
            if isinstance(self.long, Errand):
                self.long.agent.hear(goal)
            return self.long
        if kind in {"errand", "several"}:
            notes = Notes(picks=Picks() if kind == "several" else None)
            self.long = Errand(goal, self._agent(steps=Errand.STEPS, errand=notes), notes, self.ai.thinker, self.config.long_minutes)
            return self.long
        if kind == "learn":
            self.study = None
            return Learning(goal, self.ai.thinker, self.ai.judge, self._visit, self._explore, self._head)
        if not kind:
            return None
        self.long = LongTask(goal, self.ai.thinker, self.ai.judge, self.ai.searcher, self._go, self._head,
                             self.config.answers_in, self.config.long_minutes, self.memory if self.config.remember_plans else None)
        return self.long

    async def _explore(self, goal: str, site: str, notes: str, seconds: float) -> Try:
        """One task while learning a site. Nobody is asked, and nothing is done that is more than looking."""
        busy = False

        async def refuse(label: str, why: str) -> bool:
            nonlocal busy
            busy = busy or why.startswith("safety check unavailable")
            return False

        async def no_answer(question: str) -> str:
            return "nobody is here to answer; leave it"

        async def within(cmd: Command, screen: Screen) -> str:
            return beyond_looking(cmd, screen, site_of((await asyncio.to_thread(_page)).address), site)

        def emit(kind: str, text: str) -> None:
            if kind != "say":  # it reports at the end
                self._emit(kind, text)
        # Without what is known about the user: it must not end up on the site or in the notes.
        agent = Agent(self.ai.planner, self.ai.judge, self.hands, emit, refuse, no_answer, see=observe, active=hypr.active_address,
                      talk=Talk("English"), max_steps=14, terminal=self.config.terminal, eyes=self._eyes(), trial=notes, within=within)
        tried = await self._tried(agent, goal, seconds)
        if busy or any("it could not be checked" in line for line in tried.log):
            raise ProviderError("the models are too busy")
        return tried

    async def _tried(self, agent: Agent, goal: str, seconds: float) -> Try:
        try:
            result = await asyncio.wait_for(agent.run(goal), seconds)
        except TimeoutError:
            result = "stopped: this took too long"
        now = await asyncio.to_thread(observe)
        return Try(result, list(agent.history), "" if now.blocked else now.text(), shown=set(agent.shown))

    async def _visit(self, address: str) -> Front:
        """Every visit has a tab of its own, and the one before it is closed."""
        if address:
            known = {t.node for t in await asyncio.to_thread(tabs)}
            await asyncio.to_thread(self.hands.web, address)
            former, self.study = self.study, next((t for t in await asyncio.to_thread(tabs) if t.selected and t.node not in known), None)
            if former:
                with contextlib.suppress(RuntimeError):
                    await asyncio.to_thread(self.hands.close_tab, former)
        for _ in range(20):
            page = await asyncio.to_thread(_page)
            if page.address and not page.loading:
                break
            await asyncio.sleep(0.2)
        if not page.address:
            return Front()
        await asyncio.sleep(0.5)  # many pages fill themselves in after they have loaded
        now = await asyncio.to_thread(observe)
        if now.blocked:
            return Front()
        try:
            text = await asyncio.to_thread(read, page.window)
        except RuntimeError:
            text = ""
        controls = "\n".join(f"{e.role}: {e.name}" for e in now.elements if e.name and in_page(now, e))  # and no other window or tab
        return Front(page.address, page.title, f"{controls[:4000]}\n{text}")

    async def _work_long(self, task: LongTask | Errand | Learning) -> str:
        self._draft_from("")  # that one was for a request of a few steps
        try:
            result = await task.run()
            if task is self.long and not (isinstance(task, Errand) and result.startswith("stopped")):
                self.long = None
            self.player = None
            return result
        finally:  # stopped or interrupted: "go on" finds it in self.long
            self.heading = None

    def _head(self, heading: str, about: str) -> None:
        self.heading = heading
        self.ui(UiState.ACTING, label=heading, text=about)

    async def _go(self, part: Part, goal: str, notes: str, seconds: float) -> Try:
        """One try at one part of a long task."""
        if part.fast and self.ai.thinker:
            player = self.player = self.player if self.player and self.player.part == part.title else Player(
                self.ai.thinker, self.ai.judge, self.hands, self._confirm, lambda label: self._emit("act", label), part.title,
                find=lambda goal: self._agent(steps=12).run(goal), recall=self.memory.program if self.config.remember_plans else None,
                never=self.config.approve == "never")
            if address := player.address or part.address:
                await self._agent(steps=6).run(f"open {address}, unless it is already in front")
            result = await player.play(goal, notes, seconds)
            now = await asyncio.to_thread(observe)
            return Try(result, [*(line for r in player.rounds[-2:] for line in (*r.log[-10:], *r.story[-6:])),
                                *(f"program {n} ran {r.seconds:.0f} s and ended {r.ended[:160]}, and then the page said: {r.page[:140]}" for n, r in enumerate(player.rounds[-8:], 1))],
                       "" if now.blocked else now.text(), player.best_page(), player.shown,
                       player.address, player.programs(8))
        return await self._tried(self._agent(notes or "(nothing is known yet)", steps=80), goal, seconds)

    def _eyes(self) -> Eyes | None:
        if not (self.ai.vision and self.config.pictures):
            return None
        return Eyes(self.ai.vision, aim=self.ai.aim, fps=self.config.vision_fps,
                    pixels=self.config.vision_coordinates == "pixels")

    def _talk(self) -> Talk:
        return Talk(self.config.answers_in, tuple(self.earlier[-4:]), self.facts.known if self.facts and self.config.remember_me else ())

    def _about(self, work: Coroutine[None, None, None]) -> None:
        """Facts about the user come and go in the background: nobody waits for them, and no request fails without them."""
        if not self.config.remember_me:
            return work.close()
        self._in_background(work, "facts")

    async def _improve(self, uses: list[Use]) -> None:
        for use in uses[-5:]:
            try:
                if self.ai.thinker and (done := await improve(self.ai.thinker, self.ai.judge, use)):
                    print(f"skills: {done}", flush=True)
            except Exception as e:  # the others may still work
                print(f"skills: {type(e).__name__}: {e}"[:300], flush=True)

    def _in_background(self, work: Coroutine[None, None, None], what: str) -> asyncio.Task[None]:
        async def run() -> None:
            try:
                await work
            except Exception as e:
                print(f"{what}: {type(e).__name__}: {e}"[:300], flush=True)
        task = asyncio.create_task(run())
        self.learning.add(task)
        task.add_done_callback(self.learning.discard)
        return task

    async def _learn(self, facts: Facts, said: list[str]) -> None:
        print(f"facts: {len(await facts.learn(said))} new", flush=True)

    async def _focus_back(self) -> None:
        """Wait only as long as it takes for the app underneath to get the keyboard back."""
        for _ in range(12):
            await asyncio.sleep(0.01)
            if await asyncio.to_thread(hypr.active_address) == self.front:
                return

    def _draft_from(self, text: str) -> None:
        """Plan ahead from what was heard so far. Nothing is done until the sentence is final."""
        if self.draft and same_words(self.draft.goal, text):
            return
        if self.draft:
            self.draft.cancel()
        if self.facts and self.facts.more and text:  # for the next draft, a few words later
            self._about(self.facts.look_up(text))
        self.draft = Draft(self.ai.planner, self.ai.judge, lambda: observe(self.front), text, [],
                           talk=self._talk(), eyes=self._eyes(), playing=describe, open_tabs=tabs) if text else None

    async def _hide_later(self, owner) -> None:
        await asyncio.sleep(self.config.result_seconds)
        if self.voice:
            await asyncio.wait({self.voice})
        if self.task is owner:
            self.ui(UiState.HIDDEN)

    async def _get_request(self, note: str = "", first: bool = True, question: bool = False,
                           since: int | None = None) -> str:
        """Speech or typing, whichever finishes first. Typing turns the microphone off."""
        # After the first request the user may be working in the app, so leave the keyboard there.
        self.show(UiUpdate(state=UiState.LISTENING, sub=note, hint=self.config.hint, grab=first or question,
                           label=None if first or question else "Anything else?"))
        self.typed = asyncio.get_running_loop().create_future()
        self.hearing = asyncio.create_task(self._hear(
            note, question, self.config.listen_seconds if first or question else self.config.follow_up_seconds, since))
        try:
            await asyncio.wait({self.typed, self.hearing}, return_when=asyncio.FIRST_COMPLETED)
            if self.typed.done():
                return self.typed.result()
            if not self.hearing.cancelled():
                return self.hearing.result()
            self.ui(level=0.0, sub=note or "Press Enter to go")
            return await self.typed
        finally:
            self.hearing.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self.hearing
            self.hearing = None

    async def _mic(self, since: int | None) -> AsyncIterator[bytes]:
        assert self.mic
        async for chunk in self.mic.listen(since):
            self.ui(level=loudness(chunk))
            yield chunk

    async def _hear(self, note: str, question: bool, seconds: float, since: int | None) -> str:
        spoke = asyncio.Event()

        async def settle(text: str) -> None:
            await asyncio.sleep(0.12)  # skip partials that are still changing
            self._draft_from(text)

        settling: asyncio.Task | None = None

        heard_so_far = ""

        async def run() -> str:
            nonlocal settling, heard_so_far
            async for heard in self.ai.transcriber.listen(self._mic(since), self.config.language, self.config.pause_ms):
                text = heard.text
                if text:
                    heard_so_far = text
                    spoke.set()
                    self.ui(text=text, sub=note)
                if settling:
                    settling.cancel()
                if heard.kind == "final":
                    return text
                if text and not question:  # answers to a question are not new requests
                    settling = asyncio.create_task(settle(text))
            return ""
        job = asyncio.create_task(run())
        try:
            with contextlib.suppress(asyncio.TimeoutError):
                gate = asyncio.create_task(spoke.wait())
                await asyncio.wait({job, gate}, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
                gate.cancel()
            return await job if spoke.is_set() or job.done() else ""
        except ProviderError:
            self.journal.add("note", f"heard until then: {heard_so_far}")
            raise
        finally:
            job.cancel()
            if settling:
                settling.cancel()  # must not start planning after the request is over
            await asyncio.gather(job, return_exceptions=True)

    # agent callbacks

    def _emit(self, kind: str, text: str) -> None:
        if kind == "secret":
            return self.journal.hide(text)
        if kind != "target":
            self.journal.add(kind, text)
        if kind == "act":
            self.ui(UiState.ACTING, label=self.heading, text=self.goal, sub=text)
        elif kind == "target":
            x, y = text.split(",")
            self.ui(ring=Point(x=int(x), y=int(y)))
        elif kind == "say":
            self.ui(UiState.ACTING, label=self.heading, text=text)
            self._speak(text)
        elif kind == "time":
            print(text, flush=True)

    async def _confirm(self, label: str, why: str) -> bool:
        if self.config.approve == "never":
            self.journal.add("question", f"{label} ({why}): not asked, went ahead")
            return True
        self._disarm()  # moving the mouse to the button must not count as "stop"
        self.answer = asyncio.get_running_loop().create_future()
        self.ui(UiState.CONFIRM, text=label, sub=why)
        try:
            ok = await self.answer
        finally:
            self.answer = None
        self.ui(UiState.ACTING if ok else UiState.ERROR, text=self.goal)
        self.journal.add("question", f"{label} ({why}): {'yes' if ok else 'no'}")
        await asyncio.sleep(0.25)
        self._arm()
        return ok

    async def _reply(self, question: str) -> str:
        self._disarm()
        self.ui(UiState.THINKING, label="Question", text=question)
        since = await self._say_out(voice) if (voice := self._speak(question)) else None
        answer = await self._get_request(question, question=True, since=since)
        self.ui(UiState.THINKING, text=answer)
        self.journal.add("question", f"{question} {answer}")
        await asyncio.sleep(0.12)
        self._arm()
        return answer or "(no answer)"

    def _arm(self) -> None:
        task = self.task
        self.watcher = asyncio.create_task(watch(self.stop, task.cancel))

        def ended(t):
            if not t.cancelled() and t.exception():
                self.stop.reason = str(t.exception())
                task.cancel()
        self.watcher.add_done_callback(ended)

    def _disarm(self) -> None:
        if self.watcher:
            self.watcher.cancel()
            self.watcher = None
