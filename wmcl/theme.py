# SPDX-License-Identifier: GPL-3.0-or-later

"""把 noctalia 的配色接进 WMCL。

noctalia（v5）负责算颜色：壁纸取色、社区 palette、自定义 palette 都行。
WMCL 不去猜它内部怎么算，只读它**渲染出来的**一个 JSON，把 7 个角色
（标题/强调/成功/警告/错误/次要文字/正文）换成对应颜色。

WMCL 认两种 JSON：

1) 扁平角色表（推荐）：noctalia 模板直接渲染出来，见 contrib/noctalia/。
   {"title": "#89b4fa", "ok": "#a6e3a1", "warn": "#f9e2af", ...}
   角色名也可以写 noctalia 的角色名（primary / error / on_surface …），
   会按 _ALIAS 折过来。

2) noctalia 自己的 palette JSON（~/.config/noctalia/palettes/<Name>.json）：
   {"dark": {"mPrimary": …, "terminal": {"normal": {...}}}, "light": {...}}
   有 terminal 就优先用 terminal 的 ANSI 色（本来就是给终端调的），
   没有就从 mPrimary / mError / mOutline 这些角色里挑。

读盘失败不抛异常：返回空表 + 一句错误，界面退回内置配色继续跑。
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from . import ansi

ROLES = ("title", "accent", "ok", "warn", "err", "muted", "label")

# noctalia / 终端调色板里的名字 → WMCL 的角色
_ALIAS = {
    "primary": "title",
    "secondary": "accent",
    "tertiary": "ok",
    "error": "err",
    "on_surface": "label",
    "on_surface_variant": "muted",
    "outline": "muted",
    "foreground": "label",
    "cyan": "title",
    "magenta": "accent",
    "green": "ok",
    "yellow": "warn",
    "red": "err",
    "white": "label",
    "bright_black": "muted",
    "bright_white": "label",
}

# palette JSON 的 Material 字段 → WMCL 角色（terminal 缺席时的兜底）
_FIELD = {
    "primary": "mPrimary",
    "secondary": "mSecondary",
    "tertiary": "mTertiary",
    "error": "mError",
    "on_surface": "mOnSurface",
    "on_surface_variant": "mOnSurfaceVariant",
    "outline": "mOutline",
}

_HEX = re.compile(r"^#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})([0-9a-fA-F]{2})?$")

_state: dict = {"kind": "builtin", "name": "内置", "path": None, "error": None}
_cache: dict = {"key": None, "roles": {}, "error": None}


# ---------------------------------------------------------------- 颜色解析
def _rgb(value) -> tuple[int, int, int] | None:
    """'#a6e22e' / 'a6e22e' / '#abc' / 'rgb(1,2,3)' / [1,2,3] → (r,g,b)。"""
    if isinstance(value, (list, tuple)) and len(value) >= 3:
        try:
            return tuple(max(0, min(255, int(c))) for c in value[:3])
        except (TypeError, ValueError):
            return None
    if not isinstance(value, str):
        return None
    s = value.strip()
    if s.lower().startswith("rgb"):
        nums = [n for n in re.findall(r"\d+", s)]
        if len(nums) >= 3:
            return tuple(min(255, int(n)) for n in nums[:3])
        return None
    m = _HEX.match(s)
    if not m:
        return None
    h = m.group(1)
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _shift(rgb: tuple[int, int, int], amount: int) -> tuple[int, int, int]:
    """整体加减亮度（amount 为 -100..100 的百分比），用来把 warn 和 ok 拉开。"""
    f = 1 + amount / 100.0
    return tuple(max(0, min(255, int(c * f))) for c in rgb)


def _pick(*values) -> tuple[int, int, int] | None:
    for v in values:
        c = _rgb(v)
        if c is not None:
            return c
    return None


# ---------------------------------------------------------------- 两种格式
def _from_flat(data: dict) -> dict:
    out: dict = {}
    for key, val in data.items():
        if not isinstance(key, str):
            continue
        name = key.strip().lower().replace("-", "_")
        role = name if name in ROLES else _ALIAS.get(name)
        if not role or role in out:
            continue
        c = _rgb(val)
        if c is not None:
            out[role] = c
    return out


def _variant(data: dict, mode: str) -> dict:
    if "dark" in data or "light" in data:
        if mode == "light":
            return data.get("light") or data.get("dark") or {}
        return data.get("dark") or data.get("light") or {}
    return data


def _from_noctalia(data: dict, mode: str = "dark") -> dict:
    v = _variant(data, mode)
    if not isinstance(v, dict):
        return {}
    term = v.get("terminal") if isinstance(v.get("terminal"), dict) else {}
    normal = term.get("normal") if isinstance(term.get("normal"), dict) else {}
    bright = term.get("bright") if isinstance(term.get("bright"), dict) else {}

    def field(name: str):
        return v.get(_FIELD[name])

    out: dict = {}
    title = _pick(normal.get("cyan"), field("primary"))
    accent = _pick(normal.get("magenta"), field("secondary"))
    ok = _pick(normal.get("green"), field("tertiary"), field("secondary"))
    warn = _pick(normal.get("yellow"))
    err = _pick(normal.get("red"), field("error"))
    muted = _pick(bright.get("black"), field("outline"), field("on_surface_variant"))
    label = _pick(term.get("foreground"), bright.get("white"), field("on_surface"))
    for role, color in (("title", title), ("accent", accent), ("ok", ok),
                        ("warn", warn), ("err", err), ("muted", muted),
                        ("label", label)):
        if color is not None:
            out[role] = color
    # 没有黄色：拿 ok 提亮一档当警告色，至少和成功色区分开
    if "warn" not in out:
        base = out.get("ok")
        if base:
            out["warn"] = _shift(base, 35)
    return out


def parse(data) -> dict:
    if not isinstance(data, dict):
        return {}
    if "dark" in data or "light" in data or "mPrimary" in data:
        return _from_noctalia(data)
    return _from_flat(data)


# ---------------------------------------------------------------- 文件
def default_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(base) / "wmcl" / "palette.json"


def spec(settings: dict | None) -> tuple[str, Path | None]:
    """settings.theme → (kind, path)。kind: builtin | noctalia | file。"""
    raw = str((settings or {}).get("theme") or "default").strip()
    low = raw.lower()
    if low in ("", "default", "builtin", "none", "off", "内置"):
        return "builtin", None
    if low in ("noctalia", "auto", "follow", "跟随"):
        return "noctalia", default_path()
    return "file", Path(os.path.expanduser(raw))


def _read(path: Path, mode: str) -> tuple[dict, str | None]:
    """带 mtime/size 缓存：界面每帧都会问，不能每帧都读盘解析。"""
    try:
        st = path.stat()
    except OSError:
        _cache.update(key=None, roles={}, error=f"找不到主题文件 {path}")
        return {}, _cache["error"]
    key = (str(path), st.st_mtime_ns, st.st_size, mode)
    if _cache["key"] == key:
        return _cache["roles"], _cache["error"]
    roles: dict = {}
    error = None
    try:
        text = path.read_text("utf-8")
        roles = parse(json.loads(text))
        if not roles:
            error = "主题文件里没有可识别的颜色角色"
    except OSError as exc:
        error = f"读不了主题文件：{exc}"
    except ValueError as exc:
        error = f"主题文件不是合法 JSON：{exc}"
    _cache.update(key=key, roles=roles, error=error)
    return roles, error


# ---------------------------------------------------------------- 对外
def apply(settings: dict | None = None) -> dict:
    """按 settings.theme 换配色，返回状态（给界面显示用）。"""
    global _state
    kind, path = spec(settings)
    mode = str((settings or {}).get("theme_mode") or "dark").strip().lower()
    if kind == "builtin":
        ansi.set_palette(None)
        _state = {"kind": "builtin", "name": "内置", "path": None, "error": None}
        return dict(_state)
    roles, error = _read(path, mode)
    ansi.set_palette(roles or None)
    name = "Noctalia" if kind == "noctalia" else path.name
    _state = {"kind": kind, "name": name, "path": path, "error": error,
              "roles": sorted(roles)}
    return dict(_state)


def state() -> dict:
    return dict(_state)
