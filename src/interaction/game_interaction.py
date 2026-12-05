"""通用 Windows 游戏交互实现（基于 PostMessage 后台点击 + pynput 键盘输入）。

所有按键（包括 ESC）统一走 pynput，需要窗口处于前台。
不同游戏可能需要覆盖 click / send_key_down / send_key_up 等方法以适配其
输入处理方式。模板提供最常见的默认实现，可直接在 src/config.py 的
windows.interaction 中引用。
"""
import ctypes
import time
from dataclasses import dataclass
from threading import RLock

import pywintypes
import win32api
import win32con
import win32gui
from ok.device.interaction import PostMessageInteraction
from ok.device.interaction_methods.keys import (
    MK_XBUTTON1,
    MK_XBUTTON2,
    WM_XBUTTONDOWN,
    WM_XBUTTONUP,
    XBUTTON1,
    XBUTTON2,
)
from ok.util.logger import Logger
from pynput import mouse
from pynput.keyboard import Controller, Key, KeyCode

from src.interaction.game_bindings import MOUSE, VK
from src.interaction.mouse import active_and_send_mouse_delta, client_mouse_target

logger = Logger.get_logger(__name__)

# 真实鼠标事件标志（pywin32 未提供常量）
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040

# Down, up, low-word button state, high-word X button identifier.
_BUTTON_MESSAGES = {
    "left": (win32con.WM_LBUTTONDOWN, win32con.WM_LBUTTONUP, win32con.MK_LBUTTON, 0),
    "right": (win32con.WM_RBUTTONDOWN, win32con.WM_RBUTTONUP, win32con.MK_RBUTTON, 0),
    "x1": (WM_XBUTTONDOWN, WM_XBUTTONUP, MK_XBUTTON1, XBUTTON1 << 16),
    "x2": (WM_XBUTTONDOWN, WM_XBUTTONUP, MK_XBUTTON2, XBUTTON2 << 16),
}


@dataclass
class _MousePress:
    hwnd: int
    button: str
    position: int
    users: int = 1


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long)]


class GameInteraction(PostMessageInteraction):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.cursor_position = None
        self._pressed_keys = {}  # 已成功按下的按键计数映射（规范化身份 -> 次数）
        self.keyboard = Controller()
        self.mouse = mouse.Controller()
        self._mouse_lock = RLock()
        self._pressed_buttons: dict[tuple[int, str], _MousePress] = {}
        self._held_buttons: dict[str, tuple[_MousePress, tuple[int, int] | None]] = {}

    def _prepare_mouse_position(self, x, y):
        if x < 0:
            return win32api.MAKELONG(round(self.capture.width * .5), round(self.capture.height * .5)), None

        cursor = self.cursor_position = win32api.GetCursorPos()
        win32api.SetCursorPos(self.capture.get_abs_cords(x, y))
        time.sleep(0.001)
        return win32api.MAKELONG(x, y), cursor

    def _game_mouse_target(self, activate):
        hwnd = self.hwnd_window.hwnd
        if not hwnd:
            return None
        if activate:
            active_and_send_mouse_delta(hwnd, only_activate=True)
        if win32gui.GetForegroundWindow() != hwnd:
            return None
        target = client_mouse_target(hwnd, self.mouse.position)
        if target is None and activate:
            # An explicit action can address the visible game center without moving the desktop pointer.
            center = self.capture.get_abs_cords(self.capture.width // 2, self.capture.height // 2)
            target = client_mouse_target(hwnd, center)
        if target is not None and win32gui.GetForegroundWindow() == hwnd:
            return target
        return None

    def _post_button_edge(self, press, *, down):
        down_msg, up_msg, button_flag, high_word = _BUTTON_MESSAGES[press.button]
        flags = high_word | (button_flag if down else 0)
        for hwnd, button in self._pressed_buttons:
            if hwnd == press.hwnd and button != press.button:
                flags |= _BUTTON_MESSAGES[button][2]
        try:
            win32gui.PostMessage(press.hwnd, down_msg if down else up_msg, flags, press.position)
        except pywintypes.error as exc:
            if exc.winerror == 5:
                raise PermissionError("Windows 拒绝鼠标输入（错误 5），请核对游戏和脚本的运行权限。") from exc
            raise

    def _press_button(self, hwnd, button, position):
        if button not in _BUTTON_MESSAGES:
            raise ValueError(f"Unknown game mouse button: {button}")
        with self._mouse_lock:
            previous = self._pressed_buttons.get((hwnd, button))
            if previous is not None:
                if previous.users:
                    previous.users += 1
                    return previous
                # The previous up failed. Finish it before starting another press on this window.
                self._release_button(previous)
            press = _MousePress(hwnd, button, position)
            self._post_button_edge(press, down=True)
            self._pressed_buttons[hwnd, button] = press
            return press

    def _release_button(self, press):
        with self._mouse_lock:
            key = (press.hwnd, press.button)
            if self._pressed_buttons.get(key) is not press:
                return
            if press.users > 1:
                press.users -= 1
                return
            press.users = 0
            try:
                self._post_button_edge(press, down=False)
            except pywintypes.error as exc:
                if exc.winerror == 1400:  # The original window was destroyed.
                    del self._pressed_buttons[key]
                raise
            del self._pressed_buttons[key]

    def _tap_button(self, hwnd, button, position, down_time, wait):
        press = self._press_button(hwnd, button, position)
        try:
            wait(down_time)
        finally:
            self._release_button(press)

    def tap_game_button(self, key, down_time, *, activate, wait):
        """Send both edges to the client that received the down, even if the wait loses focus."""
        target = self._game_mouse_target(activate)
        if target is None:
            return False
        hwnd, position = target
        self._tap_button(hwnd, MOUSE[key], position, down_time, wait)
        return True

    def click(self, x=-1, y=-1, move_back=False, name=None, down_time=0.001, move=True, key="left"):
        if key in MOUSE:
            if not self.tap_game_button(key, down_time, activate=True, wait=time.sleep):
                raise RuntimeError("当前游戏窗口未取得鼠标焦点，已取消输入。")
            return
        if key == "middle":
            self._click_middle(x, y, down_time)
            return

        self.try_activate()
        hwnd = self.hwnd
        position, cursor = self._prepare_mouse_position(x, y)
        try:
            self._tap_button(hwnd, key, position, down_time, time.sleep)
        finally:
            if cursor is not None:
                time.sleep(0.1)
                win32api.SetCursorPos(cursor)

    def mouse_down(self, x=-1, y=-1, name=None, key="right", *, activate=True):
        """按下并记录接收窗口，直到相应的 mouse_up。"""
        with self._mouse_lock:
            previous = self._held_buttons.get(key)
            if previous is not None:
                if previous[0].users:
                    return True if key in MOUSE else None
                self.mouse_up(key=key)

            cursor = None
            if key in MOUSE:
                target = self._game_mouse_target(activate)
                if target is None:
                    return False
                hwnd, position = target
                button = MOUSE[key]
            else:
                self.try_activate()
                hwnd = self.hwnd
                position, cursor = self._prepare_mouse_position(x, y)
                button = key
            try:
                press = self._press_button(hwnd, button, position)
            except Exception:
                if cursor is not None:
                    win32api.SetCursorPos(cursor)
                raise
            self._held_buttons[key] = press, cursor
            return True if key in MOUSE else None

    def mouse_up(self, name=None, key="right"):
        with self._mouse_lock:
            held = self._held_buttons.get(key)
            if held is None:
                return
            press, cursor = held
            self._held_buttons[key] = press, None
            try:
                self._release_button(press)
                del self._held_buttons[key]
            finally:
                if cursor is not None:
                    win32api.SetCursorPos(cursor)

    def _click_middle(self, x=-1, y=-1, down_time=0.001):
        """真实鼠标事件点击中键。

        PostMessage 的鼠标消息在游戏窗口未真实激活时可能被游戏丢弃，
        真实鼠标事件直接投递到当前前台窗口，可靠性更高。
        """
        hwnd = self.hwnd_window.hwnd
        if not active_and_send_mouse_delta(hwnd, only_activate=True):
            return
        if x < 0:
            x = round(self.capture.width * 0.5)
            y = round(self.capture.height * 0.5)
        abs_x, abs_y = self.capture.get_abs_cords(x, y)
        win32api.SetCursorPos((abs_x, abs_y))
        time.sleep(0.001)
        ctypes.windll.user32.mouse_event(MOUSEEVENTF_MIDDLEDOWN, 0, 0, 0, 0)
        time.sleep(max(down_time, 0.02))
        ctypes.windll.user32.mouse_event(MOUSEEVENTF_MIDDLEUP, 0, 0, 0, 0)

    def send(self, msg, wparam, lparam):
        win32gui.SendMessage(self.hwnd, msg, wparam, lparam)

    def activate(self, hwnd=None):
        self.cursor_position = win32api.GetCursorPos()
        win32gui.SendMessage(hwnd or self.hwnd_window.hwnd, win32con.WM_ACTIVATE, win32con.WA_ACTIVE, 0)
        time.sleep(0.01)

    def try_activate(self, force=False):
        hwnd = self.hwnd_window.hwnd
        if force or win32gui.GetForegroundWindow() != hwnd:
            super().try_activate(force=force)
        self.try_unclip(hwnd)

    def try_unclip(self, hwnd=None):
        try:
            # 只有在窗口存在、处于后台且有历史坐标时才进行检查
            if win32gui.GetForegroundWindow() != (hwnd or self.hwnd_window.hwnd):
                rect = RECT()
                ctypes.windll.user32.GetClipCursor(ctypes.byref(rect))
                sx, sy = win32api.GetSystemMetrics(0), win32api.GetSystemMetrics(1)

                # 检查是否被限制(Clip)
                is_clipped = (rect.right - rect.left) < sx or (rect.bottom - rect.top) < sy

                if is_clipped:
                    ctypes.windll.user32.ClipCursor(0)
                    if self.cursor_position:
                        win32api.SetCursorPos(self.cursor_position)
                    return
        except Exception:
            pass
        finally:
            self.cursor_position = None

    def _normalize_key(self, key) -> str:
        """规范化按键身份：esc/escape 归一为同一身份。"""
        k = str(key).lower()
        if k in ("esc", "escape"):
            return "esc"
        return k

    def send_key_down(self, key, activate=True):
        """发送按键按下。所有按键统一走 pynput，需要窗口处于前台。"""
        if activate:
            hwnd = self.hwnd_window.hwnd
            fg_before = win32gui.GetForegroundWindow()
            was_foreground = fg_before == hwnd
            if not active_and_send_mouse_delta(hwnd, only_activate=True):
                return False
            if not was_foreground:
                # 等待窗口真正成为前台，并给游戏处理焦点切换的时间后再按键
                start = time.monotonic()
                while time.monotonic() - start < 1.0:
                    if win32gui.GetForegroundWindow() == hwnd:
                        break
                    time.sleep(0.02)
                else:
                    if win32gui.GetForegroundWindow() != hwnd:
                        logger.warning(f"按键置顶失败: key={key} 游戏={hwnd} 当前前台={win32gui.GetForegroundWindow()}")
                        return False
                time.sleep(0.3)
        self.keyboard.press(self._convert_key(key))
        norm = self._normalize_key(key)
        self._pressed_keys[norm] = self._pressed_keys.get(norm, 0) + 1
        return True

    def send_key_up(self, key):
        # 配对保护：仅释放实际按下过的按键，避免向原前台应用发送未配对释放
        norm = self._normalize_key(key)
        if self._pressed_keys.get(norm, 0) <= 0:
            return
        self._pressed_keys[norm] -= 1
        if self._pressed_keys[norm] <= 0:
            del self._pressed_keys[norm]
        self.keyboard.release(self._convert_key(key))

    def _convert_key(self, key: str):
        aliases = {
            # Shift
            "shift": Key.shift,
            "lshift": Key.shift_l,
            "rshift": Key.shift_r,

            # Ctrl
            "ctrl": Key.ctrl,
            "lctrl": Key.ctrl_l,
            "rctrl": Key.ctrl_r,

            # Alt
            "alt": Key.alt,
            "lalt": Key.alt_l,
            "ralt": Key.alt_r,

            # 常用
            "enter": Key.enter,
            "tab": Key.tab,
            "space": Key.space,
            "backspace": Key.backspace,
            "delete": Key.delete,
            "esc": Key.esc,
            "escape": Key.esc,

            "up": Key.up,
            "down": Key.down,
            "left": Key.left,
            "right": Key.right,

            "home": Key.home,
            "end": Key.end,
            "pageup": Key.page_up,
            "pagedown": Key.page_down,
        }

        key = key.lower()

        if key in aliases:
            return aliases[key]
        if key in VK and (key in {"clear", "menu", "f13", "f14", "f15"} or (len(key) == 1 and not key.isalnum())):
            return KeyCode.from_vk(VK[key])

        return getattr(Key, key, key)
