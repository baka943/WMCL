# SPDX-License-Identifier: GPL-3.0-or-later

"""Loader install: Fabric (profile json) and NeoForge (installer.jar + processors).

The key to NeoForge: the official installer.jar carries install_profile.json and
version.json, so unpacking and reading them is enough -- no need for the
/api/maven/versions endpoint that keeps getting reset.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

from .config import EP, Paths
from . import instance
from .install import install_libraries, install_vanilla
from .maven import Coord, ensure_maven, jar_main_class
from .net import Downloader, Task

PLACEHOLDER = re.compile(r"\{([A-Z0-9_]+)\}")


# ---------------------------------------------------------------- Fabric

def install_fabric(mc: str, loader: str, dl: Downloader, meta, progress=None) -> dict:
    Paths.ensure()
    install_vanilla(mc, dl, meta, progress=progress, make_instance=False)

    profile = meta.fabric_profile(mc, loader)
    vid = f"fabric-loader-{loader}-{mc}"
    vdir = Paths.versions / vid
    vdir.mkdir(parents=True, exist_ok=True)
    profile["id"] = vid
    profile.setdefault("inheritsFrom", mc)
    (vdir / f"{vid}.json").write_text(json.dumps(profile, ensure_ascii=False, indent=1), "utf-8")

    print(f"Downloading Fabric {loader} dependencies...")
    install_libraries(profile, dl, progress=progress)
    instance.ensure(vid)
    print(f"Fabric instance ready: {vid}")
    return meta.resolve(vid)


# ---------------------------------------------------------------- NeoForge

def _extract_installer(jar: Path, work: Path) -> tuple[dict, dict]:
    with zipfile.ZipFile(jar) as zf:
        profile = json.loads(zf.read("install_profile.json").decode("utf-8"))
        version = json.loads(zf.read("version.json").decode("utf-8"))
        zf.extractall(work)
    return profile, version


class _Ctx:
    """Placeholder lookup for a processor."""

    def __init__(self, root: Path, mc_jar: Path, installer: Path, workdir: Path, version: str):
        self.workdir = workdir
        self.values = {
            "SIDE": "client",
            "ROOT": str(root),
            "MINECRAFT_JAR": str(mc_jar),
            "INSTALLER": str(installer),
            "MINECRAFT_VERSION": version,
            "LIBRARY_DIR": str(Paths.libraries),
        }

    def resolve_data(self, spec: str) -> str:
        spec = spec.strip()
        if spec.startswith("'") and spec.endswith("'"):
            return spec[1:-1]
        if spec.startswith("[") and spec.endswith("]"):
            coord = Coord.parse(spec[1:-1])
            dest = Paths.libraries / coord.path
            if dest.exists():
                return str(dest)
            return str(ensure_maven_soft(coord))
        if spec.startswith("/"):
            return str(self.workdir / spec.lstrip("/"))
        return spec

    def expand(self, text: str) -> str:
        def sub(m: re.Match) -> str:
            key = m.group(1)
            return self.values.get(key, m.group(0))
        return PLACEHOLDER.sub(sub, text)


def ensure_maven_soft(coord: Coord) -> Path:
    """Download; on 404 return the expected path (that file is usually a previous processor output)."""
    dest = Paths.libraries / coord.path
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    from .net import DownloadError
    dl = Downloader()
    try:
        return ensure_maven(coord, dl)
    except DownloadError:
        return dest


def run_processors(profile: dict, ctx: _Ctx, java: Path, workdir: Path) -> None:
    procs = [p for p in profile.get("processors", []) if "client" in (p.get("sides") or ["client"])]
    print(f"Running {len(procs)} processors (client)...")
    for idx, proc in enumerate(procs, 1):
        jar_coord = Coord.parse(proc["jar"])
        jar = ensure_maven_soft(jar_coord)
        if not jar.exists():
            raise RuntimeError(f"processor {idx}: jar not found: {jar}")
        main = jar_main_class(jar)
        if not main:
            raise RuntimeError(f"processor {idx}: jar has no Main-Class: {jar.name}")

        cp = [str(jar)]
        for entry in proc.get("classpath", []):
            cp.append(str(ensure_maven_soft(Coord.parse(entry))))

        argv = [str(java), "-Xmx1G", "-cp", ":".join(dict.fromkeys(cp)), main]
        for raw in proc.get("args", []):
            if raw.startswith("{") and raw.endswith("}"):
                key = raw[1:-1]
                spec = (profile.get("data") or {}).get(key, {}).get("client")
                if spec is None:  # 少数情况 data 里没有，直接当占位符处理
                    argv.append(ctx.expand(raw))
                else:
                    argv.append(ctx.resolve_data(spec))
            elif (raw.startswith("[") and raw.endswith("]")) or raw.startswith("/"):
                argv.append(ctx.resolve_data(raw))  # 直接内联 maven 坐标或安装器内路径
            else:
                argv.append(ctx.expand(raw))

        print(f"  [{idx}/{len(procs)}] {main}")
        res = subprocess.run(argv, cwd=workdir, capture_output=True, text=True)
        if res.returncode != 0:
            tail = "\n".join((res.stdout + res.stderr).strip().splitlines()[-25:])
            raise RuntimeError(f"processor failed ({main}, exit={res.returncode}):\n{tail}")


def install_neoforge(mc: str, nfver: str, java: Path, dl: Downloader, meta, progress=None) -> dict:
    Paths.ensure()
    install_vanilla(mc, dl, meta, progress=progress, make_instance=False)

    rid = f"neoforge-{nfver}"
    installer = Paths.runtime / "installers" / f"{rid}-installer.jar"
    if not installer.exists():
        print(f"Downloading NeoForge installer {nfver} (BMCLAPI)...")
        dl.download(Task(url=EP["maven"].format(
            path=f"net/neoforged/neoforge/{nfver}/neoforge-{nfver}-installer.jar"),
            dest=installer))

    work = Paths.runtime / "installer" / rid
    if work.exists():
        shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    profile, version = _extract_installer(installer, work)

    vid = version.get("id") or rid
    vdir = Paths.versions / vid
    vdir.mkdir(parents=True, exist_ok=True)
    version.setdefault("inheritsFrom", mc)
    version["id"] = vid
    (vdir / f"{vid}.json").write_text(json.dumps(version, ensure_ascii=False, indent=1), "utf-8")

    print("Downloading NeoForge runtime libraries...")
    install_libraries(version, dl, progress=progress)
    print("Downloading installer dependencies...")
    install_libraries(profile, dl, progress=progress)

    mc_jar = Paths.versions / mc / f"{mc}.jar"
    ctx = _Ctx(Paths.root, mc_jar, installer, work, mc)
    run_processors(profile, ctx, java, work)

    instance.ensure(vid)
    print(f"NeoForge instance ready: {vid}")
    return meta.resolve(vid)
