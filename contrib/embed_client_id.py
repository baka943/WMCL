#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later

"""把 client_id 混淆后写进 wmcl/_cid.py（实验性，先验证可行性）。

用法：
    python3 contrib/embed_client_id.py <client_id>            # 直接写入
    python3 contrib/embed_client_id.py <client_id> --dry-run  # 只打印，不改文件
    python3 contrib/embed_client_id.py --clear                # 清空内置值

写入后自动 import 一次，确认解码回来的是同一个 id —— 解不出来会拒绝写入。
"""
from __future__ import annotations

import argparse
import base64
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CID = ROOT / "wmcl" / "_cid.py"
MASK = b"wmcl-cid-2026-1208"          # 必须和 wmcl/_cid.py 里的 _MASK 一致


def encode(cid: str) -> tuple[str, ...]:
    raw = cid.encode("ascii")
    blob = bytes(b ^ MASK[i % len(MASK)] for i, b in enumerate(raw))
    text = base64.b64encode(blob).decode("ascii")
    # 切成三段，不按固定位置切，看起来不像一个整体
    n = len(text)
    cut1, cut2 = n // 3, (2 * n) // 3
    return (text[:cut1], text[cut1:cut2], text[cut2:])


def render(parts: tuple[str, ...]) -> str:
    body = "".join(f'\n    "{p}",' for p in parts)
    return f"_PARTS: tuple[str, ...] = ({body}\n)" if any(parts) else '_PARTS: tuple[str, ...] = ("", "", "")'


def main() -> int:
    ap = argparse.ArgumentParser(description="混淆内置 client_id")
    ap.add_argument("client_id", nargs="?", default="", help="Azure 应用 client_id")
    ap.add_argument("--clear", action="store_true", help="清掉内置值")
    ap.add_argument("--dry-run", action="store_true", help="只打印，不写文件")
    args = ap.parse_args()

    if args.clear:
        parts: tuple[str, ...] = ("", "", "")
    else:
        cid = args.client_id.strip()
        if not cid:
            ap.error("要么给 client_id，要么 --clear")
        if not re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                            r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", cid):
            print(f"  警告：{cid!r} 不像 UUID 格式的 client_id，仍按原样编码")
        parts = encode(cid)

    if args.dry_run:
        print(render(parts))
        return 0

    src = CID.read_text("utf-8")
    new, n = re.subn(r"_PARTS: tuple\[str, \.\.\.\] = \([^)]*\)", render(parts), src, count=1)
    if n != 1:
        print("  写入失败：wmcl/_cid.py 里找不到 _PARTS 定义", file=sys.stderr)
        return 1
    CID.write_text(new, "utf-8")

    # 回读自检：解不出来就别留一个错的内置值
    sys.path.insert(0, str(ROOT))
    for name in [m for m in sys.modules if m.startswith("wmcl")]:
        del sys.modules[name]
    from wmcl import _cid                                        # noqa: E402
    got = _cid.builtin()
    if not args.clear and got != args.client_id.strip():
        print(f"  自检失败：解码得到 {got!r}，已回滚", file=sys.stderr)
        CID.write_text(src, "utf-8")
        return 1

    if args.clear:
        print("  已清空内置 client_id（回到只认 --client-id / WMCL_CLIENT_ID）")
    else:
        print(f"  已写入 {args.client_id.strip()[:8]}…（32 位看不出原文），"
              f"自检通过：解码回同一 id")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
