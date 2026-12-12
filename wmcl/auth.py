# SPDX-License-Identifier: GPL-3.0-or-later

"""微软正版登录（OAuth 2.0 设备码流程）→ Xbox Live → Minecraft Services。

设备码流程不需要本地回调端口、不需要打开浏览器，纯终端/原生 Wayland 下最省事。

client_id 有三个来源，优先级从高到低：--client-id、WMCL_CLIENT_ID 环境变量、
wmcl/_cid.py 里混淆内置的值（必须是你自己注册、已通过 Minecraft AppID 审核的
Azure 应用；不读取任何第三方启动器的 id）。内置值只做混淆，不是秘密保管——
详见该文件的说明。

未审批的 client_id 会在最后一步被挡：api.minecraftservices.com/authentication/login_with_xbox
返回 403 "Invalid app registration"。

账号文件（accounts.json）只存令牌本身，不存 client_id：刷新令牌天然与签发它的应用
绑定，把 id 写下来既误导又留痕；续期时按 --client-id / 环境变量 / 内置值重新解析。

令牌策略（v1.3）：
    Minecraft access_token 缓存 24h，留 300s 余量；命中就直接用，不碰微软接口。
    过期才用 refresh_token 换新 MS 令牌，再走 XBL → XSTS → login_with_xbox。
"""
from __future__ import annotations

import getpass
import hashlib
import hmac
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .config import Paths, load_settings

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
    try:
        from . import _cid
        builtin = _cid.builtin()
    except Exception:                      # 分片被改坏/文件缺失都当没有
        builtin = ""
    if builtin:
        return builtin, "builtin"
    raise MissingClientId(
        "没有可用的 client_id：内置值还没填（contrib/embed_client_id.py），"
        "也没给参数或环境变量。\n"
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
        err.retry_after = exc.headers.get("Retry-After") if exc.headers else None
        raise err from None


def _post_json(url: str, payload: dict) -> dict:
    return _request(url, json.dumps(payload).encode(), "application/json")


def _post_form(url: str, fields: dict) -> dict:
    return _request(url, urllib.parse.urlencode(fields).encode(),
                    "application/x-www-form-urlencoded")


# ------------------------------------------------------------------ 外部程序

_OPEN_HOSTS = ("microsoft.com", "microsoftonline.com", "live.com")


def _safe_open(url: str) -> bool:
    """只接受微软自家 https 地址：设备码响应是从网上拿的，不能直接当命令执行。"""
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return False
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()     # hostname 已经去掉端口和 userinfo
    return any(host == h or host.endswith("." + h) for h in _OPEN_HOSTS)


def open_browser(url: str) -> bool:
    """用系统默认浏览器打开；失败返回 False，不抛异常（登录还得继续）。"""
    if not _safe_open(url):
        return False
    if sys.platform == "darwin":
        cmd = ["open", url]
    elif os.name == "nt":
        try:
            os.startfile(url)          # noqa: S606 - Windows 上最省事的默认浏览器
            return True
        except OSError:
            return False
    else:
        opener = next((x for x in ("xdg-open", "gio", "sensible-browser")
                       if shutil.which(x)), None)
        if not opener:
            return False
        cmd = [opener, "open", url] if opener == "gio" else [opener, url]
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        return True
    except OSError:
        return False


def copy_to_clipboard(text: str) -> bool:
    """把设备码放进剪贴板，省得用户手抄 8 位码；没有可用工具就返回 False。"""
    if not text:
        return False
    if sys.platform == "darwin":
        cmd: list[str] = ["pbcopy"]
    elif os.name == "nt":
        cmd = ["clip"]
    else:
        for cand in (["wl-copy"], ["xclip", "-selection", "clipboard"],
                     ["xsel", "--clipboard", "--input"]):
            if shutil.which(cand[0]):
                cmd = cand
                break
        else:
            return False
    try:
        proc = subprocess.run(cmd, input=text.encode(), stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=5)
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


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
            if getattr(exc, "status", 0) == 429:       # 被限流：按 Retry-After 退避，别硬撞
                try:
                    delay = int(getattr(exc, "retry_after", None) or 30)
                except (TypeError, ValueError):        # HTTP-date 之类的格式，退回默认
                    delay = 30
                wait = max(wait, delay)
                out(f"  被限流（429），等 {delay} 秒再试…")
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
        if getattr(exc, "status", 0) == 429:
            raise AuthError(
                "Minecraft 登录接口被限流（429）。这不是 client_id 的配额，是出口 IP 请求太密；"
                "等 1~2 分钟再登，别连着重试。") from None
        if getattr(exc, "status", None) == 403 and (
                "app registration" in msg.lower() or not msg):
            raise AuthError(
                "Minecraft 拒绝了登录（403）。这多半不是账号问题，而是 client_id 没进 "
                "Minecraft 的 AppID 白名单：自建 Azure 应用即使 OAuth / Xbox Live / XSTS "
                "全部成功，login_with_xbox 仍会被拒。\n"
                f"  → 换成已通过审核的 id（内置值或 --client-id / {CLIENT_ID_ENV}）；\n"
                f"  → 想长期用自己的应用，去 {APPID_HELP} 提交 AppID 申请，通过后才放行。"
            ) from None
        raise
    if "access_token" not in data:
        raise AuthError(f"换取 Minecraft 令牌失败：{data}")
    return data["access_token"], int(data.get("expires_in", 86400))


def ErrForProfile(code: int) -> AuthError:
    """档案接口的 HTTP 错误，带 status 方便上层区分「令牌无效」和「网络问题」。"""
    if code == 401:
        err = AuthError("Minecraft 令牌无效，请重新登录")
    elif code == 404:
        err = AuthError("这个账号没有购买 Minecraft Java 版")
    else:
        err = AuthError(f"获取档案失败：HTTP {code}")
    err.status = code
    return err


def _profile(mc_token: str) -> dict:
    req = urllib.request.Request(
        "https://api.minecraftservices.com/minecraft/profile",
        headers={"Authorization": f"Bearer {mc_token}", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err = ErrForProfile(exc.code)
        raise err from None


# ---------------------------------------------------------------- 令牌验真
#
# 本地任何"校验"都只能提高门槛，不能当权威：MC 的 access_token 是不透明串，
# 只有 Mojang 的 sessionserver 知道它绑了哪个 uuid。所以这里做两件事——
#   1) 首次 / 超窗口时问一次 /minecraft/profile，顺手核对 uuid；
#   2) 把"已验证"这件事连同 uuid/token 一起 HMAC 签名存进 accounts.json。
# 手改 JSON 造不出签名（签名密钥由机器标识 + 内置盐现算，不落盘），
# 于是"手写一个假账号"在默认路径上就走不通了。

VERIFY_WINDOW = 12 * 3600          # 已验证结果的默认有效期；settings 里可改


def _machine_id() -> str:
    """机器标识：换机器后签名自动失效，拷走 accounts.json 也没用。"""
    for path in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        try:
            v = Path(path).read_text("utf-8").strip()
            if v:
                return v
        except OSError:
            pass
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"SOFTWARE\\Microsoft\\Cryptography") as key:
                return str(winreg.QueryValueEx(key, "MachineGuid")[0])
        except Exception:
            pass
    if sys.platform == "darwin":
        try:
            out = subprocess.run(["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"],
                                 capture_output=True, text=True, timeout=5)
            for line in out.stdout.splitlines():
                if "IOPlatformUUID" in line:
                    return line.split('"')[-2]
        except Exception:
            pass
    return f"{os.environ.get('COMPUTERNAME') or socket.gethostname()}:{getpass.getuser()}"


def _sign_key() -> bytes:
    from . import _cid
    return hashlib.sha256(_machine_id().encode("utf-8") + b"|" + _cid._MASK).digest()


def _sign(account: dict) -> str:
    """把 uuid、令牌指纹、验证时间一起签：任何一项被改，签名都对不上。"""
    msg = "|".join([(account.get("uuid") or "").lower(),
                    (account.get("access_token") or "")[:32],
                    str(int(account.get("verified_at") or 0))])
    return hmac.new(_sign_key(), msg.encode("utf-8"), "sha256").hexdigest()


def verified_at(account: dict) -> int:
    """签名有效时返回上次验证时间，否则 0（= 从没验过 / 被改过 / 换了机器）。"""
    sig = account.get("verify_sig") or ""
    at = int(account.get("verified_at") or 0)
    if not sig or at <= 0:
        return 0
    return at if hmac.compare_digest(_sign(account), sig) else 0


def verification(account: dict, window: int = VERIFY_WINDOW) -> str:
    """"verified"（窗口内）/ "stale"（验过但过期）/ "none"（没验过或被改过）。"""
    at = verified_at(account)
    if not at:
        return "none"
    return "verified" if time.time() - at <= max(0, int(window)) else "stale"


def verify_account(account: dict, *, force: bool = False, out=print) -> tuple[dict, str]:
    """问一次 /minecraft/profile，确认令牌与 uuid 是同一套；成功写回签名缓存。

    返回 (account, state)，state ∈ {"verified", "fresh", "offline"}。
    401/403 直接拒（令牌伪造或已吊销），uuid 对不上也拒。
    纯网络故障不否决：本地令牌还没过期就用缓存启动，状态记 "offline"（界面标未校验）。
    """
    if not force and verification(account) == "verified":
        return account, "verified"

    token = (account.get("access_token") or "").strip()
    if not token:
        raise AuthError("账号没有令牌，请重新 `wmcl login`")

    try:
        prof = _profile(token)
    except AuthError as exc:
        if getattr(exc, "status", 0) in (401, 403):
            raise AuthError(
                "令牌被服务端拒绝：accounts.json 里的令牌无效或已吊销，"
                "手改文件不会通过验证。请重新 `wmcl login`。") from None
        if token_remaining(account) > 0:
            return account, "offline"
        raise
    except OSError:                      # 断网 / DNS / 超时
        if token_remaining(account) > 0:
            return account, "offline"
        raise AuthError("网络不可用，令牌又已过期，无法校验也无法续期") from None

    got = (prof.get("id") or "").replace("-", "").lower()
    want = (account.get("uuid") or "").replace("-", "").lower()
    if got != want:
        raise AuthError(
            "uuid 与令牌不匹配：这个令牌不是这个账号的，或 accounts.json 被改过。\n"
            "  → 请重新 `wmcl login`")

    account = dict(account)
    account["verified_at"] = int(time.time())
    account["verify_sig"] = _sign(account)      # 必须先落 verified_at 再签
    upsert(account, make_active=False)
    out("  账号已通过服务端校验")
    return account, "fresh"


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
        for acc in data["accounts"]:          # 旧版本存过 client_id：读进来就丢，别再往回写
            if isinstance(acc, dict):
                acc.pop("client_id", None)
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
    """给 `wmcl accounts` / 界面用的一行状态：是否验过 + 缓存剩余时间。"""
    st = verification(account)
    tag = {"verified": "已验证", "stale": "需重验", "none": "未校验"}[st]
    rem = token_remaining(account)
    if rem <= 0:
        return f"{tag} · 已过期，下次启动会用 refresh_token 续期"
    if rem > 3600:
        return f"{tag} · 缓存有效，剩 {rem // 3600}h{(rem % 3600) // 60}m"
    return f"{tag} · 缓存有效，剩 {max(rem, 0) // 60}m"


def ensure_fresh(account: dict, out=print) -> dict:
    """缓存优先：令牌够新就直接用；否则 refresh → XBL → XSTS → MC，并写回。

    刷新失败但本地令牌还没过期时，降级用缓存令牌（离线可玩的容错）。
    """
    token = account.get("access_token") or ""
    remaining = token_remaining(account)

    # 先用 /minecraft/profile 确认这套 uuid+token 是服务端认的（窗口内不重复问）
    window = int(load_settings().get("verify_window", VERIFY_WINDOW))
    account, _state = verify_account(account, out=out)

    # 命中缓存：24h 内不再访问任何微软接口
    if token and remaining > CACHE_MARGIN:
        return account

    try:
        client_id, _source = resolve_client_id()   # env > 内置；账号里不再保存这个值
    except MissingClientId:
        if token and remaining > 0:
            out("  [warn] 没有可用的 client_id，先用本地缓存令牌启动")
            return account
        raise AuthError("没有可用的 client_id，令牌过期后无法续期，请重新 `wmcl login`") from None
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
        if ((getattr(exc, "payload", {}) or {}).get("error") == "invalid_grant"):
            raise AuthError(
                "这个令牌不是用当前 client_id 签发的（refresh_token 只认签发它的应用）。\n"
                f"  → 把当时用的 id 放进 {CLIENT_ID_ENV} 或内置位再试；\n"
                "  → 或者直接用当前 id 重跑 `wmcl login`。"
            ) from None
        raise

    account = dict(account)
    account.update({
        "access_token": mc_token,
        "refresh_token": tok.get("refresh_token", account["refresh_token"]),
        "name": profile.get("name", account.get("name")),
        "uuid": profile.get("id", account["uuid"]),
        "xuid": profile.get("xuid") or account.get("xuid", ""),
        "expires_at": int(time.time()) + expires_in,
        "verified_at": int(time.time()),         # 刚走完 profile，顺手重新签
    })
    account["verify_sig"] = _sign(account)
    upsert(account, make_active=False)
    return account


# ------------------------------------------------------------------ 对外入口

def login(client_id: str, out=print) -> dict:
    if not client_id:
        raise MissingClientId("缺少 client_id，见 `wmcl login --help`")
    out(f"  使用 client_id {client_id[:8]}…（公共客户端，设备码流程）")
    dc = request_device_code(client_id)
    uri = dc.get("verification_uri_complete") or dc.get("verification_uri") or ""
    code = dc.get("user_code") or ""
    opened = open_browser(uri)
    copied = copy_to_clipboard(code)
    out("")
    if opened:
        out("  已用默认浏览器打开授权页。")
    else:
        out(f"  1) 浏览器打开：{uri}")
    if copied:
        out(f"  2) 代码已复制到剪贴板，直接粘贴：{code}")
    else:
        out(f"  2) 输入代码：  {code}")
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
        "added_at": int(time.time()),
        "last_login_at": int(time.time()),
        "verified_at": int(time.time()),         # 登录本来就过了 profile
    }
    account["verify_sig"] = _sign(account)
    upsert(account)
    out(f"  登录成功：{account['name']}（{account['uuid']}）")
    out(f"  MC 令牌有效 {expires_in // 3600}h，期间启动不再访问微软接口")
    return account
