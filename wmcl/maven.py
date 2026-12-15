# SPDX-License-Identifier: GPL-3.0-or-later

"""Maven coordinate parsing and resolution to files. NeoForge processors depend on this layer entirely."""
from __future__ import annotations

import re
import zipfile
from pathlib import Path

from .config import EP, Paths
from .net import Downloader, Task

# group:artifact:version[:classifier][@ext]
_COORD = re.compile(
    r"^(?P<group>[^:@\[\]]+):(?P<artifact>[^:@\[\]]+):(?P<version>[^:@\[\]]+)"
    r"(?::(?P<classifier>[^:@\[\]]+))?(?:@(?P<ext>[^:@\[\]]+))?$"
)


class Coord:
    __slots__ = ("group", "artifact", "version", "classifier", "ext")

    def __init__(self, group: str, artifact: str, version: str,
                 classifier: str | None = None, ext: str = "jar"):
        self.group, self.artifact = group, artifact
        self.version, self.classifier, self.ext = version, classifier, ext

    @classmethod
    def parse(cls, text: str) -> "Coord":
        m = _COORD.match(text.strip())
        if not m:
            raise ValueError(f"cannot parse Maven coordinate: {text}")
        return cls(m["group"], m["artifact"], m["version"], m["classifier"], m["ext"] or "jar")

    @property
    def path(self) -> str:
        cls = f"-{self.classifier}" if self.classifier else ""
        return (f"{self.group.replace('.', '/')}/{self.artifact}/{self.version}/"
                f"{self.artifact}-{self.version}{cls}.{self.ext}")

    def __str__(self) -> str:
        cls = f":{self.classifier}" if self.classifier else ""
        return f"{self.group}:{self.artifact}:{self.version}{cls}@{self.ext}"


def ensure_maven(coord: Coord, dl: Downloader, skip: set[str] | None = None) -> Path:
    """Resolve a coordinate into libraries/, returning the local path."""
    rel = coord.path
    dest = Paths.libraries / rel
    if skip and rel in skip:
        return dest
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    url = EP["maven"].format(path=rel)
    dl.download(Task(url=url, dest=dest))
    return dest


def jar_main_class(jar: Path) -> str | None:
    """Read Main-Class from the MANIFEST; processors rely on it for the entry point."""
    try:
        with zipfile.ZipFile(jar) as zf:
            raw = zf.read("META-INF/MANIFEST.MF").decode("utf-8", "replace")
    except (KeyError, zipfile.BadZipFile, FileNotFoundError):
        return None
    for line in raw.replace("\r\n", "\n").split("\n"):
        if line.lower().startswith("main-class:"):
            return line.split(":", 1)[1].strip()
    return None


def coord_to_url(coord: Coord) -> str:
    return EP["maven"].format(path=coord.path)
