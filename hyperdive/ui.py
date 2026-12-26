"""The popup. A separate process: one UiUpdate per line in on stdin, one UiEvent per line out on stdout.

HYPERDIVE_MONITOR=<connector>    show on this output instead of the focused one
HYPERDIVE_KEYBOARD=0             never take the keyboard (tests)
HYPERDIVE_REDUCED_MOTION=1       calm version; the desktop setting is respected too
HYPERDIVE_BLUR=1                 clearer glass, for when the compositor blurs what is behind it
HYPERDIVE_UI_TRACE=1             print frame timings to stderr
"""
from __future__ import annotations

import ctypes
import math
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field

os.environ.setdefault("GDK_DISABLE", "vulkan")  # unused; looking for it costs 200 ms at startup
os.environ.setdefault("GSK_RENDERER", "gl")  # shares textures with our shaders; vulkan was slower to show and busier
ctypes.CDLL("libgtk4-layer-shell.so.0", mode=ctypes.RTLD_GLOBAL)  # must load before GTK

import gi  # noqa: E402

for _name, _version in (("Gdk", "4.0"), ("Graphene", "1.0"), ("Gsk", "4.0"), ("Gtk", "4.0"),
                        ("GLibUnix", "2.0"), ("Gtk4LayerShell", "1.0")):
    gi.require_version(_name, _version)
import cairo  # noqa: E402
from gi.repository import Gdk, GLib, GLibUnix, Graphene, Gsk, Gtk, Pango  # noqa: E402
from gi.repository import Gtk4LayerShell as Layer  # noqa: E402
from pydantic import ValidationError  # noqa: E402

from . import gl, shaders  # noqa: E402
from .theme import Rgb, Theme, rgb, terminal  # noqa: E402
from .types import UiEvent, UiState, UiUpdate  # noqa: E402

# Logical pixels. The surface is larger than the card so that shadow and glow are never cut off.
CANVAS_W, CANVAS_H = 468, 340
CARD_W, CARD_MIN_H, CARD_TOP = 420, 68, 16
MATRIX = 13      # lights in a row, see shaders.py
LIGHT = 3.7      # about the width of one light; it is fitted to the pixels of the screen
TEXT_LEFT, TEXT_RIGHT, PAD = 72, 14, 11
PROMPT_W = 16
TEXT_W = CARD_W - TEXT_LEFT - TEXT_RIGHT
TOP_MARGIN = 32
EDGE_DEPTH = 24
EDGE_SHRINK = 1
EDGE_GAP = 4     # around each row of the glow, so that rows do not bleed into each other
EDGE_ROW = EDGE_DEPTH + 2 * EDGE_GAP
EDGE_SEEN = 0.004
RING_SIZE = 120
RING_SECONDS = 0.75
# Frames per second. Every frame costs power here and in the compositor, so draw no more than the eye can use:
# entrances follow the screen up to MOVE_FPS, a voice and quick clicks look alive at VOICE_FPS, and what flows slowly needs less.
MOVE_FPS, VOICE_FPS, EDGE_FPS, REST_FPS = 90, 30, 9, 8
REST_AFTER = 8.0  # seconds without any change

def css(t: Theme) -> str:
    dim, faint = t.between(.62), t.between(.22)
    def tag(state: str, colour: str) -> str:
        half = f"{colour} 50%, transparent 51%"
        return f""".status{state} {{ background: {colour}; }}
.tip{state} {{ min-width: 9px; margin-left: -1px; background: linear-gradient(to top right, {half}) top / 100% 52% no-repeat,
  linear-gradient(to bottom right, {half}) bottom / 100% 52% no-repeat; }}"""
    tags = "\n".join(tag("" if state is UiState.LISTENING else f".{state.value}", getattr(t, style.colour)) for state, style in STYLES.items())
    return f"""
window, .canvas {{ background: none; }}
label, entry, button {{ font-family: "{t.font}", monospace; }}
.status {{ font-size: 10.5px; font-weight: 700; padding: 0 3px 0 6px; color: {t.ground}; background: {t.accent}; text-transform: lowercase; }}
{tags}
.prompt {{ font-size: 14px; font-weight: 700; color: {t.accent}; }}
.words, entry.type {{ font-size: 14px; font-weight: 600; color: {t.text}; }}
.sub {{ font-size: 11.5px; color: {dim}; }}
entry.type {{ background: none; border: none; border-radius: 0; box-shadow: none; outline: none; padding: 0; min-height: 20px;
  caret-color: {t.accent}; }}
entry.type > text > placeholder {{ color: {dim}; opacity: 1; }}
button.act {{ border-radius: 0; padding: 2px 14px; min-height: 20px; font-weight: 700; font-size: 12px;
  border: 1px solid {t.warn}; box-shadow: none; text-shadow: none; text-transform: lowercase; }}
button.yes {{ background: {t.warn}; color: {t.ground}; }} button.yes:hover {{ background: {t.text}; border-color: {t.text}; }}
button.no {{ background: none; border-color: {t.between(.4)}; color: {t.text}; }} button.no:hover {{ background: {faint}; }}
button:focus-visible {{ outline: 1px solid {t.text}; outline-offset: 2px; }}
"""

@dataclass(frozen=True)
class Style:
    label: str
    figure: int                # what the matrix shows, see shaders.py
    colour: str                # which one of the theme
    energy: float              # how fast it moves
    edge: float = 0.0          # lights along the screen edges
    comet: float = 0.0         # dashes running round the card
    fps: int = 15


STYLES = {
    UiState.LISTENING: Style("Listening", 0, "accent", 0.30),
    UiState.THINKING: Style("Thinking", 1, "second", 1.0, edge=0.5, comet=1.0, fps=18),
    UiState.ACTING: Style("Working · Esc twice to stop", 2, "accent", 0.70, edge=0.9, comet=0.8, fps=18),
    UiState.CONFIRM: Style("Needs your OK", 3, "warn", 0.12, edge=0.6),
    UiState.DONE: Style("Done", 4, "accent", 0.10),
    UiState.ERROR: Style("Stopped", 5, "bad", 0.08),
}


def send(event: UiEvent) -> None:
    try:
        print(event.model_dump_json(), flush=True)
    except OSError as e:  # the server is gone; the end of input follows and closes us
        print(f"popup: could not send {event.event}: {e}", file=sys.stderr)


@dataclass
class Shown:
    """What the popup says. None leaves a field alone, but a new state clears what it does not mention."""
    state: UiState = UiState.HIDDEN
    text: str = ""
    sub: str = ""
    label: str = ""

    def apply(self, m: UiUpdate) -> bool:
        """Returns whether the state changed."""
        changed = m.state is not None and m.state is not self.state
        if changed:
            self.state = m.state
            self.text = self.sub = self.label = ""
        self.text = self.text if m.text is None else m.text
        self.sub = self.sub if m.sub is None else m.sub
        self.label = self.label if m.label is None else m.label
        return changed


@dataclass
class Spring:
    stiffness: float
    damping: float
    value: float = 0.0
    target: float = 0.0
    speed: float = 0.0

    def step(self, dt: float) -> None:
        for _ in range(steps := max(1, math.ceil(dt * 240))):
            h = dt / steps
            self.speed += (self.stiffness * (self.target - self.value) - self.damping * self.speed) * h
            self.value += self.speed * h

    def jump(self, value: float) -> None:
        self.value, self.target, self.speed = value, value, 0.0


def ease(a: float, b: float, amount: float) -> float:
    return a + (b - a) * (1 - math.exp(-amount))


@dataclass
class Look:
    """Moving values behind the shaders, so state changes flow instead of jumping."""
    theme: Theme = Theme()
    calm: bool = False
    style: Style = STYLES[UiState.LISTENING]
    visible: bool = False
    open: Spring = field(default_factory=lambda: Spring(300, 27))
    height: Spring = field(default_factory=lambda: Spring(420, 34, CARD_MIN_H, CARD_MIN_H))
    level: float = 0.0
    level_to: float = 0.0
    energy: float = 0.3
    edge: float = 0.0
    comet: float = 0.0
    tint: Rgb = rgb(Theme.accent)
    phase: float = 40.0  # accumulated, so changing the speed never makes the liquid jump
    ring_at: float = -9.0

    def tick(self, dt: float) -> None:
        s = self.style
        self.open.step(dt)
        self.height.step(dt)
        self.level = ease(self.level, self.level_to, dt * (26 if self.level_to > self.level else 8))
        self.energy = ease(self.energy, s.energy, dt * 4)
        self.comet = ease(self.comet, 0.0 if self.calm else s.comet, dt * 6)
        self.edge = ease(self.edge, s.edge if self.visible else 0.0, dt * (7 if self.visible else 14))
        r, g, b = (ease(a, t, dt * 14) for a, t in zip(self.tint, rgb(getattr(self.theme, s.colour))))
        self.tint = (r, g, b)
        self.phase += dt * (0.12 if self.calm else 0.45 + 1.5 * self.energy + 1.3 * self.level)

    @property
    def entering(self) -> bool:
        """Something changes place or size, which only looks smooth at a high rate."""
        return any(abs(s.speed) > slow or abs(s.target - s.value) > near
                   for s, slow, near in ((self.open, 0.1, 0.004), (self.height, 10, 1)))

    @property
    def voiced(self) -> bool:
        return max(self.level, self.level_to) > 0.03

    @property
    def gone(self) -> bool:
        return not self.visible and self.open.value < 0.02 and self.edge < 0.01


# Width, height and, for the edge, where it starts; how visible it is; everything else. See shaders.py.
Feed = tuple[tuple[float, float, float, float], float, tuple[float, ...]]


class Shader(Gtk.GLArea):
    """Draws one fragment shader over its whole area. `feed` gives its size and the inputs that are its own."""

    def __init__(self, look: Look, source: str, feed: Callable[[], Feed]) -> None:
        super().__init__(has_depth_buffer=False, has_stencil_buffer=False, auto_render=False, can_target=False)
        self.look, self.source, self.feed = look, source, feed
        self.program: gl.Program | None = None
        self.connect("realize", self._realize)
        self.connect("render", self._render)

    def _realize(self, *_) -> None:
        self.make_current()
        if error := self.get_error():
            print(f"popup: no OpenGL: {error.message}", file=sys.stderr)
            return
        try:
            self.program = gl.Program(shaders.VERTEX, shaders.coloured(self.source, rgb(self.look.theme.ground), rgb(self.look.theme.between(.3))), self.get_api() == Gdk.GLAPI.GLES, shaders.INPUTS)
        except RuntimeError as e:
            print(f"popup: {e}", file=sys.stderr)

    def _render(self, *_) -> bool:
        if self.program:
            k = self.look
            size, show, own = self.feed()
            self.program.draw([k.phase, k.level, k.energy, show, *k.tint, 0.0, *size, *own])
        else:
            gl.clear()
        return True


class Sharp(Gtk.Widget):
    """Draws its shader with exactly the pixels of the screen. GTK alone rounds a scale of 1.33 up to 2."""

    def __init__(self, shader: Shader) -> None:
        super().__init__(can_target=False)
        self.shader = shader
        shader.set_parent(self)

    def do_measure(self, *_):
        return 0, 0, -1, -1

    def do_size_allocate(self, w: int, h: int, _baseline: int) -> None:
        surface = self.get_native().get_surface()
        ratio = surface.get_scale() / surface.get_scale_factor()
        iw, ih = max(1, round(w * ratio)), max(1, round(h * ratio))
        self.shader.measure(Gtk.Orientation.HORIZONTAL, -1)
        self.shader.allocate(iw, ih, -1, Gsk.Transform().scale(w / iw, h / ih))


class Glow(Gtk.Widget):
    """Light along the screen edges as four thin strips, so the middle of the screen costs nothing.

    The strips are drawn in one go as rows of a single picture, because each picture costs a round
    trip to the driver. The upright ones lie on their side in it.
    """

    def __init__(self, look: Look) -> None:
        super().__init__(can_target=False)
        self.look = look
        self.rows = Shader(look, shaders.EDGE, self._feed)
        self.ring = Shader(look, shaders.RING, self._feed_ring)
        self.ring.set_visible(False)
        self.ring_x = self.ring_y = 0
        self.lit = False
        for child in (self.rows, self.ring):
            child.set_parent(self)

    def do_measure(self, *_):
        return 0, 0, -1, -1

    def do_size_allocate(self, w: int, h: int, _baseline: int) -> None:
        longest, high = max(w, h), 4 * EDGE_ROW
        iw, ih = max(1, longest // EDGE_SHRINK), high // EDGE_SHRINK
        self.rows.measure(Gtk.Orientation.HORIZONTAL, -1)
        self.rows.allocate(iw, ih, -1, Gsk.Transform().scale(longest / iw, high / ih))
        if self.ring.get_visible():
            self.ring.measure(Gtk.Orientation.HORIZONTAL, -1)
            corner = Graphene.Point().init(self.ring_x - RING_SIZE / 2, self.ring_y - RING_SIZE / 2)
            self.ring.allocate(RING_SIZE, RING_SIZE, -1, Gsk.Transform().translate(corner))

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        w, h, d = self.get_width(), self.get_height(), EDGE_DEPTH
        if self.look.edge > EDGE_SEEN:
            # Where the start of each row goes, whether it is turned to run downwards, and how long it is.
            for i, (x, y, turned, long) in enumerate(((0, 0, False, w), (0, h - d, False, w),
                                                      (d, d, True, h - 2 * d), (w, d, True, h - 2 * d))):
                snapshot.save()
                snapshot.translate(Graphene.Point().init(x, y))
                if turned:
                    snapshot.rotate(90)
                snapshot.push_clip(Graphene.Rect().init(0, 0, long, d))
                snapshot.translate(Graphene.Point().init(0, -(i * EDGE_ROW + EDGE_GAP)))
                self.snapshot_child(self.rows, snapshot)
                snapshot.pop()
                snapshot.restore()
        if self.ring.get_visible():
            self.snapshot_child(self.ring, snapshot)

    def _feed(self) -> Feed:
        w, h = self.get_width(), self.get_height()
        return (max(w, h), 4 * EDGE_ROW, 0, 0), self.look.edge, (w, h, EDGE_DEPTH, EDGE_GAP)

    def _feed_ring(self) -> Feed:
        age = min(1.0, (time.monotonic() - self.look.ring_at) / RING_SECONDS)
        return (RING_SIZE, RING_SIZE, 0, 0), 1.0, (age,)

    def click(self, x: int, y: int) -> None:
        self.ring_x, self.ring_y, self.look.ring_at = x, y, time.monotonic()
        self.ring.set_visible(True)
        self.queue_allocate()

    def draw(self) -> None:
        if self.look.edge > EDGE_SEEN:
            self.rows.queue_render()
            self.queue_draw()  # GTK does not pass this on from a child that was left out of the last frame
            self.lit = True
        elif self.lit:
            self.lit = False
            self.queue_draw()  # leave nothing behind

    def draw_ring(self) -> None:
        if self.ring.get_visible():
            if time.monotonic() - self.look.ring_at > RING_SECONDS:
                self.ring.set_visible(False)
            else:
                self.ring.queue_render()


class Popup(Gtk.Application):
    def __init__(self) -> None:
        super().__init__(application_id=None)
        self.shown = Shown()
        self.look = Look(terminal())
        self.typing = False
        self.ticking = 0   # while something moves: called for every frame of the screen
        self.timer = 0     # at rest: called when the next frame is due
        self.last = self.last_edge = self.changed_at = 0.0
        self.pending = b""
        self.keyboard = os.environ.get("HYPERDIVE_KEYBOARD") != "0"
        self.grab = True
        self.trace = os.environ.get("HYPERDIVE_UI_TRACE") == "1"
        self.glass = 0.86 if os.environ.get("HYPERDIVE_BLUR") == "1" else 0.97
        self.asked_us = 0

    def do_activate(self) -> None:
        self.hold()
        display = Gdk.Display.get_default()
        sheet = Gtk.CssProvider()
        sheet.load_from_string(css(self.look.theme))
        Gtk.StyleContext.add_provider_for_display(display, sheet, 800)
        self.settings = Gtk.Settings.get_default()
        self._build_edge(display)
        self._build_card(display)
        self._warm_up()
        # Left blocking: fds 0 and 1 may be one socket, and we only read when there is something to read.
        GLibUnix.fd_add_full(GLib.PRIORITY_DEFAULT, 0, GLib.IOCondition.IN | GLib.IOCondition.HUP, self._readable)

    # building

    def _layer(self, display: Gdk.Display, name: str, edges: tuple[Layer.Edge, ...]) -> Gtk.Window:
        win = Gtk.ApplicationWindow(application=self)
        Layer.init_for_window(win)
        Layer.set_namespace(win, name)
        Layer.set_layer(win, Layer.Layer.OVERLAY)
        Layer.set_exclusive_zone(win, -1)
        Layer.set_keyboard_mode(win, Layer.KeyboardMode.NONE)
        for e in edges:
            Layer.set_anchor(win, e, True)
        want = os.environ.get("HYPERDIVE_MONITOR")
        for m in display.get_monitors():
            if want and m.get_connector() == want:
                Layer.set_monitor(win, m)
        return win

    def _build_edge(self, display: Gdk.Display) -> None:
        E = Layer.Edge
        self.edge = self._layer(display, "hyperdive-glow", (E.TOP, E.BOTTOM, E.LEFT, E.RIGHT))
        self.glow = Glow(self.look)
        self.edge.set_child(self.glow)
        # Clicks pass straight through, for the agent and for you.
        self.edge.connect("map", lambda w: w.get_surface().set_input_region(cairo.Region()))

    def _build_card(self, display: Gdk.Display) -> None:
        self.win = self._layer(display, "hyperdive", (Layer.Edge.TOP,))
        self.win.set_default_size(CANVAS_W, CANVAS_H)
        self.win.set_resizable(False)
        Layer.set_margin(self.win, Layer.Edge.TOP, TOP_MARGIN)
        self.canvas = Shader(self.look, shaders.CARD, self._feed_card)
        drawing = Sharp(self.canvas)
        drawing.set_size_request(CANVAS_W, CANVAS_H)

        self.column = col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3,
                                    halign=Gtk.Align.START, valign=Gtk.Align.START)
        col.set_size_request(TEXT_W, -1)
        col.set_margin_start((CANVAS_W - CARD_W) // 2 + TEXT_LEFT)

        def label(cls: str, lines: int, into: Gtk.Box) -> Gtk.Label:
            made = Gtk.Label(xalign=0, wrap=lines > 1, lines=lines, ellipsize=Pango.EllipsizeMode.END,
                             wrap_mode=Pango.WrapMode.WORD_CHAR, max_width_chars=1, hexpand=True)
            made.add_css_class(cls)
            into.append(made)
            return made
        self.status = Gtk.Label()
        self.tip = Gtk.Box()  # the point of the tag
        self.tag = Gtk.Box(halign=Gtk.Align.START, margin_bottom=2)
        self.tag.append(self.status)
        self.tag.append(self.tip)
        col.append(self.tag)
        self.row = Gtk.Box()
        self.prompt = Gtk.Label(label="❯", xalign=0, valign=Gtk.Align.START)
        self.prompt.set_size_request(PROMPT_W, -1)
        self.prompt.add_css_class("prompt")
        self.row.append(self.prompt)
        self.words = label("words", 3, self.row)
        col.append(self.row)
        self.entry = Gtk.Entry(placeholder_text="Speak… or type", hexpand=True)
        self.entry.add_css_class("type")
        self.entry.connect("activate", self._submit)
        self.typed_id = self.entry.connect("changed", self._typed)
        self.row.append(self.entry)
        self.sub = label("sub", 3, col)
        self.buttons = Gtk.Box(spacing=8, margin_top=5)
        for text, cls, event in (("Allow", "yes", UiEvent(event="allow")), ("Don't", "no", UiEvent(event="refuse"))):
            b = Gtk.Button(label=text)
            b.add_css_class("act")
            b.add_css_class(cls)
            b.connect("clicked", lambda _b, ev=event: send(ev))
            self.buttons.append(b)
        col.append(self.buttons)

        stack = Gtk.Overlay(child=drawing)
        stack.add_overlay(col)
        self.win.set_child(stack)
        self.win.connect("map", lambda _w: self._reach())
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._key)
        self.win.add_controller(keys)

    def _warm_up(self) -> None:
        """Draw one invisible frame now, so the first real one finds everything compiled and loaded."""
        self._refresh(True)
        self.column.set_opacity(0.005)  # at exactly 0 GTK would skip the text and load no glyphs
        self.edge.present()
        self.win.present()
        self.canvas.queue_render()
        self.look.edge = 2 * EDGE_SEEN
        self.glow.draw()

        def done() -> bool:
            if not self.look.visible:
                self.look.edge = 0.0
                self.win.set_visible(False)
                self.edge.set_visible(False)
            return False
        GLib.timeout_add(250, done)

    # what the shaders need

    def _feed_card(self) -> Feed:
        k = self.look
        o = max(0.0, k.open.value)
        scale = max(1.0, self.win.get_surface().get_scale())
        light = max(2, round(LIGHT * scale)) / scale    # whole pixels, or the matrix gets blurred stripes
        side = CARD_MIN_H / 2
        wide = min(1.0, max(0.0, (o - 0.12) / 0.88))    # the card unrolls out of the matrix
        half_w = round((side + (CARD_W / 2 - side) * wide) * scale) / scale
        half_h = round((side + (k.height.value / 2 - side) * wide) * scale) / scale
        left = round((CANVAS_W - CARD_W) / 2 * scale) / scale
        cx, cy = left + half_w, CARD_TOP + half_h
        orb_x, orb_y = (round(v * scale) / scale for v in (left + side, CARD_TOP + side))
        if self.trace and self.asked_us:
            print(f"trace drawn {GLib.get_monotonic_time() - self.asked_us} us after the message", file=sys.stderr, flush=True)
            GLib.timeout_add(120, self._report, self.win.get_frame_clock().get_current_timings(), self.asked_us)
            self.asked_us = 0
        return (CANVAS_W, CANVAS_H, 0, 0), min(1.0, o / 0.12), (
            cx, cy, half_w, half_h, orb_x, orb_y, light, 1 / scale, k.comet, self.glass, k.style.figure, wide)

    # input

    def _key(self, _c, val: int, _code: int, mods: Gdk.ModifierType) -> bool:
        if val == Gdk.KEY_Escape:
            send(UiEvent(event="refuse" if self.shown.state is UiState.CONFIRM else "dismiss"))
            return True
        if (val in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and self.shown.state is UiState.LISTENING
                and self.shown.text and not self.typing):  # no need to wait for the pause
            send(UiEvent(event="submit", text=self.shown.text))
            return True
        char = Gdk.keyval_to_unicode(val)
        plain = not mods & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK | Gdk.ModifierType.SUPER_MASK)
        if self.shown.state is UiState.LISTENING and self.shown.text and not self.typing and plain and char >= 32:
            self._edit_transcript(chr(char) if val != Gdk.KEY_BackSpace else "")
            return True
        return False

    def _edit_transcript(self, extra: str) -> None:
        """Start typing over what was heard, to correct or extend it."""
        self.typing = True
        self.entry.set_text(self.shown.text + extra)
        self._refresh(False)
        self.entry.grab_focus_without_selecting()
        self.entry.set_position(-1)

    def _typed(self, entry: Gtk.Entry) -> None:
        if entry.get_text():
            self.typing = True
            send(UiEvent(event="typing"))

    def _submit(self, entry: Gtk.Entry) -> None:
        if text := entry.get_text().strip():
            send(UiEvent(event="submit", text=text))

    def _readable(self, fd: int, _cond: GLib.IOCondition, *_) -> bool:
        try:
            data = os.read(fd, 65536)
        except OSError:
            data = b""
        if not data:  # the server is gone
            self.quit()
            return False
        *lines, self.pending = (self.pending + data).split(b"\n")
        for line in filter(None, lines):
            try:
                self.apply(UiUpdate.model_validate_json(line))
            except ValidationError as e:
                print(f"popup: ignored a bad message: {e}", file=sys.stderr)
        return True

    # state

    def apply(self, m: UiUpdate) -> None:
        if m.level is not None:
            silent = not self.look.voiced
            self.look.level_to = min(1.0, max(0.0, m.level))
            if silent and self.look.voiced:
                self._hurry()
        if m.ring is not None and self.look.visible:
            corner = self._monitor_corner()
            self.glow.click(m.ring.x - corner[0], m.ring.y - corner[1])
            self._hurry()
        if m.state is None and m.text is None and m.sub is None and m.label is None:
            return
        self.changed_at = time.monotonic()
        if m.hint is not None:
            self.entry.set_placeholder_text(m.hint)
        changed = self.shown.apply(m)
        if changed:
            self.grab = m.grab is not False
        if self.shown.state is UiState.HIDDEN:
            if changed:
                self._hide()
            return
        if changed:
            self.look.style = STYLES[self.shown.state]
            self.look.level_to = m.level or 0.0
            self.typing = False
            with self.entry.handler_block(self.typed_id):
                self.entry.set_text("")
        self._refresh(changed)
        if changed:
            self._take_keyboard()
            self._show()
        self._hurry()  # the card may have to grow

    def _refresh(self, changed: bool) -> None:
        now = self.shown
        composing = now.state is UiState.LISTENING and (self.typing or not now.text)
        if changed and now.state in STYLES:
            self.status.set_css_classes(["status", now.state.value])
            self.tip.set_css_classes(["tip", now.state.value])
        label = now.label or STYLES.get(now.state, STYLES[UiState.LISTENING]).label
        self.status.set_text(label)
        self.tag.set_visible(label != now.text)
        self._set_words(now)
        # Never hide part of an action that needs approval.
        self.words.set_lines(8 if now.state in {UiState.CONFIRM, UiState.DONE, UiState.ERROR} else 3)
        self.words.set_visible(bool(now.text) and not composing)
        self.prompt.set_visible(now.state in {UiState.LISTENING, UiState.THINKING, UiState.ACTING})  # your words, not an answer
        self.row.set_visible(bool(now.text) or composing)
        self.entry.set_visible(composing)
        self.sub.set_lines(8 if now.state is UiState.LISTENING and not now.text else 3)  # the answer, until you speak
        self.sub.set_text(now.sub)
        self.sub.set_visible(bool(now.sub))
        self.buttons.set_visible(now.state is UiState.CONFIRM)
        self._fit()

    def _set_words(self, now: Shown) -> None:
        # An attribute and not a CSS class: classes only take effect later, after the height was measured.
        attrs = Pango.AttrList()
        if len(now.text) > 80:
            attrs.insert(Pango.attr_size_new_absolute(int(12.5 * Pango.SCALE)))
        self.words.set_attributes(attrs)
        text = now.text
        if now.state is UiState.LISTENING and len(text) > 80:
            # What you are saying now matters more than how the sentence began, so drop words from the front.
            layout = self.words.create_pango_layout(text)
            layout.set_attributes(attrs)
            layout.set_width((TEXT_W - PROMPT_W) * Pango.SCALE)
            layout.set_wrap(Pango.WrapMode.WORD_CHAR)
            words = text.split()
            low, high = 0, len(words) - 1
            while low < high:
                middle = (low + high) // 2
                layout.set_text(("… " if middle else "") + " ".join(words[middle:]), -1)
                low, high = (low, middle) if layout.get_line_count() <= 3 else (middle + 1, high)
            text = ("… " if low else "") + " ".join(words[low:])
        self.words.set_text(text)

    def _fit(self) -> None:
        _, text_h, _, _ = self.column.measure(Gtk.Orientation.VERTICAL, TEXT_W + self.column.get_margin_start())
        text_h -= self.column.get_margin_top()
        height = min(max(CARD_MIN_H, text_h + 2 * PAD), CANVAS_H - CARD_TOP - 16)
        self.column.set_margin_top(int(CARD_TOP + max(PAD, (height - text_h) / 2)))
        if self.look.visible and not self.look.calm:
            self.look.height.target = height
        else:
            self.look.height.jump(height)
        self._reach()

    def _reach(self) -> None:
        """Only the card itself catches clicks, not the glow around it. While the agent works not even the card does:
        what the agent clicks may lie under it."""
        if surface := self.win.get_surface():
            card = cairo.RectangleInt((CANVAS_W - CARD_W) // 2, CARD_TOP, CARD_W, int(self.look.height.target))
            working = self.shown.state in (UiState.THINKING, UiState.ACTING)
            surface.set_input_region(cairo.Region(card) if self.look.visible and not working else cairo.Region())

    def _take_keyboard(self) -> None:
        """Hold the keyboard only while you compose; never while the agent types."""
        if not self.keyboard:
            return
        K = Layer.KeyboardMode
        mode = {UiState.LISTENING: K.EXCLUSIVE if self.grab else K.ON_DEMAND, UiState.CONFIRM: K.ON_DEMAND}.get(self.shown.state, K.NONE)
        Layer.set_keyboard_mode(self.win, mode)
        if self.shown.state is UiState.LISTENING and self.grab:
            self.entry.grab_focus()

    def _monitor_corner(self) -> tuple[int, int]:
        monitor = self.edge.get_display().get_monitor_at_surface(self.edge.get_surface())
        box = monitor.get_geometry()
        return box.x, box.y

    def _is_calm(self) -> bool:
        return (os.environ.get("HYPERDIVE_REDUCED_MOTION") == "1"
                or not self.settings.get_property("gtk-enable-animations")
                or self.settings.get_property("gtk-interface-reduced-motion") == Gtk.ReducedMotion.REDUCE)

    def _show(self) -> None:
        k = self.look
        if k.visible:
            return
        k.visible, k.calm = True, self._is_calm()
        self.asked_us = GLib.get_monotonic_time()
        if k.calm:
            k.open.jump(1.0)
        else:
            k.open.value, k.open.target = max(k.open.value, 0.12), 1.0  # the very first frame already shows the orb
        self.column.set_opacity(self._text_opacity())
        self.edge.present()
        self.win.present()
        self._reach()
        self.canvas.queue_render()
        if not self.ticking and not self.timer:
            self.last = 0.0
        self._keep_going()

    def _hide(self) -> None:
        k = self.look
        k.visible, k.level_to = False, 0.0
        k.open.target = 0.0
        if k.calm:
            k.open.jump(0.0)
        Layer.set_keyboard_mode(self.win, Layer.KeyboardMode.NONE)
        self._reach()
        self._hurry()

    def _hurry(self) -> None:
        """Do not let a change wait for the slow beat it was resting at."""
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0
            self._keep_going()

    def _text_opacity(self) -> float:
        return min(1.0, max(0.0, (self.look.open.value - 0.86) / 0.13))

    def _keep_going(self) -> None:
        """Arrange the next frame, by the screen's own rhythm or by a timer."""
        k = self.look
        if k.entering:
            if self.timer:
                GLib.source_remove(self.timer)
                self.timer = 0
            if not self.ticking:
                self.ticking = self.win.add_tick_callback(self._tick)
            return
        if self.ticking:
            self.win.remove_tick_callback(self.ticking)
            self.ticking = 0
        if not self.timer:
            self.timer = GLib.timeout_add(round(1000 / self._fps()), self._timed)

    def _fps(self) -> int:
        k = self.look
        if k.voiced or self.glow.ring.get_visible() or not k.visible:
            return VOICE_FPS
        return REST_FPS if time.monotonic() - self.changed_at > REST_AFTER and not k.style.comet else k.style.fps

    def _tick(self, _w: Gtk.Widget, clock: Gdk.FrameClock) -> bool:
        now = clock.get_frame_time() / 1e6
        if now - self.last > 1 / MOVE_FPS - 0.002:
            self._advance(now)
        return GLib.SOURCE_CONTINUE

    def _timed(self) -> bool:
        self.timer = 0
        self._advance(time.monotonic())
        return GLib.SOURCE_REMOVE

    def _advance(self, now: float) -> None:
        k = self.look
        k.tick(min(max(now - self.last, 0.0), 0.1) if self.last else 0.0)
        self.last = now
        if k.gone:
            self.win.set_visible(False)
            self.edge.set_visible(False)
            self.glow.ring.set_visible(False)
            if self.ticking:
                self.win.remove_tick_callback(self.ticking)
                self.ticking = 0
            return  # nothing is drawn while hidden
        if (opacity := self._text_opacity()) != self.column.get_opacity():
            self.column.set_opacity(opacity)
        self.canvas.queue_render()
        self.glow.draw_ring()
        if now - self.last_edge > 1 / EDGE_FPS - 0.004 or not k.visible:
            self.last_edge = now
            self.glow.draw()
        self._keep_going()

    def _report(self, t: Gdk.FrameTimings, asked: int) -> bool:
        print(f"trace presented {t.get_presentation_time() - asked} us after the message", file=sys.stderr, flush=True)
        return False


def main() -> None:
    Popup().run([])


if __name__ == "__main__":
    main()
