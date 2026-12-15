# SPDX-License-Identifier: GPL-3.0-or-later

"""Environment check: memory / Java / library integrity / disk / Wayland env vars.

A "look before you launch" tool built for old machines (8GB RAM + HD4600).
Offline, read-only: prints findings and advice only.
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
    """Return (MemTotal, MemAvailable) in MB; (0, 0) when unreadable."""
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
                              + (f", needs {need})" if need else ", no instance given")))
        else:
            rows.append((BAD, f"java_path points at a missing file: {p}"))
    else:
        rows.append((OK, "java_path unset (auto-pick per version)"))

    pool = _pool_candidates()
    if pool:
        rows.append((OK, f"JDK provisioned under runtime: {', '.join(p.name for p in pool)}"))
    else:
        rows.append((WARN, "no bundled JDK under runtime/ (will try to download when needed)"))

    sysj = _system_candidates()
    if sysj:
        got = java_major(sysj[0])
        mark = OK if (not need or got >= need) else WARN
        rows.append((mark, f"system java = {sysj[0]} (Java {got}"
                          + (f", needs {need})" if need else ", no instance given")))
    else:
        rows.append((WARN, "no java in PATH / JAVA_HOME"))
    return rows


def _instance_report(vid: str | None, meta, settings: dict
                    ) -> tuple[list[tuple[str, str]], dict]:
    rows, cfg = [], {}
    if not vid:
        insts = instance_cfg.list_all()
        if insts:
            shown = ", ".join(f"{i['dir']}({i['version']})" for i in insts[:6])
            rows.append((OK, f"{len(insts)} instances: {shown}"
                              + (" …" if len(insts) > 6 else "")))
        else:
            rows.append((WARN, "no instances yet (wmcl install <version> creates one automatically)"))
        return rows, cfg

    inst_dir, ver_id, inst = instance_cfg.resolve(vid)
    if not (Paths.versions / ver_id / f"{ver_id}.json").exists():
        rows.append((BAD, f"instance {inst_dir} points at version {ver_id}, not installed"
                          f" (no version json under versions/{ver_id}/)"))
        return rows, {}

    cfg = instance_cfg.merged(settings, inst_dir)
    try:
        version = meta.resolve(ver_id)
    except Exception as exc:
        rows.append((BAD, f"cannot read version json: {exc}"))
        return rows, cfg
    gdir = Paths.instances / inst_dir
    rows.append((OK, f"instance {inst_dir} -> version {ver_id}"))
    rows.append((OK if gdir.exists() else WARN,
                 f"instance folder: {gdir}" + ("" if gdir.exists() else " (missing; created on launch)")))

    if version:
        from .rules import libraries_for
        expected = []
        for lib in libraries_for(version):
            art = (lib.get("downloads") or {}).get("artifact")
            if art:
                expected.append(Paths.libraries / art["path"])
        missing = [p for p in expected if not p.exists()]
        if missing:
            rows.append((BAD, f"libraries missing {len(missing)}/{len(expected)}, e.g. {missing[0].name}"))
        else:
            rows.append((OK, f"classpath complete ({len(expected)} entries)"))
        jar = Paths.versions / ver_id / f"{ver_id}.jar"
        parent = version.get("inheritsFrom")
        pjar = Paths.versions / parent / f"{parent}.jar" if parent else None
        if jar.exists() or (pjar and pjar.exists()):
            rows.append((OK, "version jar present"))
        else:
            rows.append((BAD, "version jar missing; run install / neoforge again"))
        idx = (version.get("assetIndex") or {}).get("id") or ver_id
        aindex = Paths.assets / "indexes" / f"{idx}.json"
        rows.append((OK if aindex.exists() else WARN,
                     f"assets index: {aindex.name}" + ("" if aindex.exists() else " missing (will re-download)")))
    return rows, cfg


def run(vid: str | None, meta, settings: dict) -> int:
    print("WMCL - environment check\n")

    rows: list[tuple[str, str]] = []

    total, avail = _meminfo()
    if total:
        rows.append((OK, f"memory: {total} MB total, {avail} MB available"))
        if total <= 8600:
            rows.append((WARN, f"tight memory ({total}MB): Xmx should be <= {max(2048, total - SYSTEM_RESERVE - 1024)},"
                              " close browsers before launching"))
    else:
        rows.append((WARN, "cannot read /proc/meminfo (non-Linux?)"))

    usage = shutil.disk_usage(str(Paths.root if Paths.root.exists() else Path.home()))
    free_g = usage.free / 2**30
    rows.append((OK if free_g >= 5 else WARN, f"disk free {free_g:.1f} GB"))

    inst_rows, cfg = _instance_report(vid, meta, settings)
    rows += inst_rows

    xmx = cfg.get("memory_max")
    if xmx and total and avail:
        if xmx + SYSTEM_RESERVE > avail:
            suggest = max(1024, (avail - SYSTEM_RESERVE) // 512 * 512)
            rows.append((BAD, f"Xmx={xmx}MB + {SYSTEM_RESERVE}MB system reserve exceeds {avail}MB available,"
                              f" likely OOM or heavy swap; try {suggest} for now"))
        else:
            rows.append((OK, f"Xmx={xmx}MB, {avail}MB available, headroom is fine"))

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
        rows.append((WARN, "Wayland session but SDL_VIDEO_DRIVER=wayland is unset;"
                          " 1.13+ may fall back to XWayland; set SDL_VIDEO_DRIVER in settings.json"))
    else:
        rows.append((OK, "SDL_VIDEO_DRIVER unset (non-Wayland session; default is fine)"))
    if "MESA_LOADER_DRIVER_OVERRIDE" in env:
        rows.append((OK, f"MESA_LOADER_DRIVER_OVERRIDE={env['MESA_LOADER_DRIVER_OVERRIDE']}"))

    for mark, text in rows:
        print(f"  {mark} {text}")

    bad = sum(1 for m, _ in rows if m == BAD)
    print()
    print("  result: " + ("blocking items found, fix the X lines above" if bad else "ready to launch"))
    return 1 if bad else 0
