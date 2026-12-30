# Calculator and screensaver

## Calculator

```bash
kilix calculator
```

The calculator opens over the current terminal session using the same native
overlay theme as the Copy/Paste context window. Every button is clickable;
digits, decimal point, arithmetic operators, percent and `=` also work from the
keyboard, `Enter` calculates, `Backspace` edits, `C` clears, and `Esc` closes
the overlay. The calculator includes memory controls, square root, reciprocal,
sign change, clear-entry and divide-by-zero handling. It adapts when the pane
is resized and reports the minimum usable size instead of drawing a clipped
keypad.

## Screensaver

```bash
kilix screensaver            # matrix digital-rain (the default)
kilix screensaver matrix     # …or by name
kilix screensaver flames     # the flames of hell, with a visit from the fire kitten
```

Terminal screensavers live in `config/screensavers/` as small C programs. Kilix
compiles the one you ask for on first use (cached under
`~/.local/gpu_terminal/kilix/cache/screensavers`) and runs it in the current
pane. Any key ends it. This needs a C compiler and the zlib headers, the same as
the fork build.

They draw through [kitty-framebuffer](https://github.com/itsmygithubacct/kitty-framebuffer),
which hands the terminal one small picture a frame to stretch over the pane.
`flames` is such a picture. In `matrix` the characters are text and the picture
over them is only shade, so a trail fades without being written again. On a
laptop with a Celeron N2930 this keeps the terminal busy for 10% of one core at
full screen, where drawing with characters took 22% for `matrix` and 35% for
`flames`. In tmux and in terminals without pictures both draw with characters.

To add one, put `<name>.c` into that directory and run `kilix screensaver
<name>`. `saver.h` there has the terminal, the keys and the timing.
