"""见 docs/INTERFACE_LINUX.md §1.8。"""

from __future__ import annotations

from contextlib import suppress

from src.platform import IS_LINUX, IS_WINDOWS, get_logger
from src.platform import config as platform_config

logger = get_logger(__name__)


def _x11():
    from src.platform.linux_x11 import get_default_x11_backend

    return get_default_x11_backend()


def get_foreground_window() -> int:
    """见 docs/INTERFACE_LINUX.md §1.8。"""
    if IS_WINDOWS:
        import win32gui  # type: ignore[import-not-found]

        return int(win32gui.GetForegroundWindow())
    if IS_LINUX:
        return _x11().get_foreground_window()
    return 0


def is_window(hwnd: int) -> bool:
    """见 docs/INTERFACE_LINUX.md §1.8。"""
    if not hwnd or int(hwnd) <= 0:
        return False
    if IS_WINDOWS:
        import win32gui  # type: ignore[import-not-found]

        return bool(win32gui.IsWindow(int(hwnd)))
    if IS_LINUX:
        return _x11().is_window(int(hwnd))
    return False


def is_window_visible(hwnd: int) -> bool:
    """见 docs/INTERFACE_LINUX.md §1.8。"""
    if not hwnd or int(hwnd) <= 0:
        return False
    if IS_WINDOWS:
        import win32gui  # type: ignore[import-not-found]

        return bool(win32gui.IsWindowVisible(int(hwnd)))
    if IS_LINUX:
        return _x11().is_window_visible(int(hwnd))
    return False


def is_window_iconic(hwnd: int) -> bool:
    """见 docs/INTERFACE_LINUX.md §1.8。"""
    if not hwnd or int(hwnd) <= 0:
        return False
    if IS_WINDOWS:
        import win32gui  # type: ignore[import-not-found]

        return bool(win32gui.IsIconic(int(hwnd)))
    if IS_LINUX:
        return _x11().is_window_iconic(int(hwnd))
    return False


def activate_window(hwnd: int) -> bool:
    """见 docs/INTERFACE_LINUX.md §1.8。"""
    if not hwnd or int(hwnd) <= 0:
        return False
    wid = int(hwnd)
    if IS_WINDOWS:
        import win32api  # type: ignore[import-not-found]
        import win32con  # type: ignore[import-not-found]
        import win32gui  # type: ignore[import-not-found]

        if not win32gui.IsWindow(wid):
            return False
        if win32gui.IsIconic(wid):
            win32gui.ShowWindow(wid, win32con.SW_RESTORE)
        elif not win32gui.IsWindowVisible(wid):
            win32gui.ShowWindow(wid, win32con.SW_SHOW)
        try:
            win32gui.SetForegroundWindow(wid)
            return True
        except Exception:
            win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
            try:
                win32gui.SetForegroundWindow(wid)
                return True
            except Exception:
                return False
            finally:
                win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)
    if IS_LINUX:
        return _x11().activate_window(wid)
    return False


def find_window_by_class(class_name: str) -> int | None:
    """见 docs/INTERFACE_LINUX.md §1.8。"""
    if not class_name:
        return None
    if IS_WINDOWS:
        import ctypes

        hwnd = ctypes.windll.user32.FindWindowW(class_name, None)  # type: ignore[attr-defined]
        return int(hwnd) if hwnd else None
    if IS_LINUX:
        fallback: int | None = None
        for info in _x11().list_windows():
            res_name, res_class = info.wm_class
            if class_name in (res_name, res_class):
                if info.visible:
                    return info.wid
                if fallback is None:
                    fallback = info.wid
        return fallback
    return None


def find_child_window_by_class(parent_hwnd: int, class_name: str) -> int:
    """见 docs/INTERFACE_LINUX.md §1.8。"""
    if not parent_hwnd or int(parent_hwnd) <= 0 or not class_name:
        return 0
    pid_hwnd = int(parent_hwnd)
    if IS_WINDOWS:
        import win32gui  # type: ignore[import-not-found]

        found = [0]

        def _enum_cb(child_hwnd, _):
            if win32gui.GetClassName(child_hwnd) == class_name:
                found[0] = int(child_hwnd)
                return False
            return True

        with suppress(Exception):
            win32gui.EnumChildWindows(pid_hwnd, _enum_cb, None)
        return found[0]
    if IS_LINUX:
        x11 = _x11()
        for child in x11.get_child_windows(pid_hwnd):
            res_name, res_class = x11.get_window_class(child)
            if class_name in (res_name, res_class):
                return child
        return 0
    return 0


def find_windows_by_pid(pid: int, *, class_name: str | None = None) -> list[int]:
    """见 docs/INTERFACE_LINUX.md §1.8。"""
    if not pid or int(pid) <= 0:
        return []
    target_pid = int(pid)
    if IS_WINDOWS:
        import win32gui  # type: ignore[import-not-found]
        import win32process  # type: ignore[import-not-found]

        found: list[int] = []

        def _collect(hwnd, _):
            with suppress(Exception):
                if win32process.GetWindowThreadProcessId(hwnd)[1] != target_pid:
                    return True
                if not win32gui.IsWindowVisible(hwnd):
                    return True
                if class_name is not None and win32gui.GetClassName(hwnd) != class_name:
                    return True
                found.append(int(hwnd))
            return True

        win32gui.EnumWindows(_collect, None)
        return found
    if IS_LINUX:
        results: list[int] = []
        for info in _x11().list_windows():
            if info.pid != target_pid:
                continue
            if class_name is not None:
                res_name, res_class = info.wm_class
                if class_name not in (res_name, res_class) and not (
                    info.is_wine and class_name in platform_config.WINE_BYPASS_CLASS_NAMES
                ):
                    continue
            results.append(info.wid)
        return results
    return []


def get_async_key_state(vk_or_name: int | str) -> int:
    """见 docs/INTERFACE_LINUX.md §1.8。"""
    if IS_WINDOWS:
        import win32api  # type: ignore[import-not-found]

        if isinstance(vk_or_name, str):
            from src.interaction.key_mapping import key_fields

            vk = key_fields(vk_or_name)[2]
        else:
            vk = int(vk_or_name)
        return int(win32api.GetAsyncKeyState(vk))
    if IS_LINUX:
        from src.platform.linux_evdev import get_key_monitor

        return get_key_monitor().get_async_key_state(vk_or_name)
    return 0


def show_window_no_activate(hwnd: int) -> bool:
    """见 docs/INTERFACE_LINUX.md §1.8。"""
    if not hwnd or int(hwnd) <= 0:
        return False
    wid = int(hwnd)
    if IS_WINDOWS:
        import win32con  # type: ignore[import-not-found]
        import win32gui  # type: ignore[import-not-found]

        if not win32gui.IsWindow(wid):
            return False
        win32gui.ShowWindow(wid, win32con.SW_SHOWNOACTIVATE)
        return True
    if IS_LINUX:
        return _x11().show_window_no_activate(wid)
    return False


__all__ = [
    "activate_window",
    "find_child_window_by_class",
    "find_window_by_class",
    "find_windows_by_pid",
    "get_async_key_state",
    "get_foreground_window",
    "is_window",
    "is_window_iconic",
    "is_window_visible",
    "show_window_no_activate",
]
