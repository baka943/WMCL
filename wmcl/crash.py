# SPDX-License-Identifier: GPL-3.0-or-later

"""崩溃日志摘要：把 latest.log / crash-reports 里真正有用的几十行挑出来。"""
from __future__ import annotations

import re
from pathlib import Path

from . import instance as instance_cfg
from .config import Paths

BAD, OK = "✖ ", "✅ "

# (正则, 解释)
HINTS = [
    (r"java\.lang\.OutOfMemoryError|Java heap space",
     "内存不足：把 memory_max 调大（8G 机器别超过 4096），或减少模组/关掉浏览器"),
    (r"Incompatible mod set|incompatible mods",
     "模组组合不兼容：看下面的 requires / missing 行，通常是某个模组要的版本不对"),
    (r"Missing or unsupported mandatory dependencies",
     "缺少前置模组：按提示把 requires 里的模组装上"),
    (r"Duplicate mods|duplicate mod",
     "同一个模组装了两份：删掉重复的那个 jar"),
    (r"java\.lang\.ClassNotFoundException|NoClassDefFoundError",
     "缺类：多半是加载器/库不匹配，或者用了需要更高 Java 的模组"),
    (r"Unsupported class file major version",
     "Java 版本太新：换回该 MC 版本要求的 JDK"),
    (r"Pixel format not accelerated|GLFW error|Failed to create window",
     "图形初始化失败：检查 SDL_VIDEO_DRIVER=wayland、MESA_LOADER_DRIVER_OVERRIDE=crocus"),
    (r"Unsupported OS|EXCEPTION_ACCESS_VIOLATION",
     "JVM 层崩溃：先去掉自定义 JVM 参数（尤其 -XX 和 -Dorg.lwjgl）再试"),
]

NOISE = re.compile(r"^\s*(at |\.\.\. \d+ more|#\s*\d+\s+pc|$)")


def _newest(paths: list[Path]) -> Path | None:
    return max(paths, key=lambda p: p.stat().st_mtime) if paths else None


def find_log(vid: str | None) -> tuple[Path | None, str]:
    """返回 (文件, 'crash'|'log')；没指定实例就从所有实例里找最新的。"""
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
    print(f"日志：{path}（{len(lines)} 行）\n")

    if kind == "crash":
        for i, line in enumerate(lines):
            if line.startswith("Description:"):
                print("  崩溃描述：" + line.split(":", 1)[1].strip())
                break

    hits: list[str] = []
    for pat, hint in HINTS:
        if re.search(pat, text, re.I):
            hits.append(f"  {BAD}{hint}")
    if hits:
        print("可能原因：")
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
        print("关键行：")
        for line in key:
            print("  " + line[:160])
        print()

    print("末尾 15 行：")
    for line in lines[-15:]:
        print("  " + line[:160])

    if full:
        print("\n----- 原始内容 -----")
        print(text)
    return 0


def run(vid: str | None, full: bool = False) -> int:
    path, kind = find_log(vid)
    if not path:
        where = f"instances/{vid}/" if vid else "instances/"
        print(f"没找到日志：{where}logs/latest.log 或 crash-reports/crash-*.txt")
        print("先启动一次，崩了再来。")
        return 2
    return summarize(path, kind, full)
