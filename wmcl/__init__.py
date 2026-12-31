# SPDX-License-Identifier: GPL-3.0-or-later

"""WMCL -- third-party Minecraft: Java Edition launcher core.

BMCLAPI first, native Wayland, per-instance JVM args, Microsoft sign-in.
"""

__version__ = "1.24.23"

# 包级 re-export 一律走 PEP 562 的模块 __getattr__：谁真的伸手拿再去导入。
# 原来这里是三行即时 re-export，于是 `import wmcl.ansi` 都会先把 meta + net
# （net 17 ms、meta 合计 20 ms）拖进内存，TUI 首帧白付 ~37 ms 的 import 税。
_LAZY = {
    "Paths": (".config", "Paths"),
    "load_settings": (".config", "load_settings"),
    "save_settings": (".config", "save_settings"),
    "Meta": (".meta", "Meta"),
    "Downloader": (".net", "Downloader"),
}


def __getattr__(name: str):
    """`from wmcl import Meta` 仍然能用，但只在这一刻才真正 import 那个模块。"""
    if name in _LAZY:
        mod, attr = _LAZY[name]
        from importlib import import_module
        return getattr(import_module(mod, __name__), attr)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__():
    return sorted(list(globals()) + list(_LAZY))
