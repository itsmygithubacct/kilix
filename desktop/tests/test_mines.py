"""Minesweeper: flood reveal count, flag cycle, lose/reset, first-click safety."""
from unittest.mock import patch

import harness as H
from apps import mines

CELL, FR = mines.CELL, mines.FR


def _cell_xy(w, r, c):
    gx, gy = w.client_origin()
    return (gx + w.field.x + FR + c * CELL + 8,
            gy + w.field.y + FR + r * CELL + 8)


d = H.make_desk()
w = mines.Mines(d)
d.wm.add(w)
assert (w.rows, w.cols, w.n_mines) == (9, 9, 10)

# ── seeded board: one mine at (0,0); a synthetic click floods all 80 safe cells
w.mines = {(0, 0)}
w._compute_counts()
w.placed = True
H.click(d, *_cell_xy(w, 8, 8))
assert w.revealed == 80, w.revealed
assert w.won and not w.dead
assert not w.shown[0][0]                       # the mine stays hidden
assert w.face_key() == "cool"

# ── flag cycle: hidden -> flag -> question -> hidden; reveal blocked while flagged
w.new_game()
w.mines = {(4, 4)}
w._compute_counts()
w.placed = True
assert w.mark[2][2] == 0
w.cycle_mark(2, 2)
assert w.mark[2][2] == 1
w.reveal(2, 2)                                 # a flagged cell cannot be opened
assert not w.shown[2][2] and w.revealed == 0
w.cycle_mark(2, 2)
assert w.mark[2][2] == 2                        # question
w.cycle_mark(2, 2)
assert w.mark[2][2] == 0

# ── losing on a mine sets dead + dead face; New resets everything
w.reveal(4, 4)
assert w.dead and not w.won
assert w.exploded == (4, 4)
assert w.face_key() == "dead"

H.click(d, w.client_origin()[0] + w.face.x + 13,
        w.client_origin()[1] + w.face.y + 13)   # the smiley resets the game
assert not w.dead and not w.won
assert w.revealed == 0 and not w.placed
assert w.face_key() == "smile"

# ── first click is never a mine, even across many fresh boards
for _ in range(30):
    w.new_game()
    w.reveal(3, 3)
    assert (3, 3) not in w.mines
    assert w.shown[3][3]

# ── difficulty switch resizes the field and starts a fresh game
w._set_diff("Expert")
assert (w.rows, w.cols, w.n_mines) == (16, 30, 99)
assert w.field.w == 30 * CELL + 2 * FR
assert w.revealed == 0 and not w.placed

# ── chording: middle-click a satisfied number reveals its safe neighbors
w.new_game()
w.mines = {(0, 0)}
w._compute_counts()
w.placed = True
w.reveal(1, 1)                                 # opens (1,1)=count 1 (only mine adj)
assert w.shown[1][1] and w.counts[1][1] == 1
w.cycle_mark(0, 0)                             # correctly flag the mine
assert w.mark[0][0] == 1
before = w.revealed
H.click(d, *_cell_xy(w, 1, 1), btn=2)          # middle-button chord
assert w.revealed > before                      # neighbors opened
assert w.shown[0][1] and w.shown[1][0] and w.shown[2][2]
assert not w.shown[0][0]                        # the flagged mine stays hidden
assert not w.dead

# ── chording with a wrong flag count does nothing
w.new_game()
w.mines = {(0, 0)}
w._compute_counts()
w.placed = True
w.reveal(1, 1)
before = w.revealed
w.chord(1, 1)                                   # no flags placed -> no-op
assert w.revealed == before and not w.dead

# ── a chord over a mis-flagged neighbor detonates the real mine
w.new_game()
w.mines = {(0, 0)}
w._compute_counts()
w.placed = True
w.reveal(1, 1)
w.cycle_mark(0, 1)                              # flag a SAFE square (wrong)
w.chord(1, 1)                                   # count satisfied -> opens (0,0)
assert w.dead and w.exploded == (0, 0)

# ── simultaneous left+right chord path also reveals the neighbors
w.new_game()
w.mines = {(0, 0)}
w._compute_counts()
w.placed = True
w.reveal(1, 1)
w.cycle_mark(0, 0)
cx, cy = _cell_xy(w, 1, 1)
before = w.revealed
H.press(d, cx, cy, btn=1)
H.press(d, cx, cy, btn=3)
H.release(d, cx, cy, btn=3)
H.release(d, cx, cy, btn=1)
assert w.revealed > before and not w.dead
assert w.face_key() != "oh"                     # preview cleared on release

# ── an L+R chord whose non-owner release is lost still clears both flags,
#    so the next single left press is a reveal, not a silent chord
w.new_game()
w.mines = {(0, 0)}
w.counts = [[1] * w.cols for _ in range(w.rows)]   # all >0: no flood, no win
w.placed = True
w.reveal(1, 1)
w.cycle_mark(0, 0)
cx, cy = _cell_xy(w, 1, 1)
H.press(d, cx, cy, btn=1)
H.press(d, cx, cy, btn=3)
H.release(d, cx, cy, btn=1)                     # owner release fires the chord
# the button-3 release never reaches the field (pointer left the window)
assert not w.field.left and not w.field.right, "chord left a button flag stuck"
# a fresh single left press is now a single-cell push, not a chord preview
H.press(d, *_cell_xy(w, 3, 3), btn=1)
assert w.field.push == (3, 3) and w.field.chord_cells is None
H.release(d, *_cell_xy(w, 3, 3), btn=1)

# Escape opens the same Game menu as a click. Stop the clock while
# browsing, preserve fractional seconds and prevent a held key toggling it.
def _key(code, modifiers="1:1"):
    term = object.__new__(H.desk_main.DeskTerm)
    ev = d._norm_key(term._parse_csi(f"{code};{modifiers}", "u"))
    if ev is not None:
        d.dispatch_key(ev)


w.new_game()
w.mines = {(0, 0)}
w.placed = True
w._compute_counts()
with patch.object(mines.time, "time", return_value=100.0) as clock:
    H.click(d, *_cell_xy(w, 1, 1))
    assert w.revealed == 1 and w.running
    for code in ("99", "67", "1089::99"):
        for mods in ("5:1", "5:2", "5:3"):
            _key(code, mods)
    assert d.wm.active is w and not d.menus.active
    clock.return_value = 102.75
    H.press(d, *_cell_xy(w, 4, 4))
    assert w.field.push is not None
    _key(27)
    assert d.menus.bar is w.menubar and w.menubar.menu_open == 0
    H.release(d, *_cell_xy(w, 4, 4))
    assert w.field.push is None and w.revealed == 1
    for mods in ("1:2", "1:2", "1:3"):
        _key(27, mods)
    _key(99, "5:1")
    m = d.menus.stack[-1]
    assert m.hot == 0 and m.items[0].label == "Resume"
    clock.return_value = 140.75
    w._tick(clock.return_value)
    assert w.elapsed == 2
    H.key(d, "Enter")
    assert not d.menus.active and w.revealed == 1
    # Esc may interrupt a click on the reset button. Releasing it
    # or holding Enter to resume must not start a new board.
    gx, gy = w.client_origin()
    button = gx + w.face.x + 5, gy + w.face.y + 5
    H.press(d, *button)
    assert w.face.down
    _key(27)
    H.release(d, *button)
    assert not w.face.down
    _key(13)
    _key(13, "1:2")
    assert w.revealed == 1 and not d.menus.active
    clock.return_value = 141.0
    w._tick(clock.return_value)
    assert w.elapsed == 3
    _key(27)
    _key(27)
    _key(27, "1:2")
    assert not d.menus.active and w.running
    gx, gy = w.client_origin()
    H.click(d, gx + 10, gy + 8)
    assert d.menus.bar is w.menubar and w.menubar.menu_open == 0
    clock.return_value += 5
    w._tick(clock.return_value)
    assert w.elapsed == 3
    H.key(d, "Escape")
    clock.return_value += 1
    w._tick(clock.return_value)
    assert w.elapsed == 4 and not d.menus.active
    _key(27)
    H.key(d, "ArrowDown")
    H.key(d, "Enter")
    assert not w.running and not w.revealed and w.elapsed == 0

# ── the timer tick hook is registered and unhooks on close
assert w._tick in d.tick_hooks
H.key(d, "Escape")
H.key(d, "End")
H.key(d, "Enter")
assert w not in d.wm.windows and not d.menus.active
assert w._tick not in d.tick_hooks

# Closing the window externally must dismiss its own menu and timer.
w = mines.Mines(d)
d.wm.add(w)
H.key(d, "Escape")
assert d.menus.bar is w.menubar
w.close()
assert w._tick not in d.tick_hooks and not d.menus.active

print("ok")
