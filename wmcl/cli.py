# SPDX-License-Identifier: GPL-3.0-or-later

"""命令行入口：python -m wmcl <命令>。"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import unicodedata

from . import __version__, auth, config, crash as crash_mod, instance as instance_cfg
from .config import Paths
from .doctor import run as run_doctor
from .java import ensure_java, java_major, required_major
from .launch import launch
from .loaders import install_fabric, install_neoforge
from .meta import Meta
from .net import Downloader, DownloadError
from .install import install_vanilla


def _pad(s: str, width: int) -> str:
    """按终端显示宽度补空格（中文算 2 列）。"""
    w = sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in s)
    return s + " " * max(0, width - w)


def _meta(args) -> tuple[Meta, Downloader]:
    dl = Downloader(mirror=(args.source != "official"))
    return Meta(dl), dl


_last_paint = [0.0]


def _bar(done: int, total: int, name: str) -> None:
    """单行进度。tty 里用 \\r 原地覆盖；重定向到日志时按 10% 档位一行一行打。

    注意：不能再用 done>=total 当「收尾换行」的判据 —— 有些任务没有 size，
    total 会比真实字节小，那样每下完一个文件都会误判成结束，刷出一整屏 100%。
    """
    if not total:
        return
    import sys, time
    pct = min(100.0, done * 100.0 / total)
    bar = "#" * int(pct // 4)
    if not sys.stdout.isatty():
        dec = int(pct) // 10
        if done < total and getattr(_bar, "_last", -1) == dec:
            return
        _bar._last = dec
        print(f"  [{bar:<25}] {pct:5.1f}%  {name[:32]}", flush=True)
        return
    now = time.time()
    if done < total and now - _last_paint[0] < 0.1:  # 节流，避免刷屏
        return
    _last_paint[0] = now
    print(f"\r\x1b[K  [{bar:<25}] {pct:5.1f}%  {name[:32]}", end="", flush=True)


def _bar_end() -> None:
    """一批下载收尾：tty 里补一个换行，别让后面的统计行粘在进度条上。"""
    import sys
    _bar._last = -1
    _last_paint[0] = 0.0
    if sys.stdout.isatty():
        print(flush=True)


def cmd_versions(args) -> int:
    meta, _ = _meta(args)
    rel = meta.release_versions()
    print(f"最新正式版：{meta.manifest()['latest']['release']}")
    for v in rel[: args.limit]:
        print(f"  {v['id']:<14} {v['type']:<8} {v['releaseTime'][:10]}")
    return 0


def cmd_list(args) -> int:
    rows = Meta(Downloader()).installed()
    if not rows:
        print("还没有安装任何版本")
        return 0
    for r in rows:
        tag = r["inheritsFrom"] or "vanilla"
        print(f"  {r['id']:<34} 基于 {tag:<16} {'jar✓' if r['jar'] else 'jar-'}")
    return 0


def cmd_install(args) -> int:
    meta, dl = _meta(args)
    install_vanilla(args.version, dl, meta, progress=_bar)
    return 0


def cmd_fabric(args) -> int:
    meta, dl = _meta(args)
    loader = args.loader
    if not loader or loader == "latest":
        data = meta.fabric_loaders(args.mc)
        loader = data[0]["loader"]["version"]
        print(f"使用最新 Fabric loader {loader}")
    install_fabric(args.mc, loader, dl, meta, progress=_bar)
    return 0


def cmd_neoforge(args) -> int:
    meta, dl = _meta(args)
    ver = args.version
    if not ver or ver == "latest":
        data = meta.neoforge_versions(args.mc)
        if not data:
            print("拿不到 NeoForge 版本列表，请显式指定版本号")
            return 2
        ver = data[-1]["version"]
        print(f"使用最新 NeoForge {ver}")
    settings = config.load_settings()
    mc_version = meta.version_json(args.mc)
    need = required_major(mc_version)
    java = ensure_java(settings, mc_version, dl)
    print(f"使用 Java：{java}（{java_major(java)}，该版本要求 {need}）")
    if need and java_major(java) < need:
        raise RuntimeError(f"Java 版本不足：需要 {need}，当前 {java_major(java)}")
    install_neoforge(args.mc, ver, java, dl, meta, progress=_bar)
    return 0


def cmd_launch(args) -> int:
    meta, _ = _meta(args)
    settings = config.load_settings()
    inst_dir, ver_id, _inst = instance_cfg.resolve(args.version)
    if not (Paths.versions / ver_id / f"{ver_id}.json").exists():
        if instance_cfg.path(inst_dir).exists():
            # 实例在、版本不在：多半是改名/手改配置把 version 写成了目录名
            print(f"实例 {inst_dir} 的版本丢了：配置里指向 {ver_id}，"
                  f"但 versions/{ver_id}/{ver_id}.json 不存在")
            print(f"修：wmcl instance set {inst_dir} --version <已装的版本 id>"
                  f"（wmcl list 看已装版本）")
        else:
            print(f"实例/版本不存在：{args.version}（找 versions/{ver_id}/{ver_id}.json）")
            print("已装版本：wmcl list        现有实例：wmcl instance list")
        return 2
    # 没有已验证所有权的账号就不启动：不做任何「离线身份」兜底。
    account = auth.active_account()
    if account is None:
        print("未登录，不能启动。先跑：wmcl login")
        print("（本启动器只提供微软账号登录路径，没有离线/本地用户名启动）")
        return 3
    try:
        account = auth.ensure_fresh(account)
    except auth.AuthError as exc:
        print(f"账号令牌不可用：{exc}")
        print(f"重新登录：wmcl login   （账号 {account.get('name') or account.get('uuid')}）")
        return 3
    return launch(args.version, meta, settings, account=account,
                  width=args.width, height=args.height)


# ---------------------------------------------------------------- 账号

def cmd_login(args) -> int:
    try:
        client_id, source = auth.resolve_client_id(args.client_id)
    except auth.MissingClientId as exc:
        print(exc)
        return 2
    if source == "env":
        print(f"  client_id 来自环境变量 {auth.CLIENT_ID_ENV}")
    auth.login(client_id)
    return 0


def cmd_accounts(args) -> int:
    store = auth.load_store()
    if not store["accounts"]:
        print("还没有账号，先跑：wmcl login")
        return 0
    for a in store["accounts"]:
        mark = "*" if a["uuid"] == store.get("active") else " "
        cid = a.get("client_id", "")
        tag = (cid[:8] + "…") if cid else "未记录 client_id"
        print(f" {mark} {a['name']:<18} {a['uuid']}  "
              f"[{tag}]  {auth.token_state(a)}")
    print("\n* 为当前使用账号；wmcl switch <名字> 切换")
    return 0


def cmd_switch(args) -> int:
    store = auth.load_store()
    hit = [a for a in store["accounts"]
           if a["uuid"] == args.who or a["name"].lower() == args.who.lower()]
    if not hit:
        print(f"没有找到账号：{args.who}")
        return 2
    auth.set_active(hit[0]["uuid"])
    print(f"已切换到 {hit[0]['name']}")
    return 0


def cmd_logout(args) -> int:
    store = auth.load_store()
    target = args.who
    if target:
        hit = [a for a in store["accounts"]
               if a["uuid"] == target or a["name"].lower() == target.lower()]
        if not hit:
            print(f"没有找到账号：{target}")
            return 2
        auth.remove(hit[0]["uuid"])
        print(f"已删除 {hit[0]['name']}")
    else:
        for a in store["accounts"]:
            auth.remove(a["uuid"])
        print("已删除全部本地账号")
    return 0


# ---------------------------------------------------------------- 实例配置

def cmd_instance(args) -> int:
    """`wmcl instance` 子命令分发：list / new / rm / rename / clone / show / edit / set。"""
    if args.action == "list":
        return _instance_list()
    if args.action == "new":
        return _instance_new(args)

    vid = args.vid
    if not (Paths.instances / vid).exists():
        if (Paths.versions / vid / f"{vid}.json").exists():
            print(f"还没有名为 {vid} 的实例；wmcl instance new {vid} 可直接建一个")
        else:
            print(f"实例不存在：{vid}（先安装对应版本）")
        return 2

    handler = {
        "rm": _instance_rm,
        "rename": _instance_rename,
        "clone": _instance_clone,
        "show": _instance_show,
        "edit": _instance_edit,
        "set": _instance_set,
    }[args.action]
    return handler(vid, args)


def _instance_list() -> int:
    rows = instance_cfg.list_all()
    if not rows:
        print("还没有实例：wmcl install <版本> 会自动建一个")
        return 0
    print("  " + _pad("实例目录", 26) + _pad("版本", 22) + _pad("显示名", 16) + "内存")
    for r in rows:
        inst = instance_cfg.load(r["dir"])
        lo, hi = inst.get("memory_min"), inst.get("memory_max")
        mem = f"{lo or '?'}~{hi or '?'}M" if (lo or hi) else "全局"
        # 版本目录被人删过就标出来，不然启动时才莫名其妙失败
        has_ver = (Paths.versions / r["version"] / f"{r['version']}.json").exists()
        print("  " + _pad(r["dir"], 26) + _pad(r["version"], 22)
              + _pad(r["name"], 16) + mem + ("" if has_ver else "  ← 版本不存在"))
    return 0


def _instance_new(args) -> int:
    if not args.vid:
        print("用法：wmcl instance new <版本 id> [实例名]")
        print("例如：wmcl instance new 1.21.1 生存服")
        return 2
    try:
        p = instance_cfg.new(args.vid, args.inst_name)
    except (FileNotFoundError, FileExistsError, ValueError) as exc:
        print(exc)
        return 2
    print(f"实例已创建：{p}")
    print(f"启动：python3 -m wmcl launch {p.parent.name}")
    return 0


def _instance_rm(vid: str, args) -> int:
    try:
        mb = instance_cfg.size_of(vid) / 1024 / 1024
    except OSError:
        mb = 0
    print(f"实例 {vid} 占用 {mb:.1f} MB（含存档/mods/日志，删了不进回收站）")
    if not args.yes:
        if not sys.stdin.isatty():
            print("非交互环境请加 --yes")
            return 2
        try:
            ans = input(f"确认删除 {vid}？输入 yes 继续：")
        except EOFError:
            return 2
        if ans.strip().lower() != "yes":
            print("已取消")
            return 1
    try:
        instance_cfg.remove(vid)
    except (FileNotFoundError, OSError) as exc:
        print(exc)
        return 2
    print(f"已删除实例 {vid}")
    return 0


def _instance_rename(vid: str, args) -> int:
    new = args.inst_name or args.name
    if not new:
        print("用法：wmcl instance rename <旧实例名> <新实例名>")
        return 2
    try:
        p = instance_cfg.rename(vid, new)
    except (FileNotFoundError, FileExistsError, ValueError, OSError) as exc:
        print(exc)
        return 2
    print(f"已改名为 {p.name}（版本 {instance_cfg.version_of(p.name)}）")
    return 0


def _instance_clone(vid: str, args) -> int:
    name = args.inst_name or args.name
    try:
        p = instance_cfg.clone(vid, name)
    except (FileNotFoundError, FileExistsError, ValueError, OSError) as exc:
        print(exc)
        return 2
    print(f"已复制到 {p.name}（版本 {instance_cfg.version_of(p.name)}）")
    return 0


def _instance_show(vid: str, args) -> int:
    data = instance_cfg.load(vid)
    print(f"配置文件：{instance_cfg.path(vid)}")
    print(json.dumps(data, ensure_ascii=False, indent=2) if data
          else "(尚未创建；wmcl instance edit 会生成)")
    return 0


def _instance_edit(vid: str, args) -> int:
    if not instance_cfg.path(vid).exists():
        instance_cfg.write_template(vid)
    editor = os.environ.get("EDITOR", "nano")
    return subprocess.call([editor, str(instance_cfg.path(vid))])


def _instance_set(vid: str, args) -> int:
    """改单个字段：版本 / 显示名 / 内存 / 额外 JVM / 环境变量 / Java / 窗口。"""
    data = instance_cfg.load(vid)
    if args.ver:
        v = args.ver.strip()
        if not (Paths.versions / v / f"{v}.json").exists():
            print(f"版本 {v} 还没装（wmcl list 看已装版本）")
            return 2
        data["version"] = v
    if args.name:
        data["name"] = args.name
    if args.mem:
        lo, hi = (args.mem.split(":") + [""])[:2]
        data["memory_min"] = int(lo)
        data["memory_max"] = int(hi or lo)
    if args.extra_jvm:
        data["jvm_args_extra"] = [a for a in args.extra_jvm.split() if a]
    if args.env:
        env = data.setdefault("env", {})
        for chunk in args.env.split(","):
            if "=" in chunk:
                k, v = chunk.split("=", 1)
                env[k.strip()] = v.strip()
    if args.java:
        data["java_path"] = args.java
    if args.width:
        data["width"] = args.width
    if args.height:
        data["height"] = args.height
    path = instance_cfg.save(vid, data)
    print(f"已写入 {path}")
    return 0


def cmd_doctor(args) -> int:
    meta, _ = _meta(args)
    settings = config.load_settings()
    return run_doctor(args.vid, meta, settings)


def cmd_crash(args) -> int:
    return crash_mod.run(args.vid, args.full)


def cmd_settings(args) -> int:
    where = config.ensure_settings() or Paths.settings
    if args.action == "path":
        print(where)
        return 0
    if args.action == "edit":
        editor = os.environ.get("EDITOR") or os.environ.get("VISUAL") or "nano"
        return subprocess.call([editor, str(where)])
    data = {k: v for k, v in config.load_settings().items() if k in config.SETTINGS_KEYS}
    print(f"# {where}")
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def cmd_tui(args) -> int:
    from .tui import main as tui_main
    return tui_main()


def _build_parser() -> argparse.ArgumentParser:
    """全部子命令的参数定义集中在这里；加一个命令只改这一处，main 保持短。"""
    p = argparse.ArgumentParser(prog="wmcl",
                                description="WMCL — 第三方 Minecraft: Java Edition 启动器（零依赖，BMCLAPI 优先）")
    p.add_argument("--version", action="version",
                   version=f"%(prog)s {__version__}（WMCL）")
    p.add_argument("--source", default=None, choices=["mirror", "official"],
                   help="下载源；默认读 settings.json")
    sub = p.add_subparsers(dest="cmd", required=False)
    p.set_defaults(func=cmd_tui)          # wmcl 裸跑 = 直接进 TUI

    s = sub.add_parser("versions", help="列出可安装的原版版本")
    s.add_argument("--limit", type=int, default=20)
    s.set_defaults(func=cmd_versions)

    s = sub.add_parser("list", help="列出已安装版本")
    s.set_defaults(func=cmd_list)

    s = sub.add_parser("install", help="安装原版")
    s.add_argument("version")
    s.set_defaults(func=cmd_install)

    s = sub.add_parser("fabric", help="安装 Fabric")
    s.add_argument("mc")
    s.add_argument("loader", nargs="?", default="latest")
    s.set_defaults(func=cmd_fabric)

    s = sub.add_parser("neoforge", help="安装 NeoForge")
    s.add_argument("mc")
    s.add_argument("version", nargs="?", default="latest")
    s.set_defaults(func=cmd_neoforge)

    s = sub.add_parser("launch", help="启动某个版本")
    s.add_argument("version")
    s.add_argument("--width", type=int, default=None)
    s.add_argument("--height", type=int, default=None)
    s.set_defaults(func=cmd_launch)

    s = sub.add_parser("login", help="微软正版登录（设备码流程）")
    s.add_argument("--client-id", default=None, help="Azure 应用 client_id")
    s.set_defaults(func=cmd_login)

    s = sub.add_parser("accounts", help="列出本地账号")
    s.set_defaults(func=cmd_accounts)

    s = sub.add_parser("switch", help="切换当前账号")
    s.add_argument("who", help="账号名或 uuid")
    s.set_defaults(func=cmd_switch)

    s = sub.add_parser("logout", help="删除本地账号")
    s.add_argument("who", nargs="?", default=None, help="不填则删除全部")
    s.set_defaults(func=cmd_logout)

    s = sub.add_parser("tui", help="终端界面（默认，裸跑 wmcl 就是它）")
    s.set_defaults(func=cmd_tui)

    s = sub.add_parser("settings", help="全局设置：show 打印，edit 用 $EDITOR 打开")
    s.add_argument("action", nargs="?", default="show", choices=["show", "edit", "path"])
    s.set_defaults(func=cmd_settings)

    s = sub.add_parser("doctor", help="环境体检：内存/Java/库/磁盘/Wayland")
    s.add_argument("vid", nargs="?", default=None, help="只体检某个实例")
    s.set_defaults(func=cmd_doctor)

    s = sub.add_parser("crash", help="摘要最近一次崩溃日志")
    s.add_argument("vid", nargs="?", default=None)
    s.add_argument("--full", action="store_true", help="同时打印原始内容")
    s.set_defaults(func=cmd_crash)

    s = sub.add_parser("instance", help="实例管理：新建/改名/复制/删除、内存/JVM参数/Java")
    s.add_argument("action", choices=["list", "new", "show", "edit", "set", "rename",
                                      "rm", "clone"])
    s.add_argument("vid", nargs="?", default="",
                   help="new 时是版本 id，其余动作是实例目录名")
    s.add_argument("inst_name", nargs="?", default=None,
                   help="new 时的实例目录名 / rename 时的新名字，省略自动取 <版本id>")
    s.add_argument("--name", default=None)
    s.add_argument("--mem", default=None, help="最小:最大 MB，例如 1024:4096")
    s.add_argument("--extra-jvm", dest="extra_jvm", default=None,
                   help="额外 JVM 参数（追加到全局 jvm_args 后面）")
    s.add_argument("--env", default=None, help="KEY=VALUE,KEY2=VALUE2")
    s.add_argument("--java", default=None)
    s.add_argument("--width", type=int, default=None)
    s.add_argument("--height", type=int, default=None)
    s.add_argument("--version", dest="ver", default=None,
                   help="set 时改版本指向（必须已安装，wmcl list 可查）")
    s.add_argument("--yes", action="store_true", help="rm 时跳过确认")
    s.set_defaults(func=cmd_instance)

    return p


def _normalize_argv(raw: list[str]) -> list[str]:
    """把 `--extra-jvm "-Xss4m ..."` 折成 `--extra-jvm=...`。

    后面那一串必然以 - 开头，argparse 会把它们当成新选项，这里先粘起来。
    """
    fixed: list[str] = []
    i = 0
    while i < len(raw):
        if raw[i] == "--extra-jvm" and i + 1 < len(raw):
            fixed.append("--extra-jvm=" + raw[i + 1])
            i += 2
            continue
        fixed.append(raw[i])
        i += 1
    return fixed


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(
        _normalize_argv(list(sys.argv[1:] if argv is None else argv)))
    config.migrate_legacy_root()
    Paths.ensure()
    created = config.ensure_settings()
    if created:
        os.environ["WMCL_FIRST_RUN"] = "1"
        if args.func is not cmd_tui:      # 进 TUI 就不在备屏外面刷这几行，界面里有提示
            print(f"[info] 首次运行，已创建全局设置：{created}")
            print("       内存 / JVM / env 想调就改这里，不改也能直接用。")
    if args.source is None:
        args.source = config.load_settings().get("source", "mirror")
    try:
        return args.func(args)
    except (DownloadError, RuntimeError) as exc:
        print(f"\n[error] {exc}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        # wmcl xxx | head 这类下游提前关闭管道的情况，安静退出
        try:
            sys.stdout.close()
        except Exception:
            pass
        return 0
    except KeyboardInterrupt:
        print("\n已中断")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
