# SPDX-License-Identifier: GPL-3.0-or-later

"""Paths, mirrors, local settings.

Data directory priority:
    WMCL_HOME > legacy MCL_HOME (compatibility) > ~/.local/share/wmcl
On first run, if the legacy ~/.local/share/mcl exists and the new one does not, it is
renamed over automatically; set WMCL_NO_MIGRATE=1 to opt out.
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
    """Rename the whole mcl-era data directory to wmcl so nobody re-downloads 400MB of assets."""
    if os.environ.get("WMCL_HOME") or os.environ.get("MCL_HOME"):
        return
    if os.environ.get("WMCL_NO_MIGRATE"):
        return
    if _LEGACY_ROOT.is_dir() and not _NEW_ROOT.exists():
        try:
            _LEGACY_ROOT.rename(_NEW_ROOT)
            print(f"[info] migrated the old data directory to {_NEW_ROOT}")
        except OSError as exc:
            print(f"[warn] migrating the old data directory failed ({exc}); keeping {_LEGACY_ROOT}")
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
    # default | noctalia | /绝对路径/palette.json（配色交给 noctalia 管）
    "theme": "default",
    # 三栏宽度权重，左:中:右；0 = 不显示该栏（中栏至少 0.1）
    # [1, 2, 2] 是默认观感：实例列表拿到一半，配置栏和用户栏各四分之一
    "columns": [1, 2, 2],
    # 账号「已验证」的有效窗口（秒）：窗口内启动不再问 /minecraft/profile。
    # 0 = 每次启动都验；调大省一次请求，但手改的账号在窗口内仍可能被当成已验。
    "verify_window": 43200,
    # 退出界面时清主屏。默认 false：游戏日志由 logpipe 收进 TUI，
    # 主屏本来就没脏，再清一次只会把用户的 shell 历史擦掉。
    "clear_on_exit": False,
    # 头像怎么画：auto = 终端支持 sixel 就用真像素，否则退回半块字符；
    # blocks 强制半块字符；sixel 强制 sixel（格子尺寸问不到时仍会退回）。
    "avatar": "auto",
}

# 首次运行时写进 settings.json 的键：只放用户真正会调的东西。
# 身份一律来自 accounts.json 里的微软登录结果，settings 里不存任何用户名/令牌。
SETTINGS_KEYS = ("source", "java_path", "memory_min", "memory_max",
                 "width", "height", "jvm_args", "env", "theme", "columns",
                 "verify_window", "clear_on_exit", "avatar")


def ensure_settings() -> Path | None:
    """Write settings.json on first run and return its path; None when it already exists."""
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
            print(f"[warn] settings.json could not be parsed, ignoring it: {exc}")
    return data


def columns(settings: dict) -> tuple[float, float, float]:
    """Column weights; invalid values fall back to [1, 2, 2]. A middle of 0 is raised to 1 so the screen never becomes two edges."""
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
