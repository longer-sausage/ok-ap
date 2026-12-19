"""见 docs/INTERFACE_LINUX.md §1.5 与 §3.2。"""

from __future__ import annotations

import atexit
import select
import threading
import time
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass

from evdev import InputDevice, ecodes, list_devices

from src.platform import config as platform_config
from src.platform import get_logger

logger = get_logger(__name__)

# 见 docs/INTERFACE_LINUX.md §1.5
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008

_MOD_ALT_CODES = (ecodes.KEY_LEFTALT, ecodes.KEY_RIGHTALT)
_MOD_CTRL_CODES = (ecodes.KEY_LEFTCTRL, ecodes.KEY_RIGHTCTRL)
_MOD_SHIFT_CODES = (ecodes.KEY_LEFTSHIFT, ecodes.KEY_RIGHTSHIFT)
_MOD_WIN_CODES = (ecodes.KEY_LEFTMETA, ecodes.KEY_RIGHTMETA)

EVDEV_TO_VK: dict[int, int] = {
    ecodes.BTN_LEFT: 0x01,
    ecodes.BTN_RIGHT: 0x02,
    ecodes.BTN_MIDDLE: 0x04,
    ecodes.BTN_SIDE: 0x05,
    ecodes.BTN_EXTRA: 0x06,
    ecodes.KEY_BACKSPACE: 0x08,
    ecodes.KEY_TAB: 0x09,
    ecodes.KEY_ENTER: 0x0D,
    ecodes.KEY_KPENTER: 0x0D,
    ecodes.KEY_PAUSE: 0x13,
    ecodes.KEY_CAPSLOCK: 0x14,
    ecodes.KEY_ESC: 0x1B,
    ecodes.KEY_SPACE: 0x20,
    ecodes.KEY_PAGEUP: 0x21,
    ecodes.KEY_PAGEDOWN: 0x22,
    ecodes.KEY_END: 0x23,
    ecodes.KEY_HOME: 0x24,
    ecodes.KEY_LEFT: 0x25,
    ecodes.KEY_UP: 0x26,
    ecodes.KEY_RIGHT: 0x27,
    ecodes.KEY_DOWN: 0x28,
    ecodes.KEY_SYSRQ: 0x2C,
    ecodes.KEY_PRINT: 0x2C,
    ecodes.KEY_INSERT: 0x2D,
    ecodes.KEY_DELETE: 0x2E,
    ecodes.KEY_LEFTMETA: 0x5B,
    ecodes.KEY_RIGHTMETA: 0x5C,
    ecodes.KEY_KPASTERISK: 0x6A,
    ecodes.KEY_KPPLUS: 0x6B,
    ecodes.KEY_KPMINUS: 0x6D,
    ecodes.KEY_KPDOT: 0x6E,
    ecodes.KEY_KPSLASH: 0x6F,
    ecodes.KEY_NUMLOCK: 0x90,
    ecodes.KEY_SCROLLLOCK: 0x91,
    ecodes.KEY_LEFTSHIFT: 0xA0,
    ecodes.KEY_RIGHTSHIFT: 0xA1,
    ecodes.KEY_LEFTCTRL: 0xA2,
    ecodes.KEY_RIGHTCTRL: 0xA3,
    ecodes.KEY_LEFTALT: 0xA4,
    ecodes.KEY_RIGHTALT: 0xA5,
    ecodes.KEY_SEMICOLON: 0xBA,
    ecodes.KEY_EQUAL: 0xBB,
    ecodes.KEY_COMMA: 0xBC,
    ecodes.KEY_MINUS: 0xBD,
    ecodes.KEY_DOT: 0xBE,
    ecodes.KEY_SLASH: 0xBF,
    ecodes.KEY_GRAVE: 0xC0,
    ecodes.KEY_LEFTBRACE: 0xDB,
    ecodes.KEY_BACKSLASH: 0xDC,
    ecodes.KEY_RIGHTBRACE: 0xDD,
    ecodes.KEY_APOSTROPHE: 0xDE,
}

for _ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
    EVDEV_TO_VK[getattr(ecodes, f"KEY_{_ch}")] = ord(_ch)
for _d in range(10):
    EVDEV_TO_VK[getattr(ecodes, f"KEY_{_d}")] = ord(str(_d))
    EVDEV_TO_VK[getattr(ecodes, f"KEY_KP{_d}")] = 0x60 + _d
for _fn in range(1, 25):
    EVDEV_TO_VK[getattr(ecodes, f"KEY_F{_fn}")] = 0x6F + _fn


def _build_vk_to_evdev() -> dict[int, tuple[int, ...]]:
    buckets: dict[int, list[int]] = {}
    for code, vk in EVDEV_TO_VK.items():
        buckets.setdefault(vk, []).append(code)
    result: dict[int, tuple[int, ...]] = {vk: tuple(codes) for vk, codes in buckets.items()}
    result[0x10] = _MOD_SHIFT_CODES
    result[0x11] = _MOD_CTRL_CODES
    result[0x12] = _MOD_ALT_CODES
    return result


VK_TO_EVDEV: dict[int, tuple[int, ...]] = _build_vk_to_evdev()

_CODE_TO_LOGICAL_NAME: dict[int, str] = {
    ecodes.KEY_ESC: "esc",
    ecodes.KEY_ENTER: "enter",
    ecodes.KEY_KPENTER: "enter",
    ecodes.KEY_SPACE: "space",
    ecodes.KEY_TAB: "tab",
    ecodes.KEY_UP: "up",
    ecodes.KEY_DOWN: "down",
    ecodes.KEY_LEFT: "left",
    ecodes.KEY_RIGHT: "right",
    ecodes.KEY_BACKSPACE: "backspace",
    ecodes.KEY_DELETE: "delete",
    ecodes.KEY_HOME: "home",
    ecodes.KEY_END: "end",
    ecodes.KEY_PAGEUP: "pageup",
    ecodes.KEY_PAGEDOWN: "pagedown",
    ecodes.KEY_INSERT: "insert",
    ecodes.KEY_CAPSLOCK: "capslock",
    ecodes.KEY_NUMLOCK: "numlock",
    ecodes.KEY_SCROLLLOCK: "scrolllock",
    ecodes.KEY_PAUSE: "pause",
    ecodes.KEY_SYSRQ: "printscreen",
    ecodes.KEY_PRINT: "printscreen",
    ecodes.KEY_SLASH: "/",
    ecodes.KEY_GRAVE: "`",
    ecodes.KEY_COMMA: ",",
    ecodes.KEY_DOT: ".",
    ecodes.KEY_MINUS: "-",
    ecodes.KEY_EQUAL: "=",
    ecodes.KEY_LEFTBRACE: "[",
    ecodes.KEY_RIGHTBRACE: "]",
    ecodes.KEY_BACKSLASH: "\\",
    ecodes.KEY_SEMICOLON: ";",
    ecodes.KEY_APOSTROPHE: "'",
    ecodes.KEY_KPASTERISK: "num*",
    ecodes.KEY_KPPLUS: "num+",
    ecodes.KEY_KPMINUS: "num-",
    ecodes.KEY_KPDOT: "num.",
    ecodes.KEY_KPSLASH: "num/",
    ecodes.KEY_LEFTALT: "alt",
    ecodes.KEY_RIGHTALT: "ralt",
    ecodes.KEY_LEFTCTRL: "ctrl",
    ecodes.KEY_RIGHTCTRL: "rctrl",
    ecodes.KEY_LEFTSHIFT: "shift",
    ecodes.KEY_RIGHTSHIFT: "rshift",
    ecodes.BTN_LEFT: "mouse_left",
    ecodes.BTN_RIGHT: "mouse_right",
    ecodes.BTN_MIDDLE: "mouse_middle",
}
for _ch in "abcdefghijklmnopqrstuvwxyz":
    _CODE_TO_LOGICAL_NAME[getattr(ecodes, f"KEY_{_ch.upper()}")] = _ch
for _d in range(10):
    _CODE_TO_LOGICAL_NAME[getattr(ecodes, f"KEY_{_d}")] = str(_d)
    _CODE_TO_LOGICAL_NAME[getattr(ecodes, f"KEY_KP{_d}")] = f"num{_d}"
for _fn in range(1, 25):
    _CODE_TO_LOGICAL_NAME[getattr(ecodes, f"KEY_F{_fn}")] = f"f{_fn}"

_NAME_TO_CODES: dict[str, tuple[int, ...]] = {}
for _code, _lname in _CODE_TO_LOGICAL_NAME.items():
    _NAME_TO_CODES.setdefault(_lname, ())
    if _code not in _NAME_TO_CODES[_lname]:
        _NAME_TO_CODES[_lname] = (*_NAME_TO_CODES[_lname], _code)

_NAME_TO_CODES.update(
    {
        "shift": _MOD_SHIFT_CODES,
        "ctrl": _MOD_CTRL_CODES,
        "control": _MOD_CTRL_CODES,
        "alt": _MOD_ALT_CODES,
        "lshift": (ecodes.KEY_LEFTSHIFT,),
        "shift_l": (ecodes.KEY_LEFTSHIFT,),
        "rshift": (ecodes.KEY_RIGHTSHIFT,),
        "shift_r": (ecodes.KEY_RIGHTSHIFT,),
        "lctrl": (ecodes.KEY_LEFTCTRL,),
        "lcontrol": (ecodes.KEY_LEFTCTRL,),
        "ctrl_l": (ecodes.KEY_LEFTCTRL,),
        "rctrl": (ecodes.KEY_RIGHTCTRL,),
        "rcontrol": (ecodes.KEY_RIGHTCTRL,),
        "ctrl_r": (ecodes.KEY_RIGHTCTRL,),
        "lalt": (ecodes.KEY_LEFTALT,),
        "alt_l": (ecodes.KEY_LEFTALT,),
        "ralt": (ecodes.KEY_RIGHTALT,),
        "alt_r": (ecodes.KEY_RIGHTALT,),
        "alt_gr": (ecodes.KEY_RIGHTALT,),
        "escape": (ecodes.KEY_ESC,),
        "return": (ecodes.KEY_ENTER, ecodes.KEY_KPENTER),
        " ": (ecodes.KEY_SPACE,),
        "page_up": (ecodes.KEY_PAGEUP,),
        "page_down": (ecodes.KEY_PAGEDOWN,),
        "caps_lock": (ecodes.KEY_CAPSLOCK,),
        "num_lock": (ecodes.KEY_NUMLOCK,),
        "scroll_lock": (ecodes.KEY_SCROLLLOCK,),
        "print_screen": (ecodes.KEY_SYSRQ, ecodes.KEY_PRINT),
        "win": _MOD_WIN_CODES,
        "lwin": (ecodes.KEY_LEFTMETA,),
        "rwin": (ecodes.KEY_RIGHTMETA,),
    }
)


def is_self_injected_device(name: str) -> bool:
    """见 docs/INTERFACE_LINUX.md §1.5。"""
    return isinstance(name, str) and name.startswith(platform_config.UINPUT_NAME_PREFIX)


@dataclass(frozen=True)
class PhysicalKeyEvent:
    """见 docs/INTERFACE_LINUX.md §3.2。"""

    code: int
    vk: int
    name: str
    down: bool
    timestamp: float
    device_name: str


def _code_name(code: int) -> str:
    if code in _CODE_TO_LOGICAL_NAME:
        return _CODE_TO_LOGICAL_NAME[code]
    raw = ecodes.KEY.get(code) or ecodes.BTN.get(code)
    if isinstance(raw, list):
        return str(raw[0]).lower()
    if isinstance(raw, str):
        return raw.lower()
    return f"key_{code}"


def _resolve_query_codes(vk_or_name: int | str) -> tuple[int, ...]:
    if isinstance(vk_or_name, bool):
        return ()
    if isinstance(vk_or_name, int):
        return VK_TO_EVDEV.get(vk_or_name, ())
    if isinstance(vk_or_name, str):
        normalized = vk_or_name.lower() if vk_or_name == " " else vk_or_name.strip().lower()
        if normalized in _NAME_TO_CODES:
            return _NAME_TO_CODES[normalized]
        upper = normalized.upper()
        if hasattr(ecodes, upper):
            code = getattr(ecodes, upper)
            if isinstance(code, int):
                return (code,)
    return ()


class LinuxKeyMonitor:
    """见 docs/INTERFACE_LINUX.md §1.5。"""

    def __init__(self, *, auto_start: bool = False):
        self._lock = threading.RLock()
        self._down_codes: set[int] = set()
        self._latched_codes: set[int] = set()
        self._hotkeys: dict[int, tuple[int, int]] = {}
        self._hotkey_queue: deque[int] = deque()
        self._subscribers: list[Callable[[PhysicalKeyEvent], None]] = []
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._devices: dict[str, InputDevice] = {}
        self._warned_no_devices = False
        if auto_start:
            self.start()

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop,
                name="LinuxKeyMonitor",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._stop_event.set()
            thread = self._thread
            self._thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        self._close_all_devices()

    def subscribe(self, callback: Callable[[PhysicalKeyEvent], None]) -> Callable[[], None]:
        with self._lock:
            self._subscribers.append(callback)

        def unsubscribe() -> None:
            with self._lock, suppress(ValueError):
                self._subscribers.remove(callback)

        return unsubscribe

    def _current_modifiers_locked(self) -> int:
        mods = 0
        if any(c in self._down_codes for c in _MOD_ALT_CODES):
            mods |= MOD_ALT
        if any(c in self._down_codes for c in _MOD_CTRL_CODES):
            mods |= MOD_CONTROL
        if any(c in self._down_codes for c in _MOD_SHIFT_CODES):
            mods |= MOD_SHIFT
        if any(c in self._down_codes for c in _MOD_WIN_CODES):
            mods |= MOD_WIN
        return mods

    def feed_event(self, code: int, value: int, device_name: str = "physical") -> None:
        if is_self_injected_device(device_name):
            return
        if value not in (0, 1, 2):
            return
        if value == 2:
            with self._lock:
                self._down_codes.add(code)
            return

        down = value == 1
        vk = EVDEV_TO_VK.get(code, 0)
        event = PhysicalKeyEvent(
            code=code,
            vk=vk,
            name=_code_name(code),
            down=down,
            timestamp=time.monotonic(),
            device_name=device_name,
        )

        with self._lock:
            if down:
                self._down_codes.add(code)
                self._latched_codes.add(code)
                current_mods = self._current_modifiers_locked()
                for hotkey_id, (req_mods, req_vk) in self._hotkeys.items():
                    if code in VK_TO_EVDEV.get(req_vk, ()) and current_mods == req_mods:
                        self._hotkey_queue.append(hotkey_id)
            else:
                self._down_codes.discard(code)
            callbacks = list(self._subscribers)

        for callback in callbacks:
            try:
                callback(event)
            except Exception as exc:
                logger.warning(f"LinuxKeyMonitor subscriber failed: {exc}")

    def get_async_key_state(self, vk_or_name: int | str) -> int:
        codes = _resolve_query_codes(vk_or_name)
        if not codes:
            return 0
        with self._lock:
            state = 0
            if any(c in self._down_codes for c in codes):
                state |= 0x8000
            if any(c in self._latched_codes for c in codes):
                state |= 0x0001
                for c in codes:
                    self._latched_codes.discard(c)
            return state

    def register_hotkey(self, hotkey_id: int, modifiers: int, vk: int) -> bool:
        if vk not in VK_TO_EVDEV:
            return False
        with self._lock:
            self._hotkeys[int(hotkey_id)] = (int(modifiers) & 0x000F, int(vk))
        return True

    def unregister_hotkey(self, hotkey_id: int) -> bool:
        with self._lock:
            return self._hotkeys.pop(int(hotkey_id), None) is not None

    def poll_hotkey(self, allowed_ids: set[int] | frozenset[int] | None = None) -> int | None:
        with self._lock:
            if not self._hotkey_queue:
                return None
            if allowed_ids is None:
                return self._hotkey_queue.popleft()
            for hid in self._hotkey_queue:
                if hid in allowed_ids:
                    self._hotkey_queue.remove(hid)
                    return hid
            return None

    def _scan_devices(self) -> None:
        try:
            paths = list_devices()
        except OSError as exc:
            if not self._warned_no_devices:
                logger.warning(f"evdev device scan unavailable: {exc}")
                self._warned_no_devices = True
            return

        existing_paths = set(paths)
        for stale in list(self._devices):
            if stale not in existing_paths:
                dev = self._devices.pop(stale)
                with suppress(OSError):
                    dev.close()

        for path in paths:
            if path in self._devices:
                continue
            try:
                dev = InputDevice(path)
            except OSError:
                continue
            if is_self_injected_device(dev.name):
                with suppress(OSError):
                    dev.close()
                continue
            try:
                caps = dev.capabilities()
            except OSError:
                with suppress(OSError):
                    dev.close()
                continue
            if ecodes.EV_KEY not in caps:
                with suppress(OSError):
                    dev.close()
                continue
            self._devices[path] = dev

        if not self._devices and not self._warned_no_devices:
            logger.warning("No readable /dev/input/event* key devices found; physical key monitoring degraded")
            self._warned_no_devices = True
        elif self._devices:
            self._warned_no_devices = False

    def _close_all_devices(self) -> None:
        for dev in list(self._devices.values()):
            with suppress(OSError):
                dev.close()
        self._devices.clear()

    def _run_loop(self) -> None:
        last_scan = 0.0
        try:
            while not self._stop_event.is_set():
                now = time.monotonic()
                if now - last_scan >= platform_config.EVDEV_RESCAN_INTERVAL_SECONDS:
                    self._scan_devices()
                    last_scan = now

                if not self._devices:
                    self._stop_event.wait(platform_config.EVDEV_SELECT_TIMEOUT_SECONDS)
                    continue

                fd_to_path: dict[int, str] = {}
                for path, dev in list(self._devices.items()):
                    if dev.fd >= 0:
                        fd_to_path[dev.fd] = path

                if not fd_to_path:
                    self._stop_event.wait(platform_config.EVDEV_SELECT_TIMEOUT_SECONDS)
                    continue

                try:
                    readable, _, _ = select.select(
                        list(fd_to_path),
                        [],
                        [],
                        platform_config.EVDEV_SELECT_TIMEOUT_SECONDS,
                    )
                except (OSError, ValueError):
                    self._scan_devices()
                    last_scan = time.monotonic()
                    continue

                for fd in readable:
                    path = fd_to_path.get(fd)
                    dev = self._devices.get(path) if path else None
                    if dev is None:
                        continue
                    try:
                        for raw_ev in dev.read():
                            if raw_ev.type == ecodes.EV_KEY:
                                self.feed_event(raw_ev.code, raw_ev.value, device_name=dev.name)
                    except BlockingIOError:
                        continue
                    except OSError:
                        if path is not None:
                            self._devices.pop(path, None)
                        with suppress(OSError):
                            dev.close()
        finally:
            self._close_all_devices()


_MONITOR_LOCK = threading.Lock()
_DEFAULT_MONITOR: LinuxKeyMonitor | None = None


def get_key_monitor() -> LinuxKeyMonitor:
    """见 docs/INTERFACE_LINUX.md §1.5。"""
    global _DEFAULT_MONITOR
    with _MONITOR_LOCK:
        if _DEFAULT_MONITOR is None:
            _DEFAULT_MONITOR = LinuxKeyMonitor(auto_start=True)
            atexit.register(_DEFAULT_MONITOR.stop)
        return _DEFAULT_MONITOR


__all__ = [
    "EVDEV_TO_VK",
    "MOD_ALT",
    "MOD_CONTROL",
    "MOD_SHIFT",
    "MOD_WIN",
    "VK_TO_EVDEV",
    "LinuxKeyMonitor",
    "PhysicalKeyEvent",
    "get_key_monitor",
    "is_self_injected_device",
]
