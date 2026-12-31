# SPDX-License-Identifier: GPL-3.0-or-later

"""Minimal terminal drawing: ANSI escapes hand-built, no capability library.

- No curses / terminfo; works on Unix terminals (foot, kitty, alacritty, xterm)
- Built-in screen buffer; flush diffs by row and rewrites only changed spans
- Wide characters (CJK / emoji) count as two columns: one cell holds the glyph,
  the next is marked as occupied
- Raw-mode key reading with arrow / page / Home / End parsing and UTF-8 input

In the spirit of btop / EzTerm treating the terminal as a canvas: the library
provides positioning, color and clearing; layout and widgets belong to callers.
"""
from __future__ import annotations

import codecs
import os
import select
import sys
import termios
import tty
import unicodedata
from functools import lru_cache

# ---------------------------------------------------------------- 样式位
# 低 4 位是属性，8-15 位前景色索引，16-23 位背景色索引
BOLD = 1 << 0
DIM = 1 << 1
REVERSE = 1 << 2
UNDERLINE = 1 << 3


def fg(n: int) -> int:
    return (n & 0xFF) << 8


def bg(n: int) -> int:
    return (n & 0xFF) << 16


_ATTR_CODES = ((BOLD, 1), (DIM, 2), (REVERSE, 7), (UNDERLINE, 4))


def color_depth() -> str:
    """true / 256 / 16. Affects palette lookups only, never layout."""
    if os.environ.get("COLORTERM", "").lower() in ("truecolor", "24bit"):
        return "true"
    if "256" in os.environ.get("TERM", ""):
        return "256"
    return "16"


"""True-color style table. The top 8 bits of a style hold the table index, the low 4 stay attribute bits.

Each avatar cell needs a (foreground, background) RGB pair, so 24-bit color is used
directly and degrades to a 256-color cube approximation when the terminal cannot do
24-bit. The table is deduplicated by content, so escape strings are never rebuilt.
"""
_RGB_CODE: list[str] = []
_RGB_INDEX: dict[tuple, int] = {}


def _q256(rgb: tuple[int, int, int]) -> int:
    r, g, b = (max(0, min(255, c)) for c in rgb)
    if max(r, g, b) - min(r, g, b) < 12:          # 灰度走灰阶段
        avg = (r + g + b) // 3
        if avg < 8:
            return 16
        if avg > 238:
            return 231
        return 232 + (avg - 8) // 10
    return 16 + 36 * (r * 5 // 255) + 6 * (g * 5 // 255) + b * 5 // 255


def rgb(fg_rgb: tuple[int, int, int] | None = None,
        bg_rgb: tuple[int, int, int] | None = None,
        extra: int = 0) -> int:
    """Pack (foreground, background) into one style integer."""
    attr = extra & 0x0F
    key = (fg_rgb, bg_rgb, attr)
    idx = _RGB_INDEX.get(key)
    if idx is None:
        parts = [str(code) for bit, code in _ATTR_CODES if attr & bit]
        for base, color in ((38, fg_rgb), (48, bg_rgb)):
            if not color:
                continue
            if color_depth() == "true":
                parts.append(f"{base};2;{color[0]};{color[1]};{color[2]}")
            else:
                parts.append(f"{base};5;{_q256(color)}")
        _RGB_CODE.append("\x1b[" + (";".join(parts) or "0") + "m")
        idx = len(_RGB_CODE)
        _RGB_INDEX[key] = idx
    return (idx << 24) | attr


def add_attr(style: int, bits: int) -> int:
    """Same color with extra attribute bits.

    A true-color style IS its escape string, looked up by (fg, bg, attr): flipping the
    underline bit on a themed color has to go back through the table, or the returned
    style still points at the entry built without it.
    """
    idx = style >> 24
    if not idx:
        return style | bits
    for key, i in _RGB_INDEX.items():
        if i == idx:
            f, b, attr = key
            return rgb(f, b, extra=attr | bits)
    return style | bits


def sgr(style: int) -> str:
    if not style:
        return "\x1b[0m"
    idx = style >> 24
    if idx:
        return _RGB_CODE[idx - 1]
    parts = [str(code) for bit, code in _ATTR_CODES if style & bit]
    f = (style >> 8) & 0xFF
    b = (style >> 16) & 0xFF
    if f:
        parts.append(str(30 + f) if f < 8 else (str(90 + f - 8) if f < 16 else f"38;5;{f}"))
    if b:
        parts.append(str(40 + b) if b < 8 else (str(100 + b - 8) if b < 16 else f"48;5;{b}"))
    return "\x1b[" + ";".join(parts) + "m"


# ---------------------------------------------------------------- 调色板
_PAL_16 = {
    "title": 6,    # 青
    "ok": 2,       # 绿
    "warn": 3,     # 黄
    "err": 1,      # 红
    "accent": 6,
    "muted": 8,    # 亮黑/灰
    "label": 7,    # 白
}
_PAL_256 = {
    "title": 45,
    "ok": 41,
    "warn": 220,
    "err": 203,
    "accent": 81,
    "muted": 244,
    "label": 252,
}


def palette(name: str) -> int:
    table = _PAL_16 if color_depth() == "16" else _PAL_256
    return fg(table.get(name, 7))


# 内置主题的 RGB（等于 256 色表里 title=45 / ok=41 / warn=220 / err=203 /
# accent=81 / muted=244 / label=252 那组颜色），换成真彩色后颜色不变，
# 但有了 set_palette() 之后就能整组换掉（noctalia 主题接进来）。
DEFAULT_ROLES = {
    "title": (0, 215, 215),
    "accent": (95, 215, 255),
    "ok": (0, 215, 95),
    "warn": (255, 215, 0),
    "err": (255, 95, 95),
    "muted": (128, 128, 128),
    "label": (215, 215, 215),
    "sel_fg": (215, 215, 215),      # 选中行前景（反白高亮）
    "sel_bg": (90, 90, 90),         # 选中行背景（反白高亮）
}
_ROLES = dict(DEFAULT_ROLES)

# 界面里用到的样式常量；set_palette() 会重新绑定它们。
TITLE = 0
OK = 0
WARN = 0
ERR = 0
MUTED = 0
LABEL = 0
SELECT = 0        # 列表选中行：btop 式灰底 + 亮字，不用 REVERSE 翻转


def set_palette(roles: dict | None = None) -> dict:
    """Swap to another palette. Roles missing from `roles` keep built-ins; None restores the built-in theme.

    256-color / truecolor go through rgb() with RGB, rgb() degrades on its own below
    truecolor; only 16-color terminals fall back to indexed colors (indexed colors cannot
    express arbitrary colors).
    """
    global _ROLES, TITLE, OK, WARN, ERR, MUTED, LABEL, SELECT
    _ROLES = dict(DEFAULT_ROLES)
    for k, v in (roles or {}).items():
        if v:
            _ROLES[k] = tuple(v)[:3]
    if color_depth() == "16":
        TITLE, OK, WARN, ERR = (palette("title") | BOLD, palette("ok"),
                                palette("warn"), palette("err") | BOLD)
        MUTED, LABEL = palette("muted"), palette("label") | BOLD
        SELECT = fg(7) | bg(8) | BOLD
    else:
        TITLE = rgb(_ROLES["title"], extra=BOLD)
        OK = rgb(_ROLES["ok"])
        WARN = rgb(_ROLES["warn"])
        ERR = rgb(_ROLES["err"], extra=BOLD)
        MUTED = rgb(_ROLES["muted"])
        LABEL = rgb(_ROLES["label"], extra=BOLD)
        SELECT = rgb(_ROLES["sel_fg"], _ROLES["sel_bg"], extra=BOLD)
    return dict(_ROLES)


def current_palette() -> dict:
    return dict(_ROLES)


set_palette()


# ---------------------------------------------------------------- 宽度
@lru_cache(maxsize=4096)                     # 整屏重绘每字符都要问一次，表也不大，缓存了就省下来
@lru_cache(maxsize=4096)
def char_width(ch: str) -> int:
    """Display width of one character: 2 for CJK / full-width / most emoji, else 1.

    Cached: flush() asks once per glyph per frame, and east_asian_width() is a
    dict lookup into a 16k-entry table we do not need to redo.
    """
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def dwidth(s: str) -> int:
    return sum(char_width(ch) for ch in s)


def clip(s: str, width: int) -> str:
    """Truncate to display width, no padding."""
    out, w = [], 0
    for ch in s:
        cw = char_width(ch)
        if w + cw > width:
            break
        out.append(ch)
        w += cw
    return "".join(out)


def tail_fit(s: str, width: int) -> str:
    """The tail of a string: on overflow drop the head and prefix one ... so the cursor stays visible.

    A single-line input cannot use fit() -- that truncates the head, so typing a long
    name runs the cursor to the right edge while the screen still shows the first
    characters, looking like the cursor and the text have parted ways.
    """
    if width <= 0:
        return ""
    if dwidth(s) <= width:
        return s
    out, w = [], 0
    for ch in reversed(s):
        cw = char_width(ch)
        if w + cw > width - 1:
            break
        out.append(ch)
        w += cw
    return "…" + "".join(reversed(out))


def crop_around(s: str, cur: int, width: int) -> tuple[str, int]:
    """Crop a string into width columns around the insert point at character index cur.

    Returns (visible string, display column of the insert point). The insert point always
    lands in [0, width-1]: inserting mid-string never pushes the cursor out of the box, and
    never leaves one glyph inside while the cursor sits outside.
    """
    if width <= 0:
        return "", 0
    cur = max(0, min(cur, len(s)))
    start = 0
    w_pre = dwidth(s[:cur])
    if w_pre > width - 1:                       # 光标离左边界太远，先把开头吃掉
        start, w_pre = cur, 0
        while start > 0 and w_pre + char_width(s[start - 1]) <= width - 2:
            start -= 1
            w_pre += char_width(s[start])
    ell = "…" if start > 0 else ""
    return ell + clip(s[start:], width - dwidth(ell)), dwidth(ell) + w_pre


def fit(s: str, width: int) -> str:
    """Truncate to display width and pad with spaces."""
    out, w = [], 0
    for ch in s:
        cw = char_width(ch)
        if w + cw > width:
            break
        out.append(ch)
        w += cw
    return "".join(out) + " " * max(0, width - w)


def wrap(s: str, width: int) -> list[str]:
    """Wrap by display width, for long paths in details."""
    if width <= 0:
        return [s]
    lines, cur, w = [], [], 0
    for ch in s:
        cw = char_width(ch)
        if w + cw > width:
            lines.append("".join(cur))
            cur, w = [], 0
        cur.append(ch)
        w += cw
    if cur:
        lines.append("".join(cur))
    return lines or [""]


# ---------------------------------------------------------------- 键盘
UP, DOWN, LEFT, RIGHT = "up", "down", "left", "right"
HOME, END, PGUP, PGDN = "home", "end", "pgup", "pgdn"
ENTER, ESC, BACKSPACE, DELETE = "enter", "esc", "backspace", "delete"
CTRL_C, CTRL_D = "ctrl-c", "ctrl-d"
CTRL_L, CTRL_R = "ctrl-l", "ctrl-r"
RESIZE = "resize"
SPACE = " "

_SEQ = {
    "\x1b[A": UP, "\x1b[B": DOWN, "\x1b[C": RIGHT, "\x1b[D": LEFT,
    "\x1bOA": UP, "\x1bOB": DOWN, "\x1bOC": RIGHT, "\x1bOD": LEFT,
    "\x1b[H": HOME, "\x1b[F": END, "\x1bOH": HOME, "\x1bOF": END,
    "\x1b[1~": HOME, "\x1b[4~": END, "\x1b[7~": HOME, "\x1b[8~": END,
    "\x1b[5~": PGUP, "\x1b[6~": PGDN,
    "\x1b[3~": DELETE, "\x1b[2~": "insert",
}


def write(s: str) -> None:
    sys.stdout.write(s)


def flush() -> None:
    sys.stdout.flush()


# ---------------------------------------------------------------- 终端
class Term:
    """Raw mode + alternate screen + key reading."""

    def __init__(self) -> None:
        self.fd = sys.stdin.fileno()
        self._orig = None
        self._alt = False
        self._pending: list[str] = []
        self._dec = codecs.getincrementaldecoder("utf-8")("replace")

    # ---- 模式
    def enter(self) -> None:
        self._orig = termios.tcgetattr(self.fd)
        tty.setraw(self.fd)
        write("\x1b[?1049h\x1b[2J\x1b[H\x1b[?25l")
        self._alt = True
        flush()

    def leave(self, clear: bool = False) -> None:
        """Leave the TUI. clear=True wipes the main screen too (game logs should not sit above the prompt).

        Only 2J, never 3J: the visible area is cleared while scrolling back still finds
        the child process original log.
        """
        write("\x1b[?25h")
        if self._alt:
            write("\x1b[?1049l")
            self._alt = False
        if clear:
            write("\x1b[2J\x1b[H")
        flush()
        if self._orig is not None:
            termios.tcsetattr(self.fd, termios.TCSADRAIN, self._orig)
            self._orig = None

    def suspend(self) -> None:
        """Hand the terminal to a child process (install / launch / doctor)."""
        write("\x1b[?25h")
        if self._alt:
            write("\x1b[?1049l")
            self._alt = False
        flush()
        if self._orig is not None:
            termios.tcsetattr(self.fd, termios.TCSADRAIN, self._orig)
            self._orig = None

    def resume(self) -> None:
        self._orig = termios.tcgetattr(self.fd)
        tty.setraw(self.fd)
        write("\x1b[?1049h\x1b[2J\x1b[H\x1b[?25l")
        self._alt = True
        flush()

    # ---- 尺寸
    def size(self) -> tuple[int, int]:
        """Return (width, height) in character columns and rows."""
        try:
            size = os.get_terminal_size(self.fd)
        except OSError:
            return 80, 24
        return max(20, size.columns), max(8, size.lines)

    # ---- 光标
    def cursor(self, on: bool) -> None:
        write("\x1b[?25h" if on else "\x1b[?25l")
        flush()

    def cursor_shape(self, shape: int) -> None:
        """DECSCUSR: 0=terminal default, 1=block, 5=blinking bar, 6=steady bar. Terminals may ignore it."""
        write(f"\x1b[{shape} q")
        flush()

    def move(self, y: int, x: int) -> None:
        write(f"\x1b[{y + 1};{x + 1}H")
        flush()

    # ---- 读键
    def key(self, timeout: float = 0.4) -> str | None:
        if self._pending:
            return self._pending.pop(0)
        ready, _, _ = select.select([self.fd], [], [], timeout)
        if not ready:
            return None
        try:
            data = os.read(self.fd, 64)
        except OSError:
            return None
        if not data:
            return CTRL_D
        return self._decode(data)

    def _decode(self, data: bytes) -> str:
        text = self._dec.decode(data)
        if not text:
            return "unknown"          # 半个汉字，等下一个字节
        if text == "\x1b":
            # 可能是被拆开的功能键序列，稍等一小会儿补齐
            ready, _, _ = select.select([self.fd], [], [], 0.02)
            if ready:
                text += self._dec.decode(os.read(self.fd, 8))
        if text in ("\r", "\n"):
            return ENTER
        if text in ("\x7f", "\x08"):
            return BACKSPACE
        if text == "\x03":
            return CTRL_C
        if text == "\x04":
            return CTRL_D
        if text == "\x0c":
            return CTRL_L
        if text == "\x12":
            return CTRL_R
        if text == "\t":
            return SPACE
        if text == "\x1b":
            return ESC
        if text.startswith("\x1b"):
            if text in _SEQ:
                return _SEQ[text]
            # 未知 CSI：吞掉，别当普通字符打出来
            return "unknown"
        if len(text) > 1:
            self._pending.extend(text[1:])
            text = text[0]
        return text


# ---------------------------------------------------------------- 屏幕
class Screen:
    """Character buffer with diff flushing. clear() before draw, flush() after."""

    def __init__(self, term: Term) -> None:
        self.term = term
        self.w, self.h = term.size()
        self._buf: list[list[tuple[str, int] | None]] = []
        self._prev: list[list[tuple[str, int] | None]] | None = None
        self.repainted: set[int] = set()      # 上一帧真正重写了哪些行（sixel 靠它决定是否重发）
        self.resize()

    def resize(self) -> None:
        w, h = self.term.size()
        if w == self.w and h == self.h and self._buf and len(self._buf) == h:
            return
        self.w, self.h = w, h
        self._buf = [[(" ", 0)] * w for _ in range(h)]
        self._prev = None

    def clear(self) -> None:
        if not self._buf or len(self._buf) != self.h or len(self._buf[0]) != self.w:
            self.resize()
            self._buf = [[(" ", 0)] * self.w for _ in range(self.h)]
        blank = [(" ", 0)] * self.w
        for y in range(self.h):
            self._buf[y] = list(blank)

    # ---- 绘制原语
    def _blank_glyph(self, row: list, x: int) -> None:
        """Erase the whole glyph that x overlaps.

        Wide characters occupy two cells (the head holds the glyph, the right cell is None).
        Overwriting half of it leaves half a CJK glyph behind, so erase by glyph before
        writing the new content.
        """
        if x < 0 or x >= self.w:
            return
        cell = row[x]
        if cell is None:                          # x 是某个宽字符的右半格
            if x > 0:
                row[x - 1] = (" ", 0)
        elif char_width(cell[0]) == 2 and x + 1 < self.w:
            row[x + 1] = (" ", 0)

    def put(self, x: int, y: int, text: str, style: int = 0) -> None:
        if y < 0 or y >= self.h:
            return
        row = self._buf[y]
        cx = x
        for ch in text:
            cw = char_width(ch)
            if cx >= self.w:
                break
            if cx < 0:
                cx += cw
                continue
            if cw == 2 and cx + 1 >= self.w:       # 右边放不下：整格留空，不写半个字
                self._blank_glyph(row, cx)
                row[cx] = (" ", 0)
                break
            self._blank_glyph(row, cx)
            if cw == 2:
                self._blank_glyph(row, cx + 1)
            row[cx] = (ch, style)
            if cw == 2:
                row[cx + 1] = None
            cx += cw

    def put_line(self, x: int, y: int, text: str, style: int = 0,
                 width: int | None = None) -> int:
        """Write a run of text from x, clipped to width columns; returns the next column.

        Same glyph handling as put(), inlined: one call per log row instead of one per
        character is what makes paging a 4000-line buffer cheap.
        """
        if y < 0 or y >= self.h or not text or x >= self.w:
            return x
        row = self._buf[y]
        limit = self.w if width is None else min(self.w, x + width)
        cx = max(0, x)
        for ch in text:
            cw = 2 if char_width(ch) == 2 else 1
            if cx + cw > limit:
                if cw == 2 and cx < limit:
                    row[cx] = (" ", 0)            # 宽字符放不下：整格留空
                break
            cell = row[cx]
            if cell is None:                      # 覆盖到宽字符的右半格
                if cx > 0:
                    row[cx - 1] = (" ", 0)
            elif char_width(cell[0]) == 2 and cx + 1 < self.w:
                row[cx + 1] = (" ", 0)
            if cw == 2:
                row[cx] = (ch, style)
                row[cx + 1] = None
            else:
                row[cx] = (ch, style)
            cx += cw
        return cx

    def fill(self, x: int, y: int, width: int, ch: str = " ", style: int = 0) -> None:
        for i in range(width):
            self.put(x + i, y, ch, style)

    def fill_rect(self, x: int, y: int, width: int, height: int,
                  ch: str = " ", style: int = 0) -> None:
        for i in range(height):
            self.fill(x, y + i, width, ch, style)

    def hline(self, y: int, ch: str = "─", style: int = 0) -> None:
        self.put(0, y, ch * self.w, style)

    def box(self, x: int, y: int, w: int, h: int, style: int = 0) -> None:
        if w < 2 or h < 2:
            return
        self.put(x, y, "┌" + "─" * (w - 2) + "┐", style)
        for i in range(1, h - 1):
            self.put(x, y + i, "│", style)
            self.put(x + w - 1, y + i, "│", style)
        self.put(x, y + h - 1, "└" + "─" * (w - 2) + "┘", style)

    def _normalize_row(self, row: list) -> None:
        """Fill broken glyphs with spaces: lone right halves and wide glyphs missing their right cell.

        Diff flushing only writes "cells that changed", so broken cells are skipped as
        "nothing to draw" and the old half stays on screen -- that is how lines grow longer
        and messier over time.
        """
        for x in range(self.w):
            cell = row[x]
            if cell is None:
                prev = row[x - 1] if x > 0 else None
                if not (isinstance(prev, tuple) and char_width(prev[0]) == 2):
                    row[x] = (" ", 0)
            elif char_width(cell[0]) == 2:
                if x + 1 >= self.w or row[x + 1] is not None:
                    row[x] = (" ", 0)

    @property
    def dirty(self) -> bool:
        """True when something asked for a full repaint since the last flush."""
        return self._prev is None

    def invalidate(self) -> None:
        """Drop the previous frame; the next flush redraws everything (after a child returns or a resize)."""
        self._prev = None

    def redraw_rows(self, y0: int, y1: int) -> None:
        """Force rows [y0, y1) to be written again next flush.

        Sixel pixels sit underneath the text layer, so anything that has to clear a
        picture (leaving the view that drew it) needs the cells rewritten: a cell with
        the default background only covers the image when it is actually emitted.
        """
        if self._prev is None:
            return
        for y in range(max(0, y0), min(self.h, y1)):
            self._prev[y] = [None] * self.w

    # ---- 刷新
    def flush(self) -> None:
        self.repainted = set()
        if self._prev is None:
            write("\x1b[2J\x1b[H")
            self._prev = [[None] * self.w for _ in range(self.h)]
            self.repainted = set(range(self.h))   # 2J 连像素一起擦了，整屏的图像都得重画
        out: list[str] = []
        last_style: int | None = None
        for y in range(self.h):
            cur, prev = self._buf[y], self._prev[y]
            self._normalize_row(cur)
            if cur == prev:
                continue
            self.repainted.add(y)
            # 整行重画，而不是只补“变了的几格”。
            # 终端里一个汉字占两格，只补半边、或把尾巴留给终端自己擦，
            # 宽字符、全角标点、反色高亮都会在原地留下半个字的残影
            # （真机上“版本 neoforge-26.2.0.96 → 改名后”串成一行乱码就是这个）。
            prev[:] = cur
            if all(c == (" ", 0) for c in cur):
                # 整行都是默认样式的空格：清行比逐格写空格便宜得多
                out.append(f"\x1b[{y + 1};1H\x1b[2K")
                last_style = None
                continue
            x = 0
            while x < self.w:
                cell = cur[x]
                if cell is None:      # 宽字符的第二格，头部那一笔已经占掉了
                    x += 1
                    continue
                ch, style = cell
                if style != last_style:
                    out.append(sgr(style))
                    last_style = style
                # 同风格的连续段一次定位整段写出：ASCII、框线、CJK 全走这条路。
                # 日志页满屏 ASCII 一行从 100 个 CUP 降到 1 个，三栏里成片的汉字同理。
                start = x
                chars: list[str] = []
                add_char = chars.append
                wsum = 0
                while x < self.w:
                    c = cur[x]
                    if c is None:      # 宽字符的第二格：_normalize_row 保证只跟在双宽字后面
                        x += 1
                        continue
                    cch, cst = c
                    if cst != style:
                        break
                    add_char(cch)
                    w = char_width(cch)
                    if w < 1:          # 组合字符这类零宽：按 1 列推进，别原地踏步
                        w = 1
                    wsum += w
                    x += w
                if wsum == x - start:
                    out.append(f"\x1b[{y + 1};{start + 1}H")
                    text = "".join(chars)
                    if style == 0 and x >= self.w and not text.strip():
                        # 行尾一整段默认样式的空格：EL 擦到行尾，别真写几十个空格
                        out.append("\x1b[K")
                    else:
                        out.append(text)
                else:
                    # 表里的宽度和终端实际排版对不上（emoji 变体、ZWJ 序列）：退回逐字
                    # 绝对定位。宁可多写几个 CUP，也不把这一行后面的字累积顶出去
                    # （真机上整行被顶出去就是这么来的）。罕见路径，慢一点无所谓。
                    cx = start
                    for cch in chars:
                        out.append(f"\x1b[{y + 1};{cx + 1}H")
                        out.append(cch)
                        cx += max(1, char_width(cch))
        if out:
            out.append("\x1b[0m")
            write("".join(out))
            flush()
