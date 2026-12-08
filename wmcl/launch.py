# SPDX-License-Identifier: GPL-3.0-or-later

"""启动：classpath 组装、natives 解压、参数占位符替换、进程环境。"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

from . import instance as instance_cfg
from .config import Paths
from .java import ensure_java, java_major, required_major  # noqa: F401  (对外沿用旧名字)
from .rules import libraries_for

PLACEHOLDER = re.compile(r"\$\{([^}]+)\}")


def detect_java(settings: dict, version: dict | None = None, downloader=None) -> Path:
    """兼容旧调用：按版本要求挑 Java，缺了会自动下载。"""
    return ensure_java(settings, version, downloader)


def _collect_libraries(version: dict) -> tuple[list[str], list[str]]:
    """返回 (classpath 条目, natives jar 列表)。"""
    cp, natives = [], []
    for lib in libraries_for(version):
        art = (lib.get("downloads") or {}).get("artifact")
        if art:
            p = Paths.libraries / art["path"]
            if p.exists():
                cp.append(str(p))
        elif lib.get("name"):
            from .maven import Coord
            try:
                p = Paths.libraries / Coord.parse(lib["name"]).path
                if p.exists():
                    cp.append(str(p))
            except ValueError:
                pass
        # 老版本通过 natives 字段指定平台包
        nat = lib.get("natives")
        if nat:
            cls = nat.get("linux") or nat.get("windows") or ""
            cls = cls.replace("${arch}", "64" if sys.maxsize > 2**32 else "32")
            classifiers = (lib.get("downloads") or {}).get("classifiers") or {}
            if cls in classifiers:
                p = Paths.libraries / classifiers[cls]["path"]
                if p.exists():
                    natives.append(str(p))
    return cp, natives


def _extract_natives(jars: list[str], target: Path) -> None:
    if not jars:
        return
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True, exist_ok=True)
    for jar in jars:
        with zipfile.ZipFile(jar) as zf:
            for member in zf.namelist():
                if member.startswith("META-INF/"):
                    continue
                if member.endswith((".so", ".dll", ".dylib", ".jnilib")) or "/" not in member:
                    zf.extract(member, target)


def build_command(vid: str, meta, settings: dict, *,
                  extra_jvm: list[str] | None = None,
                  extra_env: dict | None = None,
                  width: int | None = None, height: int | None = None,
                  account: dict | None = None) -> tuple[list[str], dict, Path]:
    # vid 可以是实例目录名，也可以直接是版本 id（旧行为）
    inst_dir, ver_id, _inst = instance_cfg.resolve(vid)
    settings = instance_cfg.merged(settings, inst_dir)   # 实例级覆盖全局
    width = width or settings.get("width")
    height = height or settings.get("height")
    version = meta.resolve(ver_id)
    game_dir = Paths.instances / inst_dir
    game_dir.mkdir(parents=True, exist_ok=True)
    assets_dir = Paths.assets
    natives_dir = Paths.runtime / "natives" / inst_dir

    cp, natives = _collect_libraries(version)
    _extract_natives(natives, natives_dir)

    # 版本主 jar：自身有就用，否则沿 inheritsFrom 找父版本
    # NeoForge/Forge 用 BootstrapLauncher：游戏本体由 libraries 里的打补丁 jar 提供，
    # 原版 jar 若同时进 classpath 会造成重复类。Fabric/原版则需要原版 jar。
    need_jar = "bootstraplauncher" not in (version.get("mainClass") or "").lower()
    jar = None
    for candidate in ([ver_id] + ([version["inheritsFrom"]] if version.get("inheritsFrom") else [])) if need_jar else []:
        p = Paths.versions / candidate / f"{candidate}.jar"
        if p.exists():
            jar = p
            break
    if jar:
        cp.append(str(jar))

    missing = [c for c in cp if not Path(c).exists()]
    if missing:
        raise RuntimeError(f"{len(missing)} 个库文件缺失，请先安装：{Path(missing[0]).name}")

    asset_index = (version.get("assetIndex") or {}).get("id") or version.get("assets") or ver_id
    features = {}
    if width and height:
        features["has_custom_resolution"] = True

    # 只允许带着「已验证过所有权的账号」启动。没有令牌就直接拒绝，
    # 不存在把 settings 里的 username/uuid 拼一个 legacy 身份发出去的路径。
    token = str((account or {}).get("access_token") or "").strip()
    if not token or token == "0":
        raise RuntimeError(
            "拒绝启动：没有有效的 Minecraft 账号令牌。"
            "本启动器只支持微软账号登录（wmcl login），不提供离线身份启动。")
    user_name = account.get("name") or "Player"
    user_uuid = (account.get("uuid") or "").replace("-", "")
    if len(user_uuid) != 32:
        raise RuntimeError("拒绝启动：账号缺少有效的 Minecraft UUID，请重新 wmcl login")
    user_token = token
    user_type = "msa"
    user_xuid = account.get("xuid") or "0"

    values = {
        "auth_player_name": user_name,
        "auth_uuid": user_uuid,
        "auth_access_token": user_token,
        "auth_session": f"token:{user_token}:{user_uuid}",
        "user_type": user_type,
        "user_properties": "{}",
        "clientid": "0",
        "auth_xuid": user_xuid,
        "version_name": ver_id,
        "version_type": version.get("type", "release"),
        "game_directory": str(game_dir),
        "assets_root": str(assets_dir),
        "game_assets": str(assets_dir / "virtual" / "legacy"),
        "assets_index_name": asset_index,
        "natives_directory": str(natives_dir),
        "library_directory": str(Paths.libraries),
        "classpath": ":".join(dict.fromkeys(cp)),
        "classpath_separator": ":",
        "launcher_name": "wmcl",
        "launcher_version": "1.19",
        "resolution_width": str(width or 848),
        "resolution_height": str(height or 480),
    }

    def sub(text: str) -> str:
        return PLACEHOLDER.sub(lambda m: values.get(m.group(1), m.group(0)), text)

    def expand_args(raw: list) -> list[str]:
        out = []
        for item in raw:
            if isinstance(item, str):
                out.append(sub(item))
            elif isinstance(item, dict):
                from .rules import allowed
                if allowed(item.get("rules"), features):
                    val = item.get("value")
                    if isinstance(val, list):
                        out += [sub(v) for v in val]
                    elif isinstance(val, str):
                        out.append(sub(val))
        return out

    cp_str = ":".join(dict.fromkeys(cp))
    raw_jvm = [sub(a) for a in version.get("arguments", {}).get("jvm", []) if isinstance(a, str)]
    # 丢掉版本自带的 -cp 及其值：classpath 由本程序统一生成
    jvm_extra_args, skip_next = [], False
    for a in raw_jvm:
        if skip_next:
            skip_next = False
            continue
        if a == "-cp":
            skip_next = True
            continue
        if a == cp_str:  # 已经展开成 classpath 字符串的
            continue
        jvm_extra_args.append(a)

    cmd = [str(ensure_java(settings, version))]
    cmd += [f"-Xms{settings.get('memory_min', 1024)}M",
            f"-Xmx{settings.get('memory_max', 3072)}M"]
    cmd += jvm_extra_args
    cmd += list(settings.get("jvm_args") or [])
    cmd += list(extra_jvm or [])
    cmd += ["-Djava.library.path=" + str(natives_dir)]
    cmd += ["-cp", ":".join(dict.fromkeys(cp)), version["mainClass"]]

    if "arguments" in version:
        cmd += expand_args(version["arguments"].get("game", []))
    else:  # 1.6~1.12 老格式
        cmd += [sub(a) for a in version.get("minecraftArguments", "").split() if a]

    env = os.environ.copy()
    env.update({k: str(v) for k, v in (settings.get("env") or {}).items()})
    env.update({k: str(v) for k, v in (extra_env or {}).items()})
    return cmd, env, game_dir


def launch(vid: str, meta, settings: dict, **kw) -> int:
    cmd, env, cwd = build_command(vid, meta, settings, **kw)
    print("启动：", " ".join(cmd[:6]), "…")
    return subprocess.call(cmd, env=env, cwd=cwd)
