"""见 docs/INTERFACE_LINUX.md §1.3 与 §3.1。"""

from __future__ import annotations

import ctypes
import glob
import os
import re
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

import numpy as np

from src.platform import config as platform_config
from src.platform import get_logger

logger = get_logger(__name__)

# X11 / SysV IPC constants
_ANY_PROPERTY_TYPE = 0
_PROP_MODE_REPLACE = 0
_CURRENT_TIME = 0
_REVERT_TO_PARENT = 2
_IS_VIEWABLE = 2
_ICONIC_STATE = 3
_Z_PIXMAP = 2
_ALL_PLANES = 0xFFFFFFFFFFFFFFFF
_CLIENT_MESSAGE = 33
_SUBSTRUCTURE_REDIRECT_MASK = 1 << 20
_SUBSTRUCTURE_NOTIFY_MASK = 1 << 19
_XA_ATOM = 4
_XA_CARDINAL = 6
_XA_STRING = 31
_XA_WINDOW = 33
_MWM_HINTS_DECORATIONS = 1 << 1

_IPC_PRIVATE = 0
_IPC_CREAT = 0o1000
_IPC_RMID = 0


class _XWindowAttributes(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("border_width", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("visual", ctypes.c_void_p),
        ("root", ctypes.c_ulong),
        ("c_class", ctypes.c_int),
        ("bit_gravity", ctypes.c_int),
        ("win_gravity", ctypes.c_int),
        ("backing_store", ctypes.c_int),
        ("backing_planes", ctypes.c_ulong),
        ("backing_pixel", ctypes.c_ulong),
        ("save_under", ctypes.c_int),
        ("colormap", ctypes.c_ulong),
        ("map_installed", ctypes.c_int),
        ("map_state", ctypes.c_int),
        ("all_event_masks", ctypes.c_long),
        ("your_event_mask", ctypes.c_long),
        ("do_not_propagate_mask", ctypes.c_long),
        ("override_redirect", ctypes.c_int),
        ("screen", ctypes.c_void_p),
    ]


class _XImageFuncs(ctypes.Structure):
    _fields_ = [
        ("create_image", ctypes.c_void_p),
        ("destroy_image", ctypes.c_void_p),
        ("get_pixel", ctypes.c_void_p),
        ("put_pixel", ctypes.c_void_p),
        ("sub_image", ctypes.c_void_p),
        ("add_pixel", ctypes.c_void_p),
    ]


class _XImage(ctypes.Structure):
    _fields_ = [
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("xoffset", ctypes.c_int),
        ("format", ctypes.c_int),
        ("data", ctypes.c_void_p),
        ("byte_order", ctypes.c_int),
        ("bitmap_unit", ctypes.c_int),
        ("bitmap_bit_order", ctypes.c_int),
        ("bitmap_pad", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("bytes_per_line", ctypes.c_int),
        ("bits_per_pixel", ctypes.c_int),
        ("red_mask", ctypes.c_ulong),
        ("green_mask", ctypes.c_ulong),
        ("blue_mask", ctypes.c_ulong),
        ("obdata", ctypes.c_void_p),
        ("f", _XImageFuncs),
    ]


class _XShmSegmentInfo(ctypes.Structure):
    _fields_ = [
        ("shmseg", ctypes.c_ulong),
        ("shmid", ctypes.c_int),
        ("shmaddr", ctypes.c_void_p),
        ("readOnly", ctypes.c_int),
    ]


class _XClassHint(ctypes.Structure):
    _fields_ = [
        ("res_name", ctypes.c_void_p),
        ("res_class", ctypes.c_void_p),
    ]


class _XErrorEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("resourceid", ctypes.c_ulong),
        ("serial", ctypes.c_ulong),
        ("error_code", ctypes.c_ubyte),
        ("request_code", ctypes.c_ubyte),
        ("minor_code", ctypes.c_ubyte),
    ]


class _XClientMessageData(ctypes.Union):
    _fields_ = [
        ("b", ctypes.c_char * 20),
        ("s", ctypes.c_short * 10),
        ("l", ctypes.c_long * 5),
    ]


class _XClientMessageEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong),
        ("message_type", ctypes.c_ulong),
        ("format", ctypes.c_int),
        ("data", _XClientMessageData),
    ]


class _XEvent(ctypes.Union):
    _fields_ = [
        ("type", ctypes.c_int),
        ("xclient", _XClientMessageEvent),
        ("pad", ctypes.c_long * 24),
    ]


class _XRRMonitorInfo(ctypes.Structure):
    _fields_ = [
        ("name", ctypes.c_ulong),
        ("primary", ctypes.c_int),
        ("automatic", ctypes.c_int),
        ("noutput", ctypes.c_int),
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("mwidth", ctypes.c_int),
        ("mheight", ctypes.c_int),
        ("outputs", ctypes.POINTER(ctypes.c_ulong)),
    ]


_XErrorHandlerType = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(_XErrorEvent))

_LIBS_LOCK = threading.Lock()
_LIBS: _X11Libs | None = None
_ERROR_LOCK = threading.Lock()
_LAST_X_ERROR_CODE: int = 0
_ERROR_HANDLER_CB = None


def _x_error_handler(_dpy: int, err_ptr) -> int:
    global _LAST_X_ERROR_CODE
    if err_ptr:
        _LAST_X_ERROR_CODE = int(err_ptr.contents.error_code)
    return 0


class _X11Libs:
    def __init__(self) -> None:
        global _ERROR_HANDLER_CB
        self.x11 = ctypes.CDLL("libX11.so.6")
        self.libc = ctypes.CDLL("libc.so.6")
        try:
            self.xext: ctypes.CDLL | None = ctypes.CDLL("libXext.so.6")
        except OSError:
            self.xext = None
        try:
            self.xtst: ctypes.CDLL | None = ctypes.CDLL("libXtst.so.6")
        except OSError:
            self.xtst = None
        try:
            self.xrandr: ctypes.CDLL | None = ctypes.CDLL("libXrandr.so.2")
        except OSError:
            self.xrandr = None

        self._bind_x11()
        self._bind_libc()
        if self.xext is not None:
            self._bind_xext()
        if self.xtst is not None:
            self._bind_xtst()
        if self.xrandr is not None:
            self._bind_xrandr()

        self.x11.XInitThreads()
        _ERROR_HANDLER_CB = _XErrorHandlerType(_x_error_handler)
        self.x11.XSetErrorHandler(_ERROR_HANDLER_CB)

    def _bind_x11(self) -> None:
        x = self.x11
        vp = ctypes.c_void_p
        ul = ctypes.c_ulong
        ci = ctypes.c_int
        cui = ctypes.c_uint
        cl = ctypes.c_long
        cp = ctypes.c_char_p

        x.XInitThreads.argtypes = []
        x.XInitThreads.restype = ci

        x.XSetErrorHandler.argtypes = [_XErrorHandlerType]
        x.XSetErrorHandler.restype = vp

        x.XOpenDisplay.argtypes = [cp]
        x.XOpenDisplay.restype = vp

        x.XCloseDisplay.argtypes = [vp]
        x.XCloseDisplay.restype = ci

        x.XDefaultScreen.argtypes = [vp]
        x.XDefaultScreen.restype = ci

        x.XRootWindow.argtypes = [vp, ci]
        x.XRootWindow.restype = ul

        x.XDisplayWidth.argtypes = [vp, ci]
        x.XDisplayWidth.restype = ci

        x.XDisplayHeight.argtypes = [vp, ci]
        x.XDisplayHeight.restype = ci

        x.XDefaultVisual.argtypes = [vp, ci]
        x.XDefaultVisual.restype = vp

        x.XDefaultDepth.argtypes = [vp, ci]
        x.XDefaultDepth.restype = ci

        x.XInternAtom.argtypes = [vp, cp, ci]
        x.XInternAtom.restype = ul

        x.XGetWindowProperty.argtypes = [
            vp,
            ul,
            ul,
            cl,
            cl,
            ci,
            ul,
            ctypes.POINTER(ul),
            ctypes.POINTER(ci),
            ctypes.POINTER(ul),
            ctypes.POINTER(ul),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        x.XGetWindowProperty.restype = ci

        x.XChangeProperty.argtypes = [vp, ul, ul, ul, ci, ci, vp, ci]
        x.XChangeProperty.restype = ci

        x.XFree.argtypes = [vp]
        x.XFree.restype = ci

        x.XFlush.argtypes = [vp]
        x.XFlush.restype = ci

        x.XSync.argtypes = [vp, ci]
        x.XSync.restype = ci

        x.XGetWindowAttributes.argtypes = [vp, ul, ctypes.POINTER(_XWindowAttributes)]
        x.XGetWindowAttributes.restype = ci

        x.XQueryTree.argtypes = [
            vp,
            ul,
            ctypes.POINTER(ul),
            ctypes.POINTER(ul),
            ctypes.POINTER(ctypes.POINTER(ul)),
            ctypes.POINTER(cui),
        ]
        x.XQueryTree.restype = ci

        x.XTranslateCoordinates.argtypes = [
            vp,
            ul,
            ul,
            ci,
            ci,
            ctypes.POINTER(ci),
            ctypes.POINTER(ci),
            ctypes.POINTER(ul),
        ]
        x.XTranslateCoordinates.restype = ci

        x.XGetClassHint.argtypes = [vp, ul, ctypes.POINTER(_XClassHint)]
        x.XGetClassHint.restype = ci

        x.XGetInputFocus.argtypes = [vp, ctypes.POINTER(ul), ctypes.POINTER(ci)]
        x.XGetInputFocus.restype = ci

        x.XSetInputFocus.argtypes = [vp, ul, ci, ul]
        x.XSetInputFocus.restype = ci

        x.XMapWindow.argtypes = [vp, ul]
        x.XMapWindow.restype = ci

        x.XMapRaised.argtypes = [vp, ul]
        x.XMapRaised.restype = ci

        x.XResizeWindow.argtypes = [vp, ul, cui, cui]
        x.XResizeWindow.restype = ci

        x.XSendEvent.argtypes = [vp, ul, ci, cl, ctypes.POINTER(_XEvent)]
        x.XSendEvent.restype = ci

        x.XQueryPointer.argtypes = [
            vp,
            ul,
            ctypes.POINTER(ul),
            ctypes.POINTER(ul),
            ctypes.POINTER(ci),
            ctypes.POINTER(ci),
            ctypes.POINTER(ci),
            ctypes.POINTER(ci),
            ctypes.POINTER(cui),
        ]
        x.XQueryPointer.restype = ci

        x.XGetImage.argtypes = [vp, ul, ci, ci, cui, cui, ul, ci]
        x.XGetImage.restype = ctypes.POINTER(_XImage)

        x.XDestroyImage.argtypes = [ctypes.POINTER(_XImage)]
        x.XDestroyImage.restype = ci

        x.XStringToKeysym.argtypes = [cp]
        x.XStringToKeysym.restype = ul

        x.XKeysymToKeycode.argtypes = [vp, ul]
        x.XKeysymToKeycode.restype = ctypes.c_ubyte

    def _bind_libc(self) -> None:
        c = self.libc
        c.shmget.argtypes = [ctypes.c_int, ctypes.c_size_t, ctypes.c_int]
        c.shmget.restype = ctypes.c_int

        c.shmat.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
        c.shmat.restype = ctypes.c_void_p

        c.shmdt.argtypes = [ctypes.c_void_p]
        c.shmdt.restype = ctypes.c_int

        c.shmctl.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        c.shmctl.restype = ctypes.c_int

    def _bind_xext(self) -> None:
        e = self.xext
        assert e is not None
        vp = ctypes.c_void_p
        ul = ctypes.c_ulong
        ci = ctypes.c_int
        cui = ctypes.c_uint

        e.XShmQueryExtension.argtypes = [vp]
        e.XShmQueryExtension.restype = ci

        e.XShmCreateImage.argtypes = [
            vp,
            vp,
            cui,
            ci,
            vp,
            ctypes.POINTER(_XShmSegmentInfo),
            cui,
            cui,
        ]
        e.XShmCreateImage.restype = ctypes.POINTER(_XImage)

        e.XShmAttach.argtypes = [vp, ctypes.POINTER(_XShmSegmentInfo)]
        e.XShmAttach.restype = ci

        e.XShmDetach.argtypes = [vp, ctypes.POINTER(_XShmSegmentInfo)]
        e.XShmDetach.restype = ci

        e.XShmGetImage.argtypes = [vp, ul, ctypes.POINTER(_XImage), ci, ci, ul]
        e.XShmGetImage.restype = ci

    def _bind_xtst(self) -> None:
        t = self.xtst
        assert t is not None
        vp = ctypes.c_void_p
        ci = ctypes.c_int
        cui = ctypes.c_uint
        ul = ctypes.c_ulong

        t.XTestFakeKeyEvent.argtypes = [vp, cui, ci, ul]
        t.XTestFakeKeyEvent.restype = ci

        t.XTestFakeButtonEvent.argtypes = [vp, cui, ci, ul]
        t.XTestFakeButtonEvent.restype = ci

        t.XTestFakeMotionEvent.argtypes = [vp, ci, ci, ci, ul]
        t.XTestFakeMotionEvent.restype = ci

        t.XTestFakeRelativeMotionEvent.argtypes = [vp, ci, ci, ul]
        t.XTestFakeRelativeMotionEvent.restype = ci

    def _bind_xrandr(self) -> None:
        r = self.xrandr
        assert r is not None
        vp = ctypes.c_void_p
        ul = ctypes.c_ulong
        ci = ctypes.c_int

        if hasattr(r, "XRRGetMonitors"):
            r.XRRGetMonitors.argtypes = [vp, ul, ci, ctypes.POINTER(ci)]
            r.XRRGetMonitors.restype = ctypes.POINTER(_XRRMonitorInfo)
        if hasattr(r, "XRRFreeMonitors"):
            r.XRRFreeMonitors.argtypes = [ctypes.POINTER(_XRRMonitorInfo)]
            r.XRRFreeMonitors.restype = None


def _get_libs() -> _X11Libs:
    global _LIBS
    with _LIBS_LOCK:
        if _LIBS is None:
            _LIBS = _X11Libs()
        return _LIBS


@dataclass(frozen=True)
class X11WindowInfo:
    """见 docs/INTERFACE_LINUX.md §3.1。"""

    wid: int
    title: str
    wm_class: tuple[str, str]
    pid: int
    exe_name: str
    exe_full_path: str
    x: int
    y: int
    width: int
    height: int
    visible: bool
    iconic: bool
    is_wine: bool


class HwndInfo(NamedTuple):
    """见 docs/INTERFACE_LINUX.md §1.3。"""

    hwnd: int
    full_path: str
    width: int
    height: int
    x: int
    y: int
    title: str
    class_name: str
    scaling: float


_KEY_TO_KEYSYM: dict[str, str] = {
    "esc": "Escape",
    "escape": "Escape",
    "enter": "Return",
    "return": "Return",
    "space": "space",
    " ": "space",
    "tab": "Tab",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "backspace": "BackSpace",
    "delete": "Delete",
    "home": "Home",
    "end": "End",
    "pageup": "Page_Up",
    "page_up": "Page_Up",
    "pagedown": "Page_Down",
    "page_down": "Page_Down",
    "insert": "Insert",
    "capslock": "Caps_Lock",
    "caps_lock": "Caps_Lock",
    "numlock": "Num_Lock",
    "num_lock": "Num_Lock",
    "scrolllock": "Scroll_Lock",
    "scroll_lock": "Scroll_Lock",
    "pause": "Pause",
    "printscreen": "Print",
    "print_screen": "Print",
    "/": "slash",
    "`": "grave",
    ",": "comma",
    ".": "period",
    "-": "minus",
    "=": "equal",
    "[": "bracketleft",
    "]": "bracketright",
    "\\": "backslash",
    ";": "semicolon",
    "'": "apostrophe",
    "num*": "KP_Multiply",
    "num+": "KP_Add",
    "num-": "KP_Subtract",
    "num.": "KP_Decimal",
    "num/": "KP_Divide",
    "alt": "Alt_L",
    "lalt": "Alt_L",
    "alt_l": "Alt_L",
    "ralt": "Alt_R",
    "alt_r": "Alt_R",
    "alt_gr": "Alt_R",
    "ctrl": "Control_L",
    "control": "Control_L",
    "lctrl": "Control_L",
    "lcontrol": "Control_L",
    "ctrl_l": "Control_L",
    "rctrl": "Control_R",
    "rcontrol": "Control_R",
    "ctrl_r": "Control_R",
    "shift": "Shift_L",
    "lshift": "Shift_L",
    "shift_l": "Shift_L",
    "rshift": "Shift_R",
    "shift_r": "Shift_R",
}
for _ch in "abcdefghijklmnopqrstuvwxyz0123456789":
    _KEY_TO_KEYSYM[_ch] = _ch
for _d in range(10):
    _KEY_TO_KEYSYM[f"num{_d}"] = f"KP_{_d}"
for _n in range(1, 25):
    _KEY_TO_KEYSYM[f"f{_n}"] = f"F{_n}"

_WINE_HELPER_EXES = frozenset({"wine.exe", "wine64.exe", "start.exe", "cmd.exe", "conhost.exe", "explorer.exe"})
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")


def resolve_x11_env(display_name: str | None = None) -> tuple[str, str | None]:
    """见 docs/INTERFACE_LINUX.md §1.3。"""
    display = display_name or os.environ.get("DISPLAY") or ":0"
    xauth = os.environ.get("XAUTHORITY") or None
    if xauth:
        return display, xauth

    getuid = getattr(os, "getuid", None)
    uid = getuid() if getuid is not None else 0
    mutter_candidates = glob.glob(f"/run/user/{uid}/.mutter-Xwaylandauth.*")
    readable_mutter: list[tuple[float, str]] = []
    for path in mutter_candidates:
        try:
            if os.access(path, os.R_OK):
                readable_mutter.append((os.path.getmtime(path), path))
        except OSError:
            continue
    if readable_mutter:
        readable_mutter.sort(reverse=True)
        return display, readable_mutter[0][1]

    home_xauth = Path.home() / ".Xauthority"
    if home_xauth.is_file() and os.access(home_xauth, os.R_OK):
        return display, str(home_xauth)

    return display, None


def _extract_windows_exe(args: list[str]) -> tuple[str, str] | None:
    preferred: list[tuple[str, str]] = []
    fallback: list[tuple[str, str]] = []
    for raw in args:
        token = raw.strip().strip('"').strip("'")
        if not token:
            continue
        if token.lower().endswith(".exe"):
            base = token.replace("\\", "/").rsplit("/", 1)[-1]
            if base:
                target = fallback if base.lower() in _WINE_HELPER_EXES else preferred
                target.append((base, token))
        elif _WINDOWS_DRIVE_RE.match(token):
            base = token.replace("\\", "/").rsplit("/", 1)[-1]
            if base.lower().endswith(".exe"):
                target = fallback if base.lower() in _WINE_HELPER_EXES else preferred
                target.append((base, token))
    if preferred:
        return preferred[0]
    if fallback:
        return fallback[0]
    return None


def _read_proc_info(pid: int) -> tuple[list[str], str, str]:
    if pid <= 0:
        return [], "", ""
    proc_dir = f"/proc/{pid}"
    args: list[str] = []
    exe_path = ""
    comm = ""

    with suppress(OSError):
        raw = Path(f"{proc_dir}/cmdline").read_bytes()
        args = [part.decode("utf-8", errors="replace") for part in raw.split(b"\x00") if part]
    with suppress(OSError):
        exe_path = os.readlink(f"{proc_dir}/exe")
    with suppress(OSError):
        comm = Path(f"{proc_dir}/comm").read_text(encoding="utf-8", errors="replace").strip()

    return args, exe_path, comm


def process_exe_candidates(pid: int) -> tuple[str, str, str]:
    """见 docs/INTERFACE_LINUX.md §1.3。"""
    args, exe_path, comm = _read_proc_info(pid)
    if not args and not exe_path and not comm:
        return "", "", ""

    cmdline_str = " ".join(args)
    win_match = _extract_windows_exe(args)
    if win_match is not None:
        win_base, win_token = win_match
        full_path = win_token if ("\\" in win_token or "/" in win_token) else (exe_path or win_token)
        return win_base, full_path, cmdline_str

    full_path = exe_path or (args[0] if args else "")
    exe_basename = os.path.basename(exe_path) or comm or (os.path.basename(args[0]) if args else "")
    return exe_basename, full_path, cmdline_str


def _is_wine_process(pid: int, args: list[str], exe_path: str, exe_name: str) -> bool:
    if exe_name.lower().endswith(".exe"):
        return True
    lower_exe = exe_path.lower()
    if "wine" in lower_exe or "proton" in lower_exe:
        return True
    return any(_WINDOWS_DRIVE_RE.match(a.strip().strip('"')) for a in args)


def _match_class_pattern(wm_class: tuple[str, str], pattern: object) -> bool:
    if pattern is None:
        return True
    patterns = pattern if isinstance(pattern, (list, tuple, set, frozenset)) else [pattern]
    candidates = [c for c in wm_class if c]
    for pat in patterns:
        if isinstance(pat, str):
            if any(c == pat for c in candidates):
                return True
        elif isinstance(pat, re.Pattern) and any(pat.search(c) for c in candidates):
            return True
    return False


def _is_wine_bypass_class(class_name: object) -> bool:
    if class_name is None:
        return False
    patterns = class_name if isinstance(class_name, (list, tuple, set, frozenset)) else [class_name]
    bypass = platform_config.WINE_BYPASS_CLASS_NAMES
    return any(isinstance(pat, str) and pat in bypass for pat in patterns)


def _match_title(title_pattern: object, window_title: str) -> bool:
    if not title_pattern:
        return True
    if isinstance(title_pattern, re.Pattern):
        return bool(title_pattern.search(window_title))
    if isinstance(title_pattern, str):
        if title_pattern == window_title or title_pattern in window_title:
            return True
        try:
            return bool(re.search(title_pattern, window_title))
        except re.error:
            return False
    return False


def _get_player_id_from_cmdline(args: list[str]) -> int:
    for i, arg in enumerate(args[:-1]):
        if arg == "-v" and args[i + 1].isdigit():
            return int(args[i + 1])
    for i in range(1, len(args)):
        if args[i].isdigit():
            return int(args[i])
    for i in range(1, len(args)):
        match = re.search(r"index=(\d+)", args[i])
        if match is not None:
            return int(match.group(1))
    return 0


class X11Backend:
    """见 docs/INTERFACE_LINUX.md §1.3。"""

    def __init__(self, display_name: str | None = None):
        self._lock = threading.RLock()
        self._libs = _get_libs()
        resolved_display, resolved_xauth = resolve_x11_env(display_name)
        self.display_name = resolved_display
        self.xauthority = resolved_xauth
        self._atoms: dict[str, int] = {}
        self._dpy: int | None = None

        prev_xauth = os.environ.get("XAUTHORITY")
        injected_xauth = False
        if resolved_xauth and not prev_xauth:
            os.environ["XAUTHORITY"] = resolved_xauth
            injected_xauth = True
        try:
            dpy = self._libs.x11.XOpenDisplay(resolved_display.encode("utf-8"))
        finally:
            if injected_xauth:
                os.environ.pop("XAUTHORITY", None)

        if not dpy:
            raise RuntimeError(f"Failed to open X11 display {resolved_display!r}")

        self._dpy = int(dpy)
        self._screen = int(self._libs.x11.XDefaultScreen(self._dpy))
        self._root = int(self._libs.x11.XRootWindow(self._dpy, self._screen))

    @property
    def display(self) -> int:
        if not self._dpy:
            raise RuntimeError("X11Backend is closed")
        return self._dpy

    @property
    def root(self) -> int:
        return self._root

    @property
    def screen(self) -> int:
        return self._screen

    def close(self) -> None:
        with self._lock:
            if self._dpy:
                self._libs.x11.XCloseDisplay(self._dpy)
                self._dpy = None

    def __enter__(self) -> X11Backend:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    @contextmanager
    def _trap_errors(self, *, sync: bool = False):
        global _LAST_X_ERROR_CODE
        with _ERROR_LOCK:
            _LAST_X_ERROR_CODE = 0
            result = [0]
            try:
                yield result
            finally:
                if sync and self._dpy:
                    self._libs.x11.XSync(self._dpy, 0)
                result[0] = _LAST_X_ERROR_CODE

    def _atom(self, name: str) -> int:
        with self._lock:
            atom = self._atoms.get(name)
            if atom is None:
                atom = int(self._libs.x11.XInternAtom(self.display, name.encode("ascii"), 0))
                self._atoms[name] = atom
            return atom

    def _get_property(self, wid: int, prop_atom: int, req_type: int = _ANY_PROPERTY_TYPE) -> tuple[int, int, bytes]:
        with self._lock:
            if not self._dpy or wid <= 0:
                return 0, 0, b""
            actual_type = ctypes.c_ulong(0)
            actual_format = ctypes.c_int(0)
            nitems = ctypes.c_ulong(0)
            bytes_after = ctypes.c_ulong(0)
            data_ptr = ctypes.c_void_p(None)
            with self._trap_errors(sync=False) as err:
                status = self._libs.x11.XGetWindowProperty(
                    self._dpy,
                    wid,
                    prop_atom,
                    0,
                    65536,
                    0,
                    req_type,
                    ctypes.byref(actual_type),
                    ctypes.byref(actual_format),
                    ctypes.byref(nitems),
                    ctypes.byref(bytes_after),
                    ctypes.byref(data_ptr),
                )
            if status != 0 or err[0] != 0 or not data_ptr.value:
                if data_ptr.value:
                    self._libs.x11.XFree(data_ptr)
                return 0, 0, b""
            try:
                fmt = int(actual_format.value)
                count = int(nitems.value)
                if fmt == 8:
                    raw = ctypes.string_at(data_ptr.value, count)
                elif fmt == 16:
                    raw = ctypes.string_at(data_ptr.value, count * ctypes.sizeof(ctypes.c_ushort))
                elif fmt == 32:
                    raw = ctypes.string_at(data_ptr.value, count * ctypes.sizeof(ctypes.c_ulong))
                else:
                    raw = b""
                return int(actual_type.value), fmt, raw
            finally:
                self._libs.x11.XFree(data_ptr)

    def _get_ulong_property(self, wid: int, atom_name: str) -> list[int]:
        _, fmt, raw = self._get_property(wid, self._atom(atom_name))
        if fmt != 32 or not raw:
            return []
        stride = ctypes.sizeof(ctypes.c_ulong)
        count = len(raw) // stride
        arr = (ctypes.c_ulong * count).from_buffer_copy(raw[: count * stride])
        return [int(v) for v in arr]

    def _get_window_attrs(self, wid: int) -> _XWindowAttributes | None:
        with self._lock:
            if not self._dpy or wid <= 0:
                return None
            attrs = _XWindowAttributes()
            with self._trap_errors(sync=True) as err:
                ok = self._libs.x11.XGetWindowAttributes(self._dpy, wid, ctypes.byref(attrs))
            if not ok or err[0] != 0:
                return None
            return attrs

    def screen_size(self) -> tuple[int, int]:
        with self._lock:
            w = int(self._libs.x11.XDisplayWidth(self.display, self._screen))
            h = int(self._libs.x11.XDisplayHeight(self.display, self._screen))
            return w, h

    def get_monitors(self) -> list[tuple[int, int, int, int]]:
        with self._lock:
            if self._libs.xrandr is not None and hasattr(self._libs.xrandr, "XRRGetMonitors"):
                nmon = ctypes.c_int(0)
                with self._trap_errors(sync=False) as err:
                    mons = self._libs.xrandr.XRRGetMonitors(self.display, self._root, 1, ctypes.byref(nmon))
                if err[0] == 0 and mons and nmon.value > 0:
                    try:
                        bounds = [
                            (
                                int(mons[i].x),
                                int(mons[i].y),
                                int(mons[i].x + mons[i].width),
                                int(mons[i].y + mons[i].height),
                            )
                            for i in range(nmon.value)
                            if mons[i].width > 0 and mons[i].height > 0
                        ]
                        if bounds:
                            return bounds
                    finally:
                        self._libs.xrandr.XRRFreeMonitors(mons)
            sw, sh = self.screen_size()
            return [(0, 0, sw, sh)]

    def _query_tree_children(self, wid: int) -> tuple[int, list[int]]:
        with self._lock:
            if not self._dpy or wid <= 0:
                return 0, []
            root_ret = ctypes.c_ulong(0)
            parent_ret = ctypes.c_ulong(0)
            children_ptr = ctypes.POINTER(ctypes.c_ulong)()
            nchildren = ctypes.c_uint(0)
            with self._trap_errors(sync=False) as err:
                ok = self._libs.x11.XQueryTree(
                    self._dpy,
                    wid,
                    ctypes.byref(root_ret),
                    ctypes.byref(parent_ret),
                    ctypes.byref(children_ptr),
                    ctypes.byref(nchildren),
                )
            if not ok or err[0] != 0:
                return 0, []
            try:
                children = [int(children_ptr[i]) for i in range(nchildren.value)] if children_ptr else []
                return int(parent_ret.value), children
            finally:
                if children_ptr:
                    self._libs.x11.XFree(children_ptr)

    def get_child_windows(self, parent_wid: int) -> list[int]:
        found: list[int] = []
        visited: set[int] = {parent_wid}
        stack = [parent_wid]
        while stack:
            current = stack.pop()
            _, children = self._query_tree_children(current)
            for child in children:
                if child not in visited:
                    visited.add(child)
                    found.append(child)
                    stack.append(child)
        return found

    def get_stacking_order(self) -> list[int]:
        stacking = self._get_ulong_property(self._root, "_NET_CLIENT_LIST_STACKING")
        if stacking:
            return list(reversed(stacking))
        _, children = self._query_tree_children(self._root)
        return list(reversed(children))

    def is_window(self, wid: int) -> bool:
        return self._get_window_attrs(wid) is not None

    def is_window_iconic(self, wid: int) -> bool:
        wm_state = self._get_ulong_property(wid, "WM_STATE")
        if wm_state and wm_state[0] == _ICONIC_STATE:
            return True
        net_states = self._get_ulong_property(wid, "_NET_WM_STATE")
        if net_states:
            hidden_atom = self._atom("_NET_WM_STATE_HIDDEN")
            if hidden_atom in net_states:
                return True
        return False

    def is_window_visible(self, wid: int) -> bool:
        attrs = self._get_window_attrs(wid)
        if attrs is None:
            return False
        if attrs.map_state != _IS_VIEWABLE:
            return False
        return not self.is_window_iconic(wid)

    def get_window_title(self, wid: int) -> str:
        _, fmt, raw = self._get_property(wid, self._atom("_NET_WM_NAME"), self._atom("UTF8_STRING"))
        if fmt == 8 and raw:
            return raw.split(b"\x00", 1)[0].decode("utf-8", errors="replace")
        _, fmt, raw = self._get_property(wid, self._atom("_NET_WM_NAME"), _ANY_PROPERTY_TYPE)
        if fmt == 8 and raw:
            return raw.split(b"\x00", 1)[0].decode("utf-8", errors="replace")
        _, fmt, raw = self._get_property(wid, self._atom("WM_NAME"), _ANY_PROPERTY_TYPE)
        if fmt == 8 and raw:
            chunk = raw.split(b"\x00", 1)[0]
            try:
                return chunk.decode("utf-8")
            except UnicodeDecodeError:
                return chunk.decode("latin-1", errors="replace")
        return ""

    def get_window_class(self, wid: int) -> tuple[str, str]:
        with self._lock:
            if not self._dpy or wid <= 0:
                return "", ""
            hint = _XClassHint()
            with self._trap_errors(sync=False) as err:
                ok = self._libs.x11.XGetClassHint(self._dpy, wid, ctypes.byref(hint))
            if not ok or err[0] != 0:
                return "", ""
            res_name = ctypes.string_at(hint.res_name).decode("utf-8", errors="replace") if hint.res_name else ""
            res_class = ctypes.string_at(hint.res_class).decode("utf-8", errors="replace") if hint.res_class else ""
            if hint.res_name:
                self._libs.x11.XFree(hint.res_name)
            if hint.res_class:
                self._libs.x11.XFree(hint.res_class)
            return res_name, res_class

    def get_window_pid(self, wid: int) -> int:
        vals = self._get_ulong_property(wid, "_NET_WM_PID")
        return int(vals[0]) if vals else 0

    def is_wine_window(self, wid: int) -> bool:
        if self._get_ulong_property(wid, "_WINE_HWND_STYLE"):
            return True
        if self._get_ulong_property(wid, "_WINE_HWND_EXSTYLE"):
            return True
        res_name, res_class = self.get_window_class(wid)
        if res_name.lower().endswith(".exe") or res_class.lower().endswith(".exe"):
            return True
        pid = self.get_window_pid(wid)
        if pid > 0:
            args, exe_path, _ = _read_proc_info(pid)
            exe_name, _, _ = process_exe_candidates(pid)
            return _is_wine_process(pid, args, exe_path, exe_name)
        return False

    def client_to_screen(self, wid: int, point: tuple[int, int]) -> tuple[int, int]:
        with self._lock:
            if not self._dpy or wid <= 0:
                return int(point[0]), int(point[1])
            rx = ctypes.c_int(0)
            ry = ctypes.c_int(0)
            child = ctypes.c_ulong(0)
            with self._trap_errors(sync=False) as err:
                ok = self._libs.x11.XTranslateCoordinates(
                    self._dpy,
                    wid,
                    self._root,
                    int(point[0]),
                    int(point[1]),
                    ctypes.byref(rx),
                    ctypes.byref(ry),
                    ctypes.byref(child),
                )
            if not ok or err[0] != 0:
                return int(point[0]), int(point[1])
            return int(rx.value), int(ry.value)

    def screen_to_client(self, wid: int, point: tuple[int, int]) -> tuple[int, int]:
        with self._lock:
            if not self._dpy or wid <= 0:
                return int(point[0]), int(point[1])
            cx = ctypes.c_int(0)
            cy = ctypes.c_int(0)
            child = ctypes.c_ulong(0)
            with self._trap_errors(sync=False) as err:
                ok = self._libs.x11.XTranslateCoordinates(
                    self._dpy,
                    self._root,
                    wid,
                    int(point[0]),
                    int(point[1]),
                    ctypes.byref(cx),
                    ctypes.byref(cy),
                    ctypes.byref(child),
                )
            if not ok or err[0] != 0:
                return int(point[0]), int(point[1])
            return int(cx.value), int(cy.value)

    def get_client_rect(self, wid: int) -> tuple[int, int, int, int]:
        attrs = self._get_window_attrs(wid)
        if attrs is None:
            return 0, 0, 0, 0
        return 0, 0, int(attrs.width), int(attrs.height)

    def _display_scaling(self) -> float:
        for env_key in ("QT_SCALE_FACTOR", "GDK_SCALE"):
            raw = os.environ.get(env_key, "").strip()
            if raw:
                with suppress(ValueError):
                    val = float(raw)
                    if val > 0:
                        return val
        return 1.0

    def get_window_bounds(self, wid: int) -> tuple[int, int, int, int, int, int, float]:
        attrs = self._get_window_attrs(wid)
        if attrs is None or attrs.width <= 0 or attrs.height <= 0:
            return 0, 0, 0, 0, 0, 0, 1.0
        cx, cy = self.client_to_screen(wid, (0, 0))
        client_w = int(attrs.width)
        client_h = int(attrs.height)
        extents = self._get_ulong_property(wid, "_NET_FRAME_EXTENTS")
        if len(extents) >= 4:
            win_w = client_w + int(extents[0]) + int(extents[1])
            win_h = client_h + int(extents[2]) + int(extents[3])
        else:
            win_w = client_w
            win_h = client_h
        return cx, cy, win_w, win_h, client_w, client_h, self._display_scaling()

    def _build_window_info(self, wid: int) -> X11WindowInfo | None:
        attrs = self._get_window_attrs(wid)
        if attrs is None or attrs.c_class == 2:
            return None
        if attrs.width <= 1 or attrs.height <= 1:
            return None
        iconic = self.is_window_iconic(wid)
        visible = attrs.map_state == _IS_VIEWABLE and not iconic
        title = self.get_window_title(wid)
        wm_class = self.get_window_class(wid)
        pid = self.get_window_pid(wid)
        exe_name, exe_full_path, _ = process_exe_candidates(pid) if pid > 0 else ("", "", "")
        x, y = self.client_to_screen(wid, (0, 0))
        is_wine = self.is_wine_window(wid)
        return X11WindowInfo(
            wid=wid,
            title=title,
            wm_class=wm_class,
            pid=pid,
            exe_name=exe_name,
            exe_full_path=exe_full_path,
            x=x,
            y=y,
            width=int(attrs.width),
            height=int(attrs.height),
            visible=visible,
            iconic=iconic,
            is_wine=is_wine,
        )

    def list_windows(self) -> list[X11WindowInfo]:
        seen: set[int] = set()
        ordered_wids: list[int] = []

        for atom_name in ("_NET_CLIENT_LIST_STACKING", "_NET_CLIENT_LIST"):
            for wid in self._get_ulong_property(self._root, atom_name):
                if wid > 0 and wid not in seen:
                    seen.add(wid)
                    ordered_wids.append(wid)

        # Supplement with XQueryTree traversal so newly mapped or WM-less windows are visible.
        queue = list(self._query_tree_children(self._root)[1])
        visited_tree: set[int] = set(queue)
        while queue:
            wid = queue.pop(0)
            if wid not in seen:
                attrs = self._get_window_attrs(wid)
                if attrs is not None and attrs.c_class != 2 and attrs.width > 1 and attrs.height > 1:
                    has_meta = bool(
                        self.get_window_title(wid)
                        or any(self.get_window_class(wid))
                        or self.get_window_pid(wid)
                        or self._get_ulong_property(wid, "WM_STATE")
                    )
                    if has_meta:
                        seen.add(wid)
                        ordered_wids.append(wid)
            _, children = self._query_tree_children(wid)
            for child in children:
                if child not in visited_tree:
                    visited_tree.add(child)
                    queue.append(child)

        infos: list[X11WindowInfo] = []
        for wid in ordered_wids:
            info = self._build_window_info(wid)
            if info is not None:
                infos.append(info)
        return infos

    def get_foreground_window(self) -> int:
        active = self._get_ulong_property(self._root, "_NET_ACTIVE_WINDOW")
        if active and active[0] > 0 and self.is_window(active[0]):
            return int(active[0])
        with self._lock:
            if not self._dpy:
                return 0
            focus_win = ctypes.c_ulong(0)
            revert = ctypes.c_int(0)
            with self._trap_errors(sync=False) as err:
                self._libs.x11.XGetInputFocus(self._dpy, ctypes.byref(focus_win), ctypes.byref(revert))
            if err[0] == 0 and focus_win.value > 1 and self.is_window(int(focus_win.value)):
                return int(focus_win.value)
        return 0

    def activate_window(self, wid: int) -> bool:
        if not self.is_window(wid):
            return False
        with self._lock:
            event = _XEvent()
            event.xclient.type = _CLIENT_MESSAGE
            event.xclient.send_event = 1
            event.xclient.display = self.display
            event.xclient.window = wid
            event.xclient.message_type = self._atom("_NET_ACTIVE_WINDOW")
            event.xclient.format = 32
            event.xclient.data.l[0] = 2
            event.xclient.data.l[1] = _CURRENT_TIME
            event.xclient.data.l[2] = 0
            event.xclient.data.l[3] = 0
            event.xclient.data.l[4] = 0
            with self._trap_errors(sync=False):
                self._libs.x11.XSendEvent(
                    self.display,
                    self._root,
                    0,
                    _SUBSTRUCTURE_REDIRECT_MASK | _SUBSTRUCTURE_NOTIFY_MASK,
                    ctypes.byref(event),
                )
                self._libs.x11.XMapRaised(self.display, wid)
            with self._trap_errors(sync=True):
                self._libs.x11.XSetInputFocus(self.display, wid, _REVERT_TO_PARENT, _CURRENT_TIME)
                self._libs.x11.XFlush(self.display)
        return True

    def show_window_no_activate(self, wid: int) -> bool:
        if not self.is_window(wid):
            return False
        with self._lock, self._trap_errors(sync=True) as err:
            self._libs.x11.XMapWindow(self.display, wid)
            self._libs.x11.XFlush(self.display)
        return err[0] == 0

    def resize_window(self, wid: int, width: int, height: int) -> bool:
        iw, ih = int(width), int(height)
        if iw <= 0 or ih <= 0 or not self.is_window(wid):
            return False
        with self._lock, self._trap_errors(sync=True) as err:
            self._libs.x11.XResizeWindow(self.display, wid, iw, ih)
            self._libs.x11.XFlush(self.display)
        if err[0] != 0:
            return False
        deadline = time.monotonic() + platform_config.RESIZE_WAIT_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            _, _, _, _, cw, ch, _ = self.get_window_bounds(wid)
            if cw == iw and ch == ih:
                break
            time.sleep(platform_config.RESIZE_POLL_INTERVAL_SECONDS)
        return True

    def set_window_style(self, wid: int, style: int, ex_style: int) -> bool:
        if not self.is_window(wid):
            return False
        with self._lock:
            motif_atom = self._atom("_MOTIF_WM_HINTS")
            hints = (ctypes.c_ulong * 5)(int(style), 0, int(ex_style), 0, 0)
            with self._trap_errors(sync=True) as err:
                self._libs.x11.XChangeProperty(
                    self.display,
                    wid,
                    motif_atom,
                    motif_atom,
                    32,
                    _PROP_MODE_REPLACE,
                    ctypes.byref(hints),
                    5,
                )
                self._libs.x11.XFlush(self.display)
            return err[0] == 0

    def show_title_bar(self, wid: int) -> bool:
        return self.set_window_style(wid, _MWM_HINTS_DECORATIONS, 1)

    def hide_title_bar(self, wid: int) -> tuple[int, int] | None:
        if not self.is_window(wid):
            return None
        prev = self._get_ulong_property(wid, "_MOTIF_WM_HINTS")
        prev_style = (int(prev[0]), int(prev[2])) if len(prev) >= 3 else (_MWM_HINTS_DECORATIONS, 1)
        if not self.set_window_style(wid, _MWM_HINTS_DECORATIONS, 0):
            return None
        return prev_style

    def get_cursor_pos(self) -> tuple[int, int]:
        with self._lock:
            root_ret = ctypes.c_ulong(0)
            child_ret = ctypes.c_ulong(0)
            root_x = ctypes.c_int(0)
            root_y = ctypes.c_int(0)
            win_x = ctypes.c_int(0)
            win_y = ctypes.c_int(0)
            mask = ctypes.c_uint(0)
            with self._trap_errors(sync=False) as err:
                ok = self._libs.x11.XQueryPointer(
                    self.display,
                    self._root,
                    ctypes.byref(root_ret),
                    ctypes.byref(child_ret),
                    ctypes.byref(root_x),
                    ctypes.byref(root_y),
                    ctypes.byref(win_x),
                    ctypes.byref(win_y),
                    ctypes.byref(mask),
                )
            if not ok or err[0] != 0:
                return 0, 0
            return int(root_x.value), int(root_y.value)

    def window_from_point(self, x: int, y: int) -> int:
        px, py = int(x), int(y)
        for wid in self.get_stacking_order():
            if not self.is_window_visible(wid):
                continue
            wx, wy, _, _, cw, ch, _ = self.get_window_bounds(wid)
            if wx <= px < wx + cw and wy <= py < wy + ch:
                return wid
        return 0

    def find_hwnd(
        self,
        title,
        exe_names,
        frame_width: int = 0,
        frame_height: int = 0,
        player_id: int = -1,
        class_name=None,
        selected_hwnd: int = 0,
        top_hwnd_class=None,
        last_hwnd: int = 0,
    ) -> tuple[str | None, int, str | None, int, int, int, int, list]:
        if exe_names is None and title is None and class_name is None:
            return None, 0, None, 0, 0, 0, 0, []

        if isinstance(exe_names, str):
            exe_list = [exe_names] if exe_names else []
        elif exe_names:
            exe_list = [str(e) for e in exe_names if e]
        else:
            exe_list = []

        exe_targets_norm = {e.replace("\\", "/").casefold() for e in exe_list}
        exe_targets_base = {e.replace("\\", "/").rsplit("/", 1)[-1].casefold() for e in exe_list}

        matches: list[HwndInfo] = []
        scaling = self._display_scaling()
        for info in self.list_windows():
            if not info.visible:
                continue
            if info.width <= 10 or info.height <= 10:
                continue
            if title and not _match_title(title, info.title):
                continue

            args, exe_path, comm = _read_proc_info(info.pid) if info.pid > 0 else ([], "", "")
            if exe_list:
                proc_fulls = {
                    info.exe_full_path.replace("\\", "/").casefold(),
                    exe_path.replace("\\", "/").casefold(),
                }
                proc_bases = {
                    info.exe_name.casefold(),
                    os.path.basename(exe_path).casefold() if exe_path else "",
                    comm.casefold(),
                    os.path.basename(args[0]).casefold() if args else "",
                }
                proc_fulls.discard("")
                proc_bases.discard("")
                if not (proc_fulls & exe_targets_norm or proc_bases & exe_targets_base):
                    continue

            if (
                class_name is not None
                and not _match_class_pattern(info.wm_class, class_name)
                and not (info.is_wine and exe_list and _is_wine_bypass_class(class_name))
            ):
                continue

            if player_id != -1 and player_id != _get_player_id_from_cmdline(args):
                continue

            class_str = info.wm_class[1] or info.wm_class[0]
            matches.append(
                HwndInfo(
                    info.wid,
                    info.exe_full_path,
                    info.width,
                    info.height,
                    info.x,
                    info.y,
                    info.title,
                    class_str,
                    scaling,
                )
            )

        if not matches:
            return None, 0, None, 0, 0, 0, 0, []

        def area(item: HwndInfo) -> int:
            return item.width * item.height

        w_biggest = max(matches, key=area)
        w_selected = next((r for r in matches if selected_hwnd and selected_hwnd > 0 and r.hwnd == selected_hwnd), None)
        w_last = next((r for r in matches if last_hwnd and last_hwnd > 0 and r.hwnd == last_hwnd), None)

        chosen = w_biggest
        if w_selected is not None:
            chosen = w_selected
        elif w_last is not None and area(w_biggest) <= area(w_last) * 1.1:
            chosen = w_last

        return chosen.title, chosen.hwnd, chosen.full_path, 0, 0, chosen.width, chosen.height, [chosen]

    def _resolve_x11_keycode(self, key_name: str) -> int:
        raw = key_name.lower() if key_name == " " else str(key_name).strip().lower()
        keysym_name = _KEY_TO_KEYSYM.get(raw, str(key_name).strip())
        keysym = int(self._libs.x11.XStringToKeysym(keysym_name.encode("ascii", errors="ignore")))
        if keysym:
            keycode = int(self._libs.x11.XKeysymToKeycode(self.display, keysym))
            if keycode:
                return keycode
        with suppress(Exception):
            from src.platform.linux_uinput import resolve_evdev_code

            return resolve_evdev_code(key_name) + 8
        return 0

    def xtest_key(self, key_name: str, down: bool) -> bool:
        if self._libs.xtst is None:
            return False
        with self._lock:
            keycode = self._resolve_x11_keycode(key_name)
            if keycode <= 0:
                return False
            with self._trap_errors(sync=True) as err:
                ok = self._libs.xtst.XTestFakeKeyEvent(self.display, keycode, 1 if down else 0, _CURRENT_TIME)
                self._libs.x11.XFlush(self.display)
            return bool(ok) and err[0] == 0

    def xtest_button(self, button: int, down: bool) -> bool:
        if self._libs.xtst is None:
            return False
        with self._lock, self._trap_errors(sync=True) as err:
            ok = self._libs.xtst.XTestFakeButtonEvent(self.display, int(button), 1 if down else 0, _CURRENT_TIME)
            self._libs.x11.XFlush(self.display)
        return bool(ok) and err[0] == 0

    def xtest_motion_abs(self, x: int, y: int) -> bool:
        if self._libs.xtst is None:
            return False
        with self._lock, self._trap_errors(sync=True) as err:
            ok = self._libs.xtst.XTestFakeMotionEvent(self.display, -1, int(x), int(y), _CURRENT_TIME)
            self._libs.x11.XFlush(self.display)
        return bool(ok) and err[0] == 0

    def xtest_motion_rel(self, dx: int, dy: int) -> bool:
        if self._libs.xtst is None:
            return False
        with self._lock, self._trap_errors(sync=True) as err:
            ok = self._libs.xtst.XTestFakeRelativeMotionEvent(self.display, int(dx), int(dy), _CURRENT_TIME)
            self._libs.x11.XFlush(self.display)
        return bool(ok) and err[0] == 0


def _ximage_to_bgr(ximage_ptr, width: int, height: int) -> np.ndarray | None:
    img = ximage_ptr.contents
    if not img.data or width <= 0 or height <= 0:
        return None
    bpp = img.bits_per_pixel // 8
    stride = img.bytes_per_line
    if bpp not in (3, 4) or stride < width * bpp:
        return None
    total = stride * height
    buf = (ctypes.c_ubyte * total).from_address(int(img.data))
    raw = np.ctypeslib.as_array(buf).reshape(height, stride)[:, : width * bpp].reshape(height, width, bpp)
    rgb_or_bgr = raw[:, :, :3]
    if img.red_mask == 0x0000FF and img.blue_mask == 0xFF0000:
        rgb_or_bgr = rgb_or_bgr[:, :, ::-1]
    return np.array(rgb_or_bgr, dtype=np.uint8, copy=True, order="C")


class X11ShmGrabber:
    """见 docs/INTERFACE_LINUX.md §1.3。"""

    def __init__(self, backend: X11Backend | None = None):
        self._lock = threading.RLock()
        self._backend = backend
        self._owns_backend = False
        self._shm_supported: bool | None = None
        self._ximage = None
        self._shminfo: _XShmSegmentInfo | None = None
        self._shm_attached = False
        self._shm_addr: int = 0
        self._alloc_key: tuple[int, int, int, int] | None = None

    def _get_backend(self) -> X11Backend:
        if self._backend is None:
            self._backend = get_default_x11_backend()
        return self._backend

    def _release_shm_locked(self) -> None:
        backend = self._backend
        if backend is not None and backend._dpy:
            libs = backend._libs
            if self._shm_attached and self._shminfo is not None and libs.xext is not None:
                with backend._lock, backend._trap_errors(sync=True):
                    libs.xext.XShmDetach(backend._dpy, ctypes.byref(self._shminfo))
                self._shm_attached = False
            if self._ximage:
                self._ximage.contents.data = None
                with backend._lock:
                    libs.x11.XDestroyImage(self._ximage)
                self._ximage = None
            if self._shm_addr:
                libs.libc.shmdt(ctypes.c_void_p(self._shm_addr))
                self._shm_addr = 0
        else:
            if self._shm_addr:
                _get_libs().libc.shmdt(ctypes.c_void_p(self._shm_addr))
                self._shm_addr = 0
            self._ximage = None
            self._shm_attached = False

        self._shminfo = None
        self._alloc_key = None

    def _ensure_shm_locked(self, backend: X11Backend, width: int, height: int, depth: int, visual: int) -> bool:
        libs = backend._libs
        if libs.xext is None:
            self._shm_supported = False
            return False

        if self._shm_supported is None:
            with backend._lock, backend._trap_errors(sync=True) as err:
                supported = bool(libs.xext.XShmQueryExtension(backend.display))
            self._shm_supported = supported and err[0] == 0
            if not self._shm_supported:
                logger.warning("XShm extension unavailable; falling back to XGetImage")

        if not self._shm_supported:
            return False

        key = (width, height, depth, visual)
        if self._alloc_key == key and self._ximage and self._shm_attached:
            return True

        self._release_shm_locked()
        shminfo = _XShmSegmentInfo()
        with backend._lock:
            ximage = libs.xext.XShmCreateImage(
                backend.display,
                ctypes.c_void_p(visual),
                depth,
                _Z_PIXMAP,
                None,
                ctypes.byref(shminfo),
                width,
                height,
            )
        if not ximage:
            return False

        size = int(ximage.contents.bytes_per_line) * height
        if size <= 0:
            ximage.contents.data = None
            with backend._lock:
                libs.x11.XDestroyImage(ximage)
            return False

        shmid = int(libs.libc.shmget(_IPC_PRIVATE, size, _IPC_CREAT | 0o600))
        if shmid < 0:
            ximage.contents.data = None
            with backend._lock:
                libs.x11.XDestroyImage(ximage)
            return False

        addr = libs.libc.shmat(shmid, None, 0)
        if not addr or addr == ctypes.c_void_p(-1).value:
            libs.libc.shmctl(shmid, _IPC_RMID, None)
            ximage.contents.data = None
            with backend._lock:
                libs.x11.XDestroyImage(ximage)
            return False

        shminfo.shmid = shmid
        shminfo.shmaddr = addr
        shminfo.readOnly = 0
        ximage.contents.data = addr

        with backend._lock, backend._trap_errors(sync=True) as err:
            attached = bool(libs.xext.XShmAttach(backend.display, ctypes.byref(shminfo)))

        # Immediately mark segment for auto-removal so IPC never leaks even on SIGKILL.
        libs.libc.shmctl(shmid, _IPC_RMID, None)

        if not attached or err[0] != 0:
            libs.libc.shmdt(ctypes.c_void_p(addr))
            ximage.contents.data = None
            with backend._lock:
                libs.x11.XDestroyImage(ximage)
            self._shm_supported = False
            logger.warning("XShmAttach failed; falling back to XGetImage")
            return False

        self._ximage = ximage
        self._shminfo = shminfo
        self._shm_addr = int(addr)
        self._shm_attached = True
        self._alloc_key = key
        return True

    def _grab_xgetimage(
        self, backend: X11Backend, wid: int, x: int, y: int, width: int, height: int
    ) -> np.ndarray | None:
        libs = backend._libs
        with backend._lock, backend._trap_errors(sync=True) as err:
            ximage = libs.x11.XGetImage(
                backend.display,
                wid,
                x,
                y,
                width,
                height,
                _ALL_PLANES,
                _Z_PIXMAP,
            )
        if not ximage or err[0] != 0:
            if ximage:
                with backend._lock:
                    libs.x11.XDestroyImage(ximage)
            return None
        try:
            return _ximage_to_bgr(ximage, width, height)
        finally:
            with backend._lock:
                libs.x11.XDestroyImage(ximage)

    def grab(self, wid: int, x: int = 0, y: int = 0, width: int = 0, height: int = 0) -> np.ndarray | None:
        if wid <= 0:
            return None
        with self._lock:
            backend = self._get_backend()
            attrs = backend._get_window_attrs(wid)
            if attrs is None or attrs.map_state != _IS_VIEWABLE or attrs.width <= 0 or attrs.height <= 0:
                return None

            ix, iy = int(x), int(y)
            iw = int(width) if width > 0 else int(attrs.width) - ix
            ih = int(height) if height > 0 else int(attrs.height) - iy
            if ix < 0 or iy < 0 or iw <= 0 or ih <= 0:
                return None
            iw = min(iw, int(attrs.width) - ix)
            ih = min(ih, int(attrs.height) - iy)
            if iw <= 0 or ih <= 0:
                return None

            visual = (
                int(attrs.visual)
                if attrs.visual
                else int(backend._libs.x11.XDefaultVisual(backend.display, backend.screen))
            )
            depth = int(attrs.depth)

            if self._ensure_shm_locked(backend, iw, ih, depth, visual) and self._ximage is not None:
                libs = backend._libs
                assert libs.xext is not None
                with backend._lock, backend._trap_errors(sync=True) as err:
                    ok = bool(libs.xext.XShmGetImage(backend.display, wid, self._ximage, ix, iy, _ALL_PLANES))
                if ok and err[0] == 0:
                    return _ximage_to_bgr(self._ximage, iw, ih)

            return self._grab_xgetimage(backend, wid, ix, iy, iw, ih)

    def close(self) -> None:
        with self._lock:
            self._release_shm_locked()
            if self._owns_backend and self._backend is not None:
                self._backend.close()
                self._backend = None


def _find_pactl_sink_inputs(pid: int) -> list[tuple[str, bool]]:
    if pid <= 0 or not shutil.which("pactl"):
        return []
    try:
        proc = subprocess.run(
            ["pactl", "list", "sink-inputs"],
            capture_output=True,
            text=True,
            timeout=platform_config.PACTL_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []

    results: list[tuple[str, bool]] = []
    current_id: str | None = None
    current_mute = False
    current_pid: int | None = None

    def flush() -> None:
        if current_id is not None and current_pid == pid:
            results.append((current_id, current_mute))

    for line in proc.stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith("Sink Input #"):
            flush()
            current_id = stripped.split("#", 1)[1].strip()
            current_mute = False
            current_pid = None
        elif stripped.startswith("Mute:"):
            current_mute = stripped.split(":", 1)[1].strip().lower() == "yes"
        elif stripped.startswith("application.process.id"):
            match = re.search(r'"(\d+)"', stripped)
            if match:
                current_pid = int(match.group(1))
    flush()
    return results


def get_pid_mute(pid: int) -> int:
    """见 docs/INTERFACE_LINUX.md §1.3。"""
    try:
        inputs = _find_pactl_sink_inputs(int(pid))
        if not inputs:
            return 0
        return 1 if any(muted for _, muted in inputs) else 0
    except Exception as exc:
        logger.warning(f"get_pid_mute failed for pid={pid}: {exc}")
        return 0


def set_pid_mute(pid: int, muted: bool | int) -> bool:
    """见 docs/INTERFACE_LINUX.md §1.3。"""
    try:
        inputs = _find_pactl_sink_inputs(int(pid))
        if not inputs:
            return False
        flag = "1" if muted else "0"
        changed = False
        for sink_id, _ in inputs:
            proc = subprocess.run(
                ["pactl", "set-sink-input-mute", sink_id, flag],
                capture_output=True,
                text=True,
                timeout=platform_config.PACTL_TIMEOUT_SECONDS,
                check=False,
            )
            if proc.returncode == 0:
                changed = True
        return changed
    except Exception as exc:
        logger.warning(f"set_pid_mute failed for pid={pid}: {exc}")
        return False


_DEFAULT_BACKEND_LOCK = threading.Lock()
_DEFAULT_BACKEND: X11Backend | None = None


def get_default_x11_backend() -> X11Backend:
    """见 docs/INTERFACE_LINUX.md §1.3。"""
    global _DEFAULT_BACKEND
    with _DEFAULT_BACKEND_LOCK:
        target_display, _ = resolve_x11_env()
        if _DEFAULT_BACKEND is None or _DEFAULT_BACKEND._dpy is None or _DEFAULT_BACKEND.display_name != target_display:
            if _DEFAULT_BACKEND is not None:
                with suppress(Exception):
                    _DEFAULT_BACKEND.close()
            _DEFAULT_BACKEND = X11Backend(display_name=target_display)
        return _DEFAULT_BACKEND


__all__ = [
    "HwndInfo",
    "X11Backend",
    "X11ShmGrabber",
    "X11WindowInfo",
    "get_default_x11_backend",
    "get_pid_mute",
    "process_exe_candidates",
    "resolve_x11_env",
    "set_pid_mute",
]
