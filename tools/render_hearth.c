/*
 * render_hearth.c - procedural, seamlessly looping fireplace for YuleLog.
 *
 * Everything in the frame is generated here (no third-party footage), so the
 * resulting video is covered by YuleLog's own MIT license.
 *
 * Build:  gcc -O3 -march=native -ffast-math -o render_hearth render_hearth.c -lm
 * Render: ./render_hearth 1280 720 24 16 | ffmpeg -f rawvideo -pix_fmt rgb24 \
 *           -s 1280x720 -r 24 -i - -c:v libx264 -crf 22 -preset slow \
 *           -pix_fmt yuv420p -movflags +faststart yulelog_hearth.mp4
 *
 * Loop seamlessness: every time-varying term is periodic in the loop length.
 * Noise is periodic in its time axis (lattice wraps), flame scroll distance is
 * an integer number of noise periods, and every spark's lifetime divides the
 * loop.
 */
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int W, H, FPS, SECS;

static inline float clampf(float v, float a, float b) { return v < a ? a : (v > b ? b : v); }
static inline float mixf(float a, float b, float t) { return a + (b - a) * t; }
static inline float smooth(float a, float b, float x) {
    float t = clampf((x - a) / (b - a), 0.f, 1.f);
    return t * t * (3.f - 2.f * t);
}

/* ---- periodic 3D gradient noise -------------------------------------- */
static uint32_t hash3(int x, int y, int z) {
    uint32_t h = (uint32_t)x * 374761393u + (uint32_t)y * 668265263u + (uint32_t)z * 2147483647u;
    h = (h ^ (h >> 13)) * 1274126177u;
    return h ^ (h >> 16);
}
static inline float grad(int x, int y, int z, float fx, float fy, float fz) {
    uint32_t h = hash3(x, y, z) & 15u;
    float u = h < 8 ? fx : fy, v = h < 4 ? fy : (h == 12 || h == 14 ? fx : fz);
    return ((h & 1) ? -u : u) + ((h & 2) ? -v : v);
}
static inline int wrap(int v, int p) { int r = v % p; return r < 0 ? r + p : r; }
static inline float fade(float t) { return t * t * t * (t * (t * 6 - 15) + 10); }
/* px,py,pz: lattice periods (0 = not periodic) */
static float pnoise(float x, float y, float z, int px, int py, int pz) {
    int x0 = (int)floorf(x), y0 = (int)floorf(y), z0 = (int)floorf(z);
    float fx = x - x0, fy = y - y0, fz = z - z0;
    int x1 = x0 + 1, y1 = y0 + 1, z1 = z0 + 1;
    if (px) { x0 = wrap(x0, px); x1 = wrap(x1, px); }
    if (py) { y0 = wrap(y0, py); y1 = wrap(y1, py); }
    if (pz) { z0 = wrap(z0, pz); z1 = wrap(z1, pz); }
    float u = fade(fx), v = fade(fy), w = fade(fz);
    float a = mixf(grad(x0, y0, z0, fx, fy, fz), grad(x1, y0, z0, fx - 1, fy, fz), u);
    float b = mixf(grad(x0, y1, z0, fx, fy - 1, fz), grad(x1, y1, z0, fx - 1, fy - 1, fz), u);
    float c = mixf(grad(x0, y0, z1, fx, fy, fz - 1), grad(x1, y0, z1, fx - 1, fy, fz - 1), u);
    float d = mixf(grad(x0, y1, z1, fx, fy - 1, fz - 1), grad(x1, y1, z1, fx - 1, fy - 1, fz - 1), u);
    return mixf(mixf(a, b, v), mixf(c, d, v), w);
}
/* fbm, periodic in y with period PY*2^o and in z with PZ*2^o */
static float fbm(float x, float y, float z, int py, int pz, int oct) {
    float s = 0, a = 0.5f, f = 1;
    for (int o = 0; o < oct; o++) {
        s += a * pnoise(x * f, y * f, z * f, 0, py * (int)f, pz * (int)f);
        f *= 2; a *= 0.5f;
    }
    return s;
}

/* ---- static layers ----------------------------------------------------- */
static float *bg;      /* RGB float, wall + firebox, unlit albedo */
static float *glowmap; /* how much firelight reaches each pixel */
static float *logmask, *logmask2; /* log coverage (0..1): behind / in front of flames */
static float *logcol, *logcol2;    /* log albedo RGB */
static float *ember;   /* ember crack strength on logs / bed */

/* fireplace opening geometry (fractions of W/H) */
static float OX0, OX1, OY0, OY1, ARCH;

static int in_opening(float x, float y) {
    if (x < OX0 || x > OX1 || y > OY1) return 0;
    float cx = (OX0 + OX1) * 0.5f, hw = (OX1 - OX0) * 0.5f;
    /* gentle arch on top */
    float top = OY0 + ARCH * (1.f - sqrtf(clampf(1.f - powf((x - cx) / hw, 2.f), 0, 1)));
    return y >= top;
}

static void draw_log(float cx, float cy, float len, float rad, float ang, float seed, int front) {
    float *lm = front ? logmask2 : logmask, *lc = front ? logcol2 : logcol;
    float ca = cosf(ang), sa = sinf(ang);
    for (int y = 0; y < H; y++)
        for (int x = 0; x < W; x++) {
            float dx = x - cx, dy = y - cy;
            float u = dx * ca + dy * sa;      /* along log */
            float v = -dx * sa + dy * ca;     /* across */
            float hl = len * 0.5f;
            float uu = fabsf(u) > hl ? fabsf(u) - hl : 0;
            float d = sqrtf(uu * uu + v * v);
            if (d > rad + 1.5f) continue;
            float cov = clampf(rad + 1.f - d, 0, 1);
            int i = y * W + x;
            /* bark: streaks along the log */
            float n = fbm(u * 0.035f + seed, v * 0.25f, seed * 3, 0, 0, 4);
            float shade = 0.55f + 0.45f * (-v / rad);  /* top of log lighter */
            float r = (0.20f + 0.10f * n) * shade, g = (0.12f + 0.06f * n) * shade, b = (0.07f + 0.03f * n) * shade;
            int endcap = fabsf(u) > hl - rad * 0.35f;
            if (endcap) { /* cut end: lighter wood rings */
                float ring = 0.5f + 0.5f * sinf(sqrtf((fabsf(u) - hl) * (fabsf(u) - hl) + v * v) * 0.9f);
                r = 0.35f + 0.08f * ring; g = 0.22f + 0.05f * ring; b = 0.12f;
            }
            lm[i] = fmaxf(lm[i], cov);
            lc[i * 3] = mixf(lc[i * 3], r, cov);
            lc[i * 3 + 1] = mixf(lc[i * 3 + 1], g, cov);
            lc[i * 3 + 2] = mixf(lc[i * 3 + 2], b, cov);
            /* glowing cracks on the upper/inner side */
            float crack = fbm(u * 0.11f + seed * 7, v * 0.16f, 1.3f, 0, 0, 3);
            float e = smooth(0.30f, 0.36f, crack) * smooth(-0.2f, -0.85f, v / rad) * 0.9f;
            ember[i] = fmaxf(ember[i], e * cov);
        }
}

static void build_static(void) {
    bg = calloc((size_t)W * H * 3, sizeof(float));
    glowmap = calloc((size_t)W * H, sizeof(float));
    logmask = calloc((size_t)W * H, sizeof(float));
    logcol = calloc((size_t)W * H * 3, sizeof(float));
    logmask2 = calloc((size_t)W * H, sizeof(float));
    logcol2 = calloc((size_t)W * H * 3, sizeof(float));
    ember = calloc((size_t)W * H, sizeof(float));
    OX0 = 0.20f * W; OX1 = 0.80f * W; OY0 = 0.28f * H; OY1 = 0.86f * H; ARCH = 0.05f * H;
    float fcx = 0.5f * W, fcy = 0.74f * H;
    float brick_h = H / 26.f, brick_w = brick_h * 2.4f;
    for (int y = 0; y < H; y++)
        for (int x = 0; x < W; x++) {
            int i = y * W + x;
            float r, g, b;
            float dx = (x - fcx) / W, dy = (y - fcy) / H;
            float dist = sqrtf(dx * dx * 1.3f + dy * dy);
            if (in_opening(x, y)) {
                /* firebox: sooty back wall with faint fire-brick, ember bed at the bottom */
                int row = (int)(y / (brick_h * 0.8f));
                float off = (row & 1) ? brick_w * 0.5f : 0;
                float bx = fmodf(x + off, brick_w * 0.8f), by = fmodf(y, brick_h * 0.8f);
                float mortar = (bx < 2.f || by < 2.f) ? 0.55f : 1.f;
                float n = fbm(x * 0.02f, y * 0.02f, 5.f, 0, 0, 4);
                float soot = smooth(OY1, OY0, y) * 0.8f;
                r = (0.16f + 0.05f * n) * mortar * (1 - soot * 0.7f);
                g = (0.08f + 0.03f * n) * mortar * (1 - soot * 0.75f);
                b = (0.06f + 0.02f * n) * mortar * (1 - soot * 0.75f);
                float floor = smooth(OY1 - 0.07f * H, OY1 - 0.01f * H, y);
                if (floor > 0) {
                    float eb = fbm(x * 0.05f, y * 0.12f, 9.f, 0, 0, 4);
                    float e = smooth(0.05f, 0.35f, eb) * floor * smooth(0.36f, 0.12f, fabsf(dx));
                    ember[i] = fmaxf(ember[i], e * 0.9f);
                    r = mixf(r, 0.10f, floor * 0.6f); g = mixf(g, 0.07f, floor * 0.6f); b = mixf(b, 0.06f, floor * 0.6f);
                }
                glowmap[i] = 1.4f * expf(-dist * 4.5f) + 0.10f;
            } else {
                /* stone/brick surround */
                int row = (int)(y / brick_h);
                float off = (row & 1) ? brick_w * 0.5f : 0;
                int col = (int)((x + off) / brick_w);
                float bx = fmodf(x + off, brick_w), by = fmodf(y, brick_h);
                float edge = fminf(fminf(bx, brick_w - bx), fminf(by, brick_h - by));
                float mortar = smooth(1.0f, 3.0f, edge);
                float tint = (float)(hash3(row, col, 7) % 1000) / 1000.f;
                float n = fbm(x * 0.03f, y * 0.03f, 2.f, 0, 0, 5);
                r = mixf(0.30f, 0.42f + 0.10f * tint + 0.12f * n, mortar);
                g = mixf(0.28f, 0.20f + 0.05f * tint + 0.06f * n, mortar);
                b = mixf(0.26f, 0.15f + 0.03f * tint + 0.04f * n, mortar);
                /* mantel beam above the opening */
                float mtop = 0.17f * H, mbot = 0.235f * H;
                if (y > mtop && y < mbot && x > 0.12f * W && x < 0.88f * W) {
                    float grain = fbm(x * 0.012f, y * 0.25f, 3.f, 0, 0, 4);
                    float lip = smooth(mbot - 6, mbot, y) * 0.5f + smooth(mtop + 6, mtop, y) * 0.3f;
                    r = (0.46f + 0.12f * grain) * (1 - lip); g = (0.27f + 0.06f * grain) * (1 - lip); b = (0.14f + 0.03f * grain) * (1 - lip);
                }
                /* hearth stone in front */
                if (y > OY1) {
                    float n2 = fbm(x * 0.015f, y * 0.04f, 4.f, 0, 0, 4);
                    float sl = (fmodf(x, W / 7.f) < 2.f) ? 0.7f : 1.f;
                    r = (0.26f + 0.06f * n2) * sl; g = (0.24f + 0.05f * n2) * sl; b = (0.23f + 0.05f * n2) * sl;
                }
                /* shadow lip inside opening edge */
                glowmap[i] = 1.10f * expf(-dist * 2.9f) + 0.05f;
            }
            bg[i * 3] = r; bg[i * 3 + 1] = g; bg[i * 3 + 2] = b;
        }
    /* logs: back log, two front logs crossing */
    draw_log(0.50f * W, 0.775f * H, 0.38f * W, 0.038f * H, -0.02f, 1.0f, 0);
    draw_log(0.40f * W, 0.818f * H, 0.19f * W, 0.033f * H, 0.07f, 2.0f, 1);
    draw_log(0.605f * W, 0.820f * H, 0.18f * W, 0.032f * H, -0.08f, 3.0f, 1);
}

/* fire colour ramp */
static void fire_color(float v, float *r, float *g, float *b) {
    v = clampf(v, 0, 1);
    *r = clampf(v * 2.4f, 0, 1);
    *g = clampf((v - 0.22f) * 1.55f, 0, 1) * 0.88f;
    *b = clampf((v - 0.80f) * 2.0f, 0, 1) * 0.55f;
}

#define NSPARK 60
int main(int argc, char **argv) {
    W = argc > 1 ? atoi(argv[1]) : 1280;
    H = argc > 2 ? atoi(argv[2]) : 720;
    FPS = argc > 3 ? atoi(argv[3]) : 24;
    SECS = argc > 4 ? atoi(argv[4]) : 16;
    int frames = FPS * SECS;
    build_static();
    uint8_t *out = malloc((size_t)W * H * 3);
    float *fire = malloc((size_t)W * H * sizeof(float));

    /* sparks: each has an integer number of lifetimes per loop */
    float sx[NSPARK], sph[NSPARK], sper[NSPARK], samp[NSPARK], srise[NSPARK];
    srand(1225);
    for (int k = 0; k < NSPARK; k++) {
        sx[k] = 0.36f + 0.28f * (rand() / (float)RAND_MAX);
        int lives = 3 + rand() % 6;
        sper[k] = (float)SECS / lives;
        sph[k] = rand() / (float)RAND_MAX;
        samp[k] = 0.01f + 0.02f * (rand() / (float)RAND_MAX);
        srise[k] = 0.35f + 0.25f * (rand() / (float)RAND_MAX);
    }

    const int PZ = 4;            /* noise time period (lattice cells) */
    const int PY = 16;           /* noise vertical period (lattice cells) */
    const float FY = 0.0125f;    /* vertical frequency: cells per pixel */
    float fx0 = OX0, fx1 = OX1, fy0 = 0.30f * H, fy1 = OY1;
    float firebase = 0.79f * H, cx = 0.5f * W;

    for (int f = 0; f < frames; f++) {
        float t = (float)f / frames;            /* 0..1 loop phase */
        float z = t * PZ;                       /* periodic time axis */
        float scroll = t * PY * 3;              /* 3 full vertical periods per loop */
        /* global flicker, periodic */
        float flick = 0.88f + 0.08f * pnoise(0.5f, 0.5f, t * 8, 0, 0, 8) + 0.05f * pnoise(3.5f, 1.5f, t * 32, 0, 0, 32);

        memset(fire, 0, (size_t)W * H * sizeof(float));
        for (int y = (int)fy0; y < (int)fy1; y++)
            for (int x = (int)fx0; x < (int)fx1; x++) {
                if (!in_opening(x, y)) continue;
                float nx = (x - cx) / (0.5f * (fx1 - fx0));   /* -1..1 */
                float hgt = (firebase - y) / (firebase - fy0); /* 0 at base, 1 at top */
                if (hgt < -0.15f) hgt = -0.15f;
                /* flame body: three lobes above the logs */
                float lobe = 0.72f * expf(-powf((nx + 0.27f) / 0.19f, 2)) + 0.95f * expf(-powf((nx + 0.02f) / 0.21f, 2)) + 0.68f * expf(-powf((nx - 0.28f) / 0.18f, 2)) + 0.25f * expf(-powf(nx / 0.45f, 2));
                float tongue = fbm(x * 0.022f, y * FY + scroll, z, PY, PZ, 4);
                float wob = fbm(x * 0.006f + 11.f, y * FY * 0.5f + scroll * 0.5f, z + 2.f, PY / 2, PZ, 2);
                float v = lobe * (1.0f - hgt * (1.32f + 0.45f * wob)) + 0.75f * tongue - 0.05f;
                v *= smooth(-0.2f, 0.08f, hgt + 0.15f) * smooth(0.95f, 0.55f, hgt);
                v *= flick * 0.92f;
                fire[y * W + x] = clampf(v, 0, 1.2f);
            }

        float glow = flick;
        for (int y = 0; y < H; y++)
            for (int x = 0; x < W; x++) {
                int i = y * W + x;
                float lr = 1.0f, lg = 0.55f, lb = 0.25f;   /* firelight colour */
                float L = glowmap[i] * glow;
                float r = bg[i * 3] * (0.10f + L * lr * 1.6f);
                float g = bg[i * 3 + 1] * (0.10f + L * lg * 1.6f);
                float b = bg[i * 3 + 2] * (0.12f + L * lb * 1.6f);
                if (logmask[i] > 0) {
                    float lit = 0.35f + 0.9f * glow * glowmap[i];
                    r = mixf(r, logcol[i * 3] * lit * 1.3f, logmask[i]);
                    g = mixf(g, logcol[i * 3 + 1] * lit, logmask[i]);
                    b = mixf(b, logcol[i * 3 + 2] * lit * 0.8f, logmask[i]);
                }
                float pulse = 0.55f + 0.45f * pnoise(x * 0.04f, y * 0.04f, z * 2, 0, 0, PZ * 2);
                if (ember[i] > 0 && logmask2[i] < 0.5f) {
                    float e = ember[i] * clampf(pulse, 0, 1) * glow;
                    r += e * 1.0f; g += e * 0.32f; b += e * 0.05f;
                }
                float v = fire[i];
                if (v > 0) {
                    float fr, fg, fb;
                    fire_color(v, &fr, &fg, &fb);
                    float a = smooth(0.02f, 0.40f, v);
                    r = r * (1 - a * 0.5f) + fr * a; g = g * (1 - a * 0.5f) + fg * a; b = b * (1 - a * 0.5f) + fb * a;
                }
                if (logmask2[i] > 0) {
                    /* front logs: silhouetted against the flames, rim-lit on top */
                    float lit = 0.22f + 0.55f * glow * glowmap[i];
                    float lr = logcol2[i * 3] * lit * 1.3f, lg2 = logcol2[i * 3 + 1] * lit, lb2 = logcol2[i * 3 + 2] * lit * 0.8f;
                    if (ember[i] > 0) {
                        float e = ember[i] * clampf(pulse, 0, 1) * glow;
                        lr += e * 1.0f; lg2 += e * 0.30f; lb2 += e * 0.04f;
                    }
                    r = mixf(r, lr, logmask2[i]); g = mixf(g, lg2, logmask2[i]); b = mixf(b, lb2, logmask2[i]);
                }
                /* vignette */
                float vx = (x - 0.5f * W) / W, vy = (y - 0.55f * H) / H;
                float vig = 1.f - 0.9f * (vx * vx + vy * vy);
                r *= vig; g *= vig; b *= vig;
                out[i * 3] = (uint8_t)(clampf(powf(clampf(r, 0, 1), 1 / 1.15f), 0, 1) * 255);
                out[i * 3 + 1] = (uint8_t)(clampf(powf(clampf(g, 0, 1), 1 / 1.15f), 0, 1) * 255);
                out[i * 3 + 2] = (uint8_t)(clampf(powf(clampf(b, 0, 1), 1 / 1.15f), 0, 1) * 255);
            }

        /* sparks */
        for (int k = 0; k < NSPARK; k++) {
            float age = fmodf(t * SECS / sper[k] + sph[k], 1.f);   /* 0..1 */
            float px = sx[k] * W + samp[k] * W * sinf(age * 6.283f * 2 + k);
            float py = firebase - age * srise[k] * H;
            if (!in_opening(px, py)) continue;
            float bright = (1 - age) * smooth(0.0f, 0.08f, age);
            for (int dy = -3; dy <= 3; dy++)
                for (int dx = -3; dx <= 3; dx++) {
                    int xx = (int)px + dx, yy = (int)py + dy;
                    if (xx < 0 || yy < 0 || xx >= W || yy >= H) continue;
                    float d2 = dx * dx + dy * dy;
                    float a = bright * expf(-d2 * 0.7f);
                    int i = yy * W + xx;
                    int r = out[i * 3] + (int)(a * 255), g = out[i * 3 + 1] + (int)(a * 170), b = out[i * 3 + 2] + (int)(a * 60);
                    out[i * 3] = r > 255 ? 255 : r; out[i * 3 + 1] = g > 255 ? 255 : g; out[i * 3 + 2] = b > 255 ? 255 : b;
                }
        }
        fwrite(out, 1, (size_t)W * H * 3, stdout);
        if (f % 24 == 0) fprintf(stderr, "frame %d/%d\n", f, frames);
    }
    return 0;
}
