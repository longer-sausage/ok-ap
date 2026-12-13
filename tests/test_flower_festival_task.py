"""只替换页面识别和输入，检查花会任务从一帧到下一帧的决策。"""

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import polib
from ok import TaskDisabledException, WaitFailedException

from src.config import config
from src.data.lang import SUPPORTED_LOCALES
from src.interaction.child_session import GameChildSessionInteraction
from src.interaction.game_interaction import GameInteraction
from src.tasks.onetime import flower_festival_task as flower
from tests.test_flower_festival_image import _frame

HOME = ("entrances", 1350, 630)
ENDING_DOT = ("reward_dot", 95, 976)
MISSION_DOT = ("reward_dot", 203, 976)
SHOP_DOT = ("reward_dot", 311, 976)
ENDINGS = (("reward_cross", 1618, 321), *(("reward_seal", x, 392) for x in (1170, 1330, 1489)))
RECAP = (("recap_return", 1439, 882), ("recap_back", 1845, 21), ("recap_seals", 1231, 485))


class FlowerFestivalTaskTests(unittest.TestCase):
    def setUp(self):
        app = Mock()
        app.tr.side_effect = lambda text: text
        executor = Mock(config=config, locale="zh_CN", pause_start=None, interaction=Mock(spec=GameInteraction))
        self.task = task = flower.FlowerFestivalTask(executor, app)
        task.config = dict(task.default_config)
        task.click = self.click = Mock(return_value=True)
        task.ocr = self.ocr = Mock(return_value=[])
        task.sleep = self.sleep_mock = Mock()
        task.info_set = Mock()
        task.log_info = self.log_info = Mock()
        task.active_time = self.clock = Mock(return_value=0.0)
        self.frame = np.zeros((1080, 1920, 3), np.uint8)

    def run_frames(self, frames):
        self.task.loop = Mock(return_value=frames)
        self.task.run()

    def play_pages(self, *pages):
        """每个页面稳定两帧，返回任务实际点击的位置。"""
        self.task.config["允许本机前台操作"] = True
        self.run_frames(frame for frame in pages for _ in range(2))
        return [item.args for item in self.click.call_args_list]

    def test_registered_and_starts_on_current_screen(self):
        task = self.task
        self.assertIn([flower.__name__, "FlowerFestivalTask"], config["onetime_tasks"])
        self.assertFalse(task.should_ensure_main_on_start())
        self.assertIs(task.config["允许本机前台操作"], False)
        self.assertIs(task.config["高分修行"], False)
        self.assertEqual(task.config["修行方向"], "结缘")
        self.assertEqual(tuple(task.config_type["修行方向"]["options"]), ("法力", "勇气", "结缘", "洞察"))
        names = (
            task.name,
            task.description,
            *flower.DIRECTIONS,
            "修行方向",
            "修行轮数",
            "优先解锁新结局",
            "高分修行",
            "优先完成奇遇",
            "允许本机前台操作",
            *task.config_description.values(),
        )
        for locale in SUPPORTED_LOCALES:
            catalog = polib.mofile(str(Path(__file__).parents[1] / "i18n" / locale / "LC_MESSAGES/ok.mo"))
            for name in names:
                with self.subTest(locale=locale, text=name):
                    self.assertTrue(catalog.find(name).msgstr)

    def test_local_window_defaults_to_recognition_only(self):
        with patch.object(flower.vision, "selected_training", return_value=2) as read:
            self.run_frames([self.frame] * 4)
        self.assertTrue(read.called)
        self.click.assert_not_called()
        self.task.executor.interaction.click.assert_not_called()

    def test_cloud_scrolling_never_uses_desktop_mouse(self):
        cloud = self.task.executor.interaction = Mock(spec=flower.CloudInteraction)
        with (
            patch.object(flower.vision, "preparation_action", return_value=("scroll_team", 1620, 712)),
            patch.object(self.task, "scroll") as local_scroll,
        ):
            self.run_frames([np.zeros((720, 1280, 3), np.uint8)] * 2)
        cloud.scroll.assert_called_once_with(1080, 475, -3)
        local_scroll.assert_not_called()

    def test_remote_failure_and_backend_changes_stop_input(self):
        remote = self.task.executor.interaction = Mock(spec=GameChildSessionInteraction)
        remote.click.return_value = False
        with (
            patch.object(self.task.planner, "decide", return_value=("practice", 1600, 514)),
            self.assertRaises(WaitFailedException),
        ):
            self.run_frames([self.frame] * 2)
        remote.click.assert_called_once_with(1600, 514, down_time=0.06)
        remote.send_key.return_value = False
        with self.assertRaises(WaitFailedException):
            self.task._input("send_key", "w", down_time=1.55)
        remote.send_key.assert_called_once()
        self.task.executor.interaction = Mock(spec=GameInteraction)
        with self.assertRaises(WaitFailedException):
            self.task._input("click", key="right")
        self.click.assert_not_called()

    def test_independent_trial_must_start_on_details_and_never_from_tutorial(self):
        detail = _frame(("close", 1846, 23))
        detail[647:684, 1454:1662] = (200, 150, 110)
        detail[952:992, 1760:1800] = (201, 181, 146)
        self.assertIsNone(self.task.planner.decide(detail, 2, ""))
        with patch.object(self.task.planner, "_match", side_effect=lambda f, key, region: key == "enter_exam"):
            self.assertEqual(self.task.planner.decide(detail, 2, ""), ("start_trial", 1780, 972))
            self.assertEqual(self.task.planner.decide(detail, 2, "trial_record"), ("close_trial", 1869, 45))
            self.assertIsNone(self.task.planner.decide(detail, 2, "start_trial"))
            self.task.config["领取奖励后停止"] = True
            with self.assertRaises(WaitFailedException):
                self.play_pages(detail)
            self.click.assert_not_called()

    def test_independent_trial_does_not_start_a_training_round(self):
        self.task.config["优先解锁新结局"] = False
        steps = [
            ("start_trial", 1780, 972),
            ("exam_start", 1370, 980),
            ("battle", 0, 0),
            ("trial_result", 1585, 850),
            ("open_missions", 193, 1011),
            ("claim_mission", 1684, 243),
            ("collected", 960, 887),
            ("close_missions", 1869, 45),
            ("open", 1394, 694),
        ]
        with (
            patch.object(self.task.planner, "decide", side_effect=[step for step in steps for _ in range(2)]),
            patch.object(self.task, "_battle") as battle,
        ):
            clicks = self.play_pages(*([self.frame] * len(steps)))
        battle.assert_called_once()
        self.assertEqual(clicks, [step[1:] for step in steps[:-1] if step[0] != "battle"])
        self.log_info.assert_called_once_with("已领取活动奖励。")

    def test_trial_result_needs_leave_text_and_ignores_retry(self):
        with patch.object(flower.vision, "trial_result", return_value=True):
            self.assertIsNone(self.task.planner.decide(self.frame, 2, "battle"))
            with patch.object(self.task.planner, "_match", side_effect=lambda f, key, region: key == "leave_trial"):
                self.assertEqual(self.task.planner.decide(self.frame, 2, "battle"), ("trial_result", 1585, 850))
                self.task.config["领取奖励后停止"] = True
                with self.assertRaises(WaitFailedException):
                    self.play_pages(self.frame)
                self.click.assert_not_called()

    def test_switch_then_train_only_when_correct_disc_is_selected(self):
        self.task.config["允许本机前台操作"] = True
        self.task.config["修行方向"] = "洞察"
        # 旧画面延迟消失。选中和确认各需连续两帧，停留在同一页面不得重复点击。
        selected = [0] * 5 + [3] * 5
        with (
            patch.object(flower.vision, "selected_training", side_effect=selected),
            patch.object(flower.vision, "training_goal_met", return_value=False),
        ):
            self.run_frames([self.frame] * len(selected))
        self.assertEqual([item.args for item in self.click.call_args_list], [(1207, 919), (1207, 875)])

    def test_courage_replay_uses_mana_helper_only_if_needed(self):
        self.task.config["优先解锁新结局"] = False
        with (
            patch.object(flower.vision, "selected_training", return_value=1) as selected,
            patch.object(flower.vision, "training_bonuses", return_value={0, 1}) as bonuses,
            patch.object(flower.vision, "training_goal_met", return_value=False) as ready,
        ):
            self.assertEqual(self.task.planner.decide(self.frame, 1, "practice"), ("train", 877, 875))
            bonuses.return_value = {0}
            self.assertEqual(self.task.planner.decide(self.frame, 1, "practice"), ("choose", 712, 919))
            ready.return_value = True
            selected.return_value = 0
            self.assertEqual(self.task.planner.decide(self.frame, 1, "choose"), ("train", 712, 875))
            self.assertEqual(self.task.planner.decide(self.frame, 1, "practice"), ("choose", 877, 919))

    def test_high_score_compares_four_discs_and_waits_for_actual_selection(self):
        self.task.config["高分修行"] = True
        # 切换后旧帧多停留两次，最高百分比和最高总增量不在同一项。
        selected = [0, 0, 2, 1, 3, 3, 1, 1]
        previews = [(160, (21, 1, 2, 2)), (190, (2, 3, 23, 3)), (183, (6, 35, 3, 4)), (220, (2, 3, 3, 29))]
        with (
            patch.object(flower.vision, "selected_training", side_effect=[i for i in selected for _ in range(2)]),
            patch.object(
                flower.vision, "training_preview", side_effect=[p for p in previews for _ in range(2)]
            ) as read,
        ):
            clicks = self.play_pages(*([self.frame] * len(selected)))
        self.assertEqual(clicks, [(1042, 919), (877, 919), (1207, 919), (877, 919), (877, 875)])
        self.assertEqual(read.call_count, 7)

    def test_high_score_incomplete_gains_compare_percentages_and_clear_between_actions(self):
        self.task.config["高分修行"] = True
        self.task.planner._previews = {0: (200, (32, 1, 2, 3)), 1: (300, None), 2: (252, (4, 10, 39, 7))}
        with patch.object(flower.vision, "training_preview", return_value=None) as read:
            self.assertIsNone(self.task.planner._compare_training(self.frame, 3, 2, "preview_3"))
            read.return_value = (193, (6, 5, 3, 30))
            self.assertEqual(
                self.task.planner._compare_training(self.frame, 3, 2, "preview_3"), ("preview_1", 877, 919)
            )
        with patch.object(self.task.planner, "decide", return_value=("practice", 1600, 514)):
            self.play_pages(self.frame)
        self.assertFalse(self.task.planner._previews)

    def test_high_score_prefers_friends_and_accepts_only_verified_last_action(self):
        self.task.config["高分修行"] = True
        with (
            patch.object(flower.vision, "training_menu", return_value=True),
            patch.object(flower.vision, "stamina", side_effect=[45, 45, 29]),
            patch.object(flower.vision, "last_training_action", side_effect=[False, True]),
        ):
            self.assertEqual(self.task.planner.decide(self.frame, 2, ""), ("rest", 1721, 681))
            self.assertEqual(self.task.planner.decide(self.frame, 2, ""), ("practice", 1600, 514))
            self.assertEqual(self.task.planner.decide(self.frame, 2, ""), ("rest", 1721, 681))
        with patch.object(flower.vision, "travel_labels", return_value=[(200, 400, 284, 426), (750, 500, 834, 526)]):
            self.ocr.side_effect = [[SimpleNamespace(name="结缘")], [SimpleNamespace(name="情谊")]]
            self.assertEqual(self.task.planner._travel_target(self.frame, 2), ("visit", 792, 474))

    def test_high_score_six_helpers_do_not_change_target_and_all_endings_do_not_block_replay(self):
        self.task.config["高分修行"] = True
        with patch.object(self.task.planner, "_match", return_value=True):
            self.ocr.return_value = [SimpleNamespace(name="5/5")]
            self.assertEqual(self.task.planner.decide(_frame(HOME), 2, ""), ("open", 1394, 694))
        with patch.object(flower.vision, "focus_action", return_value=("focus_0", 1745, 692)) as focus:
            self.task.planner.decide(self.frame, 2, "open")
            self.assertEqual(focus.call_args.args[1:], (0, False))
        with patch.object(self.task.planner, "decide", side_effect=[("focus_0", 1745, 692)] * 2 + [None] * 2) as decide:
            self.play_pages(self.frame, self.frame)
            self.assertEqual(decide.call_args.args[1], 2)

    def test_low_stamina_rests_and_unknown_stamina_waits(self):
        with (
            patch.object(flower.vision, "training_menu", return_value=True),
            patch.object(flower.vision, "stamina", side_effect=[None, 40, 60]),
        ):
            self.assertIsNone(self.task.planner.decide(self.frame, 0, ""))
            self.assertEqual(self.task.planner.decide(self.frame, 0, ""), ("rest", 1721, 681))
            self.assertEqual(self.task.planner.decide(self.frame, 0, ""), ("practice", 1600, 514))

    def test_training_bonus_only_after_goal_in_new_ending_mode(self):
        with (
            patch.object(flower.vision, "selected_training", return_value=1),
            patch.object(flower.vision, "training_goal_met", return_value=False) as met,
            patch.object(flower.vision, "training_bonuses", return_value={1, 3}) as bonuses,
        ):
            self.assertEqual(self.task.planner.decide(self.frame, 2, ""), ("choose", 1042, 919))
            bonuses.assert_not_called()
            met.return_value = True
            self.assertEqual(self.task.planner.decide(self.frame, 2, ""), ("train", 877, 875))
            bonuses.return_value = set()
            self.assertEqual(self.task.planner.decide(self.frame, 2, ""), ("choose", 1042, 919))
            bonuses.return_value = {1}
            self.task.config["优先解锁新结局"] = False
            self.assertEqual(self.task.planner.decide(self.frame, 2, ""), ("choose", 1042, 919))

    def test_mana_preview_reaching_s_does_not_loop_between_training_discs(self):
        self.task.config["修行方向"] = "法力"

        # 实际法力 768。选中法力时预览为 S，切到有加成的勇气后显示 A。
        def preview(index, grade):
            # 用同一组实机圆盘交换选中与未选中的位置，让评级判断和选择判断读取同一帧。
            frame = _frame(("bonds_risk", 644, 790), (grade, 1538, 376))
            x = flower.vision.TRAINING_X[index]
            selected = frame[790:990, 982:1102]
            other = frame[790:990, x - 60 : x + 60]
            selected[:], other[:] = other.copy(), selected.copy()
            bonus = _frame(("bonus_courage", 816, 815 if index == 1 else 859))
            mask = bonus.any(axis=2)
            frame[mask] = bonus[mask]
            return frame

        mana = preview(0, "grade_s")
        courage = preview(1, "grade_a")
        # 旧画面多停留两帧时，不应重复点击勇气，也不能耗尽切回法力的次数。
        clicks = self.play_pages(mana, mana, courage, mana)
        self.assertEqual(clicks, [(877, 919), (712, 919), (712, 875)])
        # 若切到勇气后法力确已达标，则确认有加成的勇气。
        self.assertEqual(self.task.planner.decide(preview(1, "grade_s"), 0, "choose"), ("train", 877, 875))

    def test_lost_frame_or_unknown_page_interrupts_confirmation(self):
        self.task.config["允许本机前台操作"] = True
        with (
            patch.object(flower.vision, "selected_training", side_effect=[2, 2, None, 2]),
            patch.object(flower.vision, "training_goal_met", return_value=False),
        ):
            self.run_frames([self.frame, None, self.frame, self.frame, self.frame])
        self.click.assert_not_called()

    def test_unsupported_frame_shape_ignored_and_coordinates_scaled(self):
        with patch.object(flower.vision, "selected_training", return_value=1):
            self.assertIsNone(self.task.planner.decide(None, 1, ""))
            self.assertIsNone(self.task.planner.decide(np.zeros((1080, 1920), np.uint8), 1, ""))
            for w, h in ((1280, 800), (640, 360)):
                self.assertIsNone(self.task.planner.decide(np.zeros((h, w, 3), np.uint8), 1, ""))
            self.task.config["允许本机前台操作"] = True
            self.task.config["修行方向"] = "勇气"
            for w, h in ((1280, 720), (2560, 1440), (3840, 2160)):
                self.run_frames([np.zeros((h, w, 3), np.uint8)] * 2)
        self.assertEqual([item.args for item in self.click.call_args_list], [(585, 583), (1169, 1167), (1754, 1750)])

    def test_travel_prefers_matching_encounter_unless_disabled(self):
        labels = [(200, 400, 284, 426), (750, 500, 834, 526)]
        with (
            patch.object(flower.vision, "travel_map", return_value=True),
            patch.object(flower.vision, "travel_energy", return_value=True) as energy,
            patch.object(flower.vision, "travel_labels", return_value=labels) as find,
        ):
            courage, mana = Mock(), Mock()
            courage.name = "勇气"
            mana.name = "法力"
            self.ocr.side_effect = [[mana], [courage], [], [], [mana], []]
            self.assertEqual(self.task.planner.decide(self.frame, 1, ""), ("visit", 792, 474))
            self.assertIn("勇气", self.ocr.call_args.kwargs["match"])
            self.assertIn("法力", self.ocr.call_args.kwargs["match"])
            self.assertEqual(self.task.planner.decide(self.frame, 1, ""), ("leave_map", 1870, 1005))
            self.assertEqual(self.task.planner.decide(self.frame, 1, ""), ("visit", 242, 374))
            energy.return_value = False
            self.assertEqual(self.task.planner.decide(self.frame, 1, ""), ("leave_map", 1870, 1005))
            energy.return_value = True
            self.task.config["优先完成奇遇"] = False
            self.assertEqual(self.task.planner.decide(self.frame, 1, ""), ("leave_map", 1870, 1005))
            self.assertEqual(find.call_count, 3)

    def test_leave_requires_own_request_and_both_prompt_and_button(self):
        def decide(last, visible):
            with patch.object(self.task.planner, "_match", side_effect=lambda frame, key, region: key in visible):
                return self.task.planner.decide(self.frame, 2, last)

        both = {"leave_travel", "confirm"}
        self.assertIsNone(decide("visit", both))
        self.assertIsNone(decide("leave_map", {"confirm"}))
        self.assertIsNone(decide("leave_map", {"leave_travel"}))
        self.assertEqual(decide("leave_map", both), ("leave", 1250, 662))

    def test_encounter_next_repeats_with_limit_then_resets_on_new_action(self):
        self.task.config["允许本机前台操作"] = True
        advance = ("encounter_next", 1584, 1000)
        finish = ("encounter_finish", 1530, 997)
        steps = [advance] * 30 + [finish] * 4 + [advance] * 2
        with patch.object(flower.vision, "encounter_action", side_effect=steps):
            self.run_frames([self.frame] * len(steps))
        self.assertEqual(
            [item.args for item in self.click.call_args_list], [(1584, 1000)] * 12 + [(1530, 997), (1584, 1000)]
        )

    def test_ending_rewards_require_exact_claim_text(self):
        def labels(*names):
            return [[SimpleNamespace(name=name)] for name in names]

        with patch.object(self.task.planner, "_match", return_value=True):
            self.ocr.side_effect = labels("已领取", "进行中", "已领取", " 领取 ")
            self.assertEqual(
                self.task.planner._reward_step(self.frame, "ending_rewards", ""), ("claim_ending", 1467, 735)
            )
            self.ocr.side_effect = labels("已领取", "进行中", "已领取", "已领取")
            self.assertEqual(
                self.task.planner._reward_step(self.frame, "ending_rewards", "collected"), ("close_endings", 1638, 341)
            )

    def test_reward_popups_require_own_claim_and_dismiss_prompt(self):
        with patch.object(self.task.planner, "_match", return_value=True):
            self.assertIsNone(self.task.planner._reward_step(self.frame, "essence", "open_ending_rewards"))
            self.assertIsNone(self.task.planner._reward_step(self.frame, None, "open_missions"))
            self.assertEqual(self.task.planner._reward_step(self.frame, None, "close_essence"), ("collected", 960, 887))
        for missing in ("got", "dismiss"):
            with patch.object(self.task.planner, "_match", side_effect=lambda frame, key, region: key != missing):
                self.assertIsNone(self.task.planner._reward_step(self.frame, None, "claim_mission"))

    def test_mission_list_waits_for_delayed_reward_popup(self):
        with (
            patch.object(self.task.planner, "_match", side_effect=lambda frame, key, region: key == "rewards"),
            patch.object(flower.vision, "mission_ready", return_value=False),
            patch.object(flower.vision, "mission_other_tab", return_value=None),
        ):
            self.assertIsNone(self.task.planner._reward_step(self.frame, "missions", "claim_mission"))
            self.assertEqual(
                self.task.planner._reward_step(self.frame, "missions", "collected"), ("close_missions", 1869, 45)
            )
        with patch.object(self.task.planner, "_match", return_value=True):
            self.assertEqual(
                self.task.planner._reward_step(self.frame, "missions", "claim_mission"), ("collected", 960, 887)
            )

    def test_reward_only_claims_both_entries_then_stops_with_shop_dot(self):
        self.task.config["领取奖励后停止"] = True
        home = _frame(HOME, ENDING_DOT, MISSION_DOT, SHOP_DOT)
        endings = _frame(*ENDINGS)
        essence = _frame(("essence_skip", 1851, 26), ("essence_share", 1778, 894), ("essence_title", 1350, 489))
        missions = _frame(HOME, MISSION_DOT, SHOP_DOT)
        panel = (("close", 1846, 23), *(("mission_knot", 740, y) for y in (251, 390, 529)))
        other = _frame(*panel, ("mission_tab", 697, 40), ("mission_dot", 1178, 24), ("mission_pending", 1641, 201))
        ready = _frame(*panel, ("mission_tab", 1146, 40), ("mission_dot", 1178, 24), ("mission_ready", 1641, 201))
        pending = _frame(*panel, ("mission_tab", 1146, 40), ("mission_pending", 1641, 201))
        # 首次打开结局页时能领灵子，关闭展示后四项都已领取。
        self.ocr.side_effect = [[SimpleNamespace(name="领取")]] * 2 + [[SimpleNamespace(name="已领取")]] * 8
        with patch.object(self.task.planner, "_match", return_value=True):
            clicks = self.play_pages(
                home, endings, essence, endings, missions, other, ready, self.frame, pending, _frame(HOME, SHOP_DOT)
            )
        self.assertEqual(
            clicks,
            [
                (82, 1010),
                (916, 819),
                (1870, 47),
                (1638, 341),
                (193, 1011),
                (1092, 60),
                (1684, 243),
                (960, 887),
                (1869, 45),
            ],
        )
        self.log_info.assert_called_once_with("已领取活动奖励。")

    def test_reward_only_ignores_shop_when_nothing_can_be_claimed(self):
        self.task.config["领取奖励后停止"] = True
        with patch.object(self.task.planner, "_match", side_effect=lambda frame, key, region: key == "title"):
            self.assertEqual(self.play_pages(_frame(HOME, SHOP_DOT)), [])
        self.log_info.assert_called_once_with("未发现可领取的活动奖励。")

    def test_unlocked_all_checks_rewards_first_and_allows_explicit_replay(self):
        home = _frame(HOME)
        self.ocr.return_value = [SimpleNamespace(name="5 / 5")]
        with patch.object(self.task.planner, "_match", return_value=True):
            self.assertEqual(
                self.task.planner.decide(_frame(HOME, ENDING_DOT), 2, ""), ("open_ending_rewards", 82, 1010)
            )
            self.assertEqual(self.play_pages(home), [])
            self.log_info.assert_called_once_with("已达成全部修行结局。")
            self.task.config["优先解锁新结局"] = False
            self.assertEqual(self.task.planner.decide(home, 2, ""), ("open", 1394, 694))
            self.task.config["优先解锁新结局"] = True
            self.ocr.return_value = [SimpleNamespace(name="3/5")]
            self.assertEqual(self.task.planner.decide(home, 2, ""), ("open", 1394, 694))

    def test_persistent_dot_stops_instead_of_reopening_same_reward(self):
        home = _frame(HOME, ENDING_DOT)
        with patch.object(self.task.planner, "_match", return_value=True), self.assertRaises(WaitFailedException):
            self.play_pages(home, _frame(*ENDINGS), home)
        self.assertEqual([item.args for item in self.click.call_args_list], [(82, 1010), (1638, 341)])

    def test_recap_returns_without_claims_or_restart_when_rewards_disabled(self):
        self.task.config["领取活动奖励"] = False
        recap = _frame(*RECAP)
        with patch.object(self.task.planner, "_match", return_value=True):
            self.assertIsNone(self.task.planner.decide(_frame(*ENDINGS), 2, ""))
            clicks = self.play_pages(recap, _frame(HOME, ENDING_DOT, MISSION_DOT, SHOP_DOT))
        self.assertEqual(clicks, [(1628, 906)])
        self.log_info.assert_called_once_with("已完成本轮修行。")

    def test_completed_round_rechecks_rewards_and_never_starts_a_second_round(self):
        home = _frame(HOME, ENDING_DOT)
        endings = _frame(*ENDINGS)
        with patch.object(self.task.planner, "_match", return_value=True):
            clicks = self.play_pages(home, endings, _frame(HOME), _frame(*RECAP), home, endings, _frame(HOME))
        self.assertEqual(clicks, [(82, 1010), (1638, 341), (1394, 694), (1628, 906), (82, 1010), (1638, 341)])
        self.log_info.assert_called_once_with("已完成本轮修行。")

    def test_exam_skip_is_used_only_when_available_and_exits_after_score_settles(self):
        parts = (("exam_arrow", 1580, 687), ("exam_seal", 1646, 368), ("close", 1846, 23))
        self.assertEqual(self.task.planner.decide(_frame(*parts), 2, "exam_day"), ("exam", 1610, 716))
        skip = _frame(*parts, ("exam_skip", 1721, 731))
        exit_button = ("skip_exit", 1449, 918)
        result = _frame(exit_button, ("skip_totals", 1498, 571))
        self.assertIsNone(self.task.planner.decide(result, 2, "exam_skip"))  # 退出文案尚未出现
        with (
            patch.object(
                self.task.planner, "_match", side_effect=lambda frame, key, region: key in ("unlock_skip", "exit")
            ),
            patch.object(self.task, "_battle") as battle,
        ):
            self.assertIsNone(self.task.planner.decide(self.frame, 2, "visit"))
            clicks = self.play_pages(self.frame, skip, skip, _frame(exit_button), result, result)
        self.assertEqual(clicks, [(960, 985), (1740, 783), (1581, 945)])
        battle.assert_not_called()

    def test_stalled_screen_stops_without_input(self):
        self.clock.side_effect = [0, 1, 30]
        with self.assertRaises(WaitFailedException):
            self.run_frames([None, None])
        self.click.assert_not_called()

    def test_resume_waits_for_training_and_rest_animations(self):
        pages = [("open", 1394, 694), ("train", 1042, 875), ("rest", 1721, 681)]
        with patch.object(self.task.planner, "decide", side_effect=[step for step in pages for _ in range(2)]):
            self.play_pages(*([self.frame] * 3))
        waits = [call.args[0] for call in self.sleep_mock.call_args_list]
        self.assertEqual([seconds for seconds in waits if seconds >= 1], [1.9, 1.3, 1.2])

    def test_two_rounds_switch_training_with_card_then_stop_at_home(self):
        self.task.config["修行轮数"] = "2"
        self.task.config["修行方向"] = "结缘"
        self.task.config["允许本机前台操作"] = True
        pages = [
            ("open", 1394, 694),
            ("focus_3", 1507, 742),
            ("train", 1207, 875),
            ("recap", 1628, 906),
            ("open", 1394, 694),
            ("focus_0", 1745, 692),
            ("train", 712, 875),
            ("recap", 1628, 906),
            ("open", 1394, 694),
        ]
        with patch.object(
            self.task.planner, "decide", side_effect=[step for step in pages for _ in range(2)]
        ) as decide:
            self.run_frames([self.frame] * 18)
        self.assertEqual([call.args[1] for call in decide.call_args_list[::2]], [2, 2, 3, 3, 2, 2, 0, 0, 2])
        self.assertEqual([item.args for item in self.click.call_args_list], [step[1:] for step in pages[:-1]])

    def test_reward_only_cannot_start_training_or_follow_trial_tutorial(self):
        self.task.config["领取奖励后停止"] = True
        for action in ("focus_1", "open_trial", "trial_use", "battle"):
            with (
                self.subTest(action=action),
                patch.object(self.task.planner, "decide", return_value=(action, 0, 0)),
                self.assertRaises(WaitFailedException),
            ):
                self.play_pages(self.frame)
        self.click.assert_not_called()

    def test_battle_stops_on_missing_hud_and_defends_only_with_trial_party(self):
        self.task.loop = Mock(return_value=[self.frame] * 9)
        self.task.send_key = Mock()
        self.task._input_backend = self.task.executor.interaction
        with (
            patch.object(flower.vision, "exam_arena", side_effect=["approach"] * 2 + ["fighting"] * 6 + [None]),
            patch.object(flower.vision, "trial_party", side_effect=[None] + [(True, True, True)] * 5),
            patch.object(flower, "FlowerTrial") as trial,
        ):
            trial.return_value.step.side_effect = ["middle", "parry", "lshift", "f", "heavy"]
            self.task._battle()
        self.assertEqual(trial.return_value.step.call_count, 5)
        self.assertEqual([call.args[0] for call in self.task.send_key.call_args_list], ["w", "lshift", "f"])
        self.assertEqual(
            [call.kwargs.get("key", "left") for call in self.click.call_args_list], ["middle", "right", "left"]
        )

    def test_input_failure_and_user_cancellation_stop_immediately(self):
        self.task.config["允许本机前台操作"] = True
        with patch.object(flower.vision, "selected_training", return_value=2):
            for result, error in ((False, WaitFailedException), (TaskDisabledException(), TaskDisabledException)):
                with self.subTest(error=error), self.assertRaises(error):
                    self.click.side_effect = [result]
                    self.run_frames([self.frame] * 4)
        self.assertEqual(self.click.call_count, 2)
