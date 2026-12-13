"""按考核 HUD 的观测顺序验证试用队决策，不发送键鼠输入。"""

import unittest
from itertools import islice
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from src.combat import flower_trial as trial
from src.image.combat_flash import read_combat_flash, read_trial_flash
from src.image.xiaoyu_fan import FanReading
from tests.test_combat_hud import hud_frames

ALL_ALIVE = (True, True, True)


class TrialFlashTests(unittest.TestCase):
    def test_only_trial_lock_detection_ignores_timer_region(self):
        star = cv2.imread(str(Path(__file__).parent / "fixtures" / "kibo" / "locked_butterfly.png"))
        assert star is not None
        for top, expected in ((122, False), (246, True)):
            with self.subTest(top=top):
                frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
                frame[top : top + 88, 900:1020] = star
                self.assertTrue(trial.has_kibo_target_lock(frame))
                self.assertEqual(trial.has_kibo_target_lock(frame, exclude_timer=True), expected)

    def test_trial_red_warning_at_multiple_resolutions(self):
        # 红光仅有几像素宽，直接保留 1080p 实拍的局部，避免先缩小再放大削弱细线。
        sample = cv2.imread(str(Path(__file__).parent / "fixtures" / "flower_festival" / "flash_red.png"))
        assert sample is not None
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        frame[396:684, 816:1104] = sample
        for width in (960, 1280, 1920, 2560, 3840):
            with self.subTest(width=width):
                scaled = cv2.resize(frame, (width, width * 9 // 16), interpolation=cv2.INTER_AREA)
                self.assertEqual(read_trial_flash(scaled), "red")

    def test_overdrive_glow_needs_a_long_arm_to_count_as_a_trial_warning(self):
        sample = cv2.imread(str(Path(__file__).parent / "fixtures" / "flower_festival" / "flash_overdrive.png"))
        assert sample is not None
        frame = np.zeros((540, 960, 3), dtype=np.uint8)
        frame[198:342, 408:552] = sample
        self.assertEqual(read_combat_flash(frame), "yellow")
        self.assertIsNone(read_trial_flash(frame))

        # 预警叠在高亮背景上时，任一方向的长光臂仍然有效。
        for end in ((480, 405), (345, 270)):
            with self.subTest(end=end):
                overlay = frame.copy()
                cv2.line(overlay, (480, 270), end, (20, 207, 255), 2)
                self.assertEqual(read_trial_flash(overlay), "yellow")

    def test_elite_warning_and_health_bar_crossing_a_tail(self):
        # 最终考核实拍的金色十字略微倾斜，红色血条下缘与尾巴亮边交叉时容易被误认成红光。
        sheet = cv2.imread(str(Path(__file__).parent / "fixtures" / "flower_festival" / "flash_elite.png"))
        assert sheet is not None
        warning, bar = np.vsplit(sheet, 2)
        for sample, expected in ((warning, "yellow"), (bar, None)):
            frame = np.zeros((540, 960, 3), dtype=np.uint8)
            frame[198:342, 408:552] = sample
            self.assertEqual(read_combat_flash(frame), expected or "red")
            for width in (960, 1280, 1920, 2560, 3840):
                with self.subTest(expected=expected, width=width):
                    scaled = cv2.resize(frame, (width, width * 9 // 16))
                    self.assertEqual(read_trial_flash(scaled), expected)

    def test_trial_rejects_combo_lines_petals_and_enemy_health_bar(self):
        # 在检测器的 960x540 画面中截取误报点周围 144x144 的区域，再移至中央检验形状。
        sheet = cv2.imread(str(Path(__file__).parent / "fixtures" / "flower_festival" / "flash_effects.png"))
        assert sheet is not None
        frame = np.zeros((540, 960, 3), dtype=np.uint8)
        for i, sample in enumerate(np.vsplit(sheet, 4)):
            with self.subTest(sample=i):
                frame[198:342, 408:552] = sample
                self.assertEqual(read_combat_flash(frame), "yellow" if i == 0 else "red")
                self.assertIsNone(read_trial_flash(frame))

    def test_clipped_yellow_flash_only_triggers_outside_trial(self):
        frame = np.zeros((540, 960, 3), dtype=np.uint8)
        cv2.line(frame, (0, 270), (102, 270), (20, 207, 255), 2)
        cv2.line(frame, (24, 192), (24, 348), (20, 207, 255), 2)
        self.assertEqual(read_combat_flash(frame), "yellow")
        self.assertIsNone(read_trial_flash(frame))

    def test_trial_requires_four_bright_arms_for_both_colors(self):
        for color, expected in (((20, 207, 255), "yellow"), ((20, 20, 255), "red")):
            frame = np.zeros((540, 960, 3), dtype=np.uint8)
            cv2.line(frame, (402, 270), (558, 270), color, 2)
            cv2.line(frame, (480, 192), (480, 348), color, 2)
            for width in (1280, 1920, 2560):
                with self.subTest(color=expected, width=width):
                    self.assertEqual(read_trial_flash(cv2.resize(frame, (width, width * 9 // 16))), expected)
            # 右臂虽有相同颜色，但不比周围的光效亮。普通战斗仍允许只有一边清晰。
            frame[258:283, 504:544] = 255
            cv2.line(frame, (504, 270), (543, 270), color, 2)
            self.assertEqual(read_combat_flash(frame), expected)
            self.assertIsNone(read_trial_flash(frame))


class TrialRotationHudTests(unittest.TestCase):
    def test_bonded_fan_uses_wind_for_heavy_and_light_for_ready_e(self):
        fan = next(islice(hud_frames("fan_states.png", 4, 1100, 650), 2, None))
        marks = next(islice(hud_frames("element_marks.png", 10, 750, 943), 4, None))
        ready, cooling, *_ = hud_frames("skills.png", 4, 1584, 938)
        for width in (1280, 1920, 2560):
            with self.subTest(width=width), patch.object(trial.TeamManager, "team_state", return_value=(True, 0, 3)):
                rotation = trial.FlowerTrial()
                rotation.opening = False
                frame = cv2.resize(fan | marks | ready, (width, width * 9 // 16))
                cooldown = cv2.resize(fan | marks | cooling, (width, width * 9 // 16))
                self.assertEqual(rotation.action(frame, ALL_ALIVE, 0), "heavy")
                self.assertEqual(rotation.action(cooldown, ALL_ALIVE, 0.8), "attack")
                self.assertEqual(rotation.action(frame, ALL_ALIVE, 1), "e")
                self.assertEqual(rotation.action(frame, ALL_ALIVE, 1.2), "attack")
                self.assertEqual(rotation.action(frame, ALL_ALIVE, 1.7), "heavy")


class FlowerTrialTests(unittest.TestCase):
    def setUp(self):
        self.flash = self.enterContext(patch.object(trial, "read_trial_flash", return_value=None))
        self.party = self.enterContext(patch.object(trial.TeamManager, "team_state"))
        self.marks = self.enterContext(patch.object(trial, "read_element_marks", return_value={"wind": 0, "light": 0}))
        self.fan = self.enterContext(patch.object(trial, "read_xiaoyu_fan", return_value=None))
        self.ready = self.enterContext(patch.object(trial, "skill_ready", return_value=False))
        self.rotation = trial.FlowerTrial()
        self.frame = object()

    def test_defense_preempts_rotation_and_deduplicates_a_flash(self):
        with (
            patch.object(trial, "has_kibo_target_lock", return_value=True),
            patch.object(self.rotation, "action", return_value="attack"),
        ):
            self.flash.side_effect = ["yellow", "yellow", "red", "red", None, "red"]
            actions = [self.rotation.step(object(), ALL_ALIVE, t) for t in (0, 0.1, 0.2, 0.3, 0.6, 0.7)]
            self.assertEqual(actions, ["parry", "attack", "lshift", "attack", "attack", "lshift"])

    def act(self, now, slot=0, alive=ALL_ALIVE):
        self.party.return_value = (True, slot, 3)
        return self.rotation.action(self.frame, alive, now)

    def test_break_prompt_preempts_target_lock_and_throttles_until_broken(self):
        # 活动精英没有固定血条。击破后残留的 F 提示不能再触发击破。
        prompt = next(islice(hud_frames("shield_prompts.png", 7, 1005, 389), 2, None))
        broken = next(islice(hud_frames("boss_states.png", 7, 640, 72), 4, None))
        with patch.object(trial, "has_kibo_target_lock", return_value=False) as locked:
            steps = [self.rotation.step(prompt, ALL_ALIVE, t) for t in (0, 0.34, 0.35, 0.6, 0.7)]
            self.assertEqual(steps, ["f", None, "f", None, "f"])
            locked.assert_not_called()
            self.assertEqual(self.rotation.step(broken | prompt, ALL_ALIVE, 1.1), "middle")
        self.party.assert_not_called()

    def test_trial_critical_numbers_are_not_a_shield(self):
        sample = cv2.imread(str(Path(__file__).parent / "fixtures" / "flower_festival" / "shield.png"))
        assert sample is not None
        for icon, expected in zip(np.vsplit(sample, 3), (False, True, True), strict=True):
            frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
            frame[389:539, 1005:1125] = icon
            self.assertEqual(trial.shield_prompt_visible(frame), expected)
            self.assertIsNone(self.rotation.step(frame, (False, False, False), 0))

    def test_briefly_hidden_star_keeps_attacking_without_toggling_lock(self):
        with (
            patch.object(trial, "shield_prompt_visible", return_value=False),
            patch.object(trial, "has_kibo_target_lock", side_effect=[True, False, True, False, False]),
            patch.object(self.rotation, "action", return_value="attack"),
        ):
            steps = [self.rotation.step(self.frame, ALL_ALIVE, t) for t in (0, 1.3, 1.4, 2.8, 3.0)]
        self.assertEqual(steps, ["attack", "attack", "attack", "attack", "middle"])

    def test_lock_retries_back_off_until_star_returns(self):
        with (
            patch.object(trial, "shield_prompt_visible", return_value=False),
            patch.object(trial, "has_kibo_target_lock", return_value=False) as locked,
            patch.object(self.rotation, "action", return_value="attack"),
        ):
            steps = [self.rotation.step(self.frame, ALL_ALIVE, t) for t in (0, 2.9, 3.1, 6.2, 13, 13.2)]
            self.assertEqual(steps, ["middle", "attack", "middle", "attack", "attack", "middle"])
            locked.return_value = True
            self.assertEqual(self.rotation.step(self.frame, ALL_ALIVE, 14), "attack")
            locked.return_value = False
            self.assertEqual(self.rotation.step(self.frame, ALL_ALIVE, 16.4), "middle")

    def test_opening_waits_for_wind_but_never_waits_indefinitely(self):
        self.assertEqual(self.act(0), "attack")
        self.assertEqual(self.act(1.3), "attack")
        self.marks.assert_not_called()
        self.assertEqual(self.act(1.5), "attack")
        self.assertEqual(self.act(2.9), "3")
        self.ready.assert_not_called()

    def test_three_two_one_rotation_starts_each_turn_only_when_slot_changes(self):
        self.marks.return_value = {"wind": 1, "light": 0}
        self.assertEqual(self.act(0), "attack")
        self.assertEqual(self.act(1.5), "3")
        self.assertIsNone(self.act(1.8))
        self.assertEqual(self.act(2.0, 2), "attack")
        self.assertEqual(self.act(5.2, 2), "attack")
        self.assertEqual(self.act(5.6, 2), "2")
        self.assertEqual(self.act(6.0, 1), "heavy")
        self.assertEqual(self.act(8.0, 1), "attack")
        self.assertEqual(self.act(11.1, 1), "1")
        self.assertEqual(self.act(11.4), "heavy")
        self.assertEqual(self.act(12.0), "attack")
        self.assertEqual(self.act(13.1), "heavy")
        self.assertEqual(self.act(21.5), "3")

    def test_interrupted_switch_retries_then_pauses_and_recovers(self):
        # 三次切换输入后仍读到一号位。先普攻，等待一秒后才重试。
        self.marks.return_value = {"wind": 1, "light": 0}
        times = [0, 1.5, 2.0, 2.2, 2.9, 3.6, 4.0, 4.7]
        self.assertEqual([self.act(t) for t in times], ["attack", "3", None, "3", "3", "attack", None, "3"])
        self.assertEqual(self.act(4.9, 2), "attack")
        self.assertEqual(self.act(8.5, 2), "2")

    def test_hidden_hud_incomplete_party_or_downed_active_slot_cannot_cast(self):
        for state in ((False, -1, 0), (True, 0, 2)):
            self.party.return_value = state
            self.assertIsNone(self.rotation.action(self.frame, ALL_ALIVE, 0))
        self.assertIsNone(self.act(1, 1, (True, False, True)))
        self.assertIsNone(self.act(2, 0, (False, False, False)))
        self.ready.assert_not_called()
        self.assertEqual(self.act(3), "attack")

    def test_skip_fallen_teammates_and_use_skills_when_alone(self):
        self.assertEqual(self.act(0), "attack")
        self.assertEqual(self.act(3, 0, (True, True, False)), "2")
        self.assertEqual(self.act(3.5, 1), "heavy")
        self.assertEqual(self.act(9, 1, (False, True, True)), "3")
        self.assertEqual(self.act(10, 2), "attack")
        self.ready.return_value = True
        self.assertEqual(self.act(14, 2, (False, False, True)), "r")
        self.assertEqual(self.act(15, 2, (True, False, True)), "1")

    def test_skill_priority_throttles_each_key_and_resets_for_new_slot(self):
        self.ready.return_value = True
        self.assertEqual([self.act(t, 2) for t in (0, 0.2, 0.4, 0.6, 1.2)], ["r", "q", "e", "attack", "r"])
        # 尚在重试冷却中的按键不应重复请求识别。
        self.assertEqual([item.args[1] for item in self.ready.call_args_list], ["r", "q", "e", "r"])
        self.assertEqual(self.act(1.3, 1), "heavy")
        self.assertEqual(self.act(1.4, 1), "r")

    def test_starborn_heavy_once_after_copy_even_if_e_never_ready(self):
        self.ready.side_effect = lambda frame, key: key == "e"
        self.assertEqual(self.act(0, 2), "e")
        self.assertEqual(self.act(1, 2), "heavy")
        self.assertEqual(self.act(1.9, 2), "e")
        self.assertEqual(self.act(2.6, 2), "attack")
        self.assertEqual(self.act(3.6, 2), "2")
        self.assertEqual(self.act(4, 1), "heavy")
        self.ready.side_effect = None
        self.assertEqual(self.act(5, 2), "attack")
        self.assertEqual(self.act(6.2, 2), "heavy")

    def test_before_bond_prefers_light_e_then_builds_charge_even_without_wind(self):
        self.act(0, 2)
        self.ready.side_effect = lambda frame, key: key == "e"
        self.marks.return_value = {"wind": 0, "light": 1}
        self.assertEqual(self.act(1), "e")
        self.assertEqual(self.act(1.2), "attack")
        self.assertEqual(self.act(1.6), "heavy")
        self.marks.return_value = {"wind": 0, "light": 0}
        self.assertEqual(self.act(2.5), "attack")

    def test_burst_lights_full_fan_and_uses_only_the_available_marks(self):
        self.act(0, 2)
        self.ready.return_value = True
        self.assertEqual(self.act(1), "r")
        self.fan.return_value = FanReading(angle=60, lit=True)
        self.marks.return_value = {"wind": 0, "light": 1}
        self.assertEqual(self.act(4), "e")
        self.fan.return_value = None
        self.marks.return_value = {"wind": 1, "light": 0}
        self.assertEqual(self.act(4.2), "attack")
        self.assertEqual(self.act(4.6), "heavy")
        self.assertEqual(self.act(5.9), "attack")
        # 加成即将结束时长按来不及命中，不拖延切人。
        self.assertEqual(self.act(13.7), "attack")
        self.assertEqual(self.act(14.1), "3")

    def test_burst_without_light_uses_one_ready_e_then_attacks(self):
        self.act(0, 2)
        self.ready.return_value = True
        self.assertEqual(self.act(1), "r")
        self.fan.return_value = FanReading(angle=60, lit=True)
        self.marks.return_value = {"wind": 0, "light": 0}
        self.assertEqual(self.act(4), "e")
        self.assertEqual(self.act(6), "attack")

    def test_bond_without_marks_keeps_attacking_even_when_fan_temporarily_hidden(self):
        self.act(0, 2)
        self.assertEqual(self.act(1), "heavy")
        self.ready.reset_mock()
        self.ready.return_value = True
        self.fan.return_value = FanReading(angle=30, lit=True)
        self.assertEqual(self.act(9), "attack")
        self.fan.return_value = None
        self.assertEqual(self.act(13.9), "attack")
        self.ready.assert_not_called()
        self.assertEqual(self.act(14.1), "3")

    def test_unlit_or_fully_open_fan_does_not_trigger_bond(self):
        self.act(0, 2)
        self.fan.return_value = FanReading(angle=30, lit=False)
        self.assertEqual(self.act(1), "heavy")
        self.fan.return_value = FanReading(angle=60, lit=True)
        self.assertEqual(self.act(3), "heavy")

    def test_late_burst_protects_five_seconds_without_refreshing_forever(self):
        self.act(0, 2)
        self.assertEqual(self.act(1), "heavy")
        self.ready.return_value = True
        self.assertEqual(self.act(10.9), "r")
        self.ready.reset_mock()
        # R 在画面上始终亮着，不能靠重发不断延长保护时间。
        for now in (11.2, 12.5, 14.0, 15.8):
            self.assertEqual(self.act(now), "attack")
        self.assertEqual(self.act(16.1), "3")
        self.ready.assert_not_called()

    def test_solo_xiaoyu_keeps_using_fan_and_heavy_attacks(self):
        solo = (True, False, False)
        self.assertEqual(self.act(0, alive=solo), "heavy")
        self.assertEqual(self.act(12, alive=solo), "heavy")
        self.fan.return_value = FanReading(angle=30, lit=True)
        self.assertEqual(self.act(14, alive=solo), "attack")
        self.fan.return_value = None
        self.assertEqual(self.act(18.9, alive=solo), "attack")
        self.assertEqual(self.act(19.1, alive=solo), "heavy")
