"""见 docs/INTERFACE_LINUX.md §2。"""

from __future__ import annotations

import os
from pathlib import Path

# 见 docs/INTERFACE_LINUX.md §2
UINPUT_NAME_PREFIX: str = "ok-ap-virtual-"

_VALID_INPUT_BACKENDS = ("auto", "wine", "uinput", "xtest")
_ENV_INPUT_BACKEND = os.environ.get("OK_AP_LINUX_INPUT", "").strip().lower()
DEFAULT_INPUT_BACKEND: str = _ENV_INPUT_BACKEND if _ENV_INPUT_BACKEND in _VALID_INPUT_BACKENDS else "auto"

DEFAULT_CAPTURE_METHODS: list[str] = ["X11Shm"]

UINPUT_ABS_MAX: int = 65535
UINPUT_CREATE_SETTLE_SECONDS: float = 0.15

FOCUS_ACTIVATE_TIMEOUT_SECONDS: float = 1.0
FOCUS_POLL_INTERVAL_SECONDS: float = 0.02
FOCUS_SETTLE_DELAY_SECONDS: float = 0.3

WINDOW_POLL_INTERVAL_SECONDS: float = 0.2
EVDEV_RESCAN_INTERVAL_SECONDS: float = 2.0
MONITOR_BOUNDARY_TOLERANCE_PX: int = 20

SECRET_KEY_REL_PATH: str = os.environ.get("OK_AP_SECRET_KEY_PATH", "").strip() or "ok-ap/secret.key"

_DEFAULT_LINUX_BROWSER_CANDIDATES: tuple[str, ...] = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "microsoft-edge",
    "microsoft-edge-stable",
    "brave-browser",
)
_ENV_CLOUD_BROWSER = os.environ.get("OK_AP_CLOUD_BROWSER", "").strip()
LINUX_BROWSER_CANDIDATES: tuple[str, ...] = (
    (_ENV_CLOUD_BROWSER, *_DEFAULT_LINUX_BROWSER_CANDIDATES)
    if _ENV_CLOUD_BROWSER
    else _DEFAULT_LINUX_BROWSER_CANDIDATES
)

WINE_BYPASS_CLASS_NAMES: frozenset[str] = frozenset(
    {
        "UnityWndClass",
        "UnrealWindow",
        "SDL_app",
        "GLFW30",
        "Qt5152QWindowToolSaveBits",
    }
)

# 见 docs/INTERFACE_LINUX.md §1.6
ENFORCE_SETTLE_TIME_SECONDS: float = 1.0
ENFORCE_MIN_INTERVAL_SECONDS: float = 2.0
ENFORCE_MAX_INTERVAL_SECONDS: float = 60.0
ENFORCE_STABLE_TIME_SECONDS: float = 30.0
MUTE_POLL_INTERVAL_SECONDS: float = 2.0
RESIZE_WAIT_TIMEOUT_SECONDS: float = 2.0
RESIZE_POLL_INTERVAL_SECONDS: float = 0.05
RESIZE_SETTLE_SECONDS: float = 0.05
PACTL_TIMEOUT_SECONDS: float = 2.0
EVDEV_SELECT_TIMEOUT_SECONDS: float = 0.2

# 见 docs/INTERFACE_LINUX.md §1.9 与 §2
WINE_BRIDGE_DIR: Path = Path(__file__).resolve().parent / "wine_bridge"
_ENV_WINE_BRIDGE_EXE = os.environ.get("OK_AP_WINE_BRIDGE_EXE", "").strip()
WINE_BRIDGE_EXE_PATH: Path = (
    Path(_ENV_WINE_BRIDGE_EXE) if _ENV_WINE_BRIDGE_EXE else WINE_BRIDGE_DIR / "bin" / "wine_bridge.exe"
)
_ENV_WINE_BG_SHIM = os.environ.get("OK_AP_WINE_BG_SHIM", "").strip()
WINE_BG_SHIM_SO_PATH: Path = (
    Path(_ENV_WINE_BG_SHIM) if _ENV_WINE_BG_SHIM else WINE_BRIDGE_DIR / "bin" / "libwine_bg_shim.so"
)
WINE_BG_SHIM_FLAG_PATH: str = os.environ.get("WINE_BG_SHIM_FLAG", "").strip() or "/tmp/ok-ap-wine-bg.flag"
WINE_BRIDGE_STARTUP_TIMEOUT_SECONDS: float = 10.0
WINE_BRIDGE_RPC_TIMEOUT_SECONDS: float = 5.0
WINE_MOUSE_REL_MAX_STEP: int = 8
WINE_CLICK_CURSOR_SETTLE_SECONDS: float = 0.005
WINE_FOCUS_SETTLE_SECONDS: float = 0.15
WINE_BRIDGE_PING_CACHE_SECONDS: float = 0.05
