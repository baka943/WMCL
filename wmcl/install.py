# SPDX-License-Identifier: GPL-3.0-or-later

"""Install: vanilla (client jar / libraries / assets) plus the shared library downloader."""
from __future__ import annotations

import json
import os
import re
import time

from . import instance
from .config import EP, Paths
from .maven import Coord
from .net import Downloader, Task, human
from .rules import libraries_for


def _nl() -> None:
    """The progress bar redraws in place with \\r; wrap up with an explicit newline or stats glue onto it."""
    import sys
    if sys.stdout.isatty():
        print(flush=True)


# ---------------------------------------------------------------- 库文件

def _os_key() -> str:
    import sys
    if sys.platform == "darwin":
        return "osx"
    if sys.platform.startswith("win"):
        return "windows"
    return "linux"


def natives_key(lib: dict) -> str | None:
    """Old versions name a platform classifier under natives (e.g. natives-linux); None when absent."""
    nat = lib.get("natives") or {}
    if not nat:
        return None
    import sys
    key = nat.get(_os_key()) or nat.get("linux")
    if not key:
        return None
    return key.replace("${arch}", "64" if sys.maxsize > 2 ** 32 else "32")


def _lib_tasks(lib: dict, skip: set[str] | None = None) -> list[Task]:
    """Turn one library entry into download tasks.

    Regular libraries use downloads.artifact; old versions (lwjgl 2 / jinput)
    keep their native only in downloads.classifiers with no artifact, so it must
    be fetched per platform -- otherwise we build a classifier-less URL that does
    not exist (jinput-platform 404 on 1.12.2).
    """
    out: list[Task] = []
    dl = lib.get("downloads") or {}
    art = dl.get("artifact")
    if art and not (skip and art["path"] in skip):
        out.append(Task(url=art["url"], dest=Paths.libraries / art["path"],
                        sha1=art.get("sha1"), size=art.get("size")))
    key = natives_key(lib)
    cl = (dl.get("classifiers") or {}).get(key) if key else None
    if cl and not (skip and cl["path"] in skip):
        out.append(Task(url=cl["url"], dest=Paths.libraries / cl["path"],
                        sha1=cl.get("sha1"), size=cl.get("size")))
    if out or art or cl is not None:
        return out  # 有平台包的库到此为止，别再用 maven 坐标拼一个不存在的通用 jar
    # 既没 artifact 也没平台包：按 maven 坐标猜一个通用 jar
    name = lib.get("name")
    if not name:
        return []
    try:
        coord = Coord.parse(name)
    except ValueError:
        return []
    if skip and coord.path in skip:
        return []
    return [Task(url=EP["maven"].format(path=coord.path),
                 dest=Paths.libraries / coord.path)]


def install_libraries(version: dict, dl: Downloader, skip: set[str] | None = None,
                      progress=None) -> None:
    tasks = []
    for lib in libraries_for(version):
        tasks.extend(_lib_tasks(lib, skip))
    # 去重（同 path 只下一次）
    seen, uniq = set(), []
    for t in tasks:
        if str(t.dest) in seen:
            continue
        seen.add(str(t.dest))
        uniq.append(t)
    total = sum(t.size or 0 for t in uniq)
    print(f"  libraries: {len(uniq)} files / {human(total)}, downloading...")
    t0 = time.time()
    dl.download_many(uniq, "libraries", progress)
    _nl()
    dt = max(1e-6, time.time() - t0)
    print(f"  libraries done: {dt:.0f}s ({human(total / dt)}/s, "
          f"peak concurrency {dl.stats.get('peak_workers', 0)})")


# ---------------------------------------------------------------- 资源文件

PACKAGE_SHA1 = re.compile(r"/v1/packages/([0-9a-f]{40})/")


def _load_asset_index(version: dict, dl: Downloader, refetch: bool = False) -> dict:
    """Read the asset index; fetch it when missing or forced, verifying the URL sha1 (stale mirror caches)."""
    idx_meta = version["assetIndex"]
    idx_id = idx_meta["id"]
    idx_path = Paths.assets / "indexes" / f"{idx_id}.json"
    if refetch or not idx_path.exists():
        idx_path.parent.mkdir(parents=True, exist_ok=True)
        url = idx_meta["url"]
        m = PACKAGE_SHA1.search(url)
        # 官方 URL 里带着索引自身的 sha1：镜像那份对不上就说明是过期副本，直接不用
        data = dl.get_bytes_verified(url, sha1=m.group(1) if m else None,
                                     candidates=dl.mirrorize(url))
        idx_path.write_text(data.decode("utf-8"), "utf-8")
    return json.loads(idx_path.read_text("utf-8"))


def _asset_tasks(index: dict, names: list[str] | None = None) -> tuple[list[Task], int, int]:
    """Index -> download tasks, deduplicated by hash (one object is often referenced under several names)."""
    objects = index["objects"]
    want = (objects.items() if names is None
            else ((n, objects[n]) for n in names if n in objects))
    tasks: list[Task] = []
    skipped = 0
    total = 0
    seen: set[str] = set()
    for name, obj in want:
        h = obj["hash"]
        if len(h) != 40:
            continue  # 索引坏了，别拿它拼地址
        if h in seen:
            continue
        seen.add(h)
        dest = Paths.assets / "objects" / h[:2] / h
        if dest.exists() and dest.stat().st_size == obj["size"]:
            skipped += 1
            continue
        total += obj["size"]
        tasks.append(Task(
            url=f"https://resources.download.minecraft.net/{h[:2]}/{h}",
            dest=dest, sha1=h, size=obj["size"], name=name,
        ))
    return tasks, skipped, total


def install_assets(version: dict, dl: Downloader, progress=None) -> None:
    """Download asset objects. A missing object no longer fails the whole install (one lost sound should not block launch)."""
    if not version.get("assetIndex"):
        return
    if os.environ.get("WMCL_SKIP_ASSETS"):  # 调试/CI 时可跳过巨大的资源包
        print("  skipping assets (WMCL_SKIP_ASSETS)")
        return

    index = _load_asset_index(version, dl)
    print(f"  asset index {version['assetIndex']['id']}: {len(index['objects'])} objects")
    tasks, skipped, total = _asset_tasks(index)
    print(f"  assets: {len(tasks)} to download / {human(total)} ({skipped} already present, skipped)")
    if not tasks:
        return

    t0 = time.time()
    try:
        dl.download_many(tasks, "assets", progress)
    except Exception as exc:
        _nl()
        failed = [t for t, _ in dl.failed]
        names = [t.name for t in failed if t.name]
        print(f"  [warn] {len(failed)} asset downloads failed: {exc}")
        # 常见原因：本地索引缓存是旧的（镜像曾给过过期副本），里面留着服务器上根本
        # 不存在的 hash。删缓存、按 URL 里的 sha1 重拉一遍，只补下真实存在的条目。
        try:
            fresh = _load_asset_index(version, dl, refetch=True)
            real = [n for n in names if n in fresh["objects"]]
            ghost = [n for n in names if n not in fresh["objects"]]
            if ghost:
                print(f"  [warn] index refreshed, {len(ghost)} entries absent from the official index, ignored:"
                      + "、".join(ghost[:3]))
            dl.failed = []
            if real:
                retry, _, _ = _asset_tasks(fresh, real)
                if retry:
                    print(f"  retrying {len(retry)} objects after index refresh...")
                    dl.download_many(retry, "assets", progress)
        except Exception as exc2:
            print(f"  [warn] index refresh failed: {exc2}")
        still = [t for t, _ in dl.failed]
        if still:
            for t in still[:5]:
                print(f"  [warn] missing: {t.name or t.dest.name} ({t.sha1})")
            print(f"  [warn] {len(still)} objects missing; the game still launches,"
                  " but they may show as purple-black blocks or be silent.")

    _nl()
    dt = max(1e-6, time.time() - t0)
    peak = dl.stats.get("peak_workers", 0)
    rate = human(total / dt) + "/s" if total else "-"
    print(f"  assets done: {human(total)} / {dt:.0f}s ({rate}, peak concurrency {peak})")


# ---------------------------------------------------------------- 原版

def install_vanilla(vid: str, dl: Downloader, meta, progress=None,
                    make_instance: bool = True) -> dict:
    """Install vanilla: json + client jar + libraries + assets. Returns the flattened version.

    With make_instance=False only version files are installed, no instance: when
    installing Fabric/NeoForge the vanilla part is just the base it inherits from,
    and creating an instance would add an unused "1.21.1" to the list.
    """
    Paths.ensure()
    version = meta.resolve(vid)
    vdir = Paths.versions / vid
    vdir.mkdir(parents=True, exist_ok=True)

    # 1) client jar
    jar = vdir / f"{vid}.jar"
    downloads = version.get("downloads", {}).get("client")
    if downloads and not jar.exists():
        print(f"downloading client jar: {vid}")
        dl.download(Task(url=EP["client_jar"].format(id=vid), dest=jar,
                         sha1=downloads.get("sha1"), size=downloads.get("size")))
    # 2) libraries
    install_libraries(version, dl, progress=progress)
    # 3) assets
    install_assets(version, dl, progress=progress)
    # 4) 确保版本 json 落盘（供启动器读取）
    vdir.joinpath(f"{vid}.json").write_text(
        json.dumps(meta.version_json(vid), ensure_ascii=False), "utf-8")
    print(f"vanilla {vid} installed:"
          f"{human(sum(p.stat().st_size for p in vdir.rglob('*') if p.is_file()))}")
    # 5) 实例配置：instances/<vid>/instance.json
    if make_instance:
        print(f"instance config: {instance.ensure(vid)}")
    return version
