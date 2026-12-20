"""见 docs/INTERFACE_LINUX.md §1.6 与 §5。"""

from __future__ import annotations

import os
import threading
import time
from contextlib import suppress

from ok.device.capture_methods.base import BaseWindowsCaptureMethod

from src.platform import config as platform_config
from src.platform import get_logger
from src.platform.linux_x11 import (
    HwndInfo,
    X11Backend,
    X11ShmGrabber,
    _match_class_pattern,
    _read_proc_info,
    get_default_x11_backend,
    get_pid_mute,
    process_exe_candidates,
    set_pid_mute,
)

logger = get_logger(__name__)


def _get_crop_point(frame_width: int, frame_height: int, target_width: int, target_height: int) -> tuple[int, int]:
    x = round((frame_width - target_width) / 2)
    y = (frame_height - target_height) - x
    return x, y


def _resolve_wine_bridge(wid: int, x11: X11Backend | None = None):
    with suppress(Exception):
        from src.platform.linux_wine_bridge import resolve_wine_bridge_for_window

        return resolve_wine_bridge_for_window(wid, x11=x11)
    return None


def _get_window_bounds_with_wine(
    wid: int,
    x11: X11Backend,
) -> tuple[int, int, int, int, int, int, float, int, int]:
    xx, xy, xw, xh, cw, ch, scaling = x11.get_window_bounds(wid)
    if xw > 0 and xh > 0:
        bridge = _resolve_wine_bridge(wid, x11=x11)
        if bridge is not None:
            crop = bridge.get_client_crop(wid, (xx, xy, xw, xh))
            if crop is not None:
                ox, oy, wine_cw, wine_ch = crop
                return xx + ox, xy + oy, xw, xh, wine_cw, wine_ch, scaling, ox, oy
    return xx, xy, xw, xh, cw, ch, scaling, 0, 0


def _same_install(path: str, main_path: str) -> bool:
    if not path or not main_path:
        return False
    norm_path = os.path.normcase(os.path.normpath(path))
    norm_main = os.path.normcase(os.path.normpath(main_path))
    return norm_path == norm_main or norm_path.startswith(os.path.dirname(norm_main) + os.sep)


def is_window_in_screen_bounds(
    window_left: int,
    window_top: int,
    window_width: int,
    window_height: int,
    monitors_bounds: list[tuple[int, int, int, int]],
) -> bool:
    """见 docs/INTERFACE_LINUX.md §1.6 与 §2。"""
    tol = platform_config.MONITOR_BOUNDARY_TOLERANCE_PX
    window_right = window_left + window_width
    window_bottom = window_top + window_height
    for monitor_left, monitor_top, monitor_right, monitor_bottom in monitors_bounds:
        if (
            window_left >= monitor_left - tol
            and window_top >= monitor_top - tol
            and window_right <= monitor_right + tol
            and window_bottom <= monitor_bottom + tol
        ):
            return True
    return False


def check_pos(
    x: int,
    y: int,
    width: int,
    height: int,
    monitors_bounds: list[tuple[int, int, int, int]],
) -> bool:
    return width >= 0 and height >= 0 and is_window_in_screen_bounds(x, y, width, height, monitors_bounds)


class _LinuxUser32Proxy:
    """见 docs/INTERFACE_LINUX.md §1.6。"""

    def IsIconic(self, hwnd: int) -> int:
        return 1 if get_default_x11_backend().is_window_iconic(int(hwnd)) else 0

    def GetForegroundWindow(self) -> int:
        return get_default_x11_backend().get_foreground_window()

    def GetSystemMetrics(self, index: int) -> int:
        sw, sh = get_default_x11_backend().screen_size()
        if index == 0:
            return sw
        if index == 1:
            return sh
        if index in (68, 69):
            return 4
        return 0


class LinuxWindowBackend:
    """见 docs/INTERFACE_LINUX.md §1.6。"""

    WINDOWS_BUILD_NUMBER: int = -1
    user32 = _LinuxUser32Proxy()

    @staticmethod
    def windows_graphics_available() -> bool:
        return False

    @staticmethod
    def is_window_minimized(hwnd: int) -> bool:
        if not hwnd:
            return False
        return get_default_x11_backend().is_window_iconic(int(hwnd))

    @staticmethod
    def get_exe_by_hwnd(hwnd: int) -> tuple[str, str, list[str] | str]:
        if not hwnd:
            return "", "", ""
        x11 = get_default_x11_backend()
        if not x11.is_window(int(hwnd)):
            return "", "", ""
        pid = x11.get_window_pid(int(hwnd))
        if pid <= 0:
            return "", "", ""
        name, full_path, _ = process_exe_candidates(pid)
        args, _, _ = _read_proc_info(pid)
        return name, full_path, args

    @staticmethod
    def get_window_bounds(hwnd: int) -> tuple[int, int, int, int, int, int, float]:
        if not hwnd:
            return 0, 0, 0, 0, 0, 0, 1.0
        return _get_window_bounds_with_wine(int(hwnd), get_default_x11_backend())[:7]

    @staticmethod
    def is_foreground_window(hwnd: int) -> bool:
        if not hwnd:
            return False
        x11 = get_default_x11_backend()
        wid = int(hwnd)
        if not x11.is_window_visible(wid):
            return False
        if x11.get_foreground_window() == wid:
            return True
        bridge = _resolve_wine_bridge(wid, x11=x11)
        return bool(bridge is not None and bridge.is_wine_foreground(wid))

    @staticmethod
    def sort_hwnds_top_to_bottom(hwnds: list) -> list:
        if not hwnds:
            return hwnds
        hwnd_map = {info[0]: info for info in hwnds}
        ordered = []
        seen: set[int] = set()
        try:
            for wid in get_default_x11_backend().get_stacking_order():
                if wid in hwnd_map and wid not in seen:
                    ordered.append(hwnd_map[wid])
                    seen.add(wid)
                    if len(seen) == len(hwnd_map):
                        break
        except Exception as exc:
            logger.debug(f"sort_hwnds_top_to_bottom failed: {exc}")
        ordered.extend(info for info in hwnds if info[0] not in seen)
        return ordered

    @staticmethod
    def expand_clickable_hwnds(hwnds: list, main_hwnd: int = 0, top_hwnd_class=None) -> list:
        return list(hwnds)

    @staticmethod
    def find_overlay_hwnds(main, top_hwnd_class) -> list:
        main_info = main if isinstance(main, HwndInfo) else HwndInfo(*main)
        if not top_hwnd_class:
            return [main_info]
        x11 = get_default_x11_backend()
        overlays: list[HwndInfo] = []
        for info in x11.list_windows():
            if info.wid == main_info.hwnd or not info.visible:
                continue
            if not _match_class_pattern(info.wm_class, top_hwnd_class):
                continue
            if _same_install(info.exe_full_path, main_info.full_path):
                _, _, _, _, cw, ch, scaling = x11.get_window_bounds(info.wid)
                class_str = info.wm_class[1] or info.wm_class[0]
                overlays.append(
                    HwndInfo(info.wid, info.exe_full_path, cw, ch, info.x, info.y, info.title, class_str, scaling)
                )
        if not overlays:
            return [main_info]
        return LinuxWindowBackend.sort_hwnds_top_to_bottom([*overlays, main_info])

    @staticmethod
    def show_title_bar(hwnd: int) -> bool:
        return get_default_x11_backend().show_title_bar(int(hwnd))

    @staticmethod
    def hide_title_bar(hwnd: int) -> tuple[int, int] | None:
        return get_default_x11_backend().hide_title_bar(int(hwnd))

    @staticmethod
    def set_window_style(hwnd: int, style: int, ex_style: int) -> bool:
        return get_default_x11_backend().set_window_style(int(hwnd), int(style), int(ex_style))

    @staticmethod
    def resize_window(hwnd: int, width: int, height: int) -> bool:
        return get_default_x11_backend().resize_window(int(hwnd), int(width), int(height))

    @staticmethod
    def enum_child_windows(biggest, frame_aspect_ratio: float, frame_width: int, frame_height: int):
        if not biggest or frame_aspect_ratio <= 0:
            return None
        x11 = get_default_x11_backend()
        parent_wid = int(biggest[0])
        parent_area = biggest[2] * biggest[3]
        ratio_matches: list[tuple[float, tuple[int, int, int, int]]] = []
        for child in x11.get_child_windows(parent_wid):
            if not x11.is_window_visible(child):
                continue
            cx, cy, _, _, cw, ch, _ = x11.get_window_bounds(child)
            if ch <= 0 or cw <= 0:
                continue
            ratio = cw / ch
            diff = abs(ratio - frame_aspect_ratio)
            support = diff <= 0.01 * frame_aspect_ratio
            percent = (cw * ch) / parent_area if parent_area > 0 else 0.0
            x_offset = cx - biggest[4]
            y_offset = cy - biggest[5]
            if (
                (support and percent >= 0.7)
                or (frame_width > 0 and cw == frame_width)
                or (frame_height > 0 and ch == frame_height)
            ):
                ratio_matches.append((diff, (x_offset, y_offset, cw, ch)))
        if ratio_matches:
            ratio_matches.sort(key=lambda item: item[0])
            return ratio_matches[0][1]
        return None

    @staticmethod
    def find_hwnd(
        title,
        exe_names,
        frame_width: int = 0,
        frame_height: int = 0,
        player_id: int = -1,
        class_name=None,
        selected_hwnd: int = 0,
        top_hwnd_class=None,
        last_hwnd: int = 0,
    ):
        return get_default_x11_backend().find_hwnd(
            title,
            exe_names,
            frame_width=frame_width,
            frame_height=frame_height,
            player_id=player_id,
            class_name=class_name,
            selected_hwnd=selected_hwnd,
            top_hwnd_class=top_hwnd_class,
            last_hwnd=last_hwnd,
        )

    @staticmethod
    def find_all_visible_windows() -> list[tuple[int, str, str, str]]:
        x11 = get_default_x11_backend()
        result: list[tuple[int, str, str, str]] = []
        for info in x11.list_windows():
            if not info.visible:
                continue
            if not info.title or not info.title.strip():
                continue
            result.append((info.wid, info.title, info.exe_name, info.exe_full_path))
        return result


class LinuxHwndWindow:
    """见 docs/INTERFACE_LINUX.md §1.6。"""

    def __init__(
        self,
        exit_event,
        title,
        exe_name=None,
        frame_width: int = 0,
        frame_height: int = 0,
        player_id: int = -1,
        hwnd_class=None,
        global_config=None,
        device_manager=None,
        top_hwnd_class=None,
        *,
        x11: X11Backend | None = None,
    ):
        super().__init__()
        self._x11 = x11
        self.app_exit_event = exit_event if exit_event is not None else threading.Event()
        self.exe_names = None
        self.visible_monitors: list = []
        self.device_manager = device_manager
        self.to_handle_mute = True
        self.stop_event = threading.Event()
        self.visible = False
        self.player_id = player_id
        self.window_width = 0
        self.window_height = 0
        self.client_width = 0
        self.client_height = 0
        self.x = 0
        self.y = 0
        self.width = 0
        self.height = 0
        self.hwnd = 0
        self.frame_width = 0
        self.frame_height = 0
        self.exists = False
        self.title = None
        self.exe_full_path = None
        self.real_width = 0
        self.real_height = 0
        self.real_x_offset = 0
        self.real_y_offset = 0
        self.scaling = 1.0
        self.frame_aspect_ratio = 0.0
        self.last_mute_check = 0.0
        self.hwnds: list = []
        self.top_hwnd = 0
        self.top_offset_x = 0
        self.top_offset_y = 0

        self.hwnd_class = hwnd_class
        self.top_hwnd_class = top_hwnd_class
        self.pos_valid = False
        self._hwnd_title = ""
        self.monitors_bounds = self._get_x11().get_monitors()

        self._enforced_size: tuple[int, int] | None = None
        self._enforce_mismatch_since = 0.0
        self._enforce_last_resize = 0.0
        self._enforce_interval = platform_config.ENFORCE_MIN_INTERVAL_SECONDS
        self._frame_size: tuple[int, int] | None = None
        self._frame_size_time = 0.0
        self._style_before_borderless: tuple[int, int, int] | None = None
        self._wine_client_offset: tuple[int, int] = (0, 0)

        self.global_config = global_config
        self.mute_option = self._init_mute_option(global_config)

        self.update_window(title, exe_name, frame_width, frame_height, player_id, hwnd_class, top_hwnd_class)
        self.thread = threading.Thread(
            target=self.update_window_size,
            name="linux_update_window_size",
            daemon=True,
        )
        self.thread.start()

    def _get_x11(self) -> X11Backend:
        if self._x11 is None:
            self._x11 = get_default_x11_backend()
        return self._x11

    def _init_mute_option(self, global_config):
        if global_config is None:
            return {}
        try:
            from ok.util.GlobalConfig import basic_options

            option = global_config.get_config(basic_options)
            if option is not None:
                option.validator = self.validate_mute_config
                return option
        except Exception as exc:
            logger.debug(f"LinuxHwndWindow basic_options unavailable: {exc}")
        return {}

    def _get_basic_option(self, key: str):
        if self.global_config is not None:
            with suppress(Exception):
                cfg = self.global_config.get_config("Basic Options")
                if cfg is not None:
                    return cfg.get(key)
        if hasattr(self.mute_option, "get"):
            return self.mute_option.get(key)
        return None

    def validate_mute_config(self, key: str, value):
        if key == "Mute Game while in Background" and self.hwnd:
            if value:
                self.handle_mute(value)
            else:
                pid = self._get_x11().get_window_pid(self.hwnd)
                if pid > 0:
                    set_pid_mute(pid, 0)
        return True, None

    def stop(self) -> None:
        try:
            self.stop_event.set()
            window_thread = getattr(self, "thread", None)
            if window_thread is not None and window_thread is not threading.current_thread():
                window_thread.join(timeout=1.0)
        except Exception as exc:
            logger.error(f"LinuxHwndWindow stop failed: {exc}")

    def _front_hwnd_candidates(self) -> list[int]:
        return list(dict.fromkeys(h for h in (self.top_hwnd, self.hwnd) if h))

    def _top_hwnd_info(self, hwnds: list):
        if not hwnds:
            return None
        for info in hwnds:
            if info[0] != self.hwnd:
                return info
        return hwnds[0]

    def bring_to_front(self) -> bool:
        x11 = self._get_x11()
        for refreshed in (False, True):
            hwnds = self._front_hwnd_candidates()
            if not hwnds:
                if not refreshed:
                    self.do_update_window_size()
                    continue
                logger.warning("bring_to_front failed: no hwnd found")
                return False

            invalid_hwnds: list[int] = []
            for wid in hwnds:
                if not x11.is_window(wid):
                    invalid_hwnds.append(wid)
                    continue
                bridge = _resolve_wine_bridge(wid, x11=x11)
                if bridge is not None:
                    if bridge.is_wine_foreground(wid):
                        return True
                    if bridge.focus_window(wid):
                        time.sleep(platform_config.WINE_FOCUS_SETTLE_SECONDS)
                        if bridge.is_wine_foreground(wid):
                            return True
                if x11.activate_window(wid):
                    deadline = time.monotonic() + platform_config.FOCUS_ACTIVATE_TIMEOUT_SECONDS
                    while time.monotonic() < deadline:
                        if self.is_foreground():
                            return True
                        time.sleep(platform_config.FOCUS_POLL_INTERVAL_SECONDS)
                    return True

            if invalid_hwnds and len(invalid_hwnds) == len(hwnds) and not refreshed:
                self.do_update_window_size()
                continue
            break
        return False

    def try_resize_to(self, resize_to, force: bool = False) -> bool:
        if not force and not self._get_basic_option("Auto Resize Game Window"):
            return False
        if not (self.hwnd and self.window_width > 0):
            return False
        self._show_window_frame()
        x11 = self._get_x11()
        screen_width, screen_height = x11.screen_size()
        _, _, window_width, window_height, width, height, _ = _get_window_bounds_with_wine(self.hwnd, x11)[:7]
        title_height = max(0, window_height - height)
        border = max(0, window_width - width)
        for resolution in resize_to:
            if screen_width >= border + resolution[0] and screen_height >= title_height + resolution[1]:
                return self._resize_window(resolution[0], resolution[1])
        for resolution in resize_to:
            if screen_width >= resolution[0] and screen_height >= resolution[1]:
                if not self._hide_window_frame():
                    return False
                return self._resize_window(resolution[0], resolution[1])
        return False

    def _resize_window(self, client_width: int, client_height: int) -> bool:
        ok = self._get_x11().resize_window(self.hwnd, client_width, client_height)
        self.do_update_window_size()
        return ok and self.client_width == client_width and self.client_height == client_height

    def _hide_window_frame(self) -> bool:
        previous = self._get_x11().hide_title_bar(self.hwnd)
        if previous is None:
            return False
        self._style_before_borderless = (self.hwnd, previous[0], previous[1])
        return True

    def _show_window_frame(self) -> None:
        saved = self._style_before_borderless
        self._style_before_borderless = None
        x11 = self._get_x11()
        if saved is not None and saved[0] == self.hwnd:
            x11.set_window_style(saved[0], saved[1], saved[2])
        else:
            x11.show_title_bar(self.hwnd)

    def enforce_size(self, size: tuple[int, int]) -> None:
        self._enforced_size = (int(size[0]), int(size[1]))
        self._enforce_mismatch_since = 0.0
        self._enforce_last_resize = time.time()
        self._enforce_interval = platform_config.ENFORCE_MIN_INTERVAL_SECONDS
        self._frame_size = None

    def report_frame_size(self, width: int, height: int, now: float | None = None) -> None:
        self._frame_size = (int(width), int(height))
        self._frame_size_time = time.time() if now is None else now

    def check_enforced_size(self, now: float | None = None) -> bool:
        size = self._enforced_size
        if size is None:
            return False
        current_now = time.time() if now is None else now
        if not self.hwnd or not self.exists or self.window_width <= 0:
            self._enforce_mismatch_since = 0.0
            return False
        frame_size = self._frame_size
        fresh = frame_size is not None and self._frame_size_time > self._enforce_last_resize
        if not fresh or frame_size == size or (self.client_width, self.client_height) == size:
            self._enforce_mismatch_since = 0.0
            if (
                self._enforce_interval > platform_config.ENFORCE_MIN_INTERVAL_SECONDS
                and current_now - self._enforce_last_resize >= platform_config.ENFORCE_STABLE_TIME_SECONDS
            ):
                self._enforce_interval = platform_config.ENFORCE_MIN_INTERVAL_SECONDS
            return False
        if not self._enforce_mismatch_since:
            self._enforce_mismatch_since = current_now
            return False
        if (
            current_now - self._enforce_mismatch_since < platform_config.ENFORCE_SETTLE_TIME_SECONDS
            or current_now - self._enforce_last_resize < self._enforce_interval
        ):
            return False
        self._enforce_last_resize = current_now
        self._enforce_mismatch_since = 0.0
        try:
            return bool(self.try_resize_to([size], force=True))
        finally:
            self._enforce_interval = min(self._enforce_interval * 2, platform_config.ENFORCE_MAX_INTERVAL_SECONDS)

    def update_window(
        self,
        title,
        exe_name,
        frame_width: int,
        frame_height: int,
        player_id: int = -1,
        hwnd_class=None,
        top_hwnd_class=None,
    ) -> None:
        self.player_id = player_id
        self.title = title
        self.exe_names = [exe_name] if isinstance(exe_name, str) else exe_name
        self.hwnd_class = hwnd_class
        self.top_hwnd_class = top_hwnd_class
        self.update_frame_size(frame_width, frame_height)

    def update_frame_size(self, width: int, height: int) -> None:
        if width != self.frame_width or height != self.frame_height:
            self.frame_width = width
            self.frame_height = height
            if width > 0 and height > 0:
                self.frame_aspect_ratio = width / height
        self.hwnd = 0
        self.do_update_window_size()

    def update_window_size(self) -> None:
        try:
            while not self.app_exit_event.is_set() and not self.stop_event.is_set():
                self.do_update_window_size()
                try:
                    self.check_enforced_size()
                except Exception as exc:
                    logger.error(f"check_enforced_size exception: {exc}")
                self.stop_event.wait(platform_config.WINDOW_POLL_INTERVAL_SECONDS)
            if self.hwnd and self._get_basic_option("Mute Game while in Background"):
                pid = self._get_x11().get_window_pid(self.hwnd)
                if pid > 0:
                    set_pid_mute(pid, 0)
        except Exception as exc:
            logger.error(f"update_window_size exception: {exc}")

    def get_abs_cords(self, x: int, y: int) -> tuple[int, int]:
        return self.x + x, self.y + y

    def get_capture_origin(self) -> tuple[int, int]:
        if self.real_x_offset != 0 or self.real_y_offset != 0:
            offset_x = self.real_x_offset
            offset_y = self.real_y_offset
        else:
            offset_x, offset_y = _get_crop_point(self.client_width, self.client_height, self.width, self.height)
        return self.x + offset_x, self.y + offset_y

    def get_top_window_cords(self, x: int, y: int) -> tuple[int, int]:
        return x - self.top_offset_x, y - self.top_offset_y

    @property
    def capture_target_signature(self) -> tuple:
        hwnds = tuple(hwnd_info[0] for hwnd_info in (self.hwnds or []))
        return (
            self.hwnd,
            self.top_hwnd,
            self.width,
            self.height,
            self.client_width,
            self.client_height,
            self.real_x_offset,
            self.real_y_offset,
            self.real_width,
            self.real_height,
            self._wine_client_offset,
            hwnds,
        )

    def do_update_window_size(self) -> None:
        try:
            x11 = self._get_x11()
            changed = False
            visible, x, y = self.visible, self.x, self.y
            window_width, window_height = self.window_width, self.window_height
            client_width, client_height = self.client_width, self.client_height
            width, height, scaling = self.width, self.height, self.scaling
            wine_ox, wine_oy = self._wine_client_offset
            eff_real_x, eff_real_y = self.real_x_offset, self.real_y_offset
            eff_real_w, eff_real_h = self.real_width, self.real_height

            dm_config = getattr(self.device_manager, "config", None) or {}
            selected_exe = dm_config.get("selected_exe") if hasattr(dm_config, "get") else None
            selected_hwnd = dm_config.get("selected_hwnd", 0) if hasattr(dm_config, "get") else 0

            _, find_hwnd_res, exe_full_path, real_x_offset, real_y_offset, real_width, real_height, hwnds = (
                x11.find_hwnd(
                    self.title,
                    self.exe_names or selected_exe,
                    self.frame_width,
                    self.frame_height,
                    player_id=self.player_id,
                    class_name=self.hwnd_class,
                    selected_hwnd=selected_hwnd or 0,
                    top_hwnd_class=self.top_hwnd_class,
                    last_hwnd=self.hwnd,
                )
            )

            if find_hwnd_res > 0 and self.hwnd != find_hwnd_res:
                self.hwnd = find_hwnd_res
                self.exe_full_path = exe_full_path
                self._hwnd_title = ""
                changed = True

            if find_hwnd_res > 0:
                self.hwnds = hwnds
                eff_real_x = real_x_offset
                eff_real_y = real_y_offset
                eff_real_w = real_width
                eff_real_h = real_height
                top_hwnd_info = self._top_hwnd_info(hwnds)
                self.top_hwnd = top_hwnd_info[0] if top_hwnd_info else self.hwnd
                self.top_offset_x = 0
                self.top_offset_y = 0
                if top_hwnd_info:
                    bg_hwnd_info = next((w for w in hwnds if w[0] == self.hwnd), None)
                    if bg_hwnd_info:
                        self.top_offset_x = top_hwnd_info[4] - bg_hwnd_info[4]
                        self.top_offset_y = top_hwnd_info[5] - bg_hwnd_info[5]

            exists = self.hwnd > 0
            if self.hwnd > 0:
                exists = x11.is_window(self.hwnd)
                if exists:
                    visible = self.is_foreground()
                    x, y, window_width, window_height, width, height, scaling, wine_ox, wine_oy = (
                        _get_window_bounds_with_wine(self.hwnd, x11)
                    )
                    client_width, client_height = width, height
                    if (
                        (wine_ox != 0 or wine_oy != 0)
                        and eff_real_x == 0
                        and eff_real_y == 0
                        and eff_real_w == window_width
                        and eff_real_h == window_height
                    ):
                        eff_real_w = client_width
                        eff_real_h = client_height
                    self.real_x_offset, self.real_y_offset, self.real_width, self.real_height = (
                        eff_real_x,
                        eff_real_y,
                        eff_real_w,
                        eff_real_h,
                    )
                    if self.frame_aspect_ratio != 0 and height != 0:
                        window_ratio = width / height
                        if window_ratio < self.frame_aspect_ratio:
                            height = int(width / self.frame_aspect_ratio)
                    pos_valid = check_pos(x, y, width, height, self.monitors_bounds)
                    if (
                        self.device_manager is not None
                        and isinstance(getattr(self.device_manager, "capture_method", None), BaseWindowsCaptureMethod)
                        and not pos_valid
                        and pos_valid != self.pos_valid
                        and getattr(self.device_manager, "executor", None) is not None
                        and self.device_manager.executor.pause()
                    ):
                        with suppress(Exception):
                            from ok.core.events import communicate

                            communicate.notification.emit(  # ty: ignore[missing-attribute]  # dynamic EventBus signal
                                "Paused because game window is minimized or out of screen!",
                                None,
                                True,
                                True,
                                "start",
                                None,
                                None,
                            )
                    if pos_valid != self.pos_valid:
                        self.pos_valid = pos_valid
                else:
                    if (
                        self._get_basic_option("Exit App when Game Exits")
                        and self.device_manager is not None
                        and getattr(self.device_manager, "executor", None) is not None
                        and self.device_manager.executor.pause()
                    ):
                        with suppress(Exception):
                            from ok.core.events import communicate
                            from ok.core.notifications import alert_info

                            alert_info("Auto exit because game exited", True)
                            communicate.quit.emit()  # ty: ignore[missing-attribute]  # dynamic EventBus signal
                    else:
                        with suppress(Exception):
                            from ok.core.events import communicate

                            communicate.notification.emit("Game Exited", None, True, True, None, None, None)  # ty: ignore[missing-attribute]  # dynamic EventBus signal
                    self.hwnd = 0
                    visible = False

                if visible != self.visible:
                    self.visible = visible
                    for monitor in self.visible_monitors:
                        with suppress(Exception):
                            monitor.on_visible(visible)
                    changed = True

                if changed or (time.time() - self.last_mute_check > platform_config.MUTE_POLL_INTERVAL_SECONDS):
                    self.handle_mute()
                    self.last_mute_check = time.time()

                if (
                    window_width != self.window_width
                    or window_height != self.window_height
                    or client_width != self.client_width
                    or client_height != self.client_height
                    or x != self.x
                    or y != self.y
                    or width != self.width
                    or height != self.height
                    or scaling != self.scaling
                    or (wine_ox, wine_oy) != self._wine_client_offset
                ) and ((x >= -1 and y >= -1) or self.visible):
                    self.x, self.y = x, y
                    self.window_width, self.window_height = window_width, window_height
                    self.client_width, self.client_height = client_width, client_height
                    self.width, self.height, self.scaling = width, height, scaling
                    self._wine_client_offset = (wine_ox, wine_oy)
                    changed = True

                if self.exists != exists:
                    self.exists = exists
                    changed = True

                if changed:
                    if self.device_manager is not None:
                        device = self.device_manager.get_preferred_device()
                        if device:
                            device["connected"] = self.exists
                            device["width"] = width
                            device["height"] = height
                            device["resolution"] = f"{width}x{height}"
                            with suppress(Exception):
                                from ok.core.events import communicate

                                communicate.adb_devices.emit(True)  # ty: ignore[missing-attribute]  # dynamic EventBus signal
                    capture_x, capture_y = self.get_capture_origin()
                    with suppress(Exception):
                        from ok.core.events import communicate

                        communicate.window.emit(  # ty: ignore[missing-attribute]  # dynamic EventBus signal
                            self.visible,
                            capture_x,
                            capture_y,
                            self.window_width,
                            self.window_height,
                            self.width,
                            self.height,
                            self.scaling,
                        )
        except Exception as exc:
            logger.error(f"do_update_window_size exception: {exc}")

    def is_foreground(self) -> bool:
        if not self.hwnd:
            return False
        x11 = self._get_x11()
        fg = x11.get_foreground_window()
        if fg == self.hwnd and x11.is_window_visible(self.hwnd):
            return True
        if any(w[0] == fg and x11.is_window_visible(w[0]) for w in self.hwnds):
            return True
        for wid in self._front_hwnd_candidates():
            if not x11.is_window_visible(wid):
                continue
            bridge = _resolve_wine_bridge(wid, x11=x11)
            if bridge is not None and bridge.is_wine_foreground(wid):
                return True
        return False

    def handle_mute(self, mute=None) -> None:
        if mute is None:
            mute = self._get_basic_option("Mute Game while in Background")
        if self.hwnd and self.to_handle_mute and mute:
            pid = self._get_x11().get_window_pid(self.hwnd)
            if pid > 0:
                set_pid_mute(pid, 0 if self.visible else 1)

    def frame_ratio(self, size: int) -> int:
        if self.frame_width > 0 and self.width > 0:
            return int(size / self.frame_width * self.width)
        return size

    @property
    def hwnd_title(self) -> str:
        if not self._hwnd_title and self.hwnd:
            self._hwnd_title = self._get_x11().get_window_title(self.hwnd)
        return self._hwnd_title

    def __str__(self) -> str:
        return (
            f"title_{self.title}_{self.exe_names}_{self.width}x{self.height}_{self.hwnd}_{self.exists}_{self.visible}"
        )


class X11ShmCaptureMethod(BaseWindowsCaptureMethod):
    """见 docs/INTERFACE_LINUX.md §1.6 与 §5。"""

    name = "X11Shm"
    description = "Linux X11 XShm capture"

    def __init__(self, hwnd_window, *, x11: X11Backend | None = None):
        super().__init__(hwnd_window)
        self.exit_event = getattr(hwnd_window, "app_exit_event", None) or threading.Event()
        backend = x11 if x11 is not None else getattr(hwnd_window, "_x11", None)
        self._grabber = X11ShmGrabber(backend=backend)
        self._capture_timestamps = threading.local()
        self._last_frame_timestamp: float | None = None

    @property
    def frame_timestamp(self) -> float | None:
        local_val = getattr(self._capture_timestamps, "value", None)
        if local_val is not None:
            return local_val
        return self._last_frame_timestamp

    def do_get_frame(self):
        self._capture_timestamps.value = None
        hw = self.hwnd_window
        if hw is None or not hw.hwnd or not hw.exists:
            self._last_frame_timestamp = None
            return None

        if (
            hw.real_width > 0
            and hw.real_height > 0
            and (
                hw.real_x_offset != 0
                or hw.real_y_offset != 0
                or hw.real_width != hw.client_width
                or hw.real_height != hw.client_height
            )
        ):
            x, y, w, h = hw.real_x_offset, hw.real_y_offset, hw.real_width, hw.real_height
        elif (
            hw.width > 0
            and hw.height > 0
            and hw.client_width > 0
            and hw.client_height > 0
            and (hw.width != hw.client_width or hw.height != hw.client_height)
        ):
            x, y = _get_crop_point(hw.client_width, hw.client_height, hw.width, hw.height)
            w, h = hw.width, hw.height
        else:
            x, y, w, h = 0, 0, hw.width or 0, hw.height or 0

        wine_ox, wine_oy = getattr(hw, "_wine_client_offset", (0, 0))
        captured_at = time.perf_counter()
        frame = self._grabber.grab(hw.hwnd, x=x + wine_ox, y=y + wine_oy, width=w, height=h)
        if frame is None:
            self._last_frame_timestamp = None
            return None

        self._capture_timestamps.value = captured_at
        self._last_frame_timestamp = captured_at
        return frame

    def close(self) -> None:
        self._grabber.close()


LINUX_CAPTURE_METHODS: dict[str, type[BaseWindowsCaptureMethod]] = {
    X11ShmCaptureMethod.name: X11ShmCaptureMethod,
}


def linux_update_capture_method(
    config,
    capture_method,
    hwnd,
    exit_event=None,
    selected_method=None,
) -> BaseWindowsCaptureMethod | None:
    """见 docs/INTERFACE_LINUX.md §1.6 与 §5。"""
    try:
        raw_prefs = list((config or {}).get("capture_method") or [])
        method_preferences: list[str] = []
        if selected_method:
            method_preferences.append(str(selected_method))
        for item in raw_prefs:
            name = str(item)
            if name not in method_preferences:
                method_preferences.append(name)
        for fallback_name in platform_config.DEFAULT_CAPTURE_METHODS:
            if fallback_name not in method_preferences:
                method_preferences.append(fallback_name)

        resolved_exit = (
            exit_event if exit_event is not None else (getattr(hwnd, "app_exit_event", None) or threading.Event())
        )

        for method_name in method_preferences:
            target_cls = LINUX_CAPTURE_METHODS.get(method_name)
            if target_cls is None:
                continue
            if not isinstance(capture_method, target_cls):
                if capture_method is not None:
                    with suppress(Exception):
                        capture_method.close()
                capture_method = target_cls(hwnd)
            capture_method.hwnd_window = hwnd
            capture_method.exit_event = resolved_exit
            return capture_method
        return None
    except Exception as exc:
        logger.error(f"linux_update_capture_method exception: {exc}")
        return None


def get_mute_state(hwnd: int) -> int:
    pid = get_default_x11_backend().get_window_pid(int(hwnd)) if hwnd else 0
    return get_pid_mute(pid) if pid > 0 else 0


def set_mute_state(hwnd: int, mute: bool | int) -> bool:
    pid = get_default_x11_backend().get_window_pid(int(hwnd)) if hwnd else 0
    return set_pid_mute(pid, mute) if pid > 0 else False


__all__ = [
    "LINUX_CAPTURE_METHODS",
    "LinuxHwndWindow",
    "LinuxWindowBackend",
    "X11ShmCaptureMethod",
    "check_pos",
    "get_mute_state",
    "is_window_in_screen_bounds",
    "linux_update_capture_method",
    "set_mute_state",
]
