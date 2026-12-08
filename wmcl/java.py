# SPDX-License-Identifier: GPL-3.0-or-later

"""JDK 供给：按版本要求挑 Java，缺了自动下载到 runtime/jdk-<major>。

规则：
1. settings.java_path 指定了就用它（用户意志优先，不再校验）
2. runtime/jdk-<major>/bin/java 存在就用（之前下过的）
3. 系统里的 java 版本够就用（JAVA_HOME / PATH）
4. 都不满足 → 从 Adoptium 镜像下对应大版本 JDK
"""
from __future__ import annotations

import os
import platform
import re
import shutil
import tarfile
import tempfile
from pathlib import Path

from .config import Paths

ARCH = "aarch64" if platform.machine() in ("aarch64", "arm64") else "x64"

# 国内镜像优先，官方 API 兜底
ADOPTIUM_MIRRORS = [
    "https://mirrors.tuna.tsinghua.edu.cn/Adoptium/{major}/jdk/{arch}/linux/",
    "https://mirrors.ustc.edu.cn/adoptium/releases/{major}/jdk/{arch}/linux/",
]
ADOPTIUM_API = ("https://api.adoptium.net/v3/binary/latest/{major}/ga/linux/{arch}/jdk/"
                "hotspot/normal/eclipse")


def required_major(version: dict) -> int:
    """版本 json 里写的 javaVersion.majorVersion；老版本没有就按 8 算。"""
    jv = version.get("javaVersion") or {}
    return int(jv.get("majorVersion") or 8)


def user_java_path(raw: str | Path) -> Path:
    """settings/instance 里的 java_path：展开 ~；给的是 JDK 根目录就补 /bin/java。

    以前直接 Path(raw) 用，写 "~/jdk-25/bin/java" 会因不展开 ~ 判成「不存在」，
    写 "~/jdk-25" 会把目录当可执行文件传进命令行——两种都很容易踩。
    """
    p = Path(os.path.expanduser(str(raw).strip()))
    if p.is_dir():
        cand = p / "bin" / "java"
        return cand if cand.exists() else p
    return p


def java_major(java: Path) -> int:
    import subprocess
    try:
        out = subprocess.run([str(java), "-version"], capture_output=True,
                             text=True, timeout=20).stderr
        m = re.search(r'version "?(\d+)(?:\.(\d+))?', out)   # 有的实现不带引号
        if not m:
            return 0
        major = int(m.group(1))
        return major if major > 1 else int(m.group(2) or 0)
    except Exception:
        return 0


def _system_candidates() -> list[Path]:
    import os
    cands = []
    if os.environ.get("WMCL_JAVA"):
        cands.append(Path(os.environ["WMCL_JAVA"]))
    if os.environ.get("JAVA_HOME"):
        cands.append(Path(os.environ["JAVA_HOME"]) / "bin" / "java")
    which = shutil.which("java")
    if which:
        cands.append(Path(which))
    return [c for c in cands if c and c.exists()]


def _pool_candidates(major: int | None = None) -> list[Path]:
    """runtime/jdk-* 里已经放好的 Java。"""
    out = []
    if not Paths.runtime.exists():
        return out
    for d in sorted(Paths.runtime.glob("jdk-*"), reverse=True):
        exe = d / "bin" / "java"
        if not exe.exists():
            continue
        if major is None:
            out.append(exe)
        else:
            # 目录名里带版本号，先按名字粗筛，避免每个都执行一遍
            tag = d.name.replace("jdk-", "")
            if tag.startswith(str(major) + ".") or tag == str(major):
                out.append(exe)
    return out


def _pick_version(major: int) -> str:
    """从镜像目录页里挑该大版本下最新的 tar.gz。"""
    import urllib.request
    pat = re.compile(
        rf"OpenJDK{major}U-jdk_{ARCH}_linux_hotspot_([0-9._]+)\.tar\.gz")
    best: tuple[tuple[int, ...], str] | None = None
    for tpl in ADOPTIUM_MIRRORS:
        url = tpl.format(major=major, arch=ARCH)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "wmcl-launcher/1.3"})
            html = urllib.request.urlopen(req, timeout=20).read().decode("utf-8", "replace")
        except Exception:
            continue
        for ver in pat.findall(html):
            key = tuple(int(x) for x in re.split(r"[._]", ver) if x.isdigit())
            if best is None or key > best[0]:
                best = (key, url + f"OpenJDK{major}U-jdk_{ARCH}_linux_hotspot_{ver}.tar.gz")
        if best:
            return best[1]
    return ADOPTIUM_API.format(major=major, arch=ARCH)


def provision(major: int, downloader=None, progress=None) -> Path:
    """下载并解压 JDK 到 runtime/jdk-<major>，返回 java 路径。"""
    Paths.ensure()
    target = Paths.runtime / f"jdk-{major}"
    exe = target / "bin" / "java"
    if exe.exists():
        return exe

    url = _pick_version(major)
    print(f"  本地没有 Java {major}，从镜像下载：{url.split('/')[2]}")
    if downloader is None:
        from .net import Downloader
        downloader = Downloader(mirror=False, workers=1)

    tmp = Path(tempfile.mkdtemp(prefix="wmcl-jdk-", dir=str(Paths.runtime)))
    archive = tmp / "jdk.tar.gz"
    try:
        downloader.download_range(url, archive, progress)
        print("  解压 JDK…")
        with tarfile.open(archive, "r:gz") as tf:
            tf.extractall(tmp / "x")
        inner = [p for p in (tmp / "x").iterdir() if p.is_dir()]
        if not inner:
            raise RuntimeError("JDK 压缩包结构异常")
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        shutil.move(str(inner[0]), str(target))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    if not exe.exists():
        raise RuntimeError(f"JDK {major} 安装后找不到 {exe}")
    print(f"  JDK {major} 就绪：{target}")
    return exe


def ensure_java(settings: dict, version: dict | None = None, downloader=None,
                progress=None) -> Path:
    """返回可用的 java。version 给出时就按它要求的 major 挑。"""
    need = required_major(version) if version else None

    # 1) 用户显式指定
    if settings.get("java_path"):
        p = user_java_path(settings["java_path"])
        if p.exists():
            if need and java_major(p) and java_major(p) < need:
                print(f"[warn] 指定的 Java 是 {java_major(p)}，该版本需要 {need}，"
                      f"建议清空 settings.json 的 java_path 让启动器自动下载")
            return p
        print(f"[warn] settings.json 里的 java_path 不存在：{p}，改为自动探测")

    if need:
        # 2) 本地 JDK 池
        for cand in _pool_candidates(need):
            if java_major(cand) >= need:
                return cand
        # 3) 系统 Java 够用就用
        for cand in _system_candidates():
            if java_major(cand) >= need:
                return cand
        # 4) 都不行 → 下载
        return provision(need, downloader, progress)

    # 没给版本信息：随便挑一个能用的
    for cand in _system_candidates() + _pool_candidates(None):
        return cand
    return provision(21, downloader, progress)
