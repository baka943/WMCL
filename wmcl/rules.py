# SPDX-License-Identifier: GPL-3.0-or-later

"""Rule filtering (os / arch / features) and version JSON merging."""
from __future__ import annotations

import platform

OS_NAME = {"Linux": "linux", "Windows": "windows", "Darwin": "osx"}.get(platform.system(), "linux")
OS_ARCH = "x86" if platform.machine() in ("i386", "i686") else "x86_64"


def _rule_hit(rule: dict, features: dict | None) -> bool:
    os_rule = rule.get("os")
    if os_rule:
        if "name" in os_rule and os_rule["name"] != OS_NAME:
            return False
        if "arch" in os_rule and os_rule["arch"] != OS_ARCH:
            return False
        if "version" in os_rule:
            import re
            if not re.search(os_rule["version"], platform.release()):
                return False
    feat_rule = rule.get("features", {})
    for key, want in feat_rule.items():
        if bool((features or {}).get(key, False)) != bool(want):
            return False
    return True


def allowed(rules: list[dict] | None, features: dict | None = None) -> bool:
    """No rules = allowed; with rules: deny by default, any matching rule applies its action."""
    if not rules:
        return True
    result = False
    for rule in rules:
        if _rule_hit(rule, features):
            result = rule.get("action", "allow") == "allow"
    return result


def libraries_for(version: dict, features: dict | None = None) -> list[dict]:
    out = []
    for lib in version.get("libraries", []):
        if allowed(lib.get("rules"), features):
            out.append(lib)
    return out


def merge_versions(child: dict, parent: dict) -> dict:
    """Merge the inheritsFrom chain into one directly usable version description."""
    merged = dict(parent)
    merged.update({k: v for k, v in child.items()
                   if k not in ("libraries", "arguments")})
    merged["inheritsFrom"] = child.get("inheritsFrom", parent.get("inheritsFrom"))
    merged["libraries"] = list(parent.get("libraries", [])) + list(child.get("libraries", []))

    if "arguments" in parent or "arguments" in child:
        args = {"game": [], "jvm": []}
        for src in (parent, child):
            a = src.get("arguments") or {}
            args["game"] += a.get("game", [])
            args["jvm"] += a.get("jvm", [])
        merged["arguments"] = args
    if "minecraftArguments" in child and "minecraftArguments" not in merged:
        merged["minecraftArguments"] = child["minecraftArguments"]
    # 保留 child 的真实 id 便于日志
    merged["id"] = child.get("id", parent.get("id"))
    return merged
