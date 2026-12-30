/*
 * matrix.c - the digital rain of The Matrix, as a terminal screensaver.
 *
 * Each column is a drop: a bright head that falls and leaves a trail of green
 * characters that fades to black.
 *
 * The characters are text in full brightness, white where a head is or comes
 * next and green behind it. The light is a picture over the text, black and
 * more or less transparent, with one pixel for each cell. So a frame is that
 * small picture, and the text changes only on every fourth one.
 * Without pictures each character is written again whenever it fades a step.
 *
 * Build: cc -O2 -pthread -I$FB/include -o matrix matrix.c $FB/src/kitty_framebuffer.c -lz
 *        with FB=third_party/kitty-framebuffer
 * Run:   ./matrix            any key ends it; the size may change at any time
 */
#define _DEFAULT_SOURCE
#include "saver.h"

#define LEVELS 16               /* of brightness, for a trail */
#define BEAT   4                /* frames from one change of the text to the next */
#define GREEN  240              /* of a trail at its brightest */
/* Pixels sent for one of the picture, so that its edges look sharp. */
#define SHARP_X   4
#define SHARP_Y   2

/* half-width katakana, digits and a few signs: each one cell wide */
static const char *const GLYPHS[] = {
    "ｱ","ｲ","ｳ","ｴ","ｵ","ｶ","ｷ","ｸ","ｹ","ｺ","ｻ","ｼ","ｽ","ｾ","ｿ",
    "ﾀ","ﾁ","ﾂ","ﾃ","ﾄ","ﾅ","ﾆ","ﾇ","ﾈ","ﾉ","ﾊ","ﾋ","ﾌ","ﾍ","ﾎ",
    "ﾏ","ﾐ","ﾑ","ﾒ","ﾓ","ﾔ","ﾕ","ﾖ","ﾗ","ﾘ","ﾙ","ﾚ","ﾛ","ﾜ","ﾝ","ｦ",
    "0","1","2","3","4","5","6","7","8","9",
    "=","+","*",":","|","<",">",
};
#define NGLYPHS (sizeof GLYPHS / sizeof *GLYPHS)

/* A cell, as it is and as it was last sent. */
struct cell { short light; unsigned char glyph, white; signed char sent; unsigned char sent_glyph; };
/* A drop: its head at the last beat, and how far it falls in one. */
struct drop { int head, step, fade; };

enum { DARK = -1, HEAD = LEVELS };      /* besides the levels: what was sent */

static struct cell *cells;
static struct drop *drops;
static uint32_t *shade;
static char *out;

static int below(int n) { return (int)(rnd() % (uint32_t)n); }

static void start_drop(struct drop *d) {
    d->head = -below(rows + 4);
    d->step = 2 + below(3);                     /* 12, 18 or 24 rows a second */
    d->fade = 320 / (5 + below(18)) + 1;        /* gone after 4 to 18 frames */
}

static void resize(void) {
    size_t n = (size_t)rows * (size_t)columns;
    free(cells); free(drops); free(shade); free(out);
    cells = calloc(n, sizeof *cells); drops = malloc((size_t)columns * sizeof *drops);
    shade = malloc(n * sizeof *shade); out = malloc(n * 48 + 64);       /* no cell needs more */
    if (!cells || !drops || !shade || !out) { stop = 1; return; }
    for (size_t i = 0; i < n; i++) cells[i].sent = DARK;
    for (int c = 0; c < columns; c++) start_drop(&drops[c]);
}

/* Once a beat: every drop goes on, and the cells it will reach get their
 * characters while they are still dark. */
static void beat(void) {
    for (int c = 0; c < columns; c++) {
        struct drop *d = &drops[c];
        for (int r = d->head - d->step + 1; r <= d->head; r++)
            if (r >= 0 && r < rows) cells[r * columns + c].white = 0;
        d->head += d->step;
        if (d->head - d->step > rows + 2) start_drop(d);
        for (int r = d->head - d->step + 1; r <= d->head; r++)
            if (r >= 0 && r < rows) {
                cells[r * columns + c].glyph = (unsigned char)below(NGLYPHS);
                cells[r * columns + c].white = 1;
            }
    }
    /* some characters in the trails turn into others */
    for (int k = 0; k < columns / 2 + 1; k++) {
        struct cell *a = &cells[below(rows) * columns + below(columns)];
        if (a->light > 0 && !a->white) a->glyph = (unsigned char)below(NGLYPHS);
    }
}

/* Every frame: the light fades, and falls on what the heads have reached. */
static void shine(int part) {
    for (int c = 0; c < columns; c++) {
        const struct drop *d = &drops[c];
        for (int r = 0; r < rows; r++) {
            struct cell *a = &cells[r * columns + c];
            if (a->light > 0) a->light = (short)(a->light > d->fade ? a->light - d->fade : 0);
        }
        int from = d->head - d->step;
        for (int r = from + d->step * part / BEAT + 1; r <= from + d->step * (part + 1) / BEAT; r++)
            if (r >= 0 && r < rows) cells[r * columns + c].light = 255;
    }
}

static int level(const struct cell *a) { return a->light > 0 ? a->light * LEVELS / 256 : DARK; }
static int green(int level) { return 45 + level * (GREEN - 45) / (LEVELS - 1); }

/* Write the cells whose "want" is not what was sent, one colour at a time. */
static char *write_cells(char *p, bool (*wanted)(const struct cell *), signed char what, int r, int g, int b) {
    int at = -1;
    for (int i = 0; i < rows * columns; i++) {
        struct cell *a = &cells[i];
        if (!wanted(a) || (a->sent == what && (what == DARK || a->sent_glyph == a->glyph))) continue;
        if (at < 0) p += sprintf(p, "\x1b[38;2;%d;%d;%d;48;2;0;0;0m", r, g, b);
        if (at != i || i % columns == 0) p += sprintf(p, "\x1b[%d;%dH", i / columns + 1, i % columns + 1);
        for (const char *s = what == DARK ? " " : GLYPHS[a->glyph]; *s; ) *p++ = *s++;
        a->sent = what; a->sent_glyph = a->glyph;
        at = i + 1;
    }
    return p;
}
static bool in_head(const struct cell *a) { return a->white; }
static bool in_trail(const struct cell *a) { return !a->white && a->light > 0; }
static bool in_dark(const struct cell *a) { return !a->white && a->light <= 0; }

static void show_picture(bool with_text) {
    static uint32_t dim[LEVELS + 1];
    char *p = out;
    if (!dim[LEVELS]) {
        for (int i = 0; i < LEVELS; i++) dim[i] = pixel(0, 0, 0, 255 - green(i) * 255 / GREEN);
        dim[LEVELS] = pixel(0, 0, 0, 255);
    }
    if (with_text) {
        p = write_cells(p, in_head, HEAD, 215, 255, 215);
        p = write_cells(p, in_trail, 0, 0, GREEN, 0);
        /* or its edge would show where the picture is stretched */
        p = write_cells(p, in_dark, DARK, 0, 0, 0);
    }
    for (int i = 0; i < rows * columns; i++) {
        int l = level(&cells[i]);
        shade[i] = dim[l < 0 ? LEVELS : l];
    }
    saver_show(shade, columns, rows, out, (size_t)(p - out));
}

static void show_characters(void) {
    char *p = out + sprintf(out, "\x1b[?2026h");
    int at = -1, pen = DARK;
    for (int i = 0; i < rows * columns; i++) {
        struct cell *a = &cells[i];
        int l = level(a), want = l >= 0 && a->white ? HEAD : l;
        if (want == a->sent && (l < 0 || a->glyph == a->sent_glyph)) continue;
        if (at != i || i % columns == 0) p += sprintf(p, "\x1b[%d;%dH", i / columns + 1, i % columns + 1);
        if (want == DARK) *p++ = ' ';
        else {
            if (want == HEAD && pen != HEAD) p += sprintf(p, "\x1b[38;2;215;255;215m");
            else if (want != pen) p += sprintf(p, "\x1b[38;2;0;%d;0m", green(want));
            pen = want;
            for (const char *s = GLYPHS[a->glyph]; *s; ) *p++ = *s++;
        }
        a->sent = (signed char)want; a->sent_glyph = a->glyph;
        at = i + 1;
    }
    p += sprintf(p, "\x1b[?2026l");
    send(out, (size_t)(p - out));
}

int main(int argc, char **argv) {
    saver_options(argc, argv);
    saver_open(1, 1, SHARP_X, SHARP_Y, true);
    for (int part = 0; saver_next(); part = (part + 1) % BEAT) {
        if (saver_resized()) { resize(); part = 0; if (stop) break; }
        if (part == 0) beat();
        shine(part);
        if (pictures) show_picture(part == 0);
        else show_characters();
    }
    saver_close();
    return 0;
}
