# SPDX-License-Identifier: GPL-3.0-or-later

"""WMCL 终端界面：自绘 ANSI 三栏布局（不依赖 curses）。

布局（btop 风格，三块带标题的框）
    ╭ 用户 ──────────╮ ╭ 实例 ──────╮ ╭ 配置 ─────────╮
    │ ▀▀▀▀▀▀▀▀        │ │ ▸ 生存服   │ │ 版本 / 内存 …  │
    │ Steve           │ │   测试服   │ │ JVM 参数预览   │
    ╰────────────────╯ ╰────────────╯ ╰───────────────╯

左栏上下排：头像在上（8 列 × 4 行，半块字符上下双色），账号信息在下。
正版账号取玩家皮肤正脸；离线账号用固定的紫黑棋盘格，不联网。
中英双语：字面量走 i18n.t()，settings.json 的 lang = auto/zh/en。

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
from pathlib import Path

from . import __version__, auth, config, crash as crash_mod, i18n, instance as instance_cfg, java as java_mod, skin
from .ansi import (BACKSPACE, CTRL_C, CTRL_D, CTRL_R, DOWN, END, ENTER, ERR, ESC, HOME, LABEL,
                   LEFT, MUTED, OK, PGDN, PGUP, REVERSE, TITLE, UP, WARN,
                   Screen, Term, clip, dwidth, fit, rgb, wrap)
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

HINT_FULL = ("↑↓ 选择  ⏎ 启动  l 目录  m 模组  N 新建  C 复制  D 删除  r 改名  "
             "e 全局  E 配置  a 账号  L 登录  q 退出")
HINT_MODS = "j/k 选择  空格 启用/禁用  l 目录  h 返回  q 退出"
HINT_NARROW = "↑↓ 选择  ⏎ 启动  l 目录  m 模组  N 新建  q 退出"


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
        return i18n.t("刚刚")
    if seconds < 3600:
        return i18n.tf("{n} 分钟前", n=seconds // 60)
    if seconds < 86400:
        return i18n.tf("{n} 小时前", n=seconds // 3600)
    return i18n.tf("{n} 天前", n=seconds // 86400)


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
        i18n.set_lang(self.settings.get("lang"))
        self._theme = {"kind": "builtin", "name": "内置", "error": None}
        self._theme_err = None
        self._avatar_key: str | None = None
        self._avatar_px: list | None = None
        self._log_cache: dict[str, tuple[float, int, list[str]]] = {}
        self._jmaj: dict[str, int] = {}      # java 路径 → major，省得每帧跑 -version
        self.stack: list[str] = ["main"]      # 视图栈，h 逐级回退
        self.mods: list[dict] = []
        self.mods_dir: Path = Paths.instances
        self.mod_sel = 0
        self.mod_offset = 0
        self.refresh()
        if os.environ.get("WMCL_FIRST_RUN"):
            self.toast(i18n.tf("已创建全局设置 {path}（按 e 直接改）", path=Paths.settings))

    # ------------------------------------------------------------ 数据
    def refresh(self) -> None:
        try:
            self.instances = instance_cfg.list_all()
        except Exception as exc:                  # 读盘失败不该让界面崩
            self.instances = []
            self.toast(i18n.tf("读取实例失败：{err}", err=exc))
        self.settings = config.load_settings()
        i18n.set_lang(self.settings.get("lang"))   # 按 e 改了语言，回来就是新语言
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
            self.toast(i18n.tf("主题读取失败：{err}", err=err))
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
        auto = i18n.t("自动")
        if raw:
            p = java_mod.user_java_path(raw)
            if not p.exists():
                return i18n.tf("不存在：{p}", p=p), WARN
            return str(p), 0
        pool = java_mod._pool_candidates(need or None)
        if pool:
            tag = pool[0].parent.parent.name          # runtime/jdk-25
            return i18n.tf("{a} · runtime/{d}", a=auto, d=tag), 0
        for cand in java_mod._system_candidates():
            mj = self._major_of(cand)
            if not need or (mj and mj >= need):
                return i18n.tf("{a} · {p}", a=auto, p=str(cand)), 0
        if need:
            return i18n.tf("{a} · 将下载 JDK {n}", a=auto, n=need), WARN
        return auto, 0

    # ------------------------------------------------------------ 模组
    def enter_mods(self) -> None:
        row = self.current()
        if not row:
            return self.toast(i18n.t("没有可启动的实例"))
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
            return self.toast(i18n.t("mods 目录里没有模组"))
        m = self.mods[self.mod_sel]
        new_name = m["name"] + ".disabled" if m["enabled"] else m["name"]
        try:
            m["path"].rename(m["path"].with_name(new_name))
        except OSError as exc:
            return self.toast(i18n.tf("改名失败：{err}", err=exc))
        keep = self.mod_sel
        self.mods = self._scan_mods(self.mods_dir)
        self.mod_sel = max(0, min(keep, len(self.mods) - 1))
        act = i18n.t("禁用") if m["enabled"] else i18n.t("启用")
        self.toast(i18n.tf("已{act}：{name}", act=act, name=m["name"]))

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
                self.toast(i18n.tf("打开失败：{err}", err=exc))
            return
        self.term.suspend()
        try:
            subprocess.call(argv, cwd=str(cwd))
        except KeyboardInterrupt:
            pass
        except Exception as exc:
            self.term.resume()
            return self.toast(i18n.tf("打开失败：{err}", err=exc))
        self.term.resume()
        self.scr.resize()
        self.scr.invalidate()

    def open_dir(self, path: Path) -> None:
        """打开目录：$FILE_MANAGER → yazi/ranger/lf/mc/nnn/vifm → xdg-open。"""
        if not path.is_dir():
            return self.toast(i18n.tf("目录不存在：{path}", path=path))
        custom = self._file_manager()
        if custom:
            argv = [a.replace("{dir}", str(path)) for a in custom]
            if not any("{dir}" in a for a in custom):
                argv.append(str(path))          # 没写占位符就追加目录当参数
            exe = argv[0]
            found = shutil.which(exe) or (exe if os.access(exe, os.X_OK) else None)
            if not found:
                return self.toast(i18n.tf("找不到文件管理器：{cmd}", cmd=exe))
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
                  i18n.tf("模组 · {name}", name=str(row.get("dir", ""))),
                  str(len(self.mods)))
        x, iw = 2, w - 4
        body_y, body_h = pos["body_y"], pos["body_h"]
        if iw <= 0 or body_h <= 0:
            return
        if not self.mods:
            if self.mods_dir.is_dir():
                scr.put(x, body_y, clip(i18n.t("mods 目录里没有模组"), iw), MUTED)
                if body_h > 1:
                    scr.put(x, body_y + 1, clip(i18n.t("按 l 打开 mods 目录"), iw), MUTED)
            else:
                scr.put(x, body_y, clip(i18n.t("mods 目录不存在（装了模组自动创建）"), iw), MUTED)
                if body_h > 1:
                    scr.put(x, body_y + 1, clip(i18n.t("先按 l 进实例目录看看"), iw), MUTED)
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
                state = i18n.t("启用") if m["enabled"] else i18n.t("禁用")
                tail = f"{state} {self._size(m['size'])}"
                head = ("▸ " if sel else "  ") + m["name"]
                pad = max(1, iw - dwidth(head) - dwidth(tail) - 1)
                scr.put(x, y, fit(head + " " * pad + tail, iw), REVERSE if sel else 0)
            if total > body_h:
                top = int((body_h - 1) * self.mod_offset / max(1, total - body_h))
                scr.put(x + iw - 1, body_y + top, "▌", MUTED)
        if self.msg and time.time() - self.msg_at < 4:
            scr.put(1, h - 1, fit(" " + self.msg, w - 1), WARN)
        else:
            scr.put(1, h - 1, fit(" " + i18n.t(HINT_MODS), w - 1), MUTED)

    # ------------------------------------------------------------ 皮肤头像
    def _ensure_avatar(self) -> list:
        """未登录：固定紫黑棋盘格，绝不联网；已登录：后台线程取官方皮肤，先给占位像素。"""
        acc = auth.active_account()
        if not acc:
            return skin.offline_cells()           # 老机器 / 没网也能立刻画出来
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
                    fit(i18n.tf("窗口太小：{w}×{h}", w=scr.w, h=scr.h), max(0, w - 1)), WARN)
            scr.put(1, h // 2,
                    fit(i18n.tf("至少 {w}×{h}，按 q 退出", w=MIN_W, h=MIN_H), max(0, w - 1)), MUTED)
            return

        if self.view() != "main":
            self._draw_mods(w, h)
            return

        scr.clear()
        pos = self.layout()

        scr.put(1, 0, " WMCL ", TITLE)
        tail = f"wmcl {__version__}   {time.strftime('%H:%M:%S')} "
        scr.put(max(0, w - dwidth(tail) - 1), 0, tail, MUTED)

        if pos["left"]:
            self._box(pos["x_l"], pos["y"], pos["w_l"], pos["hb"], i18n.t("用户"))
        count = f"{self.sel + 1 if self.instances else 0}/{len(self.instances)}"
        self._box(pos["x_m"], pos["y"], pos["w_m"], pos["hb"], i18n.t("实例"), count)
        if pos["right"]:
            self._box(pos["x_r"], pos["y"], pos["w_r"], pos["hb"], i18n.t("配置"))

        if pos["left"]:
            self._draw_left(pos)
        self._draw_mid(pos)
        if pos["right"]:
            self._draw_right(pos)

        if self.msg and time.time() - self.msg_at < 4:
            scr.put(1, h - 1, fit(" " + self.msg, w - 1), WARN)
        else:
            full = i18n.t(HINT_FULL)
            hint = full if dwidth(" " + full) <= w else i18n.t(HINT_NARROW)
            scr.put(1, h - 1, fit(" " + hint, w - 1), MUTED)

    # ---- 左栏：头像在上，账号信息在下，再往下是全局设置
    def _draw_left(self, pos: dict) -> None:
        scr = self.scr
        x, w = pos["x_l"] + 2, pos["w_l"] - 4
        if w <= 0:
            return
        y = pos["body_y"]
        max_y = pos["body_y"] + pos["body_h"] - 1
        store = auth.load_store()
        acc = auth.active_account()

        # 头像 8 列 × 4 行占满上面四行，账号信息一律排在它下面
        self._draw_avatar(x, y, self._ensure_avatar(), min(8, w))
        y += 4
        if y > max_y:
            return
        scr.put(x, y, clip(acc["name"] if acc else i18n.t("未登录"), w),
                LABEL if acc else WARN)
        y += 1
        if y <= max_y:
            if acc:
                rem = auth.token_remaining(acc)
                if rem <= 0:
                    label, style = i18n.t("需续期"), WARN
                elif w < 12:
                    label, style = i18n.t("正版"), OK
                else:
                    label, style = i18n.tf("正版 ✓ {h}h{m}m", h=rem // 3600,
                                          m=(rem % 3600) // 60), OK
            else:
                label, style = i18n.t("L 登录"), MUTED
            scr.put(x, y, clip(label, w), style)
            y += 1
        if y <= max_y:
            scr.put(x, y, clip(i18n.tf("{n} 号 · a", n=len(store["accounts"])), w), MUTED)
            y += 2
        if y > max_y:
            return

        kw = max(5, max(dwidth(i18n.t(k)) for k in ("源", "主题", "Java", "内存", "JVM",
                                                    "env", "窗口")) + 1)
        self._section(x, y, w, i18n.t("全局设置"))
        y += 1
        if y > max_y:
            return
        src = self.settings.get("source", "mirror")
        src_label = i18n.t("镜像 BMCLAPI") if src == "mirror" else i18n.t("官方")
        if dwidth(src_label) > w - kw:           # 56 列时放不下全称，只留「镜像」
            src_label = i18n.t("镜像") if src == "mirror" else i18n.t("官方")
        self._kv(x, y, w, i18n.t("源"), src_label, key_w=kw)
        y += 1
        if y > max_y:
            return
        info = self._theme or {}
        if info.get("kind") == "noctalia":
            tval = "Noctalia"
        elif info.get("kind") == "file":
            tval = info.get("name") or "palette.json"
        else:
            tval = i18n.t("内置")
        self._kv(x, y, w, i18n.t("主题"), ("! " if info.get("error") else "") + tval,
                 WARN if info.get("error") else MUTED, key_w=kw)
        y += 1
        if y > max_y:
            return
        col = config.columns(self.settings)
        self._kv(x, y, w, i18n.t("布局"),
                 ":".join(f"{v:g}" for v in col), MUTED, key_w=kw)
        y += 1
        if y > max_y:
            return
        self._kv(x, y, w, "Java", str(self.settings.get("java_path") or i18n.t("自动")),
                 key_w=kw)
        y += 1
        if y > max_y:
            return
        self._kv(x, y, w, i18n.t("内存"),
                 f"{self.settings.get('memory_min', 1024) / 1024:.1f}–"
                 f"{self.settings.get('memory_max', 3072) / 1024:.1f}G", key_w=kw)
        y += 1
        if y > max_y:
            return
        jvm = self.settings.get("jvm_args") or []
        self._kv(x, y, w, "JVM", i18n.tf("{n} 项", n=len(jvm)) if jvm else i18n.t("空"),
                 key_w=kw)
        y += 1
        if y > max_y:
            return
        env = self.settings.get("env") or {}
        self._kv(x, y, w, "env", i18n.tf("{n} 项", n=len(env)) if env else i18n.t("空"),
                 key_w=kw)
        y += 1
        if y > max_y:
            return
        self._kv(x, y, w, i18n.t("窗口"),
                 f"{self.settings.get('width') or 848}×{self.settings.get('height') or 480}",
                 MUTED, key_w=kw)
        y += 2

        if y < max_y:
            self._section(x, y, w, i18n.t("最近启动"))
            y += 1
            hit = self._last_log()
            if hit:
                scr.put(x, y, clip(hit[0], w), 0)
                if y + 1 <= max_y:
                    scr.put(x, y + 1, clip(_rel_time(hit[1]), w), MUTED)
            else:
                scr.put(x, y, clip(i18n.t("还没有启动记录"), w), MUTED)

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
            scr.put(x, body_y, clip(i18n.t("还没有实例"), w), MUTED)
            if body_h > 1:
                scr.put(x, body_y + 1, clip(i18n.t("按 N 新建"), w), MUTED)
            if body_h > 2:
                scr.put(x, body_y + 2, clip(i18n.t("装完自动建实例"), w), MUTED)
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

        if total > body_h:                        # 右侧细滚动条
            top = int((body_h - 1) * self.offset / max(1, total - body_h))
            scr.put(x + w - 1, body_y + top, "▌", MUTED)

    # ---- 右栏：选中实例的配置（含 JVM 参数预览）
    def _draw_right(self, pos: dict) -> None:
        scr = self.scr
        x, w = pos["x_r"] + 2, pos["w_r"] - 4
        if w <= 0:
            return
        y = pos["body_y"]
        max_y = pos["body_y"] + pos["body_h"] - 1
        row = self.current()
        if not row:
            scr.put(x, y, clip(i18n.t("还没有实例"), w), MUTED)
            for i, tip in enumerate((i18n.t("按 N 新建"), i18n.t("这里显示选中实例的配置")), 1):
                if y + i <= max_y:
                    scr.put(x, y + i, clip(tip, w), MUTED)
            return
        try:
            self._right_body(x, y, w, max_y, row)
        except Exception as exc:                  # 配置读坏了也要说话，不能留一块空白
            scr.put(x, y, clip(i18n.tf("读配置出错：{err}", err=f"{type(exc).__name__}: {exc}"), w), ERR)

    def _right_body(self, x: int, y: int, w: int, max_y: int, row: dict) -> None:
        scr = self.scr
        inst_dir, ver = row["dir"], row["version"]
        inst = instance_cfg.load(inst_dir)
        cfg = instance_cfg.merged(self.settings, inst_dir)
        gdir = Paths.instances / inst_dir
        # 这里先定好：高度不够时「内容」整段会被跳过，日志尾巴仍要用它
        log = gdir / "logs" / "latest.log"

        parent = None
        vpath = Paths.versions / ver / f"{ver}.json"
        if vpath.exists():
            try:
                parent = json.loads(vpath.read_text("utf-8")).get("inheritsFrom")
            except (OSError, ValueError):
                parent = None
        jar_ok = self._jar_exists(ver)

        lo, hi = cfg.get("memory_min"), cfg.get("memory_max")
        mem = f"{lo / 1024:.1f}–{hi / 1024:.1f}G" if lo and hi else i18n.t("未设置")
        jvm = [str(a) for a in (cfg.get("jvm_args") or [])]
        env = cfg.get("env") or {}
        win = f"{cfg.get('width') or 848}×{cfg.get('height') or 480}"

        if vpath.exists():
            base = i18n.tf("基于 {ver}", ver=parent) if parent else i18n.t("原版")
            typ = base + f"  jar{'✓' if jar_ok else '✗'}"
            typ_style = OK if jar_ok else WARN
        else:                                     # 版本目录没了：改名改坏过就是这副样子
            typ, typ_style = i18n.t("版本缺失，启动会失败"), ERR

        head = [
            (i18n.t("版本"), ver, 0 if vpath.exists() else ERR),
            (i18n.t("名称"), str(inst.get("name") or inst_dir), 0),
            (i18n.t("类型"), typ, typ_style),
        ]
        kw = max(5, max(dwidth(k) for k, _, _ in head) + 1)   # 英文键更长，列宽跟着变
        mem_line = f"{mem}  {i18n.t('窗口')} {win}"
        if dwidth(mem_line) > w - kw:              # 窄栏放不下就拆成两行
            head += [(i18n.t("内存"), mem, 0), (i18n.t("窗口"), win, 0)]
        else:
            head += [(i18n.t("内存"), mem_line, 0)]
        jhint, jstyle = self._java_hint(cfg, self._need_java(ver) if vpath.exists() else 0)
        head += [("Java", jhint, jstyle)]
        for key, val, style in head:
            if y > max_y:
                return
            scr.put(x, y, fit(key, kw), MUTED)
            scr.put(x + kw, y, clip(val, max(0, w - kw)), style)
            y += 1

        if not vpath.exists():                    # 版本断了就直说怎么修，别让人对着“原版”猜
            for line in _wrap(i18n.t("版本目录找不到，启动会失败。按 E 改 instance.json 的 "
                                     "version，wmcl list 看已装的版本。"), max(1, w - 2)):
                if y > max_y:
                    return
                scr.put(x, y, clip(" " + line, w), MUTED)
                y += 1

        # --- JVM 参数预览：真会拼进 java 命令行的那串
        if y <= max_y:
            self._section(x, y, w, i18n.t("JVM 参数"))
            y += 1
        argv = [f"-Xms{lo or 1024}m", f"-Xmx{hi or 3072}m"] + jvm
        parts = _pack(argv, max(1, w - 1))
        for i, part in enumerate(parts):
            if y > max_y:
                return
            if i >= 6:
                scr.put(x, y, clip(i18n.tf(" …还有 {n} 行", n=len(parts) - 6), w), MUTED)
                y += 1
                break
            scr.put(x, y, clip(" " + part, w), 0)
            y += 1
        if not jvm and y <= max_y:
            scr.put(x, y, clip(i18n.t(" （没有额外参数）"), w), MUTED)
            y += 1

        # --- env
        if y < max_y:
            y += 1
        if y <= max_y:
            self._section(x, y, w, "env")
            y += 1
            items = [f"{k}={v}" for k, v in env.items()] or [i18n.t("（空，跟全局）")]
            for part in _pack(items, max(1, w - 1))[:3]:
                if y > max_y:
                    return
                scr.put(x, y, clip(" " + part, w), 0 if env else MUTED)
                y += 1

        # --- 内容 / 日志
        if y < max_y:
            y += 1
        if y <= max_y:
            self._section(x, y, w, i18n.t("内容"))
            y += 1
            counts = []
            for key, sub in (("存档{n}", "saves"), ("模组{n}", "mods"), ("包{n}", "resourcepacks")):
                n = 0
                try:
                    n = sum(1 for p in (gdir / sub).iterdir() if not p.name.startswith("."))
                except OSError:
                    n = 0
                counts.append(i18n.tf(key, n=n))
            if y <= max_y:
                scr.put(x, y, clip(" " + " ".join(counts), w), 0)
                y += 1
            if y <= max_y:
                when = (_rel_time(time.time() - log.stat().st_mtime) if log.exists()
                        else i18n.t("无"))
                scr.put(x, y, clip(i18n.tf(" 日志 {when}", when=when), w), MUTED)
                y += 1

        # --- 目录
        if y < max_y:
            y += 1
        if y <= max_y:
            self._section(x, y, w, i18n.t("目录"))
            y += 1
            rel = str(gdir).replace(str(Path.home()), "~")
            if dwidth(rel) > w - 1:               # 一行放不下就只留末两段
                rel = f"…/{gdir.parent.name}/{gdir.name}"
            for part in wrap(rel, max(1, w - 1))[:2]:
                if y > max_y:
                    return
                scr.put(x, y, clip(" " + part, w), MUTED)
                y += 1

        # --- 剩余空间拿最近日志填，别让下半截空着
        tail = self._log_tail(log, 6)
        if tail:
            if y < max_y:
                y += 1
            if y <= max_y:
                self._section(x, y, w, i18n.t("最近日志"))
                y += 1
                for line in tail:
                    if y > max_y:
                        return
                    scr.put(x, y, clip(" " + line, w), MUTED)
                    y += 1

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
        """底栏单行输入：回车确认、ESC 取消、退格删字、Ctrl-U 清空。

        预填的默认值是「选中」状态（反色显示），敲第一个字就整段替换掉 ——
        以前是直接往预填文本后面追加，真机上改个名会变成
        `neoforge-26.2.0.96neoforge26.2` 这种拼接串，目录名一错版本就找不到。
        """
        scr, term = self.scr, self.term
        text = default
        fresh = bool(default) and select
        y = scr.h - 1
        uw = max(1, scr.w - 1)                # 最后一列不写
        x0 = 2 + dwidth(label)
        term.cursor(True)
        try:
            while True:
                scr.put(1, y, fit(" " + label, uw - 1), MUTED)
                scr.put(x0, y, fit(text, max(0, uw - 2 - x0)), REVERSE if fresh else 0)
                scr.flush()
                term.move(y, min(uw - 1, x0 + dwidth(text)))
                key = term.key(3600)
                if key in (ESC, CTRL_C):
                    return None
                if key in (ENTER, CTRL_D):
                    return text.strip()
                if key == BACKSPACE:
                    text, fresh = ("", False) if fresh else (text[:-1], False)
                elif key == "\x15":                # Ctrl-U 清空
                    text, fresh = "", False
                elif key in (LEFT, HOME, DOWN, UP, END, PGDN, PGUP):
                    continue
                elif isinstance(key, str) and len(key) == 1 and key.isprintable():
                    text, fresh = (key, False) if fresh else (text + key, False)
        finally:
            term.cursor(False)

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
            scr.put(1, h - 1, fit(i18n.t(" ↑↓/jk 滚动  PgUp/PgDn 翻页  q 返回"), w - 1), MUTED)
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
            print("\n" + i18n.tf("退出码 {rc}，按 q 回到界面…", rc=rc))
            self._wait_q()
            try:
                input()
            except EOFError:
                pass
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
                while True:
                    ch = os.read(fd, 1)
                    if not ch or ch in (b"q", b"Q", b"\x03"):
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
            return self.toast(i18n.t("没有可启动的实例"))
        # 没有已验证所有权的账号就别调起子进程了，省得挂起终端再报错。
        if auth.active_account() is None:
            return self.toast(i18n.t("需要登录后才能启动") + " · L")
        self.external(["launch", row["dir"]], i18n.tf("启动 {name}", name=row["dir"]))
        self.refresh()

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
        term.cursor(True)
        try:
            while True:
                scr.resize()
                scr.clear()
                h, w = scr.h, max(1, scr.w - 1)
                self._box(0, 1, w, max(3, h - 2), title, note)
                rows = max(1, h - 5)
                view = [(labels[i], values[i]) for i in range(len(items))
                        if not filt or filt.lower() in labels[i].lower()]
                sel = max(0, min(sel, len(view) - 1)) if view else 0
                if sel < top:
                    top = sel
                elif sel >= top + rows:
                    top = sel - rows + 1
                top = max(0, min(top, max(0, len(view) - rows)))
                for r in range(rows):
                    i = top + r
                    if i >= len(view):
                        break
                    scr.put(2, 2 + r, fit(("▸ " if i == sel else "  ") + view[i][0],
                                          max(0, w - 4)), REVERSE if i == sel else 0)
                if len(view) > rows:                     # 滚动条
                    bar = int((rows - 1) * top / max(1, len(view) - rows))
                    scr.put(w - 2, 2 + bar, "▌", MUTED)
                if not view:
                    scr.put(2, 2, clip(" " + i18n.tf("没有匹配的版本，⏎ 就用「{q}」", q=filt),
                                       max(0, w - 4)), WARN)
                foot = i18n.tf("筛选 {q}", q=filt) if filt else i18n.t("输入可过滤")
                scr.put(1, h - 1, fit(" " + foot + "   " + i18n.t("↑↓ 选择  ⏎ 确定  Esc 取消"),
                                      w - 1), MUTED)
                scr.flush()
                key = term.key()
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
            term.cursor(False)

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
        """N：一个向导走完。游戏版本 → 加载器 → 加载器版本 → 实例名 → 装。"""
        cur = self.current() or {}
        title = i18n.t("请选择游戏版本")
        choices = self._version_choices()
        mc = None
        if choices:
            start = 0
            for i, (_, val) in enumerate(choices):
                if val == cur.get("version"):
                    start = i
                    break
            mc = self.pick(title, choices, i18n.t("输入可过滤，回车选定"), start)
        if mc is None:
            if not choices:
                self.toast(i18n.t("拉不到版本列表（没网？），直接输版本 id 也行"))
                mc = self.prompt(i18n.t("游戏版本 id"), cur.get("version") or "")
            if not mc:
                return self.toast(i18n.t("已取消新建"))

        kinds = [("原版（不装加载器）", "vanilla"), ("Fabric", "fabric"), ("NeoForge", "neoforge")]
        kind = self.pick(i18n.t("加载器"), [(i18n.t(a), b) for a, b in kinds],
                         i18n.t("想装模组就选 Fabric 或 NeoForge"))
        if kind is None:
            return self.toast(i18n.t("已取消新建"))

        loader = None
        if kind in ("fabric", "neoforge"):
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
                items = []                            # 拉不到就让用户手输
            if items:
                loader = self.pick(i18n.tf("选 {loader} 版本", loader=name), items,
                                   i18n.tf("回车={latest}", latest=items[0][1]))
            else:
                loader = self.prompt(i18n.tf("选 {loader} 版本", loader=name), "latest")
            if loader is None:
                return self.toast(i18n.t("已取消新建"))
            loader = loader.strip() or "latest"        # 直接回车 = 最新

        if kind == "vanilla":
            default_name = mc
        elif kind == "fabric":
            default_name = f"fabric-{mc}"
        elif loader and loader != "latest":
            default_name = f"neoforge-{loader}"
        else:
            default_name = f"neoforge-{mc}"
        inst_name = self.prompt(i18n.tf("实例名（回车用 {name}）", name=default_name), default_name)
        if inst_name is None:
            return self.toast(i18n.t("已取消新建"))
        inst_name = inst_name.strip() or default_name

        before = ({p.name for p in Paths.versions.iterdir()} if Paths.versions.exists() else set())
        if kind == "vanilla":
            argv, what = ["install", mc], mc
        elif kind == "fabric":
            argv = ["fabric", mc] + ([] if loader == "latest" else [loader])
            what = f"Fabric {loader or 'latest'} · {mc}"
        else:
            argv = ["neoforge", mc] + ([] if loader == "latest" else [loader])
            what = f"NeoForge {loader or 'latest'} · {mc}"

        rc = self.external(argv, i18n.tf("正在安装 {what}…", what=what))
        self.refresh()
        if rc != 0:
            return self.toast(i18n.tf("安装失败（退出码 {rc}）", rc=rc))

        after = ({p.name for p in Paths.versions.iterdir()} if Paths.versions.exists() else set())
        # 只看这次新出现、并且真的建了 instances/<x>/instance.json 的版本：
        # 装加载器时原版只是底座，不该被当成"这次新建的实例"
        fresh = [v for v in sorted(after - before) if instance_cfg.path(v).exists()]
        auto = fresh[-1] if fresh else None            # 安装脚本自动建的实例目录
        if auto and inst_name != auto and instance_cfg.path(auto).exists():
            try:
                p = instance_cfg.rename(auto, inst_name)
                self.refresh()
                self._focus(p.name)
                return self.toast(i18n.tf("已装好 {name}", name=p.name))
            except (FileExistsError, ValueError, OSError) as exc:
                self.refresh()
                self._focus(auto)
                return self.toast(i18n.tf("已装好 {name}", name=auto) + f" — {exc}")
        if auto:
            self._focus(auto)
        self.toast(i18n.tf("已装好 {name}", name=auto or inst_name))

    def act_delete(self) -> None:
        row = self.current()
        if not row:
            return self.toast(i18n.t("没有实例可删"))
        mb = instance_cfg.size_of(row["dir"]) / 1024 / 1024
        if not self.confirm(i18n.tf("删除「{name}」？{mb:.1f}MB，存档一并删除", name=row["dir"], mb=mb)):
            return self.toast(i18n.t("已取消删除"))
        try:
            instance_cfg.remove(row["dir"])
        except OSError as exc:
            return self.toast(i18n.tf("删除失败：{err}", err=exc))
        self.refresh()
        self.toast(i18n.tf("已删除实例 {name}", name=row["dir"]))

    def act_clone(self) -> None:
        """C：整目录复制，名字默认填好 <原名>-copy，可以直接改。"""
        row = self.current()
        if not row:
            return self.toast(i18n.t("没有实例可复制"))
        mb = instance_cfg.size_of(row["dir"]) / 1024 / 1024
        if mb > 1024 and not self.confirm(i18n.tf("共 {gb:.1f} GB，整目录复制较慢，继续？", gb=mb / 1024)):
            return self.toast(i18n.t("已取消复制"))
        default = row["dir"] + "-copy"
        name = self.prompt(i18n.t("新实例名（可改，回车用默认）"), default)
        if name is None:
            return self.toast(i18n.t("已取消复制"))
        self.toast(i18n.t("复制中…（存档、mods、日志一起拷）"))
        self.draw()
        self.scr.flush()
        try:
            p = instance_cfg.clone(row["dir"], name or default)
        except (FileNotFoundError, FileExistsError, ValueError, OSError) as exc:
            return self.toast(i18n.tf("复制失败：{err}", err=exc))
        self.refresh()
        self._focus(p.name)
        self.toast(i18n.tf("已复制为 {name}", name=p.name))

    def act_rename(self) -> None:
        """r：实例改名，目录名和 instance.json 一起改。"""
        row = self.current()
        if not row:
            return self.toast(i18n.t("没有实例可改名"))
        new = self.prompt(i18n.t("实例新名字（回车=不改）"), row["dir"])
        if not new or new == row["dir"]:
            return self.toast(i18n.t("名字没变"))
        try:
            p = instance_cfg.rename(row["dir"], new)
        except (FileNotFoundError, FileExistsError, ValueError, OSError) as exc:
            return self.toast(i18n.tf("改名失败：{err}", err=exc))
        self.refresh()
        self._focus(p.name)
        ver = instance_cfg.version_of(p.name)
        if not (Paths.versions / ver / f"{ver}.json").exists():
            return self.toast(i18n.tf("已改名为 {name}，但版本找不到，按 E 修 version", name=p.name))
        self.toast(i18n.tf("已改名为 {name}", name=p.name))

    def act_edit(self) -> None:
        """E：编辑当前实例的 instance.json。"""
        row = self.current()
        if not row:
            return self.toast(i18n.t("没有实例可编辑"))
        if not self._editor():
            return self.toast(i18n.t("先 export EDITOR=vim（改配置靠它）"))
        self.external(["instance", "edit", row["dir"]],
                      i18n.tf("编辑 {name}", name=f"{row['dir']}/instance.json"), pause=False)
        self.refresh()
        self.toast(i18n.tf("已读回 {name}", name=f"{row['dir']}/instance.json"))

    def act_settings(self) -> None:
        """e：编辑全局 settings.json。"""
        if not self._editor():
            return self.toast(i18n.t("先 export EDITOR=vim（改配置靠它）"))
        self.external(["settings", "edit"], i18n.t("编辑全局设置 settings.json"), pause=False)
        self.refresh()
        self.toast(i18n.t("全局设置已重新加载"))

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
        note = i18n.t("按 1-9 切换 · q 返回")
        while True:
            scr.resize()
            scr.clear()
            h, w = scr.h, max(1, scr.w - 1)
            self._box(0, 1, w, max(3, h - 2), i18n.t("账号"))
            store = auth.load_store()
            rows = store["accounts"]
            for i, a in enumerate(rows[: max(0, h - 5)]):
                mark = "*" if a["uuid"] == store.get("active") else " "
                txt = f"{i + 1}. {mark} {a['name']}  {auth.token_state(a)}"
                style = REVERSE if a["uuid"] == store.get("active") else 0
                scr.put(2, 2 + i, clip(txt, max(0, w - 4)), style)
            if not rows:
                scr.put(2, 2, i18n.t("（没有账号，按 L 登录）"), MUTED)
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
                    note = i18n.tf("已切换到 {name}（q 返回）", name=rows[n - 1]["name"])

    def act_doctor(self) -> None:
        row = self.current()
        vid = row["dir"] if row else None
        text = self.capture(lambda: run_doctor(vid, self.meta, self.settings))
        title = i18n.tf("体检：{name}", name=vid) if vid else i18n.t("体检")
        self.show_text(title, text)

    def act_crash(self) -> None:
        row = self.current()
        path, kind = crash_mod.find_log(row["dir"] if row else None)
        if not path:
            return self.toast(i18n.t("没找到日志，先启动一次"))
        buf = io.StringIO()
        with redirect_stdout(buf):
            crash_mod.summarize(path, kind)
        self.show_text(i18n.tf("崩溃摘要：{name}", name=path.parent.parent.name), buf.getvalue())

    # ------------------------------------------------------------ 主循环
    def run(self) -> int:
        self.term.enter()
        try:
            while True:
                self.scr.resize()
                self._watch_theme()
                self.draw()
                self.scr.flush()
                key = self.term.key(0.5)
                if key is None:
                    continue
                if key == CTRL_C:
                    return 0
                if self.view() == "mods":
                    if key in ("h", ESC):
                        if not self.back():
                            return 0
                        continue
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
                        return 0
                    continue
                if key in ("q", ESC):
                    return 0
                if key in (DOWN, "j"):
                    self.sel = min(self.sel + 1, max(0, len(self.instances) - 1))
                elif key in (UP, "k"):
                    self.sel = max(0, self.sel - 1)
                elif key == HOME:
                    self.sel = 0
                elif key == END:
                    self.sel = max(0, len(self.instances) - 1)
                elif key == PGUP:
                    self.sel = max(0, self.sel - max(1, self.layout()["body_h"] - 1))
                elif key == PGDN:
                    self.sel = min(max(0, len(self.instances) - 1),
                                   self.sel + max(1, self.layout()["body_h"] - 1))
                elif key == ENTER:
                    self.act_launch()
                elif key == "l":
                    self.open_dir(self.instance_dir())
                elif key == "h":
                    self.toast(i18n.t("已经在主界面"))
                elif key == "m":
                    self.enter_mods()
                elif key in ("N", "n"):
                    self.act_new()
                elif key == "C":
                    self.act_clone()
                elif key == "D":
                    self.act_delete()
                elif key == "r":
                    self.act_rename()
                elif key == "e":
                    self.act_settings()
                elif key == "E":
                    self.act_edit()
                elif key == "a":
                    self.act_accounts()
                elif key == "L":
                    self.external(["login"], i18n.t("登录微软账号"))
                    self.refresh()
                elif key == "d":
                    self.act_doctor()
                elif key == "c":
                    self.act_crash()
                elif key == CTRL_R:
                    self.refresh()
                    self.toast(i18n.t("已刷新"))
        finally:
            self.term.leave()


def main() -> int:
    i18n.set_lang(config.load_settings().get("lang"))
    if not sys.stdout.isatty() or not sys.stdin.isatty():
        print(i18n.t("wmcl 的终端界面要在真实终端里跑（当前不是 tty）"))
        print(i18n.t("非交互场景用子命令：wmcl list / wmcl launch <实例> / wmcl instance list"))
        return 2
    return TUI().run()


if __name__ == "__main__":
    raise SystemExit(main())
