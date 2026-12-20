"""见 docs/INTERFACE_LINUX.md §1.1。"""

from __future__ import annotations

import builtins
import ctypes
import importlib.abc
import importlib.machinery
import os
import signal
import sys
import threading
from contextlib import suppress
from types import SimpleNamespace

from src.platform import IS_LINUX, get_logger

logger = get_logger(__name__)

# 见 docs/INTERFACE_LINUX.md §1.1
_INTERCEPTED_OK_MODULES: frozenset[str] = frozenset(
    {
        "ok.ui.qt.shell.run_bar",
        "ok.ui.qt.debug.diagnosis_page",
        "ok.ui.qt.debug.OverlayWidget",
        "ok.ui.qt.tasks.RecordScript",
        "ok.device.capture_methods.browser",
        "ok.device.capture_methods.windows_graphics",
    }
)

_WM_HOTKEY = 0x0312
_RUN_BAR_DEFAULT_HOTKEYS: frozenset[int] = frozenset({999})
_DIAGNOSIS_DEFAULT_HOTKEYS: frozenset[int] = frozenset({1, 2})

_PATCH_LOCK = threading.Lock()
_INSTALLED = False


class _LinuxPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _LinuxRect(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _LinuxMsg(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("message", ctypes.c_uint),
        ("wParam", ctypes.c_size_t),
        ("lParam", ctypes.c_ssize_t),
        ("time", ctypes.c_uint32),
        ("pt", _LinuxPoint),
    ]


class _LinuxWintypesProxy:
    """模块局部 wintypes 兼容对象，不污染全局 ctypes。"""

    POINT = _LinuxPoint
    RECT = _LinuxRect
    MSG = _LinuxMsg
    HWND = ctypes.c_void_p
    HDC = ctypes.c_void_p
    HBITMAP = ctypes.c_void_p
    UINT = ctypes.c_uint
    BOOL = ctypes.c_int
    LONG = ctypes.c_long
    DWORD = ctypes.c_uint32
    WPARAM = ctypes.c_size_t
    LPARAM = ctypes.c_ssize_t


class _LinuxHotkeyUser32:
    """将 ok-script 热键调用桥接到 LinuxKeyMonitor（见 docs/INTERFACE_LINUX.md §1.1、§1.5）。"""

    def __init__(self, default_hotkey_ids: frozenset[int] = frozenset()):
        self._lock = threading.Lock()
        self._default_ids = set(default_hotkey_ids)
        self._owned_ids: set[int] = set(default_hotkey_ids)

    def RegisterHotKey(self, _hwnd, hotkey_id: int, modifiers: int, vk: int) -> int:
        from src.platform.linux_evdev import get_key_monitor

        hid = int(hotkey_id)
        with self._lock:
            self._owned_ids.add(hid)
        return 1 if get_key_monitor().register_hotkey(hid, int(modifiers), int(vk)) else 0

    def UnregisterHotKey(self, _hwnd, hotkey_id: int) -> int:
        from src.platform.linux_evdev import get_key_monitor

        hid = int(hotkey_id)
        with self._lock:
            self._owned_ids.discard(hid)
        return 1 if get_key_monitor().unregister_hotkey(hid) else 0

    def PeekMessageW(self, msg_ref, _hwnd=None, _min_filter=0, _max_filter=0, _remove_msg=1) -> int:
        from src.platform.linux_evdev import get_key_monitor

        with self._lock:
            allowed = set(self._owned_ids) | self._default_ids
        if not allowed:
            return 0
        hotkey_id = get_key_monitor().poll_hotkey(allowed_ids=allowed)
        if hotkey_id is None:
            return 0
        msg = getattr(msg_ref, "_obj", msg_ref)
        msg.message = _WM_HOTKEY
        msg.wParam = int(hotkey_id)
        msg.lParam = 0
        return 1

    def GetForegroundWindow(self) -> int:
        from src.platform.linux_x11 import get_default_x11_backend

        return get_default_x11_backend().get_foreground_window()

    def IsIconic(self, hwnd: int) -> int:
        from src.platform.linux_x11 import get_default_x11_backend

        return 1 if get_default_x11_backend().is_window_iconic(int(hwnd)) else 0

    def GetSystemMetrics(self, index: int) -> int:
        from src.platform.linux_x11 import get_default_x11_backend

        sw, sh = get_default_x11_backend().screen_size()
        if index == 0:
            return sw
        if index == 1:
            return sh
        return 0


class _LinuxDwmapi:
    """模块局部 dwmapi 代理，为 BrowserWGC 提供窗口边界查询。"""

    def DwmGetWindowAttribute(self, hwnd: int, _attr: int, rect_ref, _size: int) -> int:
        from src.platform.linux_x11 import get_default_x11_backend

        if not hwnd:
            return 1
        x11 = get_default_x11_backend()
        x, y, ww, wh, _, _, _ = x11.get_window_bounds(int(hwnd))
        if ww <= 0 or wh <= 0:
            return 1
        rect = getattr(rect_ref, "_obj", rect_ref)
        rect.left = int(x)
        rect.top = int(y)
        rect.right = int(x + ww)
        rect.bottom = int(y + wh)
        return 0


class _LinuxCtypesProxy:
    """模块局部 ctypes 视图：仅在被拦截的 ok 模块内提供 windll/wintypes。"""

    def __init__(self, default_hotkey_ids: frozenset[int] = frozenset()):
        self.wintypes = _LinuxWintypesProxy
        self.windll = SimpleNamespace(
            user32=_LinuxHotkeyUser32(default_hotkey_ids=default_hotkey_ids),
            dwmapi=_LinuxDwmapi(),
        )

    def __getattr__(self, name: str):
        return getattr(ctypes, name)


class _LinuxWin32ApiProxy:
    """模块局部 win32api 兼容对象，不注入 sys.modules。"""

    @staticmethod
    def GetCursorPos() -> tuple[int, int]:
        from src.platform.linux_x11 import get_default_x11_backend

        return get_default_x11_backend().get_cursor_pos()

    @staticmethod
    def GetAsyncKeyState(vk: int) -> int:
        from src.platform.linux_evdev import get_key_monitor

        return get_key_monitor().get_async_key_state(int(vk))


class _LinuxWin32GuiProxy:
    """模块局部 win32gui 兼容对象，不注入 sys.modules。"""

    @staticmethod
    def IsWindow(hwnd: int) -> bool:
        from src.platform.linux_x11 import get_default_x11_backend

        return bool(hwnd and get_default_x11_backend().is_window(int(hwnd)))

    @staticmethod
    def IsWindowVisible(hwnd: int) -> bool:
        from src.platform.linux_x11 import get_default_x11_backend

        return bool(hwnd and get_default_x11_backend().is_window_visible(int(hwnd)))

    @staticmethod
    def IsIconic(hwnd: int) -> bool:
        from src.platform.linux_x11 import get_default_x11_backend

        return bool(hwnd and get_default_x11_backend().is_window_iconic(int(hwnd)))

    @staticmethod
    def GetForegroundWindow() -> int:
        from src.platform.linux_x11 import get_default_x11_backend

        return get_default_x11_backend().get_foreground_window()

    @staticmethod
    def GetClassName(hwnd: int) -> str:
        from src.platform.linux_x11 import get_default_x11_backend

        if not hwnd:
            return ""
        res_name, res_class = get_default_x11_backend().get_window_class(int(hwnd))
        return res_class or res_name

    @staticmethod
    def GetClientRect(hwnd: int) -> tuple[int, int, int, int]:
        from src.platform.linux_x11 import get_default_x11_backend

        if not hwnd:
            return (0, 0, 0, 0)
        wid = int(hwnd)
        x11 = get_default_x11_backend()
        with suppress(Exception):
            from src.platform.linux_wine_bridge import resolve_wine_bridge_for_window

            bridge = resolve_wine_bridge_for_window(wid, x11=x11)
            if bridge is not None:
                rect = bridge.get_client_rect(wid)
                if rect is not None and rect[2] > 0 and rect[3] > 0:
                    return (0, 0, rect[2], rect[3])
        return x11.get_client_rect(wid)

    @staticmethod
    def ClientToScreen(hwnd: int, point: tuple[int, int]) -> tuple[int, int]:
        from src.platform.linux_x11 import get_default_x11_backend

        if not hwnd:
            return (int(point[0]), int(point[1]))
        wid = int(hwnd)
        x11 = get_default_x11_backend()
        with suppress(Exception):
            from src.platform.linux_wine_bridge import resolve_wine_bridge_for_window

            bridge = resolve_wine_bridge_for_window(wid, x11=x11)
            if bridge is not None:
                rect = bridge.get_client_rect(wid)
                if rect is not None and rect[2] > 0 and rect[3] > 0:
                    return (rect[0] + int(point[0]), rect[1] + int(point[1]))
        return x11.client_to_screen(wid, (int(point[0]), int(point[1])))

    @staticmethod
    def ScreenToClient(hwnd: int, point: tuple[int, int]) -> tuple[int, int]:
        from src.platform.linux_x11 import get_default_x11_backend

        if not hwnd:
            return (int(point[0]), int(point[1]))
        wid = int(hwnd)
        x11 = get_default_x11_backend()
        with suppress(Exception):
            from src.platform.linux_wine_bridge import resolve_wine_bridge_for_window

            bridge = resolve_wine_bridge_for_window(wid, x11=x11)
            if bridge is not None:
                rect = bridge.get_client_rect(wid)
                if rect is not None and rect[2] > 0 and rect[3] > 0:
                    return (int(point[0]) - rect[0], int(point[1]) - rect[1])
        return x11.screen_to_client(wid, (int(point[0]), int(point[1])))

    @staticmethod
    def GetWindowRect(hwnd: int) -> tuple[int, int, int, int]:
        from src.platform.linux_x11 import get_default_x11_backend

        if not hwnd:
            return (0, 0, 0, 0)
        x, y, ww, wh, _, _, _ = get_default_x11_backend().get_window_bounds(int(hwnd))
        return (x, y, x + ww, y + wh)

    @staticmethod
    def EnumChildWindows(parent_hwnd: int, callback, extra) -> None:
        from src.platform.linux_x11 import get_default_x11_backend

        if not parent_hwnd:
            return
        for child in get_default_x11_backend().get_child_windows(int(parent_hwnd)):
            if callback(child, extra) is False:
                break

    @staticmethod
    def SetWindowPos(hwnd: int, _insert_after: int, _x: int, _y: int, cx: int, cy: int, _flags: int) -> bool:
        from src.platform.linux_x11 import get_default_x11_backend

        if not hwnd or cx <= 0 or cy <= 0:
            return False
        return get_default_x11_backend().resize_window(int(hwnd), int(cx), int(cy))


class _LinuxWin32ConProxy:
    """模块局部 win32con 常量集合，不注入 sys.modules。"""

    SWP_NOMOVE = 0x0002
    SWP_NOZORDER = 0x0004
    SWP_NOACTIVATE = 0x0010
    SW_SHOWNOACTIVATE = 4
    SW_SHOW = 5
    SW_RESTORE = 9


def _linux_get_crop_point(
    frame_width: int, frame_height: int, target_width: int, target_height: int
) -> tuple[int, int]:
    x = round((frame_width - target_width) / 2)
    y = (frame_height - target_height) - x
    return x, y


_LINUX_BITBLT_PROXY = SimpleNamespace(render_full=False)
_LINUX_BITBLT_UTILS_PROXY = SimpleNamespace(
    clean_up_bitblt=lambda _ctx: None,
    composite_hwnds=lambda frame, *_args, **_kwargs: frame,
    get_crop_point=_linux_get_crop_point,
)


class _PackageAttrOverrideProxy:
    """包装已加载包对象，仅为单个模块覆写特定子属性（如 bitblt）。"""

    def __init__(self, target_module, overrides: dict[str, object]):
        self._target = target_module
        self._overrides = overrides

    def __getattr__(self, name: str):
        if name in self._overrides:
            return self._overrides[name]
        return getattr(self._target, name)


class _NoopPynputListener:
    def __init__(self, *args, **kwargs):
        pass

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass


_LINUX_PYNPUT_FALLBACK = SimpleNamespace(
    mouse=SimpleNamespace(
        Listener=_NoopPynputListener,
        Button=SimpleNamespace(left="left", right="right", middle="middle"),
    ),
    keyboard=SimpleNamespace(Listener=_NoopPynputListener),
)


def _make_scoped_import(fullname: str):
    real_import = builtins.__import__
    default_hotkeys = (
        _RUN_BAR_DEFAULT_HOTKEYS
        if fullname == "ok.ui.qt.shell.run_bar"
        else (_DIAGNOSIS_DEFAULT_HOTKEYS if fullname == "ok.ui.qt.debug.diagnosis_page" else frozenset())
    )
    ctypes_proxy = _LinuxCtypesProxy(default_hotkey_ids=default_hotkeys)
    win32api_proxy = _LinuxWin32ApiProxy()
    win32gui_proxy = _LinuxWin32GuiProxy()
    win32con_proxy = _LinuxWin32ConProxy()

    def _scoped_import(name, globals_=None, locals_=None, fromlist=(), level=0):
        if level == 0:
            if name == "ctypes":
                return ctypes_proxy
            if name == "win32api":
                return win32api_proxy
            if name == "win32gui":
                return win32gui_proxy
            if name == "win32con":
                return win32con_proxy
            if fullname == "ok.device.capture_methods.windows_graphics":
                if name == "ok.device.capture_methods" and fromlist and "bitblt" in fromlist:
                    pkg = real_import(name, globals_, locals_, (), level)
                    return _PackageAttrOverrideProxy(pkg, {"bitblt": _LINUX_BITBLT_PROXY})
                if name == "ok.device.capture_methods.bitblt_utils":
                    return _LINUX_BITBLT_UTILS_PROXY
            if fullname == "ok.ui.qt.tasks.RecordScript" and name == "pynput":
                try:
                    return real_import(name, globals_, locals_, fromlist, level)
                except Exception as exc:
                    logger.warning(f"RecordScript pynput fallback activated (no X11 display): {exc}")
                    return _LINUX_PYNPUT_FALLBACK
        return real_import(name, globals_, locals_, fromlist, level)

    return _scoped_import


class _OkLinuxLoader(importlib.abc.Loader):
    def __init__(self, fullname: str, origin: str, orig_loader):
        self.fullname = fullname
        self.origin = origin
        self.orig_loader = orig_loader

    def create_module(self, spec):
        return None

    def exec_module(self, module) -> None:
        code = None
        if hasattr(self.orig_loader, "get_code"):
            code = self.orig_loader.get_code(self.fullname)
        if code is None:
            with open(self.origin, encoding="utf-8") as fh:
                source = fh.read()
            code = compile(source, self.origin, "exec")
        scoped_builtins = dict(builtins.__dict__)
        scoped_builtins["__import__"] = _make_scoped_import(self.fullname)
        module.__dict__["__builtins__"] = scoped_builtins
        exec(code, module.__dict__)


class _LinuxScreenshotEnviron:
    """仅在 ok.core.screenshot 模块内提供 WINDIR 只读兜底，不修改全局 os.environ。"""

    def __getitem__(self, key: str) -> str:
        if key == "WINDIR" and key not in os.environ:
            return "/usr/share/fonts"
        return os.environ[key]

    def get(self, key: str, default=None):
        if key == "WINDIR" and key not in os.environ:
            return "/usr/share/fonts"
        return os.environ.get(key, default)

    def __contains__(self, key: object) -> bool:
        return key == "WINDIR" or key in os.environ

    def __getattr__(self, name: str):
        return getattr(os.environ, name)


class _LinuxScreenshotOsProxy:
    """仅在 ok.core.screenshot 模块内包装 os.environ，其余属性透传标准 os。"""

    environ = _LinuxScreenshotEnviron()

    def __getattr__(self, name: str):
        return getattr(os, name)


def _linux_find_screenshot_font(_filenames, _directory) -> str:
    from PIL import ImageFont

    from src.patches.screenshot_sidecar import find_linux_font_path

    font_path = find_linux_font_path()
    if not font_path:
        return ""
    try:
        ImageFont.truetype(font_path, 30)
    except OSError:
        return ""
    return font_path


def _patch_screenshot_module(screenshot_mod) -> None:
    if getattr(screenshot_mod, "_ok_ap_linux_screenshot_patched", False):
        return
    screenshot_mod.os = _LinuxScreenshotOsProxy()
    screenshot_mod.find_first_existing_file = _linux_find_screenshot_font
    screenshot_mod._ok_ap_linux_screenshot_patched = True


def _patch_main_window_module(main_window_mod) -> None:
    main_window_cls = getattr(main_window_mod, "MainWindow", None)
    if main_window_cls is None or getattr(main_window_cls, "_ok_ap_linux_accent_patched", False):
        return
    main_window_cls._system_accent = lambda self, color_type_name="Accent": None
    main_window_cls._get_dwm_accent_color = staticmethod(lambda: None)
    main_window_cls._ok_ap_linux_accent_patched = True


_POST_EXEC_OK_HOOKS = {
    "ok.core.screenshot": _patch_screenshot_module,
    "ok.ui.qt.MainWindow": _patch_main_window_module,
}


class _OkLinuxPostExecLoader(importlib.abc.Loader):
    """在原加载器执行完成后立即应用模块级 Linux 补丁，不提前触发 Qt/PIL 导入。"""

    def __init__(self, orig_loader, post_hook):
        self.orig_loader = orig_loader
        self.post_hook = post_hook

    def create_module(self, spec):
        if hasattr(self.orig_loader, "create_module"):
            return self.orig_loader.create_module(spec)
        return None

    def exec_module(self, module) -> None:
        self.orig_loader.exec_module(module)
        self.post_hook(module)

    def __getattr__(self, name: str):
        return getattr(self.orig_loader, name)


class _OkLinuxMetaPathFinder(importlib.abc.MetaPathFinder):
    """定向拦截 ok-script 模块并注入模块局部 Linux 适配对象（见 docs/INTERFACE_LINUX.md §1.1）。"""

    def find_spec(self, fullname: str, path, target=None):
        is_intercepted = fullname in _INTERCEPTED_OK_MODULES
        post_hook = _POST_EXEC_OK_HOOKS.get(fullname)
        if not is_intercepted and post_hook is None:
            return None
        for finder in list(sys.meta_path):
            if finder is self:
                continue
            find_spec = getattr(finder, "find_spec", None)
            if find_spec is None:
                continue
            spec = find_spec(fullname, path, target)
            if spec is not None and spec.origin and spec.origin.endswith(".py"):
                if is_intercepted:
                    spec.loader = _OkLinuxLoader(fullname, spec.origin, spec.loader)
                elif post_hook is not None and spec.loader is not None:
                    spec.loader = _OkLinuxPostExecLoader(spec.loader, post_hook)
                return spec
        return None


def _get_linux_window_backend():
    from src.platform.linux_ok_backend import LinuxWindowBackend

    return LinuxWindowBackend


def _linux_is_admin() -> bool:
    """见 docs/INTERFACE_LINUX.md §1.1。"""
    return True


def _normalize_match_path(path: str) -> str:
    return path.replace("\\", "/").strip().lower()


def _is_windows_style_path(path: str) -> bool:
    return (len(path) >= 3 and path[1] == ":" and path[2] in ("\\", "/")) or "\\" in path


def _linux_kill_exe(relative_path=None, abs_path=None) -> None:
    """Linux 下同时按 /proc/<pid>/exe 与 /proc/<pid>/cmdline 匹配并终止进程（见 docs/INTERFACE_LINUX.md §1.1）。"""
    from src.platform.linux_x11 import _read_proc_info, process_exe_candidates

    if not abs_path and not relative_path:
        logger.warning("Both relative_path and abs_path are None. No processes will be killed.")
        return

    current_pid = os.getpid()
    parent_pid = os.getppid()

    if abs_path:
        raw_target = str(abs_path)
        win_style = _is_windows_style_path(raw_target)
        norm_target = _normalize_match_path(raw_target)
        posix_target = os.path.normcase(os.path.realpath(os.path.abspath(raw_target))) if not win_style else ""
        posix_abs = os.path.normcase(os.path.abspath(raw_target)) if not win_style else ""
    else:
        raw_target = str(relative_path)
        win_style = _is_windows_style_path(raw_target)
        norm_target = _normalize_match_path(raw_target)
        posix_target = os.path.normcase(os.path.abspath(raw_target))
        posix_abs = posix_target

    try:
        entries = os.listdir("/proc")
    except OSError as exc:
        logger.error(f"_linux_kill_exe cannot list /proc: {exc}")
        return

    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        if pid in (current_pid, parent_pid):
            continue
        try:
            args, exe_path, _comm = _read_proc_info(pid)
            _basename, full_path, cmdline_str = process_exe_candidates(pid)
        except Exception:
            continue

        matched = False
        exe_norm = _normalize_match_path(exe_path) if exe_path else ""
        exe_real = os.path.normcase(os.path.realpath(exe_path)) if exe_path else ""
        full_norm = _normalize_match_path(full_path) if full_path else ""
        cmd_norm = _normalize_match_path(cmdline_str) if cmdline_str else ""

        if abs_path:
            if win_style:
                matched = full_norm == norm_target or norm_target in cmd_norm
            else:
                matched = (
                    exe_real == posix_target
                    or exe_norm == posix_abs
                    or full_norm == norm_target
                    or any(
                        _normalize_match_path(arg) == norm_target
                        or (arg.startswith("/") and os.path.normcase(os.path.realpath(arg)) == posix_target)
                        for arg in args
                    )
                )
        else:
            matched = bool(
                (exe_path and os.path.normcase(os.path.normpath(exe_path)).startswith(posix_target))
                or (
                    norm_target
                    and (full_norm.endswith(norm_target) or norm_target in cmd_norm or posix_target in cmd_norm)
                )
            )

        if matched:
            with suppress(ProcessLookupError, PermissionError, OSError):
                logger.info(f"Killing Linux process pid={pid} matching {raw_target}")
                os.kill(pid, getattr(signal, "SIGKILL", 9))


class _ExitEventProxy:
    """兼容传入普通 threading.Event 的 DeviceManager 构造调用。"""

    def __init__(self, raw_event: threading.Event | None):
        self._event = raw_event if raw_event is not None else threading.Event()
        self._lock = threading.Lock()
        self._to_stops: set = set()

    def is_set(self) -> bool:
        return self._event.is_set()

    def wait(self, timeout: float | None = None) -> bool:
        return self._event.wait(timeout)

    def clear(self) -> None:
        self._event.clear()

    def set(self) -> None:
        self._event.set()
        with self._lock:
            stops = tuple(self._to_stops)
        for item in stops:
            with suppress(Exception):
                item.stop()

    def bind_stop(self, to_stop) -> None:
        with self._lock:
            if self._event.is_set():
                stop_now = True
            else:
                self._to_stops.add(to_stop)
                stop_now = False
        if stop_now:
            with suppress(Exception):
                to_stop.stop()

    def unbind_stop(self, to_stop) -> None:
        with self._lock:
            self._to_stops.discard(to_stop)

    def bind_queue(self, _queue) -> None:
        pass

    def bind_condition(self, _condition) -> None:
        pass


def _patch_ok_framework() -> None:
    import importlib

    import ok.core.start_controller as start_controller
    import ok.device.capture as ok_capture
    import ok.device.capture_methods as ok_capture_methods
    import ok.device.DeviceManager as dm_module
    import ok.util.process as ok_process
    import ok.util.window as ok_window

    from src.platform.linux_ok_backend import (
        LinuxHwndWindow,
        LinuxWindowBackend,
        linux_update_capture_method,
    )

    # 1. ok.util.window._native_backend -> LinuxWindowBackend
    ok_window._native_backend = _get_linux_window_backend  # ty: ignore[invalid-assignment]  # runtime monkey-patch

    # 加载经由 meta_path 拦截器适配的 browser / windows_graphics 模块
    browser_mod = importlib.import_module("ok.device.capture_methods.browser")
    wg_mod = importlib.import_module("ok.device.capture_methods.windows_graphics")

    # 2 & 3. 绑定 capture_methods / capture / DeviceManager / start_controller 引用
    ok_capture_methods.HwndWindow = LinuxHwndWindow
    ok_capture_methods.BrowserCaptureMethod = browser_mod.BrowserCaptureMethod
    ok_capture_methods.BrowserWindowAdapter = browser_mod.BrowserWindowAdapter
    ok_capture_methods.BrowserWGC = browser_mod.BrowserWGC
    ok_capture_methods.WindowsGraphicsCaptureMethod = wg_mod.WindowsGraphicsCaptureMethod
    ok_capture_methods.update_capture_method = linux_update_capture_method

    ok_capture.HwndWindow = LinuxHwndWindow
    ok_capture.BrowserCaptureMethod = browser_mod.BrowserCaptureMethod
    ok_capture.BrowserWindowAdapter = browser_mod.BrowserWindowAdapter
    ok_capture.BrowserWGC = browser_mod.BrowserWGC
    ok_capture.WindowsGraphicsCaptureMethod = wg_mod.WindowsGraphicsCaptureMethod
    ok_capture.update_capture_method = linux_update_capture_method

    dm_module.HwndWindow = LinuxHwndWindow
    dm_module.BrowserCaptureMethod = browser_mod.BrowserCaptureMethod
    dm_module.BrowserWindowAdapter = browser_mod.BrowserWindowAdapter  # ty: ignore[missing-attribute]  # runtime monkey-patch
    dm_module.update_capture_method = linux_update_capture_method
    dm_module.find_hwnd = LinuxWindowBackend.find_hwnd
    dm_module.windows_graphics_available = LinuxWindowBackend.windows_graphics_available
    dm_module._running_in_child_session = lambda: False  # ty: ignore[invalid-assignment]  # runtime monkey-patch

    # 4. DeviceManager.__init__ 保留 app_config["windows"] 且强制关闭 child_session
    if not getattr(dm_module.DeviceManager.__init__, "_ok_ap_linux_patched", False):
        orig_dm_init = dm_module.DeviceManager.__init__
        dm_init_lock = threading.Lock()

        def _linux_dm_init(self, app_config, exit_event=None, global_config=None):
            patched_config = dict(app_config) if isinstance(app_config, dict) else app_config
            if isinstance(patched_config, dict) and "child_session" in patched_config:
                patched_config["child_session"] = None
            adapted_exit = (
                exit_event
                if (exit_event is not None and hasattr(exit_event, "bind_stop"))
                else _ExitEventProxy(exit_event)
            )
            with dm_init_lock:
                prev_is_windows = dm_module.IS_WINDOWS
                dm_module.IS_WINDOWS = True
                try:
                    orig_dm_init(self, patched_config, exit_event=adapted_exit, global_config=global_config)
                finally:
                    dm_module.IS_WINDOWS = prev_is_windows
            self.child_session_config = None
            self.in_child_session = False

        _linux_dm_init._ok_ap_linux_patched = True  # ty: ignore[missing-attribute]  # patch guard flag
        dm_module.DeviceManager.__init__ = _linux_dm_init  # type: ignore[method-assign]

        orig_dm_close = dm_module.DeviceManager.close

        def _linux_dm_close(self):
            try:
                orig_dm_close(self)
            finally:
                handler = getattr(self, "handler", None)
                if handler is not None and hasattr(handler, "stop"):
                    with suppress(Exception):
                        handler.stop()

        dm_module.DeviceManager.close = _linux_dm_close  # type: ignore[method-assign]

    # 5. ok.core.start_controller.is_admin -> True
    start_controller.is_admin = _linux_is_admin  # ty: ignore[invalid-assignment]  # runtime monkey-patch
    start_controller.BrowserCaptureMethod = browser_mod.BrowserCaptureMethod

    # 6. ok.util.process.kill_exe -> Linux /proc exe+cmdline 实现
    ok_process.kill_exe = _linux_kill_exe  # ty: ignore[invalid-assignment]  # runtime monkey-patch
    dm_module.kill_exe = _linux_kill_exe  # ty: ignore[invalid-assignment]  # runtime monkey-patch

    # 7. 若 ok.core.screenshot / ok.ui.qt.MainWindow 已提前加载，立即补齐 Linux 补丁
    for mod_name, hook in _POST_EXEC_OK_HOOKS.items():
        loaded_mod = sys.modules.get(mod_name)
        if loaded_mod is not None:
            hook(loaded_mod)


def install_linux_patch() -> bool:
    """见 docs/INTERFACE_LINUX.md §1.1。"""
    global _INSTALLED
    if not IS_LINUX:
        return False

    with _PATCH_LOCK:
        if _INSTALLED:
            return True

        if not any(isinstance(f, _OkLinuxMetaPathFinder) for f in sys.meta_path):
            sys.meta_path.insert(0, _OkLinuxMetaPathFinder())

        _patch_ok_framework()
        _INSTALLED = True
        logger.info("Linux compatibility patch installed")
        return True


__all__ = ["install_linux_patch"]
