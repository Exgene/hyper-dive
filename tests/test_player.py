"""How programs find things in a picture."""
from dataclasses import dataclass

from hyperdive.player import matching
from hyperdive.screen import Box

PICTURE = """
................
..##...##....#..
..##...##....#..
.......#######..
..#.............
..#..###........
..####.#........
"""


@dataclass
class Picture:
    rows: list[str]

    def row(self, x: int, y: int, width: int) -> bytes:
        line = b"".join((bytes([200, 100, 0, 9]) if c == "#" else bytes([9, 9, 9, 9])) * 4 for c in self.rows[y // 4])
        return line[x * 4:(x + width) * 4]


def test_areas_of_a_colour_are_whole_even_if_their_parts_meet_late():
    picture = Picture(PICTURE.split())
    area = Box(0, 0, 64, 28)
    assert sorted(matching(picture, area, [10, 90, 190], 20)) == [(2, 1, 3, 2), (2, 4, 7, 6), (7, 1, 13, 3)]  # type: ignore[arg-type]
    assert matching(picture, area, [90, 90, 190], 20) == []  # type: ignore[arg-type]
