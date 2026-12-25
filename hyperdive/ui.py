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

os.environ.setdefault("PYOPENGL_PLATFORM", "egl")
os.environ.setdefault("GDK_DISABLE", "vulkan")  # unused; looking for it costs 200 ms at startup
os.environ.setdefault("GSK_RENDERER", "gl")  # shares textures with our shaders; vulkan was slower to show and busier
ctypes.CDLL("libgtk4-layer-shell.so.0", mode=ctypes.RTLD_GLOBAL)  # must load before GTK

import gi  # noqa: E402

for _name, _version in (("Gdk", "4.0"), ("Graphene", "1.0"), ("Gsk", "4.0"), ("Gtk", "4.0"),
                        ("GLibUnix", "2.0"), ("Gtk4LayerShell", "1.0")):
    gi.require_version(_name, _version)
import cairo  # noqa: E402
import OpenGL  # noqa: E402

OpenGL.ERROR_CHECKING = False
from gi.repository import Gdk, GLib, GLibUnix, Graphene, Gsk, Gtk, Pango  # noqa: E402
from gi.repository import Gtk4LayerShell as Layer  # noqa: E402
from OpenGL import GL  # noqa: E402
from pydantic import ValidationError  # noqa: E402

from . import shaders  # noqa: E402
from .types import UiEvent, UiState, UiUpdate  # noqa: E402

# Logical pixels. The surface is larger than the card so that shadow and glow are never cut off.
CANVAS_W, CANVAS_H = 700, 400
CARD_W, CARD_MIN_H, CARD_TOP, CORNER = 572, 116, 44, 36
ORB_R, TEXT_LEFT, TEXT_RIGHT, PAD = 35, 116, 28, 20
TEXT_W = CARD_W - TEXT_LEFT - TEXT_RIGHT
TOP_MARGIN = 12
EDGE_DEPTH = 84
EDGE_SHRINK = 2  # the glow is soft, so draw it small and stretch it
RING_SIZE = 120
RING_SECONDS = 0.75
# Seconds between frames, a little short so that a 60 Hz screen never skips one. 55 and 33 a second at 165 Hz.
CARD_EVERY, EDGE_EVERY = 1 / 60 - 0.003, 1 / 30 - 0.004

CSS = """
window, .canvas { background: none; }
.status { font-size: 12px; font-weight: 700; color: rgba(255,255,255,.62); }
.status.listening { color: #5eead4; } .status.thinking { color: #b9b4ff; }
.status.acting { color: #ff9cc6; } .status.confirm { color: #ffc857; }
.status.done { color: #7df2b8; } .status.error { color: #ff9a8c; }
.words, entry.type { font-size: 20px; font-weight: 550; color: #fff; }
.sub { font-size: 13.5px; color: rgba(255,255,255,.74); }
entry.type { background: none; border: none; box-shadow: none; outline: none; padding: 0; min-height: 30px;
  caret-color: #5eead4; }
entry.type > text > placeholder { color: rgba(255,255,255,.62); opacity: 1; }
button.act { border-radius: 999px; padding: 7px 20px; min-height: 22px; font-weight: 700; font-size: 14px;
  border: none; box-shadow: none; text-shadow: none; transition: background 120ms; }
button.yes { background: #ffc24d; color: #231800; } button.yes:hover { background: #ffd684; }
button.no { background: rgba(255,255,255,.15); color: #fff; } button.no:hover { background: rgba(255,255,255,.26); }
button:focus-visible { outline: 2px solid #fff; outline-offset: 2px; }
"""


@dataclass(frozen=True)
class Style:
    label: str
    energy: float              # how fast the liquid moves
    edge: float = 0.0          # glow along the screen edges
    comet: float = 0.0         # light running round the card
    tint: tuple[float, float, float] = (1.0, 1.0, 1.0)
    tint_amount: float = 0.0


STYLES = {
    UiState.LISTENING: Style("Listening", 0.30),
    UiState.THINKING: Style("Thinking", 1.0, edge=0.55, comet=1.0, tint=(0.50, 0.42, 1.0), tint_amount=0.35),
    UiState.ACTING: Style("Working · Esc twice to stop", 0.70, edge=1.0, comet=0.8),
    UiState.CONFIRM: Style("Needs your OK", 0.12, edge=0.65, tint=(1.0, 0.66, 0.12), tint_amount=0.80),
    UiState.DONE: Style("Done", 0.10, tint=(0.14, 0.95, 0.62), tint_amount=0.75),
    UiState.ERROR: Style("Stopped", 0.08, tint=(1.0, 0.27, 0.24), tint_amount=0.80),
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
    tint: tuple[float, float, float] = (1.0, 1.0, 1.0)
    tint_amount: float = 0.0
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
        self.tint_amount = ease(self.tint_amount, s.tint_amount, dt * 8)
        if s.tint_amount:
            r, g, b = (ease(a, t, dt * 12) for a, t in zip(self.tint, s.tint))
            self.tint = (r, g, b)
        self.phase += dt * (0.12 if self.calm else 0.45 + 1.5 * self.energy + 1.3 * self.level)

    @property
    def gone(self) -> bool:
        return not self.visible and self.open.value < 0.02 and self.edge < 0.01


class Shader(Gtk.GLArea):
    """Draws one fragment shader over its whole area. `feed` sets the uniforms that are its own."""

    def __init__(self, look: Look, source: str, feed: Callable[[Shader], None]) -> None:
        super().__init__(has_depth_buffer=False, has_stencil_buffer=False, auto_render=False, can_target=False)
        self.look, self.source, self.feed = look, source, feed
        self.program = 0
        self.places: dict[str, int] = {}
        self.connect("realize", self._realize)
        self.connect("render", self._render)

    def _realize(self, *_) -> None:
        self.make_current()
        if error := self.get_error():
            print(f"popup: no OpenGL: {error.message}", file=sys.stderr)
            return
        es = self.get_api() == Gdk.GLAPI.GLES
        head = "#version 300 es\nprecision highp float;\n" if es else "#version 330 core\n"
        program = GL.glCreateProgram()
        for kind, src in ((GL.GL_VERTEX_SHADER, shaders.VERTEX), (GL.GL_FRAGMENT_SHADER, self.source)):
            shader = GL.glCreateShader(kind)
            GL.glShaderSource(shader, head + src)
            GL.glCompileShader(shader)
            if not GL.glGetShaderiv(shader, GL.GL_COMPILE_STATUS):
                print(f"popup: shader: {GL.glGetShaderInfoLog(shader)!r}", file=sys.stderr)
                return
            GL.glAttachShader(program, shader)
        GL.glLinkProgram(program)
        self.places = {}
        GL.glUseProgram(program)
        GL.glBindVertexArray(GL.glGenVertexArrays(1))  # core profile wants one, even without vertex data
        self.program = program

    def set(self, name: str, *values: float) -> None:
        if name not in self.places:
            self.places[name] = GL.glGetUniformLocation(self.program, name)
        (GL.glUniform1f, GL.glUniform2f, GL.glUniform3f, GL.glUniform4f)[len(values) - 1](self.places[name], *values)

    def _render(self, *_) -> bool:
        if not self.program:
            GL.glClearColor(0, 0, 0, 0)
            GL.glClear(GL.GL_COLOR_BUFFER_BIT)
            return True
        k = self.look
        GL.glDisable(GL.GL_BLEND)
        GL.glUseProgram(self.program)
        self.set("phase", k.phase)
        self.set("level", k.level)
        self.set("energy", k.energy)
        self.set("tint", *k.tint)
        self.set("tintAmount", k.tint_amount)
        self.feed(self)
        GL.glDrawArrays(GL.GL_TRIANGLE_STRIP, 0, 4)
        return True


class Glow(Gtk.Widget):
    """Light along the screen edges as four thin strips, so the middle of the screen costs nothing."""

    def __init__(self, look: Look) -> None:
        super().__init__(can_target=False)
        self.look = look
        self.strips = [Shader(look, shaders.EDGE, lambda s, i=i: self._feed(s, i)) for i in range(4)]
        self.ring = Shader(look, shaders.RING, self._feed_ring)
        self.ring.set_visible(False)
        self.ring_x = self.ring_y = 0
        self.rects: list[tuple[float, float, float, float]] = []
        for child in (*self.strips, self.ring):
            child.set_parent(self)

    def do_measure(self, *_):
        return 0, 0, -1, -1

    def do_size_allocate(self, w: int, h: int, _baseline: int) -> None:
        d = EDGE_DEPTH
        self.rects = [(0, 0, w, d), (0, h - d, w, d), (0, d, d, h - 2 * d), (w - d, d, d, h - 2 * d)]
        for strip, (x, y, sw, sh) in zip(self.strips, self.rects):
            iw, ih = max(1, sw // EDGE_SHRINK), max(1, sh // EDGE_SHRINK)
            strip.measure(Gtk.Orientation.HORIZONTAL, -1)
            strip.allocate(iw, ih, -1, Gsk.Transform().translate(Graphene.Point().init(x, y)).scale(sw / iw, sh / ih))
        if self.ring.get_visible():
            self.ring.measure(Gtk.Orientation.HORIZONTAL, -1)
            corner = Graphene.Point().init(self.ring_x - RING_SIZE / 2, self.ring_y - RING_SIZE / 2)
            self.ring.allocate(RING_SIZE, RING_SIZE, -1, Gsk.Transform().translate(corner))

    def _feed(self, s: Shader, i: int) -> None:
        x, y, w, h = self.rects[i]
        s.set("size", w, h)
        s.set("origin", x, y)
        s.set("screen", self.get_width(), self.get_height())
        s.set("depth", EDGE_DEPTH)
        s.set("show", self.look.edge)

    def _feed_ring(self, s: Shader) -> None:
        s.set("size", RING_SIZE, RING_SIZE)
        s.set("age", min(1.0, (time.monotonic() - self.look.ring_at) / RING_SECONDS))
        s.set("show", 1.0)

    def click(self, x: int, y: int) -> None:
        self.ring_x, self.ring_y, self.look.ring_at = x, y, time.monotonic()
        self.ring.set_visible(True)
        self.queue_allocate()

    def draw(self) -> None:
        if self.look.edge > 0.004:
            for strip in self.strips:
                strip.queue_render()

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
        self.look = Look()
        self.typing = False
        self.ticking = 0
        self.last_us = 0
        self.last_card = self.last_edge = 0.0
        self.pending = b""
        self.keyboard = os.environ.get("HYPERDIVE_KEYBOARD") != "0"
        self.grab = True
        self.trace = os.environ.get("HYPERDIVE_UI_TRACE") == "1"
        self.glass = 0.76 if os.environ.get("HYPERDIVE_BLUR") == "1" else 0.94
        self.asked_us = 0

    def do_activate(self) -> None:
        self.hold()
        display = Gdk.Display.get_default()
        css = Gtk.CssProvider()
        css.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(display, css, 800)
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
        self.canvas.set_size_request(CANVAS_W, CANVAS_H)

        self.column = col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3,
                                    halign=Gtk.Align.START, valign=Gtk.Align.START)
        col.set_size_request(TEXT_W, -1)
        col.set_margin_start((CANVAS_W - CARD_W) // 2 + TEXT_LEFT)

        def label(cls: str, lines: int) -> Gtk.Label:
            made = Gtk.Label(xalign=0, wrap=lines > 1, lines=lines, ellipsize=Pango.EllipsizeMode.END,
                             wrap_mode=Pango.WrapMode.WORD_CHAR, max_width_chars=1, hexpand=True)
            made.add_css_class(cls)
            col.append(made)
            return made
        self.status, self.words = label("status", 1), label("words", 3)
        self.entry = Gtk.Entry(placeholder_text="Speak… or type", hexpand=True)
        self.entry.add_css_class("type")
        self.entry.connect("activate", self._submit)
        self.typed_id = self.entry.connect("changed", self._typed)
        col.append(self.entry)
        self.sub = label("sub", 3)
        self.buttons = Gtk.Box(spacing=8, margin_top=9)
        for text, cls, event in (("Allow", "yes", UiEvent(event="allow")), ("Don't", "no", UiEvent(event="refuse"))):
            b = Gtk.Button(label=text)
            b.add_css_class("act")
            b.add_css_class(cls)
            b.connect("clicked", lambda _b, ev=event: send(ev))
            self.buttons.append(b)
        col.append(self.buttons)

        stack = Gtk.Overlay(child=self.canvas)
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
        for strip in self.glow.strips:
            strip.queue_render()

        def done() -> bool:
            if not self.look.visible:
                self.win.set_visible(False)
                self.edge.set_visible(False)
            return False
        GLib.timeout_add(250, done)

    # what the shaders need

    def _feed_card(self, s: Shader) -> None:
        k = self.look
        o = max(0.0, k.open.value)
        seed = ORB_R + 14.0                             # the card grows out of a drop this big
        wide = min(1.0, max(0.0, (o - 0.12) / 0.88)) if o < 1 else o
        half_w = seed + (CARD_W / 2 - seed) * wide
        half_h = seed + (k.height.value / 2 - seed) * min(1.0, wide * 1.3)
        cx = CANVAS_W / 2
        cy = CARD_TOP + CARD_MIN_H / 2 + (k.height.value - CARD_MIN_H) / 2 * min(1.0, wide * 1.3) - 26 * (1 - min(1.0, o))
        orb_x = cx - half_w + seed + (CARD_MIN_H / 2 - seed + 4) * wide
        s.set("size", CANVAS_W, CANVAS_H)
        s.set("card", cx, cy, half_w, half_h)
        s.set("corner", min(half_h, half_w, CORNER + (seed - CORNER) * (1 - min(1.0, wide))))
        s.set("orb", orb_x, cy, ORB_R * min(1.0, 0.72 + 0.28 * o))
        s.set("comet", k.comet)
        s.set("glass", self.glass)
        s.set("px", 0.75 / max(1.0, self.win.get_surface().get_scale()))
        s.set("show", min(1.0, o / 0.12))
        if self.trace and self.asked_us:
            print(f"trace drawn {GLib.get_monotonic_time() - self.asked_us} us after the message", file=sys.stderr, flush=True)
            GLib.timeout_add(120, self._report, self.win.get_frame_clock().get_current_timings(), self.asked_us)
            self.asked_us = 0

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
            self.look.level_to = min(1.0, max(0.0, m.level))
        if m.ring is not None and self.look.visible:
            corner = self._monitor_corner()
            self.glow.click(m.ring.x - corner[0], m.ring.y - corner[1])
        if m.state is None and m.text is None and m.sub is None and m.label is None:
            return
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

    def _refresh(self, changed: bool) -> None:
        now = self.shown
        composing = now.state is UiState.LISTENING and (self.typing or not now.text)
        if changed and now.state in STYLES:
            self.status.set_css_classes(["status", now.state.value])
        label = now.label or STYLES.get(now.state, STYLES[UiState.LISTENING]).label
        self.status.set_text(label)
        self.status.set_visible(label != now.text)
        self._set_words(now)
        # Never hide part of an action that needs approval.
        self.words.set_lines(8 if now.state in {UiState.CONFIRM, UiState.DONE, UiState.ERROR} else 3)
        self.words.set_visible(bool(now.text) and not composing)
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
            attrs.insert(Pango.attr_size_new_absolute(int(16.5 * Pango.SCALE)))
        self.words.set_attributes(attrs)
        text = now.text
        if now.state is UiState.LISTENING and len(text) > 80:
            # What you are saying now matters more than how the sentence began, so drop words from the front.
            layout = self.words.create_pango_layout(text)
            layout.set_attributes(attrs)
            layout.set_width(TEXT_W * Pango.SCALE)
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
        height = min(max(CARD_MIN_H, text_h + 2 * PAD), CANVAS_H - CARD_TOP - 40)
        self.column.set_margin_top(int(CARD_TOP + max(PAD, (height - text_h) / 2)))
        if self.look.visible and not self.look.calm:
            self.look.height.target = height
        else:
            self.look.height.jump(height)
        self._reach()

    def _reach(self) -> None:
        """Only the card itself catches clicks, not the glow around it."""
        if surface := self.win.get_surface():
            card = cairo.RectangleInt((CANVAS_W - CARD_W) // 2, CARD_TOP, CARD_W, int(self.look.height.target))
            surface.set_input_region(cairo.Region(card) if self.look.visible else cairo.Region())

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
        if not self.ticking:
            self.last_us = 0
            self.ticking = self.win.add_tick_callback(self._tick)

    def _hide(self) -> None:
        k = self.look
        k.visible, k.level_to = False, 0.0
        k.open.target = 0.0
        if k.calm:
            k.open.jump(0.0)
        Layer.set_keyboard_mode(self.win, Layer.KeyboardMode.NONE)
        self._reach()

    def _text_opacity(self) -> float:
        return min(1.0, max(0.0, (self.look.open.value - 0.86) / 0.13))

    def _tick(self, _w: Gtk.Widget, clock: Gdk.FrameClock) -> bool:
        now_us = clock.get_frame_time()
        dt = min((now_us - self.last_us) / 1e6, 0.05) if self.last_us else 0.0
        self.last_us = now_us
        k = self.look
        k.tick(dt)
        if k.gone:
            self.win.set_visible(False)
            self.edge.set_visible(False)
            self.glow.ring.set_visible(False)
            self.ticking = 0
            return GLib.SOURCE_REMOVE  # nothing is drawn while hidden
        now = now_us / 1e6
        self.column.set_opacity(self._text_opacity())
        # Entrances run at the full refresh rate; the resting liquid does not need it.
        moving = abs(k.open.speed) > 0.05 or abs(k.height.speed) > 2
        if moving or now - self.last_card > CARD_EVERY:
            self.last_card = now
            self.canvas.queue_render()
        self.glow.draw_ring()
        if now - self.last_edge > EDGE_EVERY:
            self.last_edge = now
            self.glow.draw()
        return GLib.SOURCE_CONTINUE

    def _report(self, t: Gdk.FrameTimings, asked: int) -> bool:
        print(f"trace presented {t.get_presentation_time() - asked} us after the message", file=sys.stderr, flush=True)
        return False


def main() -> None:
    Popup().run([])


if __name__ == "__main__":
    main()
