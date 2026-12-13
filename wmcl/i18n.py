# SPDX-License-Identifier: GPL-3.0-or-later

"""界面语言：中文写死在代码里，英文查表。

为什么这么干：整个 TUI 的文案都在 `t()` 里，中文就是源码里的原文，
加一条英文只需要在 `EN` 里补一行；漏翻的最坏结果是那句显示中文，
不会因为缺 key 崩掉或者显示一串 `ui.left.panel.title`。
"""
from __future__ import annotations

import os

# 语言：zh / en。auto 时看 LANG。
_lang = "zh"


def detect(value: str | None = None) -> str:
    """settings.json 的 lang 或环境变量 → zh / en。"""
    v = (value or "auto").strip().lower()
    if v in ("zh", "zh_cn", "zh-cn", "chinese", "中文"):
        return "zh"
    if v in ("en", "en_us", "en-us", "english"):
        return "en"
    env = (os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES")
           or os.environ.get("LANG") or "").strip().lower()
    if not env or env.startswith(("zh", "c", "posix")):
        return "zh"                     # C/POSIX/没设：按中文来，老用户不会突然变英文
    return "en"


def set_lang(value: str | None = None) -> str:
    global _lang
    _lang = detect(value)
    return _lang


def lang() -> str:
    return _lang


def t(text: str) -> str:
    """取当前语言下的文案。没有译文就原样返回中文。"""
    return EN.get(text, text) if _lang == "en" else text


def tf(text: str, **kw) -> str:
    """带占位符的文案：tf("已复制为 {name}", name="x")。"""
    try:
        return t(text).format(**kw)
    except (KeyError, IndexError, ValueError):
        return t(text)


# 中文原文 → 英文。键必须和代码里的字符串一模一样。
EN: dict[str, str] = {
    # ---- 框架 / 全局
    "用户": "Users",
    "全局配置": "Globals",
    "实例信息": "Instance",
    "模组信息": "Mods",
    "最近": "Last",
    "没有模组": "no mods",
    "M 打开目录": "M opens folder",
    "启用 {n}/{total}": "{n}/{total} on",
    # ---- vim 键位 / 模组界面
    "模组 · {name}": "Mods · {name}",
    "模组": "Mods",
    "mods 目录里没有模组": "No mods in mods/",
    "mods 目录不存在（装了模组自动创建）": "mods/ not found (created when a mod is installed)",
    "先按 l 进实例目录看看": "press l to look inside the instance dir",
    "↑↓ 选择  ⏎ 启动  l 目录  m 模组  N 新建  q 退出":
        "↑↓ select  ⏎ launch  l dir  m mods  N new  q quit",
    "按 l 打开 mods 目录": "Press l to open the mods dir",
    "启用": "on",
    "禁用": "off",
    "已{act}：{name}": "{act}: {name}",
    "改名失败：{err}": "Rename failed: {err}",
    "目录不存在：{path}": "No such dir: {path}",
    "打开失败：{err}": "Open failed: {err}",
    "找不到文件管理器：{cmd}": "File manager not found: {cmd}",
    "已经在主界面": "Already at the top level",
    "j/k 选择  空格 启用/禁用  l 目录  h 返回  q 退出":
        "j/k select  space on/off  l dir  h back  q quit",
    "实例": "Instances",
    "配置": "Config",
    "全局设置": "Global",
    "主题": "Theme",
    "布局": "Layout",
    "内置": "Built-in",
    "主题读取失败：{err}": "Theme load failed: {err}",
    "最近启动": "Last launch",
    "还没有启动记录": "No launch history yet",
    "窗口太小：{w}×{h}": "Window too small: {w}×{h}",
    "已创建全局设置 {path}（按 e 直接改）": "Created settings.json ({path}) — press e to edit",
    "读取实例失败：{err}": "Failed to read instances: {err}",
    "已刷新": "Refreshed",
    "刚刚": "just now",
    "{n} 分钟前": "{n}m ago",
    "{n} 小时前": "{n}h ago",
    "{n} 天前": "{n}d ago",

    # ---- 左栏
    "离线": "Offline",
    "未登录": "Not signed in",
    "需要登录后才能启动": "Sign in with a Microsoft account first",
    "只支持微软账号登录，没有离线启动": "Microsoft account sign-in only — no offline launch",
    "需续期": "renew",
    "正版": "Genuine",
    "正版 ✓ {h}h{m}m": "Genuine ✓ {h}h{m}m",
    "未校验": "Unverified",
    "未校验 · 按V": "Unverified · V",
    "需重验 · 按V": "Re-verify · V",
    "正在校验…": "Verifying…",
    "校验通过": "Verified",
    "网络不可用，先用本地缓存": "Offline, using cached token",
    "先登录": "sign in first",
    "L 登录": "L sign in",
    "{n} 号 · a": "{n} acct · a",
    "源": "Source",
    "镜像 BMCLAPI": "BMCLAPI",
    "官方": "Official",
    "自动": "Auto",
    "{a} · runtime/{d}": "{a} · runtime/{d}",
    "{a} · {p}": "{a} · {p}",
    "{a} · 将下载 JDK {n}": "{a} · will fetch JDK {n}",
    "不存在：{p}": "missing: {p}",
    "内存": "Memory",
    "窗口": "Window",
    "{n} 项": "{n} items",
    "空": "empty",
    "未设置": "unset",

    # ---- 中栏
    "还没有实例": "No instances yet",
    "按 N 新建": "Press N to create one",
    "装完自动建实例": "it creates the instance for you",

    # ---- 右栏
    "版本": "Version",
    "名称": "Name",
    "类型": "Type",
    "基于 {ver}": "on {ver}",
    "原版": "Vanilla",
    "版本缺失，启动会失败": "Version missing",
    "版本目录找不到，启动会失败。按 E 改 instance.json 的 version，wmcl list 看已装的版本。":
        "The version folder is gone, launching will fail. Press E and fix `version` "
        "in instance.json; `wmcl list` shows what is installed.",
    "JVM 参数": "JVM args",
    "…还有 {n} 行": "…{n} more lines",
    "（没有额外参数）": "(no extra args)",
    "（空，跟全局）": "(empty, follows global)",
    "内容": "Content",
    "存档{n}": "saves {n}",
    "模组{n}": "mods {n}",
    "包{n}": "packs {n}",
    "日志 {when}": "log {when}",
    "无": "none",
    "目录": "Folder",
    "最近日志": "Recent log",
    "读配置出错：{err}": "Config error: {err}",

    # ---- 输入 / 通用对话框
    " ↑↓/jk 滚动  PgUp/PgDn 翻页  q 返回": " ↑↓/jk scroll  PgUp/PgDn page  q back",
    "退出码 {rc}，按 q 回到界面…": "exit {rc}, press q to return…",
    "游戏退出（码 {rc}）": "game exited ({rc})",

    # ---- 动作
    "没有可启动的实例": "Nothing to launch",
    "启动 {name}": "Launch {name}",
    "没有实例可删": "Nothing to delete",
    "删除「{name}」？{mb:.1f}MB，存档一并删除": 'Delete "{name}"? {mb:.1f} MB, saves included',
    "已取消删除": "Delete cancelled",
    "删除失败：{err}": "Delete failed: {err}",
    "已删除实例 {name}": "Deleted {name}",
    "没有实例可复制": "Nothing to copy",
    "共 {gb:.1f} GB，整目录复制较慢，继续？": "{gb:.1f} GB, copying the whole folder is slow. Continue?",
    "已取消复制": "Copy cancelled",
    "新实例名（可改，回车用默认）": "New name (Enter = default)",
    "复制中…（存档、mods、日志一起拷）": "Copying… (saves, mods, logs included)",
    "复制失败：{err}": "Copy failed: {err}",
    "已复制为 {name}": "Copied as {name}",
    "没有实例可改名": "Nothing to rename",
    "实例新名字（回车=不改）": "New name (Enter = keep)",
    "名字没变": "Name unchanged",
    "改名失败：{err}": "Rename failed: {err}",
    "已改名为 {name}，但版本找不到，按 E 修 version": "Renamed to {name}, but its version is missing — press E",
    "已改名为 {name}": "Renamed to {name}",
    "没有实例可编辑": "Nothing to edit",
    "先 export EDITOR=vim（改配置靠它）": "Set EDITOR first (e.g. export EDITOR=vim)",
    "编辑 {name}": "Edit {name}",
    "已读回 {name}": "Reloaded {name}",
    "编辑全局设置 settings.json": "Edit global settings.json",
    "全局设置已重新加载": "Settings reloaded",
    "账号": "Accounts",
    "按 1-9 切换 · q 返回": "1-9 switch · q back",
    "（没有账号，按 L 登录）": "(no accounts, press L)",
    "已切换到 {name}（q 返回）": "Switched to {name} (q back)",
    "体检": "Doctor",
    "体检：{name}": "Doctor: {name}",
    "崩溃摘要：{name}": "Crash summary: {name}",
    "没找到日志，先启动一次": "No log yet — launch once first",
    "登录微软账号": "Sign in with Microsoft",

    # ---- 新建实例向导
    "新建实例": "New instance",
    "选游戏版本": "Game version",
    "输入可过滤，回车选定；没有列表就直接输版本 id": "Type to filter, Enter to pick",
    "加载器": "Loader",
    "原版（不装加载器）": "Vanilla (no loader)",
    "想装模组就选 Fabric 或 NeoForge": "Pick Fabric or NeoForge for mods",
    "选 {loader} 版本": "{loader} version",
    "回车={latest}": "Enter = {latest}",
    "实例名（回车用 {name}）": "Instance name (Enter = {name})",
    "已取消新建": "Cancelled",
    "拉不到版本列表（没网？），直接输版本 id 也行": "Can't fetch the version list (offline?) — type the id",
    "不装加载器，只装原版": "No loader, vanilla only",
    "正在安装 {what}…": "Installing {what}…",
    "安装失败（退出码 {rc}）": "Install failed (exit code {rc})",
    "已装好 {name}": "Installed {name}",
    "已装好 {name}，跳过重名": "Installed {name}",
    "版本已存在，换个名字": "That name is taken",

    # ---- 向导 / 选择器
    "请选择游戏版本": "Choose a game version",
    "正在拉取版本列表…": "Fetching version list…",
    "游戏版本 id": "Game version id",
    "输入可过滤": "type to filter",
    "输入可过滤，回车选定": "type to filter, Enter to pick",
    "筛选 {q}": "filter: {q}",
    "没有匹配的版本，⏎ 就用「{q}」": 'No match — Enter uses "{q}"',
    "↑↓ 选择  ⏎ 确定  Esc 取消": "↑↓ select  ⏎ ok  Esc cancel",
    "加载器": "Loader",
    "这里显示选中实例的配置": "details of the selected instance",
    "wmcl 的终端界面要在真实终端里跑（当前不是 tty）":
        "wmcl's TUI needs a real terminal (stdout is not a tty)",
    "非交互场景用子命令：wmcl list / wmcl launch <实例> / wmcl instance list":
        "non-interactive: wmcl list / wmcl launch <instance> / wmcl instance list",
    "至少 {w}×{h}，按 q 退出": "needs {w}×{h}, press q to quit",
    "↑↓ 选择  ⏎ 启动  l 目录  m 模组  N 新建  C 复制  D 删除  r 改名  e 全局  E 配置  a 账号  L 登录  q 退出":
        "↑↓ select ⏎ launch l dir m mods N new C copy D delete r rename "
        "e global E config a acct L login q quit",
    "↑↓ 选择  ⏎ 启动  N 新建  C 复制  D 删除  r 改名  q 退出":
        "↑↓ select  ⏎ launch  N new  C copy  D delete  r rename  q quit",
    " ↑↓/jk 滚动  PgUp/PgDn 翻页  q 返回": " ↑↓/jk scroll  PgUp/PgDn page  q back",
}
