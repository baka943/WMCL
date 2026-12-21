# SPDX-License-Identifier: GPL-3.0-or-later

"""UI copy: English only.

This used to hold ZH / EN tables plus runtime language detection (LANG,
settings.json lang). Both are gone: the UI has one language. The key table stays so
copy lives in one place, changing a sentence needs no repo-wide search, and layout can
estimate widths from the longest string.

English-only also made widths countable: UI copy is all half-width, so fit/clip only
matters for user data (instance names may be CJK).
"""
from __future__ import annotations


T: dict[str, str] = {
    # ---- acct
    "acct.expired": "renew",
    "acct.genuine": "Genuine",
    "acct.genuine_ttl": "Genuine ✓ {h}h{m}m",
    "acct.hint_login": "(no accounts, press L)",
    "acct.none": "Not signed in",
    "acct.reverify_v": "Re-verify · V",
    "acct.unverified": "Unverified",
    "acct.unverified_v": "Unverified · V",
    # ---- act
    "act.account": "Accounts",
    "act.back": "back",
    "act.config": "Config",
    "act.copy": "copy",
    "act.crash": "Crash summary: {name}",
    "act.delete": "Delete",
    "act.dir": "Folder",
    "act.doctor": "Doctor",
    "act.edit": "Edit {name}",
    "act.edit_settings": "Edit global settings.json",
    "act.globals": "globals",
    "act.back": "back",
    "act.follow": "follow",
    "act.launch": "Launch {name}",
    "act.launch_short": "launch",
    "act.log": "log",
    "act.login": "Sign in with Microsoft",
    "act.login_short": "login",
    "act.mods": "Mods",
    "act.page": "page",
    "act.new": "new",
    "act.quit": "quit",
    "act.rename": "rename",
    "act.scroll": "scroll",
    "act.select": "select",
    "act.toggle": "on/off",
    # ---- confirm
    "confirm.copy_big": "{gb:.1f} GB, copying the whole folder is slow. Continue?",
    "confirm.delete": "Delete \"{name}\"? {mb:.1f} MB, saves included",
    # ---- count
    "count.items": "{n} items",
    # ---- err
    "err.copy": "Copy failed: {err}",
    "err.delete": "Delete failed: {err}",
    "err.dir_missing": "No such dir: {path}",
    "err.install": "Install failed (exit code {rc})",
    "err.login_first": "sign in first",
    "err.login_to_launch": "Sign in with a Microsoft account first",
    "err.min_size": "needs {w}×{h}, press q to quit",
    "err.need_tty_hint": "non-interactive: wmcl list / wmcl launch <instance> / wmcl instance list",
    "err.no_fm": "File manager not found: {cmd}",
    "err.no_instance": "Nothing to launch",
    "err.no_manifest": "Can't fetch the version list (offline?) — type the id",
    "err.not_exist": "missing: {p}",
    "err.not_tty": "wmcl's TUI needs a real terminal (stdout is not a tty)",
    "err.nothing_to_copy": "Nothing to copy",
    "err.nothing_to_delete": "Nothing to delete",
    "err.nothing_to_edit": "Nothing to edit",
    "err.nothing_to_rename": "Nothing to rename",
    "err.open": "Open failed: {err}",
    "err.read_cfg": "Config error: {err}",
    "err.read_instance": "Failed to read instances: {err}",
    "err.rename": "Rename failed: {err}",
    "err.theme": "Theme load failed: {err}",
    "err.too_small": "Window too small: {w}×{h}",
    "err.ver_dir": "Version folder missing; edit instance.json's version — wmcl list shows what's installed",
    # ---- hint
    "dialog.confirm": "Confirm",
    "btn.yes": "[Y] es",
    "btn.no": "(N) o",
    "hint.auto_instance": "it creates the instance for you",
    "hint.enter_latest": "Enter = {latest}",
    "hint.loader_mods": "Pick Fabric or NeoForge for mods",
    "hint.log_scroll": " ↑↓/jk scroll  PgUp/PgDn page  q back",
    "hint.mods_dir": "Press l to open the mods dir",
    "hint.more_lines": "…{n} more lines",
    "hint.pick": "↑↓ select  ⏎ ok  Esc cancel",
    "hint.pick_short": "⏎ ok  Esc cancel",
    "hint.press_l": "press l to look inside the instance dir",
    "hint.press_n": "Press N to create one",
    "hint.set_editor": "Set EDITOR first (e.g. export EDITOR=vim)",
    "hint.tabs": "1-9 switch · q back",
    # ---- inst
    "inst.based_on": "on {ver}",
    "inst.ver_missing": "Version missing",
    # ---- java
    "java.auto_download": "{a} · will fetch JDK {n}",
    "java.auto_path": "{a} · {p}",
    "java.auto_runtime": "{a} · runtime/{d}",
    # ---- key
    "key.space": "space",
    # ---- left
    "left.account_no": "{n} acct · a",
    "left.last": "Last",
    "left.login_key": "L sign in",
    "left.no_record": "No launch history yet",
    "left.settings": "Globals",
    "left.user": "Users",
    # ---- loader
    "loader.vanilla": "Vanilla (no loader)",
    # ---- mid
    "mid.empty": "No instances yet",
    "mid.empty_hint": "details of the selected instance",
    "mid.title": "Instances",
    # ---- mods
    "mods.count": "{n}/{total} on",
    "mods.dir_missing": "mods/ not found (created when a mod is installed)",
    "mods.empty": "No mods in mods/",
    "mods.none": "no mods",
    "mods.open_key": "M opens folder",
    # ---- msg
    "msg.at_main": "Already at the top level",
    "msg.copied": "Copied as {name}",
    "msg.copy_cancel": "Copy cancelled",
    "msg.copying": "Copying… (saves, mods, logs included)",
    "msg.delete_cancel": "Delete cancelled",
    "msg.deleted": "Deleted {name}",
    "msg.doctor": "Doctor: {name}",
    "msg.exit_code": "exit {rc}, press q to return…",
    "msg.fetching_versions": "Fetching version list…",
    "log.empty": "No output yet",
    "log.exit": "exit {rc}",
    "log.running": "run {s}",
    "log.title": "Game log",
    "msg.game_exit": "game exited ({rc})",
    "msg.game_running": "A game is still running",
    "msg.no_log": "No game log yet: press Enter to launch an instance first",
    "msg.no_instance_log": "No log for {name}: launch it once first",
    "msg.log_empty": "Log for {name} is empty",
    "msg.signed_in": "Signed in; launching again",
    "confirm.relogin": "MC token was rejected by the server. Sign in again now?",
    # ---- inline sign-in modal
    "login.title": "Sign in with Microsoft",
    "login.browser": "1) open the authorization page in your browser",
    "login.code": "2) enter this code (copied): {code}",
    "login.waiting": "waiting for authorization… keep this launcher open",
    "login.done": "Signed in: {name}",
    "login.esc": "ESC cancel",
    "login.continue": "Enter continue",
    "msg.relogin_hint": "press L to sign in again",
    "err.login_tui_hint": "return to the launcher and press L",
    "err.login_failed": "Sign-in failed; the log above has the reason",
    "err.need_client_id": "No client_id: set WMCL_CLIENT_ID or run `wmcl login --client-id <id>`",
    "msg.installed": "Installed {name}",
    "msg.installing": "Installing {what}…",
    "msg.mod_toggled": "{act}: {name}",
    "msg.mods": "Mods · {name}",
    "msg.name_same": "Name unchanged",
    "msg.new_cancel": "Cancelled",
    "msg.offline": "Offline, using cached token",
    "msg.read_back": "Reloaded {name}",
    "msg.refreshed": "Refreshed",
    "msg.renamed": "Renamed to {name}",
    "msg.renamed_no_ver": "Renamed to {name}, but its version is missing — press E",
    "msg.settings_created": "Created settings.json ({path}) — press e to edit",
    "msg.settings_reloaded": "Settings reloaded",
    "msg.switched": "Switched to {name} (q back)",
    "msg.verified": "Verified",
    "msg.verifying": "Verifying…",
    # ---- pick
    "pick.choose_version": "Choose a game version",
    "pick.filter": "type to filter",
    "pick.loader_version": "{loader} version",
    "pick.no_match": "No match — Enter uses \"{q}\"",
    # ---- prompt
    "prompt.inst_name": "New name (Enter = default)",
    "prompt.new_inst": "Instance name (Enter = {name})",
    "prompt.rename_inst": "New name (Enter = keep)",
    "prompt.version_id": "Game version id",
    # ---- right
    "right.env_count": "env  {n} items",
    "right.env_empty": "env  empty (inherit)",
    "right.instance": "Instance",
    "right.jvm": "JVM args",
    "right.jvm_empty": "(no extra args)",
    "right.log": "Recent log",
    "right.log_when": "log {when}",
    "right.last": "Last launch",
    "right.no_record": "never launched",
    "right.mods": "Mods",
    "right.mods_n": "mods {n}",
    "right.no_log": "No log yet — launch once first",
    "right.packs": "packs {n}",
    "right.saves": "saves {n}",
    # ---- time
    "time.days_ago": "{n}d ago",
    "time.hours_ago": "{n}h ago",
    "time.just_now": "just now",
    "time.minutes_ago": "{n}m ago",
    # ---- word
    "word.account": "Accounts",
    "word.auto": "Auto",
    "word.builtin": "Built-in",
    "word.columns": "Layout",
    "word.disabled": "off",
    "word.empty": "empty",
    "word.enabled": "on",
    "word.folder": "Folder",
    "word.loader": "Loader",
    "word.memory": "Memory",
    "word.mirror": "mirror",
    "word.mirror_bmclapi": "BMCLAPI",
    "word.name": "Name",
    "word.none": "none",
    "word.official": "Official",
    "word.source": "Source",
    "word.theme": "Theme",
    "word.type": "Type",
    "word.unset": "unset",
    "word.vanilla": "Vanilla",
    "word.version": "Version",
    "word.window": "Window",
}

def t(key: str) -> str:
    """Look up a string. A misspelled key returns itself; test_text guards the table against that."""
    return T.get(key, key)


def tf(key: str, **kw) -> str:
    """String with placeholders: tf("msg.installed", name="x"). Missing args do not raise, the raw string comes back."""
    try:
        return T.get(key, key).format(**kw)
    except (KeyError, IndexError, ValueError):
        return T.get(key, key)
