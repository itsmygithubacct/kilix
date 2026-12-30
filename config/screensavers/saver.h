/*
 * saver.h - what the screensavers share: the terminal, the keys and the clock.
 *
 * A screensaver draws small pictures, a few pixels to a character cell, and
 * kitty-framebuffer hands them to the terminal, which stretches them over the
 * window. That costs a graphical terminal a small part of what a screen full
 * of changing characters does. Where there are no pictures, as in tmux, the
 * same screensaver draws with characters.
 *
 * One program is one file, so this is included and not linked.
 */
#ifndef SAVER_H
#define SAVER_H

#include <errno.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <termios.h>
#include <time.h>
#include <unistd.h>

#include "kitty_framebuffer.h"

#define FPS       24
#define MAX_CELLS 1000000       /* far past any screen; keeps the sums in range */

static kittyfb_session screen;
static bool pictures;                   /* or else characters */
static int columns, rows;
static volatile sig_atomic_t stop;

static uint32_t seed = 1;
static long frames_left = -1;           /* without end */
static bool characters_only;

static struct termios saved_tty;
static bool have_tty;
static struct timespec next_frame;

static inline uint32_t rnd(void) { seed ^= seed << 13; seed ^= seed >> 17; seed ^= seed << 5; return seed; }

static void on_stop(int s) { (void)s; stop = 1; }

/* Characters: a blocking write of all of it. */
static void send(const char *p, size_t n) {
    while (n > 0) {
        ssize_t did = write(STDOUT_FILENO, p, n);
        if (did > 0) { p += did; n -= (size_t)did; }
        else if (stop || errno != EINTR) { stop = 1; return; }     /* the terminal has gone */
    }
}

/* --seed N, --frames N: the same picture each time, for tests.
 * --characters: as in a terminal without pictures. */
static void saver_options(int argc, char **argv) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    seed = (uint32_t)t.tv_nsec ^ ((uint32_t)getpid() << 16);
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--characters")) characters_only = true;
        else if (i + 1 < argc && !strcmp(argv[i], "--seed")) seed = (uint32_t)strtoul(argv[++i], NULL, 10);
        else if (i + 1 < argc && !strcmp(argv[i], "--frames")) frames_left = strtol(argv[++i], NULL, 10);
        else { fprintf(stderr, "usage: %s [--characters] [--seed N] [--frames N]\n", argv[0]); exit(2); }
    }
    if (!seed) seed = 1;
}

/* Take the terminal. A picture has "across" x "down" pixels to a cell; a pixel
 * is sent as "sharp_x" x "sharp_y" equal ones, so that stretching does not blur it. An overlay
 * lies over the text. */
static void saver_open(int across, int down, int sharp_x, int sharp_y, bool overlay) {
    struct sigaction act = {.sa_handler = on_stop};     /* no SA_RESTART: a write must end */
    sigaction(SIGINT, &act, NULL); sigaction(SIGTERM, &act, NULL); sigaction(SIGHUP, &act, NULL);
    signal(SIGPIPE, SIG_IGN);
    kittyfb_session_init(&screen);
    /* tmux shows no pictures, and takes the question for a window title. */
    if (!characters_only && !getenv("TMUX")) {
        kittyfb_options o;
        kittyfb_options_init(&o);
        o.cell_pixels_x = across; o.cell_pixels_y = down; o.pixel_scale_x = sharp_x; o.pixel_scale_y = sharp_y; o.overlay = overlay;
        /* The terminal may have started just now, on a slow computer. */
        o.probe_timeout_ms = 5000;
        pictures = kittyfb_start(&screen, STDIN_FILENO, STDOUT_FILENO, &o) == 0;
    }
    if (!pictures) {
        static const char start[] = "\x1b[?1049h\x1b[?25l\x1b[?7l";
        if (tcgetattr(STDIN_FILENO, &saved_tty) == 0) {
            struct termios raw = saved_tty;
            have_tty = true;
            raw.c_lflag &= ~(tcflag_t)(ICANON | ECHO);
            raw.c_cc[VMIN] = 0; raw.c_cc[VTIME] = 0;
            tcsetattr(STDIN_FILENO, TCSAFLUSH, &raw);
        }
        send(start, sizeof start - 1);
    }
    clock_gettime(CLOCK_MONOTONIC, &next_frame);
}

static void saver_close(void) {
    if (pictures) { kittyfb_stop(&screen); return; }
    static const char end[] = "\x1b[?2026l\x1b[0m\x1b[?7h\x1b[?25h\x1b[?1049l";
    (void)!write(STDOUT_FILENO, end, sizeof end - 1);
    if (have_tty) tcsetattr(STDIN_FILENO, TCSAFLUSH, &saved_tty);   /* drop unread keys */
}

/* Whether the size has changed, and at first: make everything anew then. */
static bool saver_resized(void) {
    struct winsize ws;
    int r = 24, c = 80;
    if (ioctl(STDOUT_FILENO, TIOCGWINSZ, &ws) == 0 && ws.ws_row && ws.ws_col) { r = ws.ws_row; c = ws.ws_col; }
    if ((long)r * c > MAX_CELLS) { r = 24; c = 80; }
    bool changed = r != rows || c != columns;
    rows = r; columns = c;
    if (pictures) kittyfb_check_resize(&screen, NULL, NULL);
    else if (changed) send("\x1b[0m\x1b[2J", 8);
    return changed;
}

/* Any key ends a screensaver. An answer to a question asked at the start is
 * not a key: a slow connection may bring it late. */
static bool key_pressed(void) {
    char in[256];
    ssize_t n = isatty(STDIN_FILENO) ? read(STDIN_FILENO, in, sizeof in) : 0;
    return n > 0 && !(n > 2 && in[0] == '\x1b' && (in[1] == '_' || (in[1] == '[' && in[2] == '?')));
}

/* Wait for the next frame. False when it is time to end. */
static bool saver_next(void) {
    if (stop || frames_left == 0 || key_pressed()) return false;
    if (frames_left > 0) { frames_left--; return true; }
    next_frame.tv_nsec += 1000000000L / FPS;
    if (next_frame.tv_nsec >= 1000000000L) { next_frame.tv_nsec -= 1000000000L; next_frame.tv_sec++; }
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    /* Behind, on a slow machine or after sleep: go on from here. */
    if (now.tv_sec > next_frame.tv_sec || (now.tv_sec == next_frame.tv_sec && now.tv_nsec > next_frame.tv_nsec)) next_frame = now;
    else clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &next_frame, NULL);
    return !stop;
}

/* Show a picture, together with text that belongs to it. */
static void saver_show(const uint32_t *picture, int w, int h, const char *text, size_t length) {
    if (!kittyfb_present_with_text(&screen, (const uint8_t *)picture, w, h, text, length)) stop = 1;
}

/* One pixel. Memory holds red, green, blue, alpha, whatever the byte order. */
static inline uint32_t pixel(int r, int g, int b, int a) {
    const uint8_t bytes[4] = {(uint8_t)r, (uint8_t)g, (uint8_t)b, (uint8_t)a};
    uint32_t v;
    memcpy(&v, bytes, sizeof v);
    return v;
}

#endif
