#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""查一个 client_id 在 Minecraft 那边的状态。

Mojang 没有提供查询接口，唯一权威的判据就是「拿这个 client_id 真走一遍」：
OAuth 设备码/刷新 → Xbox Live → XSTS → api.minecraftservices.com/authentication/login_with_xbox。
最后一步的响应就是答案——白名单里有它就 200，没有就 403 "Invalid app registration"。

用法:
    # 1) 只验证 Azure 应用本身还在不在（只发设备码，不轮询、不产生令牌）
    python3 contrib/check_appid.py <client_id> --device

    # 2) 走完整链路（用本地 accounts.json 里当前账号的 refresh_token，无需交互）
    python3 contrib/check_appid.py <client_id>

    # 3) 同上，并把刷新后的 refresh_token 写回 accounts.json
    python3 contrib/check_appid.py <client_id> --save

注意：第 2 种会消耗一次 refresh_token。微软每次刷新都会签发新的，
旧的那个不保证继续可用；不想让本地账号掉线就加 --save，或者先备份 accounts.json。
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

LOGIN = "https://login.microsoftonline.com/consumers/oauth2/v2.0"
DEVICE_CODE = LOGIN + "/devicecode"
TOKEN = LOGIN + "/token"
USER_AUTH = "https://user.auth.xboxlive.com/user/authenticate"
XSTS = "https://xsts.auth.xboxlive.com/xsts/authorize"
MC_LOGIN = "https://api.minecraftservices.com/authentication/login_with_xbox"
PROFILE = "https://api.minecraftservices.com/minecraft/profile"
SCOPE = "XboxLive.signin offline_access"
UA = "wmcl-appid-check/1.0"


def store_path() -> Path:
    root = Path(os.environ.get("WMCL_HOME") or Path.home() / ".local/share/wmcl")
    return root / "accounts.json"


def show(label: str, status: int, body) -> None:
    print(f"\n{label}  →  HTTP {status}")
    if isinstance(body, (dict, list)):
        text = json.dumps(body, ensure_ascii=False, indent=2)
    else:
        text = str(body)
    for line in text.splitlines()[:12]:
        print("   " + line)


def post_json(url: str, payload: dict) -> tuple[int, object]:
    data = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, headers={
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": UA,
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except Exception:
            return exc.code, raw


def post_form(url: str, fields: dict) -> tuple[int, object]:
    data = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(url, data=data, headers={
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
        "User-Agent": UA,
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except Exception:
            return exc.code, raw


def azure_verdict(status: int, body) -> str:
    if status == 200:
        return "Azure 应用存在，client_id 可用（OAuth 这一层没问题）"
    blob = json.dumps(body, ensure_ascii=False) if isinstance(body, dict) else str(body)
    for code, why in (
        ("AADSTS700016", "Azure 里没有这个应用：被删了，或者 id 打错了"),
        ("AADSTS700038", "不是有效的应用标识：应用被删了，或者 id 打错/少位"),
        ("AADSTS7000215", "应用要求 client_secret：公共客户端不该这样，检查认证配置"),
        ("AADSTS7000218", "没开 public client flows：Entra → 认证 → 允许公共客户端流 = 是"),
        ("AADSTS70000", "client_id 无效或应用已禁用"),
    ):
        if code in blob:
            return why
    return "OAuth 层报错，看上面的原文"


def mc_verdict(status: int, body) -> str:
    if status == 200:
        return "在白名单里：这个 client_id 现在能正常换 Minecraft 令牌"
    blob = json.dumps(body, ensure_ascii=False) if isinstance(body, dict) else str(body)
    low = blob.lower()
    if "invalid app registration" in low:
        return ("不在白名单（403 Invalid app registration）。"
                "注意：Mojang 对「没批」和「被 enforcement 标记」返回的是同一句，"
                "客户端这边区分不出来")
    if "block" in low or "suspend" in low or "disabled" in low:
        return "响应里出现 block/disabled 字样：这个应用被处罚了，别再用，新建一个"
    if status == 401:
        return "401：令牌链有问题（XSTS 过期？）或者应用被单独拒绝"
    return "未识别的响应，看上面的原文"


def step(label: str, status: int, body) -> None:
    show(label, status, body)


def main() -> int:
    argv = [a for a in sys.argv[1:]]
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    cid = argv[0].strip()
    device_only = "--device" in argv
    save = "--save" in argv

    print(f"client_id = {cid}")

    # ---- 第 0 步：Azure 应用是否存活（只发码，不轮询）
    status, body = post_form(DEVICE_CODE, {"client_id": cid, "scope": SCOPE})
    step("0) 请求设备码（验证 Azure 应用）", status, body)
    print("   判读：" + azure_verdict(status, body))
    if status != 200:
        print("\n结论：这个 client_id 在 Azure 这一层就已经不可用了，先把它修好再说白名单。")
        return 1
    if device_only:
        print("\n（--device 只到这一步。要看 Mojang 白名单，去掉 --device 走完整链路。）")
        return 0

    # ---- 第 1 步：用本地 refresh_token 换 MS 令牌
    p = store_path()
    if not p.is_file():
        print(f"\n找不到 {p}，没法自动测。先 `wmcl login` 一次，或者用 --device 只查 Azure 侧。")
        return 2
    data = json.loads(p.read_text("utf-8"))
    accounts = data.get("accounts") or []
    if not accounts:
        print(f"\n{p} 里没有账号，先 `wmcl login`。")
        return 2
    acc = next((a for a in accounts if a.get("uuid") == data.get("active")), accounts[0])
    rt = acc.get("refresh_token") or ""
    if not rt:
        print(f"\n账号 {acc.get('name')} 没有 refresh_token，得先 `wmcl login`。")
        return 2
    print(f"\n用账号 {acc.get('name')}（{acc.get('uuid')}）的 refresh_token 走链路")

    status, body = post_form(TOKEN, {
        "grant_type": "refresh_token",
        "client_id": cid,
        "refresh_token": rt,
        "scope": SCOPE,
    })
    step("1) 刷新 Microsoft 令牌", status, body)
    if status != 200:
        print("   判读：" + azure_verdict(status, body))
        print("\n结论：Azure 应用或 refresh_token 有问题，链路走不下去。")
        return 1
    ms_token = body["access_token"]
    new_rt = body.get("refresh_token")

    status, body = post_json(USER_AUTH, {
        "Properties": {
            "AuthMethod": "RPS",
            "SiteName": "user.auth.xboxlive.com",
            "RpsTicket": "d=" + ms_token,
        },
        "RelyingParty": "http://auth.xboxlive.com",
        "TokenType": "JWT",
    })
    step("2) Xbox Live 认证", status, body)
    if status != 200:
        print("\n结论：Xbox Live 这一步就失败了，和 client_id 白名单无关。")
        return 1
    xbl = body["Token"]
    uhs = body["DisplayClaims"]["xui"][0]["uhs"]

    status, body = post_json(XSTS, {
        "Properties": {"SandboxId": "RETAIL", "UserTokens": [xbl]},
        "RelyingParty": "rp://api.minecraftservices.com/",
        "TokenType": "JWT",
    })
    step("3) XSTS 授权", status, body)
    if status != 200:
        xerr = ""
        if isinstance(body, dict):
            xerr = str(body.get("XErr") or "")
        hint = {
            "2148916233": "这个微软账号没有 Minecraft Java 版",
            "2148916238": "账号所在国家/地区不支持 Xbox Live",
            "2148916235": "账号被 Xbox 封禁",
        }.get(xerr, "XSTS 拒绝，看上面的 XErr")
        print("   判读：" + hint)
        print("\n结论：卡在 XSTS，还没到 client_id 判定那一步。")
        return 1
    xsts = body["Token"]
    xuhs = body["DisplayClaims"]["xui"][0]["uhs"]

    status, body = post_json(MC_LOGIN, {"identityToken": f"XBL3.0 x={xuhs or uhs};{xsts}"})
    step("4) login_with_xbox（Mojang 判定 client_id）", status, body)
    print("   判读：" + mc_verdict(status, body))

    if save and new_rt:
        acc = dict(acc)
        acc["refresh_token"] = new_rt
        acc["client_id"] = cid
        rows = [a for a in accounts if a.get("uuid") != acc.get("uuid")] + [acc]
        data["accounts"] = rows
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
        print(f"\n已把新的 refresh_token 写回 {p}")

    print("\n—— 结论 ——")
    if status == 200:
        print("这个 client_id 现在可用。要么它在白名单里，要么之前的拒绝是针对别的应用 id。")
        print("如果想确认账号信息，可以顺手 GET /minecraft/profile 试试；")
        print("但注意：能换令牌≠能提审通过，审核看的是应用行为，不只是能不能调用。")
    else:
        print("这个 client_id 换不到 Minecraft 令牌，白名单这一层没过。")
        print("Mojang 不区分「没批」和「被封」，客户端只看得到同一句 Invalid app registration。")
        print("既然已经收到拒绝信，最省事的是新建一个 Azure 应用（免费、几分钟），")
        print("用新 id 提审，别在旧 id 上反复提交。")
    return 0 if status == 200 else 1


if __name__ == "__main__":
    sys.exit(main())
