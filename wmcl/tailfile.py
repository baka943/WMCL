# SPDX-License-Identifier: GPL-3.0-or-later

"""Read-only tail of an instance's logs/latest.log, so `g` can show a log for an instance
that is not running right now.

log4j already writes one `latest.log` per instance directory; when nothing is running
that file *is* the log. The interface mirrors logpipe.GameLog (count / line / base / rev /
label / alive), so the TUI log view does not need to know which kind of source it drew.

Only the last MAX_BYTES are read: the whole point is the tail after a crash, and 1 MiB
holds several thousand lines, far more than the view can page through.
"""

from __future__ import annotations

import re
from pathlib import Path

MAX_LINES = 4000
MAX_BYTES = 1 << 20
_Split = re.compile(r"\r\n|\r|\n")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


class TailLog:
    """Tail of latest.log with the same surface as GameLog."""

    def __init__(self, path: Path, label: str = "", maxlen: int = MAX_LINES) -> None:
        self.path = Path(path)
        self.label = label or self.path.parent.parent.name
        self.maxlen = max(100, int(maxlen))
        self.lines: list[str] = []
        self.base = 0                 # 每次内容变化就往前推：折行缓存按绝对行号存，base 一变旧键自然淘汰
        self.rev = 0
        self.mtime = 0.0
        self.size = -1
        self.rc = None
        self.load()

    # ---- 读
    def load(self) -> bool:
        """Re-read the tail when the file changed; True when the content moved."""
        try:
            st = self.path.stat()
        except OSError:
            return False
        if (st.st_mtime, st.st_size) == (self.mtime, self.size):
            return False
        try:
            with self.path.open("rb") as f:
                start = max(0, st.st_size - MAX_BYTES)
                f.seek(start)
                data = f.read()
        except OSError:
            return False
        lines = _Split.split(data.decode("utf-8", "replace"))
        if start > 0 and lines:
            lines = lines[1:]                     # 首行可能被从中间截断
        if lines and lines[-1] == "":             # 文件以换行结尾：split 会留一个空串
            lines.pop()
        dropped = max(0, len(lines) - self.maxlen)
        lines = lines[dropped:]
        self.lines = [_ANSI.sub("", ln).rstrip() for ln in lines]
        self.base += max(1, len(self.lines))
        self.rev += 1
        self.mtime, self.size = st.st_mtime, st.st_size
        return True

    # ---- 读给界面（与 GameLog 同名）
    def count(self) -> int:
        return len(self.lines)

    def line(self, i: int) -> str:
        """One buffered line by relative index; empty when out of range."""
        if -len(self.lines) <= i < len(self.lines):
            return self.lines[i]
        return ""

    def last(self) -> str:
        return self.lines[-1] if self.lines else ""

    @property
    def alive(self) -> bool:
        return False

    def elapsed(self) -> float:
        return 0.0
