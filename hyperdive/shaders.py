"""Shaders. Output is premultiplied alpha, as GTK expects. Lengths are logical pixels, y pointing down.

Everything moving is drawn as a matrix of square lights, each a whole number of screen pixels wide, in one accent colour.
All inputs arrive in one array, because one call a frame is cheaper than fifteen. Its layout is
that of the defines here and of the lists that ui.py builds.
"""

INPUTS = 6

VERTEX = """
out vec2 uv;
void main() {
    vec2 pos = vec2(gl_VertexID & 1, gl_VertexID >> 1);
    uv = vec2(pos.x, 1. - pos.y);
    gl_Position = vec4(pos * 2. - 1., 0., 1.);
}
"""

COMMON = """
in vec2 uv; out vec4 frag;
uniform vec4 u[6];
#define phase u[0].x
#define level u[0].y
#define energy u[0].z
#define show u[0].w
#define tint u[1].xyz
#define size u[2].xy
const float TAU = 6.2832;
// Ordered dither: how bright a light must be meant to be before the one in this cell goes on.
float bayer(vec2 c) {
    ivec2 i = ivec2(mod(c, 4.));
    int m[16] = int[16](0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5);
    return (float(m[i.y * 4 + i.x]) + .5) / 16.;
}
"""

CARD = COMMON + """
#define card u[3]       // centre, half size
#define orb u[4].xy     // centre of the matrix
#define cell u[4].z     // width of one light with its gap
#define dot_ u[4].w     // one pixel of the screen
#define comet u[5].x
#define glass u[5].y
#define figure u[5].z   // 0 voice, 1 thinking, 2 working, 3 question, 4 done, 5 stopped
#define unfold u[5].w
const float HALF = 6.;  // the matrix has 13 by 13 lights

float stroke(vec2 p, vec2 a, vec2 b) {
    vec2 d = b - a;
    return length(p - a - d * clamp(dot(p - a, d) / dot(d, d), 0., 1.));
}

// How bright the light at c is, counted from the middle.
float matrix(vec2 c) {
    float r = length(c), a = atan(c.y, c.x);
    if (r > HALF + .4) return 0.;
    float base = .09;
    if (figure < .5) {          // a ball whose surface the voice disturbs
        float R = 2.9 + 3. * level + .35 * sin(phase * 1.6) + (.25 + 1.3 * level) * sin(a * 3. + phase * 2.) * sin(a * 2. - phase * 1.3);
        float wave = .5 + .5 * sin(r * 1.5 - phase * 3.2);
        return max(base, smoothstep(R + .7, R - .3, r) * (.38 + .62 * wave));
    }
    if (figure < 1.5) {         // a light goes round
        float turn = fract(a / TAU - phase * .32);
        return max(base, step(3.6, r) * step(r, 5.7) * pow(turn, 2.2) + step(r, 1.5) * (.35 + .3 * sin(phase * 3.)));
    }
    if (figure < 2.5) {         // columns at work
        float h = 1. + 4.2 * abs(sin(c.x * .9 + phase * 2.3) * cos(c.x * .37 - phase * 1.1));
        return max(base, step(abs(c.y), h) * (1. - .09 * abs(c.y)) * step(abs(mod(c.x, 2.)), .5));
    }
    float d = figure < 3.5 ? min(stroke(c, vec2(0., -4.), vec2(0., 1.)), stroke(c, vec2(0., 3.95), vec2(0., 4.05)))
            : figure < 4.5 ? min(stroke(c, vec2(-4., 0.), vec2(-1., 3.)), stroke(c, vec2(-1., 3.), vec2(4., -2.)))
            : min(stroke(c, vec2(-3.), vec2(3.)), stroke(c, vec2(-3., 3.), vec2(3., -3.)));
    float pulse = figure < 3.5 ? .8 + .2 * sin(phase * 5.) : 1.;
    return max(base, step(d, .75) * pulse);
}

void main() {
    vec2 at = uv * size, c = at - card.xy, q = abs(c) - card.zw;
    // Square, with one step cut out of each corner.
    float outside = max(max(q.x, q.y), min(q.x, q.y) + cell);
    float inside = step(outside, 0.);
    vec2 m = min(at, size - at);
    float shade = .42 * exp(-max(max(q.x, q.y - 3.), 0.) / 6.) * smoothstep(0., 10., min(m.x, m.y));
    vec4 col = vec4(0., 0., 0., shade);

    vec3 body = GROUND;
    // The frame: a thin line, on which short dashes run while there is work.
    float line = step(-dot_ * 1.5, outside);
    float way = abs(c.y) / card.w > abs(c.x) / card.z ? (c.y < 0. ? at.x : -at.x) : (c.x > 0. ? at.y : -at.y);
    float dash = step(.62, fract(floor(way / cell) / 14. - phase * .55)) * comet;
    float lit = max(dash, .30 + .55 * level);
    body = mix(body, mix(LINE, tint, lit), line);

    vec2 g = (at - orb) / cell + .5, id = floor(g), in_ = fract(g) * cell;
    float square = step(max(in_.x, in_.y), cell - dot_ * 1.01);
    body = mix(body, mix(GROUND, tint, matrix(id)), square * step(max(abs(id.x), abs(id.y)), HALF) * step(.001, matrix(id)));
    // Lines of a tube, hardly there.
    body *= 1. - .05 * step(.5, fract(at.y / (dot_ * 4.)));
    col = mix(col, vec4(body * glass, glass), inside);
    frag = col * show;
}
"""

EDGE = COMMON + """
#define screen u[3].xy
#define depth u[3].z
#define gap u[3].w
#define cell 4.
// The picture has a row for each side: top, bottom, left, right. The last two run downwards.
vec2 place(vec2 at) {
    float row = floor(at.y / (depth + 2. * gap)), y = at.y - row * (depth + 2. * gap) - gap;
    if (row < 2.) return vec2(at.x, row < 1. ? y : screen.y - depth + y);
    return vec2((row < 3. ? depth : screen.x) - y, depth + at.x);
}
void main() {
    vec2 at = place(uv * size), far = screen - at;
    vec2 near = min(at, far);
    float d = floor(min(near.x, near.y) / cell);                // rows of lights from the edge
    bool flat_ = floor(near.y / cell) <= floor(near.x / cell);
    float along = floor((flat_ ? at.x : at.y) / cell);
    float way = flat_ ? (at.y < far.y ? along : -along) : (at.x > far.x ? along : -along);
    float wave = .5 + .5 * sin(way * .045 - phase * 1.7) * sin(way * .017 + phase * .6);
    float want = (.25 + .75 * wave) * (.7 + .5 * energy) * exp(-d / (.7 + 1.1 * wave));
    float on = d < .5 ? .15 + .55 * wave : step(bayer(vec2(along, d)), want) * .45;
    vec2 in_ = mod(flat_ ? vec2(at.x, near.y) : vec2(near.x, at.y), cell);
    float g = on * step(max(in_.x, in_.y), cell - 1.) * show * step(d, depth / cell - 1.);
    frag = vec4(tint * g, g);
}
"""

RING = COMMON + """
#define age u[3].x
void main() {
    const float cell = 4.;
    vec2 p = (uv - .5) * size, id = floor(p / cell + .5), in_ = mod(p + cell * .5, cell);
    float k = 1. - age, R = floor(1.5 + 9. * (1. - k * k * k)), r = max(abs(id.x), abs(id.y));
    float corner = step(R - 2.5, min(abs(id.x), abs(id.y)));    // the brackets of a viewfinder
    float g = max(step(abs(r - R), .5) * corner, step(length(id), 1.1) * step(.35, k)) * step(.12, k);
    float light = g * step(max(in_.x, in_.y), cell - 1.);
    // A dark seat keeps the marks visible on white pages.
    frag = vec4(tint * light, max(light, g * .8)) * show;
}
"""


def coloured(source: str, ground: tuple[float, float, float], line: tuple[float, float, float]) -> str:
    """The source with the colours that never change."""
    def vec(c: tuple[float, float, float]) -> str:
        return f"vec3({c[0]:.4f}, {c[1]:.4f}, {c[2]:.4f})"
    return f"#define GROUND {vec(ground)}\n#define LINE {vec(line)}\n{source}"
