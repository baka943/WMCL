# SPDX-License-Identifier: GPL-3.0-or-later

"""Obfuscated carrier for the built-in client_id (experimental).

**This is not encryption and not secret keeping.** Anything shipped with the program
can be extracted: the point is only that the plain id never appears in the source or
the release zip and is not greppable -- switching ids means touching code, not a string.
It does not stop anyone willing to disassemble.

The built-in value must be an Azure app **you registered and got approved for the
Minecraft AppID whitelist**. Borrowing someone else application id is app-identity
bypass and would be rejected in review.
Runtime priority stays: --client-id > WMCL_CLIENT_ID env > this built-in value.

Generate with: python3 contrib/embed_client_id.py <your client_id>
"""
from __future__ import annotations

import base64

# 改这两个常量任意一个，已经生成的 _PARTS 都会解不出来，必须重新生成。
_MASK = b"wmcl-cid-2026-1208"
_PARTS: tuple[str, ...] = ("", "", "")


def _decode(parts: tuple[str, ...], mask: bytes) -> str:
    blob = "".join(parts)
    if not blob:
        return ""
    data = base64.b64decode(blob)
    return bytes(b ^ mask[i % len(mask)] for i, b in enumerate(data)).decode("ascii")


def builtin() -> str:
    """Return an empty string when there is no built-in value or the shards are corrupt, so callers hit MissingClientId."""
    try:
        return _decode(_PARTS, _MASK).strip()
    except Exception:
        return ""
