"""A second request for the same thing goes straight to the pages, with what was learned."""
import asyncio

from hyperdive.longtask import LongTask, Lesson, Try
from hyperdive.memory import Memory, Part, Program

PAGE = "https://games.example/tests/chimp"


class Sure:
    """Says that every plan is the same thing, unless told otherwise."""
    def __init__(self, sure: float) -> None:
        self.sure = sure

    async def judge(self, state: str, questions: list[str]) -> list[float]:
        return [self.sure] * len(questions)


class Known(LongTask):
    planned = 0
    finished = True

    async def _look_up(self) -> str:
        return ""

    async def _plan(self, facts: str) -> list[Part]:
        self.planned += 1
        return [Part(title="Chimp", goal="play it", how="in order", address="https://games.example/guessed", fast=True)]

    async def _judged(self, part, tried) -> Lesson:
        return Lesson(finished=self.finished, lesson="click faster", best=2 if self.finished else 0)


def test_what_worked_is_used_again(tmp_path):
    memory, program = Memory(tmp_path / "learned.json"), Program(source="click(1, 2)", place=(0, 0, 9, 9))
    seen: list[tuple[str, str]] = []

    async def go(part: Part, goal: str, notes: str, seconds: float) -> Try:
        seen.append((part.address, notes))
        return Try("level 9", address=address, programs=[None, program])

    def ask(goal: str, sure: float = 0.0, finished: bool = True) -> int:
        task = Known(goal, None, Sure(sure), None, go, lambda *_: None, memory=memory)
        task.finished = finished
        asyncio.run(task.run())
        return task.planned

    address = PAGE
    assert ask("Play the chimp test!") == 1
    assert ask("play the chimp test") == 0 and seen[-1][0] == PAGE and "click faster" in seen[-1][1]
    assert memory.program(PAGE + "/").source == program.source
    assert (tmp_path / "learned.json").stat().st_mode & 0o77 == 0  # nobody else reads what was asked
    assert ask("try the chimp game", 0.9) == 0  # other words
    assert ask("play the typing test", 0.13) == 1  # another thing
    assert ask("play the typing test", finished=False) == 0
    assert ask("play the typing test") == 1  # the plan did not work any more, so it was dropped
    address = PAGE + "?token=secret"
    assert ask("open my report") == 1
    assert memory.program(address) is None and "secret" not in (tmp_path / "learned.json").read_text()
    (tmp_path / "learned.json").write_text("{broken")
    assert ask("play the chimp test") == 1
