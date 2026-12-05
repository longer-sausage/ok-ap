"""长按游戏的冲刺键时，按队伍顺序切人并冲刺。"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from functools import partial
from time import monotonic
from typing import ClassVar

import win32con
import win32gui
from ok import Handler, Logger, TriggerTask
from ok.device.interaction_methods.keys import WM_XBUTTONDOWN, WM_XBUTTONUP
from pynput import keyboard, mouse
from pynput.keyboard import Controller, Key, KeyCode

from src.core.base_game_task import BaseGameTask
from src.icons import Icons
from src.interaction.game_bindings import MOUSE, VK, binding
from src.interaction.mouse import client_mouse_target

logger = Logger.get_logger(__name__)

CHAR_COUNT_CONFIG_KEY = "快速奔跑角色数量"
MAX_CHAR_COUNT = 3
DEFAULT_CHAR_COUNT = 2
HOLD_SECONDS = 0.5
SPRINT_GAP = "Shift 连按间隔 (ms)"
SWITCH_GAP = "切换角色间隔 (ms)"
SPRINT_AFTER_SWITCH_KEY = "切人后首次冲刺延迟 (ms)"
INTERVALS = {
    SPRINT_GAP: (150, 50, 10000),
    SWITCH_GAP: (1000, 300, 10000),
    SPRINT_AFTER_SWITCH_KEY: (250, 50, 2000),
}
KEY_DOWN_SECONDS = 0.02

KEY_DOWN = (win32con.WM_KEYDOWN, win32con.WM_SYSKEYDOWN)
KEY_UP = (win32con.WM_KEYUP, win32con.WM_SYSKEYUP)
SHIFT_VKS = (win32con.VK_SHIFT, win32con.VK_LSHIFT, win32con.VK_RSHIFT)
INJECTED = win32con.LLKHF_INJECTED | win32con.LLKHF_LOWER_IL_INJECTED
_NAMED_KEYS = {key.value.vk: key for key in Key}


def _keyboard_key(vk: int) -> Key | KeyCode:
    # Named keys retain pynput's Windows extended flag. Letters and digits use the physical VK.
    return _NAMED_KEYS.get(vk) or KeyCode.from_vk(vk)


@dataclass
class _SprintHold:
    """每次长按独享取消信号和节奏，旧回调无法继续下一次长按。"""

    released: threading.Event = field(default_factory=threading.Event)
    # None 表示尚未接管。集合里的键已补发抬起，或其首次按下已被拦截。
    owned_buttons: set[Key | KeyCode | mouse.Button] | None = None
    mouse_hwnd: int | None = None
    slot_index: int = 0
    switch_at: float = 0.0
    sprint_at: float = 0.0

    def next_at(self, count: int) -> float:
        return min(self.switch_at, self.sprint_at) if count > 1 else self.sprint_at

    def next_key(
        self, count: int, now: float, sprint_interval: float, switch_interval: float, after_switch: float
    ) -> str:
        if count > 1 and self.switch_at <= self.sprint_at:
            slot = self.slot_index % count
            self.slot_index = slot + 1
            self.switch_at = now + switch_interval
            self.sprint_at = now + after_switch
            return str(slot + 1)
        if count > 1:
            # 调度延迟时保留冲刺到下一次切人的间距，避免集中补发过期动作。
            self.switch_at += now - self.sprint_at
        self.sprint_at = now + sprint_interval
        return "lshift"


class _SprintInput:
    """监听实际绑定的键盘键或鼠标键，使用同一个计时器完成长按和连按。"""

    def __init__(self, task: AutoSprintTask):
        self.task = task
        self._lock = threading.Lock()
        # A new token marks every physical down that was passed through, including key repeats.
        self._held_buttons: dict[Key | KeyCode | mouse.Button, object] = {}
        self._hold: _SprintHold | None = None
        self._closed = False
        self._retiring = False
        self._keyboard = Controller()
        self._mouse = mouse.Controller()
        self.trigger = binding("lshift")
        self.listener = (mouse.Listener(win32_event_filter=self._filter_mouse) if self.trigger in MOUSE
                         else keyboard.Listener(win32_event_filter=self._filter))
        self._handler = Handler(task.executor.exit_event, name="auto-sprint", daemon=True)

    def start(self) -> None:
        self.listener.start()
        self.listener.wait()

    def keep_for_binding(self, trigger: str) -> bool:
        """Cancel on rebind, and keep the hook until it has seen the old physical releases."""
        with self._lock:
            if self.trigger == trigger and not self._retiring:
                return True
            self._retiring = True
            if self._hold:
                self._hold.released.set()
            return bool(self._held_buttons)

    def stop(self) -> None:
        with self._lock:
            self._closed = True
            if self._hold:
                self._hold.released.set()
        try:
            self.listener.stop()
        except Exception:
            logger.exception("停止自动冲刺按键监听失败")
        finally:
            self._handler.stop()
            self._handler.join()

    def _filter(self, msg: int, data) -> bool:
        """返回 False 跳过 pynput 的字符翻译，系统事件仅由 suppress_event 拦截。"""
        if data.flags & INJECTED:
            return False
        if self.trigger == "lshift" and data.vkCode in SHIFT_VKS:
            right = data.vkCode == win32con.VK_RSHIFT or (data.vkCode == win32con.VK_SHIFT and data.scanCode == 0x36)
            key = Key.shift_r if right else Key.shift_l
        elif data.vkCode == VK[self.trigger]:
            key = _keyboard_key(data.vkCode)
        else:
            return False
        down = msg in KEY_DOWN
        if not down and msg not in KEY_UP:
            return False
        return self._handle_button(key, down)

    def _filter_mouse(self, msg, data):
        # Ignore our own simulated clicks, just as the keyboard listener does.
        if data.flags & 3:
            return False
        if msg in (win32con.WM_RBUTTONDOWN, win32con.WM_RBUTTONUP):
            key = "mouse_right"
        elif msg in (WM_XBUTTONDOWN, WM_XBUTTONUP):
            key = {1: "mouse4", 2: "mouse5"}.get(data.mouseData >> 16)
        else:
            return False
        if key != self.trigger:
            return False
        return self._handle_button(
            getattr(mouse.Button, MOUSE[key]), msg in (win32con.WM_RBUTTONDOWN, WM_XBUTTONDOWN), (data.pt.x, data.pt.y)
        )

    def _handle_button(self, key, down, point=None):
        with self._lock:
            if self._closed:
                return False
            target = self._mouse_recipient(point) if point is not None else None
            allowed = (point is None or target is not None) and self.task.can_sprint()
            hold = self._hold
            if hold and not allowed:
                hold.released.set()
            owned = hold.owned_buttons if hold else None
            suppress = owned is not None and (
                not hold.released.is_set() or (self._retiring and key in self._held_buttons and key in owned)
            )
            if down:
                if not self._retiring and not self._held_buttons and allowed:
                    self._hold = _SprintHold(mouse_hwnd=target)
                    self._handler.post(partial(self._step, self._hold), delay=HOLD_SECONDS)
                if not suppress:
                    if owned is not None:
                        owned.discard(key)
                    if not self._retiring or key in self._held_buttons:
                        self._held_buttons[key] = object()
                elif key not in self._held_buttons:
                    owned.add(key)
                    self._held_buttons[key] = object()
            else:
                suppress = suppress and key in owned
                self._held_buttons.pop(key, None)
                if not self._held_buttons and hold:
                    hold.released.set()
                    self._hold = None
        if suppress:
            self.listener.suppress_event()
        return False

    def _mouse_recipient(self, point):
        window = getattr(self.task.executor.device_manager, "hwnd_window", None)
        target = client_mouse_target(getattr(window, "hwnd", None), point)
        return target[0] if target else None

    def _can_send(self, hold: _SprintHold, key=None) -> bool:
        if (not hold.released.is_set() and self.listener.is_alive() and self.task.can_sprint()
                and (not isinstance(key, mouse.Button) or self._mouse_recipient(self._mouse.position) == hold.mouse_hwnd)):
            return True
        hold.released.set()
        return False

    def _step(self, hold: _SprintHold) -> None:
        try:
            with self._lock:
                if not self._can_send(hold):
                    return
                passed_buttons = ()
                if hold.owned_buttons is None:
                    passed_buttons = tuple(self._held_buttons.items())
                    hold.owned_buttons = set()
            # 原始按下事件已透传。直接配平它，之后只由本次长按生成按键边沿。
            # 发键会回到 Win32 钩子，不能在持锁期间调用 Controller。
            for key, passed_down in passed_buttons:
                if not self._can_send(hold, key):
                    return
                controller = self._mouse if isinstance(key, mouse.Button) else self._keyboard
                controller.release(key)
                with self._lock:
                    if self._hold is hold and self._held_buttons.get(key) is passed_down:
                        hold.owned_buttons.add(key)

            count = self.task.char_count()
            now = monotonic()
            if now >= hold.next_at(count):
                action = hold.next_key(
                    count, now, self.task.interval_ms(SPRINT_GAP) / 1000,
                    self.task.interval_ms(SWITCH_GAP) / 1000, self.task.sprint_after_switch(),
                )
                physical = self.trigger if action == "lshift" else binding(action)
                if not self._can_send(hold):
                    return
                if physical in MOUSE:
                    interaction = self.task.executor.interaction
                    if interaction is None or not interaction.tap_game_button(
                        physical, KEY_DOWN_SECONDS, activate=False, wait=hold.released.wait
                    ):
                        hold.released.set()
                else:
                    key = _keyboard_key(VK[physical])
                    try:
                        self._keyboard.press(key)
                        hold.released.wait(KEY_DOWN_SECONDS)
                    finally:
                        self._keyboard.release(key)
            if not hold.released.is_set():
                delay = max(0.0, hold.next_at(count) - monotonic())
                self._handler.post(partial(self._step, hold), delay=delay)
        except Exception:
            hold.released.set()
            raise  # Handler 记录异常，下一次按住 Shift 可重新开始。


class AutoSprintTask(BaseGameTask, TriggerTask):
    needs_frame = False
    config_key_migrations: ClassVar[dict[str, str]] = {"冲刺间隔 (ms)": SPRINT_GAP}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = self.tr("自动冲刺")
        self.description = self.tr("按住游戏冲刺键半秒后自动冲刺，松开即停止。")
        self.icon = Icons.Trigger
        self.default_config[CHAR_COUNT_CONFIG_KEY] = DEFAULT_CHAR_COUNT
        self.config_type[CHAR_COUNT_CONFIG_KEY] = {"min": 1, "max": MAX_CHAR_COUNT, "step": 1}
        self.config_description[CHAR_COUNT_CONFIG_KEY] = self.tr("1 人时只冲刺，2–3 人时按队伍顺序切人冲刺。")
        for key, (default, low, high) in INTERVALS.items():
            self.default_config[key] = default
            self.config_type[key] = {"min": low, "max": high, "step": 10}
        self.config_description[SPRINT_GAP] = self.tr("连续两次冲刺按键的目标间隔（毫秒）。")
        self.config_description[SWITCH_GAP] = self.tr("连续两次切换角色的目标间隔（毫秒），单人时不生效。")
        self.config_description[SPRINT_AFTER_SWITCH_KEY] = self.tr(
            "多人轮换时，从切换角色到首次按下冲刺键的等待时间（毫秒）。"
        )
        self.trigger_interval = 1  # 框架仅检查监听器是否存活，冲刺节奏由 Handler 驱动。
        self._lifecycle_lock = threading.Lock()
        self._input: _SprintInput | None = None
        self._destroyed = False

    def char_count(self) -> int:
        count = (self.config or self.default_config).get(CHAR_COUNT_CONFIG_KEY, DEFAULT_CHAR_COUNT)
        return max(1, min(MAX_CHAR_COUNT, count)) if type(count) is int else DEFAULT_CHAR_COUNT

    def interval_ms(self, key: str) -> int:
        default, low, high = INTERVALS[key]
        value = (self.config or self.default_config).get(key, default)
        return max(low, min(high, value)) if type(value) is int else default

    def sprint_after_switch(self) -> float:
        return self.interval_ms(SPRINT_AFTER_SWITCH_KEY) / 1000

    def load_config(self):
        super().load_config()
        self.config[CHAR_COUNT_CONFIG_KEY] = self.char_count()
        for key in INTERVALS:
            self.config[key] = self.interval_ms(key)

    def can_sprint(self, point=None) -> bool:
        executor = self.executor
        window = getattr(executor.device_manager, "hwnd_window", None)
        hwnd = getattr(window, "hwnd", None)
        return bool(
            self.enabled
            and not self._destroyed
            and not self.paused
            and not executor.paused
            and not executor.exit_event.is_set()
            and executor.exclusive_owner is None
            and executor.interaction is not None
            and hwnd
            and (point is None or client_mouse_target(hwnd, point) is not None)
            and win32gui.GetForegroundWindow() == hwnd
        )

    def _sync_input(self):
        with self._lifecycle_lock:
            enabled = self.enabled and not self._destroyed and not self.executor.exit_event.is_set()
            if self._input:
                if enabled and self._input.listener.is_alive() and self._input.keep_for_binding(binding("lshift")):
                    return
                try:
                    self._input.stop()
                finally:
                    self._input = None
            if enabled:
                sprint_input = _SprintInput(self)
                try:
                    sprint_input.start()
                except Exception:
                    sprint_input.stop()
                    raise
                self._input = sprint_input

    def run(self):
        self._sync_input()

    def on_create(self):
        super().on_create()
        self._sync_input()

    def enable(self):
        super().enable()
        self._sync_input()

    def disable(self):
        super().disable()
        self._sync_input()

    def on_destroy(self):
        self._destroyed = True
        self._sync_input()
        super().on_destroy()
