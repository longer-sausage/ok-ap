"""检测进入战斗后自动战斗，并按物理技能键强制维持战斗状态。"""

from __future__ import annotations

import threading

import win32con
import win32gui
from ok import Logger, TriggerTask
from pynput import keyboard

from src.combat import META, Combat
from src.core.base_game_task import BaseGameTask
from src.icons import Icons

logger = Logger.get_logger(__name__)

RED_THRESHOLD = "红条灵敏度 (%)"
BAR_FILL = "红条填充要求 (%)"
DETECT_TIMER = "启用倒计时检测"
FORCE_ON_KEY = "按 E/R 强制进入战斗"
EXIT_RED_THRESHOLD = "脱战红条灵敏度 (%)"
EXIT_BAR_FILL = "脱战红条填充要求 (%)"

# 各证据配置项的缺省值：入战从严，脱战从宽。
_EVIDENCE_DEFAULTS = {RED_THRESHOLD: 100, BAR_FILL: 55, EXIT_RED_THRESHOLD: 70, EXIT_BAR_FILL: 55}

# 按下技能键后维持战斗判定的时长。技能演出常遮住 HUD，超过它仍无 HUD 才认为脱战。
FORCE_SECONDS = 3.0

# 物理按键：E / R。
SKILL_VKS = (ord("E"), ord("R"))
INJECTED = win32con.LLKHF_INJECTED | win32con.LLKHF_LOWER_IL_INJECTED
KEY_DOWN = (win32con.WM_KEYDOWN, win32con.WM_SYSKEYDOWN)


class _SkillKeyListener:
    """监听物理 E/R 按下，通知任务立即进入战斗状态。不拦截按键。"""

    def __init__(self, task: AutoCombatTask):
        self.task = task
        self.listener = keyboard.Listener(win32_event_filter=self._filter)

    def start(self) -> None:
        self.listener.start()
        self.listener.wait()

    def stop(self) -> None:
        try:
            self.listener.stop()
        except Exception:
            logger.exception("停止自动战斗技能键监听失败")

    def _filter(self, msg: int, data) -> bool:
        """始终返回 False 让按键照常透传给游戏，只读取事件。

        监听线程只置标志，不调用 task.active_time()（其暂停结算不是线程安全的），
        强制窗口由任务线程在 run() 里消费。
        """
        try:
            if data.flags & INJECTED or msg not in KEY_DOWN or data.vkCode not in SKILL_VKS:
                return False
            if not self.task.can_force_combat():
                return False
            self.task.mark_skill_key()
        except Exception:
            logger.exception("处理自动战斗技能键失败")
        return False


class AutoCombatTask(BaseGameTask, TriggerTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = self.tr("自动战斗")
        self.description = self.tr("检测到进入战斗时自动战斗。")
        self.icon = Icons.Trigger
        self.default_config.update({
            RED_THRESHOLD: 100,
            BAR_FILL: 55,
            DETECT_TIMER: True,
            FORCE_ON_KEY: True,
            EXIT_RED_THRESHOLD: 70,
            EXIT_BAR_FILL: 55,
        })
        self.config_description.update({
            RED_THRESHOLD: self.tr(
                "红条检测灵敏度百分比。数值越高，要求红色越纯，可减少场景红色特效造成的误触发；100 为原设定。"
            ),
            BAR_FILL: self.tr(
                "入战判定时血条色带需要横贯的比例百分比。数值越高，越能排除零散红色像素；55 为原设定。"
            ),
            DETECT_TIMER: self.tr(
                "关闭后不再通过战斗倒计时数字进入战斗，可减少倒计时残留画面导致的误触发。"
            ),
            FORCE_ON_KEY: self.tr(
                "按下 E/R 任一技能键时立即视为进入战斗，并在技能演出遮挡 HUD 期间保持战斗状态，"
                "避免因为看不清血条而过早退出战斗。"
            ),
            EXIT_RED_THRESHOLD: self.tr(
                "脱战判定时红条检测灵敏度。数值越低越宽松，血条更暗淡也算仍在战斗；70 为默认，调到 100 与入战同样严格。"
            ),
            EXIT_BAR_FILL: self.tr(
                "脱战判定时血条色带需要横贯的比例百分比。低于 55 可能把角色特效误判成血条，不建议调低；55 为默认。"
            ),
        })
        self.config_type.update({
            RED_THRESHOLD: {"min": 50, "max": 200, "step": 5},
            BAR_FILL: {"min": 10, "max": 100, "step": 1},
            EXIT_RED_THRESHOLD: {"min": 30, "max": 200, "step": 5},
            EXIT_BAR_FILL: {"min": 30, "max": 100, "step": 1},
        })
        self.combat = Combat(
            self, META,
            battle_visible=self._battle_evidence,
            keep_battle_visible=self._keep_evidence,
        )
        self.trigger_interval = 1
        self._lifecycle_lock = threading.Lock()
        self._listener: _SkillKeyListener | None = None
        self._destroyed = False
        # 键盘线程只置标志；强制窗口由任务线程消费，避免跨线程调用 active_time()。
        self._skill_key_lock = threading.Lock()
        self._skill_key_pressed = False

    def mark_skill_key(self):
        """键盘监听线程调用：记录一次 E/R 按下，等待任务线程处理。"""
        with self._skill_key_lock:
            self._skill_key_pressed = True

    def _consume_skill_key(self):
        """任务线程调用：把挂起的按键请求转成 Combat 的强制窗口。"""
        with self._skill_key_lock:
            if not self._skill_key_pressed:
                return
            self._skill_key_pressed = False
        self.combat.request_combat(FORCE_SECONDS)

    def _battle_evidence(self):
        """入战证据：按入战阈值判断画面上是否出现战斗信号。"""
        return self._evidence(RED_THRESHOLD, BAR_FILL)

    def _keep_evidence(self):
        """脱战证据：按更宽松的脱战阈值判断血条是否仍存在。"""
        return self._evidence(EXIT_RED_THRESHOLD, EXIT_BAR_FILL)

    def _evidence(self, red_key: str, fill_key: str):
        from src.image.combat_hud import battle_visible

        config = self.config or self.default_config
        return battle_visible(
            self.frame,
            bar_threshold=max(0.0, min(1.0, config.get(fill_key, _EVIDENCE_DEFAULTS[fill_key]) / 100)),
            red_threshold=max(0.1, config.get(red_key, _EVIDENCE_DEFAULTS[red_key]) / 100),
            detect_timer=bool(config.get(DETECT_TIMER, True)),
        )

    def force_on_key_enabled(self) -> bool:
        return bool((self.config or self.default_config).get(FORCE_ON_KEY, True))

    def can_force_combat(self) -> bool:
        """仅在任务启用、未暂停且游戏窗口在前台时响应技能键。"""
        executor = self.executor
        window = getattr(executor.device_manager, "hwnd_window", None)
        hwnd = getattr(window, "hwnd", None)
        return bool(
            self.enabled
            and self.force_on_key_enabled()
            and not self._destroyed
            and not self.paused
            and not executor.paused
            and not executor.exit_event.is_set()
            and hwnd
            and win32gui.GetForegroundWindow() == hwnd
        )

    def _sync_listener(self) -> None:
        with self._lifecycle_lock:
            enabled = (
                self.enabled
                and self.force_on_key_enabled()
                and not self._destroyed
                and not self.executor.exit_event.is_set()
            )
            if self._listener:
                if enabled and self._listener.listener.is_alive():
                    return
                try:
                    self._listener.stop()
                finally:
                    self._listener = None
            if enabled:
                listener = _SkillKeyListener(self)
                try:
                    listener.start()
                except Exception:
                    # 可选快捷键启动失败时降级为纯 HUD 检测，不能阻断核心自动战斗。
                    listener.stop()
                    logger.exception("自动战斗 E/R 监听启动失败，已降级为纯 HUD 检测")
                    self._listener = None
                else:
                    self._listener = listener

    def run(self):
        self._sync_listener()
        self._consume_skill_key()
        self.combat.combat_once(raise_if_not_found=False)

    def on_create(self):
        super().on_create()
        self._sync_listener()

    def enable(self):
        super().enable()
        self._sync_listener()

    def disable(self):
        super().disable()
        self._sync_listener()

    def on_destroy(self):
        self._destroyed = True
        self._sync_listener()
        super().on_destroy()
