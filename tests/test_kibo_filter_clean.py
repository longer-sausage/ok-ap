"""奇波管理「筛选清理」模式与工作模式合并的回归测试。

筛选清理已合并进 KiboHutLockTask，由「工作模式」下拉切换，与属性模式互斥。
"""

import json
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from src.config import config as app_config
from src.tasks.onetime.kibo_hut_lock_task import (
    _ALL_HUTS_RETRY,
    BOTH_TYPES,
    FILTER_CONFIRM_KEY,
    FILTER_NAME_KEY,
    FILTER_TYPE_KEY,
    FILTER_TYPES,
    FILTER_UNLOCK_KEY,
    MODE_ATTR,
    MODE_CLEAN,
    MODE_EVOLVE,
    WORK_MODE_KEY,
    WORK_MODES,
    KiboHutLockTask,
    bottom_row_centers,
    detect_badge_centers,
    filter_type_selected_from_pixels,
    flash_from_pixels,
    flash_state_from_pixels,
    grid_changed,
    grid_settled,
    selected_card_from_pixels,
    slot_has_kibo,
    slot_has_number_badge,
)


def _synthetic_badge_frame(centers, width=800, height=450):
    """构造含若干数字牌的合成帧（浅色草地 + 深色横条 + 白色数字）。"""
    img = np.full((height, width, 3), (170, 200, 190), dtype=np.uint8)  # BGR 浅草地
    for cx, cy in centers:
        x1, x2 = int(cx - 18), int(cx + 18)
        y1, y2 = int(cy - 6), int(cy + 6)
        img[y1:y2, x1:x2] = (35, 35, 35)  # 低饱和深色条
        # 画几个离散的小白块模拟数字（闭运算可填补的小空洞，与实机一致）。
        for d in range(4):
            dx = x1 + 4 + d * 7
            img[y1 + 3 : y2 - 3, dx : dx + 3] = (240, 240, 240)
    return img


def _gold_icon() -> np.ndarray:
    """模拟金色闪光星图标（BGR），首位有金色像素。"""
    img = np.zeros((55, 40, 3), dtype=np.uint8)
    img[:, :] = (120, 130, 130)
    img[8:48, 6:36] = (40, 190, 220)  # BGR 金色：H≈22 S 高 V 高
    return img


def _purple_icon() -> np.ndarray:
    """模拟无闪光星（淡紫异色兔头/蓝紫星彩），无金色像素。"""
    img = np.zeros((55, 40, 3), dtype=np.uint8)
    img[:, :] = (120, 130, 130)
    img[8:48, 6:36] = (200, 150, 90)  # 蓝紫，不在金色 H 区间
    return img


def _task() -> KiboHutLockTask:
    task = KiboHutLockTask(mock.MagicMock(), mock.MagicMock())
    # 默认让所有点击都命中选中态；需要测试偏移重试的用例自行覆盖。
    task._card_selected = mock.Mock(return_value=True)
    # 保护名单分支会先读当前锁态以区分「已锁」与「点击被拒」。
    task._is_locked = mock.Mock(return_value=False)
    return task


class TestFlashDetection(unittest.TestCase):
    def test_gold_first_icon_is_flash(self):
        self.assertTrue(flash_from_pixels(_gold_icon()))

    def test_purple_first_icon_is_not_flash(self):
        self.assertFalse(flash_from_pixels(_purple_icon()))

    def test_plain_background_is_not_flash(self):
        img = np.full((55, 40, 3), (120, 130, 130), dtype=np.uint8)
        self.assertFalse(flash_from_pixels(img))

    def test_none_and_wrong_shape_are_safe(self):
        self.assertFalse(flash_from_pixels(None))
        self.assertFalse(flash_from_pixels(np.zeros((10, 10), dtype=np.uint8)))

    def test_gold_threshold_is_robust(self):
        img = np.full((55, 40, 3), (120, 130, 130), dtype=np.uint8)
        img[0:4, 0:4] = (40, 190, 220)
        self.assertFalse(flash_from_pixels(img))


class TestGridDiff(unittest.TestCase):
    def test_identical_frames_mean_no_change(self):
        a = np.full((100, 100, 3), 60, dtype=np.uint8)
        self.assertFalse(grid_changed(a, a.copy()))

    def test_scrolled_content_detects_change(self):
        a = np.zeros((200, 200, 3), dtype=np.uint8)
        b = np.zeros((200, 200, 3), dtype=np.uint8)
        a[20:180, 20:180] = 180
        b[20:180, 20:180] = 20
        self.assertTrue(grid_changed(a, b))

    def test_small_animation_does_not_count_as_scroll(self):
        a = np.full((200, 200, 3), 60, dtype=np.uint8)
        b = a.copy()
        b[100:102, 100:102] = 70
        self.assertFalse(grid_changed(a, b))

    def test_none_frames_are_treated_as_changed(self):
        self.assertTrue(grid_changed(None, None))
        self.assertTrue(grid_changed(np.zeros((10, 10, 3), dtype=np.uint8), None))


class TestSlotOccupied(unittest.TestCase):
    """点击前识别格子是否有奇波，避免固定坐标点空气。"""

    def _slot(self, dark_ratio: float) -> np.ndarray:
        """构造深色像素占比约 dark_ratio 的格子帧。"""
        img = np.full((40, 40, 3), 200, dtype=np.uint8)  # 浅色背景 V=200
        n = int(40 * 40 * dark_ratio)
        # 前 n 个像素三通道都设为 30 -> V≈30（深色描边）
        flat = img.reshape(-1, 3)
        flat[:n] = 30
        return img

    def test_empty_slot_is_not_occupied(self):
        # 实机空格严格 0% 深色像素。
        self.assertFalse(slot_has_kibo(self._slot(0.0)))

    def test_occupied_slot_detected(self):
        # 实机有奇波最低 1.5%、多数 8-25%。
        self.assertTrue(slot_has_kibo(self._slot(0.08)))
        self.assertTrue(slot_has_kibo(self._slot(0.015)))

    def test_threshold_separates_empty_and_occupied(self):
        self.assertFalse(slot_has_kibo(self._slot(0.005)))
        self.assertTrue(slot_has_kibo(self._slot(0.02)))

    def test_none_and_wrong_shape_are_safe(self):
        self.assertFalse(slot_has_kibo(None))
        self.assertFalse(slot_has_kibo(np.zeros((10, 10), dtype=np.uint8)))

    def test_bright_grass_is_not_occupied(self):
        # 草地高饱和但明亮（V 高），深色占比为 0，不应误判为占用。
        grass = np.full((40, 40, 3), (40, 200, 180), dtype=np.uint8)
        self.assertFalse(slot_has_kibo(grass))


class TestNumberBadge(unittest.TestCase):
    """数字牌判占用：深色圆角条 + 白色数字，空格/草地都没有。"""

    @staticmethod
    def _badge(with_number: bool = True) -> np.ndarray:
        # 浅色背景（草地 高饱和绿）
        img = np.full((40, 60, 3), (40, 200, 180), dtype=np.uint8)
        # 深色圆角条（V<110）
        img[12:30, 5:55] = (30, 30, 30)
        if with_number:
            # 白色数字：V>190 且低饱和
            img[16:26, 10:50] = (240, 240, 240)
        return img

    def test_badge_with_number_is_occupied(self):
        self.assertTrue(slot_has_number_badge(self._badge(True)))

    def test_dark_badge_is_occupied(self):
        # 深色数字牌本身即占用信号（实机数字牌深色占比 15-23%）。
        self.assertTrue(slot_has_number_badge(self._badge(False)))

    def test_plain_grass_is_not_occupied(self):
        grass = np.full((40, 60, 3), (40, 200, 180), dtype=np.uint8)
        self.assertFalse(slot_has_number_badge(grass))

    def test_white_only_without_dark_bar_is_not_occupied(self):
        img = np.full((40, 60, 3), (40, 200, 180), dtype=np.uint8)
        img[16:26, 10:50] = (240, 240, 240)
        self.assertFalse(slot_has_number_badge(img))

    def test_none_and_wrong_shape_are_safe(self):
        self.assertFalse(slot_has_number_badge(None))
        self.assertFalse(slot_has_number_badge(np.zeros((10, 10), dtype=np.uint8)))


class TestSelectedCardPixels(unittest.TestCase):
    """选中卡片高亮检测：用卡片状态确认点击，不依赖详情名字变化。"""

    def test_selected_highlight_is_detected(self):
        # 实机选中背景是淡青高亮（BGR 约 240,240,190），中央有少量深色立绘。
        img = np.full((40, 60, 3), (240, 240, 190), dtype=np.uint8)
        img[12:28, 24:36] = (40, 40, 40)
        self.assertTrue(selected_card_from_pixels(img))

    def test_unselected_grass_is_not_detected(self):
        # 草地虽偏青但饱和度高、亮度不足，不满足「淡青高亮」双条件。
        grass = np.full((40, 60, 3), (40, 200, 180), dtype=np.uint8)
        self.assertFalse(selected_card_from_pixels(grass))

    def test_blue_creature_on_grass_is_not_detected(self):
        img = np.full((40, 60, 3), (40, 200, 180), dtype=np.uint8)
        img[8:32, 20:40] = (230, 150, 40)  # 高饱和蓝立绘，cyan 单条件会命中
        self.assertFalse(selected_card_from_pixels(img))

    def test_none_and_wrong_shape_are_safe(self):
        self.assertFalse(selected_card_from_pixels(None))
        self.assertFalse(selected_card_from_pixels(np.zeros((10, 10), dtype=np.uint8)))

    def test_empty_crop_is_safe(self):
        """空裁剪图必须在 OpenCV 之前被拒绝（审查回归）。"""
        self.assertFalse(selected_card_from_pixels(np.zeros((0, 0, 3), dtype=np.uint8)))


class TestCardSelectedClip(unittest.TestCase):
    """审查回归：顶部数字牌 y=40-49 时高亮 ROI 必须钳制到画面内。"""

    def test_negative_crop_returns_false_without_exception(self):
        task = _task()
        task._card_selected = KiboHutLockTask._card_selected.__get__(task)
        task.box_of_screen = mock.Mock(
            side_effect=lambda x1, y1, x2, y2: mock.Mock(crop_frame=lambda _frame: np.zeros((0, 0, 3), dtype=np.uint8))
        )
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        # badge_y=46 -> 顶部 y1=-4；钳制后必须走空图守卫，而不是抛 OpenCV 断言。
        self.assertFalse(task._card_selected(frame, 67, 26, badge_y=46))
        coords = task.box_of_screen.call_args.args
        self.assertGreaterEqual(coords[1], 0.0)

    def test_normal_badge_y_keeps_full_roi(self):
        task = _task()
        task._card_selected = KiboHutLockTask._card_selected.__get__(task)
        task.box_of_screen = mock.Mock(
            side_effect=lambda x1, y1, x2, y2: mock.Mock(crop_frame=lambda _frame: np.zeros((0, 0, 3), dtype=np.uint8))
        )
        task._card_selected(np.zeros((1080, 1920, 3), dtype=np.uint8), 67, 70, badge_y=90)
        coords = task.box_of_screen.call_args.args
        self.assertAlmostEqual(coords[1], (90 - 50) / 450)


class TestFlashState(unittest.TestCase):
    """审查回归：图标读不到必须返回 None，不能当「确认不闪光」。"""

    def test_uncertain_states(self):
        self.assertIsNone(flash_state_from_pixels(None))
        self.assertIsNone(flash_state_from_pixels(np.zeros((0, 0, 3), dtype=np.uint8)))
        self.assertIsNone(flash_state_from_pixels(np.full((55, 40, 3), (120, 130, 130), dtype=np.uint8)))

    def test_known_states(self):
        self.assertIs(flash_state_from_pixels(_gold_icon()), True)
        self.assertIs(flash_state_from_pixels(_purple_icon()), False)


class TestBottomRowCenters(unittest.TestCase):
    """只扫最下面 N 行：防漏扫的核心（新露出的行必在扫描范围内）。"""

    @staticmethod
    def _centers(rows):
        """每个行 y 放 6 个数字牌（六列）。"""
        return [(x, y) for y in rows for x in (67, 137, 208, 278, 348, 419)]

    def test_keeps_only_bottom_two_rows(self):
        """6 行时只保留最下面两行。"""
        centers = self._centers([90, 158, 226, 294, 362, 430])
        out = bottom_row_centers(centers, 2)
        self.assertEqual(len(out), 12)
        self.assertEqual({round(y) for _, y in out}, {362, 430})

    def test_scroll_half_row_new_row_is_included(self):
        """半排露出：上一屏行上移后仍取最下两行，新露出的行必被覆盖。"""
        prev = self._centers([90, 158, 226, 294, 362])
        cur = self._centers([40, 108, 176, 244, 312, 380])  # 380 为新露出
        out_prev = bottom_row_centers(prev, 2)
        out_cur = bottom_row_centers(cur, 2)
        self.assertEqual({round(y) for _, y in out_prev}, {294, 362})
        self.assertEqual({round(y) for _, y in out_cur}, {312, 380})
        # 新露出的 380 行进入当前扫描范围，不会被漏掉。
        self.assertIn(380, {round(y) for _, y in out_cur})

    def test_phase_jitter_does_not_split_row(self):
        """相位抖动（同 y 相邻 1-2px）不应把一行拆成两组而漏扫。"""
        centers = [(67.0, 90.0), (137.0, 91.0), (208.0, 90.0), (67.0, 158.0), (137.0, 159.0)]
        out = bottom_row_centers(centers, 1)
        self.assertEqual(len(out), 2)  # 只取 y~158 那一行

    def test_none_scans_all(self):
        """scan_rows=None 时全扫（首屏行为）。"""
        centers = self._centers([90, 158, 226])
        self.assertEqual(bottom_row_centers(centers, None), centers)

    def test_empty_is_safe(self):
        self.assertEqual(bottom_row_centers([], 2), [])


class TestGridSettled(unittest.TestCase):
    def test_identical_frames_are_settled(self):
        a = np.full((100, 100, 3), 60, dtype=np.uint8)
        self.assertTrue(grid_settled(a, a.copy()))

    def test_scrolling_frames_are_not_settled(self):
        a = np.zeros((200, 200, 3), dtype=np.uint8)
        b = np.zeros((200, 200, 3), dtype=np.uint8)
        a[20:180, 20:180] = 180
        b[20:180, 20:180] = 20
        self.assertFalse(grid_settled(a, b))

    def test_none_frames_are_not_settled(self):
        self.assertFalse(grid_settled(None, None))
        self.assertFalse(grid_settled(np.zeros((10, 10, 3), dtype=np.uint8), None))


class TestCleanGridRows(unittest.TestCase):
    """筛选清理须覆盖实机的 6 行网格，不能漏掉最后一行。"""

    def test_clean_rows_cover_all_six(self):
        from src.tasks.onetime.kibo_hut_lock_task import _CLEAN_GRID_ROWS

        self.assertEqual(len(_CLEAN_GRID_ROWS), 6)


class TestBadgeDetection(unittest.TestCase):
    """从实时帧动态检测数字牌：不受固定行、滚动平移、矮奇波影响。"""

    def test_detects_all_badges(self):
        centers = [(67, 90), (137, 90), (208, 90), (67, 158), (137, 158)]
        frame = _synthetic_badge_frame(centers)
        detected = detect_badge_centers(frame)
        self.assertEqual(len(detected), len(centers))
        for cx, cy in centers:
            self.assertTrue(
                any(abs(x - cx) < 4 and abs(y - cy) < 4 for x, y in detected),
                f"未检测到数字牌 ({cx},{cy})，实际={detected}",
            )

    def test_scroll_shift_moves_detected_positions(self):
        """网格整体平移任意距离后，检测结果同步移动（固定坐标会点错）。"""
        centers = [(67, 90), (137, 90), (208, 158), (278, 158)]
        frame = _synthetic_badge_frame(centers)
        shift = 31  # 非整行距离的平移
        scrolled = np.roll(frame, -shift, axis=0)
        detected = detect_badge_centers(scrolled)
        self.assertEqual(len(detected), len(centers))
        for cx, cy in centers:
            self.assertTrue(
                any(abs(x - cx) < 4 and abs(y - (cy - shift)) < 5 for x, y in detected),
                f"平移后未检测到 ({cx},{cy - shift})，实际={detected}",
            )

    def test_no_badges_returns_empty(self):
        frame = _synthetic_badge_frame([])
        self.assertEqual(detect_badge_centers(frame), [])

    def test_short_kibo_badge_is_detected(self):
        """矮奇波立绘很小，但数字牌存在就能检测到（可点击）。"""
        # 只放一个位于底行附近、间距合法的数字牌。
        frame = _synthetic_badge_frame([(67, 294)])
        detected = detect_badge_centers(frame)
        self.assertTrue(any(abs(x - 67) < 4 and abs(y - 294) < 4 for x, y in detected))

    def test_none_and_wrong_shape_are_safe(self):
        self.assertEqual(detect_badge_centers(None), [])
        self.assertEqual(detect_badge_centers(np.zeros((10, 10), dtype=np.uint8)), [])

    def test_uniform_gray_frame_has_no_badges(self):
        """审查回归(P1)：纯灰加载画面不得被当成 36 张数字牌触发 288 次空点。

        复现：1920x1080 全填灰度 72（深灰、满足旧"暗像素占比"判据），加载检测
        返回 False。真实数字牌是"暗底 + 白数字"有局部对比，纯色屏极差为 0。
        """
        frame = np.full((1080, 1920, 3), 72, dtype=np.uint8)
        self.assertEqual(detect_badge_centers(frame), [])

    def test_uniform_gray_screen_causes_no_clicks(self):
        """审查回归(P1)：纯灰屏进清理扫描时一个点击都不发。"""
        task = _task()
        frame = np.full((1080, 1920, 3), 72, dtype=np.uint8)
        task.next_frame = mock.Mock(return_value=frame)
        task.is_loading_screen = mock.Mock(return_value=False)
        task.click_relative = mock.Mock(return_value=True)
        task.log_info = mock.Mock()
        with mock.patch.object(task, "_click_slot_until_selected") as click_slot:
            task._scan_clean_screen(0.35)
        click_slot.assert_not_called()
        task.click_relative.assert_not_called()


class TestScanCleanScreen(unittest.TestCase):
    """_scan_clean_screen 用动态数字牌检测 + 详情名字校验点击生效。"""

    def _task(self):
        task = _task_helper()
        task.is_loading_screen = mock.Mock(return_value=False)
        task.sleep = mock.Mock()
        task.log_info = mock.Mock()
        task._is_flash = mock.Mock(return_value=False)
        task._set_locked = mock.Mock(return_value=False)
        task.click_relative = mock.Mock(return_value=True)
        task.next_frame = mock.Mock()
        return task

    def test_empty_screen_is_not_clicked(self):
        """没有数字牌时不应点击任何坐标（不点空气）。"""
        task = self._task()
        task.next_frame.return_value = _synthetic_badge_frame([])
        task._read_detail_name = mock.Mock(return_value="上一只")
        task._scan_clean_screen(0.35)
        self.assertEqual(task.click_relative.call_count, 0)

    def test_only_detected_badge_is_clicked(self):
        """只点击检测到的数字牌对应的奇波。"""
        task = self._task()
        task.next_frame.return_value = _synthetic_badge_frame([(67, 90)])
        task._read_detail_name = mock.Mock(side_effect=["上一只", "异色菇噜噜", "异色菇噜噜"])
        task._set_locked = mock.Mock(return_value=True)
        changed = task._scan_clean_screen(0.35)
        self.assertEqual(changed, 1)
        self.assertEqual(task.click_relative.call_count, 1)

    def test_first_slot_selected_once(self):
        """首格：卡片选中态即使详情名字不变也只点一次，不反复偏移。"""
        task = self._task()
        task.next_frame.return_value = _synthetic_badge_frame([(67, 90)])
        task._read_detail_name = mock.Mock(return_value="当前这只")  # 始终不变
        task._set_locked = mock.Mock(return_value=True)
        changed = task._scan_clean_screen(0.35)
        # 选择判定完全来自卡片高亮，名字不变不再触发 8 次偏移重试。
        self.assertEqual(task.click_relative.call_count, 1)
        task._set_locked.assert_called_once()
        self.assertEqual(changed, 1)

    def test_same_name_different_kibo_both_processed(self):
        """审查回归：两个不同个体同名也必须都处理，不能按名字 seen 跳过。"""
        task = self._task()
        task.next_frame.return_value = _synthetic_badge_frame([(67, 90), (137, 90)])
        # 两只都叫「异色菇噜噜」，名字恒定；选择来自卡片高亮，不再是名字变化。
        task._read_detail_name = mock.Mock(return_value="异色菇噜噜")
        task._set_locked = mock.Mock(return_value=True)
        changed = task._scan_clean_screen(0.35)
        self.assertEqual(changed, 2)
        self.assertEqual(task._set_locked.call_count, 2)
        self.assertEqual(task.click_relative.call_count, 2)

    def test_unselected_card_retries_offsets(self):
        """点空气（卡片未出现选中高亮）时，在卡片附近上下偏移重试多个候选点。"""
        task = self._task()
        task.next_frame.return_value = _synthetic_badge_frame([(67, 90)])
        task._card_selected = mock.Mock(return_value=False)
        task._scan_clean_screen(0.35)
        self.assertEqual(task.click_relative.call_count, 8)

    def test_scans_only_bottom_rows(self):
        """传 scan_rows=2 时只点最下两行，避免每屏从头重扫（但仍防漏）。"""
        task = self._task()
        centers = [(67, 90), (137, 90), (67, 158), (137, 158), (67, 226), (137, 226), (67, 294), (137, 294)]
        frame = _synthetic_badge_frame(centers, height=480)
        task.next_frame.return_value = frame
        names = iter(["上一只"] + [f"奇波{i}" for i in range(20)])
        task._read_detail_name = mock.Mock(side_effect=lambda _f: next(names))
        stats = {}
        task._scan_clean_screen(0.35, 2, stats)
        detected = detect_badge_centers(frame)
        bottom = bottom_row_centers(detected, 2)
        # 只点最下两行的格子，明显少于全部检测到的格子。
        self.assertLess(task.click_relative.call_count, len(detected))
        self.assertGreaterEqual(task.click_relative.call_count, len(bottom))
        self.assertEqual(stats["detected"], len(detected))

    def test_no_rows_arg_scans_all(self):
        """未传 scan_rows 时全扫（首屏行为）：所有检测到的行都点。"""
        task = self._task()
        centers = [(67, 90), (137, 90), (208, 90)]
        task.next_frame.return_value = _synthetic_badge_frame(centers)
        counter = {"n": 0}

        def name_reader(_frame):
            counter["n"] += 1
            return f"奇波{counter['n']}"

        task._read_detail_name = mock.Mock(side_effect=name_reader)
        task._scan_clean_screen(0.35)
        detected = detect_badge_centers(task.next_frame.return_value)
        self.assertGreaterEqual(task.click_relative.call_count, len(detected))

    def test_stats_report_clicked_names(self):
        """stats 回填 detected/clicked，供主循环判断本屏是否找到奇波。"""
        task = self._task()
        task.next_frame.return_value = _synthetic_badge_frame([(67, 90)])
        task._read_detail_name = mock.Mock(side_effect=["上一只", "异色菇噜噜", "异色菇噜噜"])
        stats = {}
        task._scan_clean_screen(0.35, None, stats)
        self.assertEqual(stats["detected"], 1)
        self.assertEqual(stats["clicked"], 1)

    def test_protected_name_forces_lock(self):
        """名字保护名单命中时强制上锁（即使单独星彩本应解锁、即使原本解锁）。"""
        task = self._task()
        task.next_frame.return_value = _synthetic_badge_frame([(67, 90)])
        task._read_detail_name = mock.Mock(return_value="星彩浮蝶")
        task._is_flash = mock.Mock(return_value=False)  # 单独星彩，本应解锁
        task._set_locked = mock.Mock(return_value=True)
        changed = task._scan_clean_screen(0.35, None, None, protected_names=["浮蝶"])
        self.assertEqual(changed, 1)
        # 命中保护名单 -> 强制上锁(target=True)，而不是解锁(False)或跳过。
        task._set_locked.assert_called_once_with(mock.ANY, True)

    def test_protected_name_lock_noop_when_already_locked(self):
        """命中保护名单但已锁定时，_set_locked 返回 False，不计入 changed。"""
        task = self._task()
        task.next_frame.return_value = _synthetic_badge_frame([(67, 90)])
        task._read_detail_name = mock.Mock(return_value="异色小浮蝶")
        task._set_locked = mock.Mock(return_value=False)  # 已锁定，无需改动
        changed = task._scan_clean_screen(0.35, None, None, protected_names=["小浮蝶"])
        self.assertEqual(changed, 0)
        task._set_locked.assert_called_once_with(mock.ANY, True)

    def test_name_read_failure_skips_unlock_when_protected_list_set(self):
        """审查回归：配置保护名单后名字读不到，不得当成未命中而对单独异色解锁。"""
        task = self._task()
        task.next_frame.return_value = _synthetic_badge_frame([(67, 90)])
        # 详情名字始终读不到（OCR 失败）。
        task._read_detail_name = mock.Mock(return_value="")
        task._is_flash = mock.Mock(return_value=False)
        task._set_locked = mock.Mock(return_value=True)
        changed = task._scan_clean_screen(0.35, None, None, protected_names=["浮蝶"])
        self.assertEqual(changed, 0)
        task._set_locked.assert_not_called()

    def test_name_read_failure_still_locks_flash(self):
        """审查回归(P2)：名字读空不得阻断独立的闪光上锁规则。

        配置保护名单后名字 OCR 连续返回空，但闪光图标明确为闪光、当前未锁。
        闪光必须保留锁定，与名字是否可读无关；只有解锁路径才因名字读失败跳过。
        """
        task = self._task()
        task.next_frame.return_value = _synthetic_badge_frame([(67, 90)])
        task._read_detail_name = mock.Mock(return_value="")
        task._is_flash = mock.Mock(return_value=True)
        task._set_locked = mock.Mock(return_value=True)
        changed = task._scan_clean_screen(0.35, None, None, protected_names=["浮蝶"])
        self.assertEqual(changed, 1)
        # 闪光走 target=True 上锁，独立于名字可读与否。
        task._set_locked.assert_called_once()
        self.assertIs(task._set_locked.call_args.args[1], True)

    def test_unreadable_flash_icon_skips_unlock(self):
        """审查回归：闪光图标识别不确定不得当成「确认不闪光」而解锁。"""
        task = self._task()
        task.next_frame.return_value = _synthetic_badge_frame([(67, 90)])
        task._read_detail_name = mock.Mock(return_value="星彩浮蝶")
        task._is_flash = mock.Mock(return_value=None)
        task._set_locked = mock.Mock(return_value=True)
        changed = task._scan_clean_screen(0.35)
        self.assertEqual(changed, 0)
        task._set_locked.assert_not_called()

    def test_protected_name_reports_unconfirmed_lock(self):
        """审查回归：点击被拒不能声称「已上锁」，必须标记为无法确认。"""
        task = self._task()
        task.next_frame.return_value = _synthetic_badge_frame([(67, 90)])
        task._read_detail_name = mock.Mock(return_value="星彩浮蝶")
        task._is_locked = mock.Mock(return_value=False)
        task._set_locked = mock.Mock(return_value=False)
        task.log_info = mock.Mock()
        task.tr = lambda text: text
        task._scan_clean_screen(0.35, None, None, protected_names=["浮蝶"])
        self.assertTrue(any("无法确认已上锁" in str(c) for c in task.log_info.call_args_list))

    def test_nonprotected_name_still_unlocks(self):
        """不在保护名单的单独异色/星彩仍正常解锁。"""
        task = self._task()
        task.next_frame.return_value = _synthetic_badge_frame([(67, 90)])
        task._read_detail_name = mock.Mock(side_effect=["上一只", "星彩炎豹", "星彩炎豹"])
        task._is_flash = mock.Mock(return_value=False)
        task._set_locked = mock.Mock(return_value=True)
        changed = task._scan_clean_screen(0.35, None, None, protected_names=["浮蝶"])
        self.assertEqual(changed, 1)
        # 审查回归(P1)：解锁必须带写入帧守卫，避免详情延迟刷新后误解锁。
        self.assertEqual(task._set_locked.call_count, 1)
        args, kwargs = task._set_locked.call_args
        self.assertIs(args[1], False)
        self.assertTrue(callable(kwargs.get("guard")))

    def test_clean_guard_rejects_when_write_frame_is_flash(self):
        """审查回归(P1)：详情延迟——判定帧是单独异色甲，写入帧切成闪光乙，拒解锁。

        写入帧的闪光判定为 True，守卫必须拒绝；且带名字保护名单时名字也要在同一帧核对。
        """
        task = self._task()
        frame = _synthetic_badge_frame([(67, 90)])
        with (
            mock.patch.object(task, "next_frame", return_value=frame),
            mock.patch.object(task, "is_loading_screen", return_value=False),
            mock.patch.object(task, "_filter_active", return_value=True),
            mock.patch.object(task, "_card_selected", return_value=True),
            mock.patch.object(task, "_is_flash", return_value=True),  # 写入帧是闪光
            mock.patch.object(task, "log_info"),
        ):
            allowed = task._clean_unlock_guard(67, 70, 90, ["甲"], 0.35)
        self.assertFalse(allowed)

    def test_clean_guard_filter_readback_uses_same_frame_as_details(self):
        """审查回归(P1)：筛选回读换帧后不得用旧帧的选中/闪光/名字去解锁。

        保留真实的 _filter_active 与 _set_locked：筛选标签在第 1 帧缺失、第 2 帧
        才出现。旧实现 _filter_active() 内部换到第 2 帧读到筛选生效，后续判定却
        用守卫第 1 帧的详情（单独异色甲），第 2 帧详情已切成闪光乙——导致误解锁。
        修复后守卫把当前帧传给 _filter_active，筛选失效就换帧重算全部判据，
        两张帧的详情始终一致，闪光乙不会被解锁。
        """
        task = self._task()
        frame_a = _synthetic_badge_frame([(67, 90)])
        frame_b = _synthetic_badge_frame([(67, 90)])
        # 真实 _filter_active：第 1 帧无筛选文字，第 2 帧有。
        ocr_calls = {"n": 0}

        def fake_ocr(**kwargs):
            ocr_calls["n"] += 1
            return [mock.MagicMock()] if ocr_calls["n"] >= 2 else []

        def flash_by_frame(f):
            # 第 1 帧是单独异色(非闪光)，第 2 帧是闪光乙。
            return f is not frame_a

        frames = iter([frame_a, frame_b])
        with (
            mock.patch.object(task, "next_frame", side_effect=lambda: next(frames)),
            mock.patch.object(task, "is_loading_screen", return_value=False),
            mock.patch.object(task, "ocr", side_effect=fake_ocr),
            mock.patch.object(task, "_card_selected", return_value=True),
            mock.patch.object(task, "_is_flash", side_effect=flash_by_frame),
            mock.patch.object(task, "_box", return_value=mock.MagicMock()),
            mock.patch.object(task, "sleep"),
            mock.patch.object(task, "log_info"),
        ):
            allowed = task._clean_unlock_guard(67, 70, 90, [], 0.35)
        # 第 2 帧筛选生效但它是闪光乙，守卫必须拒绝；绝不能拿第 1 帧的"非闪光甲"放行。
        self.assertFalse(allowed)

    def test_clean_guard_rejects_when_no_valid_frame(self):
        """审查回归(P1)：写入时取不到有效新帧（空帧）时放弃，绝不沿用旧帧解锁。"""
        task = self._task()
        with (
            mock.patch.object(task, "next_frame", return_value=None),
            mock.patch.object(task, "sleep"),
            mock.patch.object(task, "log_info"),
        ):
            allowed = task._clean_unlock_guard(67, 70, 90, [], 0.35)
        self.assertFalse(allowed)

    def test_clean_guard_rejects_protected_name_on_write_frame(self):
        """审查回归(P1)：写入帧名字命中保护名单时拒绝解锁（同帧核对）。"""
        task = self._task()
        frame = _synthetic_badge_frame([(67, 90)])
        with (
            mock.patch.object(task, "next_frame", return_value=frame),
            mock.patch.object(task, "is_loading_screen", return_value=False),
            mock.patch.object(task, "_filter_active", return_value=True),
            mock.patch.object(task, "_card_selected", return_value=True),
            mock.patch.object(task, "_is_flash", return_value=False),
            mock.patch.object(task, "_read_detail_name", return_value="甲"),
            mock.patch.object(task, "log_info"),
        ):
            allowed = task._clean_unlock_guard(67, 70, 90, ["甲"], 0.35)
        self.assertFalse(allowed)


# 避免与下方 _task() 命名冲突
_task_helper = _task


class TestWorkModeConfig(unittest.TestCase):
    def setUp(self):
        # 构造时 tr 就返回原 key，config_description 里才会存中文文案本身。
        with mock.patch.object(KiboHutLockTask, "tr", lambda self, key: key):
            self.task = _task()

    def test_work_mode_is_first_config_key(self):
        keys = list(self.task.default_config.keys())
        self.assertEqual(keys[0], WORK_MODE_KEY)

    def test_work_mode_defaults_to_attr_and_has_three_modes(self):
        self.assertEqual(self.task.default_config[WORK_MODE_KEY], MODE_ATTR)
        self.assertEqual(self.task.config_type[WORK_MODE_KEY]["options"], list(WORK_MODES))
        self.assertEqual(WORK_MODES, (MODE_ATTR, MODE_CLEAN, MODE_EVOLVE))

    def test_work_mode_gates_two_config_groups(self):
        rule = self.task.config_type[WORK_MODE_KEY]["sub_configs"]
        self.assertIn("扫描页数", rule[MODE_ATTR])
        self.assertNotIn("扫描页数", rule[MODE_CLEAN], "筛选清理模式不需要扫描页数")
        self.assertIn(FILTER_TYPE_KEY, rule[MODE_CLEAN])
        self.assertNotIn(FILTER_TYPE_KEY, rule[MODE_ATTR])

    def test_clean_configs_are_isolated_from_attr_configs(self):
        # 筛选清理的解锁开关与风险确认使用独立 key，避免两种模式串台。
        self.assertIn(FILTER_UNLOCK_KEY, self.task.default_config)
        self.assertIn(FILTER_CONFIRM_KEY, self.task.default_config)
        self.assertEqual(
            self.task.config_type[FILTER_UNLOCK_KEY]["sub_configs"],
            {True: [FILTER_CONFIRM_KEY]},
        )
        self.assertNotIn(
            "清理类型", self.task.config_type.get(WORK_MODE_KEY, {}).get("sub_configs", {}).get(MODE_ATTR, [])
        )

    def test_name_protection_is_clean_only(self):
        """名字保护名单是筛选清理模式专用，不在属性模式显示。"""
        rule = self.task.config_type[WORK_MODE_KEY]["sub_configs"]
        self.assertIn(FILTER_NAME_KEY, rule[MODE_CLEAN])
        self.assertNotIn(FILTER_NAME_KEY, rule[MODE_ATTR])
        self.assertEqual(self.task.config_type[FILTER_NAME_KEY]["type"], "line_edit")
        self.assertEqual(self.task.default_config[FILTER_NAME_KEY], "")

    def test_clean_name_key_differs_from_attr_name_key(self):
        """名字保护 key 与属性模式的按名字上锁分开，避免串台。"""
        self.assertNotEqual(FILTER_NAME_KEY, "按名字上锁（逗号分隔）")

    def test_filter_type_dropdown(self):
        self.assertEqual(self.task.default_config[FILTER_TYPE_KEY], "异色")
        self.assertEqual(self.task.config_type[FILTER_TYPE_KEY]["options"], list(FILTER_TYPES))
        self.assertIn(BOTH_TYPES, FILTER_TYPES)

    def test_work_mode_description(self):
        # 工作模式只做中性说明，不再用警示文案；解锁开关仍保留"自动上锁闪光"。
        desc = self.task.config_description[WORK_MODE_KEY]
        self.assertEqual(desc, "可根据需求选择不同工作模式。")
        self.assertNotIn("谨慎", desc)
        self.assertIn("上锁闪光", self.task.config_description[FILTER_UNLOCK_KEY])

    def test_filter_confirm_description(self):
        # 审查回归(P2)：文案须明确解锁对象是「单独异色或星彩」，闪光是上锁对象，
        # 不能再说成"解锁星彩/闪光"（与上一条"自动上锁闪光"自相矛盾）。
        desc = self.task.config_description[FILTER_CONFIRM_KEY]
        self.assertIn("解锁单独异色或星彩奇波", desc)
        self.assertIn("为闪光和保护名单内的奇波上锁", desc)
        self.assertNotIn("解锁星彩/闪光", desc)

    def test_descriptions_are_short(self):
        i18n_path = Path(__file__).resolve().parents[1] / "i18n_src" / "kibo_hut.json"
        entries = json.loads(i18n_path.read_text(encoding="utf-8"))
        short_keys = [
            WORK_MODE_KEY,
            "可根据需求选择不同工作模式。",
            FILTER_TYPE_KEY,
            FILTER_UNLOCK_KEY,
            FILTER_CONFIRM_KEY,
        ]
        for key in short_keys:
            with self.subTest(key=key):
                self.assertIn(key, entries)
                self.assertLessEqual(len(key), 30, f"描述过长会竖排: {key}")

    def test_clean_task_deregistered(self):
        self.assertNotIn(
            ["src.tasks.onetime.kibo_filter_clean_task", "KiboFilterCleanTask"],
            app_config["onetime_tasks"],
        )
        self.assertIn(
            ["src.tasks.onetime.kibo_hut_lock_task", "KiboHutLockTask"],
            app_config["onetime_tasks"],
        )


class TestRunDispatch(unittest.TestCase):
    def test_run_dispatches_to_clean_mode(self):
        task = _task()
        task.config_str = mock.Mock(return_value=MODE_CLEAN)
        task._run_clean = mock.Mock()
        task._run_attr_lock = mock.Mock()
        task.run()
        task._run_clean.assert_called_once()
        task._run_attr_lock.assert_not_called()

    def test_run_dispatches_to_attr_mode(self):
        task = _task()
        task.config_str = mock.Mock(return_value=MODE_ATTR)
        task._run_clean = mock.Mock()
        task._run_attr_lock = mock.Mock()
        task.run()
        task._run_attr_lock.assert_called_once()
        task._run_clean.assert_not_called()


class TestCleanRunGuard(unittest.TestCase):
    def test_run_returns_without_double_confirm(self):
        task = _task()
        task.config_int = mock.Mock(return_value=0)
        task.log_info = mock.Mock()
        task._try_enter_hut = mock.Mock()
        task._run_clean()
        task._try_enter_hut.assert_not_called()

    def test_run_requires_both_clean_switches(self):
        task = _task()
        # 只开解锁、不开风险确认：不应进入小屋。
        task.config_int = mock.Mock(
            side_effect=lambda k, d=0: {
                FILTER_UNLOCK_KEY: 1,
                FILTER_CONFIRM_KEY: 0,
            }.get(k, d)
        )
        task.log_info = mock.Mock()
        task._try_enter_hut = mock.Mock()
        task._run_clean()
        task._try_enter_hut.assert_not_called()


class TestCleanRunTypesAndExit(unittest.TestCase):
    """组合类型展开 + 结束时按 ESC 返回普通界面。"""

    def _ready_task(self, filter_type):
        task = _task()
        task.config_int = mock.Mock(return_value=1)
        task.config_str = mock.Mock(
            side_effect=lambda k, d="": {
                FILTER_TYPE_KEY: filter_type,
            }.get(k, d)
        )
        task.config_float = mock.Mock(return_value=0.35)
        task.log_info = mock.Mock()
        task._try_enter_hut = mock.Mock(return_value=True)
        task._clean_type = mock.Mock(return_value=1)
        task.send_key = mock.Mock()
        task.sleep = mock.Mock()
        task.info_set = mock.Mock()
        return task

    def test_both_types_expands_to_two(self):
        """选「异色和星彩」时应分别清理异色、星彩，不把组合本身当类型。"""
        task = self._ready_task(BOTH_TYPES)
        task._run_clean()
        self.assertEqual(
            [c.args[0] for c in task._clean_type.call_args_list],
            ["异色", "星彩"],
        )

    def test_single_type_runs_once(self):
        task = self._ready_task("星彩")
        task._run_clean()
        self.assertEqual(
            [c.args[0] for c in task._clean_type.call_args_list],
            ["星彩"],
        )

    def test_esc_sent_after_cleanup(self):
        task = self._ready_task(BOTH_TYPES)
        task._run_clean()
        task.send_key.assert_called_once_with("esc", down_time=0.09)

    def test_esc_sent_even_on_exception(self):
        """中途异常时也要按 ESC 退出筛选，避免卡在筛选面板。"""
        task = self._ready_task(BOTH_TYPES)
        task._clean_type = mock.Mock(side_effect=RuntimeError("boom"))
        with self.assertRaises(RuntimeError):
            task._run_clean()
        task.send_key.assert_called_once_with("esc", down_time=0.09)


class TestFilterTypeSelected(unittest.TestCase):
    """审查回归：筛选类型核对改为面板内选中态，且不依赖状态区类型文字。"""

    @staticmethod
    def _box_at(x, y, w=40, h=20):
        b = mock.Mock()
        b.x, b.y, b.width, b.height = x, y, w, h
        return b

    @staticmethod
    def _frame_with_dark_box(dark_xy):
        """浅色帧，在指定 (x,y,w,h) 处画深色块（模拟选中的深色按钮）。"""
        frame = np.full((450, 800, 3), 235, dtype=np.uint8)
        for x, y, w, h in dark_xy:
            frame[y : y + h, x : x + w] = 30
        return frame

    def test_pixels_selected_vs_unselected(self):
        # 实机：选中按钮深色占比≈0.275，未选中≈0.000；阈值 0.10 可区分。
        dark = np.full((40, 80, 3), 30, dtype=np.uint8)
        white = np.full((40, 80, 3), 235, dtype=np.uint8)
        self.assertTrue(filter_type_selected_from_pixels(dark))
        self.assertFalse(filter_type_selected_from_pixels(white))
        self.assertFalse(filter_type_selected_from_pixels(None))
        self.assertFalse(filter_type_selected_from_pixels(np.zeros((10, 10), dtype=np.uint8)))

    def test_target_selected_others_unselected_passes(self):
        """目标按钮深色选中、其它类型白色 -> 核对通过。"""
        task = _task()
        frame = self._frame_with_dark_box([(60, 100, 40, 20)])  # 异色按钮深色
        task.next_frame = mock.Mock(return_value=frame)
        task.is_loading_screen = mock.Mock(return_value=False)
        task.sleep = mock.Mock()
        task._box = mock.Mock(return_value=mock.MagicMock())

        # 异色框位置命中深色块；星彩/闪光框落在白底。
        def fake_ocr(box=None, frame=None, match=None, **kw):
            name = getattr(match, "pattern", str(match))
            if "异色" in name:
                return [self._box_at(60, 100)]
            return [self._box_at(200, 100)]  # 其它类型：白底

        task.ocr = mock.Mock(side_effect=fake_ocr)
        self.assertTrue(task._filter_scope_ok("异色"))

    def test_target_not_selected_fails(self):
        """目标按钮仍是白底（未选中）-> 核对失败，不放行解锁。"""
        task = _task()
        frame = self._frame_with_dark_box([])  # 全白，无选中
        task.next_frame = mock.Mock(return_value=frame)
        task.is_loading_screen = mock.Mock(return_value=False)
        task.sleep = mock.Mock()
        task._box = mock.Mock(return_value=mock.MagicMock())
        task.ocr = mock.Mock(return_value=[self._box_at(60, 100)])
        self.assertFalse(task._filter_scope_ok("异色"))

    def test_other_type_selected_fails(self):
        """其它类型按钮也深色（旧条件残留）-> 核对失败，避免范围外误解锁。"""
        task = _task()
        # 异色深色（目标选中），星彩也深色（残留）。
        frame = self._frame_with_dark_box([(60, 100, 40, 20), (200, 100, 40, 20)])
        task.next_frame = mock.Mock(return_value=frame)
        task.is_loading_screen = mock.Mock(return_value=False)
        task.sleep = mock.Mock()
        task._box = mock.Mock(return_value=mock.MagicMock())

        def fake_ocr(box=None, frame=None, match=None, **kw):
            name = getattr(match, "pattern", str(match))
            if "异色" in name:
                return [self._box_at(60, 100)]
            if "星彩" in name or "早彩" in name:
                return [self._box_at(200, 100)]
            return []  # 闪光：找不到框

        task.ocr = mock.Mock(side_effect=fake_ocr)
        self.assertFalse(task._filter_scope_ok("异色"))

    def test_ocr_miss_of_other_type_does_not_pass(self):
        """审查回归(P1)：星彩高亮但 OCR 只返回异色框 -> 漏检不能当成未选中。

        合成帧里异色、星彩都是深色（同时高亮），但 OCR 对星彩返回空列表。
        旧实现 others_ok 保持 True 会放行；修复后缺证据必须拒绝。
        """
        task = _task()
        frame = self._frame_with_dark_box([(60, 100, 40, 20), (200, 100, 40, 20)])
        task.next_frame = mock.Mock(return_value=frame)
        task.is_loading_screen = mock.Mock(return_value=False)
        task.sleep = mock.Mock()
        task._box = mock.Mock(return_value=mock.MagicMock())

        def fake_ocr(box=None, frame=None, match=None, **kw):
            name = getattr(match, "pattern", str(match))
            if "异色" in name:
                return [self._box_at(60, 100)]  # 只有目标有框
            return []  # 星彩/闪光 OCR 漏检，但画面里星彩其实高亮

        task.ocr = mock.Mock(side_effect=fake_ocr)
        self.assertFalse(task._filter_scope_ok("异色"))

    def test_ocr_click_rejects_failed_click(self):
        """审查回归(P1)：click() 返回 False（输入被拒）时 _ocr_click 不得报成功。"""
        task = _task()
        task._box = mock.Mock(return_value=mock.MagicMock())
        task.ocr = mock.Mock(return_value=[self._box_at(60, 100)])
        task.click = mock.Mock(return_value=False)
        self.assertFalse(task._ocr_click("异色", np.zeros((450, 800, 3), dtype=np.uint8)))
        task.click = mock.Mock(return_value=True)
        self.assertTrue(task._ocr_click("异色", np.zeros((450, 800, 3), dtype=np.uint8)))

    def test_scope_check_runs_before_confirm(self):
        """类型核对必须在点「确认」前、面板仍打开时执行。"""
        task = _task()
        order = []
        task.log_info = mock.Mock()
        task._open_filter = mock.Mock(return_value=True)
        task._find_and_click = mock.Mock(side_effect=lambda key, *a, **k: order.append(key) or True)
        task._filter_scope_ok = mock.Mock(side_effect=lambda name: order.append("SCOPE") or True)
        task._filter_active = mock.Mock(return_value=True)
        task._close_filter = mock.Mock()
        task._wait_grid_settled = mock.Mock()
        task._grid_frame = mock.Mock(return_value=np.zeros((10, 10, 3), dtype=np.uint8))
        task.scroll_relative = mock.Mock()
        task._scan_clean_screen = mock.Mock(return_value=0)
        with mock.patch.object(
            __import__("src.tasks.onetime.kibo_hut_lock_task", fromlist=["grid_changed"]),
            "grid_changed",
            return_value=False,
        ):
            task._clean_type("异色", 0.35)
        self.assertIn("SCOPE", order)
        self.assertLess(order.index("SCOPE"), order.index("确认"))


class TestCleanTypeScanCoverage(unittest.TestCase):
    """_clean_type 主循环：首屏全扫 + 后续扫最下两排 + 半排卡住再滑复检。"""

    def _task(self):
        task = _task()
        task.log_info = mock.Mock()
        task._open_filter = mock.Mock(return_value=True)
        task._find_and_click = mock.Mock(return_value=True)
        task._filter_active = mock.Mock(return_value=True)
        task._filter_scope_ok = mock.Mock(return_value=True)
        task._close_filter = mock.Mock()
        task._wait_grid_settled = mock.Mock()
        task.scroll_relative = mock.Mock()
        task._scan_clean_screen = mock.Mock(return_value=0)
        return task

    def test_unconfirmed_filter_scope_skips_type(self):
        """审查回归：读不到所选类型证据时跳过，不放行解锁。"""
        task = self._task()
        task._filter_scope_ok = mock.Mock(return_value=False)
        task._clean_type("星彩", 0.35)
        task._filter_scope_ok.assert_called_once_with("星彩")
        task._scan_clean_screen.assert_not_called()

    def test_first_screen_full_then_bottom_two(self):
        """首屏 scan_rows=None（全扫），之后每屏 scan_rows=2（最下两排）。"""
        task = self._task()
        # 帧序列：before/after 变化 -> 继续；再 before/after 不变 -> 到底。
        frames = iter([f"f{i}" for i in range(40)])
        task._grid_frame = mock.Mock(side_effect=lambda: next(frames))
        # 第1轮有变化，第2轮起无变化：grid_changed 用 side_effect 控制。
        task._scan_clean_screen = mock.Mock(return_value=0)
        with mock.patch.object(
            __import__("src.tasks.onetime.kibo_hut_lock_task", fromlist=["grid_changed"]),
            "grid_changed",
            side_effect=[True, False, False],
        ):
            task._clean_type("异色", 0.35)
        scan_rows = [c.args[1] for c in task._scan_clean_screen.call_args_list]
        self.assertEqual(scan_rows[0], None)  # 首屏全扫
        self.assertTrue(all(r == 2 for r in scan_rows[1:]))  # 后续最下两排

    def test_half_row_stall_triggers_extra_scroll(self):
        """半排卡住（第一次 after 无变化、复检有变化）时应再滑一次继续识别。"""
        task = self._task()
        frames = iter([f"f{i}" for i in range(40)])
        task._grid_frame = mock.Mock(side_effect=lambda: next(frames))
        # grid_changed 调用序列：
        #   轮1 after vs before -> True（正常滚动）
        #   轮2 after vs before -> False（看似卡住）
        #   轮2 probe vs after  -> True（复检发现还能滑，继续）
        #   轮3 after vs before -> False
        #   轮3 probe vs after  -> False（到底）
        with mock.patch.object(
            __import__("src.tasks.onetime.kibo_hut_lock_task", fromlist=["grid_changed"]),
            "grid_changed",
            side_effect=[True, False, True, False, False],
        ):
            task._clean_type("异色", 0.35)
        # 每轮至少 1 次滚动；卡住那轮额外 1 次复检滚动。
        # 3 轮基础 3 次 + 2 次复检 = 5 次。
        self.assertEqual(task.scroll_relative.call_count, 5)


class TestOpenFilterScrollsUp(unittest.TestCase):
    def test_scrolls_up_when_all_huts_not_visible(self):
        """面板停在中屏看不到「所有小屋」时，应向上滑面板再找，而非直接失败。"""
        task = _task()
        task.click_relative = mock.Mock(return_value=True)
        task.click = mock.Mock()
        task.sleep = mock.Mock()
        task.log_info = mock.Mock()
        task.is_loading_screen = mock.Mock(return_value=False)
        task._box = mock.Mock(return_value=mock.MagicMock())
        # 审查回归：点完「所有小屋」会回读选中态，这里让回读直接通过，
        # 使本用例只验证「向上滑查找」逻辑（回读本身有独立测试类）。
        task._all_huts_selected = mock.Mock(return_value=True)
        # 前两帧 OCR 找不到，第三帧找到「所有小屋」，第四帧供回读。
        task.next_frame = mock.Mock(side_effect=[mock.MagicMock() for _ in range(4)])
        task.ocr = mock.Mock(side_effect=[[], [], [mock.MagicMock()], [mock.MagicMock()]])
        task.scroll_relative = mock.Mock()
        self.assertTrue(task._open_filter())
        self.assertTrue(task.scroll_relative.called)
        # 向上滑：scroll_dir 必须 > 0。
        for call in task.scroll_relative.call_args_list:
            self.assertGreater(call.args[2], 0)

    def test_no_scroll_when_all_huts_visible(self):
        task = _task()
        task.click_relative = mock.Mock(return_value=True)
        task.click = mock.Mock()
        task.sleep = mock.Mock()
        task.log_info = mock.Mock()
        task.is_loading_screen = mock.Mock(return_value=False)
        task._box = mock.Mock(return_value=mock.MagicMock())
        task._all_huts_selected = mock.Mock(return_value=True)
        task.next_frame = mock.Mock(return_value=mock.MagicMock())
        task.ocr = mock.Mock(return_value=[mock.MagicMock()])
        task.scroll_relative = mock.Mock()
        self.assertTrue(task._open_filter())
        task.scroll_relative.assert_not_called()


class TestAllHutsReadback(unittest.TestCase):
    """审查回归：点完「所有小屋」必须回读确认深色选中态，不能只信 click()。"""

    @staticmethod
    def _box_at(x, y, w=40, h=20):
        b = mock.Mock()
        b.x, b.y, b.width, b.height = x, y, w, h
        return b

    @staticmethod
    def _frame_with_dark_box(dark_xy):
        frame = np.full((450, 800, 3), 235, dtype=np.uint8)
        for x, y, w, h in dark_xy:
            frame[y : y + h, x : x + w] = 30
        return frame

    def _task_with_ocr(self, ocr_return):
        task = _task()
        task._box = mock.Mock(return_value=mock.MagicMock())
        task.ocr = mock.Mock(return_value=ocr_return)
        return task

    def test_dark_button_is_selected(self):
        """「所有小屋」深色底 -> 回读为选中。"""
        task = self._task_with_ocr([self._box_at(60, 100)])
        frame = self._frame_with_dark_box([(60, 100, 40, 20)])
        self.assertTrue(task._all_huts_selected(frame))

    def test_white_button_is_not_selected(self):
        """「所有小屋」白底（仍是当前小屋选中）-> 回读为非选中。"""
        task = self._task_with_ocr([self._box_at(60, 100)])
        frame = self._frame_with_dark_box([])
        self.assertFalse(task._all_huts_selected(frame))

    def test_ocr_miss_is_not_selected(self):
        """OCR 漏检「所有小屋」-> 无证据，回读为非选中，不能猜为已选中。"""
        task = self._task_with_ocr([])
        frame = self._frame_with_dark_box([(60, 100, 40, 20)])
        self.assertFalse(task._all_huts_selected(frame))

    def test_open_filter_aborts_when_readback_never_selected(self):
        """回读始终非选中 -> 放弃清理，不继续进入扫描解锁。"""
        task = _task()
        task.click_relative = mock.Mock(return_value=True)
        task.click = mock.Mock()
        task.sleep = mock.Mock()
        task.log_info = mock.Mock()
        task.is_loading_screen = mock.Mock(return_value=False)
        task._box = mock.Mock(return_value=mock.MagicMock())
        task.next_frame = mock.Mock(return_value=mock.MagicMock())
        # 点击阶段 OCR 命中「所有小屋」，回读阶段也命中但一律判非选中。
        task.ocr = mock.Mock(return_value=[mock.MagicMock()])
        task._find_and_click = mock.Mock(return_value=True)
        task._all_huts_selected = mock.Mock(return_value=False)
        self.assertFalse(task._open_filter())
        self.assertEqual(task._all_huts_selected.call_count, _ALL_HUTS_RETRY)
        # 首次点击 + 每次回读失败后再点再读，共 _ALL_HUTS_RETRY 次。
        self.assertEqual(task._find_and_click.call_count, _ALL_HUTS_RETRY)

    def test_open_filter_retries_click_then_succeeds(self):
        """首次回读失败，向上滑再点后回读成功 -> 放行。"""
        task = _task()
        task.click_relative = mock.Mock(return_value=True)
        task.click = mock.Mock()
        task.sleep = mock.Mock()
        task.log_info = mock.Mock()
        task.is_loading_screen = mock.Mock(return_value=False)
        task._box = mock.Mock(return_value=mock.MagicMock())
        task.next_frame = mock.Mock(return_value=mock.MagicMock())
        task.ocr = mock.Mock(return_value=[mock.MagicMock()])
        task.scroll_relative = mock.Mock()
        task._all_huts_selected = mock.Mock(side_effect=[False, True])
        self.assertTrue(task._open_filter())
        self.assertEqual(task._all_huts_selected.call_count, 2)


class TestOcrMultilingual(unittest.TestCase):
    """审查回归(P2)：画面 OCR 文本按 assets/lang 五语言匹配，不再硬编码简中。"""

    def test_lang_data_has_all_locales(self):
        lang_path = Path(__file__).resolve().parents[1] / "assets" / "lang" / "kibo_hut.json"
        self.assertTrue(lang_path.exists(), "assets/lang/kibo_hut.json 必须存在")
        data = json.loads(lang_path.read_text(encoding="utf-8"))
        for key in ("shiny", "star_color", "flash", "confirm", "evolve_title", "click_continue", "click_end"):
            self.assertIn(key, data)
            for locale in ("zh_CN", "zh_TW", "en_US", "ja_JP", "ko_KR"):
                self.assertIn(locale, data[key], f"{key} 缺少 {locale}")

    def test_ocr_match_uses_all_locales(self):
        from src.data.lang import LangAccessor

        task = _task()
        task.lang = LangAccessor("en_US")
        matches = task._ocr_match("异色")
        self.assertTrue(matches)
        rendered = " ".join(str(m) for m in matches)
        # 简中与英文都应在匹配规则里（跨区服识别）。
        self.assertIn("异色", rendered)
        self.assertIn("Shiny", rendered)

    def test_evolve_title_texts_all_locales(self):
        from src.data.lang import LangAccessor

        task = _task()
        task.lang = LangAccessor("en_US")
        texts = task._ocr_lang_texts("evolve_title")
        self.assertIn("奇波成长", texts)
        self.assertIn("Kibo Growth", texts)


if __name__ == "__main__":
    unittest.main()
