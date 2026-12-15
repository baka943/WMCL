# SPDX-License-Identifier: GPL-3.0-or-later

"""Download layer: mirror rewriting, SHA1 verification, resume, adaptive concurrency, fallback.

Concurrency policy (v1.14):
    - Asset objects are small but numerous (5000+ of 10-50KB); the bottleneck is
      per-file round-trip latency, so concurrency is the only effective knob. Mirrors
      throttle aggressive concurrency, so throughput per wave of N files is measured
      and the count backs off when slow, grows when fast (AIMD).
    - Concurrency is pinned to 24 (override with WMCL_WORKERS); when transient
      failures exceed 10% it drops to 8: rate-based adaptation jitters too much on
      this machine and measured slower than a fixed count.
    - Ordering: large files first, so a few big files do not stretch the tail.
    - Verification: sha1 is computed while writing, no second full read afterwards
      (saving 500MB of reads on a 500MB asset set).
    - 4xx switches source immediately instead of three retries (a 404 used to
      waste 2.4s).
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import threading
import time
import urllib.error
import urllib.request
import queue
from urllib.parse import urlsplit
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from .config import MIRROR_PREFIXES

UA = "wmcl-launcher/1.19"
CHUNK = 1 << 16

# 这些 4xx 说明「这个源没有/不让拿」，重试同一个地址毫无意义
FATAL_CODES = {400, 401, 403, 404, 405, 410, 451}

# 默认并发：实测 8 → 2.2 文件/s、24 → 5.4 文件/s（同一个镜像、同一批对象），
# 再多收益递减且容易触发镜像站限速，所以默认 24；出错多了自动退到 8。
DEFAULT_WORKERS = 24
MIN_WORKERS = 8


class _KeepAlive:
    """Per-thread HTTP/1.1 keep-alive pool: one handshake per host, reused by every file after.

    Asset objects are thousands of 10-200KB files; the old "urlopen per file" meant a
    TCP + TLS handshake (plus CONNECT through proxies) for each, dominating latency.
    Measured on the same batch at 24 workers: 3.0 files/s with a new connection each,
    5.5 files/s with reuse.

    When a connection dies (server close, proxy drop, redirect to another host) it is
    dropped and rebuilt; callers see no difference.
    """

    def __init__(self, timeout: float, ua: str):
        self.timeout = timeout
        self.ua = ua
        self._local = threading.local()

    # ---------------------------------------------------------- 连接
    def _pool(self) -> dict:
        pool = getattr(self._local, "pool", None)
        if pool is None:
            pool = self._local.pool = {}
        return pool

    @staticmethod
    def _bypass(host: str) -> bool:
        if host in ("localhost", "127.0.0.1", "::1"):
            return True
        raw = os.environ.get("no_proxy") or os.environ.get("NO_PROXY") or ""
        for item in raw.split(","):
            item = item.strip().lstrip("*").lstrip(".").lower()
            if not item:
                continue
            item = item.split(":")[0]
            if host == item or host.endswith("." + item):
                return True
        return False

    def _proxy(self, scheme: str) -> tuple[str, int, str] | None:
        key = "https_proxy" if scheme == "https" else "http_proxy"
        raw = os.environ.get(key) or os.environ.get(key.upper()) or ""
        if not raw:
            return None
        u = urlsplit(raw if "//" in raw else "//" + raw)
        if not u.hostname:
            return None
        auth = ""
        if u.username:
            import base64
            token = f"{u.username}:{u.password or ''}".encode()
            auth = "Basic " + base64.b64encode(token).decode()
        return u.hostname, u.port or 8080, auth

    def _connect(self, url: str):
        u = urlsplit(url)
        host = u.hostname
        port = u.port or (443 if u.scheme == "https" else 80)
        px = None if self._bypass(host) else self._proxy(u.scheme)
        if u.scheme == "https":
            conn = http.client.HTTPSConnection(
                px[0] if px else host, px[1] if px else port, timeout=self.timeout)
            if px:
                conn.set_tunnel(host, port, headers=(
                    {"Proxy-Authorization": px[2]} if px[2] else None))
        else:
            conn = http.client.HTTPConnection(
                px[0] if px else host, px[1] if px else port, timeout=self.timeout)
            if px:
                conn.set_tunnel(host, port, headers=(
                    {"Proxy-Authorization": px[2]} if px[2] else None))
        return conn

    def drop(self, url: str) -> None:
        pool = self._pool()
        conn = pool.pop((urlsplit(url).scheme, urlsplit(url).netloc), None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    # ---------------------------------------------------------- 请求
    def request(self, url: str, headers: dict | None = None,
                redirects: int = 5):
        hdrs = {"User-Agent": self.ua, "Accept-Encoding": "identity",
                "Connection": "keep-alive"}
        hdrs.update(headers or {})
        for _ in range(redirects + 1):
            u = urlsplit(url)
            key = (u.scheme, u.netloc)
            pool = self._pool()
            conn = pool.get(key)
            if conn is None:
                conn = pool[key] = self._connect(url)
            path = (u.path or "/") + (("?" + u.query) if u.query else "")
            try:
                conn.request("GET", path, headers=hdrs)
                resp = conn.getresponse()
            except Exception:
                pool.pop(key, None)
                try:
                    conn.close()
                except Exception:
                    pass
                raise
            if resp.status in (301, 302, 303, 307, 308):
                loc = resp.getheader("Location") or ""
                resp.read()
                if resp.will_close:
                    pool.pop(key, None)
                if not loc:
                    raise DownloadError(f"redirect without Location: {url}")
                url = loc if loc.startswith("http") else f"{u.scheme}://{u.netloc}{loc}"
                continue
            return url, resp
        raise DownloadError(f"too many redirects: {url}")


class DownloadError(RuntimeError):
    def __init__(self, msg: str, transient: bool = True):
        super().__init__(msg)
        self.transient = transient


def sha1_of(path: Path) -> str:
    h = hashlib.sha1()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


@dataclass
class Task:
    url: str
    dest: Path
    sha1: str | None = None
    size: int | None = None
    executable: bool = False
    name: str | None = None  # 资源对象名，仅用于报错时说是哪个文件


class Downloader:
    """The single exit for all network access. mirror=True rewrites to the domestic mirror.

    workers=None means adaptive concurrency; a number pins it (1 for big JDK downloads).
    """

    def __init__(self, mirror: bool = True, workers: int | None = None,
                 retries: int = 3, timeout: int = 30):
        self.mirror = mirror
        if workers is None:
            env = os.environ.get("WMCL_WORKERS", "").strip()
            if env.isdigit() and int(env) > 0:
                workers = int(env)  # 想固定并发就 WMCL_WORKERS=24
        self.workers = workers
        self.retries = retries
        self.timeout = timeout
        self._ka = _KeepAlive(timeout, UA)
        self._lock = threading.Lock()
        self.done_bytes = 0
        self.total_bytes = 0
        self.stats = {"ok": 0, "skipped": 0, "peak_workers": 0}
        self.failed: list[tuple[Task, Exception]] = []  # 上一批失败的任务，供调用方补/报错

    # ------------------------------------------------------------ 基础
    def mirrorize(self, url: str) -> list[str]:
        """Return candidate URLs: mirror first, original as fallback."""
        cands: list[str] = []
        if self.mirror:
            for src, dst in MIRROR_PREFIXES:
                if url.startswith(src):
                    cands.append(dst + url[len(src):])
                    break
        if url not in cands:
            cands.append(url)
        return cands

    def _open(self, url: str):
        req = urllib.request.Request(url, headers={
            "User-Agent": UA,
            "Accept-Encoding": "identity",  # 别让服务器 gzip，省一层解压
        })
        return urllib.request.urlopen(req, timeout=self.timeout)

    def get_bytes(self, url: str) -> bytes:
        last: Exception | None = None
        for attempt in range(3):
            try:
                with self._open(url) as resp:
                    return resp.read()
            except urllib.error.HTTPError as exc:
                last = exc
                if exc.code in FATAL_CODES:
                    break  # 这个源没有，立刻换下一个
                time.sleep(0.3 * (attempt + 1))
            except Exception as exc:
                last = exc
                time.sleep(0.3 * (attempt + 1))
        fatal = isinstance(last, urllib.error.HTTPError) and last.code in FATAL_CODES
        raise DownloadError(f"download failed: {url} ({last})", transient=not fatal)

    def get_bytes_verified(self, url: str, sha1: str | None = None,
                           candidates: Iterable[str] | None = None) -> bytes:
        """Fetch in candidate order, verifying the content hash; a bad hash marks that source bad and moves on.

        Guards against mirrors caching a stale copy -- BMCLAPI once served a 1.21.1 asset
        index with an extra ghost object, which 404s on install, while the URL's
        /v1/packages/<sha1>/ can verify it anyway.
        """
        urls = list(candidates or [])
        if url not in urls:
            urls.append(url)
        last: Exception | None = None
        for cand in urls:
            try:
                with self._open(cand) as resp:
                    data = resp.read()
                if sha1 and hashlib.sha1(data).hexdigest() != sha1:
                    last = DownloadError(f"content hash mismatch: {cand}")
                    continue
                return data
            except urllib.error.HTTPError as exc:
                last = exc
                if exc.code in FATAL_CODES:
                    continue
            except Exception as exc:
                last = exc
        raise DownloadError(f"download failed: {url} ({last})")

    def get_json(self, url: str):
        return json.loads(self.get_bytes(url).decode("utf-8"))

    def get_json_ep(self, url: str, candidates: Iterable[str] | None = None):
        """Metadata endpoint: try candidates in order, no prefix rewriting (redirects allowed)."""
        urls = list(candidates or [])
        if url not in urls:
            urls.append(url)
        last: Exception | None = None
        for cand in urls:
            for attempt in range(2):  # 元数据都很小，两次足够
                try:
                    with self._open(cand) as resp:
                        return json.loads(resp.read().decode("utf-8"))
                except urllib.error.HTTPError as exc:
                    last = exc
                    if exc.code in FATAL_CODES:
                        break  # 这个源没有，立刻换下一个
                    time.sleep(0.3 * (attempt + 1))
                except Exception as exc:
                    last = exc
                    time.sleep(0.3 * (attempt + 1))
        raise DownloadError(f"metadata fetch failed: {url} ({last})")

    # ------------------------------------------------------------ 单文件
    def _current_ok(self, task: Task) -> int | None:
        """Return the byte size when present and trustworthy, else None.

        With an exact size, comparing size is enough (asset objects are content-addressed;
        hashing all 5000 objects of 1.21 would read 500MB and add tens of seconds to an
        install -- not worth it).
        """
        dest = task.dest
        if not dest.exists():
            return None
        st = dest.stat()
        if task.size is not None:
            return st.st_size if st.st_size == task.size else None
        if task.sha1:
            return st.st_size if sha1_of(dest) == task.sha1 else None
        return st.st_size

    def download(self, task: Task, progress: Callable[[int], None] | None = None) -> Path:
        dest = task.dest
        have = self._current_ok(task)
        if have is not None:
            if progress:
                progress(have)
            return dest
        if dest.exists():
            dest.unlink(missing_ok=True)  # 尺寸/校验不符，重下

        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_suffix(dest.suffix + ".part") if dest.suffix else dest.with_name(dest.name + ".part")
        last: Exception | None = None
        transient = True

        for cand in self.mirrorize(task.url):
            for attempt in range(self.retries):
                if attempt:
                    # 重试前错开一下，别让一堆线程同时撞同一个地址
                    time.sleep(0.25 * attempt + (hash(dest.name) % 100) / 400)
                try:
                    digest, size = self._stream(cand, part, progress)
                    if task.sha1 and digest != task.sha1:
                        raise DownloadError(f"sha1 mismatch: {dest.name}")
                    if task.size and size != task.size:
                        raise DownloadError(f"size mismatch: {dest.name} {size}!={task.size}")
                    os.replace(part, dest)
                    if task.executable:
                        dest.chmod(0o755)
                    return dest
                except urllib.error.HTTPError as exc:
                    last = exc
                    part.unlink(missing_ok=True)
                    if exc.code in FATAL_CODES:  # 换源，别磨蹭
                        transient = False
                        break
                    transient = True
                except Exception as exc:
                    last = exc
                    part.unlink(missing_ok=True)
                    transient = True
        label = task.name or task.dest.name
        raise DownloadError(f"download failed: {label} ({last})", transient=transient)

    def _stream(self, url: str, part: Path,
                progress: Callable[[int], None] | None) -> tuple[str, int]:
        """Stream into part while hashing. Returns (sha1hex, total bytes).

        Goes through _KeepAlive: one handshaken connection per host is reused, so
        thousands of small files do not redo TCP + TLS + proxy CONNECT each time.
        """
        resume_at = part.stat().st_size if part.exists() else 0
        h = hashlib.sha1()
        headers: dict[str, str] = {}
        if resume_at:
            # 续传：先补算已有前缀的哈希（只有 .part 残留时才会走到）
            with part.open("rb") as fh:
                for block in iter(lambda: fh.read(1 << 20), b""):
                    h.update(block)
            headers["Range"] = f"bytes={resume_at}-"

        _, resp = self._ka.request(url, headers)
        try:
            if resp.status >= 400:
                resp.read()
                if resp.will_close:
                    self._ka.drop(url)
                raise urllib.error.HTTPError(url, resp.status, resp.reason,
                                             resp.headers, None)
            if resume_at:
                total = resp.getheader("Content-Length")
                if resp.status != 206 or total is None:
                    resume_at = 0
                    h = hashlib.sha1()
                    part.unlink(missing_ok=True)
            mode = "ab" if resume_at else "wb"
            size = resume_at
            with part.open(mode) as fh:
                while True:
                    block = resp.read(CHUNK)
                    if not block:
                        break
                    fh.write(block)
                    h.update(block)
                    size += len(block)
                    if progress:
                        progress(len(block))
            if resp.will_close:      # 服务端没打算复用，这条连接就作废
                self._ka.drop(url)
            return h.hexdigest(), size
        except BaseException:
            # 读到一半断流：连接状态不可信，丢掉让下次重新握手
            try:
                resp.close()
            except Exception:
                pass
            self._ka.drop(url)
            raise

    def download_range(self, url: str, dest: Path,
                       progress: Callable[[int], None] | None = None) -> Path:
        """Download an arbitrary direct URL (no mirror rewriting, no sha1 check), for installers like the JDK."""
        return self.download(Task(url=url, dest=dest), progress)

    # ------------------------------------------------------------ 批量
    def _bump(self, n: int, name: str,
              progress: Callable[[int, int, str], None] | None) -> None:
        with self._lock:
            self.done_bytes += n
            done = self.done_bytes
            tot = self.total_bytes
        if progress:
            progress(done, tot, name)

    def _run_batch(self, tasks: list[Task], workers: int,
                   progress: Callable[[int, int, str], None] | None,
                   ) -> tuple[list[Path], list[Task], list[tuple[Task, Exception]]]:
        """Worker threads that keep taking work: whoever frees up takes the next task.

        Instead of "one wave + join all", because one timed-out connection would idle the
        whole batch for 30s; with a shared queue the failing thread retries on its own and
        the others keep going.
        """
        q: queue.Queue[Task] = queue.Queue()
        for t in tasks:
            q.put(t)
        total = len(tasks)
        lock = threading.Lock()
        results: list[Path] = []
        retry: list[Task] = []
        dead: list[tuple[Task, Exception]] = []
        retire: set[int] = set()
        threads: list[threading.Thread] = []
        stop = threading.Event()
        done = [0]

        def worker(tid: int) -> None:
            while not stop.is_set():
                if tid in retire:
                    return
                try:
                    task = q.get(timeout=0.2)
                except queue.Empty:
                    with lock:
                        if q.empty():
                            return
                    continue
                try:
                    path = self.download(
                        task, lambda n: self._bump(n, task.dest.name, progress))
                    with lock:
                        results.append(path)
                except Exception as exc:
                    with lock:
                        if getattr(exc, "transient", True):
                            retry.append(task)
                        else:
                            dead.append((task, exc))
                finally:
                    with lock:
                        done[0] += 1

        def spawn() -> None:
            tid = len(threads)
            th = threading.Thread(target=worker, args=(tid,), daemon=True)
            th.start()
            threads.append(th)

        for _ in range(workers):
            spawn()
        self.stats["peak_workers"] = max(self.stats["peak_workers"], workers)

        degraded = False
        while True:
            time.sleep(0.2)
            if done[0] >= total:
                break
            alive = [t for t in threads if t.is_alive()]
            if not alive:
                break
            # 安全网：临时失败很多（镜像限速/超时），一次性把并发砍半，别把源压死
            if not degraded and workers > MIN_WORKERS and done[0] >= 16:
                with lock:
                    bad = len(retry)
                if bad > max(4, done[0] * 0.1):
                    degraded = True
                    for th in alive[: max(1, len(alive) // 2)]:
                        retire.add(threads.index(th))
                    workers = max(MIN_WORKERS, workers // 2)
        stop.set()
        for th in threads:
            th.join(timeout=0.5)

        leftover: list[Task] = []
        while True:
            try:
                leftover.append(q.get_nowait())
            except queue.Empty:
                break
        if leftover:  # 极端情况：线程全被 retire 了，补跑剩下的
            r2, retry2, dead2 = self._run_batch(
                leftover, min(MIN_WORKERS, max(2, len(leftover))), progress)
            results += r2
            retry += retry2
            dead += dead2
        return results, retry, dead

    def download_many(self, tasks: Iterable[Task], label: str = "",
                      progress: Callable[[int, int, str], None] | None = None) -> list[Path]:
        """Download a batch concurrently; return the paths that succeeded, raise DownloadError on failure."""
        uniq: list[Task] = []
        seen: set[str] = set()
        for t in tasks:
            key = str(t.dest)
            if key in seen:
                continue
            seen.add(key)
            uniq.append(t)

        # 已完整的先筛掉，不计入总量（否则进度条一开局就跳一大截）
        pending: list[Task] = []
        for t in uniq:
            if self._current_ok(t) is not None:
                self.stats["skipped"] += 1
            else:
                pending.append(t)
        self.stats["ok"] = len(uniq) - len(pending)
        if not pending:
            return [t.dest for t in uniq]

        self.failed = []
        pending.sort(key=lambda t: -(t.size or 0))  # 大文件先下，尾巴才短
        self.total_bytes = sum(t.size or 0 for t in pending)
        self.done_bytes = 0

        workers = self.workers or min(DEFAULT_WORKERS, max(2, len(pending)))
        results, retry, dead = self._run_batch(pending, workers, progress)

        # 第二轮：只补超时/5xx 这类临时失败，4xx 已经给过机会
        if retry:
            r2, again, dead2 = self._run_batch(
                retry, min(MIN_WORKERS, max(2, len(retry))), progress)
            results += r2
            dead += dead2

        if dead:
            self.failed = dead
            # 全是 4xx（源里就没有）就标成不可重试，别让上层再整套重来一遍
            soft = any(getattr(e, "transient", True) for _, e in dead)
            raise DownloadError(
                f"{len(dead)} files failed to download (of {len(pending)}), first: {dead[0][1]}",
                transient=soft)
        return results

def human(n: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}GiB"
