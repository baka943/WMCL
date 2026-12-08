# SPDX-License-Identifier: GPL-3.0-or-later

"""实例级配置：一个实例 = instances/<目录名>/，指向 versions/<版本 id>。

同一个版本可以开多份实例（生存服 / 红石测试 / 模组服），各自有独立的 gameDir
（存档、mods、日志、资源包），但 assets / libraries / client jar 全局共享，不会重复下载。

instance.json 必须有 version；缺失就是坏实例，TUI 会直说「版本缺失」而不是猜。
优先级：实例 instance.json > 全局 settings.json > 内置默认。
新建实例时所有键直接写成当时全局配置的值（不是 null），打开文件就知道实际在用什么；
env 按键合并，jvm_args_extra 追加到全局 jvm_args 后面。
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
    """实例模板的默认值 = 当前全局配置的值（不是 null，打开就知道实际在用什么）。"""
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
        print(f"[warn] {p} 解析失败，忽略实例配置：{exc}")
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
    """写出完整字段的实例配置：默认值取当前全局配置（不覆盖全局）。"""
    data = defaults(settings)
    data["version"] = version or name
    data["name"] = name
    return save(name, data, base=settings)


def ensure(version: str) -> Path:
    """版本装完后调用：保证有一个指向它的实例（默认目录名 = 版本 id）。"""
    p = path(version)
    if p.exists():
        return p
    return write_template(version, version=version)


def new(version: str, name: str | None = None) -> Path:
    """新建实例。name 省略时用版本 id，被占用则依次 -2、-3。"""
    if not (Paths.versions / version / f"{version}.json").exists():
        raise FileNotFoundError(f"版本 {version} 还没安装，先 wmcl install {version}")
    if name is not None:
        name = name.strip()
        if not name:
            raise ValueError("实例名不能为空")
        if _BAD_NAME.search(name):
            raise ValueError('实例名不能包含 \\ / : * ? " < > | 或空格')
        if (Paths.instances / name).exists():
            raise FileExistsError(f"实例 {name} 已存在（wmcl instance list 看现有实例）")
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
        raise ValueError("实例名不能为空")
    if _BAD_NAME.search(name):
        raise ValueError('实例名不能包含 \\ / : * ? " < > | 或空格')
    return name


def _unique_copy_name(base: str) -> str:
    target, n = f"{base}-copy", 2
    while (Paths.instances / target).exists():
        target = f"{base}-copy{n}"
        n += 1
    return target


def size_of(name: str) -> int:
    """实例目录占用字节数，用于删除/复制前给个心理准备。"""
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
    """删除整个实例目录（含存档、mods、日志）。调用方负责二次确认。"""
    d = Paths.instances / name
    if not d.is_dir():
        raise FileNotFoundError(f"实例 {name} 不存在")
    shutil.rmtree(d)
    return d


def clone(src: str, name: str | None = None) -> Path:
    """复制实例：存档、mods、config、日志、instance.json 一起拷。

    name 省略时自动 <src>-copy / -copy2；复制后把配置里的 name 改成新目录名，
    版本指向保持不变（assets / libraries 本来就是全局共享，不会重下）。
    """
    s = Paths.instances / src
    if not s.is_dir():
        raise FileNotFoundError(f"实例 {src} 不存在")
    if name is not None:
        target = _check_name(name)
        if (Paths.instances / target).exists():
            raise FileExistsError(f"实例 {target} 已存在")
    else:
        target = _unique_copy_name(src)
    shutil.copytree(s, Paths.instances / target, symlinks=False)
    ver = version_of(src)
    if not ver:
        raise RuntimeError(f"实例 {src} 的 instance.json 缺少 version，先 "
                           f"wmcl instance set {src} --version <版本id> 修好再复制")
    data = load(target) or {}
    data["version"] = ver
    data["name"] = target
    save(target, data)
    return Paths.instances / target


def rename(old: str, new: str) -> Path:
    """实例改名：目录名和 instance.json 的 name 一起改，version 显式写死。"""
    s = Paths.instances / old
    if not s.is_dir():
        raise FileNotFoundError(f"实例 {old} 不存在")
    target = _check_name(new)
    if target == old:
        raise ValueError("新旧名字一样")
    dst = Paths.instances / target
    if dst.exists():
        raise FileExistsError(f"实例 {target} 已存在")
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
    """把「实例目录名」或「已装版本 id」解析成 (实例目录名, 版本 id, 配置)。

    有 instance.json 就只看它的 version（缺失就是错误，不拿目录名猜）；
    没有配置文件当成直接启动了同名版本，目录名即版本 id。
    """
    if path(target).exists():
        data = load(target)
        return target, str(data.get("version") or ""), data
    return target, target, {}


def version_of(target: str) -> str:
    return resolve(target)[1]


def list_all() -> list[dict]:
    """所有实例，按目录名排序。"""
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
    """全局配置 + 实例覆盖。实例里写了的键就用实例的（空值视为没写）。"""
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
