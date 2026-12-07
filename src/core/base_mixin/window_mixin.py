"""窗口句柄查找、前台焦点校验与截图目标切换。"""

from __future__ import annotations

import contextlib
import ctypes

import win32gui

from src.config import config as app_config
from src.core.base_mixin._typing import TaskMixinBase
from src.interaction.mouse import (
    smooth_drag,
)

_user32 = ctypes.windll.user32


def _find_window_by_class(class_name: str) -> int | None:
    """按类名查找窗口，返回 HWND 或 None。"""
    hwnd = _user32.FindWindowW(class_name, None)
    return hwnd if hwnd else None


class WindowMixin(TaskMixinBase):
    """窗口句柄查找、前台焦点校验与截图目标切换。"""

    @property
    def GAME_CAPTURE_CONFIG(self) -> dict:
        """游戏窗口捕获配置（国服/日服 exe + UnityWndClass）。"""
        return {
            "windows": {
                "exe": app_config.get("windows", {}).get("exe", []),
                "hwnd_class": app_config.get("windows", {}).get("hwnd_class", "UnityWndClass"),
                "interaction": app_config.get("windows", {}).get("interaction", []),
                "capture_method": app_config.get("windows", {}).get("capture_method", ["WGC"]),
            },
        }

    @property
    def TOOL_WINDOW_CAPTURE_CONFIG(self) -> dict:
        """工具窗口捕获配置（同 exe + Qt5152QWindowToolSaveBits）。"""
        return {
            "windows": {
                "exe": app_config.get("windows", {}).get("exe", []),
                "hwnd_class": "Qt5152QWindowToolSaveBits",
            },
        }

    def find_tool_window_hwnd(self, tool_class: str = "Qt5152QWindowToolSaveBits") -> int:
        """在游戏主窗口的子窗口中查找工具覆盖窗口。"""
        game_hwnd = self.get_game_hwnd()
        if not game_hwnd:
            return 0
        result = [0]
        def enum_child(hwnd, _):
            if win32gui.GetClassName(hwnd) == tool_class:
                result[0] = hwnd
                return False
            return True
        with contextlib.suppress(Exception):
            win32gui.EnumChildWindows(game_hwnd, enum_child, None)
        return result[0]

    def can_input_in_foreground(self, hwnd: int | None) -> bool:
        """任务可运行，且当前捕获的游戏窗口仍是指定的前台窗口。"""
        executor = self.executor
        return (
            bool(hwnd)
            and self.enabled
            and not self.paused
            and not executor.paused
            and executor.exclusive_owner is None
            and not executor.exit_event.is_set()
            and executor.interaction is not None
            and getattr(self.hwnd, "hwnd", None) == hwnd
            and win32gui.GetForegroundWindow() == hwnd
        )

    def normalize_pos(self, pos):
        """
        将归一化坐标转换为当前窗口坐标。

        Args:
            pos: (x, y)，范围 [0, 1]

        Returns:
            tuple[int, int]
        """
        x, y = pos

        width = getattr(self, "width", self.BASE_WIDTH) or self.BASE_WIDTH
        height = getattr(self, "height", self.BASE_HEIGHT) or self.BASE_HEIGHT

        return (
            round(x * width),
            round(y * height),
        )

    def smooth_drag(self, start, end, duration=0.12):
        smooth_drag(
            self.get_game_hwnd(),
            self.normalize_pos(start),
            self.normalize_pos(end),
            duration,
        )

    def find_window_by_class(self, class_name: str) -> int | None:
        """按类名查找窗口，返回 HWND 或 None。"""
        return _find_window_by_class(class_name)

    def switch_to_window(self, class_name: str) -> int | None:
        """切换到指定类名的窗口，返回原游戏窗口 HWND（用于后续切回）。"""
        game_hwnd = self.get_game_hwnd()
        target_hwnd = _find_window_by_class(class_name)
        if target_hwnd:
            _user32.SetForegroundWindow(target_hwnd)
        return game_hwnd

    def switch_to_tool_window(self, class_name: str = "Qt5152QWindowToolSaveBits") -> int | None:
        """切换到工具窗口（如账号选择弹窗），返回原游戏窗口 HWND。"""
        return self.switch_to_window(class_name)

    def restore_game_window(self, game_hwnd: int | None = None):
        """恢复游戏窗口到前台。"""
        if game_hwnd:
            _user32.SetForegroundWindow(game_hwnd)
        else:
            self.ensure_in_front()

    def ensure_capture(self, config: dict | None = None):
        """切换捕获目标窗口。

        Args:
            config: 捕获配置字典，格式参考 ok-nte 的 DynamicConfig。
                    包含 'windows' 键，值为 {'exe': ..., 'hwnd_class': ..., 'interaction': ...}。
                    不传则使用 self.capture_config。
        """
        if config is None:
            config = getattr(self, "capture_config", None)
        if config:
            return self.executor.device_manager.ensure_capture(config)

    def ensure_tool_window_capture(self):
        """切换捕获到游戏覆盖工具窗口（子窗口）。"""
        tool_hwnd = self.find_tool_window_hwnd()
        if not tool_hwnd:
            self.log_warning("工具覆盖窗口未找到")
            return
        config = {
            "windows": {
                "exe": app_config.get("windows", {}).get("exe", []),
                "selected_hwnd": tool_hwnd,
            },
        }
        return self.executor.device_manager.ensure_capture(config)

