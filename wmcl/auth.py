# SPDX-License-Identifier: GPL-3.0-or-later

"""Microsoft sign-in (OAuth 2.0 device code flow) -> Xbox Live -> Minecraft Services.

The device code flow needs no local callback port and no browser window; it is
the least painful path in a plain terminal or on native Wayland.

client_id has three sources, highest priority first: --client-id, the
WMCL_CLIENT_ID environment variable, and the obfuscated built-in value in
wmcl/_cid.py (which must be your own Azure app, approved for the Minecraft
AppID whitelist; no third-party launcher ids are read). The built-in value is
obfuscated, not secret -- see that file for details.

An unapproved client_id is rejected at the last step:
api.minecraftservices.com/authentication/login_with_xbox returns 403
"Invalid app registration".

accounts.json stores only the tokens, never the client_id: a refresh token is
bound to the app that issued it, so writing the id down is misleading and
leaves a trace; renewal resolves it again from --client-id / env / built-in.

Token policy (v1.3):
    Minecraft access_token cached for 24h with a 300s margin; a hit is used
    as-is without touching Microsoft endpoints.
    Only when expired, use refresh_token for a new MS token, then
    XBL -> XSTS -> login_with_xbox.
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
    """No usable client_id: not a misconfiguration, just the AppID not applied for yet."""


def resolve_client_id(explicit: str | None = None) -> tuple[str, str]:
    """Return (client_id, source). Source is only "arg" or "env".

    No built-in id, and no borrowing another launcher's id: that is app-identity
    bypass and would be rejected outright in review.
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
        "No usable client_id: the built-in value is empty (contrib/embed_client_id.py),"
        "and neither a flag nor the environment provided one.\n"
        f"  1) register an Azure app (public client + personal Microsoft account, allow public client flows)\n"
        f"  2) submit an AppID request at {APPID_SUBMIT}\n"
        f"  3) once approved, export {CLIENT_ID_ENV}=<your client_id>, or pass --client-id\n"
        f"  reference: {APPID_HELP}"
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
    """Only accept Microsoft's own https hosts: the device code response comes off the network and must never run as a command."""
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return False
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()     # hostname 已经去掉端口和 userinfo
    return any(host == h or host.endswith("." + h) for h in _OPEN_HOSTS)


def open_browser(url: str) -> bool:
    """Open the system default browser; returns False on failure instead of raising (sign-in must continue)."""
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
    """Put the device code on the clipboard so nobody retypes eight characters; False when no tool is available."""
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
    """Block and poll until the user finishes authorizing or the code expires."""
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
                out(f"  rate limited (429), retrying in {delay}s...")
                continue
            if code in ("expired_token", "authorization_declined", "bad_verification_code"):
                raise AuthError("Authorization expired or was denied; sign in again") from None
            raise
    raise AuthError("Timed out waiting for authorization; sign in again")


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
    "2148916233": "This Microsoft account has no Xbox profile yet; sign in once at xbox.com to create one",
    "2148916235": "Your region is not supported by Xbox Live (some networks trigger it too; try another network)",
    "2148916236": "This account requires adult verification",
    "2148916237": "This account requires adult verification",
    "2148916238": "A minor account needs consent from an adult in the family group first",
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
                "Minecraft sign-in is rate limited (429). This is not a client_id quota but too many "
                "requests from this exit IP; wait 1-2 minutes, do not retry in a row.") from None
        if getattr(exc, "status", None) == 403 and (
                "app registration" in msg.lower() or not msg):
            raise AuthError(
                "Minecraft rejected sign-in (403). This is usually not the account but the client_id "
                "missing from Minecraft's AppID whitelist: a self-registered Azure app can pass "
                "OAuth / Xbox Live / XSTS and still be refused by login_with_xbox.\n"
                f"  -> switch to an approved id (built-in, or --client-id / {CLIENT_ID_ENV});\n"
                f"  -> to keep your own app long-term, apply for AppID at {APPID_HELP} and wait."
            ) from None
        raise
    if "access_token" not in data:
        raise AuthError(f"Failed to exchange for a Minecraft token: {data}")
    return data["access_token"], int(data.get("expires_in", 86400))


def ErrForProfile(code: int) -> AuthError:
    """HTTP error from the profile endpoint, carrying status so callers can tell "invalid token" from "network trouble"."""
    if code == 401:
        err = AuthError("Minecraft token invalid; sign in again")
    elif code == 404:
        err = AuthError("This account does not own Minecraft Java Edition")
    else:
        err = AuthError(f"Profile request failed: HTTP {code}")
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
    """Machine identity: after a machine change signatures break; copying accounts.json out is useless."""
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
    """Sign uuid, token fingerprint and verification time together: change any one and the signature fails."""
    msg = "|".join([(account.get("uuid") or "").lower(),
                    (account.get("access_token") or "")[:32],
                    str(int(account.get("verified_at") or 0))])
    return hmac.new(_sign_key(), msg.encode("utf-8"), "sha256").hexdigest()


def verified_at(account: dict) -> int:
    """Return the last verification time when the signature holds, else 0 (never verified / tampered / other machine)."""
    sig = account.get("verify_sig") or ""
    at = int(account.get("verified_at") or 0)
    if not sig or at <= 0:
        return 0
    return at if hmac.compare_digest(_sign(account), sig) else 0


def verification(account: dict, window: int = VERIFY_WINDOW) -> str:
    """"verified" (inside window) / "stale" (verified but expired) / "none" (never verified or tampered)."""
    at = verified_at(account)
    if not at:
        return "none"
    return "verified" if time.time() - at <= max(0, int(window)) else "stale"


def verify_account(account: dict, *, force: bool = False, out=print) -> tuple[dict, str]:
    """Ask /minecraft/profile once to confirm token and uuid belong together; on success write the signature cache.

    Returns (account, state), state in {"verified", "fresh", "offline"}.
    401/403 rejects outright (forged or revoked token), a uuid mismatch rejects too.
    Pure network failure does not veto: if the local token is still valid, launch with the
    cache and mark "offline" (UI shows unverified).
    """
    if not force and verification(account) == "verified":
        return account, "verified"

    token = (account.get("access_token") or "").strip()
    if not token:
        raise AuthError("Account has no token; run `wmcl login` again")

    try:
        prof = _profile(token)
    except AuthError as exc:
        if getattr(exc, "status", 0) in (401, 403):
            raise AuthError(
                "Token rejected by the server: the token in accounts.json is invalid or revoked; "
                "hand-editing the file will never pass. Run `wmcl login` again.") from None
        if token_remaining(account) > 0:
            return account, "offline"
        raise
    except OSError:                      # 断网 / DNS / 超时
        if token_remaining(account) > 0:
            return account, "offline"
        raise AuthError("Network unavailable and the token already expired; cannot verify or renew") from None

    got = (prof.get("id") or "").replace("-", "").lower()
    want = (account.get("uuid") or "").replace("-", "").lower()
    if got != want:
        raise AuthError(
            "uuid does not match the token: this token belongs to another account, or accounts.json was edited.\n"
            "  -> run `wmcl login` again")

    account = dict(account)
    account["verified_at"] = int(time.time())
    account["verify_sig"] = _sign(account)      # 必须先落 verified_at 再签
    upsert(account, make_active=False)
    out("  account verified by the server")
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
        raise AuthError("No such account")
    data["active"] = uuid
    save_store(data)


def active_account() -> dict | None:
    data = load_store()
    for a in data["accounts"]:
        if a["uuid"] == data.get("active"):
            return a
    return data["accounts"][0] if data["accounts"] else None


def token_remaining(account: dict) -> int:
    """Seconds left on the MC token (negative means expired)."""
    return int(account.get("expires_at", 0) - time.time())


def can_renew(account: dict | None) -> bool:
    """True when ensure_fresh() can renew this account without a new sign-in.

    Renewal needs a refresh_token *and* a client_id. Without either, the token cannot be
    renewed once it expires, so callers should send the user to `wmcl login` instead of
    launching and then failing inside the log view.
    """
    if not account or not account.get("refresh_token"):
        return False
    try:
        resolve_client_id()
    except MissingClientId:
        return False
    return True


def token_state(account: dict) -> str:
    """One-line state for `wmcl accounts` / the UI: verified or not, plus cache time left."""
    st = verification(account)
    tag = {"verified": "verified", "stale": "stale", "none": "unchecked"}[st]
    rem = token_remaining(account)
    if rem <= 0:
        return f"{tag} · expired; the next launch renews with refresh_token"
    if rem > 3600:
        return f"{tag} · cache valid, {rem // 3600}h{(rem % 3600) // 60}m left"
    return f"{tag} · cache valid, {max(rem, 0) // 60}m left"


def ensure_fresh(account: dict, out=print) -> dict:
    """Cache first: reuse the token when fresh; otherwise refresh -> XBL -> XSTS -> MC and write back.

    When renewal fails but the local token is still valid, fall back to the cached token
    (offline tolerance).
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
            out("  [warn] no usable client_id; launching with the cached token")
            return account
        raise AuthError("No usable client_id; the token cannot be renewed once it expires -- run `wmcl login` again") from None
    if not account.get("refresh_token"):
        if token and remaining > 0:
            out("  [warn] no refresh_token; the cached token cannot be renewed after it expires")
            return account
        raise AuthError("Token expired and there is no refresh_token; sign in again with `wmcl login`")

    out("  refreshing Microsoft token...")
    try:
        tok = refresh_tokens(client_id, account["refresh_token"])
        ms_token = tok["access_token"]
        xbl, uhs = _ms_to_xbl(ms_token)
        xsts, xsts_uhs = _xbl_to_xsts(xbl)
        mc_token, expires_in = _xsts_to_mc(xsts_uhs or uhs, xsts)
        profile = _profile(mc_token)
    except AuthError as exc:
        if token and remaining > 0:
            out(f"  [warn] renewal failed ({exc}); launching with the cached token")
            return account
        if ((getattr(exc, "payload", {}) or {}).get("error") == "invalid_grant"):
            raise AuthError(
                "This token was not issued for the current client_id (a refresh_token only works with the app that issued it).\n"
                f"  -> put the id used back then into {CLIENT_ID_ENV} or the built-in slot and retry;\n"
                "  -> or simply run `wmcl login` again with the current id."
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

def complete_signin(client_id: str, dc: dict, out=print) -> dict:
    """Exchange an already-issued device-code response for a stored account.

    Shared by the CLI `login` command and the TUI inline flow: the caller owns the
    device-code request (and opening the browser), this side only polls and trades
    tokens. Reusing one dc keeps the code shown in the UI and the polled session in
    agreement — a second request would mint a code the user never authorized.
    """
    tok = poll_device_token(client_id, dc["device_code"],
                           int(dc.get("interval", 5)), int(dc.get("expires_in", 900)), out)

    out("  verifying Xbox Live...")
    xbl, uhs = _ms_to_xbl(tok["access_token"])
    xsts, xsts_uhs = _xbl_to_xsts(xbl)
    out("  exchanging for a Minecraft token...")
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
    out(f"  signed in: {account['name']} ({account['uuid']})")
    out(f"  MC token valid for {expires_in // 3600}h; launches won't touch Microsoft endpoints until then")
    return account


def login(client_id: str, out=print) -> dict:
    if not client_id:
        raise MissingClientId("Missing client_id; see `wmcl login --help`")
    out(f"  using client_id {client_id[:8]}... (public client, device code flow)")
    dc = request_device_code(client_id)
    uri = dc.get("verification_uri_complete") or dc.get("verification_uri") or ""
    code = dc.get("user_code") or ""
    opened = open_browser(uri)
    copied = copy_to_clipboard(code)
    out("")
    if opened:
        out("  opened the authorization page in your default browser.")
    else:
        out(f"  1) open in a browser: {uri}")
    if copied:
        out(f"  2) code copied to the clipboard, paste it in: {code}")
    else:
        out(f"  2) enter the code: {code}")
    out("")
    out("  sign-in continues automatically once authorized; keep this terminal open...")
    return complete_signin(client_id, dc, out)
