# SPDX-License-Identifier: GPL-3.0-or-later

"""Per-instance config: one instance = instances/<folder>/, pointing at versions/<version id>.

The same version can back several instances (survival / redstone test / modded), each
with its own gameDir (saves, mods, logs, resource packs), while assets / libraries /
client jar are shared globally and never downloaded twice.

instance.json must carry version; a missing version is a broken instance and the TUI
says "version missing" rather than guessing.
Priority: instance instance.json > global settings.json > built-in defaults.
Creating an instance writes every key as the current global value (not null), so the
file shows what is really in use; env merges key by key, jvm_args_extra appends to
global jvm_args.
"""
from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

from .config import Paths, load_settings

FILE = "instance.json"

def defaults(settings: dict | None = None) -> dict:
    """Template defaults = the current global settings (not null, so the file shows what is in use)."""
    s = settings if settings is not None else load_settings()
    return {
        "version": "",              # 指向 versions/<version>，空则用目录名
        "name": "",                 # 显示名，空则用目录名
        "memory_min": s.get("memory_min", 1024),
        "memory_max": s.get("memory_max", 3072),
        "jvm_args_extra": [],       # 追加到全局 jvm_args 后面的额外参数
        "env": {},                  # 按键合并到全局 env 之上
        "java_path": s.get("java_path") or "",
        "width": s.get("width", 848),
        "height": s.get("height", 480),
    }

_BAD_NAME = re.compile(r'[\\/:*?"<>|\s]')


def path(name: str) -> Path:
    return Paths.instances / name / FILE


def load(name: str) -> dict:
    p = path(name)
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text("utf-8"))
    except Exception as exc:
        print(f"[warn] {p} could not be parsed, ignoring instance config: {exc}")
        return {}
    if not isinstance(data, dict):
        return {}
    # 严格按当前结构读：旧版的 jvm_args、null 之类一律当没有，不做兼容转换
    return {k: v for k, v in data.items() if k in defaults({}) and v is not None}


def save(name: str, data: dict, base: dict | None = None) -> Path:
    p = path(name)
    p.parent.mkdir(parents=True, exist_ok=True)
    # 用「当前全局配置的值」补齐缺失键，让文件始终展示全部可调项且没有 null。
    # version 不会被覆盖写成空：没有新值就沿用磁盘上原有的，再退化成目录名。
    full = defaults(base)
    # 磁盘上已有的值优先于「当前全局」：只改内存不该把名字/窗口顺手重置。
    full.update({k: v for k, v in load(name).items() if k in full})
    full.update({k: v for k, v in data.items() if k in full})
    # version 为空就让它空着，交给 resolve() 用目录名兜底。
    # 绝不在这里写成 name：老实例是「目录名 == 版本 id」，一旦改名，
    # 这里补出来的 version 会变成新目录名，等于把版本指向一个不存在的 id。
    p.write_text(json.dumps(full, ensure_ascii=False, indent=2), "utf-8")
    return p


def write_template(name: str, version: str | None = None,
                   settings: dict | None = None) -> Path:
    """Write a fully populated instance config: defaults come from current globals (global is not overwritten)."""
    data = defaults(settings)
    data["version"] = version or name
    data["name"] = name
    return save(name, data, base=settings)


def ensure(version: str) -> Path:
    """Called after a version install: ensure an instance pointing at it exists (folder defaults to the version id)."""
    p = path(version)
    if p.exists():
        return p
    return write_template(version, version=version)


def new(version: str, name: str | None = None) -> Path:
    """Create an instance; name defaults to the version id, deduplicated as -2, -3 when taken."""
    if not (Paths.versions / version / f"{version}.json").exists():
        raise FileNotFoundError(f"Version {version} is not installed; run wmcl install {version} first")
    if name is not None:
        name = name.strip()
        if not name:
            raise ValueError("Instance name must not be empty")
        if _BAD_NAME.search(name):
            raise ValueError('Instance name must not contain \\ / : * ? " < > | or spaces')
        if (Paths.instances / name).exists():
            raise FileExistsError(f"Instance {name} already exists (wmcl instance list shows the current ones)")
        target = name
    else:
        target, n = version, 2
        while (Paths.instances / target).exists():
            target = f"{version}-{n}"
            n += 1
    Paths.instances.mkdir(parents=True, exist_ok=True)
    return write_template(target, version=version)


def _check_name(name: str) -> str:
    name = name.strip()
    if not name:
        raise ValueError("Instance name must not be empty")
    if _BAD_NAME.search(name):
        raise ValueError('Instance name must not contain \\ / : * ? " < > | or spaces')
    return name


def _unique_copy_name(base: str) -> str:
    target, n = f"{base}-copy", 2
    while (Paths.instances / target).exists():
        target = f"{base}-copy{n}"
        n += 1
    return target


def size_of(name: str) -> int:
    """Bytes used by an instance folder, so remove/copy can warn first."""
    d = Paths.instances / name
    if not d.is_dir():
        return 0
    total = 0
    for root, _dirs, files in os.walk(d):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def remove(name: str) -> Path:
    """Remove the whole instance folder (saves, mods, logs included). Callers must confirm first."""
    d = Paths.instances / name
    if not d.is_dir():
        raise FileNotFoundError(f"Instance {name} does not exist")
    shutil.rmtree(d)
    return d


def clone(src: str, name: str | None = None) -> Path:
    """Copy an instance: saves, mods, config, logs and instance.json travel together.

    name defaults to <src>-copy / -copy2; after copying, the config name is set to the
    new folder, while the version pointer stays (assets / libraries are shared globally,
    so nothing is re-downloaded).
    """
    s = Paths.instances / src
    if not s.is_dir():
        raise FileNotFoundError(f"Instance {src} does not exist")
    if name is not None:
        target = _check_name(name)
        if (Paths.instances / target).exists():
            raise FileExistsError(f"Instance {target} already exists")
    else:
        target = _unique_copy_name(src)
    shutil.copytree(s, Paths.instances / target, symlinks=False)
    ver = version_of(src)
    if not ver:
        raise RuntimeError(f"Instance {src} instance.json has no version; fix it with "
                           f"wmcl instance set {src} --version <version id> before copying")
    data = load(target) or {}
    data["version"] = ver
    data["name"] = target
    save(target, data)
    return Paths.instances / target


def rename(old: str, new: str) -> Path:
    """Rename an instance: folder and instance.json name move together, version stays explicit."""
    s = Paths.instances / old
    if not s.is_dir():
        raise FileNotFoundError(f"Instance {old} does not exist")
    target = _check_name(new)
    if target == old:
        raise ValueError("Old and new names are the same")
    dst = Paths.instances / target
    if dst.exists():
        raise FileExistsError(f"Instance {target} already exists")
    ver = version_of(old)                 # 必须在 rename 之前算
    s.rename(dst)
    data = load(target) or {}
    data["version"] = ver
    data["name"] = target
    try:
        save(target, data)
    except OSError:
        dst.rename(s)                     # 配置没写进去就把目录挪回去，别留个改了一半的实例
        raise
    return dst


def resolve(target: str) -> tuple[str, str, dict]:
    """Resolve an instance folder name or installed version id into (folder, version id, config).

    With instance.json, only its version counts (missing is an error, no guessing from
    the folder name); without a config file, launching a same-named version is assumed
    and the folder name is the version id.
    """
    if path(target).exists():
        data = load(target)
        return target, str(data.get("version") or ""), data
    return target, target, {}


def version_of(target: str) -> str:
    return resolve(target)[1]


def list_all() -> list[dict]:
    """All instances, sorted by folder name."""
    out: list[dict] = []
    if not Paths.instances.exists():
        return out
    for d in sorted(Paths.instances.iterdir()):
        if not d.is_dir():
            continue
        data = load(d.name)
        out.append({
            "dir": d.name,
            "version": str((data.get("version") if path(d.name).exists() else d.name) or ""),
            "name": data.get("name") or d.name,
            "has_cfg": path(d.name).exists(),
        })
    return out


def merged(settings: dict, target: str) -> dict:
    """Global config plus instance overrides; keys present in the instance win (empty counts as absent)."""
    name, _version, inst = resolve(target)
    cfg = dict(settings)
    cfg["env"] = dict(settings.get("env") or {})
    cfg["jvm_args"] = list(settings.get("jvm_args") or [])

    for key in ("memory_min", "memory_max", "java_path", "width", "height"):
        if inst.get(key):
            cfg[key] = inst[key]
    if inst.get("jvm_args_extra"):
        cfg["jvm_args"] += list(inst["jvm_args_extra"])
    if inst.get("env"):
        cfg["env"].update(inst["env"])
    cfg["_instance_dir"] = name
    cfg["_instance_name"] = inst.get("name") or name
    return cfg


def display_name(target: str) -> str:
    name, _version, data = resolve(target)
    return data.get("name") or name
