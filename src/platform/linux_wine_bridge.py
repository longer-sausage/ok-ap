"""见 docs/INTERFACE_LINUX.md §1.9。"""

from __future__ import annotations

import atexit
import json
import math
import os
import queue
import shutil
import socket
import subprocess
import threading
import time
import weakref
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from src.platform import config as platform_config
from src.platform import get_logger

if TYPE_CHECKING:
    from src.platform.linux_x11 import X11Backend

logger = get_logger(__name__)

_EXTENDED_KEYS: frozenset[str] = frozenset(
    {
        "up",
        "down",
        "left",
        "right",
        "home",
        "end",
        "insert",
        "delete",
        "pageup",
        "pagedown",
        "rctrl",
        "ralt",
        "num/",
        "printscreen",
    }
)

_WINE_PROPAGATE_ENV_KEYS: tuple[str, ...] = (
    "WINEPREFIX",
    "WINEFSYNC",
    "WINEESYNC",
    "WINE_NTSYNC",
    "WINEDLLPATH",
    "LD_LIBRARY_PATH",
    "DISPLAY",
    "XAUTHORITY",
)

_SHIM_ENV_KEYS: tuple[str, ...] = (
    "LD_PRELOAD",
    "WINE_BG_SHIM_FLAG",
    "WINE_BG_SHIM_ALWAYS",
    "WINE_BG_SHIM_LOG",
)


def read_proc_environ(pid: int) -> dict[str, str]:
    """见 docs/INTERFACE_LINUX.md §1.9。"""
    if not pid or int(pid) <= 0:
        return {}
    try:
        raw = Path(f"/proc/{int(pid)}/environ").read_bytes()
    except OSError:
        return {}
    env: dict[str, str] = {}
    for entry in raw.split(b"\x00"):
        if b"=" not in entry:
            continue
        k, v = entry.split(b"=", 1)
        env[k.decode("utf-8", errors="replace")] = v.decode("utf-8", errors="replace")
    return env


def detect_wine_binary(game_env: dict[str, str], pid: int = 0) -> str | None:
    """见 docs/INTERFACE_LINUX.md §1.9。"""
    override = os.environ.get("OK_AP_WINE_BIN", "").strip()
    if override and os.path.isfile(override) and os.access(override, os.X_OK):
        return override

    dll_path = game_env.get("WINEDLLPATH", "")
    for item in dll_path.split(":"):
        item = item.strip()
        if not item:
            continue
        norm = item.replace("\\", "/")
        if "/lib/wine" in norm:
            files_dir = norm.split("/lib/wine", 1)[0]
            candidate = os.path.join(files_dir, "bin", "wine")
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate

    if pid and int(pid) > 0:
        with suppress(OSError):
            exe_target = os.readlink(f"/proc/{int(pid)}/exe")
            base = os.path.dirname(exe_target)
            for candidate in (
                os.path.join(base, "wine"),
                os.path.join(os.path.dirname(base), "bin", "wine"),
            ):
                if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                    return candidate

    return shutil.which("wine")


def detect_shim_env(game_env: dict[str, str], pid: int = 0) -> dict[str, str]:
    """见 docs/INTERFACE_LINUX.md §1.9。"""
    out: dict[str, str] = {}
    for key in _SHIM_ENV_KEYS:
        val = game_env.get(key)
        if val:
            out[key] = val

    mapped_shim = ""
    if pid and int(pid) > 0 and "LD_PRELOAD" not in out:
        with suppress(OSError):
            maps_text = Path(f"/proc/{int(pid)}/maps").read_text(encoding="utf-8", errors="replace")
            for line in maps_text.splitlines():
                if "libwine_bg_shim.so" in line:
                    parts = line.split()
                    if parts and parts[-1].endswith("libwine_bg_shim.so"):
                        mapped_shim = parts[-1]
                        break

    if mapped_shim and os.path.isfile(mapped_shim):
        out["LD_PRELOAD"] = mapped_shim
        out.setdefault("WINE_BG_SHIM_FLAG", platform_config.WINE_BG_SHIM_FLAG_PATH)
    elif "LD_PRELOAD" in out and "libwine_bg_shim.so" in out["LD_PRELOAD"]:
        if "WINE_BG_SHIM_ALWAYS" not in out and "WINE_BG_SHIM_FLAG" not in out:
            out["WINE_BG_SHIM_FLAG"] = platform_config.WINE_BG_SHIM_FLAG_PATH
    return out


def resolve_win32_vk(key_name: str) -> tuple[int, bool]:
    """见 docs/INTERFACE_LINUX.md §1.9。"""
    from src.interaction.key_mapping import KEYS, normalize_key

    norm = normalize_key(key_name)
    if norm not in KEYS:
        raise ValueError(f"Unsupported Win32 key: {key_name!r}")
    _, _, vk = KEYS[norm]
    return int(vk), norm in _EXTENDED_KEYS


def split_mouse_rel_steps(
    dx: int,
    dy: int,
    requested_steps: int = 1,
    max_step: int | None = None,
) -> int:
    """见 docs/INTERFACE_LINUX.md §1.9。"""
    cap = platform_config.WINE_MOUSE_REL_MAX_STEP if max_step is None else int(max_step)
    cap = max(1, cap)
    peak = max(abs(int(dx)), abs(int(dy)))
    min_needed = math.ceil(peak / cap) if peak > 0 else 1
    return max(1, int(requested_steps), min_needed)


def _parse_hex_hwnd(value: Any) -> int:
    if isinstance(value, int):
        return value
    s = str(value or "").strip()
    if not s:
        return 0
    try:
        return int(s, 16) if s.lower().startswith("0x") else int(s)
    except ValueError:
        return 0


def _close_weak_bridge(ref: weakref.ReferenceType[WineBridgeBackend]) -> None:
    obj = ref()
    if obj is not None:
        with suppress(Exception):
            obj.close()


class WineBridgeBackend:
    """见 docs/INTERFACE_LINUX.md §1.9。"""

    def __init__(self, x11: X11Backend | None = None):
        self._lock = threading.RLock()
        self._x11 = x11
        self._proc: subprocess.Popen[str] | None = None
        self._sock: socket.socket | None = None
        self._sock_file = None
        self._prefix_key: tuple[str, str] | None = None
        self._hwnd_map: dict[int, str] = {}
        self._client_origins: dict[int, tuple[int, int]] = {}
        self._client_rects: dict[int, tuple[int, int, int, int]] = {}
        self._x11_bounds_snapshot: dict[int, tuple[int, int, int, int]] = {}
        self._pressed_keys: dict[str, tuple[int, bool]] = {}
        self._pressed_buttons: set[str] = set()
        self._ping_cache: tuple[float, dict[str, Any]] | None = None
        self._closed = False
        atexit.register(_close_weak_bridge, weakref.ref(self))

    def _get_x11(self) -> X11Backend:
        if self._x11 is None:
            from src.platform.linux_x11 import get_default_x11_backend

            self._x11 = get_default_x11_backend()
        return self._x11

    def _is_connected(self) -> bool:
        return self._sock is not None and (self._proc is None or self._proc.poll() is None)

    def _start_process(self, wine_bin: str, bridge_exe: Path, env: dict[str, str]) -> None:
        q: queue.Queue[str] = queue.Queue()
        proc = subprocess.Popen(
            [wine_bin, str(bridge_exe)],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )

        def _reader(stream) -> None:
            if stream is None:
                return
            for line in stream:
                q.put(line.rstrip("\n"))

        threading.Thread(target=_reader, args=(proc.stdout,), daemon=True).start()
        threading.Thread(target=_reader, args=(proc.stderr,), daemon=True).start()

        deadline = time.monotonic() + platform_config.WINE_BRIDGE_STARTUP_TIMEOUT_SECONDS
        ready_line: str | None = None
        while time.monotonic() < deadline:
            try:
                line = q.get(timeout=0.1)
                if line.startswith("READY "):
                    ready_line = line
                    break
            except queue.Empty:
                if proc.poll() is not None:
                    break

        if not ready_line:
            with suppress(Exception):
                proc.terminate()
                proc.wait(timeout=2)
            raise RuntimeError("wine_bridge.exe did not emit READY within timeout")

        port = int(ready_line.split()[1])
        sock = socket.create_connection(
            ("127.0.0.1", port),
            timeout=platform_config.WINE_BRIDGE_RPC_TIMEOUT_SECONDS,
        )
        sock.settimeout(platform_config.WINE_BRIDGE_RPC_TIMEOUT_SECONDS)
        self._proc = proc
        self._sock = sock
        self._sock_file = sock.makefile("r", encoding="utf-8")
        self._ping_cache = None

    def _rpc_locked(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self._sock is None or self._sock_file is None:
            raise RuntimeError("WineBridgeBackend is not connected")
        raw = (json.dumps(payload) + "\n").encode("utf-8")
        self._sock.sendall(raw)
        line = self._sock_file.readline()
        if not line:
            raise RuntimeError("wine_bridge.exe closed RPC connection")
        data = json.loads(line)
        if not isinstance(data, dict):
            raise RuntimeError(f"Unexpected RPC response: {data!r}")
        return data

    def _rpc(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            return self._rpc_locked(payload)

    def _ping(self, *, use_cache: bool = False) -> dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            if use_cache and self._ping_cache is not None:
                ts, cached = self._ping_cache
                if now - ts < platform_config.WINE_BRIDGE_PING_CACHE_SECONDS:
                    return cached
            resp = self._rpc_locked({"cmd": "ping"})
            self._ping_cache = (now, resp)
            return resp

    def _match_hwnd_locked(self, wid: int, windows: list[dict[str, Any]]) -> dict[str, Any] | None:
        if not windows:
            return None
        x11 = self._get_x11()
        title = x11.get_window_title(wid).strip()
        _, _, _, _, cw, ch, _ = x11.get_window_bounds(wid)

        exact = [
            w for w in windows if title and str(w.get("title", "")).strip() == title and w.get("width") == cw and w.get("height") == ch
        ]
        if exact:
            return exact[0]
        by_title = [w for w in windows if title and str(w.get("title", "")).strip() == title]
        if by_title:
            return max(by_title, key=lambda w: int(w.get("width", 0)) * int(w.get("height", 0)))
        by_unity = [w for w in windows if str(w.get("class", "")) == "UnityWndClass"]
        if by_unity:
            return max(by_unity, key=lambda w: int(w.get("width", 0)) * int(w.get("height", 0)))
        return max(windows, key=lambda w: int(w.get("width", 0)) * int(w.get("height", 0)))

    def is_attached(self, wid: int) -> bool:
        """见 docs/INTERFACE_LINUX.md §1.9。"""
        with self._lock:
            return bool(not self._closed and self._is_connected() and int(wid) in self._hwnd_map)

    def _record_matched_window_locked(
        self,
        wid_int: int,
        matched: dict[str, Any],
        x11_bounds: tuple[int, int, int, int] | None = None,
    ) -> str | None:
        hwnd = str(matched.get("hwnd", "")).strip()
        if not hwnd:
            return None
        cx = int(matched.get("x", 0))
        cy = int(matched.get("y", 0))
        cw = int(matched.get("width", 0))
        ch = int(matched.get("height", 0))
        self._hwnd_map[wid_int] = hwnd
        self._client_origins[wid_int] = (cx, cy)
        if cw > 0 and ch > 0:
            self._client_rects[wid_int] = (cx, cy, cw, ch)
        if x11_bounds is None:
            with suppress(Exception):
                xx, xy, xw, xh, _, _, _ = self._get_x11().get_window_bounds(wid_int)
                if xw > 0 and xh > 0:
                    self._x11_bounds_snapshot[wid_int] = (xx, xy, xw, xh)
        else:
            self._x11_bounds_snapshot[wid_int] = x11_bounds
        return hwnd

    def attach(self, wid: int) -> str | None:
        """见 docs/INTERFACE_LINUX.md §1.9。"""
        wid_int = int(wid)
        if wid_int <= 0:
            return None
        with self._lock:
            if self._closed:
                return None
            x11 = self._get_x11()
            pid = x11.get_window_pid(wid_int)
            game_env = read_proc_environ(pid) if pid > 0 else {}
            wine_prefix = game_env.get("WINEPREFIX", "").rstrip("/")
            if not wine_prefix:
                logger.warning(f"Wine window {hex(wid_int)} (pid={pid}) has no WINEPREFIX in environ")
                return None

            bridge_exe = platform_config.WINE_BRIDGE_EXE_PATH
            if not bridge_exe.is_file():
                logger.warning(f"wine_bridge.exe not found at {bridge_exe}")
                return None

            wine_bin = detect_wine_binary(game_env, pid=pid)
            if not wine_bin:
                logger.warning(f"Unable to locate wine binary for pid={pid}")
                return None

            key = (wine_prefix, wine_bin)
            if self._prefix_key != key or not self._is_connected():
                self._teardown_locked()
                env = os.environ.copy()
                env.pop("WAYLAND_DISPLAY", None)
                for k in _WINE_PROPAGATE_ENV_KEYS:
                    if k in game_env:
                        env[k] = game_env[k]
                env["WINEDEBUG"] = "-all"
                shim_env = detect_shim_env(game_env, pid=pid)
                env.update(shim_env)
                self._start_process(wine_bin, bridge_exe, env)
                self._prefix_key = key
                logger.info(
                    f"Attached wine_bridge.exe for prefix={wine_prefix} shim={bool(shim_env.get('LD_PRELOAD'))}"
                )

            resp = self._rpc_locked({"cmd": "list_windows"})
            matched = self._match_hwnd_locked(wid_int, list(resp.get("windows") or []))
            if matched is None:
                return None
            return self._record_matched_window_locked(wid_int, matched)

    def _ensure_hwnd(self, wid: int) -> str | None:
        with self._lock:
            cached = self._hwnd_map.get(int(wid))
            if cached and self._is_connected():
                return cached
        return self.attach(wid)

    def is_wine_foreground(self, wid: int) -> bool:
        """见 docs/INTERFACE_LINUX.md §1.9。"""
        hwnd = self._ensure_hwnd(wid)
        if not hwnd:
            return False
        try:
            ping = self._ping(use_cache=True)
        except Exception as exc:
            logger.debug(f"wine_bridge ping failed: {exc}")
            return False
        fg_val = _parse_hex_hwnd(ping.get("fg"))
        return fg_val != 0 and fg_val == _parse_hex_hwnd(hwnd)

    def focus_window(self, wid: int) -> bool:
        """见 docs/INTERFACE_LINUX.md §1.9。"""
        hwnd = self._ensure_hwnd(wid)
        if not hwnd:
            return False
        resp = self._rpc({"cmd": "focus", "hwnd": hwnd})
        with self._lock:
            self._ping_cache = None
        return bool(resp.get("ok"))

    def get_cursor_pos(self) -> tuple[int, int]:
        """见 docs/INTERFACE_LINUX.md §1.9。"""
        ping = self._ping(use_cache=False)
        cur = ping.get("cursor") or [0, 0]
        return int(cur[0]), int(cur[1])

    def get_client_rect(
        self,
        wid: int,
        *,
        x11_bounds: tuple[int, int, int, int] | None = None,
    ) -> tuple[int, int, int, int] | None:
        """见 docs/INTERFACE_LINUX.md §1.9。"""
        wid_int = int(wid)
        if wid_int <= 0:
            return None
        with self._lock:
            if self._closed:
                return None
            if self._is_connected() and wid_int in self._hwnd_map:
                cached = self._client_rects.get(wid_int)
                if cached is not None and (
                    x11_bounds is None or self._x11_bounds_snapshot.get(wid_int) == x11_bounds
                ):
                    return cached
                try:
                    resp = self._rpc_locked({"cmd": "list_windows"})
                    windows = list(resp.get("windows") or [])
                    target_val = _parse_hex_hwnd(self._hwnd_map[wid_int])
                    matched = next(
                        (w for w in windows if target_val != 0 and _parse_hex_hwnd(w.get("hwnd")) == target_val),
                        None,
                    )
                    if matched is None:
                        matched = self._match_hwnd_locked(wid_int, windows)
                    if matched is not None:
                        self._record_matched_window_locked(wid_int, matched, x11_bounds=x11_bounds)
                except Exception as exc:
                    logger.debug(f"wine_bridge get_client_rect refresh failed: {exc}")
                    return cached
                return self._client_rects.get(wid_int)
        if not self.attach(wid_int):
            return None
        with self._lock:
            return self._client_rects.get(wid_int)

    def get_client_crop(
        self,
        wid: int,
        x11_bounds: tuple[int, int, int, int],
    ) -> tuple[int, int, int, int] | None:
        """见 docs/INTERFACE_LINUX.md §1.9。"""
        xx, xy, xw, xh = x11_bounds
        if xw <= 0 or xh <= 0:
            return None
        rect = self.get_client_rect(wid, x11_bounds=x11_bounds)
        if rect is None:
            return None
        cx, cy, cw, ch = rect
        ox = cx - xx
        oy = cy - xy
        if cw <= 0 or ch <= 0 or ox < 0 or oy < 0 or ox + cw > xw or oy + ch > xh:
            return None
        return (ox, oy, cw, ch)

    def client_to_screen(self, wid: int, x: int, y: int) -> tuple[int, int]:
        """见 docs/INTERFACE_LINUX.md §1.9。"""
        wid_int = int(wid)
        with self._lock:
            ox, oy = self._client_origins.get(wid_int, (0, 0))
        return ox + int(x), oy + int(y)

    def key_down(self, key: str) -> bool:
        """见 docs/INTERFACE_LINUX.md §1.9。"""
        vk, extended = resolve_win32_vk(key)
        resp = self._rpc({"cmd": "key_down", "vk": vk, "scan": 0, "extended": extended})
        ok = bool(resp.get("ok"))
        if ok:
            with self._lock:
                self._pressed_keys[str(key).lower()] = (vk, extended)
        return ok

    def key_up(self, key: str) -> bool:
        """见 docs/INTERFACE_LINUX.md §1.9。"""
        vk, extended = resolve_win32_vk(key)
        resp = self._rpc({"cmd": "key_up", "vk": vk, "scan": 0, "extended": extended})
        with self._lock:
            self._pressed_keys.pop(str(key).lower(), None)
        return bool(resp.get("ok"))

    def mouse_move_abs(self, x: int, y: int) -> bool:
        """见 docs/INTERFACE_LINUX.md §1.9。"""
        resp = self._rpc({"cmd": "mouse_move_abs", "x": int(x), "y": int(y)})
        with self._lock:
            self._ping_cache = None
        return bool(resp.get("ok"))

    def mouse_move_rel(self, dx: int, dy: int, *, steps: int = 1, delay_ms: int = 0) -> bool:
        """见 docs/INTERFACE_LINUX.md §1.9。"""
        eff_steps = split_mouse_rel_steps(dx, dy, requested_steps=steps)
        resp = self._rpc(
            {
                "cmd": "mouse_move_rel",
                "dx": int(dx),
                "dy": int(dy),
                "steps": eff_steps,
                "delay_ms": max(0, int(delay_ms)),
            }
        )
        return bool(resp.get("ok"))

    def post_mouse_down(self, wid: int, x: int, y: int, button: str = "left") -> bool:
        """见 docs/INTERFACE_LINUX.md §1.9。"""
        btn = button.lower().strip()
        if btn not in ("left", "right"):
            raise ValueError(f"post_mouse_down only supports left/right, got {button!r}")
        hwnd = self._ensure_hwnd(wid)
        if not hwnd:
            return False
        resp = self._rpc({"cmd": "post_mouse_down", "hwnd": hwnd, "x": int(x), "y": int(y), "button": btn})
        ok = bool(resp.get("ok"))
        if ok:
            with self._lock:
                self._pressed_buttons.add(btn)
        return ok

    def post_mouse_up(self, wid: int, x: int, y: int, button: str = "left") -> bool:
        """见 docs/INTERFACE_LINUX.md §1.9。"""
        btn = button.lower().strip()
        if btn not in ("left", "right"):
            raise ValueError(f"post_mouse_up only supports left/right, got {button!r}")
        hwnd = self._ensure_hwnd(wid)
        if not hwnd:
            return False
        resp = self._rpc({"cmd": "post_mouse_up", "hwnd": hwnd, "x": int(x), "y": int(y), "button": btn})
        with self._lock:
            self._pressed_buttons.discard(btn)
        return bool(resp.get("ok"))

    def mouse_down(self, button: str = "left") -> bool:
        """见 docs/INTERFACE_LINUX.md §1.9。"""
        btn = button.lower().strip()
        if btn not in ("left", "right", "middle"):
            raise ValueError(f"Unsupported mouse button: {button!r}")
        resp = self._rpc({"cmd": "mouse_down", "button": btn})
        ok = bool(resp.get("ok"))
        if ok:
            with self._lock:
                self._pressed_buttons.add(btn)
        return ok

    def mouse_up(self, button: str = "left") -> bool:
        """见 docs/INTERFACE_LINUX.md §1.9。"""
        btn = button.lower().strip()
        if btn not in ("left", "right", "middle"):
            raise ValueError(f"Unsupported mouse button: {button!r}")
        resp = self._rpc({"cmd": "mouse_up", "button": btn})
        with self._lock:
            self._pressed_buttons.discard(btn)
        return bool(resp.get("ok"))

    def mouse_wheel(self, delta: int) -> bool:
        """见 docs/INTERFACE_LINUX.md §1.9。"""
        resp = self._rpc({"cmd": "mouse_wheel", "delta": int(delta)})
        return bool(resp.get("ok"))

    def release_all(self) -> None:
        """见 docs/INTERFACE_LINUX.md §1.9。"""
        with self._lock:
            keys = list(self._pressed_keys.items())
            self._pressed_keys.clear()
            buttons = list(self._pressed_buttons)
            self._pressed_buttons.clear()
        if not self._is_connected():
            return
        for _, (vk, extended) in keys:
            with suppress(Exception):
                self._rpc({"cmd": "key_up", "vk": vk, "scan": 0, "extended": extended})
        for btn in buttons:
            with suppress(Exception):
                self._rpc({"cmd": "mouse_up", "button": btn})

    def _teardown_locked(self) -> None:
        if self._sock is not None:
            with suppress(Exception):
                self._rpc_locked({"cmd": "quit"})
        if self._sock_file is not None:
            with suppress(Exception):
                self._sock_file.close()
            self._sock_file = None
        if self._sock is not None:
            with suppress(Exception):
                self._sock.close()
            self._sock = None
        if self._proc is not None:
            proc, self._proc = self._proc, None
            with suppress(Exception):
                proc.wait(timeout=2)
            if proc.poll() is None:
                with suppress(Exception):
                    proc.terminate()
                    proc.wait(timeout=2)
        self._hwnd_map.clear()
        self._client_origins.clear()
        self._client_rects.clear()
        self._x11_bounds_snapshot.clear()
        self._prefix_key = None
        self._ping_cache = None

    def close(self) -> None:
        """见 docs/INTERFACE_LINUX.md §1.9。"""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self.release_all()
            self._teardown_locked()


_DEFAULT_LOCK = threading.Lock()
_DEFAULT_BRIDGE: WineBridgeBackend | None = None
_FAILED_WINDOWS: dict[int, float] = {}


def get_wine_bridge(x11: X11Backend | None = None) -> WineBridgeBackend:
    """见 docs/INTERFACE_LINUX.md §1.9。"""
    global _DEFAULT_BRIDGE
    with _DEFAULT_LOCK:
        if _DEFAULT_BRIDGE is None:
            _DEFAULT_BRIDGE = WineBridgeBackend(x11=x11)
        elif x11 is not None and _DEFAULT_BRIDGE._x11 is None:
            _DEFAULT_BRIDGE._x11 = x11
        return _DEFAULT_BRIDGE


def resolve_wine_bridge_for_window(wid: int, x11: X11Backend | None = None) -> WineBridgeBackend | None:
    """见 docs/INTERFACE_LINUX.md §1.9。"""
    mode = os.environ.get("OK_AP_LINUX_INPUT", "").strip().lower() or platform_config.DEFAULT_INPUT_BACKEND
    if mode in ("uinput", "xtest"):
        return None
    wid_int = int(wid or 0)
    if wid_int <= 0:
        return None
    if not platform_config.WINE_BRIDGE_EXE_PATH.is_file():
        if mode == "wine":
            logger.warning(f"wine mode requested but {platform_config.WINE_BRIDGE_EXE_PATH} is missing")
        return None

    with _DEFAULT_LOCK:
        cached_bridge = _DEFAULT_BRIDGE
    if cached_bridge is not None and cached_bridge.is_attached(wid_int):
        return cached_bridge

    x11_backend = x11
    if x11_backend is None:
        from src.platform.linux_x11 import get_default_x11_backend

        x11_backend = get_default_x11_backend()
    if not x11_backend.is_wine_window(wid_int):
        return None

    now = time.monotonic()
    last_fail = _FAILED_WINDOWS.get(wid_int, 0.0)
    if mode != "wine" and last_fail and (now - last_fail) < 5.0:
        return None

    bridge = get_wine_bridge(x11=x11_backend)
    try:
        hwnd = bridge.attach(wid_int)
    except Exception as exc:
        logger.warning(f"wine_bridge attach failed for {hex(wid_int)} ({exc}); falling back")
        _FAILED_WINDOWS[wid_int] = now
        return None
    if not hwnd:
        _FAILED_WINDOWS[wid_int] = now
        return None
    _FAILED_WINDOWS.pop(wid_int, None)
    return bridge
