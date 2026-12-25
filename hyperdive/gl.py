"""The few OpenGL calls the popup needs, through libepoxy, which GTK has loaded anyway.

PyOpenGL would cost 20 MB of memory and a tenth of a second at every start.
"""
from __future__ import annotations

import ctypes
from ctypes import CFUNCTYPE, POINTER, byref, c_char_p, c_float, c_int, c_uint

_epoxy = ctypes.CDLL("libepoxy.so.0")
_FRAGMENT, _VERTEX, _COMPILED, _LINKED = 0x8B30, 0x8B31, 0x8B81, 0x8B82
_BLEND, _COLOR, _TRIANGLE_STRIP = 0x0BE2, 0x4000, 5


def _call(name: str, result: type | None, *takes: type):
    return CFUNCTYPE(result, *takes).in_dll(_epoxy, f"epoxy_gl{name}")


_create_program = _call("CreateProgram", c_uint)
_create_shader = _call("CreateShader", c_uint, c_uint)
_source = _call("ShaderSource", None, c_uint, c_int, POINTER(c_char_p), POINTER(c_int))
_compile = _call("CompileShader", None, c_uint)
_shader_value = _call("GetShaderiv", None, c_uint, c_uint, POINTER(c_int))
_shader_log = _call("GetShaderInfoLog", None, c_uint, c_int, POINTER(c_int), c_char_p)
_attach = _call("AttachShader", None, c_uint, c_uint)
_link = _call("LinkProgram", None, c_uint)
_program_value = _call("GetProgramiv", None, c_uint, c_uint, POINTER(c_int))
_use = _call("UseProgram", None, c_uint)
_new_arrays = _call("GenVertexArrays", None, c_int, POINTER(c_uint))
_bind_array = _call("BindVertexArray", None, c_uint)
_place = _call("GetUniformLocation", c_int, c_uint, c_char_p)
_set = _call("Uniform4fv", None, c_int, c_int, POINTER(c_float))
_disable = _call("Disable", None, c_uint)
_draw = _call("DrawArrays", None, c_uint, c_int, c_int)
_clear_color = _call("ClearColor", None, c_float, c_float, c_float, c_float)
_clear = _call("Clear", None, c_uint)


class Program:
    """One fragment shader over the whole area, fed by one array of vec4 called `u`."""

    def __init__(self, vertex: str, fragment: str, es: bool, count: int) -> None:
        head = "#version 300 es\nprecision highp float;\n" if es else "#version 330 core\n"
        self.id = _create_program()
        for kind, text in ((_VERTEX, vertex), (_FRAGMENT, fragment)):
            shader = _create_shader(kind)
            _source(shader, 1, byref(c_char_p((head + text).encode())), None)
            _compile(shader)
            done = c_int()
            _shader_value(shader, _COMPILED, byref(done))
            if not done.value:
                log = ctypes.create_string_buffer(2000)
                _shader_log(shader, len(log), None, log)
                raise RuntimeError(f"shader: {log.value.decode(errors='replace')}")
            _attach(self.id, shader)
        _link(self.id)
        linked = c_int()
        _program_value(self.id, _LINKED, byref(linked))
        if not linked.value:
            raise RuntimeError("shader: could not link")
        self.count = count
        self.values = (c_float * (4 * count))()
        self.place = _place(self.id, b"u")
        self.array = c_uint()  # core profile wants one, even without vertex data
        _new_arrays(1, byref(self.array))

    def draw(self, values: list[float]) -> None:
        self.values[:len(values)] = values
        _disable(_BLEND)
        _use(self.id)
        _bind_array(self.array)
        _set(self.place, self.count, self.values)
        _draw(_TRIANGLE_STRIP, 0, 4)


def clear() -> None:
    _clear_color(0, 0, 0, 0)
    _clear(_COLOR)
