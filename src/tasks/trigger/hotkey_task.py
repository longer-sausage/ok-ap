"""全局快捷键启动：游戏在前台时按热键，直接启动对应的一次性任务。

音游、祖赞卡之梯、宝箱开锁都需要在游戏内进入对应界面后才启动。原先的操作是
「进入界面 → 切到 ok-ap 点任务 → 切回游戏」，本任务把这三个一次性任务挂到全局
热键上：游戏窗口保持前台，按下配置的键即可启动，不用切换窗口。

默认热键取 F10–F12：游戏本体占用 F1/F2/F4/F5/F6 与 F/B/M/Space，框架的
Start/Stop 热键默认占用 F9，F10–F12 是默认空闲且连续的三键，可在任务配置里自定。
"""

from __future__ import annotations

import threading
from functools import partial

import win32con
import win32gui
from ok import Logger, TriggerTask
from pynput import keyboard

from src.core.base_game_task import BaseGameTask
from src.icons import Icons

logger = Logger.get_logger(__name__)

# 配置键 → 目标任务类名；目标必须注册在 src/config.py 的 onetime_tasks 中。
HOTKEY_BINDINGS = (
    ("音游热键", "AutoRhythmTask"),
    ("祖赞卡之梯热键", "AutoJengaTask"),
    ("宝箱开锁热键", "TreasureUnlockTask"),
)

KEY_DOWN = (win32con.WM_KEYDOWN, win32con.WM_SYSKEYDOWN)
KEY_UP = (win32con.WM_KEYUP, win32con.WM_SYSKEYUP)
INJECTED = win32con.LLKHF_INJECTED | win32con.LLKHF_LOWER_IL_INJECTED


def virtual_key(name) -> int | None:
    """把配置里的键名（如 ``F10``）解析成虚拟键码，失败返回 None。"""
    if not name:
        return None
    key = getattr(keyboard.Key, str(name).strip().lower(), None)
    value = getattr(key, "value", None)
    return getattr(value, "vk", None)


class _HotkeyListener:
    """全局键盘钩子：只处理真实按键，忽略注入事件与按住产生的自动重复。"""

    def __init__(self, task: "HotkeyTask"):
        self.task = task
        self._closed = False
        self._pressed: set[int] = set()
        self.listener = keyboard.Listener(win32_event_filter=self._filter)

    def is_alive(self) -> bool:
        return self.listener.is_alive()

    def start(self) -> None:
        self.listener.start()
        self.listener.wait()

    def stop(self) -> None:
        self._closed = True
        try:
            self.listener.stop()
        except Exception:
            logger.exception("停止快捷键监听失败")

    def _filter(self, msg: int, data) -> bool:
        """返回 False 表示不拦截，按键仍会照常传给游戏。"""
        if self._closed or data.flags & INJECTED:
            return False
        vk = data.vkCode
        if msg in KEY_UP:
            self._pressed.discard(vk)
            return False
        if msg not in KEY_DOWN:
            return False
        # Windows 按住不放会连发 key-down，只在首次按下时触发一次。
        if vk in self._pressed:
            return False
        self._pressed.add(vk)
        try:
            if self.task.can_trigger():
                class_name = self.task.bindings().get(vk)
                if class_name is not None:
                    self.task.trigger(class_name)
        except Exception:
            logger.exception("处理快捷键失败")
        return False


class HotkeyTask(BaseGameTask, TriggerTask):
    """按下全局热键直接启动一次性任务，免去在游戏与工具窗口之间来回切换。"""

    needs_frame = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = self.tr("快捷键启动")
        self.description = self.tr(
            "游戏保持前台，按下热键直接启动音游/祖赞卡之梯/宝箱开锁任务，无需切回工具窗口。"
        )
        self.icon = Icons.Trigger
        self.default_config.update({
            "音游热键": "F10",
            "祖赞卡之梯热键": "F11",
            "宝箱开锁热键": "F12",
        })
        for config_key, _ in HOTKEY_BINDINGS:
            self.config_description[config_key] = self.tr(
                "填写键名（如 F7、F10、insert），需与游戏按键和 Start/Stop 热键错开。"
            )
        self.trigger_interval = 1  # 框架只检查监听器是否存活，热键由监听回调驱动
        self._lifecycle_lock = threading.Lock()
        self._listener: _HotkeyListener | None = None
        self._destroyed = False
        # 每次禁用/销毁递增，使已提交但尚未执行的启动作业失效。
        self._generation = 0

    # ── 前置条件 ────────────────────────────────────────

    def executor_idle(self) -> bool:
        """执行器没有其他任务、作业或排队任务时才接受热键。

        ``exclusive_owner`` 只表示独占所有权，普通一次性任务运行时它仍为 None，
        因此还需要检查正在运行的任务、正在执行的作业与一次性任务队列。
        """
        executor = self.executor
        current = getattr(executor, "current_task", None)
        if current is not None and current is not self:
            return False
        if getattr(executor, "current_job", None) is not None:
            return False
        if getattr(executor, "onetime_task_queue", None):
            return False
        return True

    def can_trigger(self) -> bool:
        """仅在游戏窗口处于前台、执行器空闲时响应热键。"""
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
            and self.executor_idle()
            and hwnd
            and win32gui.GetForegroundWindow() == hwnd
        )

    # ── 热键 → 任务 ─────────────────────────────────────

    def bindings(self) -> dict[int, str]:
        """当前生效的「虚拟键码 → 任务类名」映射，配置改动无需重建监听器。"""
        config = self.config or self.default_config
        result = {}
        for config_key, class_name in HOTKEY_BINDINGS:
            vk = virtual_key(config.get(config_key))
            if vk is None:
                logger.warning(f"快捷键配置无效：{config_key}={config.get(config_key)!r}")
                continue
            result[vk] = class_name
        return result

    def find_target(self, class_name: str):
        """按类名在当前一次性任务里定位目标实例。"""
        return next(
            (task for task in self.executor.onetime_tasks if type(task).__name__ == class_name),
            None,
        )

    def trigger(self, class_name: str) -> None:
        """把目标任务交给执行器启动；正在运行时不重复排队。"""
        target = self.find_target(class_name)
        if target is None:
            logger.warning(f"快捷键找不到目标任务：{class_name}")
            return
        if target.enabled:
            logger.info(f"快捷键忽略：{target.name} 已在运行")
            return
        logger.info(f"快捷键启动：{target.name}")
        generation = self._generation
        self.executor.submit(
            partial(self._enable_if_current, class_name, generation),
            name=f"hotkey:{class_name}",
        )

    def _enable_if_current(self, class_name: str, generation: int) -> None:
        """作业执行前复核代次与开关状态，避免关闭快捷键后仍误启动。"""
        if generation != self._generation or not self.enabled or self._destroyed:
            logger.info(f"快捷键启动请求已失效：{class_name}")
            return
        target = self.find_target(class_name)
        if target is None or target.enabled:
            return
        logger.info(f"快捷键启动（延迟执行）：{target.name}")
        target.enable()

    # ── 监听生命周期（对齐 AutoSprintTask 的挂载方式） ──

    def _sync_listener(self) -> None:
        with self._lifecycle_lock:
            alive = self.enabled and not self._destroyed and not self.executor.exit_event.is_set()
            if self._listener is not None:
                if alive and self._listener.is_alive():
                    return
                try:
                    self._listener.stop()
                finally:
                    self._listener = None
            if alive:
                listener = _HotkeyListener(self)
                try:
                    listener.start()
                except Exception:
                    listener.stop()
                    raise
                self._listener = listener

    def run(self):
        self._sync_listener()

    def on_create(self):
        super().on_create()
        self._sync_listener()

    def enable(self):
        super().enable()
        self._sync_listener()

    def disable(self):
        self._generation += 1
        super().disable()
        self._sync_listener()

    def on_destroy(self):
        self._destroyed = True
        self._generation += 1
        self._sync_listener()
        super().on_destroy()
