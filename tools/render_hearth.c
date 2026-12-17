/*
 * render_hearth.c - animates the YuleLog hearth (original artwork, MIT).
 *
 * Reads the static layers written by hearth_scene.py and renders a seamless
 * loop: domain-warped flames, firelight that follows the flames, pulsing
 * embers, twinkling mantel lights, sparks and bloom. Raw rgb24 frames go to
 * stdout.
 *
 *   gcc -O3 -march=native -ffast-math -fopenmp -o render_hearth render_hearth.c -lm
 *   ./render_hearth LAYERDIR 1920 1080 30 20 | ffmpeg -f rawvideo -pix_fmt rgb24 \
 *       -s 1920x1080 -r 30 -i - -c:v libx264 -crf 20 -preset slow -pix_fmt yuv420p out.mp4
 *
 * Every time-varying term is periodic in the loop: noise wraps in its time
 * axis, the flames scroll a whole number of noise periods, twinkles and
 * sparks complete whole cycles.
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

/* periodic 3D gradient noise ------------------------------------------- */
static inline uint32_t hash3(int x, int y, int z) {
    uint32_t h = (uint32_t)x * 374761393u + (uint32_t)y * 668265263u + (uint32_t)z * 2246822519u;
    h = (h ^ (h >> 13)) * 1274126177u;
    return h ^ (h >> 16);
}
static inline float grad(int x, int y, int z, float fx, float fy, float fz) {
    uint32_t h = hash3(x, y, z) & 15u;
    float u = h < 8 ? fx : fy, v = h < 4 ? fy : (h == 12 || h == 14 ? fx : fz);
    return ((h & 1) ? -u : u) + ((h & 2) ? -v : v);
}
static inline int wrapi(int v, int p) { int r = v % p; return r < 0 ? r + p : r; }
static inline float fade(float t) { return t * t * t * (t * (t * 6 - 15) + 10); }
static float pnoise(float x, float y, float z, int py, int pz) {
    int x0 = (int)floorf(x), y0 = (int)floorf(y), z0 = (int)floorf(z);
    float fx = x - x0, fy = y - y0, fz = z - z0;
    int x1 = x0 + 1, y1 = y0 + 1, z1 = z0 + 1;
    if (py) { y0 = wrapi(y0, py); y1 = wrapi(y1, py); }
    if (pz) { z0 = wrapi(z0, pz); z1 = wrapi(z1, pz); }
    float u = fade(fx), v = fade(fy), w = fade(fz);
    float a = mixf(grad(x0, y0, z0, fx, fy, fz), grad(x1, y0, z0, fx - 1, fy, fz), u);
    float b = mixf(grad(x0, y1, z0, fx, fy - 1, fz), grad(x1, y1, z0, fx - 1, fy - 1, fz), u);
    float c = mixf(grad(x0, y0, z1, fx, fy, fz - 1), grad(x1, y0, z1, fx - 1, fy, fz - 1), u);
    float d = mixf(grad(x0, y1, z1, fx, fy - 1, fz - 1), grad(x1, y1, z1, fx - 1, fy - 1, fz - 1), u);
    return mixf(mixf(a, b, v), mixf(c, d, v), w);
}
static float fbm(float x, float y, float z, int py, int pz, int oct) {
    float s = 0, a = 0.5f, f = 1;
    for (int o = 0; o < oct; o++) {
        s += a * pnoise(x * f, y * f, z * f, py * (int)f, pz * (int)f);
        f *= 2; a *= 0.5f;
    }
    return s;
}

/* layers ----------------------------------------------------------------- */
static float *load(const char *dir, const char *name, int ch) {
    char path[1024];
    snprintf(path, sizeof path, "%s/%s.f32", dir, name);
    FILE *f = fopen(path, "rb");
    if (!f) { perror(path); exit(1); }
    size_t n = (size_t)W * H * ch;
    float *buf = malloc(n * sizeof(float));
    if (fread(buf, sizeof(float), n, f) != n) { fprintf(stderr, "short read %s\n", path); exit(1); }
    fclose(f);
    return buf;
}

typedef struct { float x, y, r, g, b, ph; int k; } Bulb;

static void box_blur(float *img, float *tmp, int w, int h, int r) {
    /* separable box blur on a 3-channel image */
    for (int y = 0; y < h; y++)
        for (int c = 0; c < 3; c++) {
            float acc = 0; int n = 0;
            for (int x = -r; x <= r; x++) if (x >= 0 && x < w) { acc += img[(y * w + x) * 3 + c]; n++; }
            for (int x = 0; x < w; x++) {
                tmp[(y * w + x) * 3 + c] = acc / n;
                int xo = x - r, xi = x + r + 1;
                if (xo >= 0) { acc -= img[(y * w + xo) * 3 + c]; n--; }
                if (xi < w) { acc += img[(y * w + xi) * 3 + c]; n++; }
            }
        }
    for (int x = 0; x < w; x++)
        for (int c = 0; c < 3; c++) {
            float acc = 0; int n = 0;
            for (int y = -r; y <= r; y++) if (y >= 0 && y < h) { acc += tmp[(y * w + x) * 3 + c]; n++; }
            for (int y = 0; y < h; y++) {
                img[(y * w + x) * 3 + c] = acc / n;
                int yo = y - r, yi = y + r + 1;
                if (yo >= 0) { acc -= tmp[(yo * w + x) * 3 + c]; n--; }
                if (yi < h) { acc += tmp[(yi * w + x) * 3 + c]; n++; }
            }
        }
}

static void fire_ramp(float T, float *r, float *g, float *b) {
    /* dull red -> orange -> yellow -> warm white */
    static const float k[6][4] = {
        {0.00f, 0.25f, 0.02f, 0.00f}, {0.25f, 0.85f, 0.18f, 0.01f}, {0.50f, 1.00f, 0.45f, 0.04f},
        {0.72f, 1.00f, 0.70f, 0.16f}, {0.88f, 1.00f, 0.88f, 0.48f}, {1.00f, 1.00f, 0.97f, 0.82f}};
    T = clampf(T, 0, 1);
    for (int i = 0; i < 5; i++)
        if (T <= k[i + 1][0]) {
            float u = (T - k[i][0]) / (k[i + 1][0] - k[i][0]);
            *r = mixf(k[i][1], k[i + 1][1], u); *g = mixf(k[i][2], k[i + 1][2], u); *b = mixf(k[i][3], k[i + 1][3], u);
            return;
        }
    *r = k[5][1]; *g = k[5][2]; *b = k[5][3];
}

#define NSPARK 70
int main(int argc, char **argv) {
    if (argc < 6) { fprintf(stderr, "usage: %s LAYERDIR W H FPS SECS [FRAME]\n", argv[0]); return 2; }
    const char *dir = argv[1];
    W = atoi(argv[2]); H = atoi(argv[3]); FPS = atoi(argv[4]); SECS = atoi(argv[5]);
    int only = argc > 6 ? atoi(argv[6]) : -1;      /* render just one frame (previews) */
    float S = H / 1080.f;
    float *albedo = load(dir, "albedo", 3), *light = load(dir, "light", 1);
    float *back = load(dir, "back", 4), *front = load(dir, "front", 4);
    float *rim = load(dir, "rim", 1), *ember = load(dir, "ember", 1);

    Bulb bulbs[512]; int nb = 0;
    { char path[1024]; snprintf(path, sizeof path, "%s/bulbs.txt", dir);
      FILE *f = fopen(path, "r");
      if (f) { while (nb < 512 && fscanf(f, "%f %f %f %f %f %f", &bulbs[nb].x, &bulbs[nb].y, &bulbs[nb].r,
                                         &bulbs[nb].g, &bulbs[nb].b, &bulbs[nb].ph) == 6) {
                  bulbs[nb].k = 1 + (int)(bulbs[nb].ph * 997) % 3; nb++; }
               fclose(f); } }

    int frames = FPS * SECS;
    float *fireA = calloc((size_t)W * H, sizeof(float));
    float *fireC = calloc((size_t)W * H * 3, sizeof(float));
    int qw = W / 4, qh = H / 4;
    float *bloom = calloc((size_t)qw * qh * 3, sizeof(float)), *tmp = calloc((size_t)qw * qh * 3, sizeof(float));
    float *emis = calloc((size_t)W * H * 3, sizeof(float));
    uint8_t *out = malloc((size_t)W * H * 3);

    /* fire region */
    float cx = 0.5f * W, base = 0.735f * H;
    int fx0 = (int)(0.30f * W), fx1 = (int)(0.70f * W), fy0 = (int)(0.30f * H), fy1 = (int)(0.80f * H);
    const int PZ = 5, PY = 8;
    const float fy = 1.f / (95.f * S), fxq = 1.f / (38.f * S);

    float sx[NSPARK], sph[NSPARK], samp[NSPARK], srise[NSPARK], swob[NSPARK]; int slives[NSPARK];
    srand(1225);
    for (int k = 0; k < NSPARK; k++) {
        sx[k] = 0.40f + 0.20f * (rand() / (float)RAND_MAX);
        slives[k] = 2 + rand() % 5;
        sph[k] = rand() / (float)RAND_MAX;
        samp[k] = (6 + 18 * (rand() / (float)RAND_MAX)) * S;
        srise[k] = (0.22f + 0.22f * (rand() / (float)RAND_MAX)) * H;
        swob[k] = 1 + rand() % 3;
    }

    for (int f = 0; f < frames; f++) {
        if (only >= 0 && f != only) continue;
        float t = (float)f / frames;
        float z = t * PZ;
        float scroll = t * PY * 4;            /* four whole vertical periods per loop */

        /* ---- flames */
        double eL = 0, eR = 0;
        #pragma omp parallel for reduction(+:eL,eR) schedule(dynamic, 8)
        for (int y = fy0; y < fy1; y++) {
            for (int x = fx0; x < fx1; x++) {
                int i = y * W + x;
                float nx = (x - cx) / (0.20f * W);
                float h = (base - y) / (0.40f * H);
                /* tongues whose heights breathe independently (periodic in t) */
                float lobe = 0;
                static const float lx[5] = {-0.55f, -0.27f, 0.02f, 0.30f, 0.56f};
                static const float lw[5] = {0.20f, 0.22f, 0.26f, 0.22f, 0.20f};
                static const float la[5] = {0.50f, 0.80f, 0.95f, 0.80f, 0.50f};
                for (int k = 0; k < 5; k++) {
                    float breathe = 0.80f + 0.35f * pnoise(3.1f * k + 0.5f, 0.5f, t * 6, 0, 6);
                    float d = (nx - lx[k]) / lw[k];
                    lobe += la[k] * breathe * expf(-d * d);
                }
                float wx = fbm(x * fxq * 0.5f, y * fy * 0.5f + scroll * 0.5f, z, PY / 2, PZ, 3);
                float wy = fbm(x * fxq * 0.5f + 7.3f, y * fy * 0.5f + scroll * 0.5f + 3.1f, z + 1.7f, PY / 2, PZ, 3);
                float px = x * fxq + 1.6f * wx, py = y * fy + scroll + 1.2f * wy;
                float n = fbm(px, py, z, PY, PZ, 5);
                float v = lobe * (1.0f - h * 1.6f) + 0.85f * n - 0.16f;
                v *= smooth(1.0f, 0.72f, fabsf(nx));
                v *= smooth(-0.12f, 0.05f, h) * smooth(1.05f, 0.55f, h);
                float a = smooth(0.0f, 0.30f, v);
                float T = clampf(v * 1.05f + 0.08f * (1 - h), 0, 1);
                float r, g, b;
                fire_ramp(T, &r, &g, &b);
                fireA[i] = a;
                fireC[i * 3] = r; fireC[i * 3 + 1] = g; fireC[i * 3 + 2] = b;
                float e = a * (0.3f + T);
                if (x < cx) eL += e; else eR += e;
            }
        }
        float etot = (float)(eL + eR) / ((fx1 - fx0) * (fy1 - fy0) * 0.22f);
        float tilt = (float)((eR - eL) / (eL + eR + 1e-6));
        float glow = clampf(0.6f + 0.45f * etot, 0.6f, 1.1f);

        /* ---- compose */
        #pragma omp parallel for schedule(static)
        for (int y = 0; y < H; y++) {
            for (int x = 0; x < W; x++) {
                int i = y * W + x;
                float L = light[i] * glow * (1.f + 0.35f * tilt * (x - cx) / (0.5f * W));
                float lr = 1.00f, lg = 0.56f, lb = 0.26f;
                float amb = 0.045f;
                float r = albedo[i * 3] * (amb + L * lr * 1.45f);
                float g = albedo[i * 3 + 1] * (amb + L * lg * 1.45f);
                float b = albedo[i * 3 + 2] * (amb * 1.3f + L * lb * 1.45f);
                float er = 0, eg = 0, eb = 0;
                float ba = back[i * 4 + 3];
                if (ba > 0) {
                    float lit = 0.08f + 0.45f * glow * light[i] + 0.8f * glow * rim[i];
                    r = mixf(r, back[i * 4] * lit * 1.25f, ba);
                    g = mixf(g, back[i * 4 + 1] * lit * 0.95f, ba);
                    b = mixf(b, back[i * 4 + 2] * lit * 0.7f, ba);
                }
                float fa = fireA[i];
                if (fa > 0) {
                    float fr = fireC[i * 3], fg = fireC[i * 3 + 1], fb = fireC[i * 3 + 2];
                    r = r * (1 - fa * 0.85f) + fr * fa; g = g * (1 - fa * 0.85f) + fg * fa; b = b * (1 - fa * 0.85f) + fb * fa;
                    er += fr * fa * 0.35f; eg += fg * fa * 0.35f; eb += fb * fa * 0.35f;
                }
                float ea = front[i * 4 + 3];
                if (ea > 0) {
                    float lit = 0.06f + 0.25f * glow * light[i] + 0.85f * glow * rim[i];
                    r = mixf(r, front[i * 4] * lit * 1.3f, ea);
                    g = mixf(g, front[i * 4 + 1] * lit * 0.95f, ea);
                    b = mixf(b, front[i * 4 + 2] * lit * 0.7f, ea);
                }
                float em = ember[i];
                if (em > 0) {
                    float p = 0.5f + 0.5f * pnoise(x * 0.025f / S, y * 0.025f / S, z * 2, 0, PZ * 2);
                    p = clampf(p * p * 1.6f, 0, 1.2f) * (0.7f + 0.3f * glow);
                    float e = em * p;
                    r += e * 1.10f; g += e * 0.34f; b += e * 0.05f;
                    er += e * 0.9f; eg += e * 0.25f; eb += e * 0.03f;
                }
                fireA[i] = 0; /* reused next frame */
                out[i * 3] = 0;
                emis[i * 3] = er; emis[i * 3 + 1] = eg; emis[i * 3 + 2] = eb;
                /* stash linear colour in fireC for the final pass */
                fireC[i * 3] = r; fireC[i * 3 + 1] = g; fireC[i * 3 + 2] = b;
            }
        }

        /* ---- twinkle lights */
        for (int k = 0; k < nb; k++) {
            float tw = 0.55f + 0.45f * (0.5f + 0.5f * sinf(6.2831853f * (t * bulbs[k].k * 3 + bulbs[k].ph)));
            float rad = 16 * S;
            int x0 = (int)(bulbs[k].x - rad), x1 = (int)(bulbs[k].x + rad), y0 = (int)(bulbs[k].y - rad), y1 = (int)(bulbs[k].y + rad);
            for (int y = y0; y <= y1; y++)
                for (int x = x0; x <= x1; x++) {
                    if (x < 0 || y < 0 || x >= W || y >= H) continue;
                    float dx = x - bulbs[k].x, dy = y - bulbs[k].y, d2 = (dx * dx + dy * dy) / (S * S);
                    float core = expf(-d2 / 5.f) * 1.4f, halo = expf(-d2 / 70.f) * 0.35f;
                    float a = (core + halo) * tw;
                    int i = y * W + x;
                    fireC[i * 3] += a * bulbs[k].r; fireC[i * 3 + 1] += a * bulbs[k].g; fireC[i * 3 + 2] += a * bulbs[k].b;
                    emis[i * 3] += a * bulbs[k].r * 0.8f; emis[i * 3 + 1] += a * bulbs[k].g * 0.8f; emis[i * 3 + 2] += a * bulbs[k].b * 0.8f;
                }
        }

        /* ---- sparks */
        for (int k = 0; k < NSPARK; k++) {
            float age = fmodf(t * slives[k] + sph[k], 1.f);
            float px = sx[k] * W + samp[k] * sinf(6.2831853f * (age * swob[k]) + k);
            float py = 0.70f * H - age * srise[k];
            float br = (1 - age) * smooth(0.f, 0.06f, age) * 1.6f;
            for (int dy = -4; dy <= 4; dy++)
                for (int dx = -4; dx <= 4; dx++) {
                    int x = (int)px + dx, y = (int)py + dy;
                    if (x < 0 || y < 0 || x >= W || y >= H) continue;
                    float a = br * expf(-(dx * dx + dy * dy) / (1.6f * S * S));
                    int i = y * W + x;
                    fireC[i * 3] += a; fireC[i * 3 + 1] += a * 0.62f; fireC[i * 3 + 2] += a * 0.22f;
                    emis[i * 3] += a; emis[i * 3 + 1] += a * 0.5f; emis[i * 3 + 2] += a * 0.1f;
                }
        }

        /* ---- bloom (quarter resolution) */
        memset(bloom, 0, (size_t)qw * qh * 3 * sizeof(float));
        for (int y = 0; y < qh * 4; y++)
            for (int x = 0; x < qw * 4; x++) {
                int qi = (y / 4) * qw + x / 4, i = y * W + x;
                for (int c = 0; c < 3; c++) bloom[qi * 3 + c] += emis[i * 3 + c] / 16.f;
            }
        box_blur(bloom, tmp, qw, qh, (int)(10 * S));
        box_blur(bloom, tmp, qw, qh, (int)(10 * S));

        #pragma omp parallel for schedule(static)
        for (int y = 0; y < H; y++) {
            for (int x = 0; x < W; x++) {
                int i = y * W + x;
                float qx = clampf(x / 4.f - 0.5f, 0, qw - 1.001f), qy = clampf(y / 4.f - 0.5f, 0, qh - 1.001f);
                int ix = (int)qx, iy = (int)qy; float ux = qx - ix, uy = qy - iy;
                float v[3];
                for (int c = 0; c < 3; c++) {
                    float a = bloom[(iy * qw + ix) * 3 + c], b = bloom[(iy * qw + ix + 1) * 3 + c];
                    float d = bloom[((iy + 1) * qw + ix) * 3 + c], e = bloom[((iy + 1) * qw + ix + 1) * 3 + c];
                    v[c] = mixf(mixf(a, b, ux), mixf(d, e, ux), uy);
                }
                float vx = (x - 0.5f * W) / W, vy = (y - 0.55f * H) / H;
                float vig = 1.f - 0.85f * (vx * vx + vy * vy);
                for (int c = 0; c < 3; c++) {
                    float lin = (fireC[i * 3 + c] + v[c] * 0.8f) * vig;
                    float tm = 1.f - expf(-lin * 1.35f);            /* soft highlight roll-off */
                    out[i * 3 + c] = (uint8_t)(clampf(powf(tm, 1 / 1.08f), 0, 1) * 255.f + 0.5f);
                }
            }
        }
        fwrite(out, 1, (size_t)W * H * 3, stdout);
        if (only < 0 && f % FPS == 0) fprintf(stderr, "frame %d/%d\n", f, frames);
    }
    return 0;
}
