/*
 * flames.c - the flames of hell, as a terminal screensaver.
 *
 * Every character cell shows two square pixels, one above the other, so the
 * picture is C x 2R pixels. Heat rises from the bottom row, cools unevenly on
 * the way and is coloured by a short palette. Now and then the fire takes the
 * shape of the Kilix fire kitten, or of its name, and bursts.
 *
 * The terminal gets each frame as one small picture. Without pictures it gets
 * upper half blocks, only for cells that changed, in one write and one
 * synchronized update a frame.
 *
 * Build: cc -O2 -pthread -I$FB/include -o flames flames.c $FB/src/kitty_framebuffer.c -lz
 *        with FB=third_party/kitty-framebuffer
 * Run:   ./flames            any key ends it; the size may change at any time
 */
#define _DEFAULT_SOURCE
#include "saver.h"
#include "flames-kitten.h"      /* KIT_W, KIT_H, KITTEN[] */

#define LEVELS    28            /* steps of the palette */
#define SPARKS    700
/* Pixels sent for one of the picture, so that its edges look sharp. */
#define SHARP_X   4
#define SHARP_Y   4

/* black, dried blood, red, orange, yellow, white: heat 0 to 1 */
static const struct { float at; int r, g, b; } STOPS[] = {
    {0.00f, 3, 0, 2},     {0.12f, 38, 3, 6},     {0.28f, 112, 9, 6},   {0.46f, 196, 36, 6},
    {0.64f, 240, 104, 10}, {0.82f, 255, 192, 42}, {1.00f, 255, 249, 204},
};

static const char *const WORD[] = {     /* the other shape */
    "X...X.XXX.X.....XXX.X...X",
    "X..X...X..X......X..X...X",
    "X.X....X..X......X...X.X.",
    "XX.....X..X......X....X..",
    "X.X....X..X......X...X.X.",
    "X..X...X..X......X..X...X",
    "X...X.XXX.XXXXX.XXX.X...X",
};
#define WORD_W 25
#define WORD_H 7

enum { WAIT, GATHER, FORM, HOLD, BURST };       /* what the shape is doing */
static const int LASTS[] = {0, FPS, FPS * 3 / 4, FPS * 5 / 2, FPS * 3 / 4};

static int W, H;                        /* the picture, in pixels */
/* Heat is counted in whole steps, HOT of them to 1. The sum in burn() has to
 * fit 16 bits, so HOT is as large as it can be. */
#define HOT 4096
static uint16_t *heat, *blend;          /* W x H, and a row with a margin of 2 */
static float *noise;                    /* W x 2H, scrolling upwards */
static uint16_t *chill;                 /* what the noise takes from the heat */
static unsigned char tone[HOT * 5 / 4 / 16 + 1];    /* the colour for a heat / 16 */
static unsigned char *now, *was;        /* colour of each pixel, new and on screen */
static float *shape;                    /* heat of the shape; below 0 is outside */
static char *out;
static struct { float x, y, vx, vy, heat, fade; } spark[SPARKS];
static int state, frames_in, wait_for, bursts, next_spark;
static float mid_x, mid_y;              /* the middle of the shape */
static char ink[LEVELS][20];             /* each colour as an escape, and as a pixel */
static int ink_len[LEVELS];
static uint32_t dye[LEVELS], *picture;

static float chance(void) { return (float)(rnd() >> 8) / 16777216.0f; }
static float between(float a, float b) { return a + (b - a) * chance(); }
static float clamp(float v, float a, float b) { return v < a ? a : v > b ? b : v; }

static void make_palette(void) {
    for (int i = 0; i < LEVELS; i++) {
        float v = (float)i / (LEVELS - 1);
        int s = 0;
        while (v > STOPS[s + 1].at) s++;
        float t = (v - STOPS[s].at) / (STOPS[s + 1].at - STOPS[s].at);
        int r = STOPS[s].r + (int)(t * (float)(STOPS[s + 1].r - STOPS[s].r));
        int g = STOPS[s].g + (int)(t * (float)(STOPS[s + 1].g - STOPS[s].g));
        int b = STOPS[s].b + (int)(t * (float)(STOPS[s + 1].b - STOPS[s].b));
        ink_len[i] = snprintf(ink[i], sizeof ink[i], "8;2;%d;%d;%dm", r, g, b);
        dye[i] = pixel(r, g, b, 255);
    }
    for (int i = 0; i < (int)sizeof tone; i++)
        tone[i] = (unsigned char)(clamp((float)(i * 16 + 8) / HOT, 0, 1) * (LEVELS - 1) + 0.5f);
}

/* Random dots blurred into blobs taller than wide, stretched to 0..1. */
static void make_noise(void) {
    int high = 2 * H, n = W * high, r = H / 30 + 1, tall = 4 * r;
    float *t = malloc((size_t)n * sizeof *t), lo = 1, hi = 0;
    if (!t) { stop = 1; return; }
    for (int i = 0; i < n; i++) noise[i] = chance();
    for (int pass = 0; pass < 2; pass++) {
        for (int y = 0; y < high; y++) for (int x = 0; x < W; x++) {
            float sum = 0;
            for (int d = -r; d <= r; d++) sum += noise[y * W + ((x + d) % W + W) % W];
            t[y * W + x] = sum;
        }
        for (int y = 0; y < high; y++) for (int x = 0; x < W; x++) {
            float sum = 0;
            for (int d = -tall; d <= tall; d++) sum += t[((y + d) % high + high) % high * W + x];
            noise[y * W + x] = sum / (float)((2 * r + 1) * (2 * tall + 1));
        }
    }
    free(t);
    for (int i = 0; i < n; i++) { if (noise[i] < lo) lo = noise[i]; if (noise[i] > hi) hi = noise[i]; }
    for (int i = 0; i < n; i++) noise[i] = (noise[i] - lo) / (hi - lo + 1e-6f);
}

static void resize(void) {
    size_t n = (size_t)rows * 2 * (size_t)columns;
    free(heat); free(blend); free(noise); free(chill); free(now); free(was); free(shape); free(out); free(picture);
    W = columns; H = rows * 2;
    heat = calloc(n, sizeof *heat); noise = malloc(2 * n * sizeof *noise);
    blend = malloc(((size_t)W + 4) * sizeof *blend); chill = malloc(2 * n * sizeof *chill);
    shape = malloc(n * sizeof *shape); now = malloc(n); was = malloc(n);
    out = pictures ? NULL : malloc(n / 2 * 64 + 64);    /* no cell needs more */
    picture = pictures ? malloc(n * sizeof *picture) : NULL;
    if (!heat || !blend || !noise || !chill || !shape || !now || !was || !(pictures ? (void *)picture : out)) { stop = 1; return; }
    memset(was, 255, n);                /* no such colour: draw everything */
    memset(spark, 0, sizeof spark);
    state = WAIT; wait_for = FPS * 5; frames_in = 0;
    make_noise();
    for (size_t i = 0; i < 2 * n; i++) chill[i] = (uint16_t)(8192 * (0.1f + 7 * noise[i] * noise[i]));
}

static void add_spark(float x, float y, float vx, float vy, float hot, float fade) {
    int i = next_spark++ % SPARKS;
    spark[i].x = x; spark[i].y = y; spark[i].vx = vx; spark[i].vy = vy;
    spark[i].heat = hot; spark[i].fade = fade;
}

/* The heat of the kitten between two corners of its drawing: an average, or
 * outside when most of it is. */
static float kitten(float x0, float y0, float x1, float y1) {
    int ax = (int)x0, ay = (int)y0, bx = (int)x1, by = (int)y1, in = 0, all = 0, sum = 0;
    if (bx <= ax) bx = ax + 1;
    if (by <= ay) by = ay + 1;
    for (int y = ay; y < by && y < KIT_H; y++) for (int x = ax; x < bx && x < KIT_W; x++) {
        char c = KITTEN[y][x];
        all++;
        if (c != '.') { in++; sum += c <= '9' ? c - '0' : c - 'a' + 10; }
    }
    return in * 2 < all || !in ? -1.0f : (float)sum / (float)in / 15.0f;
}

/* Put the next shape somewhere above the flames. */
static int place_shape(void) {
    int word = bursts % 4 == 3, w, h;
    for (int i = 0; i < W * H; i++) shape[i] = -1;
    if (word) {
        int k = (int)clamp((float)W * 0.72f / WORD_W, 0, (float)H * 0.42f / WORD_H);
        if (k < 1) return 0;
        w = WORD_W * k; h = WORD_H * k;
    } else {
        h = (int)clamp((float)H * 0.66f, 0, (float)W * 0.8f * KIT_H / KIT_W);
        if (h < 22) return 0;           /* too small to be recognised */
        w = h * KIT_W / KIT_H;
    }
    int left = (int)(((float)(W - w)) * between(0.2f, 0.8f)), top = (int)((float)(H - h) * (word ? 0.3f : 0.28f));
    for (int y = 0; y < h; y++) for (int x = 0; x < w; x++) {
        float v;
        if (word) v = WORD[y * WORD_H / h][x * WORD_W / w] == 'X' ? 0.95f - 0.35f * (float)y / (float)h : -1;
        else v = kitten((float)x * KIT_W / (float)w, (float)y * KIT_H / (float)h,
                        (float)(x + 1) * KIT_W / (float)w, (float)(y + 1) * KIT_H / (float)h);
        shape[(top + y) * W + left + x] = v;
    }
    return 1;
}

/* The shape flies apart: sparks go everywhere. */
static void burst(void) {
    int n = 0;
    mid_x = mid_y = 0;
    for (int i = 0; i < W * H; i++) if (shape[i] >= 0) { mid_x += (float)(i % W); mid_y += (float)(i / W); n++; }
    if (!n) return;
    mid_x /= (float)n; mid_y /= (float)n;
    for (int i = 0; i < W * H; i++) {
        if (shape[i] < 0 || rnd() % (uint32_t)n >= SPARKS * 3 / 4) continue;
        float x = (float)(i % W), y = (float)(i / W), push = between(0.04f, 0.13f);
        add_spark(x, y, (x - mid_x) * push + between(-0.4f, 0.4f),
                  (y - mid_y) * push - between(0.0f, 0.02f) * (float)H, between(0.8f, 1.2f), between(0.010f, 0.030f));
    }
}

static void advance_shape(void) {
    frames_in++;
    if (state == WAIT) {
        if (frames_in < wait_for) return;
        frames_in = 0;
        if (place_shape()) state = GATHER;
        else bursts++;
        return;
    }
    if (frames_in < LASTS[state]) return;
    frames_in = 0;
    if (state != BURST) { if (++state == BURST) burst(); return; }
    bursts++;
    state = WAIT;
    wait_for = (int)(between(12, 26) * FPS);
}

static void burn(int step) {
    static int scroll, wind;
    static signed char drift[256];      /* a step aside, for a random byte */
    scroll = (scroll + 1) % (2 * H);
    if (rnd() % 40 == 0 || !drift[3]) {      /* never 0 once it is filled */
        wind = (int)(rnd() % 3) - 1;
        for (int i = 0; i < 256; i++) drift[i] = (signed char)(i % 3 - 1 - (i / 3 % 4 == 0 ? wind : 0));
    }
    /* The fire swells while a shape gathers. */
    float reach = state == GATHER ? 1.5f : 1.1f;
    uint32_t cool = (uint32_t)(HOT * 8 / (reach * (float)H));
    for (int y = 0; y < H - 1; y++) {
        const uint16_t *below = heat + (y + 1) * W, *under = heat + (y + 2 < H ? y + 2 : y + 1) * W;
        const uint16_t *gap = chill + (y + scroll) % (2 * H) * W;
        uint16_t *to = heat + y * W, *from = blend + 2;
        for (int x = 0; x < W; x++) {
            int l = x ? x - 1 : 0, g = x < W - 1 ? x + 1 : x;
            from[x] = (uint16_t)(((uint32_t)(below[l] + below[g] + 4 * (below[x] + under[x])) * 6554) >> 16);
        }
        from[-2] = from[-1] = from[0]; from[W] = from[W + 1] = from[W - 1];
        uint32_t r = 0;
        for (int x = 0; x < W; x++) {
            r = x % 2 ? r >> 16 : rnd();
            int v = from[x + drift[r >> 8 & 255]] - (int)((gap[x] * cool) >> 16) - (int)(((r & 255) * cool) >> 11);
            to[x] = (uint16_t)(v > 0 ? v : 0);
        }
    }
    const float *gap = noise + scroll * W;
    for (int x = 0; x < W; x++)
        heat[(H - 1) * W + x] = (uint16_t)(HOT * clamp(1.25f - 0.75f * gap[x] + between(-0.1f, 0.1f), 0, 1.2f));
    /* A shape burns too: flames rise from its upper edges. */
    if (state == FORM || state == HOLD)
        for (int i = W; i < W * H; i++)
            if (shape[i] >= 0 && shape[i - W] < 0 && (state == HOLD || i / W > H - H * frames_in / LASTS[FORM]))
                heat[i - W] = (uint16_t)(HOT * between(0.45f, 0.95f));
    if (step == 0 && rnd() % 3 == 0)
        add_spark(between(0, (float)W), (float)H * between(0.55f, 0.95f), between(-0.3f, 0.3f),
                  -between(0.008f, 0.02f) * (float)H, between(0.6f, 1.0f), between(0.008f, 0.02f));
}

static void paint(void) {
    for (int i = 0; i < W * H; i++) now[i] = tone[heat[i] / 16];
    for (int i = 0; i < SPARKS; i++) {
        if (spark[i].heat <= 0) continue;
        spark[i].x += spark[i].vx + between(-0.25f, 0.25f);
        spark[i].y += spark[i].vy;
        spark[i].vx *= 0.96f;
        spark[i].vy = spark[i].vy * 0.96f - 0.0004f * (float)H;
        spark[i].heat -= spark[i].fade;
        if (spark[i].x < 0 || spark[i].y < 0 || spark[i].x >= (float)W || spark[i].y >= (float)H) { spark[i].heat = 0; continue; }
        unsigned char v = (unsigned char)(clamp(spark[i].heat, 0, 1) * (LEVELS - 1));
        unsigned char *at = now + (int)spark[i].y * W + (int)spark[i].x;
        if (v > *at) *at = v;
    }
    if (state == FORM || state == HOLD) {
        /* The shape itself, from its feet up. */
        float up = state == HOLD ? 2 : 1.3f * (float)frames_in / (float)LASTS[FORM];
        for (int y = 0; y < H; y++) for (int x = 0; x < W; x++) {
            float v = shape[y * W + x];
            if (v < 0 || 1 - (float)y / (float)H + 0.3f * noise[y * W + x] > up) continue;
            v += v > 0.25f ? between(-0.05f, 0.05f) : 0;
            now[y * W + x] = (unsigned char)(clamp(v, 0, 1) * (LEVELS - 1) + 0.5f);
        }
    } else if (state == BURST) {
        /* It grows, brighter at first, and breaks up into the fire. */
        float t = (float)frames_in / (float)LASTS[BURST], back = 1 / (1 + 1.1f * t);
        for (int y = 0; y < H; y++) for (int x = 0; x < W; x++) {
            int fx = (int)(mid_x + ((float)x - mid_x) * back + 0.5f), fy = (int)(mid_y + ((float)y - mid_y) * back + 0.5f);
            if (fx < 0 || fy < 0 || fx >= W || fy >= H) continue;
            float v = shape[fy * W + fx];
            if (v < 0 || 0.55f * chance() + 0.55f * noise[fy * W + fx] < t) continue;
            v = v * (1.45f - 0.6f * t) + (v > 0.25f ? 0.1f : 0);
            now[y * W + x] = (unsigned char)(clamp(v, 0, 1) * (LEVELS - 1) + 0.5f);
            if (v * HOT > heat[y * W + x]) heat[y * W + x] = (uint16_t)(HOT * clamp(v * 0.9f, 0, 1.2f));
        }
    }
}

static void show(void) {
    if (pictures) {
        for (int i = 0; i < W * H; i++) picture[i] = dye[now[i]];
        saver_show(picture, W, H, NULL, 0);
        return;
    }
    char *p = out;
    int row = -1, col = -1, fg = -1, bg = -1;
    p += sprintf(p, "\x1b[?2026h");
    for (int y = 0; y < H; y += 2) for (int x = 0; x < W; x++) {
        unsigned char *a = now + y * W + x, *b = a + W;
        size_t i = (size_t)(a - now);
        if (*a == was[i] && *b == was[i + (size_t)W]) continue;
        was[i] = *a; was[i + (size_t)W] = *b;
        if (row != y || col != x) p += sprintf(p, "\x1b[%d;%dH", y / 2 + 1, x + 1);
        row = y; col = x + 1;
        if (bg != *b) { bg = *b; memcpy(p, "\x1b[4", 3); memcpy(p + 3, ink[bg], (size_t)ink_len[bg]); p += 3 + ink_len[bg]; }
        if (*a == *b) { *p++ = ' '; continue; }
        if (fg != *a) { fg = *a; memcpy(p, "\x1b[3", 3); memcpy(p + 3, ink[fg], (size_t)ink_len[fg]); p += 3 + ink_len[fg]; }
        memcpy(p, "\xe2\x96\x80", 3); p += 3;           /* upper half block */
    }
    p += sprintf(p, "\x1b[?2026l");
    send(out, (size_t)(p - out));
}

int main(int argc, char **argv) {
    saver_options(argc, argv);
    make_palette();
    saver_open(1, 2, SHARP_X, SHARP_Y, false);
    while (saver_next()) {
        if (saver_resized()) { resize(); if (stop) break; }
        advance_shape();
        int steps = (H + 19) / 38;                      /* up the screen in about 1.6 s */
        for (int step = 0; step < (steps ? steps : 1); step++) burn(step);
        paint();
        show();
    }
    saver_close();
    return 0;
}
