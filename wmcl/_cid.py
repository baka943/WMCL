# SPDX-License-Identifier: GPL-3.0-or-later

"""内置 client_id 的混淆载体（实验性）。

**这不是加密，也不是秘密保管。** 任何随程序分发的东西都能被提取：这里做的
只是让明文 id 不出现在源码和发布包里、不被人 grep 到，顺便让"换 id 得动代码
而不是改一个字符串"。它挡不住愿意反编译的人。

内置的必须是**你自己注册并通过 Minecraft AppID 审核的 Azure 应用**。
借用别人的 application id 属于绕过应用身份，审核会直接判掉。
运行期优先级仍然是：--client-id > WMCL_CLIENT_ID 环境变量 > 这里的内置值。

生成方式：python3 contrib/embed_client_id.py <你的 client_id>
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
    """没有内置值、或分片被改坏时返回空串，让上层照常走 MissingClientId。"""
    try:
        return _decode(_PARTS, _MASK).strip()
    except Exception:
        return ""
