# SPDX-License-Identifier: GPL-3.0-or-later

"""版本元数据：原版 / Fabric / NeoForge 列表，以及 inheritsFrom 的递归解析。

版本清单（version_manifest_v2.json）有几百 KB，冷启动拉一次要一两秒。
这里做三级缓存：内存 → 磁盘 → 网络，磁盘那份过期了也先用，由调用方决定
要不要在后台刷新，这样「按 N」永远不用等网络。
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from .config import EP, Paths
from .net import Downloader
from .rules import merge_versions


CACHE_TTL = 6 * 3600          # 6 小时内直接用磁盘缓存，不再拉
CACHE_MAX_AGE = 30 * 86400    # 超过 30 天就当没有：别推荐半年前的版本


def _cache_path() -> Path:
    """清单缓存落在 WMCL_HOME/cache/，跟账号库同一个根。"""
    return Paths.root / "cache" / "manifest.json"


class Meta:
    def __init__(self, dl: Downloader):
        self.dl = dl
        self._cache: dict[str, dict] = {}
        self._manifest: dict | None = None
        self._lock = threading.Lock()
        self._stale = False               # 磁盘那份过期了，调用方可以后台刷

    # ---------------------------------------------------------- 原版
    def manifest(self) -> dict:
        """版本清单：内存 → 磁盘 → 网络，只有最后一级会卡住。

        磁盘过期（>CACHE_TTL）也先返回，标记 stale；要不要刷新交给调用方，
        这样界面永远不用为了按 N 等网络。
        """
        if self._manifest is not None:
            return self._manifest
        with self._lock:                  # 双检：后台线程可能刚好拉完
            if self._manifest is not None:
                return self._manifest
            data, age = self._read_cache()
            if data is not None:
                self._manifest = data
                self._stale = age > CACHE_TTL
                return data
            return self._fetch()

    def refresh_manifest(self) -> dict:
        """强制联网拉一次并写盘；失败就报给调用方，旧数据仍然可用。"""
        with self._lock:
            return self._fetch()

    @property
    def stale(self) -> bool:
        """手上的清单是不是已经过期（该在后台刷一次）。"""
        return self._stale

    @property
    def has_manifest(self) -> bool:
        return self._manifest is not None

    def _fetch(self) -> dict:
        # BMCLAPI 会 302 到官方；urlopen 自动跟随。调用前须持锁
        data = self.dl.get_json_ep(EP["manifest"])
        self._manifest = data
        self._stale = False
        self._write_cache(data)
        return data

    def _read_cache(self) -> tuple[dict | None, float]:
        """返回 (清单, 缓存年龄秒)。读不动或太旧都当没有。"""
        path = _cache_path()
        try:
            age = time.time() - path.stat().st_mtime
        except OSError:
            return None, 0.0
        if age > CACHE_MAX_AGE:
            return None, age
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            return None, age
        if not isinstance(data, dict) or not data.get("versions"):
            return None, age
        return data, age

    def _write_cache(self, data: dict) -> None:
        """原子写：先落 .tmp 再 replace，断电不会留半截 JSON。"""
        path = _cache_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, separators=(",", ":")), "utf-8")
            tmp.replace(path)
        except OSError:
            pass                          # 缓存写不成不影响启动

    def _manifest_entry(self, vid: str) -> dict | None:
        try:
            for v in self.manifest().get("versions", []):
                if v.get("id") == vid:
                    return v
        except Exception:
            pass
        return None

    def release_versions(self) -> list[dict]:
        data = self.manifest()
        out = [v for v in data["versions"] if v["type"] == "release"]
        return out

    def version_json(self, vid: str) -> dict:
        """拿某个版本的 json，并缓存到本地 versions/<id>/<id>.json。"""
        cache = Paths.versions / vid / f"{vid}.json"
        if cache.exists():
            try:
                return json.loads(cache.read_text("utf-8"))
            except Exception:
                pass
        # 清单里的 url 带 /v1/packages/<sha1>/，可以验内容；镜像那份过期就自动换官方
        entry = self._manifest_entry(vid)
        if entry and entry.get("url"):
            url, sha1 = entry["url"], entry.get("sha1")
            raw = self.dl.get_bytes_verified(url, sha1=sha1, candidates=self.dl.mirrorize(url))
            data = json.loads(raw.decode("utf-8"))
        else:
            data = self.dl.get_json_ep(EP["version_json"].format(id=vid))
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        return data

    def resolve(self, vid: str, _depth: int = 0) -> dict:
        """展平 inheritsFrom 链。"""
        if vid in self._cache:
            return self._cache[vid]
        if _depth > 6:
            raise RuntimeError(f"inheritsFrom 过深：{vid}")
        data = self.version_json(vid)
        parent_id = data.get("inheritsFrom")
        if parent_id:
            parent = self.resolve(parent_id, _depth + 1)
            data = merge_versions(data, parent)
        self._cache[vid] = data
        return data

    # ---------------------------------------------------------- Fabric
    def fabric_loaders(self, mc: str) -> list[dict]:
        return self.dl.get_json_ep(EP["fabric_loaders"].format(mc=mc))

    def fabric_profile(self, mc: str, loader: str) -> dict:
        return self.dl.get_json_ep(EP["fabric_json"].format(mc=mc, loader=loader))

    # ---------------------------------------------------------- NeoForge
    def neoforge_versions(self, mc: str) -> list[dict]:
        try:
            return self.dl.get_json_ep(EP["neoforge_list"].format(mc=mc))
        except Exception:
            return []

    # ---------------------------------------------------------- 本地
    def installed(self) -> list[dict]:
        out = []
        for entry in sorted(Paths.versions.iterdir()) if Paths.versions.exists() else []:
            js = entry / f"{entry.name}.json"
            if not js.exists():
                continue
            try:
                data = json.loads(js.read_text("utf-8"))
            except Exception:
                continue
            out.append({
                "id": entry.name,
                "type": data.get("type", "unknown"),
                "inheritsFrom": data.get("inheritsFrom"),
                "jar": (entry / f"{entry.name}.jar").exists(),
            })
        return out
