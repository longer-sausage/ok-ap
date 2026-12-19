"""见 docs/INTERFACE_LINUX.md §1.2。"""

from __future__ import annotations

import logging
import os
import sys

IS_LINUX: bool = sys.platform.startswith("linux")
IS_WINDOWS: bool = sys.platform == "win32"
IS_WAYLAND: bool = IS_LINUX and (
    bool(os.environ.get("WAYLAND_DISPLAY")) or os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"
)


def get_logger(name: str):
    """见 docs/INTERFACE_LINUX.md §4。"""
    try:
        from ok.util.logger import Logger

        return Logger.get_logger(name)
    except Exception:
        return logging.getLogger(name)


__all__ = ["IS_LINUX", "IS_WAYLAND", "IS_WINDOWS", "get_logger"]
