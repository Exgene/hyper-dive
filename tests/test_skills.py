"""A skill is read for its own app, site or name, and for nothing else."""
import os
from types import SimpleNamespace

from hyperdive import skills
from hyperdive.skills import Skills
from hyperdive.types import Window


def window(app: str) -> Window:
    return Window("0x1", app, "A title", 1, 0, 0, 800, 600, active=True)


def test_only_the_right_skill_is_read(tmp_path, monkeypatch, capsys):
    ours, mine = tmp_path / "ours", tmp_path / "mine"
    (mine / "bank").mkdir(parents=True), ours.mkdir()
    (ours / "music.md").write_text("---\nname: Tunes\napps: Tunes-App  # its class, or so\nwords: गाना, my songs\n---\nours")
    (ours / "shop.md").write_text("---\nname: Shop\nsites: https://www.shop.example/start\n---\nuse the cart")
    (mine / "bank" / "SKILL.md").write_text("---\nname: Bank\nsites: [bank.example]\n---\nuse the menu")
    (mine / "broken.md").write_text("no head")
    known, address = Skills(ours, mine), "https://eu.shop.example/x?y=bank.example"
    monkeypatch.setattr(skills.web, "browser_of", lambda w: w.app == "browser" or None)
    monkeypatch.setattr(skills.web, "pages", lambda w: [SimpleNamespace(address=address)])

    def names(goal: str, app: str) -> list[str]:
        return [s.name for s in known.fitting(goal, window(app))]
    assert names("pause", "tunes-app") == ["Tunes"]
    assert names("pause", "browser") == ["Shop"]
    assert names("एक गाना चलाओ", "terminal") == ["Tunes"] and names("open my songs", "browser") == ["Shop", "Tunes"]
    assert names("go shopping for tunesmiths", "terminal") == []
    address = "https://shop.example.evil.test/bank.example"
    assert names("pay", "browser") == []
    assert "broken.md is not used" in capsys.readouterr().out
    (mine / "music.md").write_text("---\nname: Tunes\napps: tunes-app\n---\nmine")  # theirs replaces ours, at once
    assert known.fitting("pause", window("tunes-app"))[0].text == "mine"
    os.remove(mine / "music.md")
    assert known.fitting("pause", window("tunes-app"))[0].text == "ours"
    assert all(s.apps or s.sites for s in Skills(skills.OURS).all())
