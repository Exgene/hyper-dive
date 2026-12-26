"""What browser evals found: made-up numbers, and lists that a page draws anew."""
import asyncio

from hyperdive.commands import Command
from hyperdive.guard import Checker
from hyperdive.screen import Element, Screen, changes
from hyperdive.types import Window


class Suspicious:
    """Calls everything made up that it is asked about."""
    async def judge(self, state: str, questions: list[str]) -> list[float]:
        return [1.0 if "made up" in q else 0.0 for q in questions]


def verdict(goal: str, text: str, field: Element, known: str = "Checkout") -> str:
    async def ask() -> str:
        checker = Checker(Screen([Window("0x1", "helium", "Checkout", 1, 0, 0, 900, 900, active=True)], [field]), goal, Suspicious())
        checker.known = known
        await checker.check(Command("click", "1"))
        return (await checker.check(Command("type", text))).action
    return asyncio.run(ask())


def test_only_numbers_that_nobody_gave():
    pin = Element(1, "entry", "PIN code", 5, 5, value="5700")
    empty = Element(1, "entry", "PIN code", 5, 5)
    assert verdict("the PIN code is 5700", "00", pin) == "deny"
    assert verdict("fill in the form", "9876543210", empty) == "deny"
    assert verdict("the PIN code is 570 001", "570001", empty) == "allow"
    assert verdict("copy the price", "55", empty, known="Red tulip Rs 55") == "allow"
    assert verdict("my name is Asha", "Asha", empty) == "allow"
    assert verdict("look for the moon film", "Apollo 13", Element(1, "entry", "Search", 5, 5)) == "allow"


def test_a_box_in_a_list_drawn_anew_is_the_same_box():
    def drawn(turn: str, *ticked: str) -> Screen:
        boxes = [Element(n, "check box", name, 5, 20 * n, ("checked",) if name in ticked else (), node=(turn, str(n)))
                 for n, name in enumerate(("Buy rice", "Water the plants"), 1)]
        return Screen([Window("0x1", "helium", "My list", 1, 0, 0, 900, 900, active=True)], boxes, nodes=frozenset(b.node for b in boxes if b.node))
    assert changes(drawn("a"), drawn("b", "Buy rice")) == "“Buy rice” is now checked"
    assert changes(drawn("a"), drawn("b")) == ""


def test_one_more_of_the_same_in_a_list_drawn_anew_is_told_as_that():
    def drawn(turn: str, *names: str) -> Screen:
        rows = [Element(n, "button", name, 5, 20 * n, node=(turn, str(n))) for n, name in enumerate(names, 1)]
        return Screen([Window("0x1", "helium", "My list", 1, 0, 0, 900, 900, active=True)], rows, nodes=frozenset(r.node for r in rows if r.node))
    assert changes(drawn("a", "Rent", "Rice"), drawn("b", "Rent", "Rice", "Rent")) == "new: “Rent”"
    assert changes(drawn("a", "Rent", "Rice", "Rent"), drawn("b", "Rent", "Rice")) == "gone: “Rent”"
