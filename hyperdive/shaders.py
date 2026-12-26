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
"""

CARD = COMMON + """
#define card u[3]       // centre, half size
#define orb u[4].xy     // centre of the matrix
#define cell u[4].z     // width of one light with its gap
#define dot_ u[4].w     // one pixel of the screen
#define glass u[5].x
#define figure u[5].y   // 0 voice, 1 thinking, 2 working, 3 question, 4 done, 5 stopped
const float HALF = 4.;  // the matrix has 9 by 9 lights

float stroke(vec2 p, vec2 a, vec2 b) {
    vec2 d = b - a;
    return length(p - a - d * clamp(dot(p - a, d) / dot(d, d), 0., 1.));
}

// How bright the light at c is, counted from the middle.
float matrix(vec2 c) {
    float r = length(c), a = atan(c.y, c.x);
    if (r > HALF + .4) return 0.;
    if (figure < .5) {          // a ball whose surface the voice disturbs
        float R = 2.1 + 2.2 * level + .3 * sin(phase * 1.6) + (.15 + 1.1 * level) * sin(a * 3. + phase * 2.) * sin(a * 2. - phase * 1.3);
        return smoothstep(R + .6, R - .3, r) * (.45 + .55 * (.5 + .5 * sin(r * 1.9 - phase * 3.2)));
    }
    if (figure < 1.5)           // a light goes round
        return step(2.7, r) * step(r, 4.2) * (.10 + .90 * pow(fract(a / TAU - phase * .32), 2.2));
    if (figure < 2.5)           // columns at work
        return step(abs(c.y), .5 + 3. * abs(sin(c.x * .9 + phase * 2.3) * cos(c.x * .37 - phase * 1.1))) * step(abs(mod(c.x, 2.)), .5);
    float d = figure < 3.5 ? min(stroke(c, vec2(0., -3.), vec2(0., 1.)), stroke(c, vec2(0., 2.95), vec2(0., 3.05)))
            : figure < 4.5 ? min(stroke(c, vec2(-3., 0.), vec2(-1., 2.)), stroke(c, vec2(-1., 2.), vec2(3., -2.)))
            : min(stroke(c, vec2(-2.), vec2(2.)), stroke(c, vec2(-2., 2.), vec2(2., -2.)));
    return step(d, .6);
}

void main() {
    vec2 at = uv * size, c = at - card.xy, q = abs(c) - card.zw;
    float outside = max(q.x, q.y);
    float inside = step(outside, 0.);
    vec2 m = min(at, size - at);
    float shade = .42 * exp(-max(max(q.x, q.y - 3.), 0.) / 6.) * smoothstep(0., 10., min(m.x, m.y));
    vec4 col = vec4(0., 0., 0., shade);

    vec3 body = GROUND;
    body = mix(body, LINE, step(-dot_ * 1.01, outside));

    vec2 g = (at - orb) / cell + .5, id = floor(g), in_ = fract(g) * cell;
    float square = step(max(in_.x, in_.y), cell - dot_ * 1.01);
    body = mix(body, mix(GROUND, tint, matrix(id)), square * step(max(abs(id.x), abs(id.y)), HALF));
    col = mix(col, vec4(body * glass, glass), inside);
    frag = col * show;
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
