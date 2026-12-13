import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import cv2
import numpy as np

from src.image import flower_festival as festival

SAMPLES = Path(__file__).parent / "fixtures" / "flower_festival"
MAP_PARTS = (("sidebar", 28, 500), ("actions", 1716, 32), ("finish", 1804, 974))
TRIAL_TAGS = tuple(("arena_trial", 1824, y) for y in (197, 282, 367))
SP_LABELS = (("sp_label", 108, 400), ("sp_limit", 425, 400))


def _frame(*parts):
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    for name, x, y in parts:
        sample = cv2.imread(str(SAMPLES / f"{name}.png"))
        assert sample is not None, name
        h, w = sample.shape[:2]
        frame[y : y + h, x : x + w] = sample
    return frame


class FlowerFestivalImageTests(unittest.TestCase):
    def test_both_entrances_required(self):
        home = _frame(("entrances", 1350, 630))
        self.assertTrue(festival.event_home(home))
        self.assertFalse(festival.travel_map(home))
        home[:, 1490:] = 0
        self.assertFalse(festival.event_home(home))

    def test_first_recap_only_opens_highlighted_entrance_and_leaves_bonds(self):
        home = ("entrances", 1350, 630)
        highlight = [("bonds_hint", 1077, 362), ("bonds_shade", 1369, 669), ("bonds_glow", 1448, 284)]
        bonds = [
            ("recap_back", 1845, 21),
            ("bonds_knot", 1638, 26),
            ("bonds_petal", 722, 608),
            ("bonds_petal", 1168, 608),
            ("bonds_label", 534, 372),
        ]
        guided = ("bonds_guide", 817, 495)
        cleared = ("bonds_clear", 1069, 496)
        cases = [
            ([home], None),
            ([home, ("recap_guide", 817, 495)], ("recap_help", 1114, 562)),
            ([home, *highlight], ("open_bonds", 1518, 665)),
            ([*bonds[:-1], cleared], None),  # 邂逅页加载中
            ([*bonds, guided], ("bonds_help", 1114, 562)),
            ([*bonds, cleared], ("back_bonds", 1867, 44)),
        ]
        for parts, expected in cases:
            frame = _frame(*parts)
            for width in (1280, 1920, 2560, 3840):
                with self.subTest(expected=expected, width=width):
                    scaled = cv2.resize(frame, (width, width * 9 // 16))
                    self.assertEqual(festival.first_recap_action(scaled), expected)
        for missing in highlight:
            partial = _frame(home, *(part for part in highlight if part != missing))
            self.assertIsNone(festival.first_recap_action(partial))
        for missing in bonds:
            partial = _frame(guided, *(part for part in bonds if part != missing))
            self.assertIsNone(festival.first_recap_action(partial))
        partial = _frame(*bonds, guided)
        partial[556:576, 1105:1127] = 255
        self.assertIsNone(festival.first_recap_action(partial))

    def test_home_badges_prioritize_endings_and_ignore_shop(self):
        home = ("entrances", 1350, 630)
        endings = ("reward_dot", 95, 976)
        missions = ("reward_dot", 203, 976)
        shop = ("reward_dot", 311, 976)
        self.assertIsNone(festival.reward_badge(_frame(endings, missions)))
        self.assertIsNone(festival.reward_badge(_frame(home, shop)))
        for parts, expected in (((endings, missions), "open_ending_rewards"), ((missions,), "open_missions")):
            frame = _frame(home, *parts)
            for width in (1280, 1920, 2560, 3840):
                with self.subTest(expected=expected, width=width):
                    scaled = cv2.resize(frame, (width, width * 9 // 16))
                    self.assertEqual(festival.reward_badge(scaled), expected)
                    self.assertIsNone(festival.reward_page(scaled))

    def test_second_recap_trial_list_waits_for_dialogue_or_return(self):
        close = ("close", 1846, 23)
        guide = _frame(close, ("recap_guide", 817, 495))
        guide[956:991, 1476:1806] = (98, 162, 159)
        guide[254:284, 1144:1262] = (91, 70, 157)
        self.assertEqual(festival.first_recap_action(guide), ("trial_help", 1114, 562))
        guide[495:582, 817:1131] = 0
        self.assertIsNone(festival.first_recap_action(guide))
        self.assertIsNone(festival.first_recap_action(guide, "open_trial"))
        self.assertEqual(festival.first_recap_action(guide, "close_trial"), ("close_trial_list", 1869, 45))
        guide[23:68, 1846:1894] = 0
        self.assertIsNone(festival.first_recap_action(guide, "close_trial"))

    def test_second_recap_only_advances_highlighted_controls(self):
        home = _frame()
        home[643:672, 1496:1540] = (81, 62, 53)
        home[538:854, 1587:1592] = 255
        home[784:803, 1623:1639] = (92, 76, 172)
        use = _frame()
        use[956:991, 1476:1806] = (98, 162, 159)
        use[254:284, 1144:1262] = (35, 28, 63)
        use[934:941, 1424:1853] = 255
        record = _frame()
        record[647:684, 1454:1662] = (81, 61, 49)
        record[885:1006, 116:564] = 255
        record[841:932, 85:157] = (185, 165, 248)
        for frame, (left, top, right, bottom), expected in (
            (home, (1310, 681, 1541, 763), ("open_trial", 1620, 679)),
            (use, (1537, 817, 1745, 884), ("trial_use", 1622, 976)),
            (record, (279, 670, 597, 773), ("trial_record", 412, 978)),
        ):
            with self.subTest(expected=expected):
                self.assertIsNone(festival.first_recap_action(frame))
                frame[top:bottom, left:right] = 235
                self.assertEqual(festival.first_recap_action(frame), expected)
        # 真正试炼入口出现时只允许关闭。
        details = _frame(("close", 1846, 23))
        details[647:684, 1454:1662] = (199, 143, 114)
        details[952:992, 1760:1800] = (216, 186, 168)
        self.assertEqual(festival.first_recap_action(details), ("close_trial", 1869, 45))

    def test_end_rewards_essence_and_recap(self):
        ending = [("reward_cross", 1618, 321), *(("reward_seal", x, 392) for x in (1170, 1330, 1489))]
        essence = [("essence_skip", 1851, 26), ("essence_share", 1778, 894), ("essence_title", 1350, 489)]
        recap = [("recap_return", 1439, 882), ("recap_back", 1845, 21), ("recap_seals", 1231, 485)]
        for parts, expected in ((ending, "ending_rewards"), (essence, "essence"), (recap, "recap")):
            for width in (1280, 1920, 2560, 3840):
                with self.subTest(expected=expected, width=width):
                    scaled = cv2.resize(_frame(*parts), (width, width * 9 // 16))
                    self.assertEqual(festival.reward_page(scaled), expected)
                    self.assertFalse(festival.mission_ready(scaled))
            for missing in parts:
                with self.subTest(expected=expected, missing=missing):
                    self.assertIsNone(festival.reward_page(_frame(*(part for part in parts if part != missing))))

    def test_collected_reward_columns_turn_purple(self):
        frame = _frame(("reward_cross", 1618, 321), *(("reward_seal", x, 392) for x in (1170, 1330, 1489)))
        for x in (1193, 1353, 1512):
            with self.subTest(column=x):
                frame[396:428, x - 21 : x + 19] = (197, 163, 175)
                self.assertIsNone(festival.reward_page(frame))
                frame[408:416, x - 4 : x + 4] = (154, 128, 174)
                self.assertEqual(festival.reward_page(frame), "ending_rewards")

    def test_mission_page_with_one_remaining_task_and_faded_claimed_rows(self):
        frame = _frame(
            ("close", 1846, 23),
            ("mission_tab", 697, 40),
            ("mission_knot", 740, 251),
            ("mission_claimed_knot", 740, 390),
            ("mission_claimed_knot", 740, 529),
        )
        for width in (1280, 1920, 2560):
            scaled = cv2.resize(frame, (width, width * 9 // 16))
            self.assertEqual(festival.reward_page(scaled), "missions")
            self.assertFalse(festival.mission_ready(scaled))
        frame[529:588, 740:776] = 0
        self.assertIsNone(festival.reward_page(frame))

    def test_mission_ready_only_for_highlighted_first_row(self):
        panel = [("close", 1846, 23), *(("mission_knot", 740, y) for y in (251, 390, 529))]
        left, right = ("mission_tab", 697, 40), ("mission_tab", 1146, 40)
        # 右页红点用左页的实测样本按两个页签中心距平移。
        first_dot, second_dot = ("mission_dot", 918, 24), ("mission_dot", 1178, 24)
        ready = ("mission_ready", 1641, 201)
        pending = ("mission_pending", 1641, 201)
        pink = ("mission_pink", 1641, 201)
        cases = [
            ((left, ready, first_dot), True, None),
            ((left, pending, first_dot), False, None),
            ((left, pending, second_dot), False, 1092),
            ((right, pink, first_dot), False, 832),
            ((right, pink), False, None),
        ]
        for parts, can_claim, other in cases:
            frame = _frame(*panel, *parts)
            for width in (1280, 1920, 2560, 3840):
                with self.subTest(parts=parts, width=width):
                    scaled = cv2.resize(frame, (width, width * 9 // 16))
                    self.assertEqual(festival.reward_page(scaled), "missions")
                    self.assertEqual(festival.mission_ready(scaled), can_claim)
                    self.assertEqual(festival.mission_other_tab(scaled), other)
        transition = _frame(*panel, left, right, ready, first_dot)
        self.assertIsNone(festival.reward_page(transition))
        self.assertIsNone(festival.mission_other_tab(transition))
        self.assertFalse(festival.mission_ready(transition))

    def test_sp_and_action_petals(self):
        for amount in (40, 60, 100):
            menu = _frame(("menu", 1540, 269), ("petals", 1760, 80), *SP_LABELS, (f"sp{amount}", 150, 405))
            for width in (1280, 1920, 2048, 2560, 3840):
                with self.subTest(amount=amount, width=width):
                    frame = cv2.resize(menu, (width, width * 9 // 16))
                    self.assertTrue(festival.training_menu(frame))
                    self.assertEqual(festival.stamina(frame), amount)
                    self.assertIsNone(festival.selected_training(frame))
                    self.assertFalse(festival.training_result(frame))
            menu[80:104, 1760:1840] = 0
            self.assertFalse(festival.training_menu(menu))
            self.assertIsNone(festival.stamina(menu))

    def test_stamina_tolerates_only_the_first_dark_column(self):
        menu = _frame(("menu", 1540, 269), ("petals", 1760, 80), *SP_LABELS, ("sp40", 150, 405))
        menu[413:416, 156] = 0
        self.assertEqual(festival.stamina(menu), 40)
        menu[413:416, 157] = 0
        self.assertIsNone(festival.stamina(menu))
        menu[413:416, 156] = menu[413:416, 158]
        self.assertIsNone(festival.stamina(menu))

    def test_obscured_menu_or_broken_bar(self):
        menu = _frame(("menu", 1540, 269), ("petals", 1760, 80), *SP_LABELS, ("sp100", 150, 405))
        menu[410:418, 250:265] = 0
        self.assertIsNone(festival.stamina(menu))
        menu[410:418, 156:386] = 0
        self.assertIsNone(festival.stamina(menu))
        self.assertFalse(festival.training_menu(menu // 2))
        menu[665:700, 1690:1750] = 0
        self.assertFalse(festival.training_menu(menu))

    def test_hidden_stamina_is_not_zero_during_encounter_animation(self):
        parts = (("menu", 1540, 269), ("petals", 1760, 80), ("sp_hidden", 108, 400))
        for labels in ((), SP_LABELS[:1], SP_LABELS[1:]):
            menu = _frame(*parts, *labels)
            self.assertTrue(festival.training_menu(menu))
            self.assertIsNone(festival.stamina(menu))
        # 两侧标记完整、槽内无填充时，才属于真正的空体力条。
        self.assertEqual(festival.stamina(_frame(*parts, *SP_LABELS)), 0)

    def test_last_training_action_needs_final_recommendation_day_and_counter(self):
        menu = _frame(("menu", 1540, 269), ("petals", 1760, 80))
        cases = (
            ("1/3", "1", "下次考核推荐：修行境界6", True),
            ("·1 / 3", "1", "6", True),
            ("2/3", "1", "6", False),
            ("1/3", "2", "6", False),
            ("1/3", "1", "3", False),
            ("1/3", "1", "16", False),
            ("1/3", "1", "", False),
        )
        for width in (1280, 1920, 2560, 3840):
            frame = cv2.resize(menu, (width, width * 9 // 16))
            for counter, day, rank, expected in cases:
                with self.subTest(width=width, counter=counter, day=day, rank=rank):
                    ocr = Mock(side_effect=[[SimpleNamespace(name=v)] if v else [] for v in (counter, day, rank)])
                    self.assertEqual(festival.last_training_action(frame, ocr), expected)

    def test_last_training_action_skips_ocr_before_last_petal(self):
        menu = _frame(("menu", 1540, 269), ("petals", 1760, 80))
        ocr = Mock()
        self.assertFalse(festival.last_training_action(menu // 2, ocr))
        for x in (1799, 1824):
            earlier = menu.copy()
            earlier[85:97, x - 6 : x + 6] = 255
            self.assertFalse(festival.last_training_action(earlier, ocr))
        ocr.assert_not_called()

    def test_rest_close_and_recovery_are_distinct(self):
        resting = _frame(("close", 1846, 23))
        result = _frame(("rest_recovery", 924, 510))
        for width in (1280, 1920, 2560, 3840):
            with self.subTest(width=width):
                before, after = (cv2.resize(frame, (width, width * 9 // 16)) for frame in (resting, result))
                self.assertTrue(festival.close_visible(before))
                self.assertFalse(festival.rest_result(before))
                self.assertFalse(festival.close_visible(after))
                self.assertTrue(festival.rest_result(after))
        resting[23:68, 1846:1894] = 255
        self.assertFalse(festival.close_visible(resting))
        result[528:550, 1140:1236] = 255
        self.assertFalse(festival.rest_result(result))

    def test_selected_training_and_failure_rate_badge(self):
        for sample, index in (("bonds_risk", 2), ("insight", 3)):
            row = _frame((sample, 644, 790))
            for width in (1280, 1920, 2560):
                with self.subTest(sample=sample, width=width):
                    frame = cv2.resize(row, (width, width * 9 // 16))
                    self.assertEqual(festival.selected_training(frame), index)
                    self.assertFalse(festival.training_result(frame))
                    self.assertIsNone(festival.stamina(frame))
            # 切换动画中两个圆盘同时升起，或有一个按钮被遮挡，都不能确认。
            x = festival.TRAINING_X[index]
            row[790:990, 652:772] = row[790:990, x - 60 : x + 60]
            self.assertIsNone(festival.selected_training(row))
            row[790:990, 652:772] = 0
            self.assertIsNone(festival.selected_training(row))

    def test_training_bonuses_move_with_selection_and_exclude_clothing(self):
        # 结缘圆盘左上有深红衣袖和失败率提示，洞察的绳结被花瓣部分遮挡。
        bonds = ("bonds_risk", 644, 790)
        insight = ("insight", 644, 790)
        magic = ("bonus_magic", 651, 859)
        courage = ("bonus_courage", 816, 859)
        bonus = ("bonus_bonds", 981, 815)
        for parts, selected, expected in (
            ((bonds,), 2, set()),
            ((bonds, magic, bonus), 2, {0, 2}),
            ((insight,), 3, {3}),
            ((insight, courage), 3, {1, 3}),
        ):
            for width in (1280, 1920, 2560, 3840):
                with self.subTest(parts=parts, width=width):
                    frame = cv2.resize(_frame(*parts), (width, width * 9 // 16))
                    self.assertEqual(festival.selected_training(frame), selected)
                    self.assertEqual(festival.training_bonuses(frame, selected), expected)
        partial = _frame(bonds, magic, bonus)
        partial[859:876, 651:693] = 0
        partial[845:870, 981:1023] = 0
        self.assertEqual(festival.training_bonuses(partial, 2), set())

    def test_training_goal_needs_s_or_ss_in_the_requested_slot(self):
        # 实机为结缘，平移到其他位置验证索引。预览增量和首页评级都不能用来判定。
        row = ("bonds_risk", 644, 790)
        for sample in ("grade_a", "grade_s", "grade_ss"):
            for target, (x, y) in enumerate(((1538, 376), (1718, 376), (1538, 560), (1718, 560))):
                frame = _frame(row, (sample, x, y))
                for width in (1280, 1920, 2560, 3840):
                    with self.subTest(sample=sample, target=target, width=width):
                        scaled = cv2.resize(frame, (width, width * 9 // 16))
                        self.assertEqual(festival.training_goal_met(scaled, target), sample != "grade_a")
                        self.assertFalse(festival.training_goal_met(scaled, (target + 1) % 4))
        self.assertFalse(festival.training_goal_met(_frame(("grade_ss", 1538, 560)), 2))
        self.assertFalse(festival.training_goal_met(_frame(row, ("grade_s", 1600, 510)), 2))
        partial = _frame(row, ("grade_ss", 1538, 560))
        partial[560:600, 1570:1602] = 0
        self.assertFalse(festival.training_goal_met(partial, 2))

    def test_result_requires_arrows_and_values(self):
        result = _frame(("result", 628, 750))
        self.assertTrue(festival.training_result(result))
        self.assertTrue(festival.training_result(cv2.resize(result, (2560, 1440))))
        self.assertIsNone(festival.selected_training(result))
        self.assertIsNone(festival.stamina(result))
        for y in (760, 900):
            partial = result.copy()
            partial[y : y + 45] = 0
            self.assertFalse(festival.training_result(partial))

    def test_day_summary_requires_seal_and_one_banner(self):
        date = ("date", 1420, 584)
        seal = ("new_day", 1264, 234)
        gains = ("gains", 1264, 234)
        for page, regions in ((1, (seal, date)), (2, (gains,)), (None, (date,)), (None, (date, gains))):
            with self.subTest(regions=regions):
                frame = _frame(*regions)
                self.assertEqual(festival.day_summary(frame), page)
                self.assertEqual(festival.day_summary(cv2.resize(frame, (2560, 1440))), page)
                self.assertFalse(festival.training_result(frame))

    def test_map_needs_sidebar_actions_and_finish(self):
        frame = _frame(*MAP_PARTS)
        self.assertTrue(festival.travel_map(frame))
        self.assertTrue(festival.travel_map(cv2.resize(frame, (2560, 1440))))
        self.assertFalse(festival.travel_map(frame // 2))
        self.assertIsNone(festival.day_summary(frame))
        for missing in MAP_PARTS:
            with self.subTest(missing=missing):
                self.assertFalse(festival.travel_map(_frame(*(part for part in MAP_PARTS if part != missing))))

    def test_map_labels_ignore_background_and_round_counters(self):
        # 集市左侧建筑与底色相近，巡游团为三字，洞察下方有剩余轮数。
        labels = (("labels_right", 544, 434), ("labels_left", 340, 720))
        self.assertEqual(festival.travel_labels(_frame(*labels)), [])
        frame = _frame(*MAP_PARTS, *labels)
        expected = [(752, 461), (616, 471), (406, 744), (516, 784)]
        for width in (1280, 1920, 2560, 3840):
            with self.subTest(width=width):
                boxes = festival.travel_labels(cv2.resize(frame, (width, width * 9 // 16)))
                self.assertEqual(len(boxes), len(expected))
                for (left, top, right, bottom), (x, y) in zip(boxes, expected, strict=True):
                    self.assertLessEqual(abs((left + right) / 2 - x), 2)
                    self.assertLessEqual(abs((top + bottom) / 2 - y), 2)
                    self.assertEqual((right - left, bottom - top), (84, 26))
        frame[750:820, 460:570] = 0
        self.assertEqual(len(festival.travel_labels(frame)), 3)

    def test_ending_guide_and_entry(self):
        flowers = [("ending_dark", x, y) for x, y in ((330, 395), (560, 191), (1286, 191), (1519, 395))]
        help_page = _frame(*flowers, ("ending_first", 925, 100), ("hidden_button", 774, 936), ("guide", 1110, 95))
        entry = _frame(*flowers, ("ending_dark", 925, 100), ("enter_button", 774, 936), ("guide_enter", 830, 802))
        for frame, page in ((help_page, "ending_help"), (entry, "ending_enter")):
            with self.subTest(page=page):
                self.assertEqual(festival.exam_page(frame), page)
                self.assertEqual(festival.exam_page(cv2.resize(frame, (2560, 1440))), page)
                self.assertIsNone(festival.ending_action(frame, -1))
                frame[100:170, 925:995] = 0
                self.assertIsNone(festival.exam_page(frame))

    def test_new_ending_requires_badge_and_current_selection(self):
        panel = [("ending_title", 898, 324), ("enter_button", 774, 936)]
        locked = [("ending_locked", x, y) for x, y in ((1291, 181), (335, 385), (1524, 385))]
        complete = ("ending_complete", 931, 781)
        chosen = _frame(*panel, *locked, ("ending_done", 930, 90), ("ending_chosen", 565, 181))
        available = _frame(*panel, *locked, complete, ("ending_replay", 930, 90), ("ending_available", 565, 181))
        for frame, expected in ((chosen, ("ending_enter", 960, 966)), (available, ("select_ending", 595, 226))):
            for width in (1280, 1920, 2560, 3840):
                with self.subTest(expected=expected, width=width):
                    scaled = cv2.resize(frame, (width, width * 9 // 16))
                    for target in (-1, 1):
                        self.assertEqual(festival.ending_action(scaled, target), expected)
                    for target in (0, 2, 3, 4):
                        self.assertIsNone(festival.ending_action(scaled, target))
                    self.assertIsNone(festival.exam_page(scaled))
        # 选项已切换但前一个结局的完结标志尚未消失。
        chosen[781:811, 931:993] = available[781:811, 931:993]
        self.assertIsNone(festival.ending_action(chosen, 1))
        for frame in (chosen, available):
            frame[181:216, 625:650] = 255
            self.assertIsNone(festival.ending_action(frame, -1))
            self.assertIsNone(festival.ending_action(frame, 1))

    def test_new_ending_direction_and_default_priority(self):
        # 用贰的已解锁样本平移到其余位置，核对各方向坐标和自动选择次序。
        points = [(960, 135), (595, 226), (1321, 226), (365, 430), (1554, 430)]
        panel = [("ending_title", 898, 324), ("enter_button", 774, 936)]
        options = [("ending_available", x - 30, y - 45) for x, y in points[:-1]]
        frame = _frame(*panel, *options, ("ending_chosen", 1524, 385))
        for target, (x, y) in zip((-1, 1, 2, 3), points[:-1], strict=True):
            self.assertEqual(festival.ending_action(frame, target), ("select_ending", x, y))
            self.assertEqual(festival.ending_action(frame, -1), ("select_ending", x, y))
            frame[y - 45 : y - 10, x + 30 : x + 55] = 255
        self.assertEqual(festival.ending_action(frame, 0), ("ending_enter", 960, 966))
        self.assertEqual(festival.ending_action(frame, -1), ("ending_enter", 960, 966))
        frame[181:256, 565:650] = frame[385:460, 1524:1609]
        self.assertIsNone(festival.ending_action(frame, -1))

    def test_replay_only_when_requested_and_complete_stamp_is_visible(self):
        panel = [("ending_title", 898, 324), ("enter_button", 774, 936)]
        options = [("ending_locked", x, y) for x, y in ((1291, 181), (335, 385), (1524, 385))]
        frame = _frame(*panel, *options, ("ending_done", 930, 90), ("ending_replay", 565, 181))
        self.assertIsNone(festival.ending_action(frame, 1, allow_replay=True))
        frame[781:811, 931:993] = _frame(("ending_complete", 931, 781))[781:811, 931:993]
        self.assertIsNone(festival.ending_action(frame, 1))
        self.assertIsNone(festival.ending_action(frame, 3, allow_replay=True))
        self.assertEqual(festival.ending_action(frame, 1, allow_replay=True), ("ending_enter", 960, 966))
        self.assertEqual(
            festival.ending_action(frame, 3, allow_replay=True, high_score=True), ("ending_enter", 960, 966)
        )
        # 指定路线尚未解锁时，优先已开放的解缘。若指定勇气，则仍应直接进入狐拳。
        frame[181:256, 1291:1376] = _frame(("ending_done", 1291, 181))[181:256, 1291:1376]
        self.assertEqual(
            festival.ending_action(frame, 3, allow_replay=True, high_score=True), ("select_ending", 1321, 226)
        )
        self.assertEqual(
            festival.ending_action(frame, 1, allow_replay=True, high_score=True), ("ending_enter", 960, 966)
        )

    def test_exam_notice_and_button(self):
        notice = _frame(("exam_notice", 840, 460))
        self.assertEqual(festival.exam_page(notice), "exam_day")
        notice[529:556, 1164:1188] = 255
        self.assertIsNone(festival.exam_page(notice))
        parts = (("exam_arrow", 1580, 687), ("exam_seal", 1646, 368), ("close", 1846, 23))
        button = _frame(*parts)
        self.assertEqual(festival.exam_page(button), "exam")
        self.assertEqual(festival.exam_page(cv2.resize(button, (2560, 1440))), "exam")
        button[23:68, 1846:1894] = 0
        self.assertIsNone(festival.exam_page(button))
        skip = _frame(*parts, ("exam_skip", 1721, 731))
        for width in (1280, 1920, 2560, 3840):
            with self.subTest(width=width):
                self.assertEqual(festival.exam_page(cv2.resize(skip, (width, width * 9 // 16))), "exam_skip")
        self.assertEqual(festival.EXAM_SKIP, (1740, 783))
        skip[766:794, 1730:1751] = 255
        self.assertEqual(festival.exam_page(skip), "exam")

    def test_trial_needs_button_multiplier_and_party(self):
        levels = [("trial_level", x, 782) for x in (1056, 1294, 1532)]
        parts = [("close", 1846, 23), ("trial_button", 1190, 955), ("trial_bonus", 550, 432), *levels]
        frame = _frame(*parts)
        self.assertEqual(festival.exam_page(frame), "exam_start")
        self.assertEqual(festival.exam_page(cv2.resize(frame, (1280, 720))), "exam_start")
        for missing in parts:
            with self.subTest(missing=missing):
                self.assertIsNone(festival.exam_page(_frame(*(part for part in parts if part != missing))))

    def test_arena_needs_event_hud_and_beam_or_timer(self):
        hud = [("arena_exit", 25, 25), ("arena_bonus", 169, 271), *TRIAL_TAGS]
        beam = ("arena_beam", 1115, 310)
        timer = ("arena_timer", 853, 151)
        self.assertIsNone(festival.exam_arena(_frame(*hud)))
        for cue, stage in ((beam, "approach"), (timer, "fighting")):
            frame = _frame(*hud, cue)
            for width in (1280, 1920, 2560, 3840):
                with self.subTest(stage=stage, width=width):
                    scaled = cv2.resize(frame, (width, width * 9 // 16))
                    self.assertEqual(festival.exam_arena(scaled), stage)
            for missing in hud:
                with self.subTest(stage=stage, missing=missing):
                    self.assertIsNone(festival.exam_arena(_frame(cue, *(part for part in hud if part != missing))))

    def test_trial_party_distinguishes_low_empty_and_obscured_hp(self):
        bars = [("hp_low", 1682, 260), ("hp_empty", 1682, 345), ("hp_full", 1682, 430)]
        frame = _frame(*TRIAL_TAGS, *bars)
        for width in (1280, 1920, 2560, 3840):
            with self.subTest(width=width):
                scaled = cv2.resize(frame, (width, width * 9 // 16))
                self.assertEqual(festival.trial_party(scaled), (True, False, True))
                self.assertIsNone(festival.exam_arena(scaled))
        self.assertIsNone(festival.trial_party(_frame(*TRIAL_TAGS[:2], *bars)))
        self.assertIsNone(festival.trial_party(_frame(*TRIAL_TAGS, bars[0], bars[2])))
        sky = frame.copy()
        sky[:, 1820:1890] = (240, 175, 140)
        self.assertIsNone(festival.trial_party(sky))
        frame[348:353, 1730:1736] = 255  # 空槽中间的白色特效不代表存活。
        self.assertIsNone(festival.trial_party(frame))

    def test_trial_result_waits_for_exit_and_final_totals_even_after_skip(self):
        regular = ("score_buttons", 1142, 919), ("score_totals", 1498, 571)
        skipped = ("skip_exit", 1449, 918), ("skip_totals", 1498, 571)
        self.assertEqual(festival.EXAM_EXIT, (1581, 945))
        for buttons, totals in (regular, skipped):
            frame = _frame(buttons, totals)
            for width in (1280, 1920, 2560, 3840):
                with self.subTest(buttons=buttons, width=width):
                    scaled = cv2.resize(frame, (width, width * 9 // 16))
                    self.assertEqual(festival.exam_page(scaled), "exam_result")
                    self.assertFalse(festival.trial_result(scaled))
                    self.assertIsNone(festival.exam_arena(scaled))
            self.assertIsNone(festival.exam_page(_frame(buttons)))
            self.assertIsNone(festival.exam_page(_frame(totals)))
            frame[756:774, 1500:1565] = 0
            self.assertIsNone(festival.exam_page(frame))

    def test_independent_trial_result_needs_both_buttons_and_two_score_rows(self):
        parts = (("trial_exit", 1467, 831), ("trial_retry", 1156, 831), ("trial_score_labels", 1234, 602))
        result = _frame(*parts)
        self.assertEqual(festival.TRIAL_EXIT, (1585, 850))
        for width in (1280, 1600, 1920, 2560, 3840):
            with self.subTest(width=width):
                scaled = cv2.resize(result, (width, width * 9 // 16))
                self.assertTrue(festival.trial_result(scaled))
                self.assertIsNone(festival.exam_page(scaled))
                self.assertFalse(festival.trial_detail(scaled))
                self.assertIsNone(festival.exam_arena(scaled))
        for missing in parts:
            with self.subTest(missing=missing):
                self.assertFalse(festival.trial_result(_frame(*(part for part in parts if part != missing))))
        for top in (604, 661):
            partial = result.copy()
            partial[top : top + 24] = 0
            self.assertFalse(festival.trial_result(partial))
        result[839:861, 1563:1607] = (55, 52, 50)
        self.assertFalse(festival.trial_result(result))
