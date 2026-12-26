"""Errands: one goal, many steps, busy models, and a user who interrupts."""
import asyncio

import pytest
from test_hyperdive import Fake, Hands, no_waiting  # noqa: F401  the fixture makes waiting short

from hyperdive import agent as agents
from hyperdive.agent import Agent
from hyperdive.errand import Errand, Notes
from hyperdive.screen import Element, Screen
from hyperdive.types import ProviderError, Window


class Shop(Hands):
    """A form with a button that pays. While `slow`, a press takes so long that the user can interrupt it."""
    slow = False

    def screen(self) -> Screen:
        window = Window("0x1", "helium", f"Checkout {len(self.log)}", 1, 0, 0, 800, 600, active=True)
        return Screen([window], [Element(1, "entry", "Name", 10, 20), Element(2, "button", "Pay Rs 4,720", 30, 40), Element(3, "button", "Confirm", 50, 60)])


class Models(Fake):
    """Busy at the given calls."""
    busy: tuple[int, ...] = ()

    async def stream(self, messages):
        if len(self.seen) in self.busy:
            self.seen.append(messages)
            raise ProviderError("too many requests")
        async for piece in super().stream(messages):
            yield piece

    async def judge(self, state, questions):
        if "what it says is true" in questions[-2:][0]:
            return [0.0, 1.0, 1.0, 0.0]
        return await super().judge(state, questions)


def errand(models: Models, shop: Shop, monkeypatch: pytest.MonkeyPatch) -> tuple[Errand, list[str]]:
    monkeypatch.setattr(agents, "PATIENT", (0.0, 0.0, 0.0))
    notes, asked = Notes(plan="- one ticket"), list[str]()

    async def confirm(label: str, why: str) -> bool:
        asked.append(label)
        return True

    async def reply(question: str) -> str:
        return "Kavya Rao, on 9 February"
    doer = Agent(models, models, shop, lambda *_: None, confirm, reply, see=shop.screen, active=lambda: "0x1", max_steps=Errand.STEPS, errand=notes)
    return Errand("book a ticket and pay", doer, notes, models, 1), asked


async def test_what_the_user_said_stays_in_view_and_busy_models_do_not_end_it(monkeypatch):
    models = Models("ask Who flies, and when?", *["key tab\nlook", "note the best so far is Rs 4,720\nlook"] * 14, "done booked")
    models.busy = (3, 4, 20)
    work, _ = errand(models, Shop(), monkeypatch)
    assert await work.run() == "booked"
    last = models.seen[-1][1].content
    assert "Kavya Rao, on 9 February" in last.split("NOTES")[1] and "the best so far" in last and "- one ticket" in last


@pytest.mark.parametrize("button, more, presses", [(2, "", 1), (2, "click 1\ntype Kavya\n", 1), (3, "", 1), (3, "click 1\ntype Kavya\n", 2)])
async def test_after_an_interruption_nothing_is_paid_twice(button, more, presses, monkeypatch):
    """What may have been paid never is again. A form may be sent once more after it was corrected, if the user says so."""
    models, shop = Models(f"click {button}\nlook", f"{more}look", f"click {button}\nlook", "done paid", "done paid"), Shop()
    work, asked = errand(models, shop, monkeypatch)
    pressed = asyncio.Event()
    act = work.agent._act

    async def interrupted(cmd, *args, **kw):
        result = await act(cmd, *args, **kw)
        if cmd.verb == "click" and cmd.arg == str(button) and not pressed.is_set():
            pressed.set()
            await asyncio.sleep(10)
        return result
    monkeypatch.setattr(work.agent, "_act", interrupted)
    first = asyncio.create_task(work.run())
    await pressed.wait()
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)
    work.agent.hear("continue")
    assert await work.run() == "paid"
    place = {2: (30, 40), 3: (50, 60)}[button]
    assert shop.log.count(("click", *place)) == presses == len(asked)
    assert "interrupted in the middle" in models.seen[1][1].content and "continue" in models.seen[1][1].content
