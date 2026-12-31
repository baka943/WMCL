# SPDX-License-Identifier: GPL-3.0-or-later

"""Wire noctalia colors into WMCL.

noctalia (v5) computes colors: wallpaper extraction, community palettes or custom
ones. WMCL does not guess how it works; it reads one JSON that noctalia renders and
maps 7 roles (title/accent/success/warn/error/muted/body) onto colors.

WMCL accepts two JSON shapes:

1) a flat role table (recommended): rendered by the noctalia template, see
   contrib/noctalia/. Role names may use noctalia names (primary / error / on_surface
   ...) and are folded through _ALIAS.

2) noctalias own palette JSON (~/.config/noctalia/palettes/<Name>.json): uses the
   terminal ANSI colors when terminal exists (they were tuned for a terminal anyway),
   otherwise picks from mPrimary / mError / mOutline.

Read failures never raise: return an empty table plus one error string and the UI
falls back to built-in colors.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from . import ansi

ROLES = ("title", "accent", "ok", "warn", "err", "muted", "label",
         "sel_fg", "sel_bg")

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
    # 选中行（反白高亮）别名
    "selection": "sel_bg",
    "selected": "sel_bg",
    "highlight": "sel_bg",
    "selection_bg": "sel_bg",
    "selected_bg": "sel_bg",
    "on_selection": "sel_fg",
    "selection_fg": "sel_fg",
    "selected_fg": "sel_fg",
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

_state: dict = {"kind": "builtin", "name": "built-in", "path": None, "error": None}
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
    """Shift lightness overall (amount is a -100..100 percentage) to separate warn from ok."""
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
    if low in ("", "default", "builtin", "none", "off", "built-in"):
        return "builtin", None
    if low in ("noctalia", "auto", "follow", "following"):
        return "noctalia", default_path()
    return "file", Path(os.path.expanduser(raw))


def _read(path: Path, mode: str) -> tuple[dict, str | None]:
    """Cached by mtime/size: the UI asks every frame and must not re-read the file each time."""
    try:
        st = path.stat()
    except OSError:
        _cache.update(key=None, roles={}, error=f"theme file not found: {path}")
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
            error = "no recognizable color roles in the theme file"
    except OSError as exc:
        error = f"cannot read the theme file: {exc}"
    except ValueError as exc:
        error = f"theme file is not valid JSON: {exc}"
    _cache.update(key=key, roles=roles, error=error)
    return roles, error


# ---------------------------------------------------------------- 对外
def apply(settings: dict | None = None) -> dict:
    """Apply settings.theme and return its state (for the UI to display)."""
    global _state
    kind, path = spec(settings)
    mode = str((settings or {}).get("theme_mode") or "dark").strip().lower()
    if kind == "builtin":
        ansi.set_palette(None)
        _state = {"kind": "builtin", "name": "built-in", "path": None, "error": None}
        return dict(_state)
    roles, error = _read(path, mode)
    ansi.set_palette(roles or None)
    name = "Noctalia" if kind == "noctalia" else path.name
    _state = {"kind": kind, "name": name, "path": path, "error": error,
              "roles": sorted(roles)}
    return dict(_state)


def state() -> dict:
    return dict(_state)
