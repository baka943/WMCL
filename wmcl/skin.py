# SPDX-License-Identifier: GPL-3.0-or-later

"""玩家皮肤 → 像素头像。

只取正脸 8×8（含帽子/外层叠加），用半块字符 ▀ 渲染成 8 列 × 4 行：
一个字符格上半个像素用前景色、下半格用背景色，纵向分辨率翻倍。

取皮肤要走两条网络：
1. sessionserver.mojang.com/session/minecraft/profile/<uuid> → textures 属性（base64）
2. 里面的 SKIN url → 64×64 PNG

两者都落盘缓存在 <数据目录>/cache 下，第二次启动完全离线。
拿不到就退回按 uuid 哈希生成的纯色块，界面不会因为没网而卡住。
"""
from __future__ import annotations

import base64
import hashlib
import json
import struct
import urllib.request
import zlib

from .config import Paths

# 离线账号的头像：固定的黑/品红棋盘格，不联网、不随 uuid 变。
# （以前是拿一个固定 uuid 去 Mojang 拉皮肤，没网就卡在占位图上，没必要。）
CHECKER_DARK = (0, 0, 0)          # black
CHECKER_LIGHT = (248, 0, 248)     # magenta #f800f8

UA = "wmcl-launcher/1.19"
TIMEOUT = 5
PROFILE_URL = "https://sessionserver.mojang.com/session/minecraft/profile/{}"


def undashed(uuid: str) -> str:
    return (uuid or "").replace("-", "").strip().lower()


def _cache_dir():
    d = Paths.root / "cache"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return d


def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.read()


# ---------------------------------------------------------------- 皮肤地址
def skin_url(uuid: str) -> str | None:
    """查 textures，返回 SKIN 的直链；网络或解析失败返回 None。"""
    key = undashed(uuid)
    if not key or len(key) != 32:
        return None
    cache = _cache_dir() / f"textures-{key}.json"
    if cache.is_file():
        try:
            return json.loads(cache.read_text("utf-8")).get("skin")
        except (OSError, ValueError):
            pass
    try:
        raw = json.loads(_get(PROFILE_URL.format(key)).decode("utf-8"))
        found = {"skin": None, "cape": None}
        for prop in raw.get("properties", []):
            if prop.get("name") != "textures":
                continue
            data = json.loads(base64.b64decode(prop.get("value", "")).decode("utf-8"))
            tex = data.get("textures", {})
            found["skin"] = (tex.get("SKIN") or {}).get("url")
            found["cape"] = (tex.get("CAPE") or {}).get("url")
        with open(cache, "w", encoding="utf-8") as fh:
            json.dump(found, fh)
        return found["skin"]
    except Exception:
        return None


def skin_bytes(uuid: str) -> bytes | None:
    """皮肤 PNG 原始字节，带磁盘缓存。"""
    key = undashed(uuid)
    cache = _cache_dir() / f"skin-{key}.png"
    if cache.is_file() and cache.stat().st_size > 0:
        try:
            return cache.read_bytes()
        except OSError:
            pass
    url = skin_url(uuid)
    if not url:
        return None
    try:
        data = _get(url)
    except Exception:
        return None
    if not data.startswith(b"\x89PNG"):
        return None
    try:
        with open(cache, "wb") as fh:
            fh.write(data)
    except OSError:
        pass
    return data


# ---------------------------------------------------------------- PNG
def decode_png(data: bytes) -> tuple[int, int, list[list[tuple[int, int, int, int]]]]:
    """极简 8 位非隔行 PNG 解码 → (宽, 高, 每行 RGBA 列表)。"""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("不是 PNG")
    pos, idat = 8, bytearray()
    w = h = depth = ctype = interlace = 0
    palette = b""
    while pos + 8 <= len(data):
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        kind = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + length]
        if kind == b"IHDR":
            w, h, depth, ctype, _comp, _filt, interlace = struct.unpack(">IIBBBBB", body)
        elif kind == b"PLTE":
            palette = body
        elif kind == b"IDAT":
            idat += body
        elif kind == b"IEND":
            break
        pos += 12 + length

    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(ctype)
    if depth != 8 or interlace or not channels or not w or not h:
        raise ValueError("只支持 8 位非隔行 PNG")

    raw = zlib.decompress(bytes(idat))
    stride = w * channels
    prev = bytearray(stride)
    rows: list[list[tuple[int, int, int, int]]] = []
    p = 0
    for _y in range(h):
        ftype = raw[p]
        p += 1
        line = bytearray(raw[p:p + stride])
        p += stride
        if ftype == 1:
            for i in range(channels, stride):
                line[i] = (line[i] + line[i - channels]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = line[i - channels] if i >= channels else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                a = line[i - channels] if i >= channels else 0
                b = prev[i]
                c = prev[i - channels] if i >= channels else 0
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                pred = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pred) & 0xFF
        elif ftype != 0:
            raise ValueError(f"未知滤波类型 {ftype}")

        row: list[tuple[int, int, int, int]] = []
        for x in range(w):
            px = line[x * channels:(x + 1) * channels]
            if ctype == 6:
                row.append((px[0], px[1], px[2], px[3]))
            elif ctype == 2:
                row.append((px[0], px[1], px[2], 255))
            elif ctype == 3:
                i = px[0] * 3
                row.append((palette[i], palette[i + 1], palette[i + 2], 255))
            elif ctype == 0:
                row.append((px[0], px[0], px[0], 255))
            else:
                row.append((px[0], px[0], px[0], px[1]))
        rows.append(row)
        prev = line
    return w, h, rows


def head_pixels(uuid: str) -> list[list[tuple[int, int, int]]] | None:
    """正脸 8×8 的 RGB 网格，外层（帽子）alpha>0 时覆盖。"""
    data = skin_bytes(uuid)
    if not data:
        return None
    try:
        w, h, rows = decode_png(data)
    except (ValueError, zlib.error, struct.error, IndexError):
        return None
    if h < 32:
        return None
    face: list[list[tuple[int, int, int]]] = []
    for dy in range(8):
        line = []
        for dx in range(8):
            base = rows[8 + dy][8 + dx]
            if w >= 64:                       # 64×64：帽子层同高、x 偏移 32
                hat = rows[8 + dy][40 + dx]
                if hat[3] > 0:
                    base = hat
            line.append((base[0], base[1], base[2]))
        face.append(line)
    return face


# ---------------------------------------------------------------- 渲染
def avatar_cells(pixels: list[list[tuple[int, int, int]]] | None,
                 uuid: str = "") -> list[list[tuple[tuple[int, int, int], tuple[int, int, int]]]]:
    """8×8 像素 → 8 列 × 4 行的 (上半像素, 下半像素)。"""
    if not pixels:
        pixels = _fallback(uuid)
    cells = []
    for row in range(4):
        line = []
        for col in range(8):
            top = pixels[row * 2][col]
            bottom = pixels[row * 2 + 1][col]
            line.append((top, bottom))
        cells.append(line)
    return cells


def checker_pixels() -> list[list[tuple[int, int, int]]]:
    """紫黑棋盘：左上/右下深紫，右上/左下浅粉，8×8 像素。"""
    grid = []
    for yy in range(8):
        grid.append([CHECKER_DARK if ((xx // 4) + (yy // 4)) % 2 == 0 else CHECKER_LIGHT
                     for xx in range(8)])
    return grid


def offline_cells() -> list:
    """离线账号固定头像（8 列 × 4 行）。"""
    return avatar_cells(checker_pixels())


def _fallback(uuid: str) -> list[list[tuple[int, int, int]]]:
    """没网/没皮肤时的占位：按 uuid 出个稳定配色的小人。"""
    seed = hashlib.sha256(undashed(uuid or "offline").encode()).digest()
    hair = (60 + seed[0] % 60, 40 + seed[1] % 50, 40 + seed[2] % 50)
    skin = (232, 200, 170)
    eye = (40, 40, 48)
    grid = [[skin] * 8 for _ in range(8)]
    for x in range(8):
        grid[0][x] = hair
        grid[1][x] = hair
    for x in (2, 5):
        grid[3][x] = eye
        grid[4][x] = eye
    grid[5][3] = (200, 150, 140)               # 鼻子阴影
    for x in range(3, 5):
        grid[6][x] = (190, 120, 110)           # 嘴
    return grid
