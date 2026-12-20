"""见 docs/INTERFACE_LINUX.md §1.4。"""

from __future__ import annotations

import atexit
import os
import threading
import time
import weakref
from contextlib import suppress
from string import ascii_lowercase, digits
from typing import TYPE_CHECKING

from evdev import AbsInfo, UInput, ecodes

from src.platform import config as platform_config
from src.platform import get_logger

if TYPE_CHECKING:
    from src.platform.linux_x11 import X11Backend

logger = get_logger(__name__)

# 见 docs/INTERFACE_LINUX.md §1.4 与 §2
UINPUT_NAME_PREFIX: str = platform_config.UINPUT_NAME_PREFIX

KEY_TO_EVDEV: dict[str, int] = {
    "esc": ecodes.KEY_ESC,
    "enter": ecodes.KEY_ENTER,
    "space": ecodes.KEY_SPACE,
    "tab": ecodes.KEY_TAB,
    "up": ecodes.KEY_UP,
    "down": ecodes.KEY_DOWN,
    "left": ecodes.KEY_LEFT,
    "right": ecodes.KEY_RIGHT,
    "backspace": ecodes.KEY_BACKSPACE,
    "delete": ecodes.KEY_DELETE,
    "home": ecodes.KEY_HOME,
    "end": ecodes.KEY_END,
    "pageup": ecodes.KEY_PAGEUP,
    "pagedown": ecodes.KEY_PAGEDOWN,
    "insert": ecodes.KEY_INSERT,
    "capslock": ecodes.KEY_CAPSLOCK,
    "numlock": ecodes.KEY_NUMLOCK,
    "scrolllock": ecodes.KEY_SCROLLLOCK,
    "pause": ecodes.KEY_PAUSE,
    "printscreen": ecodes.KEY_SYSRQ,
    "/": ecodes.KEY_SLASH,
    "`": ecodes.KEY_GRAVE,
    ",": ecodes.KEY_COMMA,
    ".": ecodes.KEY_DOT,
    "-": ecodes.KEY_MINUS,
    "=": ecodes.KEY_EQUAL,
    "[": ecodes.KEY_LEFTBRACE,
    "]": ecodes.KEY_RIGHTBRACE,
    "\\": ecodes.KEY_BACKSLASH,
    ";": ecodes.KEY_SEMICOLON,
    "'": ecodes.KEY_APOSTROPHE,
    "num*": ecodes.KEY_KPASTERISK,
    "num+": ecodes.KEY_KPPLUS,
    "num-": ecodes.KEY_KPMINUS,
    "num.": ecodes.KEY_KPDOT,
    "num/": ecodes.KEY_KPSLASH,
    "alt": ecodes.KEY_LEFTALT,
    "ralt": ecodes.KEY_RIGHTALT,
    "ctrl": ecodes.KEY_LEFTCTRL,
    "rctrl": ecodes.KEY_RIGHTCTRL,
    "shift": ecodes.KEY_LEFTSHIFT,
    "rshift": ecodes.KEY_RIGHTSHIFT,
}

for _char in ascii_lowercase:
    KEY_TO_EVDEV[_char] = getattr(ecodes, f"KEY_{_char.upper()}")
for _digit in digits:
    KEY_TO_EVDEV[_digit] = getattr(ecodes, f"KEY_{_digit}")
    KEY_TO_EVDEV[f"num{_digit}"] = getattr(ecodes, f"KEY_KP{_digit}")
for _num in range(1, 25):
    KEY_TO_EVDEV[f"f{_num}"] = getattr(ecodes, f"KEY_F{_num}")

_KEY_ALIASES: dict[str, str] = {
    "escape": "esc",
    "return": "enter",
    " ": "space",
    "control": "ctrl",
    "lcontrol": "ctrl",
    "rcontrol": "rctrl",
    "alt_gr": "ralt",
    "page_up": "pageup",
    "page_down": "pagedown",
    "caps_lock": "capslock",
    "num_lock": "numlock",
    "scroll_lock": "scrolllock",
    "print_screen": "printscreen",
    "lshift": "shift",
    "shift_l": "shift",
    "shift_r": "rshift",
    "lctrl": "ctrl",
    "ctrl_l": "ctrl",
    "ctrl_r": "rctrl",
    "lalt": "alt",
    "alt_l": "alt",
    "alt_r": "ralt",
}

_BUTTON_TO_EVDEV: dict[str, int] = {
    "left": ecodes.BTN_LEFT,
    "right": ecodes.BTN_RIGHT,
    "middle": ecodes.BTN_MIDDLE,
}

_BUTTON_TO_X11: dict[str, int] = {
    "left": 1,
    "middle": 2,
    "right": 3,
}

_UINPUT_DEVICE_PATH = "/dev/uinput"
_WHEEL_DELTA_UNIT = 120


def _normalize_key_name(key: str) -> str:
    if not isinstance(key, str):
        raise ValueError(f"Unsupported key: {key!r}")
    raw = key.lower() if key == " " else key.strip().lower()
    return _KEY_ALIASES.get(raw, raw)


def resolve_evdev_code(key: str) -> int:
    """见 docs/INTERFACE_LINUX.md §1.4。"""
    normalized = _normalize_key_name(key)
    try:
        return KEY_TO_EVDEV[normalized]
    except KeyError:
        raise ValueError(f"Unsupported key: {key!r}") from None


def _can_access_uinput() -> bool:
    return os.access(_UINPUT_DEVICE_PATH, os.R_OK | os.W_OK)


def _close_weak_backend(ref: weakref.ReferenceType[LinuxInputBackend]) -> None:
    backend = ref()
    if backend is not None:
        backend.close()


class LinuxInputBackend:
    """见 docs/INTERFACE_LINUX.md §1.4。"""

    def __init__(self, x11: X11Backend | None = None, *, mode: str | None = None):
        self._lock = threading.RLock()
        self._x11 = x11
        self._kbd: UInput | None = None
        self._rel_mouse: UInput | None = None
        self._abs_mouse: UInput | None = None
        self._pressed_keys: set[str] = set()
        self._pressed_buttons: set[str] = set()
        self._closed = False

        if mode is None:
            env_mode = os.environ.get("OK_AP_LINUX_INPUT", "").strip().lower()
            requested = env_mode or platform_config.DEFAULT_INPUT_BACKEND
        else:
            requested = str(mode).strip().lower()

        if requested not in ("auto", "uinput", "xtest"):
            raise ValueError(f"Unsupported input backend mode: {requested!r}")

        if requested == "xtest":
            self._backend_name = "xtest"
        elif _can_access_uinput():
            self._backend_name = "uinput"
        else:
            logger.warning(f"/dev/uinput unavailable (mode={requested}); falling back to xtest")
            self._backend_name = "xtest"

        atexit.register(_close_weak_backend, weakref.ref(self))

    @property
    def backend_name(self) -> str:
        return self._backend_name

    def _get_x11(self) -> X11Backend:
        if self._x11 is None:
            from src.platform.linux_x11 import get_default_x11_backend

            self._x11 = get_default_x11_backend()
        return self._x11

    def _fallback_to_xtest(self, exc: Exception) -> None:
        logger.warning(f"uinput initialization failed ({exc}); falling back to xtest")
        self._backend_name = "xtest"

    def _ensure_kbd(self) -> UInput | None:
        if self._kbd is not None:
            return self._kbd
        try:
            prefix = platform_config.UINPUT_NAME_PREFIX
            self._kbd = UInput(
                {ecodes.EV_KEY: sorted(set(KEY_TO_EVDEV.values()))},
                name=f"{prefix}keyboard",
            )
            time.sleep(platform_config.UINPUT_CREATE_SETTLE_SECONDS)
            return self._kbd
        except OSError as exc:
            self._fallback_to_xtest(exc)
            return None

    def _ensure_rel_mouse(self) -> UInput | None:
        if self._rel_mouse is not None:
            return self._rel_mouse
        try:
            prefix = platform_config.UINPUT_NAME_PREFIX
            self._rel_mouse = UInput(
                {
                    ecodes.EV_KEY: [ecodes.BTN_LEFT, ecodes.BTN_RIGHT, ecodes.BTN_MIDDLE],
                    ecodes.EV_REL: [ecodes.REL_X, ecodes.REL_Y, ecodes.REL_WHEEL, ecodes.REL_HWHEEL],
                },
                name=f"{prefix}rel-mouse",
            )
            time.sleep(platform_config.UINPUT_CREATE_SETTLE_SECONDS)
            return self._rel_mouse
        except OSError as exc:
            self._fallback_to_xtest(exc)
            return None

    def _ensure_abs_mouse(self) -> UInput | None:
        if self._abs_mouse is not None:
            return self._abs_mouse
        try:
            prefix = platform_config.UINPUT_NAME_PREFIX
            abs_max = platform_config.UINPUT_ABS_MAX
            self._abs_mouse = UInput(
                {  # ty: ignore[invalid-argument-type]  # python-evdev accepts (code, AbsInfo) tuples for EV_ABS
                    ecodes.EV_KEY: [ecodes.BTN_LEFT, ecodes.BTN_RIGHT, ecodes.BTN_MIDDLE],
                    ecodes.EV_ABS: [
                        (ecodes.ABS_X, AbsInfo(0, 0, abs_max, 0, 0, 0)),
                        (ecodes.ABS_Y, AbsInfo(0, 0, abs_max, 0, 0, 0)),
                    ],
                },
                name=f"{prefix}abs-pointer",
                input_props=[ecodes.INPUT_PROP_DIRECT],
            )
            time.sleep(platform_config.UINPUT_CREATE_SETTLE_SECONDS)
            return self._abs_mouse
        except OSError as exc:
            self._fallback_to_xtest(exc)
            return None

    def key_down(self, key: str) -> bool:
        code = resolve_evdev_code(key)
        normalized = _normalize_key_name(key)
        with self._lock:
            if self._closed:
                return False
            if self._backend_name == "uinput":
                dev = self._ensure_kbd()
                if dev is not None:
                    dev.write(ecodes.EV_KEY, code, 1)
                    dev.syn()
                    self._pressed_keys.add(normalized)
                    return True
            ok = self._get_x11().xtest_key(normalized, True)
            if ok:
                self._pressed_keys.add(normalized)
            return ok

    def key_up(self, key: str) -> bool:
        code = resolve_evdev_code(key)
        normalized = _normalize_key_name(key)
        with self._lock:
            if self._closed:
                return False
            if self._backend_name == "uinput":
                dev = self._ensure_kbd()
                if dev is not None:
                    dev.write(ecodes.EV_KEY, code, 0)
                    dev.syn()
                    self._pressed_keys.discard(normalized)
                    return True
            ok = self._get_x11().xtest_key(normalized, False)
            self._pressed_keys.discard(normalized)
            return ok

    def mouse_move_rel(self, dx: int, dy: int) -> bool:
        ix, iy = int(dx), int(dy)
        with self._lock:
            if self._closed:
                return False
            if self._backend_name == "uinput":
                dev = self._ensure_rel_mouse()
                if dev is not None:
                    if ix:
                        dev.write(ecodes.EV_REL, ecodes.REL_X, ix)
                    if iy:
                        dev.write(ecodes.EV_REL, ecodes.REL_Y, iy)
                    dev.syn()
                    return True
            return self._get_x11().xtest_motion_rel(ix, iy)

    def mouse_move_abs(self, x: int, y: int, screen_size: tuple[int, int] | None = None) -> bool:
        ix, iy = int(x), int(y)
        with self._lock:
            if self._closed:
                return False
            if self._backend_name == "uinput":
                dev = self._ensure_abs_mouse()
                if dev is not None:
                    if screen_size is not None:
                        sw, sh = int(screen_size[0]), int(screen_size[1])
                    else:
                        sw, sh = self._get_x11().screen_size()
                    sw = max(2, sw)
                    sh = max(2, sh)
                    abs_max = platform_config.UINPUT_ABS_MAX
                    cx = min(max(0, ix), sw - 1)
                    cy = min(max(0, iy), sh - 1)
                    ax = round(cx * abs_max / (sw - 1))
                    ay = round(cy * abs_max / (sh - 1))
                    dev.write(ecodes.EV_ABS, ecodes.ABS_X, ax)
                    dev.write(ecodes.EV_ABS, ecodes.ABS_Y, ay)
                    dev.syn()
                    return True
            return self._get_x11().xtest_motion_abs(ix, iy)

    def mouse_down(self, button: str = "left") -> bool:
        if button not in _BUTTON_TO_EVDEV:
            raise ValueError(f"Unsupported mouse button: {button!r}")
        with self._lock:
            if self._closed:
                return False
            if self._backend_name == "uinput":
                dev = self._ensure_rel_mouse()
                if dev is not None:
                    dev.write(ecodes.EV_KEY, _BUTTON_TO_EVDEV[button], 1)
                    dev.syn()
                    self._pressed_buttons.add(button)
                    return True
            ok = self._get_x11().xtest_button(_BUTTON_TO_X11[button], True)
            if ok:
                self._pressed_buttons.add(button)
            return ok

    def mouse_up(self, button: str = "left") -> bool:
        if button not in _BUTTON_TO_EVDEV:
            raise ValueError(f"Unsupported mouse button: {button!r}")
        with self._lock:
            if self._closed:
                return False
            if self._backend_name == "uinput":
                dev = self._ensure_rel_mouse()
                if dev is not None:
                    dev.write(ecodes.EV_KEY, _BUTTON_TO_EVDEV[button], 0)
                    dev.syn()
                    self._pressed_buttons.discard(button)
                    return True
            ok = self._get_x11().xtest_button(_BUTTON_TO_X11[button], False)
            self._pressed_buttons.discard(button)
            return ok

    def mouse_wheel(self, delta: int) -> bool:
        raw = int(delta)
        if raw == 0:
            return True
        steps = round(raw / _WHEEL_DELTA_UNIT) if abs(raw) >= _WHEEL_DELTA_UNIT else raw
        if steps == 0:
            steps = 1 if raw > 0 else -1
        with self._lock:
            if self._closed:
                return False
            if self._backend_name == "uinput":
                dev = self._ensure_rel_mouse()
                if dev is not None:
                    dev.write(ecodes.EV_REL, ecodes.REL_WHEEL, steps)
                    dev.syn()
                    return True
            x11 = self._get_x11()
            btn = 4 if steps > 0 else 5
            ok = True
            for _ in range(abs(steps)):
                ok = x11.xtest_button(btn, True) and x11.xtest_button(btn, False) and ok
            return ok

    def release_all(self) -> None:
        with self._lock:
            if self._closed:
                return
            for key in list(self._pressed_keys):
                with suppress(Exception):
                    self.key_up(key)
            for button in list(self._pressed_buttons):
                with suppress(Exception):
                    self.mouse_up(button)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self.release_all()
            self._closed = True
            for attr in ("_kbd", "_rel_mouse", "_abs_mouse"):
                dev = getattr(self, attr)
                if dev is not None:
                    with suppress(Exception):
                        dev.close()
                    setattr(self, attr, None)


_INPUT_LOCK = threading.Lock()
_DEFAULT_INPUT: LinuxInputBackend | None = None


def get_linux_input(x11: X11Backend | None = None) -> LinuxInputBackend:
    """见 docs/INTERFACE_LINUX.md §1.4。"""
    global _DEFAULT_INPUT
    with _INPUT_LOCK:
        if _DEFAULT_INPUT is None or _DEFAULT_INPUT._closed:
            _DEFAULT_INPUT = LinuxInputBackend(x11=x11)
        elif x11 is not None and _DEFAULT_INPUT._x11 is None:
            _DEFAULT_INPUT._x11 = x11
        return _DEFAULT_INPUT


__all__ = [
    "KEY_TO_EVDEV",
    "UINPUT_NAME_PREFIX",
    "LinuxInputBackend",
    "get_linux_input",
    "resolve_evdev_code",
]
