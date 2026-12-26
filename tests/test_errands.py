"""Errands: one goal, many steps, busy models, and a user who interrupts."""
import asyncio

import pytest
from test_hyperdive import Fake, Hands, no_waiting  # noqa: F401  the fixture makes waiting short

from hyperdive import agent as agents
from hyperdive.agent import Agent
from hyperdive.errand import Errand, Notes
from hyperdive.screen import Element, Screen
from hyperdive.several import Picks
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


class Inbox(Hands):
    """Two pages. What leaves the first is replaced from the second, so everything moves up."""
    def __init__(self) -> None:
        super().__init__()
        self.names, self.page, self.archived = [f"{kind} {n}" for n in range(1, 6) for kind in ("Offer", "Friend")], 0, list[str]()

    def screen(self) -> Screen:
        window = Window("0x1", "helium", f"Inbox {self.page} {len(self.names)}", 1, 0, 0, 800, 600, active=True)
        shown = self.names[5 * self.page:5 * self.page + 5]
        rows = [Element(i + 1, "button", f"Archive {name}", 700, 50 * i + 50, context=name) for i, name in enumerate(shown)]
        return Screen([window], [*rows, Element(8, "button", "Newer", 100, 500, ("disabled",) * (not self.page)),
                                 Element(9, "button", "Older", 200, 500, ("disabled",) * self.page)])

    def click(self, x, y, *args, **kw):
        if y == 500:
            self.page = int(x == 200)
        else:
            self.archived.append(self.names.pop(5 * self.page + y // 50 - 1))
        return super().click(x, y, *args, **kw)


class Sorting(Models):
    """Every press may lose something. Offers are what is meant, but for the last one nobody can tell."""
    back = 0.97

    async def judge(self, state, questions):
        if "Things on the page" in state:
            rows = [line for line in state.splitlines() if line[0].isdigit()]
            return [p for row in rows for p in ((0.5, 0.9) if "Offer 5" in row else (0.95, 0.05) if "Offer" in row else (0.05, 0.05))]
        if "destroy it for good" in questions[-1]:
            return [self.back, 0.06]
        return [0.79 if "Archive" in q else p for q, p in zip(questions, await super().judge(state, questions))]


@pytest.mark.parametrize("back, questions", [(0.97, 1), (0.3, 4)])
async def test_only_what_was_gathered_is_touched_after_one_yes(back, questions, monkeypatch):
    """Whatever the planner presses, and also when the list moves up. What may be gone for good is asked about each time."""
    monkeypatch.setattr(agents, "PATIENT", (0.0, 0.0, 0.0))
    inbox, asked = Inbox(), list[str]()
    models = Sorting("click 1\nlook", "pick 1\npick 2\npick 3\npick 5\nlook", "picked Archive", "click 9\nlook", "pick 2\npick 4\npicked Archive",
                     "click 2\nlook", "click 8\nlook", "click 2\nlook", *["click 1\nlook", "click 2\nlook", "click 3\nlook", "click 4\nlook"] * 3, "done all archived")
    models.back = back

    async def confirm(label: str, why: str) -> bool:
        asked.append(label)
        return True
    notes = Notes(picks=Picks())
    doer = Agent(models, models, inbox, lambda *_: None, confirm, confirm, see=inbox.screen, active=lambda: "0x1", max_steps=99, errand=notes, auto=True)
    result = await doer.run("archive all offers")
    assert sorted(inbox.archived) == ["Offer 1", "Offer 2", "Offer 3", "Offer 4"], result
    assert len(asked) == questions and "Offer 5" in result
