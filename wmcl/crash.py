# SPDX-License-Identifier: GPL-3.0-or-later

"""Crash summary: pull the few dozen useful lines out of latest.log / crash-reports."""
from __future__ import annotations

import re
from pathlib import Path

from . import instance as instance_cfg
from .config import Paths

BAD, OK = "✖ ", "✅ "

# (正则, 解释)
HINTS = [
    (r"java\.lang\.OutOfMemoryError|Java heap space",
     "Out of memory: raise memory_max (on an 8G machine stay <= 4096), or drop mods / close browsers"),
    (r"Incompatible mod set|incompatible mods",
     "Incompatible mod set: check the requires / missing lines below; usually one mod wants another version"),
    (r"Missing or unsupported mandatory dependencies",
     "Missing dependencies: install the mods named in requires"),
    (r"Duplicate mods|duplicate mod",
     "The same mod installed twice: delete the duplicate jar"),
    (r"java\.lang\.ClassNotFoundException|NoClassDefFoundError",
     "Missing class: usually a loader/library mismatch, or a mod needing a newer Java"),
    (r"Unsupported class file major version",
     "Java too new: switch back to the JDK this MC version asks for"),
    (r"Pixel format not accelerated|GLFW error|Failed to create window",
     "Graphics init failed: HD4600 needs MESA_LOADER_DRIVER_OVERRIDE=crocus;"
     " native Wayland needs -Dorg.lwjgl.glfw.libname=/usr/lib/libglfw.so"
     " (26.3+ takes SDL_VIDEO_DRIVER=wayland instead)"),
    (r"Unsupported OS|EXCEPTION_ACCESS_VIOLATION",
     "JVM-level crash: remove custom JVM args first (especially -XX and -Dorg.lwjgl) and retry"),
]

NOISE = re.compile(r"^\s*(at |\.\.\. \d+ more|#\s*\d+\s+pc|$)")


def _newest(paths: list[Path]) -> Path | None:
    return max(paths, key=lambda p: p.stat().st_mtime) if paths else None


def find_log(vid: str | None) -> tuple[Path | None, str]:
    """Return (file, 'crash'|'log'); with no instance, pick the newest across all instances."""
    if vid:
        vids = [instance_cfg.resolve(vid)[0]]
    elif Paths.instances.exists():
        vids = [p.name for p in Paths.instances.iterdir() if p.is_dir()]
    else:
        vids = []
    cands: list[tuple[Path, str]] = []
    for v in vids:
        base = Paths.instances / v
        cands += [(p, "crash") for p in (base / "crash-reports").glob("crash-*.txt")]
        p = base / "logs" / "latest.log"
        if p.exists():
            cands.append((p, "log"))
    if not cands:
        return None, ""
    cands.sort(key=lambda it: it[0].stat().st_mtime, reverse=True)
    return cands[0]


def summarize(path: Path, kind: str, full: bool = False) -> int:
    text = path.read_text("utf-8", "replace")
    lines = text.splitlines()
    print(f"log: {path} ({len(lines)} lines)\n")

    if kind == "crash":
        for i, line in enumerate(lines):
            if line.startswith("Description:"):
                print("  crash description: " + line.split(":", 1)[1].strip())
                break

    hits: list[str] = []
    for pat, hint in HINTS:
        if re.search(pat, text, re.I):
            hits.append(f"  {BAD}{hint}")
    if hits:
        print("possible causes:")
        print("\n".join(dict.fromkeys(hits)))
        print()

    caused = list(dict.fromkeys(
        line.strip() for line in lines if line.strip().startswith("Caused by:")))[:5]
    if caused:
        print("Caused by：")
        for line in caused:
            print("  " + line)
        print()

    # 关键异常行（去掉堆栈噪声）
    key = [l.strip() for l in lines
           if re.search(r"(Exception|Error|FAILED|Failed to|Missing|requires)", l)
           and not NOISE.match(l)]
    key = list(dict.fromkeys(key))[:12]
    if key:
        print("key lines:")
        for line in key:
            print("  " + line[:160])
        print()

    print("last 15 lines:")
    for line in lines[-15:]:
        print("  " + line[:160])

    if full:
        print("\n----- raw content -----")
        print(text)
    return 0


def run(vid: str | None, full: bool = False) -> int:
    path, kind = find_log(vid)
    if not path:
        where = f"instances/{vid}/" if vid else "instances/"
        print(f"no log found: {where}logs/latest.log or crash-reports/crash-*.txt")
        print("launch once, crash, and come back.")
        return 2
    return summarize(path, kind, full)
