# SPDX-License-Identifier: GPL-3.0-or-later

"""路径、镜像源、本地设置。

数据目录优先级：
    WMCL_HOME > 旧变量 MCL_HOME（兼容） > ~/.local/share/wmcl
首次运行若发现旧目录 ~/.local/share/mcl 且新目录不存在，会自动改名迁移；
不想迁移就设 WMCL_NO_MIGRATE=1。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

APP_NAME = "WMCL"
APP_SHORT = "WMCL"

# ---------------------------------------------------------------- 目录

_LEGACY_ROOT = Path.home() / ".local/share/mcl"
_NEW_ROOT = Path.home() / ".local/share/wmcl"


def _resolve_root() -> Path:
    env = os.environ.get("WMCL_HOME") or os.environ.get("MCL_HOME")
    if env:
        return Path(env).expanduser()
    return _NEW_ROOT


def migrate_legacy_root() -> None:
    """把 mcl 时代的数据目录整体改名成 wmcl，避免用户重下 400MB 资源。"""
    if os.environ.get("WMCL_HOME") or os.environ.get("MCL_HOME"):
        return
    if os.environ.get("WMCL_NO_MIGRATE"):
        return
    if _LEGACY_ROOT.is_dir() and not _NEW_ROOT.exists():
        try:
            _LEGACY_ROOT.rename(_NEW_ROOT)
            print(f"[info] 已把旧数据目录迁移到 {_NEW_ROOT}")
        except OSError as exc:
            print(f"[warn] 旧数据目录迁移失败（{exc}），继续使用 {_LEGACY_ROOT}")
            globals()["ROOT"] = _LEGACY_ROOT
            Paths.root = _LEGACY_ROOT
            Paths._rebind()


ROOT = _resolve_root()


class Paths:
    root = ROOT
    versions = ROOT / "versions"
    libraries = ROOT / "libraries"
    assets = ROOT / "assets"
    runtime = ROOT / "runtime"
    instances = ROOT / "instances"
    settings = ROOT / "settings.json"

    @classmethod
    def _rebind(cls) -> None:
        cls.versions = cls.root / "versions"
        cls.libraries = cls.root / "libraries"
        cls.assets = cls.root / "assets"
        cls.runtime = cls.root / "runtime"
        cls.instances = cls.root / "instances"
        cls.settings = cls.root / "settings.json"

    @classmethod
    def ensure(cls) -> None:
        for p in (cls.versions, cls.libraries, cls.assets, cls.runtime, cls.instances):
            p.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------- 镜像源
# source = "mirror" 时，下列前缀会被改写；source = "official" 时原样请求。
MIRROR_PREFIXES = [
    ("https://maven.neoforged.net/releases/", "https://bmclapi2.bangbang93.com/maven/"),
    ("https://maven.minecraftforge.net/", "https://bmclapi2.bangbang93.com/maven/"),
    ("https://maven.fabricmc.net/", "https://bmclapi2.bangbang93.com/maven/"),
    ("https://libraries.minecraft.net/", "https://bmclapi2.bangbang93.com/maven/"),
    # 资源对象有两种官方写法，BMCLAPI 都映射到 /assets/<ab>/<hash>
    #   1.7+ 标准：resources.download.minecraft.net/<ab>/<hash>
    #   旧/部分版本：piston-data.mojang.com/v1/objects/<ab>/<hash>
    ("https://resources.download.minecraft.net/", "https://bmclapi2.bangbang93.com/assets/"),
    ("https://piston-data.mojang.com/v1/objects/", "https://bmclapi2.bangbang93.com/assets/"),
    # 资源索引 / 版本元数据（piston-meta）：BMCLAPI 原样镜像同一路径
    ("https://piston-meta.mojang.com/", "https://bmclapi2.bangbang93.com/"),
]

# 元数据接口（不走前缀改写，单独使用）
EP = {
    "manifest": "https://bmclapi2.bangbang93.com/mc/game/version_manifest_v2.json",
    "version_json": "https://bmclapi2.bangbang93.com/version/{id}/json",
    "client_jar": "https://bmclapi2.bangbang93.com/version/{id}/client",
    "maven": "https://bmclapi2.bangbang93.com/maven/{path}",
    "fabric_loaders": "https://bmclapi2.bangbang93.com/fabric-meta/v2/versions/loader/{mc}",
    "fabric_json": "https://bmclapi2.bangbang93.com/fabric-meta/v2/versions/loader/{mc}/{loader}/profile/json",
    "neoforge_list": "https://bmclapi2.bangbang93.com/neoforge/list/{mc}",
}

DEFAULTS = {
    "source": "mirror",          # mirror | official
    "java_path": "",             # 空则自动探测
    "memory_min": 1024,
    "memory_max": 3072,
    # 老屏（1366×768）够用，也不至于把 HD4600 的显存吃满
    "width": 848,
    "height": 480,
    # 发布用默认值：JVM 参数和 env 一律留空，不替用户做决定。
    # 需要额外参数时自己往 settings.json 里写（示例见 README）。
    "jvm_args": [],
    "env": {},
    "lang": "auto",              # auto | zh | en（auto 看 LANG）
    # default | noctalia | /绝对路径/palette.json（配色交给 noctalia 管）
    "theme": "default",
    # 三栏宽度权重，左:中:右；0 = 不显示该栏（中栏至少 0.1）
    # [1, 2, 2] 是默认观感：实例列表拿到一半，配置栏和用户栏各四分之一
    "columns": [1, 2, 2],
    # 账号「已验证」的有效窗口（秒）：窗口内启动不再问 /minecraft/profile。
    # 0 = 每次启动都验；调大省一次请求，但手改的账号在窗口内仍可能被当成已验。
    "verify_window": 43200,
    # 退出界面时清屏：游戏日志不会留在提示符上方。想看日志就改 false。
    "clear_on_exit": True,
}

# 首次运行时写进 settings.json 的键：只放用户真正会调的东西。
# 身份一律来自 accounts.json 里的微软登录结果，settings 里不存任何用户名/令牌。
SETTINGS_KEYS = ("source", "java_path", "memory_min", "memory_max",
                 "width", "height", "jvm_args", "env", "lang", "theme", "columns",
                 "verify_window", "clear_on_exit")


def ensure_settings() -> Path | None:
    """首次启动写出 settings.json，返回路径；已存在则返回 None。"""
    if Paths.settings.exists():
        return None
    Paths.root.mkdir(parents=True, exist_ok=True)
    import copy
    data = copy.deepcopy({k: DEFAULTS[k] for k in SETTINGS_KEYS})
    save_settings(data)
    return Paths.settings


def load_settings() -> dict:
    data = dict(DEFAULTS)
    data["jvm_args"] = list(DEFAULTS["jvm_args"])
    data["env"] = dict(DEFAULTS["env"])
    data["columns"] = list(DEFAULTS["columns"])
    if Paths.settings.exists():
        try:
            user = json.loads(Paths.settings.read_text("utf-8"))
            # 严格按当前结构读：不认识的键（旧版的 ms_client_id 等）直接不要，
            # 免得残留配置跟着 dict 一路传下去，看着像还在生效。
            data.update({k: v for k, v in user.items() if k in SETTINGS_KEYS})
        except Exception as exc:  # 配置坏了不影响使用
            print(f"[warn] settings.json 解析失败，忽略：{exc}")
    return data


def columns(settings: dict) -> tuple[float, float, float]:
    """三栏权重，非法值一律回默认 [1, 2, 2]。中栏 0 会被抬到 1，避免整屏只剩两条边。"""
    v = settings.get("columns")
    if isinstance(v, (list, tuple)) and len(v) == 3:
        try:
            left, mid, right = (max(0.0, float(x)) for x in v)
        except (TypeError, ValueError):
            pass
        else:
            if left + mid + right > 0:
                return (left, mid or 1.0, right)
    return tuple(float(x) for x in DEFAULTS["columns"])


def save_settings(data: dict) -> None:
    Paths.root.mkdir(parents=True, exist_ok=True)
    Paths.settings.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
