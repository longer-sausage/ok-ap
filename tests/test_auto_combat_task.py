"""验证自动战斗任务入战/脱战双阈值配置与证据函数的取值。"""

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import win32con
from ok import ExitEvent

from src.combat import Combat
from src.tasks.trigger import auto_combat_task as auto_combat_module
from src.tasks.trigger.auto_combat_task import (
    BAR_FILL,
    EXIT_BAR_FILL,
    EXIT_RED_THRESHOLD,
    RED_THRESHOLD,
    AutoCombatTask,
)


class AutoCombatTaskTest(unittest.TestCase):
    def setUp(self):
        self.executor = MagicMock(paused=False, exclusive_owner=None, exit_event=ExitEvent())
        self.executor.device_manager.hwnd_window.hwnd = 42
        self.app = SimpleNamespace(tr=str)
        self.task = AutoCombatTask(self.executor, self.app)
        self.task.config = dict(self.task.default_config)
        self.addCleanup(self.task.on_destroy)

    def test_entry_defaults_are_stricter_than_exit_defaults(self):
        self.assertEqual(self.task.default_config[RED_THRESHOLD], 100)
        self.assertEqual(self.task.default_config[BAR_FILL], 55)
        self.assertEqual(self.task.default_config[EXIT_RED_THRESHOLD], 70)
        # 填充比例保持 55：调低会重新引入小玉特效误判，脱战放宽只靠灵敏度。
        self.assertEqual(self.task.default_config[EXIT_BAR_FILL], 55)
        self.assertLess(self.task.default_config[EXIT_RED_THRESHOLD], self.task.default_config[RED_THRESHOLD])

    def test_evidence_uses_entry_thresholds_to_enter_and_exit_thresholds_to_hold(self):
        with patch("src.image.combat_hud.battle_visible", return_value=True) as visible:
            self.task._battle_evidence()
            entry = visible.call_args.kwargs
            self.task._keep_evidence()
            hold = visible.call_args.kwargs
        self.assertEqual(entry["bar_threshold"], 0.55)
        self.assertEqual(entry["red_threshold"], 1.0)
        self.assertEqual(hold["bar_threshold"], 0.55)
        self.assertEqual(hold["red_threshold"], 0.70)
        # 倒计时开关对两组证据一致。
        self.assertEqual(entry["detect_timer"], hold["detect_timer"])

    def test_evidence_reads_saved_thresholds_and_clamps_to_valid_range(self):
        self.task.config[BAR_FILL] = 80
        self.task.config[EXIT_BAR_FILL] = 20
        self.task.config[EXIT_RED_THRESHOLD] = 5
        with patch("src.image.combat_hud.battle_visible", return_value=True) as visible:
            self.task._battle_evidence()
            self.assertEqual(visible.call_args.kwargs["bar_threshold"], 0.8)
            self.task._keep_evidence()
            self.assertEqual(visible.call_args.kwargs["bar_threshold"], 0.2)
            # 灵敏度过低下限 0.1，避免把任何偏红像素都当血条。
            self.assertEqual(visible.call_args.kwargs["red_threshold"], 0.1)

    def test_combat_wired_with_both_evidence_providers(self):
        # 绑定方法每次访问都是新对象，比较底层函数与宿主。
        self.assertIs(self.task.combat._battle_evidence.__func__, AutoCombatTask._battle_evidence)
        self.assertIs(self.task.combat._keep_evidence.__func__, AutoCombatTask._keep_evidence)
        self.assertIs(self.task.combat._battle_evidence.__self__, self.task)
        self.assertIs(self.task.combat._keep_evidence.__self__, self.task)

    def test_keyboard_hook_marks_flag_without_touching_active_time(self):
        """监听线程只置标志，不调用 active_time()（其暂停结算非线程安全）。"""
        listener = auto_combat_module._SkillKeyListener(self.task)
        self.task._skill_key_pressed = False
        with (
            patch.object(self.task, "active_time", side_effect=AssertionError("监听线程不应调用 active_time")),
            patch.object(self.task, "can_force_combat", return_value=True),
        ):
            data = SimpleNamespace(flags=0, vkCode=ord("E"))
            self.assertFalse(listener._filter(win32con.WM_KEYDOWN, data))
        self.assertTrue(self.task._skill_key_pressed)

    def test_consume_skill_key_requests_force_window_on_task_thread(self):
        """任务线程消费挂起按键，转换为 Combat 强制窗口。"""
        self.task.mark_skill_key()
        with patch.object(self.task.combat, "request_combat") as request:
            self.task._consume_skill_key()
            request.assert_called_once_with(auto_combat_module.FORCE_SECONDS)
        # 消费后不再重复触发。
        with patch.object(self.task.combat, "request_combat") as request:
            self.task._consume_skill_key()
            request.assert_not_called()

    def test_listener_start_failure_degrades_to_hud_only(self):
        """键盘钩子启动失败不应向上抛出，也不阻断 HUD 检测。"""
        with patch.object(auto_combat_module._SkillKeyListener, "start", side_effect=OSError("hook failed")):
            self.task.enable()
        self.assertIsNone(self.task._listener)
        # run() 仍能推进（combat_once 用 mock 避免真实取帧）。
        with patch.object(self.task.combat, "combat_once") as once:
            self.task.run()
            once.assert_called_once_with(raise_if_not_found=False)
        self.assertIsInstance(self.task.combat, Combat)


if __name__ == "__main__":
    unittest.main()
