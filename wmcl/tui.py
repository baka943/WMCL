# SPDX-License-Identifier: GPL-3.0-or-later

"""WMCL 终端界面：自绘 ANSI 三栏布局（不依赖 curses）。

布局（btop 风格，三块带标题的框）
    ╭ 用户 ──────────╮ ╭ 实例 ──────╮ ╭ 配置 ─────────╮
    │ ▀▀▀▀▀▀▀▀        │ │ ▸ 生存服   │ │ 版本 / 内存 …  │
    │ Steve           │ │   测试服   │ │ JVM 参数预览   │
    ╰────────────────╯ ╰────────────╯ ╰───────────────╯

左栏上下排：头像在上（8 列 × 4 行，半块字符上下双色），账号信息在下。
正版账号取玩家皮肤正脸；离线账号用固定的紫黑棋盘格，不联网。
文案只有英文，集中在 text.py；界面不提供语言切换。

长任务（安装 / 启动 / 体检 / 改配置）把终端交还给子进程，编辑器退出后
直接回到界面；启动这类长任务退出后按一个 q 回来。

按键
    ↑↓ / jk   选择实例          ⏎   启动      l 打开实例目录（yazi/ranger/lf/mc）
    m 模组列表    h 返回上一级
    N 新建实例（选版本 → 选加载器 → 选加载器版本）
    e 全局设置   E 实例配置   r 改名   C 复制   D 删除
    a 账号   L 登录   d 体检   c 崩溃   Ctrl-R 刷新   q 退出
"""
from __future__ import annotations

import io
import json
import os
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

from . import __version__, auth, config, crash as crash_mod, instance as instance_cfg, java as java_mod, skin, text
from .ansi import (BACKSPACE, CTRL_C, CTRL_D, CTRL_R, DELETE, DOWN, END, ENTER, ERR, ESC, HOME,
                   LABEL, LEFT, MUTED, OK, PGDN, PGUP, REVERSE, RIGHT, TITLE, UP, WARN,
                   Screen, Term, clip, crop_around, dwidth, fit, rgb, tail_fit, wrap)
from . import ansi, theme
from .config import Paths
from .doctor import run as run_doctor
from .meta import Meta
from .net import Downloader

ROOT = Path(__file__).resolve().parent.parent
MIN_W, MIN_H = 56, 14


def _resync_styles() -> None:
    """主题换了：把本模块 import 进来的样式常量按 ansi 里的新配色重绑一遍。

    样式是整数（ANSI 转义串在 ansi 里查表），所以换配色不用重画逻辑，
    重新绑一下名字就行——但必须让每个引用点都重新取一次，故走 globals()。
    """
    g = globals()
    for name in ("TITLE", "OK", "WARN", "ERR", "MUTED", "LABEL"):
        g[name] = getattr(ansi, name)

# 底栏快捷键：一段一个（键, 说明），键名用标题色高亮、说明灰字，跟 btop 一样。
# 顺序就是优先级——装不下时从尾巴上砍，窄屏不会只剩半截读不懂的词。
HINTS_MAIN = (
    ("↑↓", "act.select"), ("⏎", "act.launch_short"), ("q", "act.quit"), ("N", "act.new"),
    ("l", "act.dir"), ("m", "act.mods"), ("r", "act.rename"), ("D", "act.delete"),
    ("C", "act.copy"), ("e", "act.globals"), ("E", "act.config"),
    ("a", "act.account"), ("L", "act.login_short"),
)
def hint_runs(items, width: int, sep: int = 2) -> list[tuple[str, str]]:
    """把 (键, 说明) 组裁到 width 列：从前往后放，放不下就停。

    纯数据，不碰屏幕——底栏、框边、弹窗底边共用一份规则。
    文案已经全是英文，len() 就是列宽，不用 dwidth。
    """
    runs: list[tuple[str, str]] = []
    used = 0
    for key, desc in items:
        k, d = text.t(key), text.t(desc)
        seg = len(k) + 1 + len(d)
        if used + seg > width:
            break
        runs.append((k, d))
        used += seg + sep
    return runs


def hint_width(runs, sep: int = 2) -> int:
    """这一组快捷键占多少列（不含两侧留白，可直接喂给 _box 定位）。"""
    return sum(len(k) + 1 + len(d) for k, d in runs) + sep * max(0, len(runs) - 1)


HINTS_MODS = (
    ("j/k", "act.select"), ("key.space", "act.toggle"),
    ("l", "act.dir"), ("h", "act.back"), ("q", "act.quit"),
)


def _pack(args: list[str], width: int) -> list[str]:
    """把一串参数按整词折行，尽量不把 -XX:+UseG1GC 这种词劈成两半。"""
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
    """按显示宽度折行：中文任意断，连续的 ASCII 词整体搬到下一行，不劈开文件名。"""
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
    """同一套时间的紧凑写法：36s / 12m / 3h / 2d。

    左栏「最近」那行只剩十来个字符，全称写不下。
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
    """右栏要展示的实例状态：一次读盘算好，六段共用。

    以前这些字段散在 _right_body 开头几十行里，和排版混在一起；
    抽出来以后「取数据」和「画布局」各自独立，加一栏也不用动别的段。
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
    "h": "_already_home",
    CTRL_R: "_reload",
}


class _Rows:
    """框内竖排写入器：光标只往下走，越界之后所有写入静默丢弃。

    以前每写一行都要 `if y > max_y: return`，一个 140 行的函数里重复十几次，
    真正的内容被判断语句切碎。把 y 收进对象以后，分段方法只回答「写什么」，
    「还画得下吗」由这里统一处理。
    """

    __slots__ = ("tui", "x", "y", "w", "max_y")

    def __init__(self, tui: TUI, x: int, y: int, w: int, max_y: int) -> None:
        self.tui, self.x, self.y, self.w, self.max_y = tui, x, y, w, max_y

    @property
    def room(self) -> bool:
        return self.w > 0 and self.y <= self.max_y

    def line(self, text: str, style: int = 0, indent: str = " ") -> None:
        """一行文本，默认缩进一格；不缩进就传 indent=""。"""
        if self.room:
            self.tui.scr.put(self.x, self.y, clip(indent + text, self.w), style)
        self.y += 1

    def kv(self, key: str, val: str, style: int = 0, key_w: int = 5) -> None:
        """左键右值，键列宽度由调用方算好传进来。"""
        if self.room:
            self.tui.scr.put(self.x, self.y, fit(key, key_w), MUTED)
            self.tui.scr.put(self.x + key_w, self.y,
                             clip(val, max(0, self.w - key_w)), style)
        self.y += 1

    def section(self, title: str) -> None:
        """小节标题 + 延伸线，画完换下一行。"""
        if self.room:
            self.tui._section(self.x, self.y, self.w, title)
        self.y += 1

    def blank(self) -> None:
        """段间空一行——但只在没到框底时才让位，避免把最后一行挤出去。"""
        if self.y < self.max_y:
            self.y += 1

    def skip(self, n: int = 1) -> None:
        """无条件跳过 n 行（用于头像这类占位的固定高度）。"""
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
        self.meta = Meta(Downloader())
        self.settings = config.load_settings()
        self._theme = {"kind": "builtin", "name": text.t("word.builtin"), "error": None}
        self._theme_err = None
        self._avatar_key: str | None = None
        self._avatar_px: list | None = None
        self._log_cache: dict[str, tuple[float, int, list[str]]] = {}
        self._jmaj: dict[str, int] = {}      # java 路径 → major，省得每帧跑 -version
        self.stack: list[str] = ["main"]      # 视图栈，h 逐级回退
        self.mods: list[dict] = []
        # 右栏模组框用的缓存（与模组视图的 self.mods 分开，别互相踩）
        self._mods_key = None
        self._mods_cache: list[dict] = []
        self.mods_dir: Path = Paths.instances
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
        self.scr.invalidate()                     # 数据变了就整屏重画，别留上一次的碎字

    def _apply_theme(self) -> None:
        """按 settings.theme 换配色；读不出来就退回内置配色并提示一次。"""
        self._theme = theme.apply(self.settings)
        _resync_styles()
        err = self._theme.get("error")
        if err and err != self._theme_err:
            self._theme_err = err
            self.toast(text.tf("err.theme", err=err))
        elif not err:
            self._theme_err = None

    def _watch_theme(self) -> None:
        """noctalia 换了壁纸/palette 会重新渲染配色文件：盯 mtime，变了就跟着换。"""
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
        """回退一级；已经在最外层返回 False，交给调用方决定要不要退出。"""
        if len(self.stack) <= 1:
            return False
        self.stack.pop()
        self.scr.invalidate()
        return True

    def instance_dir(self, row: dict | None = None) -> Path:
        row = row if row is not None else (self.current() or {})
        return Paths.instances / str(row.get("dir", ""))

    def _need_java(self, ver: str) -> int:
        """沿 inheritsFrom 链找 javaVersion.majorVersion；都没有返回 0（表示不知道）。"""
        seen: set[str] = set()
        while ver and ver not in seen:
            seen.add(ver)
            vp = Paths.versions / ver / f"{ver}.json"
            try:
                data = json.loads(vp.read_text("utf-8"))
            except Exception:
                return 0
            jv = (data.get("javaVersion") or {}).get("majorVersion")
            if jv:
                return int(jv)
            ver = data.get("inheritsFrom") or ""
        return 0

    def _jar_exists(self, ver: str) -> bool:
        """模组加载器的版本目录通常没有自己的 client jar，jar 在 inheritsFrom 的父版本里。"""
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
        key = str(p)
        if key not in self._jmaj:
            self._jmaj[key] = java_mod.java_major(p)
        return self._jmaj[key]

    def _java_hint(self, cfg: dict, need: int) -> tuple[str, int]:
        """右栏 Java 行：别只写「自动」，说清楚最终会用哪个。"""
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
        """mods/ 下的 .jar；Foo.jar.disabled 当已禁用的 Foo.jar。"""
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
        """FILE_MANAGER 写了就用它（跟 EDITOR 一个套路），没写返回 None 走探测。"""
        raw = (os.environ.get("FILE_MANAGER") or "").strip()
        if not raw:
            return None
        try:
            return shlex.split(raw)
        except ValueError:
            return [raw]

    def _spawn(self, argv: list[str], cwd: Path, in_terminal: bool) -> None:
        """TUI 程序挂起界面跑完再回来；图形程序异步拉起，不等它。"""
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
        """打开目录：$FILE_MANAGER → yazi/ranger/lf/mc/nnn/vifm → xdg-open。"""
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
                head = ("▸ " if sel else "  ") + m["name"]
                pad = max(1, iw - dwidth(head) - dwidth(tail) - 1)
                scr.put(x, y, fit(head + " " * pad + tail, iw), REVERSE if sel else 0)
        if self.msg and time.time() - self.msg_at < 4:
            scr.put(1, h - 1, fit(" " + self.msg, w - 1), WARN)
        else:
            self.hints(h - 1, w - 1, HINTS_MODS)

    # ------------------------------------------------------------ 皮肤头像
    def _ensure_avatar(self) -> list:
        """未登录：固定紫黑棋盘格，绝不联网；已登录：后台线程取官方皮肤，先给占位像素。"""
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
        """按权重切分可用列数。

        先按权重分；哪一栏算出来比最小宽度还窄，就先把它钉在最小宽度，
        剩下的列再在其余栏之间按权重重新分（不会出现中栏被右栏反超）。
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
        """底栏快捷键。裁剪逻辑在模块级 hint_runs()，这里只管摆到第 y 行。"""
        self.draw_hint_runs(1, y, hint_runs(items, w))

    def draw_hint_runs(self, x: int, y: int, runs, sep: int = 2) -> int:
        """把一组已裁剪的快捷键画在 (x, y)，返回下一个空列。

        留给边框用：`_box` 的顶边右端、底边中段都能直接调这个函数，
        宽度先算好给 hint_width()，不用再写一遍定位算术。
        """
        scr = self.scr
        for k, d in runs:
            scr.put(x, y, k, TITLE)
            scr.put(x + len(k) + 1, y, d, MUTED)
            x += len(k) + 1 + len(d) + sep
        return x

    def _box(self, x: int, y: int, w: int, h: int, title: str, extra: str = "") -> None:
        scr = self.scr
        if w < 4 or h < 3:
            return
        scr.put(x, y, "╭" + "─" * (w - 2) + "╮", MUTED)
        for i in range(1, h - 1):
            scr.put(x, y + i, "│", MUTED)
            scr.put(x + w - 1, y + i, "│", MUTED)
        scr.put(x, y + h - 1, "╰" + "─" * (w - 2) + "╯", MUTED)
        if title:
            scr.put(x + 2, y, f" {title} ", TITLE)
        if extra:
            tail = f" {extra} "
            scr.put(x + max(1, w - 3 - dwidth(tail)), y, tail, MUTED)

    def _modal_frame(self, x: int, y: int, w: int, h: int,
                     title: str, note: str, brd: int, sep: bool = True) -> None:
        """浮层边框：圆角 + 标题嵌在顶边，右边可带一句灰色说明。

        sep=False 用于没有列表的纯输入框（单行对话框），省掉那条分隔线。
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
        """框内小标题：标题 + 一条淡淡的延伸线。"""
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
        """顶栏右侧的版本号 + 时钟。弹窗盖着主界面时也要能单独刷这一格。"""
        scr = self.scr
        if scr.w < MIN_W:
            return
        tail = f"wmcl {__version__}   {time.strftime('%H:%M:%S')} "
        scr.put(max(0, scr.w - 1 - dwidth(tail) - 1), 0, tail, MUTED)

    def _draw_avatar(self, x: int, y: int, cells: list, width: int = 8) -> None:
        for r, row in enumerate(cells[:4]):
            for c, (top, bottom) in enumerate(row[:width]):
                self.scr.put(x + c, y + r, "▀", rgb(top, bottom))

    # ------------------------------------------------------------ 整屏
    def draw(self) -> None:
        scr = self.scr
        w, h = max(1, scr.w - 1), scr.h
        if scr.w < MIN_W or h < MIN_H:          # 按真实列数判断，56 列不该报“太小”
            scr.clear()
            scr.put(1, max(0, h // 2 - 1),
                    fit(text.tf("err.too_small", w=scr.w, h=scr.h), max(0, w - 1)), WARN)
            scr.put(1, h // 2,
                    fit(text.tf("err.min_size", w=MIN_W, h=MIN_H), max(0, w - 1)), MUTED)
            return

        if self.view() != "main":
            self._draw_mods(w, h)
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

        if pos["left"]:
            self._box(pos["x_l"], pos["y"], pos["w_l"], lu, text.t("left.user"))
            if hb - lu >= 5:
                self._box(pos["x_l"], pos["y"] + lu, pos["w_l"], hb - lu,
                          text.t("left.settings"))
        count = f"{self.sel + 1 if self.instances else 0}/{len(self.instances)}"
        self._box(pos["x_m"], pos["y"], pos["w_m"], hb, text.t("mid.title"), count)
        if pos["right"]:
            self._box(pos["x_r"], pos["y"], pos["w_r"], ri, text.t("right.instance"))
            if hb - ri >= 5:
                self._box(pos["x_r"], pos["y"] + ri, pos["w_r"], hb - ri,
                          text.t("right.mods"), self._mods_count(self.current()))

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
            self._left_last_run(rows)
            return
        down = _Rows(self, x, pos["y"] + lu + 1, w, pos["y"] + lu + gh - 2)
        self._left_settings(down)
        self._left_last_run(down)

    def _left_account(self, rows: _Rows) -> None:
        """头像 8 列 × 4 行占满最上面四行，账号信息一律排在它下面。"""
        acc = auth.active_account()
        self._draw_avatar(rows.x, rows.y, self._ensure_avatar(), min(8, rows.w))
        rows.skip(4)
        rows.line(acc["name"] if acc else text.t("acct.none"),
                  LABEL if acc else WARN, indent="")
        label, style = self._account_badge(acc, rows.w)
        rows.line(label, style, indent="")
        rows.line(text.tf("left.account_no", n=len(auth.load_store()["accounts"])),
                  MUTED, indent="")
        rows.skip(1)

    def _account_badge(self, acc: dict | None, w: int) -> tuple[str, int]:
        """名字下面那行：校验状态 + 正版剩余时间。

        承诺只写能兑现的：签名对不上（手改 accounts.json、拷别人的文件）就不能显示
        「正版 ✓」，哪怕 expires_at 写着未来。这里是这个洞的界面出口。
        """
        if not acc:
            return text.t("left.login_key"), MUTED
        state = auth.verification(acc)
        if state != "verified":
            if w < 14:
                return text.t("acct.unverified"), WARN
            label = "acct.unverified_v" if state == "none" else "acct.reverify_v"
            return text.t(label), WARN
        rem = auth.token_remaining(acc)
        if rem <= 0:
            return text.t("acct.expired"), WARN
        if w < 12:                       # 窄栏塞不下时长，只写「正版」
            return text.t("acct.genuine"), OK
        return text.tf("acct.genuine_ttl",
                       h=rem // 3600, m=(rem % 3600) // 60), OK

    def _left_settings(self, rows: _Rows) -> None:
        """全局配置七行：源 / 主题 / 布局 / Java / 内存 / JVM / env / 窗口。"""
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

    def _left_last_run(self, rows: _Rows) -> None:
        """最近一次启动压成一行：`最近 生存服 · 3 分钟前`。

        拆成两框后这一栏只剩十来行，原来的两行版本放不下了。
        """
        hit = self._last_log()
        if not hit:
            rows.kv(text.t("left.last"), text.t("left.no_record"), MUTED, key_w=5)
            return
        rows.kv(text.t("left.last"), f"{clip(hit[0], 9)} {_rel_short(hit[1])}",
                MUTED, key_w=5)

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
            text = label + extra
            if dwidth(text) > w:
                text = label
            scr.put(x, y, fit(text, w), REVERSE if selected else 0)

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
        """选中实例 mods/ 的清单，按目录 mtime 缓存——每帧扫一次 iterdir 没必要。"""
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
        """模组框：启用数 + 清单，禁用的一律打 ×。"""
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
        """右栏正文：基本信息 → JVM → env → 内容 → 目录 → 日志尾巴。

        每段只负责「写什么」，写到框底由 _Rows 自动停笔。
        """
        info = self._describe(row)
        rows = _Rows(self, x, y, w, max_y)
        self._right_head(rows, info)
        self._right_jvm(rows, info)
        self._right_env(rows, info)
        self._right_content(rows, info)
        self._right_dir(rows, info)
        self._right_log(rows, info)

    def _describe(self, row: dict) -> _InstanceView:
        """把右栏要用的字段一次算好：读实例配置、查版本文件、算 Java 与内存。"""
        inst_dir, ver = row["dir"], row["version"]
        vpath = Paths.versions / ver / f"{ver}.json"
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

        return _InstanceView(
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

    def _right_head(self, rows: _Rows, info: _InstanceView) -> None:
        """版本 / 名称 / 类型 / 内存 / 窗口 / Java，版本缺失时补一段修复提示。"""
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
        """真会拼进 java 命令行的那一串；超过 6 行折叠成一句。"""
        rows.section(text.t("right.jvm"))
        parts = _pack(info.argv, max(1, rows.w - 1))
        for part in parts[:6]:
            rows.line(part, 0)
        if len(parts) > 6:
            rows.line(text.tf("hint.more_lines", n=len(parts) - 6), MUTED)
        if not info.argv[2:]:                 # argv 前两项是 -Xms/-Xmx，之后才是用户参数
            rows.line(text.t("right.jvm_empty"), MUTED)

    def _right_env(self, rows: _Rows, info: _InstanceView) -> None:
        """环境变量压成一行：只有一条就原样写，多了只报个数。

        拆出「模组信息」框以后实例信息只剩十几行，占三行的 env 会把
        目录和时间挤没，只留一个挂在框底的「env」标题更难看。
        """
        items = [f"{k}={v}" for k, v in info.env.items()]
        if not items:
            rows.line(text.t("right.env_empty"), MUTED)
        elif len(items) == 1:
            rows.line(f"env  {items[0]}", 0)
        else:
            rows.line(text.tf("right.env_count", n=len(items)), 0)

    def _right_content(self, rows: _Rows, info: _InstanceView) -> None:
        """存档 / 模组 / 资源包数量 + 日志多久没动，压成一行（拆框后没整段给它）。"""
        when = (_rel_time(time.time() - info.log.stat().st_mtime)
                if info.log.exists() else text.t("word.none"))
        rows.line(f"{self._count_line(info.game)} · {text.tf('right.log_when', when=when)}",
                  MUTED)

    def _count_line(self, game: Path) -> str:
        """「存档3 模组12 包2」；目录不存在或读不动就记 0。"""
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
        """实例目录：把家目录缩成 ~，一行放不下就只留末两段。"""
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
        """剩余空间拿最近日志填，别让下半截空着。"""
        tail = self._log_tail(info.log, 6)
        if not tail or rows.max_y - rows.y < 3:   # 放不下就整段不画
            return
        rows.blank()
        rows.section(text.t("right.log"))
        for line in tail:
            rows.line(line, MUTED)

    def _log_tail(self, path: Path, n: int = 6) -> list[str]:
        """日志尾巴，按 (mtime, size) 缓存，别每帧读盘。"""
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
            parts = [ln.rstrip() for ln in raw.splitlines() if ln.strip()]
            if start:
                parts = parts[1:]                 # 从中间切的，第一行可能是半截
            lines = parts[-n:]
        except OSError:
            lines = []
        self._log_cache[key] = (st.st_mtime, st.st_size, lines)
        return lines

    # ------------------------------------------------------------ 输入
    def prompt(self, label: str, default: str = "", select: bool = True) -> str | None:
        """浮窗单行输入：回车确认、ESC 取消；←/→/Home/End/Delete 按字符移动与删除。

        预填的默认值是「选中」状态（反色显示），敲第一个字就整段替换掉 ——
        以前是直接往预填文本后面追加，真机上改个名会变成
        `neoforge-26.2.0.96neoforge26.2` 这种拼接串，目录名一错版本就找不到。
        """
        scr, term = self.scr, self.term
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
        """底栏反色单键确认，y/Y 为真，其余（含 ESC）为假。"""
        scr = self.scr
        uw = max(1, scr.w - 1)
        scr.put(1, scr.h - 1, fit(" " + label + "  [y/N]", uw - 1), REVERSE)
        scr.flush()
        return self.term.key(3.0) in ("y", "Y")

    def show_text(self, title: str, text: str) -> None:
        """全屏滚动文本，q / ESC 返回。"""
        scr, term = self.scr, self.term
        lines = text.splitlines() or [""]
        top = 0
        while True:
            scr.resize()
            scr.clear()
            h, w = scr.h, max(1, scr.w - 1)
            self._box(0, 1, w, max(3, h - 2), title)
            rows = max(1, h - 4)
            for i in range(rows):
                if top + i < len(lines):
                    scr.put(2, 2 + i, fit(lines[top + i], max(0, w - 4)), 0)
            scr.put(1, h - 1, fit(text.t("hint.log_scroll"), w - 1), MUTED)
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
        """挂起界面跑子进程。pause=True 结束时等回车；编辑器这类直接回来。"""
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
        """长任务退出后等一个 q，不用再敲回车；非 tty 退回原来那一行。"""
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
        if auth.active_account() is None:
            return self.toast(text.t("err.login_to_launch") + " · L")
        rc = self.external(["launch", row["dir"]], text.tf("act.launch", name=row["dir"]))
        self.refresh()
        # 屏幕已经擦干净了，异常退出码得单独说一声，别静默
        if rc:
            self.toast(text.tf("msg.game_exit", rc=rc))

    def pick(self, title: str, items: list, note: str = "", start: int = 0) -> str | None:
        """全屏列表选择：输字过滤、↑↓ 选、⏎ 返回，Esc 取消。

        items 可以是字符串，也可以是 (显示, 值) —— 版本列表用后者：
        左边带 ✓ 标记，右边才是真正的版本 id。
        过滤后一条不剩时，⏎ 把输入原样当版本 id 返回（离线手输的兜底）。
        """
        scr, term = self.scr, self.term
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
                            REVERSE if i == sel else 0)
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
                term.move(y0 + 1, min(body_x + dwidth(shown), x0 + win_w - 2))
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
        """启动就把版本清单抓起来：等用户按 N 时通常已经就绪。

        磁盘缓存命中时是瞬间返回；过期或缺失才在后台拉，界面不等它。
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
        """先画一句提示刷出去，再做可能阻塞的事——别让人对着没反应的空屏。"""
        self.toast(text)
        self.draw()
        self.scr.flush()

    def _version_choices(self) -> list[tuple[str, str]]:
        """下拉用的版本表：先列已装的（带 ✓），再列远端正式版。"""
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
        """N：一个向导走完。游戏版本 → 加载器 → 加载器版本 → 实例名 → 装 → 落位。"""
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
        """第一步：选游戏版本。拿不到列表就让手输；取消返回 None。"""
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
        """第二步：要不要装加载器。"""
        return self.pick(text.t("word.loader"),
                         [(text.t(label), kind) for label, kind in _LOADERS],
                         text.t("hint.loader_mods"))

    def _pick_loader_version(self, kind: str, mc: str) -> str | None:
        """第三步：加载器版本。列表拉不到就让手输，空回车按 latest。"""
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
        """实例名默认值：原版用版本号，加载器带前缀。"""
        if kind == "vanilla":
            return mc
        if kind == "fabric":
            return f"fabric-{mc}"
        if loader and loader != "latest":
            return f"neoforge-{loader}"
        return f"neoforge-{mc}"

    def _install_cmd(self, mc: str, kind: str, loader: str | None) -> tuple[list[str], str]:
        """把向导里的选择翻译成 CLI 参数，顺便生成给人看的那句说明。"""
        if kind == "vanilla":
            return ["install", mc], mc
        if kind == "fabric":
            extra = [] if loader == "latest" else [loader or "latest"]
            return ["fabric", mc, *extra], f"Fabric {loader or 'latest'} · {mc}"
        extra = [] if loader == "latest" else [loader or "latest"]
        return ["neoforge", mc, *extra], f"NeoForge {loader or 'latest'} · {mc}"

    def _version_names(self) -> set[str]:
        """已装版本目录名；versions 目录还不存在就是空集。"""
        try:
            return {p.name for p in Paths.versions.iterdir()}
        except OSError:
            return set()

    def _after_install(self, before: set[str], inst_name: str) -> None:
        """装完落位：安装脚本会自建实例目录，用户改过名就再 rename 一次。"""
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
        """C：整目录复制，名字默认填好 <原名>-copy，可以直接改。"""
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
        """r：实例改名，目录名和 instance.json 一起改。"""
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
        """V：让服务端确认当前账号的令牌，顺便揭穿手改的 accounts.json。"""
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
        """E：编辑当前实例的 instance.json。"""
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
        """e：编辑全局 settings.json。"""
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
        text = self.capture(lambda: run_doctor(vid, self.meta, self.settings))
        title = text.tf("msg.doctor", name=vid) if vid else text.t("act.doctor")
        self.show_text(title, text)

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
        clean = False
        try:
            while True:
                self.scr.resize()
                self._watch_theme()
                self.draw()
                self.scr.flush()
                key = self.term.key(0.5)
                if key is not None and not self._on_key(key):
                    clean = True
                    return 0
        finally:
            # 正常退出清屏；异常退出把 traceback 留在屏幕上，别擦掉
            self.term.leave(
                clear=clean and bool(config.load_settings().get("clear_on_exit", True)))

    def _on_key(self, key: str) -> bool:
        """处理一个按键，返回 False 表示退出程序。"""
        if key == CTRL_C:
            return False
        if self.view() == "mods":
            return self._on_key_mods(key)
        return self._on_key_main(key)

    def _on_key_mods(self, key: str) -> bool:
        """模组列表：j/k 选，空格或 D 切换启用，h 回上一级。"""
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
        """主界面：导航键自己管，其余一律查 _MAIN_KEYS 表。"""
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
        """上下移动选中实例；PgUp/PgDn 翻一屏。"""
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
    def _login(self) -> None:
        """L：挂起界面跑登录，回来刷新账号信息。"""
        self.external(["login"], text.t("act.login"))
        self.refresh()

    def _open_instance_dir(self) -> None:
        self.open_dir(self.instance_dir())

    def _already_home(self) -> None:
        self.toast(text.t("msg.at_main"))

    def _reload(self) -> None:
        """Ctrl-R：重扫实例，磁盘上手工改过也能看到。"""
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
