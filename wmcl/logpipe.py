# SPDX-License-Identifier: GPL-3.0-or-later

"""Collect child-process logs into a ring buffer and let the TUI draw them.

MC is a GUI program; for the game the terminal is only a log sink. Those logs used to
spray onto the screen, either covering the shell prompt or being wiped on exit. Now
the launcher owns stdout: a reader thread feeds lines into a list (trimmed from the
front when too long), the UI pages through them with g, and after the game exits the
last few dozen lines are still there -- no dependence on terminal scrollback.

Conventions
    - Lines split on \\r and \\n alike: in-place progress bars become one line per
      redraw; a few extra lines beat 5% and 100% stacked in one.
    - ANSI is stripped on receipt: colors are re-applied by the UI per level; a child
      process color scheme is not trustworthy.
    - All reads and writes hold _lock; rev increments on every append, so the UI can
      compare it and decide whether to redraw.
"""

from __future__ import annotations

import re
import subprocess
import threading
import time

MAX_LINES = 4000        # 够翻到一次启动的完整日志；4000 行 × 120 字节 ≈ 500KB
MAX_LINE = 4096         # 单行上限（stacktrace / 超长 JSON 会被截断）
_Split = re.compile(rb"\r\n|\r|\n")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


class GameLog:
    """One child process plus its log. Construction starts it; the reader thread feeds lines immediately."""

    def __init__(self, argv: list[str], env: dict | None = None,
                 cwd=None, label: str = "", maxlen: int = MAX_LINES) -> None:
        self.argv = list(argv)
        self.label = label
        self.maxlen = max(100, int(maxlen))
        self.t0 = time.time()
        self.lines: list[str] = []
        self.base = 0                # 已被环缓冲丢掉的行数（绝对行号 = base + 下标）
        self.rev = 0                 # 每追加一段自增，界面拿它比对
        self.rc: int | None = None   # 进程退出码；None 表示还在跑
        self._buf = b""
        self._lock = threading.Lock()
        self.proc = subprocess.Popen(
            self.argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,       # 2>&1：Java 的崩溃栈也在 stderr 上
            bufsize=0,                      # 不缓冲：read(n) 拿到多少算多少
            env=env,
            cwd=str(cwd) if cwd else None,
        )
        self._reader = threading.Thread(target=self._read, daemon=True,
                                        name="wmcl-log")
        self._reader.start()

    # ------------------------------------------------------------ 读
    def _read(self) -> None:
        out = self.proc.stdout
        try:
            while True:
                chunk = out.read(8192)
                if not chunk:
                    break
                self.feed(chunk)
        except (OSError, ValueError):
            pass                                  # 管道被关（父进程退出 / 子进程没了）
        finally:
            if self._buf:                         # 冲出最后半行（没有就别补空行）
                self.feed(b"\n")
            try:
                self.rc = self.proc.wait()
            except Exception:
                self.rc = -1

    def feed(self, chunk: bytes) -> None:
        """Split on \\r / \\n into the buffer; keep an incomplete tail for the next chunk."""
        self._buf += chunk
        while True:
            m = _Split.search(self._buf)
            if not m:
                break
            self._push(self._buf[:m.start()].decode("utf-8", "replace"))
            self._buf = self._buf[m.end():]
        if len(self._buf) > MAX_LINE:             # 没有换行的超长输出（进度条 / 单行 JSON）
            self._push(self._buf[:MAX_LINE].decode("utf-8", "replace"))
            self._buf = self._buf[MAX_LINE:]

    def _push(self, raw: str) -> None:
        line = _ANSI.sub("", raw).rstrip()
        if len(line) > MAX_LINE:
            line = line[:MAX_LINE] + "…"
        with self._lock:
            self.lines.append(line)
            over = len(self.lines) - self.maxlen
            if over > 0:
                del self.lines[:over]             # 批量削，不逐条 pop(0)
                self.base += over
            self.rev += 1

    # ------------------------------------------------------------ 读给界面
    def snapshot(self) -> list[str]:
        with self._lock:
            return list(self.lines)

    def window(self, start: int, n: int) -> list[str]:
        """Return [start, start+n), clamped -- per-frame slices, never a full copy."""
        with self._lock:
            total = len(self.lines)
            start = max(0, min(start, max(0, total - n)))
            return self.lines[start:start + n]

    def line(self, i: int) -> str:
        """One buffered line by relative index; empty when out of range."""
        with self._lock:
            if -len(self.lines) <= i < len(self.lines):
                return self.lines[i]
            return ""

    def count(self) -> int:
        with self._lock:
            return len(self.lines)

    def last(self) -> str:
        with self._lock:
            return self.lines[-1] if self.lines else ""

    @property
    def alive(self) -> bool:
        return self.rc is None

    def elapsed(self) -> float:
        return time.time() - self.t0

    def stop(self) -> None:
        """Gentle shutdown: SIGTERM first, leaving it a chance to write its own log."""
        if self.rc is None:
            try:
                self.proc.terminate()
            except Exception:
                pass
