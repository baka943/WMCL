# SPDX-License-Identifier: GPL-3.0-or-later

"""WMCL -- third-party Minecraft: Java Edition launcher core.

BMCLAPI first, native Wayland, per-instance JVM args, Microsoft sign-in.
"""

__version__ = "1.24.13"

from .config import Paths, load_settings, save_settings  # noqa: F401
from .meta import Meta  # noqa: F401
from .net import Downloader  # noqa: F401
