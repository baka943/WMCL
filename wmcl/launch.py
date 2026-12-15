# SPDX-License-Identifier: GPL-3.0-or-later

"""Launch: classpath assembly, natives unpacking, placeholder substitution, process env.

The only entry is build_command(), which runs four steps:
    1. resolve the version (flatten inheritsFrom)
    2. build classpath, unpack natives, locate the client jar
    3. fill ${...} placeholders (auth fields are validated in _auth_values)
    4. assemble jvm / game args and attach the process env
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
    """Back-compat wrapper: pick Java per version requirement, downloading when missing."""
    return ensure_java(settings, version, downloader)


def _collect_libraries(version: dict) -> tuple[list[str], list[str]]:
    """Return (classpath entries, native jars)."""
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
        # 老版本通过 natives 字段指定平台包（与 install 用同一套判定，避免装的/用的对不上）
        from .install import natives_key
        cls = natives_key(lib)
        if cls:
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
    """Build the java command line, process env and working directory.

    vid may be an instance folder or a version id (legacy behaviour).
    Fixed flow: resolve version -> classpath/natives -> placeholders -> jvm/game args.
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
    """Client main jar: use our own version's when present, else walk inheritsFrom.

    NeoForge/Forge set mainClass to BootstrapLauncher and the game itself comes from
    patched jars in libraries; adding the vanilla jar to the classpath would duplicate
    classes, so we skip it for those.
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
    """Refuse to launch when a library is missing -- report the first name; the install command fills the rest."""
    missing = [c for c in cp if not Path(c).exists()]
    if missing:
        raise RuntimeError(f"{len(missing)} libraries missing; install first: {Path(missing[0]).name}")


def _memory_flags(settings: dict) -> list[str]:
    return [f"-Xms{settings.get('memory_min', 1024)}M",
            f"-Xmx{settings.get('memory_max', 3072)}M"]


def _auth_values(account: dict | None) -> dict[str, str]:
    """Account -> auth placeholders.

    Only an account whose ownership has been verified may launch: no token is
    refused outright, and there is no path that forges a legacy identity from
    settings username/uuid.
    """
    token = str((account or {}).get("access_token") or "").strip()
    if not token or token == "0":
        raise RuntimeError(
            "Refusing to launch: no valid Minecraft account token. "
            "This launcher only supports Microsoft sign-in (wmcl login); no offline identity launch.")
    uuid = (account.get("uuid") or "").replace("-", "")
    if len(uuid) != 32:
        raise RuntimeError("Refusing to launch: the account has no valid Minecraft UUID; run wmcl login again")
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
    """Lookup table for ${...} in the version json; auth fields are normalized here only."""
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
    """Replace ${name} with values; unknown placeholders stay verbatim for debugging."""
    def sub(text: str) -> str:
        return PLACEHOLDER.sub(lambda m: values.get(m.group(1), m.group(0)), text)
    return sub


def _version_jvm_args(version: dict, values: dict[str, str]) -> list[str]:
    """JVM args from the version json with -cp and its value removed (classpath is ours)."""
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
    """Game args: new format via arguments.game (with rules), 1.6-1.12 via minecraftArguments."""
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
    """Process env: current -> global env -> instance env -> caller overrides."""
    env = os.environ.copy()
    env.update({k: str(v) for k, v in (settings.get("env") or {}).items()})
    env.update({k: str(v) for k, v in (extra_env or {}).items()})
    return env


def launch(vid: str, meta, settings: dict, **kw) -> int:
    cmd, env, cwd = build_command(vid, meta, settings, **kw)
    print("launch:", " ".join(cmd[:6]), "...")
    return subprocess.call(cmd, env=env, cwd=cwd)
