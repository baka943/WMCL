# SPDX-License-Identifier: GPL-3.0-or-later

"""微软正版登录（OAuth 2.0 设备码流程）→ Xbox Live → Minecraft Services。

设备码流程不需要本地回调端口、不需要打开浏览器，纯终端/原生 Wayland 下最省事。

client_id 只有一个来源：**你自己注册、且已经通过 Minecraft AppID 审核的 Azure 应用**。
没有内置 id，也不读取任何第三方启动器的 id。给一个是通过 --client-id，一个是用
WMCL_CLIENT_ID 环境变量（方便 shell 里 export，避免把 id 写进仓库和发布包）。

未审批的 client_id 会在最后一步被挡：api.minecraftservices.com/authentication/login_with_xbox
返回 403 "Invalid app registration"。

令牌策略（v1.3）：
    Minecraft access_token 缓存 24h，留 300s 余量；命中就直接用，不碰微软接口。
    过期才用 refresh_token 换新 MS 令牌，再走 XBL → XSTS → login_with_xbox。
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .config import Paths

AUTH = "https://login.microsoftonline.com/consumers/oauth2/v2.0"
SCOPE = "XboxLive.signin offline_access"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"

# 自建 Azure 应用只解决 OAuth → XBL → XSTS 这三步。最后一步
# api.minecraftservices.com/authentication/login_with_xbox 还要求 client_id 在
# Minecraft 的 AppID 白名单里，否则 403 "Invalid app registration"——哪怕前三步全过。
# 申请入口在 APPID_SUBMIT，通过后再用。
CLIENT_ID_ENV = "WMCL_CLIENT_ID"
APPID_SUBMIT = "https://aka.ms/mce-reviewappid"
APPID_HELP = "https://aka.ms/AppRegInfo"

# MC 令牌过期前多久就提前刷新（秒），避免启动瞬间过期。
CACHE_MARGIN = 300

UA = "wmcl-launcher/1.19"


class AuthError(RuntimeError):
    pass


class MissingClientId(AuthError):
    """没有可用的 client_id：不是错误配置，是还没申请 AppID。"""


def resolve_client_id(explicit: str | None = None) -> tuple[str, str]:
    """返回 (client_id, 来源)。来源只有 "arg" 与 "env"。

    没有内置 id，也不借别的启动器的 id：那属于绕过应用身份，会被审核直接判掉。
    """
    cid = (explicit or "").strip()
    if cid:
        return cid, "arg"
    env = (os.environ.get(CLIENT_ID_ENV) or "").strip()
    if env:
        return env, "env"
    raise MissingClientId(
        "没有 client_id：本启动器不自带任何第三方应用 id。\n"
        f"  1) 注册 Azure 应用（公共客户端 + 个人微软账户，允许 public client flows）\n"
        f"  2) 到 {APPID_SUBMIT} 提交 AppID 审核\n"
        f"  3) 通过后 export {CLIENT_ID_ENV}=<你的 client_id>，或 --client-id 传进来\n"
        f"  参考：{APPID_HELP}"
    )


# ------------------------------------------------------------------ HTTP

def _request(url: str, data: bytes, content_type: str) -> dict:
    req = urllib.request.Request(url, data=data, headers={
        "Content-Type": content_type,
        "Accept": "application/json",
        "User-Agent": UA,
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            payload = json.loads(body)
        except Exception:
            payload = {"error": body}
        msg = (payload.get("error_description") or payload.get("errorMessage")
               or payload.get("error") or str(exc))
        path = payload.get("path")
        err = AuthError(f"{msg}（{path}）" if path else msg)
        err.payload = payload
        err.status = exc.code
        raise err from None


def _post_json(url: str, payload: dict) -> dict:
    return _request(url, json.dumps(payload).encode(), "application/json")


def _post_form(url: str, fields: dict) -> dict:
    return _request(url, urllib.parse.urlencode(fields).encode(),
                    "application/x-www-form-urlencoded")


# ------------------------------------------------------------------ 设备码

def request_device_code(client_id: str) -> dict:
    return _post_form(f"{AUTH}/devicecode", {"client_id": client_id, "scope": SCOPE})


def poll_device_token(client_id: str, device_code: str, interval: int,
                      expires_in: int, out=print) -> dict:
    """阻塞轮询，直到用户完成授权或超时。"""
    deadline = time.time() + expires_in
    wait = max(1, interval)
    while time.time() < deadline:
        time.sleep(wait)
        try:
            return _post_form(f"{AUTH}/token", {
                "grant_type": DEVICE_GRANT,
                "client_id": client_id,
                "device_code": device_code,
            })
        except AuthError as exc:
            code = (getattr(exc, "payload", {}) or {}).get("error", "")
            if code == "authorization_pending":
                continue
            if code == "slow_down":
                wait += 5
                continue
            if code in ("expired_token", "authorization_declined", "bad_verification_code"):
                raise AuthError("授权已过期或被拒绝，请重新登录") from None
            raise
    raise AuthError("等待授权超时，请重新登录")


def refresh_tokens(client_id: str, refresh_token: str) -> dict:
    return _post_form(f"{AUTH}/token", {
        "grant_type": "refresh_token",
        "client_id": client_id,
        "refresh_token": refresh_token,
        "scope": SCOPE,
    })


# ------------------------------------------------------------------ Xbox / MC

def _ms_to_xbl(ms_token: str) -> tuple[str, str]:
    data = _post_json("https://user.auth.xboxlive.com/user/authenticate", {
        "Properties": {
            "AuthMethod": "RPS",
            "SiteName": "user.auth.xboxlive.com",
            "RpsTicket": f"d={ms_token}",
        },
        "RelyingParty": "http://auth.xboxlive.com",
        "TokenType": "JWT",
    })
    return data["Token"], data["DisplayClaims"]["xui"][0]["uhs"]


_XSTS_HINTS = {
    "2148916233": "该微软账号还没有 Xbox 档案，先去 xbox.com 登录一次创建",
    "2148916235": "所在地区不受 Xbox Live 支持（部分网络环境也会触发，换个网络试试）",
    "2148916236": "该账号需要成人验证",
    "2148916237": "该账号需要成人验证",
    "2148916238": "未成年账号需要由家庭组中的成年人先授权",
}


def _xbl_to_xsts(xbl_token: str) -> tuple[str, str]:
    try:
        data = _post_json("https://xsts.auth.xboxlive.com/xsts/authorize", {
            "Properties": {"SandboxId": "RETAIL", "UserTokens": [xbl_token]},
            "RelyingParty": "rp://api.minecraftservices.com/",
            "TokenType": "JWT",
        })
    except AuthError as exc:
        payload = getattr(exc, "payload", {}) or {}
        xerr = str(payload.get("XErr", ""))
        if xerr in _XSTS_HINTS:
            raise AuthError(_XSTS_HINTS[xerr]) from None
        raise
    claim = (data.get("DisplayClaims") or {}).get("xui") or [{}]
    return data["Token"], claim[0].get("uhs", "")


def _xsts_to_mc(uhs: str, xsts_token: str) -> tuple[str, int]:
    try:
        data = _post_json(
            "https://api.minecraftservices.com/authentication/login_with_xbox",
            {"identityToken": f"XBL3.0 x={uhs};{xsts_token}"})
    except AuthError as exc:
        payload = getattr(exc, "payload", {}) or {}
        msg = str(payload.get("errorMessage") or payload.get("error") or "")
        if getattr(exc, "status", None) == 403 and (
                "app registration" in msg.lower() or not msg):
            raise AuthError(
                "Minecraft 拒绝了登录（403）。这多半不是账号问题，而是 client_id 没进 "
                "Minecraft 的 AppID 白名单：自建 Azure 应用即使 OAuth / Xbox Live / XSTS "
                "全部成功，login_with_xbox 仍会被拒。\n"
                f"  → 去掉 --client-id（用内置 id）再登一次；\n"
                f"  → 想长期用自己的应用，去 {APPID_HELP} 提交 AppID 申请，通过后才放行。"
            ) from None
        raise
    if "access_token" not in data:
        raise AuthError(f"换取 Minecraft 令牌失败：{data}")
    return data["access_token"], int(data.get("expires_in", 86400))


def _profile(mc_token: str) -> dict:
    req = urllib.request.Request(
        "https://api.minecraftservices.com/minecraft/profile",
        headers={"Authorization": f"Bearer {mc_token}", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise AuthError("Minecraft 令牌无效，请重新登录") from None
        if exc.code == 404:
            raise AuthError("这个账号没有购买 Minecraft Java 版") from None
        raise AuthError(f"获取档案失败：HTTP {exc.code}") from None


# ------------------------------------------------------------------ 账号库

def store_path() -> Path:
    return Paths.root / "accounts.json"


def load_store() -> dict:
    p = store_path()
    if not p.exists():
        return {"accounts": [], "active": ""}
    try:
        data = json.loads(p.read_text("utf-8"))
        data.setdefault("accounts", [])
        data.setdefault("active", "")
        return data
    except Exception:
        return {"accounts": [], "active": ""}


def save_store(data: dict) -> None:
    Paths.root.mkdir(parents=True, exist_ok=True)
    store_path().write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    try:
        store_path().chmod(0o600)  # 里面是 refresh token
    except OSError:
        pass


def upsert(account: dict, make_active: bool = True) -> None:
    data = load_store()
    rows = [a for a in data["accounts"] if a.get("uuid") != account.get("uuid")]
    rows.append(account)
    data["accounts"] = rows
    if make_active:
        data["active"] = account["uuid"]
    save_store(data)


def remove(uuid: str) -> None:
    data = load_store()
    data["accounts"] = [a for a in data["accounts"] if a.get("uuid") != uuid]
    if data.get("active") == uuid:
        data["active"] = data["accounts"][0]["uuid"] if data["accounts"] else ""
    save_store(data)


def set_active(uuid: str) -> None:
    data = load_store()
    if not any(a["uuid"] == uuid for a in data["accounts"]):
        raise AuthError("没有这个账号")
    data["active"] = uuid
    save_store(data)


def active_account() -> dict | None:
    data = load_store()
    for a in data["accounts"]:
        if a["uuid"] == data.get("active"):
            return a
    return data["accounts"][0] if data["accounts"] else None


def token_remaining(account: dict) -> int:
    """MC 令牌还剩多少秒（负数表示已过期）。"""
    return int(account.get("expires_at", 0) - time.time())


def token_state(account: dict) -> str:
    """给 `wmcl accounts` 用的一行状态：缓存剩余时间。"""
    rem = token_remaining(account)
    if rem <= 0:
        return "已过期，下次启动会用 refresh_token 续期"
    if rem > 3600:
        return f"缓存有效，剩 {rem // 3600}h{(rem % 3600) // 60}m"
    return f"缓存有效，剩 {max(rem, 0) // 60}m"


def ensure_fresh(account: dict, out=print) -> dict:
    """缓存优先：令牌够新就直接用；否则 refresh → XBL → XSTS → MC，并写回。

    刷新失败但本地令牌还没过期时，降级用缓存令牌（离线可玩的容错）。
    """
    token = account.get("access_token") or ""
    remaining = token_remaining(account)

    # 命中缓存：24h 内不再访问任何微软接口
    if token and remaining > CACHE_MARGIN:
        return account

    client_id = account.get("client_id") or (os.environ.get(CLIENT_ID_ENV) or "").strip()
    if not client_id:
        raise AuthError("账号记录里没有 client_id，无法续期，请重新 `wmcl login`")
    if not account.get("refresh_token"):
        if token and remaining > 0:
            out("  [warn] 没有 refresh_token，缓存令牌过期后需重新 wmcl login")
            return account
        raise AuthError("令牌已过期且没有 refresh_token，请重新登录")

    out("  刷新 Microsoft 令牌…")
    try:
        tok = refresh_tokens(client_id, account["refresh_token"])
        ms_token = tok["access_token"]
        xbl, uhs = _ms_to_xbl(ms_token)
        xsts, xsts_uhs = _xbl_to_xsts(xbl)
        mc_token, expires_in = _xsts_to_mc(xsts_uhs or uhs, xsts)
        profile = _profile(mc_token)
    except AuthError as exc:
        if token and remaining > 0:
            out(f"  [warn] 续期失败（{exc}），先用本地缓存令牌启动")
            return account
        raise

    account = dict(account)
    account.update({
        "access_token": mc_token,
        "refresh_token": tok.get("refresh_token", account["refresh_token"]),
        "name": profile.get("name", account.get("name")),
        "uuid": profile.get("id", account["uuid"]),
        "xuid": profile.get("xuid") or account.get("xuid", ""),
        "expires_at": int(time.time()) + expires_in,
        "client_id": client_id,
    })
    upsert(account, make_active=False)
    return account


# ------------------------------------------------------------------ 对外入口

def login(client_id: str, out=print) -> dict:
    if not client_id:
        raise MissingClientId("缺少 client_id，见 `wmcl login --help`")
    out(f"  使用 client_id {client_id[:8]}…（公共客户端，设备码流程）")
    dc = request_device_code(client_id)
    out("")
    out(f"  1) 浏览器打开：{dc.get('verification_uri')}")
    out(f"  2) 输入代码：  {dc.get('user_code')}")
    out("")
    out("  登录后会自动继续，别关终端…")
    tok = poll_device_token(client_id, dc["device_code"],
                           int(dc.get("interval", 5)), int(dc.get("expires_in", 900)), out)

    out("  验证 Xbox Live…")
    xbl, uhs = _ms_to_xbl(tok["access_token"])
    xsts, xsts_uhs = _xbl_to_xsts(xbl)
    out("  换取 Minecraft 令牌…")
    mc_token, expires_in = _xsts_to_mc(xsts_uhs or uhs, xsts)
    profile = _profile(mc_token)

    account = {
        "uuid": profile["id"],
        "name": profile["name"],
        "access_token": mc_token,
        "refresh_token": tok.get("refresh_token", ""),
        "xuid": (profile.get("xuid") or ""),
        "expires_at": int(time.time()) + expires_in,
        "client_id": client_id,
        "added_at": int(time.time()),
        "last_login_at": int(time.time()),
    }
    upsert(account)
    out(f"  登录成功：{account['name']}（{account['uuid']}）")
    out(f"  MC 令牌有效 {expires_in // 3600}h，期间启动不再访问微软接口")
    return account
