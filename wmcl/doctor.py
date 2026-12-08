# SPDX-License-Identifier: GPL-3.0-or-later

"""环境体检：内存 / Java / 库完整性 / 磁盘 / Wayland 环境变量。

面向老机器（8G 内存 + HD4600）设计的「启动前先看一眼」工具，
不联网、不改任何文件，只输出结论和建议。
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

from . import instance as instance_cfg
from .config import Paths
from .java import java_major, required_major, user_java_path, _pool_candidates, _system_candidates

OK, WARN, BAD = "✅", "⚠️ ", "✖ "

# 给系统自身 + 显存映射留的余量（MB）
SYSTEM_RESERVE = 1500


def _meminfo() -> tuple[int, int]:
    """返回 (MemTotal, MemAvailable)，单位 MB；读不到就返回 (0, 0)。"""
    try:
        kv = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            k, _, v = line.partition(":")
            kv[k.strip()] = int(v.strip().split()[0])  # kB
        return kv.get("MemTotal", 0) // 1024, kv.get("MemAvailable", 0) // 1024
    except Exception:
        return 0, 0


def _java_report(settings: dict, version: dict | None) -> list[tuple[str, str]]:
    rows = []
    need = required_major(version) if version else 0
    if settings.get("java_path"):
        p = user_java_path(settings["java_path"])
        if p.exists():
            got = java_major(p)
            mark = OK if (not need or got >= need) else WARN
            rows.append((mark, f"java_path = {p}（Java {got}"
                              + (f"，需要 {need}）" if need else "，未指定实例）")))
        else:
            rows.append((BAD, f"java_path 指向的文件不存在：{p}"))
    else:
        rows.append((OK, "java_path 未设置（按版本自动挑）"))

    pool = _pool_candidates()
    if pool:
        rows.append((OK, f"runtime 里已备 JDK：{', '.join(p.name for p in pool)}"))
    else:
        rows.append((WARN, "runtime/ 下没有自备 JDK（缺了会尝试自动下载）"))

    sysj = _system_candidates()
    if sysj:
        got = java_major(sysj[0])
        mark = OK if (not need or got >= need) else WARN
        rows.append((mark, f"系统 java = {sysj[0]}（Java {got}"
                          + (f"，需要 {need}）" if need else "，未指定实例）")))
    else:
        rows.append((WARN, "PATH / JAVA_HOME 里没有 java"))
    return rows


def _instance_report(vid: str | None, meta, settings: dict
                    ) -> tuple[list[tuple[str, str]], dict]:
    rows, cfg = [], {}
    if not vid:
        insts = instance_cfg.list_all()
        if insts:
            shown = ", ".join(f"{i['dir']}({i['version']})" for i in insts[:6])
            rows.append((OK, f"共 {len(insts)} 个实例：{shown}"
                              + (" …" if len(insts) > 6 else "")))
        else:
            rows.append((WARN, "还没有实例（wmcl install <版本> 会自动建一个）"))
        return rows, cfg

    inst_dir, ver_id, inst = instance_cfg.resolve(vid)
    if not (Paths.versions / ver_id / f"{ver_id}.json").exists():
        rows.append((BAD, f"实例 {inst_dir} 指向的版本 {ver_id} 没安装"
                          f"（versions/{ver_id}/ 下没有版本 json）"))
        return rows, {}

    cfg = instance_cfg.merged(settings, inst_dir)
    try:
        version = meta.resolve(ver_id)
    except Exception as exc:
        rows.append((BAD, f"读不到版本 json：{exc}"))
        return rows, cfg
    gdir = Paths.instances / inst_dir
    rows.append((OK, f"实例 {inst_dir} → 版本 {ver_id}"))
    rows.append((OK if gdir.exists() else WARN,
                 f"实例目录：{gdir}" + ("" if gdir.exists() else "（不存在，启动时会创建）")))

    if version:
        from .rules import libraries_for
        expected = []
        for lib in libraries_for(version):
            art = (lib.get("downloads") or {}).get("artifact")
            if art:
                expected.append(Paths.libraries / art["path"])
        missing = [p for p in expected if not p.exists()]
        if missing:
            rows.append((BAD, f"库缺失 {len(missing)}/{len(expected)}，例如 {missing[0].name}"))
        else:
            rows.append((OK, f"classpath 完整（{len(expected)} 项）"))
        jar = Paths.versions / ver_id / f"{ver_id}.jar"
        parent = version.get("inheritsFrom")
        pjar = Paths.versions / parent / f"{parent}.jar" if parent else None
        if jar.exists() or (pjar and pjar.exists()):
            rows.append((OK, "版本 jar 存在"))
        else:
            rows.append((BAD, "版本 jar 缺失，重新 install / neoforge 一次"))
        idx = (version.get("assetIndex") or {}).get("id") or ver_id
        aindex = Paths.assets / "indexes" / f"{idx}.json"
        rows.append((OK if aindex.exists() else WARN,
                     f"assets index：{aindex.name}" + ("" if aindex.exists() else " 缺失（会重下）")))
    return rows, cfg


def run(vid: str | None, meta, settings: dict) -> int:
    print("WMCL — 环境体检\n")

    rows: list[tuple[str, str]] = []

    total, avail = _meminfo()
    if total:
        rows.append((OK, f"内存：总 {total} MB，可用 {avail} MB"))
        if total <= 8600:
            rows.append((WARN, f"内存不大（{total}MB）：Xmx 建议 ≤{max(2048, total - SYSTEM_RESERVE - 1024)}，"
                              "启动前关掉浏览器等大头"))
    else:
        rows.append((WARN, "读不到 /proc/meminfo（非 Linux？）"))

    usage = shutil.disk_usage(str(Paths.root if Paths.root.exists() else Path.home()))
    free_g = usage.free / 2**30
    rows.append((OK if free_g >= 5 else WARN, f"磁盘剩余 {free_g:.1f} GB"))

    inst_rows, cfg = _instance_report(vid, meta, settings)
    rows += inst_rows

    xmx = cfg.get("memory_max")
    if xmx and total and avail:
        if xmx + SYSTEM_RESERVE > avail:
            suggest = max(1024, (avail - SYSTEM_RESERVE) // 512 * 512)
            rows.append((BAD, f"Xmx={xmx}MB + 系统余量 {SYSTEM_RESERVE}MB 超过可用 {avail}MB，"
                              f"很可能 OOM/狂用 swap；建议临时改成 {suggest}"))
        else:
            rows.append((OK, f"Xmx={xmx}MB，可用 {avail}MB，余量够"))

    version = None
    _vd = instance_cfg.version_of(vid) if vid else None
    if _vd and (Paths.versions / _vd / f"{_vd}.json").exists():
        try:
            version = meta.resolve(_vd)   # 只读本地 json，命中版本必然已落盘
        except Exception:
            version = None
    rows += _java_report(settings, version)

    env = (cfg.get("env") or {})
    if env.get("SDL_VIDEO_DRIVER"):
        rows.append((OK, f"SDL_VIDEO_DRIVER={env['SDL_VIDEO_DRIVER']}"))
    elif os.environ.get("WAYLAND_DISPLAY"):
        rows.append((WARN, "当前是 Wayland 会话但没设 SDL_VIDEO_DRIVER=wayland，"
                          "1.13+ 可能退回 XWayland；可在 settings.json 里设 SDL_VIDEO_DRIVER"))
    else:
        rows.append((OK, "未设置 SDL_VIDEO_DRIVER（非 Wayland 会话，用默认即可）"))
    if "MESA_LOADER_DRIVER_OVERRIDE" in env:
        rows.append((OK, f"MESA_LOADER_DRIVER_OVERRIDE={env['MESA_LOADER_DRIVER_OVERRIDE']}"))

    for mark, text in rows:
        print(f"  {mark} {text}")

    bad = sum(1 for m, _ in rows if m == BAD)
    print()
    print("  体检结果：" + ("有阻塞项，先按上面的 ✖ 处理" if bad else "可以启动"))
    return 1 if bad else 0
