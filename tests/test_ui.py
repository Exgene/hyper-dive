"""The popup's logic, without a display. How it looks is checked by eye with hyperdive.ui_demo."""
import ast
import io
import re
import sys
from pathlib import Path

import pytest

pytest.importorskip("gi")
try:
    from hyperdive import shaders, ui, ui_demo
except OSError:
    pytest.skip("gtk4-layer-shell is not installed", allow_module_level=True)
from hyperdive.types import UiEvent, UiState, UiUpdate


def test_none_leaves_fields_alone():
    s = ui.Shown()
    assert s.apply(UiUpdate(state=UiState.ACTING, text="goal", sub="step 1", label="Busy"))
    assert not s.apply(UiUpdate(level=0.5))
    assert not s.apply(UiUpdate(state=UiState.ACTING, sub="step 2"))
    assert s == ui.Shown(UiState.ACTING, "goal", "step 2", "Busy")


def test_new_state_clears_what_it_omits():
    s = ui.Shown(UiState.ACTING, "goal", "step", "Busy")
    assert s.apply(UiUpdate(state=UiState.DONE, text="ok"))
    assert s == ui.Shown(UiState.DONE, "ok", "", "")


def test_empty_text_clears():
    s = ui.Shown(UiState.LISTENING, "heard", "why")
    s.apply(UiUpdate(text=""))
    assert (s.text, s.sub) == ("", "why")


def test_every_visible_state_has_a_style():
    assert set(ui.STYLES) == set(UiState) - {UiState.HIDDEN}


@pytest.mark.parametrize("dt", [1 / 165, 1 / 60, 0.05])
def test_spring_arrives_at_any_frame_rate(dt):
    spring = ui.Spring(300, 27, value=0.0, target=1.0)
    peak = 0.0
    for _ in range(int(1 / dt)):
        spring.step(dt)
        peak = max(peak, spring.value)
    assert spring.value == pytest.approx(1.0, abs=0.01)
    assert 1.0 < peak < 1.1  # a little life, no wobble


def test_look_is_gone_only_after_the_exit():
    look = ui.Look(style=ui.STYLES[UiState.ACTING], visible=True)
    look.open.target = 1.0
    for _ in range(60):
        look.tick(1 / 60)
    assert look.edge > 0.9 and not look.gone
    look.visible, look.open.target = False, 0.0
    assert not look.gone
    for _ in range(60):
        look.tick(1 / 60)
    assert look.gone


def test_reduced_motion_is_slower():
    calm, lively = ui.Look(calm=True), ui.Look()
    before = calm.phase
    calm.tick(0.05)
    lively.tick(0.05)
    assert 0 < calm.phase - before < (lively.phase - before) / 3


def test_events_are_typed_lines(monkeypatch):
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    ui.send(UiEvent(event="submit", text="गाना"))
    assert UiEvent.model_validate_json(out.getvalue()) == UiEvent(event="submit", text="गाना")


def test_lost_server_does_not_raise(monkeypatch):
    class Gone(io.StringIO):
        def write(self, _s):
            raise BrokenPipeError
    monkeypatch.setattr(sys, "stdout", Gone())
    ui.send(UiEvent(event="dismiss"))


def test_shader_uniforms_match_what_python_sets():
    declared = set(re.findall(r"\b(\w+)\s*[,;]", " ".join(
        line for src in (shaders.CARD, shaders.EDGE, shaders.RING) for line in src.splitlines() if "uniform" in line)))
    used = set(re.findall(r's(?:elf)?\.set\("(\w+)"', Path(ui.__file__).read_text()))
    assert used <= declared


def test_popup_does_not_depend_on_the_core():
    tree = ast.parse(Path(ui.__file__).read_text())
    ours = {alias.name if node.module is None else node.module for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.level for alias in node.names}
    assert ours == {"shaders", "types"}


def test_demo_shows_every_state():
    assert {s.update.state for s in ui_demo.SCENES} - {None} == set(UiState)
