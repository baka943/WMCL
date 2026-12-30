# SPDX-License-Identifier: GPL-3.0-or-later

"""WMCL terminal UI: self-drawn ANSI three-column layout (no curses).

Layout (btop style: three titled boxes)
    ╭ user ──────────╮ ╭ instance ──╮ ╭ config ────────╮
    │ ▀▀▀▀▀▀▀▀        │ │ ▸ survival  │ │ version / mem  │
    │ Steve           │ │   test      │ │ JVM args       │

Left column is stacked: avatar on top (8 cols x 4 rows), account info below.
The avatar is half-block glyphs by default and, where the terminal takes sixel
(sixel.py), the same 8x4 cells repainted as real pixels on top of them.
Premium accounts use the player skin face; offline accounts use a fixed
magenta/black checkerboard and never touch the net.
All copy is English and lives in text.py; the UI has no language switch.

Long tasks (install / settings / doctor) hand the terminal to the child and come
straight back when it exits. The game is launched in the background instead: its
log streams into a full-screen view (g), so the UI never leaves the alternate
screen and nothing is written to the shell history.

Keys
    ↑↓ / jk    select instance     ⏎  launch      l  open instance dir (yazi/ranger/lf/mc)
    m  mods list    h  back
    N  new instance (version -> loader -> loader version)
    e  global settings   E  instance config   r  rename   C  copy   D  delete
    a  accounts   L  login   d  doctor   c  crash log   Ctrl-R  refresh   q  quit
"""
from __future__ import annotations

import io
import json
import os
import re
import shlex
import shutil
import subprocess
import termios
import tty
import sys
import threading
import time
from contextlib import redirect_stdout
from dataclasses import dataclass
from pathlib import Path

from . import (__version__, config, crash as crash_mod, instance as instance_cfg,
               logpipe, skin, tailfile, text)
from . import sixel as sixel_mod
from .ansi import (BACKSPACE, CTRL_C, CTRL_D, CTRL_R, DELETE, DOWN, END, ENTER, ERR, ESC, HOME,
                   BOLD, LABEL, LEFT, MUTED, OK, PGDN, PGUP, REVERSE, RIGHT, SELECT, TITLE, UP, WARN,
                   Screen, Term, char_width, clip, crop_around, dwidth, fit,
                   rgb, tail_fit, wrap)
from . import ansi, theme
from .config import Paths

class _LazyModule:
    """按需 import 的模块代理。

    auth（~15 ms）只在登录/账号相关动作里碰，java（~4 ms）只在启动探测 JDK 时碰，
    都不在首帧路径上；但它们在 tui.py 里被引用二十多次，逐个函数搬 import 既啰嗦又
    容易漏。这里让 `auth.xxx` 第一次被访问时才真正导入，访问本身只是一次转发。
    """
    __slots__ = ("_name", "_mod")

    def __init__(self, name: str) -> None:
        self._name, self._mod = name, None

    def _load(self):
        if self._mod is None:
            from importlib import import_module
            self._mod = import_module(self._name, __package__)
        return self._mod

    def __getattr__(self, attr: str):
        return getattr(self._load(), attr)

    def __repr__(self) -> str:
        return f"<lazy module {self._name}>"


auth = _LazyModule(".auth")
java_mod = _LazyModule(".java")

ROOT = Path(__file__).resolve().parent.parent
MIN_W, MIN_H = 56, 14


def _resync_styles() -> None:
    """Theme changed: rebind the style constants this module imported from ansi.

    Styles are integers (escape strings are looked up inside ansi), so switching palettes
    needs no redraw logic -- just rebind the names. Every reference site must re-read
    them, hence globals().
    """
    g = globals()
    for name in ("TITLE", "OK", "WARN", "ERR", "MUTED", "LABEL", "SELECT"):
        g[name] = getattr(ansi, name)

# 底栏快捷键：一段一个（键, 说明），键名用标题色高亮、说明灰字，跟 btop 一样。
# 顺序就是优先级——装不下时从尾巴上砍，窄屏不会只剩半截读不懂的词。
# btop 的底栏不是「键 说明」两列：它只写一个词，把真正的按键字母在词里挑出来高亮
# （kill 的 k、terminate 的 t）。键能落在词里就给下标，落不进去的（⏎ ↑↓ PgUp 之类）
# 就把键挂在词后面，像 btop 的 `select ↓`。三元组是 (文案 key, 键, 高亮下标或后缀符号)。
HINTS_MAIN = (
    ("act.select", "↑↓", "↑↓"), ("act.launch_short", "⏎", "⏎"),
    ("act.quit", "q", 0), ("act.new", "N", 0), ("act.dir", "l", "l"),
    ("act.mods", "m", 0), ("act.log", "g", 2), ("act.rename", "r", 0),
    ("act.delete", "D", 0), ("act.copy", "C", 0), ("act.globals", "e", "e"),
    ("act.config", "E", "E"), ("act.account", "a", 0), ("act.login_short", "L", 0),
)
def _hint_seg(item) -> tuple[str, int | str]:
    """(文案 key, 键, 高亮位置) -> (词, 高亮位置)。高亮位置是词内下标，或是挂到词后的键符号。
    """
    label, _key, mark = item
    return text.t(label), mark


def _hint_cols(word: str, mark) -> int:
    """这一项占几列：词内的字母只是换了个样式，挂尾巴的符号要另算宽度。"""
    if isinstance(mark, int):
        return dwidth(word)
    return dwidth(word) + 1 + dwidth(mark)


def hint_runs(items, width: int, sep: int = 2) -> list[tuple[str, object]]:
    """Trim a hint group to width columns: place from the left, stop when full.

    Pure data, no screen access -- the bottom bar, box borders and modal footers all
    share this one rule. All copy is English, so len() is the column width.
    """
    runs: list[tuple[str, object]] = []
    used = 0
    for item in items:
        word, mark = _hint_seg(item)
        seg = _hint_cols(word, mark)
        if used + seg > width:
            break
        runs.append((word, mark))
        used += seg + sep
    return runs


def hint_width(runs, sep: int = 2) -> int:
    """How many columns this group takes (padding excluded; feed straight into _box).
    """
    return sum(_hint_cols(w, m) for w, m in runs) + sep * max(0, len(runs) - 1)


HINTS_MODS = (
    ("act.select", "j/k", "j/k"), ("act.toggle", "space", "space"),
    ("act.dir", "l", "l"), ("act.back", "h", "h"), ("act.quit", "q", 0),
)

# 全屏纯文本页（doctor / crash）：只认滚动、翻页、退出
HINTS_TEXT = (
    ("act.scroll", "↑↓", "↑↓"), ("act.page", "PgUp/PgDn", "PgUp/PgDn"),
    ("act.quit", "q", 0),
)

HINTS_LOG = (
    ("act.scroll", "↑↓", "↑↓"), ("act.page", "PgUp/PgDn", "PgUp/PgDn"),
    ("act.follow", "f", 0), ("act.login_short", "L", 0),
    ("act.back", "h", "h"), ("act.quit", "q", 0),
)


def _mmss(sec: float) -> str:
    """How long it has been running: 0:07 / 12:03 -- the most useful number right after the window opens.
    """
    t = int(sec)
    return f"{t // 60}:{t % 60:02d}"


def _log_style(line: str) -> int:
    """Color by log4j level: crashes should hurt, warnings get a nudge, the rest stays plain.
    """
    if "ERROR" in line or "FATAL" in line or "Exception" in line:
        return ERR
    if "WARN" in line or "WARNING" in line:
        return WARN
    return 0


_LOG_INDENT = "  "
_TAB = 8                                   # 与终端默认 tabstop 对齐：日志里的 \t 要在这里先展开


def _log_cell(ch: str, col: int) -> tuple[str, int]:
    """One character of a log line turned into printable text plus its display width.

    Tabs become spaces up to the next tab stop and other C0 bytes disappear: a raw \t or a
    stray \x08 / \x1b] written into the frame moves the cursor and eats the rest of the row,
    which is exactly how a "wrapped" line still ends up looking cut off.
    """
    if ch == "\t":
        n = _TAB - (col % _TAB)
        return " " * n, n
    if ch < " " or ch == "\x7f":
        return "", 0
    return ch, (2 if char_width(ch) == 2 else 1)


_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# 上游已经剥过 CSI，这里再兜一层：OSC（改标题、设颜色）没括号收尾，残留的正文会冒充日志文字
_ESC_SEQ = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?]*[A-Za-z]|\x1b[@-_]")


def _wrap_log(line: str, width: int) -> list[str]:
    """Split a log line into display rows no wider than `width` columns.

    Where a row breaks is decided in this order:
    1. the edge -- a row never exceeds `width` columns;
    2. the last space, when pulling back to it costs at most a quarter of the row (hard
       cuts mid-word read like the text went missing);
    3. never inside an unclosed `[logger]` -- half a logger name plus `age]: ...` on the
       next row reads as two different records.
    Tabs are expanded per row, so a tab lands on the next stop of the row it ends up in,
    which is what the terminal would do; continuation rows keep a two-column indent.
    """
    if width <= 0:
        return [""]
    if "\x1b" in line:
        line = _ESC_SEQ.sub("", line)
    if "\t" not in line and not _CTRL.search(line) and dwidth(line) <= width:
        return [line]
    n = len(line)
    indent_w = dwidth(_LOG_INDENT)
    window = max(12, width // 4)               # 回退到空格的代价上限（列）
    rows: list[str] = []
    i, first = 0, True
    while i < n:
        budget = width if first else max(1, width - indent_w)
        seg: list[str] = []
        at: list[int] = []                     # 第 k 个片段之后，原文里的位置
        spaces: list[tuple[int, int]] = []     # (片段数, 该处列宽)
        w, j = 0, i
        while j < n:
            piece, cw = _log_cell(line[j], w)  # 段内列：tab 落到本行自己的 tab stop
            j += 1
            if not piece:
                continue
            if w + cw > budget:
                j -= 1                         # 留给下一段，到那边重新展开
                break
            seg.append(piece)
            at.append(j)
            if piece == " ":
                spaces.append((len(seg), w))
            w += cw
        if not seg and j < n:                  # 窗口窄到连一个字符都放不下
            piece, _cw = _log_cell(line[j], 0)
            if piece:
                seg.append(piece)
                at.append(j + 1)
            j += 1
        if j < n and seg:
            take = "".join(seg)
            cut = 0
            nxt = _log_cell(line[j], w)[0]
            if not take.endswith(" ") and nxt != " " and spaces \
                    and spaces[-1][0] > 0 and w - spaces[-1][1] <= window:
                cut = spaces[-1][0]            # 真的断在词中间，才回退到最近的空格
            if not cut and take.count("[") > take.count("]"):
                k = take.rfind("[")            # 别把 [logger] 劈成两半
                if k > 0:
                    cut = k
            if cut:
                seg = seg[:cut]
                at = at[:cut]
                j = at[-1] if at else i
                while j < n and line[j] == " ":
                    j += 1
        if seg:
            rows.append(("" if first else _LOG_INDENT) + "".join(seg))
        i, first = j, False
        while i < n and line[i] == " ":        # 续行别顶着一串空格起步
            i += 1
    return rows or [""]


def _log_plain(line: str) -> str:
    """Log text made safe to put into the frame: tabs expanded, control bytes dropped."""
    out: list[str] = []
    col = 0
    for ch in _ESC_SEQ.sub("", line) if "\x1b" in line else line:
        piece, cw = _log_cell(ch, col)
        if piece:
            out.append(piece)
            col += cw
    return "".join(out).rstrip()


def _pack(args: list[str], width: int) -> list[str]:
    """Wrap an argument string word by word, avoiding splits like -XX:+UseG1GC.
    """
    lines: list[str] = []
    cur = ""
    for arg in args:
        if not cur:
            cur = arg
        elif dwidth(cur) + 1 + dwidth(arg) <= width:
            cur += " " + arg
        else:
            lines.append(cur)
            cur = arg
    if cur:
        lines.append(cur)
    return lines or [""]


def _wrap(text: str, width: int) -> list[str]:
    """Wrap by display width: CJK breaks anywhere, runs of ASCII words move whole, file names stay intact.
    """
    tokens: list[str] = []
    buf = ""
    for ch in text:
        if ch.isascii() and not ch.isspace():
            buf += ch
        elif ch in "，。、；：！？）」』】》…%" and (buf or tokens):
            if buf:                              # 收尾标点跟着上一段走，别让它单独起一行
                buf += ch
            else:
                tokens[-1] += ch
        else:
            if buf:
                tokens.append(buf)
                buf = ""
            tokens.append(ch)
    if buf:
        tokens.append(buf)

    lines: list[str] = []
    cur, used = "", 0
    for tk in tokens:
        wd = dwidth(tk)
        while wd > width:                       # 单个词比整行还宽：只能硬切
            room = max(1, width - used)
            cut = ""
            cw_ = 0
            for ch in tk:
                if cw_ + dwidth(ch) > room:
                    break
                cut += ch
                cw_ += dwidth(ch)
            cur += cut
            lines.append(cur.rstrip())
            cur, used = "", 0
            tk = tk[len(cut):]
            wd = dwidth(tk)
            if not tk:
                break
        if not tk:
            continue
        if used + wd > width and cur:
            lines.append(cur.rstrip())
            cur, used = "", 0
        if tk == " " and not cur:
            continue
        cur += tk
        used += wd
    if cur.strip():
        lines.append(cur.rstrip())
    return lines or [""]


def _rel_time(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return text.t("time.just_now")
    if seconds < 3600:
        return text.tf("time.minutes_ago", n=seconds // 60)
    if seconds < 86400:
        return text.tf("time.hours_ago", n=seconds // 3600)
    return text.tf("time.days_ago", n=seconds // 86400)


def _rel_short(seconds: float) -> str:
    """Compact form of the same timestamps: 36s / 12m / 3h / 2d.

    The "last played" line in the left column has about ten characters, so the long form never fits.
    """
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


@dataclass(slots=True)
class _InstanceView:
    """Instance state shown in the right column: read once from disk, shared by six blocks.

    These fields used to be scattered over the first dozens of lines of _right_body,
    mixed with layout. Pulling them out keeps "read the data" and "draw the layout"
    independent, so adding a block does not disturb the others.
    """

    name: str
    ver: str
    vpath: Path
    game: Path
    log: Path
    parent: str | None
    jar_ok: bool
    has_version: bool
    mem: str
    argv: list[str]
    env: dict[str, str]
    window: str
    java: str
    java_style: int


# 新建实例时的加载器选项：显示名 → CLI 子命令里的种类
_LOADERS = (
    ("loader.vanilla", "vanilla"),
    ("Fabric", "fabric"),
    ("NeoForge", "neoforge"),
)

# 主界面键位表：键 → 方法名。加一个快捷键只要加一行，不用在 elif 链里找位置
_MAIN_KEYS = {
    ENTER: "act_launch",
    "m": "enter_mods",
    "N": "act_new",
    "n": "act_new",
    "C": "act_clone",
    "D": "act_delete",
    "r": "act_rename",
    "e": "act_settings",
    "E": "act_edit",
    "a": "act_accounts",
    "V": "act_verify",
    "L": "_login",
    "d": "act_doctor",
    "c": "act_crash",
    "l": "_open_instance_dir",
    "g": "_open_log",
    "h": "_already_home",
    CTRL_R: "_reload",
}


class _Rows:
    """Vertical writer inside a box: the cursor only moves down; past the bottom every write is silently dropped.

    Previously each line needed `if y > max_y: return`, repeated a dozen times inside a
    140-line function, cutting the real content into judge statements. With y inside an
    object, section methods only answer "what", and "does it still fit" is handled here.
    """

    __slots__ = ("tui", "x", "y", "w", "max_y")

    def __init__(self, tui: TUI, x: int, y: int, w: int, max_y: int) -> None:
        self.tui, self.x, self.y, self.w, self.max_y = tui, x, y, w, max_y

    @property
    def room(self) -> bool:
        return self.w > 0 and self.y <= self.max_y

    def line(self, text: str, style: int = 0, indent: str = " ",
             align: str = "left") -> None:
        """One line of text, indented one column by default; pass indent="" to disable.

        align="center" drops the indent and centers the text inside the box width,
        matching the centered avatar above it.
        """
        if self.room:
            if align == "center":
                s = clip(text, self.w)
                x = self.x + max(0, (self.w - dwidth(s)) // 2)
                self.tui.scr.put(x, self.y, s, style)
            else:
                self.tui.scr.put(self.x, self.y, clip(indent + text, self.w), style)
        self.y += 1

    def kv(self, key: str, val: str, style: int = 0, key_w: int = 5) -> None:
        """A left key with a right value; the key column width is computed by the caller.
        """
        if self.room:
            self.tui.scr.put(self.x, self.y, fit(key, key_w), MUTED)
            self.tui.scr.put(self.x + key_w, self.y,
                             clip(val, max(0, self.w - key_w)), style)
        self.y += 1

    def section(self, title: str) -> None:
        """Section title plus trailing rule; the next line starts after it.
        """
        if self.room:
            self.tui._section(self.x, self.y, self.w, title)
        self.y += 1

    def blank(self) -> None:
        """Blank separator line -- but only while the box still has room, so the last line never gets pushed out.
        """
        if self.y < self.max_y:
            self.y += 1

    def skip(self, n: int = 1) -> None:
        """Skip n rows unconditionally (for fixed-height placeholders such as the avatar).
        """
        self.y += n


class TUI:
    def __init__(self) -> None:
        self.term = Term()
        self.scr = Screen(self.term)
        self.msg = ""
        self.msg_at = 0.0
        self.sel = 0
        self.offset = 0
        self.instances: list[dict] = []
        # meta -> net（~20 ms）只在真正要用版本清单时才导入，首帧不需要
        from .meta import Meta
        from .net import Downloader
        self.meta = Meta(Downloader())
        self.settings = config.load_settings()
        self._theme = {"kind": "builtin", "name": text.t("word.builtin"), "error": None}
        self._theme_err = None
        self._avatar_key: str | None = None
        self._avatar_px: list | None = None
        # sixel 头像：格位矩形 (x, y, rows, cols)、本帧画过没有、上一帧的矩形
        self._sixel = False                  # 终端能画 sixel 且尺寸问到了
        self._sixel_cell = (8, 16)           # 一格多少像素
        self._avatar_rect: tuple[int, int, int, int] | None = None
        self._sixel_rect: tuple[int, int, int, int] | None = None
        self._sixel_key: tuple | None = None
        self._sixel_cache: tuple | None = None
        self._avatar_cells: list = []
        self._log_cache: dict[str, tuple[float, int, list[str]]] = {}
        self._jmaj: dict[str, int] = {}      # java 路径 → major，省得每帧跑 -version
        self._jneed: dict[str, int] = {}     # 版本 id → 需要的 java major，别每帧走 json
        self._desc: dict[tuple, _InstanceView] = {}   # 右栏信息缓存，跟着文件 mtime 失效
        self._settings_stamp = 0             # settings 改一次 +1，缓存 key 跟着变
        self.stack: list[str] = ["main"]      # 视图栈，h 逐级回退
        self.mods: list[dict] = []
        # 右栏模组框用的缓存（与模组视图的 self.mods 分开，别互相踩）
        self._mods_key = None
        self._mods_cache: list[dict] = []
        self.mods_dir: Path = Paths.instances
        # 后台跑着的游戏：日志收进 logpipe.GameLog，界面按 g 翻
        self.game: logpipe.GameLog | None = None
        self._logsrc = None                  # 日志页当前画谁：正在跑的 GameLog，或实例的 latest.log
        self.log_follow = True
        self.log_line = 0                    # 窗口顶部：缓冲内相对行号
        self.log_seg = 0                     # 该行内的首个显示段（换行后的第几段）
        self._log_h = 10
        self._log_w = 0                       # 折行缓存对应的宽度
        self._log_segs: dict[int, list[str]] = {}   # 绝对行号 → 折行结果
        self._log_sty: dict[int, list[int]] = {}    # 绝对行号 → 每一段的颜色
        self._log_base = 0
        self._game_rev = 0
        self._game_done = False
        self._need_frame = True              # 主循环的节流标志：有事就立刻重画
        # 内联登录：device code 在后台线程轮询，弹窗叠加在主界面之上，不挂起终端
        self._modal: str | None = None        # None / "login"
        self._login_task: threading.Thread | None = None
        self._login_dc: dict | None = None
        self._login_progress: list[str] = []
        self._login_result: dict | None = None
        self._login_error: str | None = None
        self._login_done_at: float | None = None   # 流程结束打点：成功/失败各停留一会儿再自动关弹窗
        self._need_relogin = False           # 日志里已经出现 token 失效
        self._relogin_asked = False          # 首次发现时已弹过确认，别每帧都问
        self._relogin_relaunch = False       # 失效检测触发的重登：成功后接着重启当前实例
        self.mod_sel = 0
        self.mod_offset = 0
        self.refresh()
        self._warm_manifest()
        if os.environ.get("WMCL_FIRST_RUN"):
            self.toast(text.tf("msg.settings_created", path=Paths.settings))

    # ------------------------------------------------------------ 数据
    def refresh(self) -> None:
        try:
            self.instances = instance_cfg.list_all()
        except Exception as exc:                  # 读盘失败不该让界面崩
            self.instances = []
            self.toast(text.tf("err.read_instance", err=exc))
        self.settings = config.load_settings()
        self._apply_theme()                        # 换了 theme / noctalia 重新渲染过，跟着变
        self.sel = max(0, min(self.sel, len(self.instances) - 1))
        self._jmaj.clear()                        # PATH/JAVA_HOME 可能换了，重探
        self._jneed.clear()
        self._settings_stamp += 1                  # settings 变了，右栏缓存全部作废
        self.scr.invalidate()                     # 数据变了就整屏重画，别留上一次的碎字

    def _apply_theme(self) -> None:
        """Repaint from settings.theme; fall back to the built-in palette and warn once if unreadable.
        """
        self._theme = theme.apply(self.settings)
        _resync_styles()
        err = self._theme.get("error")
        if err and err != self._theme_err:
            self._theme_err = err
            self.toast(text.tf("err.theme", err=err))
        elif not err:
            self._theme_err = None

    def _watch_theme(self) -> None:
        """noctalia rerenders its palette file when the wallpaper changes: watch mtime and follow.
        """
        now = time.time()
        if now - getattr(self, "_theme_at", 0.0) < 1.5:
            return
        self._theme_at = now
        kind, path = theme.spec(self.settings)
        if kind == "builtin" or path is None:
            return
        try:
            key = (path.stat().st_mtime_ns, path.stat().st_size)
        except OSError:
            return
        if key == getattr(self, "_theme_key", None):
            return
        self._theme_key = key
        self._apply_theme()
        self.scr.invalidate()

    def current(self) -> dict | None:
        return self.instances[self.sel] if self.instances else None

    def toast(self, text: str) -> None:
        self.msg, self.msg_at = text, time.time()

    # ------------------------------------------------------------ 视图栈
    def view(self) -> str:
        return self.stack[-1] if self.stack else "main"

    def push(self, name: str) -> None:
        self.stack.append(name)
        self.scr.invalidate()

    def back(self) -> bool:
        """Pop one level; already at the outermost level returns False, letting the caller decide to quit.
        """
        if len(self.stack) <= 1:
            return False
        self.stack.pop()
        self.scr.invalidate()
        return True

    def instance_dir(self, row: dict | None = None) -> Path:
        row = row if row is not None else (self.current() or {})
        return Paths.instances / str(row.get("dir", ""))

    def _need_java(self, ver: str) -> int:
        """Walk the inheritsFrom chain for javaVersion.majorVersion; 0 when unknown.

        Cached per version id -- the chain re-reads and re-parses each json, and the right
        column asks for it on every frame.
        """
        if ver in self._jneed:
            return self._jneed[ver]
        want, seen = ver, set()
        while ver and ver not in seen:
            seen.add(ver)
            vp = Paths.versions / ver / f"{ver}.json"
            try:
                data = json.loads(vp.read_text("utf-8"))
            except Exception:
                self._jneed[want] = 0
                return 0
            jv = (data.get("javaVersion") or {}).get("majorVersion")
            if jv:
                self._jneed[want] = int(jv)
                return int(jv)
            ver = data.get("inheritsFrom") or ""
        self._jneed[want] = 0
        return 0

    def _jar_exists(self, ver: str) -> bool:
        """A loader version dir usually has no client jar of its own; the jar lives in the inheritsFrom parent.
        """
        seen: set[str] = set()
        while ver and ver not in seen:
            seen.add(ver)
            if (Paths.versions / ver / f"{ver}.jar").exists():
                return True
            try:
                vp = json.loads((Paths.versions / ver / f"{ver}.json").read_text("utf-8"))
            except Exception:
                return False
            ver = vp.get("inheritsFrom") or ""
        return False

    def _major_of(self, p: Path) -> int:
        """Java major for a given binary, cached: every frame asks, running -version is 200ms."""
        key = str(p)
        if key not in self._jmaj:
            self._jmaj[key] = java_mod.java_major(p)
        return self._jmaj[key]

    def _java_hint(self, cfg: dict, need: int) -> tuple[str, int]:
        """Right column Java line: never just "auto" -- say which java will actually be used.
        """
        raw = str(cfg.get("java_path") or "").strip()
        auto = text.t("word.auto")
        if raw:
            p = java_mod.user_java_path(raw)
            if not p.exists():
                return text.tf("err.not_exist", p=p), WARN
            return str(p), 0
        pool = java_mod._pool_candidates(need or None)
        if pool:
            tag = pool[0].parent.parent.name          # runtime/jdk-25
            return text.tf("java.auto_runtime", a=auto, d=tag), 0
        for cand in java_mod._system_candidates():
            mj = self._major_of(cand)
            if not need or (mj and mj >= need):
                return text.tf("java.auto_path", a=auto, p=str(cand)), 0
        if need:
            return text.tf("java.auto_download", a=auto, n=need), WARN
        return auto, 0

    # ------------------------------------------------------------ 模组
    def enter_mods(self) -> None:
        row = self.current()
        if not row:
            return self.toast(text.t("err.no_instance"))
        self.mods_dir = self.instance_dir(row) / "mods"
        self.mods = self._scan_mods(self.mods_dir)
        self.mod_sel = self.mod_offset = 0
        self.push("mods")

    def _scan_mods(self, mods_dir: Path) -> list[dict]:
        """.jar files under mods/; Foo.jar.disabled counts as a disabled Foo.jar.
        """
        if not mods_dir.is_dir():
            return []
        try:
            entries = sorted(mods_dir.iterdir(), key=lambda q: q.name.lower())
        except OSError:
            return []
        out: list[dict] = []
        for item in entries:
            if not item.is_file() or item.name.startswith("."):
                continue
            name, enabled = item.name, True
            if name.endswith(".disabled"):
                name, enabled = name[:-len(".disabled")], False
            if not name.lower().endswith(".jar"):
                continue
            try:
                size = item.stat().st_size
            except OSError:
                size = 0
            out.append({"path": item, "name": name, "size": size, "enabled": enabled})
        return out

    def act_mod_toggle(self) -> None:
        if not self.mods:
            return self.toast(text.t("mods.empty"))
        m = self.mods[self.mod_sel]
        new_name = m["name"] + ".disabled" if m["enabled"] else m["name"]
        try:
            m["path"].rename(m["path"].with_name(new_name))
        except OSError as exc:
            return self.toast(text.tf("err.rename", err=exc))
        keep = self.mod_sel
        self.mods = self._scan_mods(self.mods_dir)
        self.mod_sel = max(0, min(keep, len(self.mods) - 1))
        act = text.t("word.disabled") if m["enabled"] else text.t("word.enabled")
        self.toast(text.tf("msg.mod_toggled", act=act, name=m["name"]))

    # 这些是占满终端的 TUI 文件管理器：要挂起界面，等它退出来再回来。
    TUI_FMS = ("yazi", "ranger", "lf", "mc", "nnn", "vifm")

    def _file_manager(self) -> list[str] | None:
        """Use FILE_MANAGER when set (same pattern as EDITOR); return None to let detection run.
        """
        raw = (os.environ.get("FILE_MANAGER") or "").strip()
        if not raw:
            return None
        try:
            return shlex.split(raw)
        except ValueError:
            return [raw]

    def _spawn(self, argv: list[str], cwd: Path, in_terminal: bool) -> None:
        """TUI programs suspend the UI and resume after they exit; GUI programs spawn async, no wait.
        """
        if not in_terminal:
            try:
                subprocess.Popen(argv, cwd=str(cwd), stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
            except Exception as exc:
                self.toast(text.tf("err.open", err=exc))
            return
        self.term.suspend()
        try:
            subprocess.call(argv, cwd=str(cwd))
        except KeyboardInterrupt:
            pass
        except Exception as exc:
            self.term.resume()
            return self.toast(text.tf("err.open", err=exc))
        self.term.resume()
        self.scr.resize()
        self.scr.invalidate()

    def open_dir(self, path: Path) -> None:
        """Open a directory: $FILE_MANAGER -> yazi/ranger/lf/mc/nnn/vifm -> xdg-open.
        """
        if not path.is_dir():
            return self.toast(text.tf("err.dir_missing", path=path))
        custom = self._file_manager()
        if custom:
            argv = [a.replace("{dir}", str(path)) for a in custom]
            if not any("{dir}" in a for a in custom):
                argv.append(str(path))          # 没写占位符就追加目录当参数
            exe = argv[0]
            found = shutil.which(exe) or (exe if os.access(exe, os.X_OK) else None)
            if not found:
                return self.toast(text.tf("err.no_fm", cmd=exe))
            argv[0] = found
            # 自己显式指定的命令一律按「挂起界面、等它退出」处理：
            # 你想看完再回来，而不是像 xdg-open 那样甩个窗口就走。
            return self._spawn(argv, path, True)
        for exe in self.TUI_FMS:
            found = shutil.which(exe)
            if not found:
                continue
            self._spawn([found] + ([] if exe == "mc" else [str(path)]), path, True)
            return
        self._spawn(["xdg-open", str(path)], path, False)

    @staticmethod
    def _size(n: int) -> str:
        if n < 1024:
            return f"{n}B"
        if n < 1024 * 1024:
            return f"{n / 1024:.1f}K"
        return f"{n / (1024 * 1024):.1f}M"

    def _draw_mods(self, w: int, h: int) -> None:
        scr = self.scr
        scr.clear()
        pos = self.layout()
        row = self.current() or {}
        self._box(0, pos["y"], w, pos["hb"],
                  text.tf("msg.mods", name=str(row.get("dir", ""))),
                  str(len(self.mods)))
        x, iw = 2, w - 4
        body_y, body_h = pos["body_y"], pos["body_h"]
        if iw <= 0 or body_h <= 0:
            return
        if not self.mods:
            if self.mods_dir.is_dir():
                scr.put(x, body_y, clip(text.t("mods.empty"), iw), MUTED)
                if body_h > 1:
                    scr.put(x, body_y + 1, clip(text.t("hint.mods_dir"), iw), MUTED)
            else:
                scr.put(x, body_y, clip(text.t("mods.dir_missing"), iw), MUTED)
                if body_h > 1:
                    scr.put(x, body_y + 1, clip(text.t("hint.press_l"), iw), MUTED)
        else:
            total = len(self.mods)
            if self.mod_sel < self.mod_offset:
                self.mod_offset = self.mod_sel
            elif self.mod_sel >= self.mod_offset + body_h:
                self.mod_offset = self.mod_sel - body_h + 1
            self.mod_offset = max(0, min(self.mod_offset, max(0, total - body_h)))
            for i in range(self.mod_offset, min(total, self.mod_offset + body_h)):
                m = self.mods[i]
                y = body_y + (i - self.mod_offset)
                sel = i == self.mod_sel
                state = text.t("word.enabled") if m["enabled"] else text.t("word.disabled")
                tail = f"{state} {self._size(m['size'])}"
                head_full = ("▸ " if sel else "  ") + m["name"]
                # 右侧状态/大小列优先保留：名字超长时裁名字，不能把尾巴挤出框
                tail_dw = dwidth(tail)
                head = clip(head_full, max(2, iw - tail_dw - 1))
                pad = max(1, iw - dwidth(head) - tail_dw)
                scr.put(x, y, fit(head + " " * pad + tail, iw), SELECT if sel else 0)
        if self.msg and time.time() - self.msg_at < 4:
            scr.put(1, h - 1, fit(" " + self.msg, w - 1), WARN)
        else:
            self.hints(h - 1, w - 1, HINTS_MODS)

    # ---- 全屏日志视图：游戏输出按行进这里，不再占终端
    def _draw_log(self, w: int, h: int) -> None:
        scr = self.scr
        scr.clear()
        pos = self.layout()
        g = self._logsrc or self.game
        if g is not None and hasattr(g, "load"):
            g.load()                         # latest.log 被游戏追加过就重读尾巴
        title = text.t("log.title")
        if g and g.label:
            title = f"{title} · {g.label}"
        extra = ""
        if g is not None and g.count():
            if g is self.game:
                extra = self._game_state({"dir": g.label})
            else:
                try:
                    extra = text.tf("right.log_when",
                                    when=_rel_short(time.time() - g.path.stat().st_mtime))
                except OSError:
                    extra = ""
            extra = f"{extra} {self.log_line + 1}/{g.count()}".strip()
        self._box(0, pos["y"], w, pos["hb"], title, extra)
        body_y, body_h = pos["body_y"], pos["body_h"]
        self._log_h = max(1, body_h)
        if body_y <= 0 or body_h <= 0:
            return
        x, iw = 2, max(1, w - 3)
        total = g.count() if g else 0
        if not total:
            scr.put(x, body_y, clip(text.t("log.empty"), iw), MUTED)
        else:
            self._sync_log_cache(g)
            if self.log_follow:
                line, seg = self._log_back_position(g, iw, body_h)
                self.log_line, self.log_seg = line, seg
            else:
                self.log_line, self.log_seg = self._log_clamp(g, iw)
            for i, (s, st) in enumerate(self._log_fill(g, iw, self.log_line,
                                                       self.log_seg, body_h)):
                scr.put_line(x, body_y + i, clip(s, iw), st, iw)
        # 日志里服务端拒了 token：首次弹确认直接进登录流程；之后底栏留一行按键提示
        if self._need_relogin and not self._relogin_asked and self._modal is None:
            self._relogin_asked = True
            if self.confirm(text.t("confirm.relogin")):
                self._relogin_relaunch = True     # 重登成功后自动把这个实例再启动起来
                self.open_login_flow()
        if self.msg and time.time() - self.msg_at < 4:
            scr.put(1, h - 1, fit(" " + self.msg, w - 1), WARN)
        elif self._need_relogin:
            scr.put(1, h - 1, fit(" " + text.t("msg.relogin_hint"), w - 1), WARN)
        else:
            self.hints(h - 1, w - 1, HINTS_LOG)

    # ---- 日志折行缓存：环形缓冲一直在丢旧行，缓存按绝对行号存，按需淘汰
    def _sync_log_cache(self, g) -> None:
        """Drop cached rows the ring buffer has already discarded (or all of them on a new process)."""
        b = g.base
        if b == self._log_base:
            return
        if b < self._log_base:
            self._log_segs.clear()
            self._log_sty.clear()
        else:
            for a in range(self._log_base, b):
                self._log_segs.pop(a, None)
                self._log_sty.pop(a, None)
        self._log_base = b

    def _log_segments(self, g, idx: int, width: int) -> list[str]:
        """Wrapped rows of buffer line idx, cached by absolute line number and width.

        Wrapping is O(columns) per line, so folding 4000 lines every frame would be
        silly; only the ~40 lines on screen are ever wrapped, and scrolling back
        re-uses them.
        """
        if width != self._log_w:
            self._log_segs.clear()
            self._log_sty.clear()
            self._log_w = width
        a = g.base + idx
        segs = self._log_segs.get(a)
        if segs is None:
            raw = g.line(idx)
            segs = _wrap_log(raw, width)
            self._log_segs[a] = segs
            self._log_sty[a] = [_log_style(s) for s in segs]
        return segs

    def _log_back_position(self, g, width: int, budget: int) -> tuple[int, int]:
        """Walk back `budget` display rows from the very end; returns the top (line, seg)."""
        total = g.count()
        if total <= 0:
            return 0, 0
        idx = total - 1
        pos = len(self._log_segments(g, idx, width)) - 1
        left = max(1, budget) - 1
        while left > 0:
            if pos > 0:
                pos -= 1
            elif idx > 0:
                idx -= 1
                pos = len(self._log_segments(g, idx, width)) - 1
            else:
                break
            left -= 1
        return idx, pos

    def _log_clamp(self, g, width: int) -> tuple[int, int]:
        """Clamp (line, seg) into the current buffer."""
        total = g.count()
        if total <= 0:
            return 0, 0
        idx = max(0, min(self.log_line, total - 1))
        pos = max(0, min(self.log_seg, len(self._log_segments(g, idx, width)) - 1))
        return idx, pos

    def _log_fill(self, g, width: int, line: int, seg: int,
                  budget: int) -> list[tuple[str, int]]:
        """Collect up to `budget` display rows starting at (line, seg)."""
        out: list[tuple[str, int]] = []
        total = g.count()
        idx, pos = line, seg
        while len(out) < budget and idx < total:
            segs = self._log_segments(g, idx, width)
            styles = self._log_sty[g.base + idx]
            while pos < len(segs) and len(out) < budget:
                out.append((segs[pos], styles[pos] if pos < len(styles) else 0))
                pos += 1
            idx += 1
            pos = 0
        return out

    def _at_tail(self, g, width: int, budget: int) -> bool:
        """True when the view is already showing the last screenful."""
        return (self.log_line, self.log_seg) >= self._log_back_position(g, width, budget)

    def _log_move(self, g, width: int, delta: int, budget: int) -> None:
        """Shift the view by `delta` display rows (negative = up), one row at a time."""
        if self.log_follow:
            self.log_line, self.log_seg = self._log_back_position(g, width, budget)
            self.log_follow = False
        idx, pos = self.log_line, self.log_seg
        total = g.count()
        step = 1 if delta > 0 else -1
        for _ in range(abs(int(delta))):
            if step > 0:
                segs = self._log_segments(g, idx, width)
                if pos + 1 < len(segs):
                    pos += 1
                elif idx + 1 < total:
                    idx += 1
                    pos = 0
                else:
                    break
            elif pos > 0:
                pos -= 1
            elif idx > 0:
                idx -= 1
                pos = len(self._log_segments(g, idx, width)) - 1
            else:
                break
        self.log_line, self.log_seg = idx, pos
        if step > 0:
            self.log_follow = self._at_tail(g, width, budget)

    def _game_state(self, row: dict) -> str:
        """Running state in the corner of the instance box / log box; empty when it is another instance.
        """
        g = self.game
        if not g or str(row.get("dir", "")) != g.label:
            return ""
        if g.rc is None:
            return text.tf("log.running", s=_mmss(g.elapsed()))
        return text.tf("log.exit", rc=g.rc)

    def _pump_game(self) -> None:
        """Check the child once per frame: invalidate when new log lines arrive, report the exit code once.
        """
        g = self.game
        if g is None:
            return
        if g.rev != self._game_rev:
            self._game_rev = g.rev
            self._scan_relogin(g)
            self.scr.invalidate()
        if g.rc is not None and not self._game_done:
            self._game_done = True
            self.scr.invalidate()
            if g.rc and self.view() != "log":     # 日志页里标题已经写着 exit 码
                self.toast(text.tf("msg.game_exit", rc=g.rc))

    # ------------------------------------------------------------ 皮肤头像
    def _ensure_avatar(self) -> list:
        """Logged out: fixed magenta/black checkerboard, no networking; logged in: fetch the official skin in a thread, placeholder pixels meanwhile.
        """
        acc = auth.active_account()
        if not acc or auth.verification(acc) != "verified":
            # 没验过的账号不联网取皮肤：否则手改 JSON 塞个别人的 uuid 就能把别人脑袋画出来
            return skin.offline_cells()
        uuid = acc.get("uuid") or ""
        if uuid != self._avatar_key:
            self._avatar_key = uuid
            self._avatar_px = None
            threading.Thread(target=self._load_avatar, args=(uuid,), daemon=True).start()
        return self._avatar_px or skin.avatar_cells(None, uuid)

    def _load_avatar(self, uuid: str) -> None:
        try:
            pixels = skin.head_pixels(uuid)
        except Exception:
            pixels = None
        if self._avatar_key != uuid:
            return                                # 已经换过账号，丢弃这次结果
        self._avatar_px = skin.avatar_cells(pixels, uuid)
        try:
            self.scr.invalidate()                 # 让下一帧整屏重画，头像立刻出现
        except Exception:
            pass

    # ------------------------------------------------------------ 布局
    # 权重为 0 时该栏消失；中栏永远保留

    def _split(self, avail: int, weights: tuple, mins: dict) -> dict[int, int]:
        """Split the available columns by weight.

        First distribute by weight; any column narrower than its minimum gets pinned there
        and the rest is redistributed among the remaining columns (the middle one never ends
        up narrower than the right one).
        """
        widths: dict[int, int] = {}
        free = list(mins)
        while free:
            budget = avail - sum(widths.values())
            tw = sum(weights[i] for i in free)
            raw = {i: budget * weights[i] / tw for i in free}
            narrow = [i for i in free if raw[i] < mins[i]]
            if not narrow:
                widths.update({i: int(raw[i]) for i in free})
                # 余数按小数部分从大到小补，保证用满
                order = sorted(free, key=lambda i: (-(raw[i] - int(raw[i])), i))
                for k in range(avail - sum(widths.values())):
                    widths[order[k % len(order)]] += 1
                break
            for i in narrow:
                widths[i] = mins[i]
                free.remove(i)
        return widths

    def layout(self) -> dict:
        # 右边留 1 列不写：写满最后一列会被部分终端当成折行/滚屏，整屏就错位了
        cols, h = self.scr.w, self.scr.h
        w = max(1, cols - 1)
        weights = config.columns(self.settings)
        # 右栏配置键值 + 折行说明，96 列以上给 30 才不挤；80 列档收到 26，
        # 否则最小宽度会反过来把中栏压到比右栏窄。
        mins = {0: 18, 1: 20, 2: 30 if cols >= 96 else 26}
        show = [i for i in range(3) if weights[i] > 0]
        # 宽度不够就先砍右栏、再砍左栏；中栏永远在，实例列表是主体
        for i in (2, 0):
            if i in show and sum(mins[j] for j in show) + len(show) - 1 > w:
                show.remove(i)
        avail = max(3, w - (len(show) - 1))
        widths = self._split(avail, weights, {i: mins[i] for i in show})

        pos = {"left": 0 in show, "right": 2 in show,
               "x_l": 0, "w_l": 0, "x_m": 0, "w_m": 0, "x_r": 0, "w_r": 0,
               "y": 1, "hb": max(3, h - 2),
               "body_y": 2, "body_h": max(1, h - 4)}
        x = 0
        for i in (0, 1, 2):
            if i not in widths:
                continue
            pos[f"x_{'lmr'[i]}"] = x
            pos[f"w_{'lmr'[i]}"] = widths[i]
            x += widths[i] + 1
        return pos

    # ------------------------------------------------------------ 绘制原语
    def hints(self, y: int, w: int, items) -> None:
        """Bottom bar as btop draws it: a ╰ … ╯ strip with the key hints sitting inside it.

        Trimming lives in hint_runs(); this draws the strip and places the runs.
        """
        scr = self.scr
        if w < 6:
            return
        scr.put(0, y, "╰", MUTED)
        x = self.draw_hint_runs(2, y, hint_runs(items, max(1, w - 6)))
        if x < w - 1:
            scr.put(x, y, "─" * (w - 1 - x), MUTED)
        scr.put(w - 1, y, "╯", MUTED)

    def draw_hint_runs(self, x: int, y: int, runs, sep: int = 2) -> int:
        """Draw a trimmed hint group at (x, y) and return the next free column.

        Meant for borders: the top-right of a _box and the middle of its bottom edge can call
        this directly. Compute the width with hint_width() first, no positioning math repeated.
        """
        scr = self.scr
        hl = TITLE                                   # 只把那个字母染色，不加下划线
        for word, mark in runs:
            if isinstance(mark, int) and 0 <= mark < len(word):
                a, ch, b = word[:mark], word[mark], word[mark + 1:]
                if a:
                    scr.put(x, y, a, LABEL)
                kx = x + dwidth(a)
                scr.put(kx, y, ch, hl)
                if b:
                    scr.put(kx + dwidth(ch), y, b, LABEL)
                x += dwidth(word) + sep
                continue
            sym = str(mark)
            scr.put(x, y, word, LABEL)
            scr.put(x + dwidth(word) + 1, y, sym, hl)
            x += dwidth(word) + 1 + dwidth(sym) + sep
        return x

    def _box(self, x: int, y: int, w: int, h: int, title: str, extra: str = "",
             accent: int | None = None) -> None:
        scr = self.scr
        if w < 4 or h < 3:
            return
        scr.put(x, y, "╭" + "─" * (w - 2) + "╮", MUTED)
        for i in range(1, h - 1):
            scr.put(x, y + i, "│", MUTED)
            scr.put(x + w - 1, y + i, "│", MUTED)
        scr.put(x, y + h - 1, "╰" + "─" * (w - 2) + "╯", MUTED)
        if title:
            # 标题两侧各留一格，嵌在顶边线中间（┌ Users ────┐）
            head = f" {title} "
            scr.put(x + 1, y, head, TITLE if accent is None else accent)
        if extra:
            tail = f" {extra} "
            scr.put(x + max(1, w - 3 - dwidth(tail)), y, tail, MUTED)

    def _modal_frame(self, x: int, y: int, w: int, h: int,
                     title: str, note: str, brd: int, sep: bool = True) -> None:
        """Floating frame: rounded corners, title embedded in the top edge, optional gray note on the right.

        sep=False for pure input boxes without a list (single-line dialogs), dropping the divider.
        """
        if w < 4 or h < 3:
            return
        scr = self.scr
        scr.put(x, y, "╭" + "─" * (w - 2) + "╮", brd)
        for i in range(1, h - 1):
            scr.put(x, y + i, "│", brd)
            scr.put(x + w - 1, y + i, "│", brd)
        scr.put(x, y + h - 1, "╰" + "─" * (w - 2) + "╯", brd)
        scr.put(x + 2, y, f" {title} ", TITLE)
        if note:
            tail = f" {note} "
            room = w - 4 - dwidth(title) - 2
            if dwidth(tail) <= room:
                scr.put(x + w - 1 - dwidth(tail) - 1, y, tail, MUTED)
        if sep and h > 3:
            scr.put(x, y + 2, "├", brd)                  # 输入行与列表之间的分隔
            scr.put(x + 1, y + 2, "╌" * (w - 2), MUTED)
            scr.put(x + w - 1, y + 2, "┤", brd)

    def _section(self, x: int, y: int, width: int, title: str) -> None:
        """Small heading inside a box: title plus a faint trailing rule.
        """
        if width <= 0:
            return
        head = f" {title} "
        self.scr.put(x, y, clip(head, width), TITLE)
        rest = width - dwidth(head)
        if rest > 0:
            self.scr.put(x + dwidth(head), y, "╌" * rest, MUTED)

    def _kv(self, x: int, y: int, width: int, key: str, val: str,
            vstyle: int = 0, key_w: int = 5) -> None:
        self.scr.put(x, y, fit(key, key_w), MUTED)
        self.scr.put(x + key_w, y, clip(val, max(0, width - key_w)), vstyle)

    def _draw_clock(self) -> None:
        """Version and clock on the right of the top bar. Must also redraw alone when a modal covers the UI.
        """
        scr = self.scr
        if scr.w < MIN_W:
            return
        tail = f"wmcl {__version__}   {time.strftime('%H:%M:%S')} "
        scr.put(max(0, scr.w - 1 - dwidth(tail) - 1), 0, tail, MUTED)

    def _draw_avatar(self, x: int, y: int, cells: list, width: int = 8) -> None:
        self._avatar_cells = cells
        for r, row in enumerate(cells[:4]):
            for c, (top, bottom) in enumerate(row[:width]):
                self.scr.put(x + c, y + r, "▀", rgb(top, bottom))
        # sixel 之后还要在这块格子上再糊一层真像素；半块字符留着当兜底（图发不出去时照样有人脸）
        self._avatar_rect = ((x, y, min(4, len(cells)), min(width, 8))
                             if self._sixel else None)

    # ------------------------------------------------------------ sixel 头像
    def _init_sixel(self) -> None:
        """One-time: is this terminal able to take sixel, and how big is one cell?

        Runs once after the alternate screen is up. The cell-size query writes CSI 16 t
        and reads the answer back, so it must happen before the key loop: any byte it
        swallows here would otherwise be a keystroke.
        """
        mode = str(self.settings.get("avatar") or "auto").strip().lower()
        self._sixel = False
        if mode in ("blocks", "half", "ansi", "off", "0", "false"):
            return
        if mode != "sixel" and not sixel_mod.supported():
            return
        cell = sixel_mod.cell_size(self.term.fd, self.scr.w, self.scr.h)
        if cell is None:
            if mode != "sixel":
                return                            # 问不到格宽就别赌，半块字符错得非常离谱
            cell = (8, 16)                        # 用户点名要 sixel：按 VGA 8x16 试一把
        self._sixel_cell = cell
        self._sixel = True

    def _sixel_data(self, cols: int, rows: int) -> str:
        """Encode the 8x8 face at cols*cell_w x rows*cell_h pixels, cached until it changes."""
        cw, ch = self._sixel_cell
        cells = self._avatar_cells
        tag = (id(cells), cols, rows, cw, ch)
        cache = getattr(self, "_sixel_cache", None)
        if cache and cache[0] == tag:
            return cache[1]
        grid = []
        for row in cells[:rows]:
            grid.append([c[0] for c in row[:8]])      # 上半像素
            grid.append([c[1] for c in row[:8]])      # 下半像素
        data = sixel_mod.encode(sixel_mod.scale(grid, cols * cw, rows * ch))
        self._sixel_cache = (tag, data)
        return data

    def _sixel_after(self) -> None:
        """Overlay the sixel avatar after the text has been written.

        Sixel sits under the text layer, so every frame that rewrote the avatar's rows
        painted over it; only those frames need the picture again. Leaving the view (or
        hiding it under a dialog) instead forces a text repaint, because pixels left
        behind by the previous frame are not something the cell diff knows about.
        """
        if not self._sixel:
            return
        scr = self.scr
        rect, prev = self._avatar_rect, self._sixel_rect
        if rect is None or self._modal is not None:
            if prev is not None:
                self._sixel_rect, self._sixel_key = None, None
                scr.redraw_rows(prev[1], prev[1] + prev[2])
            return
        x, y, rows, cols = rect
        key = (x, y, rows, cols, self._avatar_key, id(self._avatar_px))
        if key == self._sixel_key and not any(r in scr.repainted for r in range(y, y + rows)):
            return
        data = self._sixel_data(cols, rows)
        if not data:
            return
        self._sixel_key, self._sixel_rect = key, rect
        ansi.write(f"\x1b[{y + 1};{x + 1}H" + data)
        ansi.flush()

    def _flush(self) -> None:
        """Push one frame: characters first, then the avatar pixels on top of their cells."""
        self.scr.flush()
        self._sixel_after()

    def _sixel_hide(self) -> None:
        """Erase the picture before a blocking dialog is drawn.

        Pixels are not cells: a modal that legitimately covers the avatar area would
        still show the old face through its background, so blank the rectangle first
        and let the cell diff repaint it afterwards.
        """
        if not self._sixel or self._sixel_rect is None:
            return
        x, y, rows, cols = self._sixel_rect
        self._sixel_rect = self._sixel_key = None
        ansi.write("\x1b[0m" + "".join(f"\x1b[{y + i + 1};{x + 1}H" + " " * cols
                                       for i in range(rows)))
        ansi.flush()
        self.scr.redraw_rows(y, y + rows)

    # ------------------------------------------------------------ 整屏
    def draw(self) -> None:
        scr = self.scr
        w, h = max(1, scr.w - 1), scr.h
        self._avatar_rect = None            # 这一帧还没画头像，视图切换时靠它擦掉上一帧的像素
        if scr.w < MIN_W or h < MIN_H:          # 按真实列数判断，56 列不该报“太小”
            scr.clear()
            scr.put(1, max(0, h // 2 - 1),
                    fit(text.tf("err.too_small", w=scr.w, h=scr.h), max(0, w - 1)), WARN)
            scr.put(1, h // 2,
                    fit(text.tf("err.min_size", w=MIN_W, h=MIN_H), max(0, w - 1)), MUTED)
            return

        if self.view() == "log":
            self._draw_log(w, h)
            self._draw_clock()
            return
        if self.view() != "main":
            self._draw_mods(w, h)
            self._draw_clock()
            return

        scr.clear()
        pos = self.layout()

        scr.put(1, 0, " WMCL ", TITLE)
        self._draw_clock()

        hb = pos["hb"]
        # 左栏切两段：上面「用户」放得下头像和账号两行，下面「全局配置」接着铺；
        # 屏太矮就退回一整框，宁可少一个框也不把内容挤成两层边框。
        lu = 10 if hb - 10 >= 5 else hb
        # 右栏切两段：实例信息按内容给够，剩下的留给模组清单（至少 6 行才值得开）
        ri = min(21, hb - 7) if hb - 7 >= 7 else hb

        ac = (TITLE, OK, WARN, LABEL)      # btop：每个框一个主题色，主题热重载后跟着变
        if pos["left"]:
            self._box(pos["x_l"], pos["y"], pos["w_l"], lu, text.t("left.user"),
                      accent=ac[0])
            if hb - lu >= 5:
                self._box(pos["x_l"], pos["y"] + lu, pos["w_l"], hb - lu,
                          text.t("left.settings"), accent=ac[1])
        count = f"{self.sel + 1 if self.instances else 0}/{len(self.instances)}"
        self._box(pos["x_m"], pos["y"], pos["w_m"], hb, text.t("mid.title"), count,
                  accent=ac[2])
        if pos["right"]:
            self._box(pos["x_r"], pos["y"], pos["w_r"], ri, text.t("right.instance"),
                      self._game_state(self.current() or {}), accent=ac[3])
            if hb - ri >= 5:
                self._box(pos["x_r"], pos["y"] + ri, pos["w_r"], hb - ri,
                          text.t("right.mods"), self._mods_count(self.current()),
                          accent=ac[0])

        if pos["left"]:
            self._draw_left(pos, lu, hb - lu)
        self._draw_mid(pos)
        if pos["right"]:
            self._draw_right(pos, ri, hb - ri)

        if self.msg and time.time() - self.msg_at < 4:
            scr.put(1, h - 1, fit(" " + self.msg, w - 1), WARN)
        else:
            self.hints(h - 1, w - 1, HINTS_MAIN)

    # ---- 左栏：上框「用户」（头像 + 账号），下框「全局配置」
    def _draw_left(self, pos: dict, lu: int, gh: int) -> None:
        x, w = pos["x_l"] + 2, pos["w_l"] - 4
        if w <= 0:
            return
        rows = _Rows(self, x, pos["y"] + 1, w, pos["y"] + lu - 2)
        self._left_account(rows)
        if gh < 5:                       # 没拆开时，全局配置接着往下写
            self._left_settings(rows)
            return
        down = _Rows(self, x, pos["y"] + lu + 1, w, pos["y"] + lu + gh - 2)
        self._left_settings(down)

    def _left_account(self, rows: _Rows) -> None:
        """Avatar is 8 columns x 4 rows filling the top four rows; account info always goes below it.
        """
        acc = auth.active_account()
        aw = min(8, rows.w)
        self._draw_avatar(rows.x + max(0, (rows.w - aw) // 2), rows.y,
                          self._ensure_avatar(), aw)
        rows.skip(4)
        rows.line(acc["name"] if acc else text.t("acct.none"),
                  LABEL if acc else WARN, align="center")
        label, style = self._account_badge(acc, rows.w)
        rows.line(label, style, align="center")
        rows.line(text.tf("left.account_no", n=len(auth.load_store()["accounts"])),
                  MUTED, align="center")
        rows.skip(1)

    def _account_badge(self, acc: dict | None, w: int) -> tuple[str, int]:
        """The line under the name: verification state plus premium token time left.
        """
        if not acc:
            return text.t("left.login_key"), MUTED
        rem = auth.token_remaining(acc)
        if rem <= 0:
            # 过期先播报：这时按 ⏎ 会被引导去重登，别让人以为只是「没验证」
            return text.t("acct.expired"), WARN
        state = auth.verification(acc)
        if state != "verified":
            if w < 14:
                return text.t("acct.unverified"), WARN
            label = "acct.unverified_v" if state == "none" else "acct.reverify_v"
            return text.t(label), WARN
        if w < 12:                       # 窄栏塞不下时长，只写「正版」
            return text.t("acct.genuine"), OK
        return text.tf("acct.genuine_ttl",
                       h=rem // 3600, m=(rem % 3600) // 60), OK

    def _left_settings(self, rows: _Rows) -> None:
        """Global config lines: source / theme / columns / java / memory / jvm / env / window.
        """
        kw = max(5, max(dwidth(text.t(k)) for k in
                        ("word.source", "word.theme", "Java", "word.memory",
                         "JVM", "env", "word.window")) + 1)

        src = self.settings.get("source", "mirror")
        src_label = text.t("word.mirror_bmclapi") if src == "mirror" else text.t("word.official")
        if dwidth(src_label) > rows.w - kw:      # 56 列时放不下全称，只留「镜像」
            src_label = text.t("word.mirror") if src == "mirror" else text.t("word.official")
        rows.kv(text.t("word.source"), src_label, key_w=kw)

        info = self._theme or {}
        if info.get("kind") == "noctalia":
            tval = "Noctalia"
        elif info.get("kind") == "file":
            tval = info.get("name") or "palette.json"
        else:
            tval = text.t("word.builtin")
        rows.kv(text.t("word.theme"), ("! " if info.get("error") else "") + tval,
                WARN if info.get("error") else MUTED, key_w=kw)

        col = config.columns(self.settings)
        rows.kv(text.t("word.columns"), ":".join(f"{v:g}" for v in col), MUTED, key_w=kw)
        rows.kv("Java", str(self.settings.get("java_path") or text.t("word.auto")), key_w=kw)
        rows.kv(text.t("word.memory"),
                f"{self.settings.get('memory_min', 1024) / 1024:.1f}–"
                f"{self.settings.get('memory_max', 3072) / 1024:.1f}G", key_w=kw)

        jvm = self.settings.get("jvm_args") or []
        rows.kv("JVM", text.tf("count.items", n=len(jvm)) if jvm else text.t("word.empty"), key_w=kw)
        env = self.settings.get("env") or {}
        rows.kv("env", text.tf("count.items", n=len(env)) if env else text.t("word.empty"), key_w=kw)
        rows.kv(text.t("word.window"),
                f"{self.settings.get('width') or 848}×{self.settings.get('height') or 480}",
                MUTED, key_w=kw)

    def _right_last(self, rows: _Rows) -> None:
        """Last launch across all instances: one muted line right above the log tail.
        """
        if rows.max_y - rows.y < 2:
            return
        hit = self._last_log()
        if not hit:
            rows.line(f"{text.t('right.last')}  {text.t('right.no_record')}", MUTED)
            return
        rows.line(f"{text.t('right.last')}  {clip(hit[0], 12)} {_rel_short(hit[1])}", MUTED)

    def _last_log(self) -> tuple[str, float] | None:
        best: tuple[str, float] | None = None
        for row in self.instances:
            log = Paths.instances / row["dir"] / "logs" / "latest.log"
            if not log.exists():
                continue
            secs = time.time() - log.stat().st_mtime
            if best is None or secs < best[1]:
                best = (row["dir"], secs)
        return best

    # ---- 中栏：实例列表
    def _draw_mid(self, pos: dict) -> None:
        scr = self.scr
        x, w = pos["x_m"] + 2, pos["w_m"] - 4
        if w <= 0:
            return
        body_y, body_h = pos["body_y"], pos["body_h"]
        total = len(self.instances)

        if not total:
            scr.put(x, body_y, clip(text.t("mid.empty"), w), MUTED)
            if body_h > 1:
                scr.put(x, body_y + 1, clip(text.t("hint.press_n"), w), MUTED)
            if body_h > 2:
                scr.put(x, body_y + 2, clip(text.t("hint.auto_instance"), w), MUTED)
            return

        if self.sel < self.offset:
            self.offset = self.sel
        elif self.sel >= self.offset + body_h:
            self.offset = self.sel - body_h + 1
        self.offset = max(0, min(self.offset, max(0, total - body_h)))

        for i in range(self.offset, min(total, self.offset + body_h)):
            row = self.instances[i]
            y = body_y + (i - self.offset)
            selected = i == self.sel
            label = ("▸ " if selected else "  ") + row["dir"]
            extra = f" → {row['version']}" if row["version"] != row["dir"] else ""
            # 右侧版本号优先保留：实例名超长时裁名字
            if extra:
                label = clip(label, max(2, w - dwidth(extra)))
            shown = fit(label + extra, w)
            scr.put(x, y, shown, SELECT if selected else 0)

    # ---- 右栏：上框「实例信息」，下框「模组信息」
    def _draw_right(self, pos: dict, ri: int, mh: int) -> None:
        scr = self.scr
        x, w = pos["x_r"] + 2, pos["w_r"] - 4
        if w <= 0:
            return
        y = pos["y"] + 1
        max_y = pos["y"] + ri - 2
        row = self.current()
        if not row:
            scr.put(x, y, clip(text.t("mid.empty"), w), MUTED)
            for i, tip in enumerate((text.t("hint.press_n"), text.t("mid.empty_hint")), 1):
                if y + i <= max_y:
                    scr.put(x, y + i, clip(tip, w), MUTED)
            return
        try:
            self._right_body(x, y, w, max_y, row)
        except Exception as exc:                  # 配置读坏了也要说话，不能留一块空白
            scr.put(x, y, clip(text.tf("err.read_cfg", err=f"{type(exc).__name__}: {exc}"), w), ERR)
        if mh >= 5:
            try:
                self._draw_mods_panel(x, pos["y"] + ri + 1, w,
                                      pos["y"] + ri + mh - 2, row)
            except OSError as exc:
                scr.put(x, pos["y"] + ri + 1, clip(str(exc), w), ERR)

    # ---- 右栏下框：模组清单
    def _panel_mods(self, row: dict | None) -> list[dict]:
        """Mod list of the selected instance, cached by directory mtime -- scanning iterdir every frame is wasteful.
        """
        if not row:
            return []
        d = self.instance_dir(row) / "mods"
        try:
            key = (str(d), d.stat().st_mtime_ns)
        except OSError:
            self._mods_key, self._mods_cache = None, []
            return []
        if key != self._mods_key:
            self._mods_key = key
            self._mods_cache = self._scan_mods(d)
        return self._mods_cache

    def _mods_count(self, row: dict | None) -> str:
        mods = self._panel_mods(row)
        if not mods:
            return ""
        return f"{sum(1 for m in mods if m['enabled'])}/{len(mods)}"

    def _draw_mods_panel(self, x: int, y: int, w: int, max_y: int, row: dict) -> None:
        """Mods box: enabled count plus list; disabled entries get a cross.
        """
        scr = self.scr
        mods = self._panel_mods(row)
        if not mods:
            scr.put(x, y, clip(text.t("mods.none"), w), MUTED)
            if y + 1 <= max_y:
                scr.put(x, y + 1, clip(text.t("mods.open_key"), w), MUTED)
            return
        on = sum(1 for m in mods if m["enabled"])
        scr.put(x, y, clip(text.tf("mods.count", n=on, total=len(mods)), w), MUTED)
        for i, m in enumerate(mods[:max(0, max_y - y)]):
            mark = "· " if m["enabled"] else "× "
            style = 0 if m["enabled"] else MUTED
            scr.put(x, y + 1 + i, clip(mark + m["name"], w), style)

    def _right_body(self, x: int, y: int, w: int, max_y: int, row: dict) -> None:
        """Right column body: info -> JVM -> env -> content -> directory -> log tail.
        """
        info = self._describe(row)
        rows = _Rows(self, x, y, w, max_y)
        self._right_head(rows, info)
        self._right_jvm(rows, info)
        self._right_env(rows, info)
        self._right_content(rows, info)
        self._right_last(rows)
        self._right_dir(rows, info)
        self._right_log(rows, info)

    def _describe(self, row: dict) -> _InstanceView:
        """Compute the fields the right column needs in one pass: instance config, version files, java and memory.

        Cached by (instance, version json mtime/size, instance.json mtime/size, settings stamp):
        a NeoForge version json is a few hundred KB of libraries, and re-parsing it on every
        frame is what made the first screen feel slow.
        """
        inst_dir, ver = row["dir"], row["version"]
        vpath = Paths.versions / ver / f"{ver}.json"
        try:
            st = vpath.stat()
            vkey = (st.st_mtime_ns, st.st_size)
        except OSError:
            vkey = None
        try:
            ist = (Paths.instances / inst_dir / "instance.json").stat()
            ikey = (ist.st_mtime_ns, ist.st_size)
        except OSError:
            ikey = None
        key = (inst_dir, ver, vkey, ikey, self._settings_stamp)
        hit = self._desc.get(key)
        if hit is not None:
            return hit
        game = Paths.instances / inst_dir
        inst = instance_cfg.load(inst_dir)
        cfg = instance_cfg.merged(self.settings, inst_dir)
        has_version = vpath.exists()

        parent = None
        if has_version:
            try:
                parent = json.loads(vpath.read_text("utf-8")).get("inheritsFrom")
            except (OSError, ValueError):
                parent = None                 # JSON 读坏了就当原版，别抛到界面上

        lo, hi = cfg.get("memory_min"), cfg.get("memory_max")
        mem = f"{lo / 1024:.1f}–{hi / 1024:.1f}G" if lo and hi else text.t("word.unset")
        jvm = [str(a) for a in (cfg.get("jvm_args") or [])]
        java, java_style = self._java_hint(
            cfg, self._need_java(ver) if has_version else 0)

        view = _InstanceView(
            name=str(inst.get("name") or inst_dir),
            ver=ver,
            vpath=vpath,
            game=game,
            log=game / "logs" / "latest.log",
            parent=parent,
            jar_ok=self._jar_exists(ver),
            has_version=has_version,
            mem=mem,
            argv=[f"-Xms{lo or 1024}m", f"-Xmx{hi or 3072}m"] + jvm,
            env=cfg.get("env") or {},
            window=f"{cfg.get('width') or 848}×{cfg.get('height') or 480}",
            java=java,
            java_style=java_style,
        )
        self._desc = {key: view}             # 只留最近一条，切换实例时旧的自然丢掉
        return view

    def _right_head(self, rows: _Rows, info: _InstanceView) -> None:
        """Version / name / type / memory / window / java, plus a repair hint when the version is missing.
        """
        if info.has_version:
            base = text.tf("inst.based_on", ver=info.parent) if info.parent else text.t("word.vanilla")
            typ = base + f"  jar{'✓' if info.jar_ok else '✗'}"
            typ_style = OK if info.jar_ok else WARN
        else:                                 # 版本目录没了：多半是改名改坏了
            typ, typ_style = text.t("inst.ver_missing"), ERR

        head = [
            (text.t("word.version"), info.ver, 0 if info.has_version else ERR),
            (text.t("word.name"), info.name, 0),
            (text.t("word.type"), typ, typ_style),
        ]
        # 英文键比中文长，键列宽度按实际文案算，不写死
        kw = max(5, max(dwidth(k) for k, _, _ in head) + 1)
        win_label = text.t("word.window")
        mem_line = f"{info.mem}  {win_label} {info.window}"
        if dwidth(mem_line) > rows.w - kw:    # 窄栏放不下就拆成两行
            head += [(text.t("word.memory"), info.mem, 0), (win_label, info.window, 0)]
        else:
            head += [(text.t("word.memory"), mem_line, 0)]
        head += [("Java", info.java, info.java_style)]
        for key, val, style in head:
            rows.kv(key, val, style, key_w=kw)

        if info.has_version:
            return
        hint = text.t("err.ver_dir")
        for line in _wrap(hint, max(1, rows.w - 2)):
            rows.line(line, MUTED)

    def _right_jvm(self, rows: _Rows, info: _InstanceView) -> None:
        """The exact string that lands on the java command line; collapsed into one line past six rows.
        """
        rows.section(text.t("right.jvm"))
        parts = _pack(info.argv, max(1, rows.w - 1))
        for part in parts[:6]:
            rows.line(part, 0)
        if len(parts) > 6:
            rows.line(text.tf("hint.more_lines", n=len(parts) - 6), MUTED)
        if not info.argv[2:]:                 # argv 前两项是 -Xms/-Xmx，之后才是用户参数
            rows.line(text.t("right.jvm_empty"), MUTED)

    def _right_env(self, rows: _Rows, info: _InstanceView) -> None:
        """Environment variables on one line: a single entry as-is, several summarized by count.
        """
        items = [f"{k}={v}" for k, v in info.env.items()]
        if not items:
            rows.line(text.t("right.env_empty"), MUTED)
        elif len(items) == 1:
            rows.line(f"env  {items[0]}", 0)
        else:
            rows.line(text.tf("right.env_count", n=len(items)), 0)

    def _right_content(self, rows: _Rows, info: _InstanceView) -> None:
        """Saves / mods / resource packs plus log age on one line (no full block left after the split).
        """
        when = (_rel_time(time.time() - info.log.stat().st_mtime)
                if info.log.exists() else text.t("word.none"))
        rows.line(f"{self._count_line(info.game)} · {text.tf('right.log_when', when=when)}",
                  MUTED)

    def _count_line(self, game: Path) -> str:
        """"saves 3 mods 12 packs 2"; missing or unreadable directories count as 0.
        """
        parts = []
        for key, sub in (("right.saves", "saves"), ("right.mods_n", "mods"),
                         ("right.packs", "resourcepacks")):
            try:
                n = sum(1 for p in (game / sub).iterdir() if not p.name.startswith("."))
            except OSError:
                n = 0
            parts.append(text.tf(key, n=n))
        return " ".join(parts)

    def _right_dir(self, rows: _Rows, info: _InstanceView) -> None:
        """Instance directory: home collapsed to ~; keep only the last two segments when it does not fit.
        """
        if rows.max_y - rows.y < 2:       # 只剩最后一行就别挂个光秃秃的标题
            return
        rows.blank()
        rows.section(text.t("word.folder"))
        rel = str(info.game).replace(str(Path.home()), "~")
        if dwidth(rel) > rows.w - 1:
            rel = f"…/{info.game.parent.name}/{info.game.name}"
        for part in wrap(rel, max(1, rows.w - 1))[:2]:
            rows.line(part, MUTED)

    def _right_log(self, rows: _Rows, info: _InstanceView) -> None:
        """Fill the remaining space with the newest log, so the lower half is never empty.
        """
        tail = self._log_tail(info.log, 6)
        if not tail or rows.max_y - rows.y < 3:   # 放不下就整段不画
            return
        rows.blank()
        rows.section(text.t("right.log"))
        for line in tail:
            rows.line(line, MUTED)

    def _log_tail(self, path: Path, n: int = 6) -> list[str]:
        """Log tail cached by (mtime, size); never read the disk every frame.
        """
        try:
            st = path.stat()
        except OSError:
            return []
        key = str(path)
        hit = self._log_cache.get(key)
        if hit and hit[0] == st.st_mtime and hit[1] == st.st_size:
            return hit[2]
        lines: list[str] = []
        try:
            with open(path, "rb") as fh:
                start = max(0, st.st_size - 8192)
                fh.seek(start)
                raw = fh.read().decode("utf-8", "replace")
            parts = [_log_plain(ln) for ln in raw.splitlines() if ln.strip()]
            if start:
                parts = parts[1:]                 # 从中间切的，第一行可能是半截
            lines = parts[-n:]
        except OSError:
            lines = []
        self._log_cache[key] = (st.st_mtime, st.st_size, lines)
        return lines

    # ------------------------------------------------------------ 输入
    def prompt(self, label: str, default: str = "", select: bool = True) -> str | None:
        """Single-line floating input: Enter confirms, ESC cancels; arrows / Home / End / Delete edit by character.
        """
        scr, term = self.scr, self.term
        self._sixel_hide()
        buf, cur = default, len(default)  # buf 是整段文本，cur 是字符索引（不是显示列）
        fresh = bool(default) and select  # 预填整段选中：任意编辑先整段换掉
        term.cursor(True)                 # 输入框要看得见插入点，这里用真光标
        term.cursor_shape(0)              # 用终端自己的光标形状，别改成细竖线（高分屏上几乎看不见）
        size = (0, 0)
        try:
            while True:
                scr.resize()
                h, w = scr.h, max(1, scr.w - 1)
                win_h = 3                          # 单行对话框：顶边 + 输入行 + 底边
                note = text.t("hint.pick_short")
                win_w = min(max(40, dwidth(label) + 6, dwidth(note) + 8), w - 4)
                x0 = (w - win_w) // 2
                y0 = max(1, (h - win_h) // 2)
                if (scr.w, scr.h) != size:       # 背后铺主界面，之后每帧只重画浮窗
                    self.draw()
                    size = (scr.w, scr.h)
                for yy in range(win_h):          # 抹掉上一帧浮窗
                    scr.fill(x0, y0 + yy, win_w)
                self._modal_frame(x0, y0, win_w, win_h,
                                  clip(label, max(4, win_w - 4)), "", TITLE,
                                  sep=False)
                body_x, body_w = x0 + 2, max(0, win_w - 4)
                # 不再画自绘的 ▏：这里开的是真光标，多一根竖线反而像两个插入点
                shown, cur_col = crop_around(buf, cur, body_w)  # 插入点居中裁剪
                scr.put(body_x, y0 + 1, shown, REVERSE if fresh else 0)
                foot = " " + text.t("hint.pick_short") + " "   # 底边留白处嵌入提示，别再单占一行
                if dwidth(foot) <= win_w - 4:
                    scr.put(x0 + max(2, (win_w - dwidth(foot)) // 2), y0 + win_h - 1,
                            foot, MUTED)
                scr.flush()
                term.cursor(True)              # 每帧补一次：任何路径关了光标都在这儿拉回来
                # 整段选中时光标站队尾（跟反色块对齐），否则钉在真实插入点
                term.move(y0 + 1, min(body_x + (dwidth(buf) if fresh else cur_col),
                                      x0 + win_w - 2))
                key = term.key(0.5)
                if key is None:                  # 没按键：顶栏时钟照走
                    self._draw_clock()
                    continue
                if key in (ESC, CTRL_C):
                    return None
                if key in (ENTER, CTRL_D):
                    return buf.strip()
                if key in (LEFT, RIGHT):
                    fresh = False
                    cur = max(0, cur - 1) if key == LEFT else min(len(buf), cur + 1)
                elif key == HOME:
                    fresh, cur = False, 0
                elif key == END:
                    fresh, cur = False, len(buf)
                elif key in (DOWN, UP, PGDN, PGUP):
                    continue
                elif key == BACKSPACE:
                    if fresh:
                        buf, cur, fresh = "", 0, False
                    elif cur:
                        buf, cur = buf[:cur - 1] + buf[cur:], cur - 1
                elif key == DELETE:
                    if fresh:
                        buf, cur, fresh = "", 0, False
                    elif cur < len(buf):
                        buf = buf[:cur] + buf[cur + 1:]
                elif key == "\x15":               # Ctrl-U：删到行首（光标后的留着）
                    buf, cur, fresh = buf[cur:], 0, False
                elif isinstance(key, str) and len(key) == 1 and key.isprintable():
                    if fresh:                      # 预填整段选中，第一个字整段替换
                        buf, cur, fresh = key, 1, False
                    else:                          # 插在光标处，不是追加到末尾
                        buf, cur = buf[:cur] + key + buf[cur:], cur + 1
        finally:
            term.cursor_shape(0)              # 还原终端默认光标
            term.cursor(False)
            self.draw()                       # 关掉浮窗，主界面刷回去
            scr.flush()


    def confirm(self, label: str) -> bool:
        """Modal yes/no dialog: question in the body, a divider above the two buttons,
        [Y] es highlighted on the left, (N) o on the right.

        No timeout: a question that erases itself after three seconds silently answers "no",
        and the one caller that needs an answer (expired token) is the one where guessing hurts.
        """
        scr, term = self.scr, self.term
        self._sixel_hide()
        size = (0, 0)
        yes, no = text.t("btn.yes"), text.t("btn.no")
        try:
            while True:
                scr.resize()
                h, w = scr.h, max(1, scr.w - 1)
                win_w = max(30, min(max(dwidth(label) + 8, dwidth(yes) + dwidth(no) + 10), w - 2))
                body = wrap(label, max(6, win_w - 4)) or [label]
                body_rows = len(body)
                win_h = 1 + body_rows + 1 + 1 + 1   # 顶边 + 正文 + 分隔线 + 按钮行 + 底边
                x0 = max(0, (w - win_w) // 2)
                y0 = max(1, (h - win_h) // 2)
                if (scr.w, scr.h) != size:       # 背后铺主界面，之后每帧只重画浮窗
                    self.draw()
                    size = (scr.w, scr.h)
                for yy in range(win_h):          # 抹掉上一帧浮窗
                    scr.fill(x0, y0 + yy, win_w)
                # 边框
                scr.put(x0, y0, "╭" + "─" * (win_w - 2) + "╮", TITLE)
                for i in range(1, win_h - 1):
                    scr.put(x0, y0 + i, "│", TITLE)
                    scr.put(x0 + win_w - 1, y0 + i, "│", TITLE)
                scr.put(x0, y0 + win_h - 1, "╰" + "─" * (win_w - 2) + "╯", TITLE)
                # 顶边通用标题；问句折行全放正文
                scr.put(x0 + 1, y0, " " + text.t("dialog.confirm") + " ", TITLE)
                for i, line in enumerate(body):
                    scr.put(x0 + 2, y0 + 1 + i, clip(line, win_w - 4), 0)
                # 分隔线 + 底部两个按钮：yes 反白居左，no 普通靠右
                sep_y = y0 + body_rows + 1
                scr.put(x0, sep_y, "├" + "─" * (win_w - 2) + "┤", TITLE)
                btn_y = sep_y + 1
                # 两个按钮中心分别坐在浮窗宽度的 1/4 与 3/4 四等分线上
                yes_w, no_w = dwidth(yes), dwidth(no)
                yes_x = x0 + max(2, win_w // 4 - yes_w // 2)
                no_x = x0 + min(win_w - 2 - no_w, 3 * win_w // 4 - no_w // 2)
                if no_x < yes_x + yes_w + 2:      # 窄窗放不下：退回靠左 / 靠右
                    yes_x, no_x = x0 + 2, x0 + win_w - 2 - no_w
                scr.put(yes_x, btn_y, yes, REVERSE)
                scr.put(no_x, btn_y, no, 0)
                scr.flush()
                term.cursor(False)               # 不需要插入点，光标留着只会闪
                key = term.key(0.5)
                if key is None:                  # 没按键：顶栏时钟照走，问题继续挂着
                    self._draw_clock()
                    continue
                if key in ("y", "Y", ENTER):
                    return True
                if key in ("n", "N", ESC, CTRL_C):
                    return False
        finally:
            self.draw()                          # 关掉浮窗，主界面刷回去
            scr.flush()

    def show_text(self, title: str, body: str) -> None:
        """Full-screen scrolling text; q / ESC returns.
        """
        scr, term = self.scr, self.term
        self._sixel_hide()
        lines = body.splitlines() or [""]
        top = 0
        while True:
            scr.resize()
            scr.clear()
            h, w = scr.h, max(1, scr.w - 1)
            self._box(0, 1, w, max(3, h - 2), title)
            rows = max(1, h - 4)
            for i in range(rows):
                if top + i < len(lines):
                    scr.put(2, 2 + i, fit(_log_plain(lines[top + i]), max(0, w - 4)), 0)
            self.hints(h - 1, w - 1, HINTS_TEXT)
            scr.flush()
            key = term.key()
            max_top = max(0, len(lines) - rows)
            if key in ("q", ESC, CTRL_C):
                return
            if key in (DOWN, "j"):
                top = min(max_top, top + 1)
            elif key in (UP, "k"):
                top = max(0, top - 1)
            elif key == PGDN:
                top = min(max_top, top + rows)
            elif key == PGUP:
                top = max(0, top - rows)

    def external(self, args: list[str], title: str, pause: bool = True) -> int:
        """Suspend the UI and run a child. pause=True waits for Enter at the end; editors return directly.
        """
        self._sixel_hide()               # 像素不跟着 alt screen 走，交终端前先擦干净
        self.term.suspend()
        if pause:
            print(f"\n▶ {title}\n")
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        try:
            rc = subprocess.call([sys.executable, "-m", "wmcl", *args], env=env)
        except KeyboardInterrupt:
            rc = 130
        if pause:
            print("\n" + text.tf("msg.exit_code", rc=rc))
            self._wait_q()
        self.term.resume()
        self.scr.resize()
        self.scr.invalidate()
        return rc

    def _wait_q(self) -> None:
        """After a long task, wait for one q instead of Enter; non-tty falls back to the plain line.
        """
        try:
            if not sys.stdin.isatty():
                raise OSError("not a tty")
            fd = sys.stdin.fileno()
            old = termios.tcgetattr(fd)
            try:
                tty.setcbreak(fd)              # 单字符、不回显
                # 先倒掉启动阶段攒下的输入（启动时敲过的回车、Java 留下的字节），
                # 否则 os.read 立刻返回，"等 q"其实一秒都没等。
                termios.tcflush(fd, termios.TCIFLUSH)
                while True:
                    ch = os.read(fd, 1)
                    # q 是主路径；顺带接受回车 / ESC / Ctrl-C / Ctrl-D，
                    # 免得从别的终端过来的人习惯性敲回车反而卡住。
                    if not ch or ch in (b"q", b"Q", b"\r", b"\n",
                                        b"\x1b", b"\x03", b"\x04"):
                        break
            finally:
                termios.tcsetattr(fd, termios.TCSADRAIN, old)
        except (OSError, ValueError, termios.error):
            try:
                input()
            except EOFError:
                pass

    def capture(self, fn) -> str:
        buf = io.StringIO()
        try:
            with redirect_stdout(buf):
                fn()
        except Exception as exc:
            buf.write(f"\n[error] {type(exc).__name__}: {exc}\n")
        return buf.getvalue()

    # ------------------------------------------------------------ 动作
    def act_launch(self) -> None:
        row = self.current()
        if not row:
            return self.toast(text.t("err.no_instance"))
        # 没有已验证所有权的账号就别调起子进程了，省得挂起终端再报错。
        acct = auth.active_account()
        if acct is None:
            return self.toast(text.t("err.login_to_launch") + " · L")
        # 令牌已过期又续不了（没 refresh_token / 没 client_id）：先在界面里重登，
        # 别等启动到一半把「sign in again」报在日志页里，再让用户自己按 L
        if auth.token_remaining(acct) <= 0 and not auth.can_renew(acct):
            if not self.confirm(text.t("confirm.relogin")):
                return self.toast(text.t("err.login_to_launch") + " · L")
            if not self.relogin():
                return
        # 日志一律由 logpipe 接管，界面不挂起
        self.start_game(row)

    # ------------------------------------------------------------ 内联登录
    def open_login_flow(self) -> bool:
        """Start the device-code flow in a background thread; the modal shows progress without suspending the UI.

        The old route suspended the TUI and ran `wmcl login` as a CLI child; this keeps the
        whole flow inside the alternate screen, so the user never types a shell command.
        """
        try:
            client_id, _ = auth.resolve_client_id()   # login 与 launch 用同一个 id
        except auth.MissingClientId:
            self.toast(text.t("err.need_client_id"))
            return False
        self._sixel_hide()                  # 登录浮窗会盖住左栏，别让旧头像从弹窗里透出来
        self._modal = "login"
        self._login_dc = None
        self._login_progress = []
        self._login_result = None
        self._login_error = None
        self._login_done_at = None
        self._need_frame = True
        try:
            dc = auth.request_device_code(client_id)
        except (auth.AuthError, OSError) as exc:
            self._login_error = f"{type(exc).__name__}: {exc}"
            return True
        self._login_dc = dc
        uri = dc.get("verification_uri_complete") or dc.get("verification_uri") or ""
        code = dc.get("user_code") or ""
        auth.open_browser(uri)
        auth.copy_to_clipboard(code)

        def _run() -> None:
            # 复用这里请求到的同一个 dc：不再调 login() 二次申请设备码、二次开浏览器，
            # 否则弹窗显示的码和轮询会话对不上，授权完也一直停在 waiting。
            try:
                self._login_result = auth.complete_signin(client_id, self._login_dc,
                                                         out=self._login_progress.append)
            except auth.AuthError as exc:
                self._login_error = str(exc)
            except Exception as exc:                # 网络/解析/未预期的异常都落进弹窗，别让线程静默死掉
                self._login_error = f"{type(exc).__name__}: {exc}"

        self._login_task = threading.Thread(target=_run, daemon=True, name="wmcl-login")
        self._login_task.start()
        return True

    def _login_flow_done(self) -> bool:
        # 两种结束态：后台线程跑完；或入口就失败（error 已落、task 仍是 None）。
        if self._login_result is not None or self._login_error is not None:
            return True
        return self._login_task is not None and not self._login_task.is_alive()

    def _close_login_flow(self) -> None:
        self._modal = None
        self._login_task = None
        self._login_dc = None
        self._login_progress = []
        self._need_relogin = False
        self._relogin_asked = False
        self._relogin_relaunch = False
        self._login_done_at = None
        self._need_frame = True
        self.refresh()

    def _auto_close_login(self, now: float) -> None:
        """Flow finished: let the result linger, then dismiss the modal on its own.

        A success vanishes after a short beat; a failure stays long enough to read the
        reason. Any key still closes it immediately (see _on_key_login_modal). When the
        re-sign-in was triggered by a rejected token, a success relaunches the instance.
        """
        if self._modal != "login" or not self._login_flow_done():
            return
        if self._login_done_at is None:
            self._login_done_at = now
            return
        dwell = 1.2 if self._login_result else 3.0
        if now - self._login_done_at >= dwell:
            ok = self._login_result is not None
            relaunch = ok and self._relogin_relaunch
            self._close_login_flow()
            self.toast(text.t("msg.signed_in") if ok else text.t("err.login_failed"))
            if relaunch:
                row = self.current()
                if row:
                    self.start_game(row)

    def relogin(self) -> bool:
        """Blocking re-sign-in used by act_launch: open the inline flow, wait for the thread, report success.

        A failed or cancelled flow leaves the account untouched, so the caller stops instead of
        launching with a dead token.
        """
        if not self.open_login_flow():
            return False
        while self._login_task is not None and self._login_task.is_alive():
            time.sleep(0.1)
            self._draw_login_modal()
            self._flush()
        ok = self._login_result is not None
        self._close_login_flow()
        self.toast(text.t("msg.signed_in") if ok else text.t("err.login_failed"))
        return ok

    def _on_key_login_modal(self, key: str) -> bool:
        """Modal keys: cancel while waiting; any key dismisses after the flow finished."""
        done = self._login_flow_done()
        if done:
            self._close_login_flow()
            return True
        if key in (ESC, "q", "n", "N"):
            # 线程留着自己收尾：账号不刷新，弹窗关掉。取消不算失败提示。
            self._close_login_flow()
        return True

    def _draw_login_modal(self) -> None:
        """Overlay the sign-in dialog on top of the current view; thread progress feeds it."""
        scr, term = self.scr, self.term
        h, w = scr.h, max(1, scr.w - 1)
        dc = self._login_dc or {}
        uri = dc.get("verification_uri_complete") or dc.get("verification_uri") or ""
        code = dc.get("user_code") or ""
        body = [text.t("login.browser")]
        if uri:
            body.append(uri)
        if code:
            body.append(text.tf("login.code", code=code))
        body.append("")
        for line in self._login_progress[-2:]:
            body.append(line)
        done = self._login_flow_done()
        if self._login_result:
            body.append(text.tf("login.done", name=self._login_result.get("name", "")))
        elif self._login_error:
            body.append(self._login_error)
        elif done:
            body.append(text.t("err.login_failed"))
        else:
            body.append(text.t("login.waiting"))

        win_w = min(max(46, dwidth(uri) + 6), w - 4)
        win_h = len(body) + 2
        x0 = max(0, (w - win_w) // 2)
        y0 = max(1, (h - win_h) // 2)
        scr.fill_rect(x0, y0, win_w, win_h)
        self._modal_frame(x0, y0, win_w, win_h,
                          text.t("login.title"), "", TITLE, sep=False)
        for i, line in enumerate(body):
            style = OK if self._login_result else (WARN if self._login_error else 0)
            scr.put(x0 + 2, y0 + 1 + i, clip(line, win_w - 4), style)
        foot = " " + (text.t("login.continue") if done else text.t("login.esc")) + " "
        if dwidth(foot) <= win_w - 4:
            scr.put(x0 + max(2, (win_w - dwidth(foot)) // 2), y0 + win_h - 1, foot, MUTED)

    def start_game(self, row: dict) -> None:
        """Launch the game in the background with its log buffered; the UI never suspends and g opens the view.
        """
        if self.game is not None and self.game.alive:
            return self.toast(text.t("msg.game_running"))
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        env["WMCL_TUI"] = "1"              # 子进程知道自己挂在 TUI 里：失败提示引导按 L，而不是敲命令
        argv = [sys.executable, "-m", "wmcl", "launch", str(row["dir"])]
        try:
            self.game = logpipe.GameLog(argv, env=env, cwd=ROOT,
                                        label=str(row["dir"]))
        except OSError as exc:
            return self.toast(text.tf("err.open", err=exc))
        self._game_rev, self._game_done = 0, False
        self._set_log_source(self.game)
        self.push("log")

    def pick(self, title: str, items: list, note: str = "", start: int = 0) -> str | None:
        """Full-screen list picker: type to filter, arrows to move, Enter to accept, Esc to cancel.
        """
        scr, term = self.scr, self.term
        self._sixel_hide()
        labels = [it[0] if isinstance(it, tuple) else it for it in items]
        values = [it[1] if isinstance(it, tuple) else it for it in items]
        sel = max(0, min(start, len(items) - 1)) if items else 0
        top, filt = 0, ""
        term.cursor(True)                # 过滤输入用真光标，每帧钉到文本末尾
        term.cursor_shape(0)
        size = (0, 0)                    # 已经铺好主界面的尺寸；0,0 表示还没铺
        try:
            while True:
                scr.resize()
                h, w = scr.h, max(1, scr.w - 1)
                view = [(labels[i], values[i]) for i in range(len(items))
                        if not filt or filt.lower() in labels[i].lower()]
                sel = max(0, min(sel, len(view) - 1)) if view else 0

                # 屏幕够大就浮一层居中弹窗，叠在主界面上；太小才退回全屏列表
                modal = w >= 60 and h >= 16
                if modal:
                    if (scr.w, scr.h) != size:   # 背后先铺主界面，之后每帧只重画浮窗
                        self.draw()
                        size = (scr.w, scr.h)
                    win_w = min(40, w - 4)          # 40 列够放版本 id，再宽就是留白
                    win_h = min(h - 4, 17)          # 高度固定：跟着条目数变会抖、也会留残影
                    x0 = (w - win_w) // 2
                    y0 = max(1, (h - win_h) // 2)
                    for yy in range(win_h):                  # 抹掉上一帧浮窗，露出主界面
                        scr.fill(x0, y0 + yy, win_w)

                else:
                    scr.clear()
                    x0, y0, win_w, win_h = 0, 1, w, max(3, h - 2)
                rows = max(1, win_h - 5)
                if sel < top:
                    top = sel
                elif sel >= top + rows:
                    top = sel - rows + 1
                top = max(0, min(top, max(0, len(view) - rows)))

                self._modal_frame(x0, y0, win_w, win_h, title, note, TITLE if modal else MUTED)

                body_x, body_w = x0 + 2, max(0, win_w - 4)
                shown = tail_fit(filt, body_w)
                scr.put(body_x, y0 + 1, shown if filt else tail_fit(text.t("pick.filter"), body_w),
                        LABEL if filt else MUTED)   # 空过滤时显示灰色占位，光标仍停在最左

                for r in range(rows):
                    i = top + r
                    if i >= len(view):
                        break
                    scr.put(body_x, y0 + 3 + r,
                            fit(("▸ " if i == sel else "  ") + view[i][0], body_w),
                            SELECT if i == sel else 0)
                if not view:
                    scr.put(body_x, y0 + 3, clip(" " + text.tf("pick.no_match", q=filt),
                                                 body_w), WARN)

                foot = text.t("hint.pick")
                cnt = f"{sel + 1}/{len(view)}" if view else "0/0"
                line = f" {foot}   {cnt} "
                scr.put(x0 + max(1, (win_w - dwidth(line)) // 2), y0 + win_h - 1,
                        clip(line, max(1, win_w - 2)), MUTED)
                scr.flush()
                term.cursor(True)              # 每帧补一次：任何路径关了光标都在这儿拉回来
                # 空过滤时占位灰字只是提示，真光标仍钉在输入行最左；有字时跟到末尾
                cur_col = 0 if not filt else dwidth(shown)
                term.move(y0 + 1, min(body_x + cur_col, x0 + win_w - 2))
                key = term.key(0.5)
                if key is None:                 # 没按键：顺手把顶栏时钟走一格
                    if modal:
                        self._draw_clock()
                    continue
                if key in (ESC, CTRL_C):
                    return None
                if key in (ENTER, CTRL_D):
                    if view:
                        return view[sel][1]
                    return filt.strip() or None
                if key == BACKSPACE:
                    filt = filt[:-1]
                elif key == "\x15":                      # Ctrl-U
                    filt = ""
                elif key == DOWN:
                    sel = min(sel + 1, max(0, len(view) - 1))
                elif key == UP:
                    sel = max(0, sel - 1)
                elif key == PGDN:
                    sel = min(max(0, len(view) - 1), sel + rows)
                elif key == PGUP:
                    sel = max(0, sel - rows)
                elif isinstance(key, str) and len(key) == 1 and key.isprintable():
                    filt += key                            # 直接打字就是过滤
                    sel, top = 0, 0
        finally:
            term.cursor_shape(0)
            term.cursor(False)
            self.draw()                  # 关掉浮窗：把主界面刷回去，别留残影
            scr.flush()

    def _warm_manifest(self) -> None:
        """Fetch the version manifest at startup: by the time the user presses N it is usually ready.
        """
        def work() -> None:
            try:
                self.meta.manifest()
                if self.meta.stale:
                    self.meta.refresh_manifest()
            except Exception:
                pass                      # 没网就留到按 N 时再试一次

        threading.Thread(target=work, name="wmcl-manifest", daemon=True).start()

    def _flash(self, text: str) -> None:
        """Paint a message first, then do the possibly blocking work -- never leave a dead blank screen.
        """
        self.toast(text)
        self.draw()
        self.scr.flush()

    def _version_choices(self) -> list[tuple[str, str]]:
        """Version table for the dropdown: installed ones first (with a check), then remote releases.
        """
        installed: list[str] = []
        try:
            installed = [row["id"] for row in self.meta.installed()]
        except Exception:
            installed = []
        seen = set(installed)
        out: list[tuple[str, str]] = [(f"✓ {vid}", vid) for vid in sorted(installed, reverse=True)]
        try:
            for v in self.meta.release_versions():
                vid = v.get("id")
                if vid and vid not in seen:
                    out.append((vid, vid))
        except Exception:
            pass                                      # 没网就只剩已装的，还能手输
        return out

    def act_new(self) -> None:
        """N: one wizard, start to finish. game version -> loader -> loader version -> name -> install -> place.
        """
        cur = self.current() or {}
        mc = self._pick_mc(cur)
        if not mc:
            return self.toast(text.t("msg.new_cancel"))
        kind = self._pick_loader()
        if not kind:
            return self.toast(text.t("msg.new_cancel"))

        loader = None
        if kind != "vanilla":
            loader = self._pick_loader_version(kind, mc)
            if loader is None:
                return self.toast(text.t("msg.new_cancel"))

        default = self._default_name(mc, kind, loader)
        inst_name = self.prompt(text.tf("prompt.new_inst", name=default), default)
        if inst_name is None:
            return self.toast(text.t("msg.new_cancel"))
        inst_name = inst_name.strip() or default

        argv, what = self._install_cmd(mc, kind, loader)
        before = self._version_names()
        rc = self.external(argv, text.tf("msg.installing", what=what))
        self.refresh()
        if rc != 0:
            return self.toast(text.tf("err.install", rc=rc))
        self._after_install(before, inst_name)

    def _pick_mc(self, cur: dict) -> str | None:
        """Step one: pick the game version. Type it manually when the list is unavailable; None cancels.
        """
        if not self.meta.has_manifest:        # 冷启动首次：先给句话再等网络
            self._flash(text.t("msg.fetching_versions"))
        choices = self._version_choices()
        if not choices:
            self.toast(text.t("err.no_manifest"))
            return self.prompt(text.t("prompt.version_id"), cur.get("version") or "") or None
        start = next((i for i, (_, val) in enumerate(choices)
                      if val == cur.get("version")), 0)
        return self.pick(text.t("pick.choose_version"), choices, start=start) or None

    def _pick_loader(self) -> str | None:
        """Step two: install a mod loader or not.
        """
        return self.pick(text.t("word.loader"),
                         [(text.t(label), kind) for label, kind in _LOADERS],
                         text.t("hint.loader_mods"))

    def _pick_loader_version(self, kind: str, mc: str) -> str | None:
        """Step three: loader version. Manual input when the list is unavailable; empty means latest.
        """
        name = "Fabric" if kind == "fabric" else "NeoForge"
        items: list[tuple[str, str]] = []
        try:
            if kind == "fabric":
                for d in self.meta.fabric_loaders(mc):
                    lv = (d.get("loader") or {}).get("version")
                    if lv:
                        mark = "  stable" if (d.get("loader") or {}).get("stable") else ""
                        items.append((lv + mark, lv))
            else:
                for d in reversed(self.meta.neoforge_versions(mc)):
                    lv = d.get("version")
                    if lv:
                        items.append((lv, lv))
        except Exception:
            items = []                        # 网络出问题就退回手输，别中断向导

        title = text.tf("pick.loader_version", loader=name)
        if items:
            v = self.pick(title, items, text.tf("hint.enter_latest", latest=items[0][1]))
        else:
            v = self.prompt(title, "latest")
        if v is None:
            return None
        return v.strip() or "latest"          # 直接回车 = 最新

    def _default_name(self, mc: str, kind: str, loader: str | None) -> str:
        """Default instance name: the version for vanilla, a prefixed form for loaders.
        """
        if kind == "vanilla":
            return mc
        if kind == "fabric":
            return f"fabric-{mc}"
        if loader and loader != "latest":
            return f"neoforge-{loader}"
        return f"neoforge-{mc}"

    def _install_cmd(self, mc: str, kind: str, loader: str | None) -> tuple[list[str], str]:
        """Translate the wizard choices into CLI flags and build the human-readable summary.
        """
        if kind == "vanilla":
            return ["install", mc], mc
        if kind == "fabric":
            extra = [] if loader == "latest" else [loader or "latest"]
            return ["fabric", mc, *extra], f"Fabric {loader or 'latest'} · {mc}"
        extra = [] if loader == "latest" else [loader or "latest"]
        return ["neoforge", mc, *extra], f"NeoForge {loader or 'latest'} · {mc}"

    def _version_names(self) -> set[str]:
        """Installed version directory names; empty when versions/ does not exist yet.
        """
        try:
            return {p.name for p in Paths.versions.iterdir()}
        except OSError:
            return set()

    def _after_install(self, before: set[str], inst_name: str) -> None:
        """Place the finished install: the installer creates the instance dir itself, so rename again if the user changed the name.
        """
        # 只认这次新出现、而且真建了 instances/<x>/instance.json 的版本：
        # 装加载器时原版只是底座，不该被当成「这次新建的实例」
        fresh = [v for v in sorted(self._version_names() - before)
                 if instance_cfg.path(v).exists()]
        auto = fresh[-1] if fresh else None       # 安装脚本自动建的实例目录
        if auto and inst_name != auto:
            try:
                p = instance_cfg.rename(auto, inst_name)
                self.refresh()
                self._focus(p.name)
                return self.toast(text.tf("msg.installed", name=p.name))
            except (FileExistsError, ValueError, OSError) as exc:
                self.refresh()
                self._focus(auto)
                return self.toast(text.tf("msg.installed", name=auto) + f" — {exc}")
        if auto:
            self._focus(auto)
        self.toast(text.tf("msg.installed", name=auto or inst_name))

    def act_delete(self) -> None:
        row = self.current()
        if not row:
            return self.toast(text.t("err.nothing_to_delete"))
        mb = instance_cfg.size_of(row["dir"]) / 1024 / 1024
        if not self.confirm(text.tf("confirm.delete", name=row["dir"], mb=mb)):
            return self.toast(text.t("msg.delete_cancel"))
        try:
            instance_cfg.remove(row["dir"])
        except OSError as exc:
            return self.toast(text.tf("err.delete", err=exc))
        self.refresh()
        self.toast(text.tf("msg.deleted", name=row["dir"]))

    def act_clone(self) -> None:
        """C: copy the whole directory, name pre-filled as <name>-copy and editable.
        """
        row = self.current()
        if not row:
            return self.toast(text.t("err.nothing_to_copy"))
        mb = instance_cfg.size_of(row["dir"]) / 1024 / 1024
        if mb > 1024 and not self.confirm(text.tf("confirm.copy_big", gb=mb / 1024)):
            return self.toast(text.t("msg.copy_cancel"))
        default = row["dir"] + "-copy"
        name = self.prompt(text.t("prompt.inst_name"), default)
        if name is None:
            return self.toast(text.t("msg.copy_cancel"))
        self.toast(text.t("msg.copying"))
        self.draw()
        self.scr.flush()
        try:
            p = instance_cfg.clone(row["dir"], name or default)
        except (FileNotFoundError, FileExistsError, ValueError, OSError) as exc:
            return self.toast(text.tf("err.copy", err=exc))
        self.refresh()
        self._focus(p.name)
        self.toast(text.tf("msg.copied", name=p.name))

    def act_rename(self) -> None:
        """r: rename the instance, moving both the directory and instance.json.
        """
        row = self.current()
        if not row:
            return self.toast(text.t("err.nothing_to_rename"))
        new = self.prompt(text.t("prompt.rename_inst"), row["dir"])
        if not new or new == row["dir"]:
            return self.toast(text.t("msg.name_same"))
        try:
            p = instance_cfg.rename(row["dir"], new)
        except (FileNotFoundError, FileExistsError, ValueError, OSError) as exc:
            return self.toast(text.tf("err.rename", err=exc))
        self.refresh()
        self._focus(p.name)
        ver = instance_cfg.version_of(p.name)
        if not (Paths.versions / ver / f"{ver}.json").exists():
            return self.toast(text.tf("msg.renamed_no_ver", name=p.name))
        self.toast(text.tf("msg.renamed", name=p.name))

    def act_verify(self) -> None:
        """V: ask the server to confirm the current token, exposing hand-edited accounts.json.
        """
        acc = auth.active_account()
        if not acc:
            return self.toast(text.t("err.login_first"))
        self.toast(text.t("msg.verifying"))
        try:
            acc, state = auth.verify_account(acc, force=True, out=lambda m: None)
        except auth.AuthError as exc:
            self.refresh()
            return self.toast(str(exc).splitlines()[0])
        self.refresh()
        self.toast(text.t("msg.verified") if state != "offline"
                   else text.t("msg.offline"))

    def act_edit(self) -> None:
        """E: edit the instance.json of the selected instance.
        """
        row = self.current()
        if not row:
            return self.toast(text.t("err.nothing_to_edit"))
        if not self._editor():
            return self.toast(text.t("hint.set_editor"))
        self.external(["instance", "edit", row["dir"]],
                      text.tf("act.edit", name=f"{row['dir']}/instance.json"), pause=False)
        self.refresh()
        self.toast(text.tf("msg.read_back", name=f"{row['dir']}/instance.json"))

    def act_settings(self) -> None:
        """e: edit the global settings.json.
        """
        if not self._editor():
            return self.toast(text.t("hint.set_editor"))
        self.external(["settings", "edit"], text.t("act.edit_settings"), pause=False)
        self.refresh()
        self.toast(text.t("msg.settings_reloaded"))

    @staticmethod
    def _editor() -> bool:
        return bool(os.environ.get("EDITOR") or os.environ.get("VISUAL"))

    def _focus(self, name: str) -> None:
        for i, r in enumerate(self.instances):
            if r["dir"] == name:
                self.sel = i
                return

    def act_accounts(self) -> None:
        scr, term = self.scr, self.term
        note = text.t("hint.tabs")
        while True:
            scr.resize()
            scr.clear()
            h, w = scr.h, max(1, scr.w - 1)
            self._box(0, 1, w, max(3, h - 2), text.t("word.account"))
            store = auth.load_store()
            rows = store["accounts"]
            for i, a in enumerate(rows[: max(0, h - 5)]):
                mark = "*" if a["uuid"] == store.get("active") else " "
                txt = f"{i + 1}. {mark} {a['name']}  {auth.token_state(a)}"
                style = REVERSE if a["uuid"] == store.get("active") else 0
                scr.put(2, 2 + i, clip(txt, max(0, w - 4)), style)
            if not rows:
                scr.put(2, 2, text.t("acct.hint_login"), MUTED)
            scr.put(1, h - 1, fit(" " + note, w - 1), MUTED)
            scr.flush()
            key = term.key(1.0)
            if key is None:
                continue
            if key in ("q", "Q", ESC, CTRL_C):
                return
            if isinstance(key, str) and key.isdigit():
                n = int(key)
                if 1 <= n <= len(rows):
                    auth.set_active(rows[n - 1]["uuid"])
                    note = text.tf("msg.switched", name=rows[n - 1]["name"])

    def act_doctor(self) -> None:
        row = self.current()
        vid = row["dir"] if row else None
        from .doctor import run as run_doctor
        out = self.capture(lambda: run_doctor(vid, self.meta, self.settings))
        title = text.tf("msg.doctor", name=vid) if vid else text.t("act.doctor")
        self.show_text(title, out)

    def act_crash(self) -> None:
        row = self.current()
        path, kind = crash_mod.find_log(row["dir"] if row else None)
        if not path:
            return self.toast(text.t("right.no_log"))
        buf = io.StringIO()
        with redirect_stdout(buf):
            crash_mod.summarize(path, kind)
        self.show_text(text.tf("act.crash", name=path.parent.parent.name), buf.getvalue())

    # ------------------------------------------------------------ 主循环
    # ------------------------------------------------------------ 主循环
    def run(self) -> int:
        self.term.enter()
        self._init_sixel()               # 要在读键循环之前问格宽，否则响应会被当成按键吞掉
        clean = False
        try:
            last, sec = 0.0, -1
            self._need_frame = True
            while True:
                self.scr.resize()
                self._watch_theme()
                self._pump_game()
                alive = bool(self.game and self.game.alive)
                now = time.time()
                tick = int(now) != sec
                # 整屏 draw() 一次 ~2.4 ms，只有真的变了才做：按键、脏标志、窗口重排、
                # 登录弹窗（它叠在整屏之上，必须每帧重铺底）、游戏在跑（顶栏有活性要更新）。
                # 原来空闲时靠 "now - last >= 1.0" 每秒整屏重画一遍，其实唯一会变的就是
                # 顶栏那个秒数——顺带还把头像行标记成「重画过」，sixel 那层像素每秒重发一次。
                full = (self._need_frame or self.scr.dirty or self._modal == "login"
                        or (alive and now - last >= 0.15)
                        or now - last >= 5.0)      # 兜底：外部程序把屏写花了，最多 5 秒自愈
                if full:
                    self.draw()
                    if self._modal == "login":
                        self._draw_login_modal()
                    self._flush()
                    last = now
                    self._need_frame = False
                elif tick:
                    # 空闲的每秒只重画顶栏右侧那一段时钟（~0.05 ms）；头像行没被动过，
                    # _sixel_after 也就不会重发 DCS。
                    self._draw_clock()
                    self._flush()
                    last = now
                if tick:
                    sec = int(now)
                self._auto_close_login(now)
                # 有子进程在吐日志就勤快点收；没有就 0.5s 醒一次，别空转
                key = self.term.key(0.15 if alive else 0.5)
                if key is not None:
                    self._need_frame = True
                    if not self._on_key(key):
                        clean = True
                        return 0
        finally:
            # 游戏进程独立于启动器：q 退出界面不等于关游戏，这里不 terminate，
            # 只把管道读端关掉（Java 对 EPIPE 是静默的，游戏照常跑）。
            if self.game is not None:
                try:
                    if self.game.proc.stdout:
                        self.game.proc.stdout.close()
                except Exception:
                    pass
            # 正常退出清屏；异常退出把 traceback 留在屏幕上，别擦掉
            self.term.leave(
                clear=clean and bool(config.load_settings().get("clear_on_exit", True)))

    def _on_key(self, key: str) -> bool:
        """Handle one key press; False means quit the program.
        """
        if key == CTRL_C:
            return False
        if self._modal == "login":
            return self._on_key_login_modal(key)
        view = self.view()
        if view == "log":
            return self._on_key_log(key)
        if view == "mods":
            return self._on_key_mods(key)
        return self._on_key_main(key)

    def _on_key_log(self, key: str) -> bool:
        """Log view: scroll by display row, page, f to follow, h back."""
        g = self._logsrc or self.game
        if key in ("h", ESC):
            return self.back()
        if key == "q":
            return False                      # 和主界面一致：q 退出程序
        if key == "L":
            # 启动报「sign in again」时就地重登，流程全在 TUI 内完成
            self.open_login_flow()
            return True
        if not g:
            return True
        width = max(1, self.scr.w - 4)
        budget = max(1, self._log_h)
        page = max(1, budget - 1)
        if key == "f":
            if self.log_follow:
                self.log_follow = False
                self.log_line, self.log_seg = self._log_back_position(g, width, budget)
            else:
                self.log_follow = True
        elif key in (UP, "k"):
            self._log_move(g, width, -1, budget)
        elif key in (DOWN, "j"):
            self._log_move(g, width, 1, budget)
        elif key == PGUP:
            self._log_move(g, width, -page, budget)
        elif key == PGDN:
            self._log_move(g, width, page, budget)
        elif key == HOME:
            self.log_follow = False
            self.log_line, self.log_seg = 0, 0
        elif key == END:
            self.log_follow = True
            self.log_line, self.log_seg = self._log_back_position(g, width, budget)
        self.scr.invalidate()
        return True

    def _on_key_mods(self, key: str) -> bool:
        """Mod list: j/k moves, space or D toggles, h goes up one level.
        """
        if key in ("h", ESC):
            return self.back()               # 栈底再按 h 就退出
        total = len(self.mods)
        if key in (DOWN, "j"):
            self.mod_sel = min(self.mod_sel + 1, max(0, total - 1))
        elif key in (UP, "k"):
            self.mod_sel = max(0, self.mod_sel - 1)
        elif key == HOME:
            self.mod_sel = 0
        elif key == END:
            self.mod_sel = max(0, total - 1)
        elif key in (" ", "D"):
            self.act_mod_toggle()
        elif key in ("l", ENTER):
            self.open_dir(self.mods_dir)
        elif key == "q":
            return False
        return True

    def _on_key_main(self, key: str) -> bool:
        """Main screen: navigation keys handle themselves, everything else goes through _MAIN_KEYS.
        """
        if key in ("q", ESC):
            return False
        if key in (DOWN, "j", UP, "k", HOME, END, PGUP, PGDN):
            self._move_sel(key)
            return True
        action = _MAIN_KEYS.get(key)
        if action:
            getattr(self, action)()
        return True

    def _move_sel(self, key: str) -> None:
        """Move the selected instance up or down; PgUp/PgDn jump one screen.
        """
        last = max(0, len(self.instances) - 1)
        page = max(1, self.layout()["body_h"] - 1)
        if key in (DOWN, "j"):
            self.sel = min(self.sel + 1, last)
        elif key in (UP, "k"):
            self.sel = max(0, self.sel - 1)
        elif key == HOME:
            self.sel = 0
        elif key == END:
            self.sel = last
        elif key == PGUP:
            self.sel = max(0, self.sel - page)
        elif key == PGDN:
            self.sel = min(last, self.sel + page)

    # 键位表里这几项不直接对应 act_*，包一层让表保持纯数据
    def _open_log(self) -> None:
        """g: open the log of the selected instance -- live when it is running, else latest.log.

        Reading the file when nothing runs means a crashed or finished session can still be
        read from the UI without going to the editor or `tail`.
        """
        row = self.current()
        if not row:
            return self.toast(text.t("err.no_instance"))
        name = str(row["dir"])
        if self.game is not None and self.game.label == name:
            src = self.game
        else:
            path = Paths.instances / name / "logs" / "latest.log"
            if not path.exists():
                return self.toast(text.tf("msg.no_instance_log", name=name))
            try:
                src = tailfile.TailLog(path, name)
            except OSError:
                return self.toast(text.tf("msg.no_instance_log", name=name))
        if src.count() == 0:
            return self.toast(text.tf("msg.log_empty", name=name))
        self._set_log_source(src)
        self.push("log")

    # 日志里出现这些片段，就说明当前账号在服务端不认 / 续不了，需要重登
    _TOKEN_BAD = ("token rejected by the server", "account token unusable",
                  "sign in again", "token expired and there is no refresh_token",
                  "account has no token")

    def _scan_relogin(self, g) -> None:
        """Look at the last dozen lines for an account-rejection message; set _need_relogin."""
        if g is None:
            return
        try:
            lines = [g.line(i).lower() for i in range(max(0, g.count() - 12), g.count())]
        except Exception:
            return
        if any(mark in s for s in lines for mark in self._TOKEN_BAD):
            self._need_relogin = True

    def _set_log_source(self, src) -> None:
        """Point the log view at another source and reset its scroll position."""
        self._logsrc = src
        self.log_line, self.log_seg = 0, 0
        self.log_follow = True
        self._log_segs.clear()
        self._log_sty.clear()
        self._log_base = getattr(src, "base", 0)
        self._scan_relogin(src)

    def _login(self) -> None:
        """L: open the inline sign-in flow, then refresh account info.
        """
        self.open_login_flow()
        self.refresh()

    def _open_instance_dir(self) -> None:
        self.open_dir(self.instance_dir())

    def _already_home(self) -> None:
        self.toast(text.t("msg.at_main"))

    def _reload(self) -> None:
        """Ctrl-R: rescan instances, so manual edits on disk show up too.
        """
        self.refresh()
        self.toast(text.t("msg.refreshed"))


def main() -> int:
    if not sys.stdout.isatty() or not sys.stdin.isatty():
        print(text.t("err.not_tty"))
        print(text.t("err.need_tty_hint"))
        return 2
    return TUI().run()


if __name__ == "__main__":
    raise SystemExit(main())
