# SPDX-License-Identifier: GPL-3.0-or-later

"""WMCL —— 第三方 Minecraft: Java Edition 启动器内核。

BMCLAPI 优先、原生 Wayland、实例级 JVM 参数、微软正版登录。
"""

__version__ = "1.19.17"

from .config import Paths, load_settings, save_settings  # noqa: F401
from .meta import Meta  # noqa: F401
from .net import Downloader  # noqa: F401
