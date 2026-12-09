# SPDX-License-Identifier: GPL-3.0-or-later

"""启动：classpath 组装、natives 解压、参数占位符替换、进程环境。

唯一入口是 build_command()，内部按四步走：
    1. 解析版本（沿 inheritsFrom 展平）
    2. 组 classpath、解 natives、找客户端 jar
    3. 填 ${...} 占位符（认证字段在 _auth_values 里统一校验）
    4. 拼 jvm / game 参数，最后附上进程环境
"""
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
from .rules import allowed, libraries_for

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
    """拼出 java 命令行、进程环境和工作目录。

    vid 可以是实例目录名，也可以直接是版本 id（旧行为）。
    流程固定为：解析版本 → 组装 classpath/natives → 填占位符 → 拼 jvm/game 参数。
    """
    inst_dir, ver_id, _inst = instance_cfg.resolve(vid)
    settings = instance_cfg.merged(settings, inst_dir)   # 实例级覆盖全局
    width = width or settings.get("width")
    height = height or settings.get("height")
    version = meta.resolve(ver_id)

    game_dir = Paths.instances / inst_dir
    game_dir.mkdir(parents=True, exist_ok=True)
    natives_dir = Paths.runtime / "natives" / inst_dir

    cp, natives = _collect_libraries(version)
    _extract_natives(natives, natives_dir)

    jar = _client_jar(version, ver_id)
    if jar:
        cp.append(str(jar))
    _require_files(cp)

    values = _placeholders(ver_id, version, settings, account,
                           width=width, height=height, cp=cp,
                           natives_dir=natives_dir, game_dir=game_dir)
    features = {"has_custom_resolution": True} if width and height else {}

    cmd = [str(ensure_java(settings, version))]
    cmd += _memory_flags(settings)
    cmd += _version_jvm_args(version, values)
    cmd += list(settings.get("jvm_args") or [])
    cmd += list(extra_jvm or [])
    cmd += ["-Djava.library.path=" + str(natives_dir),
            "-cp", values["classpath"], version["mainClass"]]
    cmd += _game_args(version, values, features)
    return cmd, _env(settings, extra_env), game_dir


def _client_jar(version: dict, ver_id: str) -> Path | None:
    """客户端主 jar：自己版本有就用，否则沿 inheritsFrom 找父版本。

    NeoForge/Forge 的 mainClass 是 BootstrapLauncher，游戏本体由 libraries 里
    打过补丁的 jar 提供；原版 jar 若同时进 classpath 会造成重复类，所以这类不找 jar。
    """
    if "bootstraplauncher" in (version.get("mainClass") or "").lower():
        return None
    ids = [ver_id]
    parent = version.get("inheritsFrom")
    if parent:
        ids.append(parent)
    for candidate in ids:
        p = Paths.versions / candidate / f"{candidate}.jar"
        if p.exists():
            return p
    return None


def _require_files(cp: list[str]) -> None:
    """库文件缺一个就拒绝启动——报第一个名字，剩下的靠下载命令补。"""
    missing = [c for c in cp if not Path(c).exists()]
    if missing:
        raise RuntimeError(f"{len(missing)} 个库文件缺失，请先安装：{Path(missing[0]).name}")


def _memory_flags(settings: dict) -> list[str]:
    return [f"-Xms{settings.get('memory_min', 1024)}M",
            f"-Xmx{settings.get('memory_max', 3072)}M"]


def _auth_values(account: dict | None) -> dict[str, str]:
    """账号 → 认证占位符。

    只允许带着「已验证过所有权的账号」启动：没有令牌直接拒绝，
    不存在把 settings 里的 username/uuid 拼一个 legacy 身份发出去的路径。
    """
    token = str((account or {}).get("access_token") or "").strip()
    if not token or token == "0":
        raise RuntimeError(
            "拒绝启动：没有有效的 Minecraft 账号令牌。"
            "本启动器只支持微软账号登录（wmcl login），不提供离线身份启动。")
    uuid = (account.get("uuid") or "").replace("-", "")
    if len(uuid) != 32:
        raise RuntimeError("拒绝启动：账号缺少有效的 Minecraft UUID，请重新 wmcl login")
    return {
        "auth_player_name": account.get("name") or "Player",
        "auth_uuid": uuid,
        "auth_access_token": token,
        "auth_session": f"token:{token}:{uuid}",   # 1.6~1.12 的 session 格式
        "user_type": "msa",
        "auth_xuid": account.get("xuid") or "0",
    }


def _placeholders(ver_id: str, version: dict, settings: dict, account: dict | None, *,
                  width, height, cp: list[str], natives_dir: Path,
                  game_dir: Path) -> dict[str, str]:
    """版本 JSON 里 ${...} 的取值表。认证字段在这里统一过一遍，别在别处拼。"""
    asset_index = ((version.get("assetIndex") or {}).get("id")
                   or version.get("assets") or ver_id)
    return {
        **_auth_values(account),
        "user_properties": "{}",
        "clientid": "0",
        "version_name": ver_id,
        "version_type": version.get("type", "release"),
        "game_directory": str(game_dir),
        "assets_root": str(Paths.assets),
        "game_assets": str(Paths.assets / "virtual" / "legacy"),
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


def _substituter(values: dict[str, str]):
    """把 ${name} 换成 values 里的值；不认识的占位符原样留着，方便排查。"""
    def sub(text: str) -> str:
        return PLACEHOLDER.sub(lambda m: values.get(m.group(1), m.group(0)), text)
    return sub


def _version_jvm_args(version: dict, values: dict[str, str]) -> list[str]:
    """版本 JSON 自带的 jvm 参数，去掉它的 -cp 及其值（classpath 由本程序统一生成）。"""
    sub = _substituter(values)
    raw = [sub(a) for a in version.get("arguments", {}).get("jvm", [])
           if isinstance(a, str)]
    out, skip_next = [], False
    for a in raw:
        if skip_next:                 # 紧跟在 -cp 后面的那个是 classpath 值
            skip_next = False
            continue
        if a == "-cp":
            skip_next = True
            continue
        if a == values["classpath"]:  # 已经展开成 classpath 字符串的
            continue
        out.append(a)
    return out


def _game_args(version: dict, values: dict[str, str], features: dict) -> list[str]:
    """游戏参数：新格式走 arguments.game（带 rules），1.6~1.12 走 minecraftArguments。"""
    sub = _substituter(values)
    if "arguments" not in version:
        return [sub(a) for a in version.get("minecraftArguments", "").split() if a]

    out: list[str] = []
    for item in version["arguments"].get("game", []):
        if isinstance(item, str):
            out.append(sub(item))
        elif isinstance(item, dict):
            if not allowed(item.get("rules"), features):
                continue
            val = item.get("value")
            if isinstance(val, list):
                out += [sub(v) for v in val]
            elif isinstance(val, str):
                out.append(sub(val))
    return out


def _env(settings: dict, extra_env: dict | None) -> dict[str, str]:
    """进程环境：继承当前 → 全局 env → 实例 env → 调用方临时覆盖。"""
    env = os.environ.copy()
    env.update({k: str(v) for k, v in (settings.get("env") or {}).items()})
    env.update({k: str(v) for k, v in (extra_env or {}).items()})
    return env


def launch(vid: str, meta, settings: dict, **kw) -> int:
    cmd, env, cwd = build_command(vid, meta, settings, **kw)
    print("启动：", " ".join(cmd[:6]), "…")
    return subprocess.call(cmd, env=env, cwd=cwd)
