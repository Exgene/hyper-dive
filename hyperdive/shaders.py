"""Shaders. Output is premultiplied alpha, as GTK expects. Lengths are logical pixels, y pointing down.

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
#define tintAmount u[1].w
#define size u[2].xy
const vec3 TEAL = vec3(.00, .78, .74), INDIGO = vec3(.27, .22, 1.), PINK = vec3(1., .13, .50), GOLD = vec3(1., .64, .10);
vec3 tinted(vec3 c) { return mix(c, tint * (.45 + .75 * dot(c, vec3(.35, .4, .25))), tintAmount); }
vec3 palette(float x) {
    x = fract(x) * 4.;
    vec3 k = mix(TEAL, INDIGO, smoothstep(0., 1., x));
    k = mix(k, PINK, smoothstep(1., 2., x));
    k = mix(k, GOLD, smoothstep(2., 3., x));
    return tinted(mix(k, TEAL, smoothstep(3., 4., x)));
}
float box(vec2 p, vec2 half_, float r) {
    vec2 q = abs(p) - half_ + r;
    return length(max(q, 0.)) + min(max(q.x, q.y), 0.) - r;
}
// Breaks up the banding that dark gradients show on 8 bit screens.
float grain() { return (fract(52.9829189 * fract(dot(gl_FragCoord.xy, vec2(.06711056, .00583715)))) - .5) / 255.; }
"""

CARD = COMMON + """
#define card u[3]       // centre, half size
#define orb u[4].xyz    // centre, radius
#define corner u[4].w
#define comet u[5].x
#define glass u[5].y
#define px u[5].z

mat2 turn(float a) { float c = cos(a), s = sin(a); return mat2(c, -s, s, c); }

// Four ribbons of light folded inside a ball. p is the position on the ball, z the height towards the viewer.
vec3 liquid(vec2 p, float z) {
    vec2 q = p * (1.5 - .62 * z);               // lens: the middle is magnified
    for (int i = 1; i < 5; i++) {
        float f = float(i);
        q += (.30 + .16 * level) / f * vec2(sin(f * 1.9 * q.y + phase * 1.1 + f * 2.1),
                                            cos(f * 1.6 * q.x - phase * .9 + f * 1.3));
    }
    vec3 col = vec3(.012, .018, .075);
    float w = .13 + .10 * level;
    for (int i = 0; i < 4; i++) {
        float f = float(i);
        vec2 r = turn(f * .785 + phase * (.21 + .05 * f)) * q;
        float d = r.y + .34 * sin(r.x * 1.7 + phase * .8 + f * 1.9);
        float g = w * w / (d * d + w * w);
        col += palette(f * .25 + .06 * r.x) * (g * 1.05 + g * g * g * .55) * (.35 + .75 * z);
    }
    return col;
}

void main() {
    vec2 at = uv * size, c = at - card.xy, o = at - orb.xy;
    float dist = length(o), ang = atan(o.y, o.x);
    float d = box(c, card.zw, corner), inside = 1. - smoothstep(-px, px, d);
    float around = atan(c.y / card.w, c.x / card.z) / 6.2832;

    // Shadow and coloured glow under the glass, fading out before the edge of the surface.
    vec2 m = min(at, size - at);
    float fade = smoothstep(0., 34., min(m.x, m.y));
    float shade = exp(-max(box(c - vec2(0., 10.), card.zw, corner), 0.) / 17.) * .46;
    float aura = exp(-max(d, 0.) / (9. + 12. * level)) * (.10 + .34 * level + .16 * comet)
               * (.35 + .65 * exp(-dist / 190.));
    vec4 col = vec4(palette(around + phase * .05) * aura, shade + aura * .7 * (1. - shade)) * fade;

    // Smoked glass, lit from within by the orb.
    float v = clamp(c.y / card.w * .5 + .5, 0., 1.);
    vec3 body = mix(vec3(.068, .072, .125), vec3(.030, .030, .062), v) * glass;
    vec3 near = palette(ang / 6.2832 + phase * .05);
    body += near * (.34 + .55 * level) * exp(-max(dist - orb.z, 0.) / (30. + 46. * level));
    // A slow aurora pooling along the bottom of the glass.
    float wave = .5 + .5 * sin(c.x * .017 + phase * .9 + 1.6 * sin(c.x * .009 - phase * .6));
    body += palette(c.x * .0016 + phase * .06) * wave * exp(-(card.w - c.y) / (9. + 16. * level)) * (.13 + .34 * level + .10 * energy);

    // Rim: bright near the orb and along the top, with a light that runs round while working.
    float line = 1. - smoothstep(.55, .55 + px * 1.6, abs(d + .9));
    float run = fract(around - phase * .16);
    float run2 = fract(run + .5);               // each light has a soft nose and a long tail
    float tail = pow(run, 7.) * smoothstep(1., .965, run) + pow(run2, 7.) * smoothstep(1., .965, run2) * .55;
    vec3 rimc = palette(around + phase * .05);
    vec3 rim = vec3(.13 + .12 * (1. - v)) + rimc * (.18 + .95 * exp(-max(dist - orb.z, 0.) / 80.) + .5 * level)
             + mix(rimc, vec3(1.), .45) * tail * comet * 1.5;
    body = mix(body, max(body, min(rim, 1.)), line);
    body += rimc * tail * comet * .30 * exp(d / 7.);
    col = mix(col, vec4(min(body, 1.), glass), inside);

    // The orb. Its outline ripples with the voice.
    float rip = (.006 + .019 * level) * (sin(ang * 3. + phase * 2.1) + .8 * sin(ang * 5. - phase * 2.7) + .6 * sin(ang * 2. + phase * 1.3));
    float R = orb.z * (1. + .012 * sin(phase * 1.6) + .20 * level + rip);
    if (dist < R * 3.2) {
        float out_ = max(dist - R, 0.) / R;
        float halo = (exp(-out_ * (6.5 - 2.6 * level)) * (.42 + .4 * level)) * smoothstep(2.2, .9, out_) * fade;
        col = vec4(col.rgb + near * halo * (1. - col.rgb), col.a + halo * .5 * (1. - col.a));
        vec2 p = o / R;
        float z = sqrt(max(0., 1. - dot(p, p)));
        vec3 l = liquid(p, z);
        l += palette(ang / 6.2832 + phase * .06) * pow(1. - z, 2.4) * 1.25;               // iridescent rim
        l *= mix(1., .55, smoothstep(.1, 1., p.y) * (1. - z * .4));                        // weight at the bottom
        l = 1. - exp(-l * 1.45);
        vec3 n = vec3(p, z);
        l += .80 * pow(max(dot(n, normalize(vec3(-.42, -.62, .72))), 0.), 46.);            // key light
        l += palette(.1 + phase * .05) * .55 * pow(max(dot(n, normalize(vec3(.50, .72, .48))), 0.), 18.);
        float ball = 1. - smoothstep(R - px, R + px, dist);
        col = mix(col, vec4(min(l, 1.), 1.), ball);
    }
    frag = clamp(col + vec4(vec3(grain()), 0.) * col.a, 0., 1.) * show;
}
"""

EDGE = COMMON + """
#define screen u[3].xy
#define depth u[3].z
#define gap u[3].w
// The picture has a row for each side: top, bottom, left, right. The last two run downwards.
vec2 place(vec2 at) {
    float row = floor(at.y / (depth + 2. * gap)), y = at.y - row * (depth + 2. * gap) - gap;
    if (row < 2.) return vec2(at.x, row < 1. ? y : screen.y - depth + y);
    return vec2((row < 3. ? depth : screen.x) - y, depth + at.x);
}
void main() {
    vec2 at = place(uv * size), h = screen * .5, p = at - h;
    float d = max(-box(p, h, 22.), 0.);
    // Distance along the frame, so light travels at an even speed on every side.
    float a = atan(p.y / h.y, p.x / h.x) / 6.2832;
    float n = .5 + .28 * sin(a * 18.85 + phase * 1.1) + .22 * sin(a * 43.98 - phase * 1.7);
    float w = 6. + 15. * n * (.5 + .6 * energy) + 14. * level;
    float g = exp(-d / w) * (.34 + .36 * n) + exp(-d / 2.6) * .62;
    g = min(g, 1.) * smoothstep(depth, depth * .35, d) * show;
    vec3 c = palette(a + phase * .05);
    c = mix(c, vec3(1.), .38 * exp(-d / 2.2));
    frag = clamp(vec4(c * g, g * .95) + vec4(vec3(grain()), 0.) * g, 0., 1.);
}
"""

RING = COMMON + """
#define age u[3].x
void main() {
    vec2 p = (uv - .5) * size;
    float r = length(p), k = 1. - age, out_ = 1. - k * k * k;
    float R = 7. + 40. * out_, R2 = 7. + 26. * out_;
    float g = exp(-abs(r - R) / (1.1 + 2.2 * k)) * k + exp(-abs(r - R2) / 1.4) * k * k * .7
            + exp(-r * r / 34.) * k + exp(-r / 16.) * k * .35;
    g = min(g, 1.) * smoothstep(size.x * .5, size.x * .4, r);
    vec3 c = mix(palette(atan(p.y, p.x) / 6.2832 + phase * .2), vec3(1.), .30 + .5 * exp(-r * r / 40.));
    // A dark seat keeps the ring visible on white pages.
    float seat = exp(-abs(r - R) / 6.) * .35 * k * smoothstep(size.x * .5, size.x * .4, r);
    frag = vec4(c * g, g + seat * (1. - g)) * show;
}
"""
