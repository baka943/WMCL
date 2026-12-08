# SPDX-License-Identifier: GPL-3.0-or-later

"""版本元数据：原版 / Fabric / NeoForge 列表，以及 inheritsFrom 的递归解析。"""
from __future__ import annotations

import json

from .config import EP, Paths
from .net import Downloader
from .rules import merge_versions


class Meta:
    def __init__(self, dl: Downloader):
        self.dl = dl
        self._cache: dict[str, dict] = {}
        self._manifest: dict | None = None

    # ---------------------------------------------------------- 原版
    def manifest(self) -> dict:
        # BMCLAPI 会 302 到官方；urlopen 自动跟随
        if self._manifest is None:
            self._manifest = self.dl.get_json_ep(EP["manifest"])
        return self._manifest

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
