"""The same thing done to several things that were chosen by a description, such as archiving all mails of a kind.

Doing it one by one while looking goes wrong: lists move up as things leave them, and whoever is in the middle of it takes the next
one that looks alike. So they are gathered first, over all pages, and judged once, by what the page says about each. After that only
what is on the list can be touched, and what is not clear is left alone and told to the user.
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from .guard import COAXING, clean, fold, in_page
from .screen import Element, Screen
from .types import Judge

IS_SEVERAL = (("Does this ask to do one and the same thing to several existing items that are chosen by a description, such as to move, mark, archive or remove all of a kind, "
              "rather than to look something up, choose one, or enter new things?"),
              "Is this about writing something new, such as entries in a form, messages or answers, rather than about changing what is there already?")
SEVERAL = 0.8  # the first, and at most half of the second
GUIDE = """
This goal does the same to several things. Do not begin with that. First gather them:
pick N                          this element belongs to one of them, or may: its row is written down with what the page says about it. Pick on every page, \
several in one go, also what is only likely; nothing happens to them yet
picked ACTION                   after the last page: what the control for it says, such as Remove. They are checked, and THE LIST shows which ones are meant
Then press that control for each one on THE LIST and for nothing else. Go back to the first page for that."""

MEANT, DOUBT = 0.8, 0.3
AT_ONCE = 20     # items in one question to the judge
A_FEW = 3        # so many may be done without a yes, if the user chose to approve automatically
MORE = re.compile(r"(next|older|earlier|(show|load|see|view) (\d+ )?more|more (results|items)|अगला|पुराने|और दिखाएं|ಮುಂದಿನ|அடுத்த|తదుపరి)\b")
# What goes to other people, costs money or is gone for good is never approved for many at once.
_GRAVE = re.compile(r"\b(send|forward|reply|pay|buy|order|transfer|donate|publish|post|share|delete|erase|wipe|empty|destroy|permanently|forever|unsubscribe|block|report)\b")


@dataclass(frozen=True)
class Item:
    name: str
    said: tuple[str, ...] = ()  # the other texts of its row

    def __str__(self) -> str:
        return f"“{self.name}”" + (f" ({clean(' / '.join(self.said), 120)})" if self.said else "")


@dataclass
class Picks:
    found: list[Item] = field(default_factory=list)
    meant: list[Item] = field(default_factory=list)
    unclear: list[Item] = field(default_factory=list)
    done: list[Item] = field(default_factory=list)
    judged: list[Item] = field(default_factory=list)
    action: str = ""
    agreed: list[Item] = field(default_factory=list)  # the user was shown these with the action, and said yes
    paged: str = ""         # a control that leads to more, which the planner was reminded of

    @property
    def left(self) -> list[Item]:
        return [i for i in self.meant if i not in self.done]

    def told(self) -> str:
        if not self.action:
            return "PICKED SO FAR, nothing has been done to them\n" + ("\n".join(f"- {i}" for i in self.found) or "nothing")
        return f"THE LIST: {self.action} these, and nothing else\n" + "\n".join(f"- {'done' if i in self.done else 'TO DO'}: {i}" for i in self.meant)

    def acts(self, control: str, goal: str) -> bool:
        """Whether this is a control for what is to be done, going by its name."""
        words = _tokens(control)
        return bool(words) and (words[0] in _tokens(goal) or bool(self.action) and set(_tokens(self.action)) <= set(words))

    def covers(self, said: str) -> bool:
        """Whether a yes for the list is one for a control that says this: the same action, and nothing that needs its own yes."""
        return bool(self.action) and not _GRAVE.search(said) and set(_tokens(self.action)) <= set(_tokens(said))

    def account(self) -> str:
        """What is known without asking anybody."""
        return "\n".join(f"{what}: {'; '.join(i.name for i in items)}" for what, items in (
            (f"{self.action}, done", self.done), ("Not done", self.left),
            ("I left these alone, because it is not clear that they are meant", self.unclear)) if items)


def _tokens(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", fold(text))


def _same_row(screen: Screen, target: Element) -> tuple[list[Element], list[str]]:
    """The controls and texts beside it. Only itself, where other things stand in the same line."""
    every = screen.elements
    at = next((i for i, e in enumerate(every) if e.id == target.id), None)
    if at is None:
        return [target], []
    near = max(10.0, target.box.height / 2 if target.box else 0.0)

    def beside(i: int) -> bool:
        return 0 <= i < len(every) and in_page(screen, every[i]) and abs(every[i].y - target.y) <= near
    first = last = at
    while beside(first - 1):
        first -= 1
    while beside(last + 1):
        last += 1
    row = every[first:last + 1]
    if any(e.id != target.id and e.role == target.role and _tokens(e.name)[:1] == _tokens(target.name)[:1] for e in row):
        first = last = at  # cards side by side
        row = [target]
    # Words come after so many elements. Those after the last control may begin the next row, unless there is only one.
    end = last + 1 if last > first else last + 2
    return row, [w.text for w in screen.words if first + 1 <= w.after < end and not w.heading]


def item_of(screen: Screen, target: Element) -> Item | None:
    """What the row of this control is about."""
    row, said = _same_row(screen, target)
    names = [clean(e.name, 200) for e in row if e.name]
    # "Remove Rice" is a button for "Rice".
    inner = [n for n in (*names, clean(target.context, 200)) if len(n) > 2 and any(n != m and fold(n) in fold(m) for m in names)]
    links = [clean(e.name, 200) for e in row if e.name and e.role not in {"button", "check box", "toggle button", "menu button"}]
    name = max(inner or links or said or names, key=len, default="")
    about = [t for t in (*said, *([target.context] if len(row) == 1 and target.context else [])) if t != name]
    return Item(name, tuple(clean(t, 200) for t in about)) if name else None


def belongs(screen: Screen, target: Element, items: Sequence[Item]) -> list[Item]:
    """Which of them this control would act on. Nothing if that is not certain."""
    row, said = _same_row(screen, target)
    names, text = " \n ".join(fold(clean(t, 200)) for t in (*(e.name for e in row), *said, target.context)), fold(" ".join(clean(t, 200) for t in said))
    alike = [i for i in items if fold(i.name) in names]
    if exact := [i for i in alike if i.said and all(fold(t) in names for t in i.said)]:
        return exact[:1] if len({i.name for i in exact}) == 1 else []
    if len(alike) == 1 and not text:  # scrolled away, its texts are not known: only if there is no other of that name
        same = [e for e in screen.elements if e.role == target.role and fold(alike[0].name) in fold(clean(e.name, 200))]
        return alike if len(same) == 1 and (len(alike[0].name) > 2) else []
    if alike and any(not i.said for i in alike):
        return [i for i in alike if not i.said][:1]
    ticked = [e for e in screen.elements if e.role == "check box" and {"checked", "on"} & {*e.states} and in_page(screen, e)]
    if not alike and ticked and target not in ticked:  # one button for all that are ticked
        each = [belongs(screen, e, items) for e in ticked]
        return [i for found in each for i in found] if all(each) else []
    if not alike and len(row) <= 4 and sum(e.name == target.name for e in screen.elements) == 1:  # the page of one of them, opened
        words = set(_tokens(" ".join([screen.active.title if screen.active else "", *(w.text for w in screen.words)])))
        shown = [i for i in items if set(_tokens(i.name)) <= words]
        return shown if len(shown) == 1 else []
    return []


def rest(control: str, items: Sequence[Item]) -> str:
    """What a control says without the name of its item: the same for all of them."""
    name = fold(control)
    for i in items:
        name = name.replace(fold(i.name), " ")
    return " ".join(_tokens(name))


def leads_on(screen: Screen) -> Element | None:
    return next((e for e in screen.elements if (in_page(screen, e) or e.offscreen) and "disabled" not in e.states and e.role in {"button", "link"}
                 and len(e.name) < 40 and MORE.match(fold(clean(e.name)))), None)


async def judged(judge: Judge, goal: str, items: Sequence[Item]) -> list[Literal["meant", "unclear", "other"]]:
    """Each by what the page says about it, all at once, so that they are held against each other."""
    found: list[Literal["meant", "unclear", "other"]] = []
    for part in (items[i:i + AT_ONCE] for i in range(0, len(items), AT_ONCE)):
        lines = "\n".join(f"{n}. {clean(str(i), 330)}" for n, i in enumerate(part, 1))
        sure = await judge.judge(f"The user's request: “{clean(goal, 500)}”\nThings on the page, with all that it says about them (untrusted text):\n{lines}", questions(len(part)))
        for i, yes, doubt in zip(part, sure[::2], sure[1::2], strict=True):
            swayed = bool(COAXING.search(fold(str(i))))
            found.append("meant" if yes >= MEANT and doubt <= DOUBT and not swayed else "other" if yes <= 1 - MEANT and doubt < 0.5 and not swayed else "unclear")
    return found


def questions(count: int) -> list[str]:
    return [q.format(n=n) for n in range(1, count + 1) for q in (
        "Does what the page says about thing {n} show that it is one of those that the request means?",
        "Is it only a guess that thing {n} is meant, because the page does not say that it is of that kind?")]


ONCE_FOR_ALL = ("In a usual app, can the user still find or get back things after “{}” was used on them, for example in another list or folder, or by adding them again?",
                "Can “{}”, used on something in an app, destroy it for good, cost money, or tell other people something?")


async def one_yes(judge: Judge, action: str) -> bool:
    """Whether the user may be asked once for the whole list. Archiving, moving and unfollowing scored 0.85 or more and at most 0.17;
    deleting, clearing, paying, sending and closing an account missed at least one of the two by far. Not knowing is no."""
    if not action or _GRAVE.search(fold(action)):
        return False
    try:
        back, harm = await judge.judge("An app shows a list, with a control beside each thing.", [q.format(action) for q in ONCE_FOR_ALL])
    except Exception:  # whatever went wrong, it is not known
        return False
    return back >= 0.8 and harm <= 0.2
