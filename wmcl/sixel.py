# SPDX-License-Identifier: GPL-3.0-or-later

"""Sixel output: draw the player head as real pixels where the terminal can.

The half-block avatar is 8 columns x 4 rows of "▀", i.e. 16x8 effective pixels inside
a 8x8 source: at an 8x16 cell that is 64x64 real pixels of screen. Sixel gets that
exact area painted with the skin itself instead of one glyph per cell.

Three pieces live here and nowhere else:
1. supported() -- can this terminal take sixel at all (env sniff + WMCL_SIXEL override);
2. cell_size() -- how many pixels one cell is (ioctl pixels, else CSI 16 t);
3. encode()    -- RGB grid -> one DCS sixel string, palette + band RLE.

Nothing here touches the screen buffer; the caller owns positioning and repaint.
"""
from __future__ import annotations

import fcntl
import os
import re
import select
import struct
import termios
import time

# 认 sixel 的终端：foot / WezTerm / mlterm / contour / ghostty / yaft。
# kitty 走自己的图形协议、alacritty 与 konsole 根本不做，列黑名单省得猜。
_SIXEL_TERMS = ("foot", "wezterm", "mlterm", "contour", "ghostty", "yaft")
_NO_SIXEL_TERMS = ("kitty", "alacritty", "konsole", "linux", "screen", "tmux")

DCS_ENTER = "\x1bP0;0;0q"        # P1=0 (no params), P2=0 (pixels are pixels), P3=0 (no grid)
ST = "\x1b\\"                    # string terminator


def supported() -> bool:
    """Whether sixel should be attempted, honouring WMCL_SIXEL=0/1 as a hard override."""
    flag = (os.environ.get("WMCL_SIXEL") or "").strip().lower()
    if flag in ("1", "yes", "on", "true"):
        return True
    if flag in ("0", "no", "off", "false"):
        return False
    term = (os.environ.get("TERM") or "").lower()
    prog = (os.environ.get("TERM_PROGRAM") or "").lower()
    if any(t in term for t in _NO_SIXEL_TERMS):
        return False
    if any(t in term for t in _SIXEL_TERMS):
        return True
    return "wezterm" in prog


def cell_size(fd: int, cols: int, rows: int, timeout: float = 0.2) -> tuple[int, int] | None:
    """Cell size in pixels, or None when the terminal will not say.

    WMCL_CELL=WxH wins (headless tests and terminals with an unusual font).
    Then TIOCGWINSZ, which a few terminals fill and foot leaves zero.
    Then CSI 16 t, XTWINOPS "report cell size": answer is CSI 6 ; height ; width t.
    """
    forced = (os.environ.get("WMCL_CELL") or "").strip().lower()
    m = re.fullmatch(r"(\d{1,3})[x*](\d{1,3})", forced)
    if m:
        w, h = int(m.group(1)), int(m.group(2))
        if 2 <= w <= 64 and 4 <= h <= 128:
            return w, h

    try:
        packed = fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8)
        _r, _c, xpix, ypix = struct.unpack("HHHH", packed)
        if xpix and ypix and cols > 0 and rows > 0:
            w, h = xpix // cols, ypix // rows
            if 2 <= w <= 64 and 4 <= h <= 128:
                return w, h
    except (OSError, struct.error):
        pass

    try:
        os.write(fd, b"\x1b[16t")
    except OSError:
        return None
    buf = b""
    end = time.time() + timeout
    while True:
        left = end - time.time()
        if left <= 0:
            return None
        ready, _, _ = select.select([fd], [], [], left)
        if not ready:
            return None
        try:
            buf += os.read(fd, 64)
        except OSError:
            return None
        hit = re.search(rb"\x1b\[6;(\d+);(\d+)t", buf)
        if hit:
            h, w = int(hit.group(1)), int(hit.group(2))
            if 2 <= w <= 64 and 4 <= h <= 128:
                return w, h
            return None


def scale(pixels: list[list[tuple[int, int, int]]],
          width: int, height: int) -> list[list[tuple[int, int, int]]]:
    """Nearest-neighbour blow-up of the 8x8 face to width x height: skin pixels are flat colour, so no interpolation."""
    if not pixels or not pixels[0]:
        return []
    sh, sw = len(pixels), len(pixels[0])
    out: list[list[tuple[int, int, int]]] = []
    for y in range(height):
        sy = min(sh - 1, y * sh // height)
        src = pixels[sy]
        out.append([src[min(sw - 1, x * sw // width)] for x in range(width)])
    return out


def _rle(chars: list[str]) -> str:
    """Sixel repeats with !<count><char>; a run shorter than four is cheaper written out."""
    out: list[str] = []
    i, n = 0, len(chars)
    while i < n:
        ch = chars[i]
        j = i + 1
        while j < n and chars[j] == ch:
            j += 1
        run = j - i
        out.append(f"!{run}{ch}" if run >= 4 else ch * run)
        i = j
    return "".join(out)


def encode(grid: list[list[tuple[int, int, int]]]) -> str:
    """RGB grid -> a complete sixel DCS string.

    One palette entry per distinct colour (a face has far fewer than 256), then one
    band of six pixel rows at a time: for every colour present, a run of sixel chars
    whose bits mark the rows of this band. "$" returns to the left edge for the next
    colour of the same band, "-" drops six rows for the next band.
    """
    if not grid or not grid[0]:
        return ""
    height, width = len(grid), len(grid[0])
    palette: dict[tuple[int, int, int], int] = {}
    order: list[tuple[int, int, int]] = []
    idx: list[list[int]] = []
    for line in grid:
        row: list[int] = []
        for px in line:
            i = palette.get(px)
            if i is None:
                i = palette[px] = len(order)
                order.append(px)
            row.append(i)
        idx.append(row)
    if len(order) > 256:                       # 理论上到不了；真到这一步就退化成按序号取模
        order = order[:256]
        idx = [[min(v, 255) for v in row] for row in idx]

    out: list[str] = [DCS_ENTER, f'"1;1;{width};{height}']
    for i, (r, g, b) in enumerate(order):
        # 调色板用 0-100 的百分比，不是 0-255
        out.append(f"#{i};2;{r * 100 // 255};{g * 100 // 255};{b * 100 // 255}")
    bands = (height + 5) // 6
    for band in range(bands):
        y0 = band * 6
        rows_here = range(y0, min(y0 + 6, height))
        used = sorted({idx[y][x] for y in rows_here for x in range(width)})
        for k, ci in enumerate(used):
            out.append(f"#{ci}")
            line: list[str] = []
            for x in range(width):
                bits = 0
                for dy, y in enumerate(rows_here):
                    if idx[y][x] == ci:
                        bits |= 1 << dy
                line.append(chr(63 + bits))
            out.append(_rle(line))
            if k != len(used) - 1:
                out.append("$")
        if band != bands - 1:
            out.append("-")
    out.append(ST)
    return "".join(out)
