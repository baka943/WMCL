# SPDX-License-Identifier: GPL-3.0-or-later

"""CLI entry point: python -m wmcl <command>."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import unicodedata

from . import __version__, config, crash as crash_mod, instance as instance_cfg
from .config import Paths

# 重型模块（meta / net / install / loaders / launch / java / doctor / auth）一律在用到它的
# 子命令里就地 import：裸 `wmcl` 进 TUI 只该付 argparse + config 的钱，不该顺带把
# install、loaders 这些各占 30-40 ms 的链连根拔起。模块已进 sys.modules，重复 import 是
# 一次字典查找，不走磁盘。


def _pad(s: str, width: int) -> str:
    """Pad to terminal display width (CJK counts as two columns)."""
    w = sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in s)
    return s + " " * max(0, width - w)


def _meta(args) -> tuple:
    from .meta import Meta
    from .net import Downloader

    dl = Downloader(mirror=(args.source != "official"))
    return Meta(dl), dl


_last_paint = [0.0]


def _bar(done: int, total: int, name: str) -> None:
    """Single-line progress. On a tty redraw in place with \\r; when piped to a
    log, print one line per 10% step.

    Note: done >= total is not a reliable end marker -- some tasks carry no
    size, so total can be smaller than the real byte count and every finished
    file would look like the end, spamming a screen of 100%.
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
    """Wrap up a batch: on a tty print a newline so stats do not glue to the bar."""
    import sys
    _bar._last = -1
    _last_paint[0] = 0.0
    if sys.stdout.isatty():
        print(flush=True)


def cmd_versions(args) -> int:
    meta, _ = _meta(args)
    rel = meta.release_versions()
    print(f"Latest release: {meta.manifest()['latest']['release']}")
    for v in rel[: args.limit]:
        print(f"  {v['id']:<14} {v['type']:<8} {v['releaseTime'][:10]}")
    return 0


def cmd_list(args) -> int:
    from .meta import Meta
    from .net import Downloader
    rows = Meta(Downloader()).installed()
    if not rows:
        print("No versions installed yet")
        return 0
    for r in rows:
        tag = r["inheritsFrom"] or "vanilla"
        print(f"  {r['id']:<34} based on {tag:<16} {'jar✓' if r['jar'] else 'jar-'}")
    return 0


def cmd_install(args) -> int:
    from .install import install_vanilla
    meta, dl = _meta(args)
    install_vanilla(args.version, dl, meta, progress=_bar)
    return 0


def cmd_fabric(args) -> int:
    from .loaders import install_fabric
    meta, dl = _meta(args)
    loader = args.loader
    if not loader or loader == "latest":
        data = meta.fabric_loaders(args.mc)
        loader = data[0]["loader"]["version"]
        print(f"Using latest Fabric loader {loader}")
    install_fabric(args.mc, loader, dl, meta, progress=_bar)
    return 0


def cmd_neoforge(args) -> int:
    from .java import ensure_java, java_major, required_major
    from .loaders import install_neoforge
    meta, dl = _meta(args)
    ver = args.version
    if not ver or ver == "latest":
        data = meta.neoforge_versions(args.mc)
        if not data:
            print("NeoForge version list unavailable; pass an explicit version")
            return 2
        ver = data[-1]["version"]
        print(f"Using latest NeoForge {ver}")
    settings = config.load_settings()
    mc_version = meta.version_json(args.mc)
    need = required_major(mc_version)
    java = ensure_java(settings, mc_version, dl)
    print(f"Using Java: {java} ({java_major(java)}; this version needs {need})")
    if need and java_major(java) < need:
        raise RuntimeError(f"Java too old: need {need}, have {java_major(java)}")
    install_neoforge(args.mc, ver, java, dl, meta, progress=_bar)
    return 0


def cmd_launch(args) -> int:
    from . import auth
    from .launch import launch
    meta, _ = _meta(args)
    settings = config.load_settings()
    inst_dir, ver_id, _inst = instance_cfg.resolve(args.version)
    if not (Paths.versions / ver_id / f"{ver_id}.json").exists():
        if instance_cfg.path(inst_dir).exists():
            # 实例在、版本不在：多半是改名/手改配置把 version 写成了目录名
            print(f"Instance {inst_dir} points at a missing version: config says {ver_id}, "
                  f"but versions/{ver_id}/{ver_id}.json does not exist")
            print(f"Fix: wmcl instance set {inst_dir} --version <installed id>"
                  f" (wmcl list shows installed versions)")
        else:
            print(f"Instance/version not found: {args.version} (looked for versions/{ver_id}/{ver_id}.json)")
            print("Installed versions: wmcl list        Existing instances: wmcl instance list")
        return 2
    # 没有已验证所有权的账号就不启动：不做任何「离线身份」兜底。
    account = auth.active_account()
    if account is None:
        print("Not signed in; cannot launch. Run: wmcl login")
        print("(This launcher only supports Microsoft accounts; no offline or local-username launch.)")
        return 3
    try:
        account = auth.ensure_fresh(account)
    except auth.AuthError as exc:
        print(f"Account token unusable: {exc}")
        who = account.get("name") or account.get("uuid")
        if os.environ.get("WMCL_TUI"):
            print(f"Sign in again in the launcher: press L   (account {who})")
        else:
            print(f"Sign in again: wmcl login   (account {who})")
        return 3
    return launch(args.version, meta, settings, account=account,
                  width=args.width, height=args.height)


# ---------------------------------------------------------------- 账号

def cmd_login(args) -> int:
    from . import auth
    try:
        client_id, source = auth.resolve_client_id(args.client_id)
    except auth.MissingClientId as exc:
        print(exc)
        return 2
    if source == "env":
        print(f"  client_id from environment {auth.CLIENT_ID_ENV}")
    elif source == "builtin":
        print("  client_id from the built-in value (obfuscated, experimental; revoke it on Azure anytime)")
    auth.login(client_id)
    return 0


def cmd_accounts(args) -> int:
    from . import auth
    store = auth.load_store()
    if not store["accounts"]:
        print("No accounts yet. Run: wmcl login")
        return 0
    for a in store["accounts"]:
        mark = "*" if a["uuid"] == store.get("active") else " "
        print(f" {mark} {a['name']:<18} {a['uuid']}  {auth.token_state(a)}")
    print("\n* = current account; wmcl switch <name> to switch")
    return 0


def cmd_switch(args) -> int:
    from . import auth
    store = auth.load_store()
    hit = [a for a in store["accounts"]
           if a["uuid"] == args.who or a["name"].lower() == args.who.lower()]
    if not hit:
        print(f"No such account: {args.who}")
        return 2
    auth.set_active(hit[0]["uuid"])
    print(f"Switched to {hit[0]['name']}")
    return 0


def cmd_logout(args) -> int:
    from . import auth
    store = auth.load_store()
    target = args.who
    if target:
        hit = [a for a in store["accounts"]
               if a["uuid"] == target or a["name"].lower() == target.lower()]
        if not hit:
            print(f"No such account: {target}")
            return 2
        auth.remove(hit[0]["uuid"])
        print(f"Removed {hit[0]['name']}")
    else:
        for a in store["accounts"]:
            auth.remove(a["uuid"])
        print("Removed all local accounts")
    return 0


# ---------------------------------------------------------------- 实例配置

def cmd_instance(args) -> int:
    """Dispatch `wmcl instance` subcommands: list / new / rm / rename / clone / show / edit / set."""
    if args.action == "list":
        return _instance_list()
    if args.action == "new":
        return _instance_new(args)

    vid = args.vid
    if not (Paths.instances / vid).exists():
        if (Paths.versions / vid / f"{vid}.json").exists():
            print(f"No instance named {vid}; wmcl instance new {vid} would create one")
        else:
            print(f"No such instance: {vid} (install the matching version first)")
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
        print("No instances yet: wmcl install <version> creates one automatically")
        return 0
    print("  " + _pad("Folder", 26) + _pad("Version", 22) + _pad("Name", 16) + "Memory")
    for r in rows:
        inst = instance_cfg.load(r["dir"])
        lo, hi = inst.get("memory_min"), inst.get("memory_max")
        mem = f"{lo or '?'}~{hi or '?'}M" if (lo or hi) else "global"
        # 版本目录被人删过就标出来，不然启动时才莫名其妙失败
        has_ver = (Paths.versions / r["version"] / f"{r['version']}.json").exists()
        print("  " + _pad(r["dir"], 26) + _pad(r["version"], 22)
              + _pad(r["name"], 16) + mem + ("" if has_ver else "  <- version missing"))
    return 0


def _instance_new(args) -> int:
    if not args.vid:
        print("Usage: wmcl instance new <version id> [name]")
        print("Example: wmcl instance new 1.21.1 survival")
        return 2
    try:
        p = instance_cfg.new(args.vid, args.inst_name)
    except (FileNotFoundError, FileExistsError, ValueError) as exc:
        print(exc)
        return 2
    print(f"Instance created: {p}")
    print(f"Launch: python3 -m wmcl launch {p.parent.name}")
    return 0


def _instance_rm(vid: str, args) -> int:
    try:
        mb = instance_cfg.size_of(vid) / 1024 / 1024
    except OSError:
        mb = 0
    print(f"Instance {vid} uses {mb:.1f} MB (saves/mods/logs included; deletion is permanent)")
    if not args.yes:
        if not sys.stdin.isatty():
            print("Non-interactive shell: add --yes")
            return 2
        try:
            ans = input(f"Delete {vid}? Type yes to continue: ")
        except EOFError:
            return 2
        if ans.strip().lower() != "yes":
            print("Cancelled")
            return 1
    try:
        instance_cfg.remove(vid)
    except (FileNotFoundError, OSError) as exc:
        print(exc)
        return 2
    print(f"Deleted instance {vid}")
    return 0


def _instance_rename(vid: str, args) -> int:
    new = args.inst_name or args.name
    if not new:
        print("Usage: wmcl instance rename <old> <new>")
        return 2
    try:
        p = instance_cfg.rename(vid, new)
    except (FileNotFoundError, FileExistsError, ValueError, OSError) as exc:
        print(exc)
        return 2
    print(f"Renamed to {p.name} (version {instance_cfg.version_of(p.name)})")
    return 0


def _instance_clone(vid: str, args) -> int:
    name = args.inst_name or args.name
    try:
        p = instance_cfg.clone(vid, name)
    except (FileNotFoundError, FileExistsError, ValueError, OSError) as exc:
        print(exc)
        return 2
    print(f"Copied to {p.name} (version {instance_cfg.version_of(p.name)})")
    return 0


def _instance_show(vid: str, args) -> int:
    data = instance_cfg.load(vid)
    print(f"Config file: {instance_cfg.path(vid)}")
    print(json.dumps(data, ensure_ascii=False, indent=2) if data
          else "(not created yet; wmcl instance edit creates it)")
    return 0


def _instance_edit(vid: str, args) -> int:
    if not instance_cfg.path(vid).exists():
        instance_cfg.write_template(vid)
    editor = os.environ.get("EDITOR", "nano")
    return subprocess.call([editor, str(instance_cfg.path(vid))])


def _instance_set(vid: str, args) -> int:
    """Change one field: version / name / memory / extra JVM / env / Java / window."""
    data = instance_cfg.load(vid)
    if args.ver:
        v = args.ver.strip()
        if not (Paths.versions / v / f"{v}.json").exists():
            print(f"Version {v} is not installed (see wmcl list)")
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
    print(f"Wrote {path}")
    return 0


def cmd_doctor(args) -> int:
    from .doctor import run as run_doctor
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
    """All subcommand definitions live here; adding a command touches only this block."""
    p = argparse.ArgumentParser(prog="wmcl",
                                description="WMCL - third-party Minecraft: Java Edition launcher (zero deps, BMCLAPI first)")
    p.add_argument("--version", action="version",
                   version=f"%(prog)s {__version__}（WMCL）")
    p.add_argument("--source", default=None, choices=["mirror", "official"],
                   help="download source; defaults to settings.json")
    sub = p.add_subparsers(dest="cmd", required=False)
    p.set_defaults(func=cmd_tui)          # wmcl 裸跑 = 直接进 TUI

    s = sub.add_parser("versions", help="list installable vanilla versions")
    s.add_argument("--limit", type=int, default=20)
    s.set_defaults(func=cmd_versions)

    s = sub.add_parser("list", help="list installed versions")
    s.set_defaults(func=cmd_list)

    s = sub.add_parser("install", help="install vanilla")
    s.add_argument("version")
    s.set_defaults(func=cmd_install)

    s = sub.add_parser("fabric", help="install Fabric")
    s.add_argument("mc")
    s.add_argument("loader", nargs="?", default="latest")
    s.set_defaults(func=cmd_fabric)

    s = sub.add_parser("neoforge", help="install NeoForge")
    s.add_argument("mc")
    s.add_argument("version", nargs="?", default="latest")
    s.set_defaults(func=cmd_neoforge)

    s = sub.add_parser("launch", help="launch a version")
    s.add_argument("version")
    s.add_argument("--width", type=int, default=None)
    s.add_argument("--height", type=int, default=None)
    s.set_defaults(func=cmd_launch)

    s = sub.add_parser("login", help="Microsoft sign-in (device code flow)")
    s.add_argument("--client-id", default=None, help="Azure app client_id")
    s.set_defaults(func=cmd_login)

    s = sub.add_parser("accounts", help="list local accounts")
    s.set_defaults(func=cmd_accounts)

    s = sub.add_parser("switch", help="switch the current account")
    s.add_argument("who", help="account name or uuid")
    s.set_defaults(func=cmd_switch)

    s = sub.add_parser("logout", help="remove a local account")
    s.add_argument("who", nargs="?", default=None, help="omit to remove all")
    s.set_defaults(func=cmd_logout)

    s = sub.add_parser("tui", help="terminal UI (default; bare wmcl runs this)")
    s.set_defaults(func=cmd_tui)

    s = sub.add_parser("settings", help="global settings: show prints, edit opens $EDITOR")
    s.add_argument("action", nargs="?", default="show", choices=["show", "edit", "path"])
    s.set_defaults(func=cmd_settings)

    s = sub.add_parser("doctor", help="environment check: memory/Java/libraries/disk/Wayland")
    s.add_argument("vid", nargs="?", default=None, help="check only this instance")
    s.set_defaults(func=cmd_doctor)

    s = sub.add_parser("crash", help="summarize the latest crash log")
    s.add_argument("vid", nargs="?", default=None)
    s.add_argument("--full", action="store_true", help="also print the raw content")
    s.set_defaults(func=cmd_crash)

    s = sub.add_parser("instance", help="instance management: new/rename/clone/remove, memory/JVM/Java")
    s.add_argument("action", choices=["list", "new", "show", "edit", "set", "rename",
                                      "rm", "clone"])
    s.add_argument("vid", nargs="?", default="",
                   help="version id for new; instance folder for other actions")
    s.add_argument("inst_name", nargs="?", default=None,
                   help="folder name for new / new name for rename; defaults to <version id>")
    s.add_argument("--name", default=None)
    s.add_argument("--mem", default=None, help="min:max MB, e.g. 1024:4096")
    s.add_argument("--extra-jvm", dest="extra_jvm", default=None,
                   help="extra JVM args (appended after global jvm_args)")
    s.add_argument("--env", default=None, help="KEY=VALUE,KEY2=VALUE2")
    s.add_argument("--java", default=None)
    s.add_argument("--width", type=int, default=None)
    s.add_argument("--height", type=int, default=None)
    s.add_argument("--version", dest="ver", default=None,
                   help="new version target for set (must be installed; see wmcl list)")
    s.add_argument("--yes", action="store_true", help="skip confirmation for rm")
    s.set_defaults(func=cmd_instance)

    return p


def _normalize_argv(raw: list[str]) -> list[str]:
    """Fold `--extra-jvm "-Xss4m ..."` into `--extra-jvm=...`.

    The tail after the flag starts with -, which argparse would treat as new
    options; glue it onto the flag here.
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
            print(f"[info] first run, created global settings: {created}")
            print("       memory / JVM / env are tunable here; defaults work as-is.")
    if args.source is None:
        args.source = config.load_settings().get("source", "mirror")
    try:
        return args.func(args)
    except Exception as exc:
        # DownloadError 属于 net，只为异常分支付一次 import
        from .net import DownloadError
        if not isinstance(exc, (DownloadError, RuntimeError)):
            raise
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
        print("\nInterrupted")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
