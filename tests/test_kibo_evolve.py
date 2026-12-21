"""奇波管理「奇波进化」模式回归测试。

覆盖：数字牌遍历 + 详情进化图标判定（取代已弃用的网格红点检测，因红点会漏扫
且火系奇波红色会误检）、动画检测（颜色无关）、确认弹窗 OCR、二次确认、逐屏
点「点击继续/点击结束」、翻页停止，以及工作模式分发。
红点检测函数保留仅为历史参考，主流程已不再使用。
"""

import itertools
import unittest
from unittest import mock

import numpy as np

from src.tasks.onetime.kibo_hut_lock_task import (
    EVOLVE_CONFIRM_KEY,
    EVOLVE_ENABLE_KEY,
    MODE_ATTR,
    MODE_CLEAN,
    MODE_EVOLVE,
    WORK_MODE_KEY,
    WORK_MODES,
    EvolveResult,
    KiboHutLockTask,
    detect_evolve_dots,
    evolution_animation_active,
    evolve_icon_available,
)


def _task() -> KiboHutLockTask:
    return KiboHutLockTask(mock.MagicMock(), mock.MagicMock())


def _page_seq(*pages: int):
    """页码回读序列；耗尽后重复末页页码。

    _run_evolve 在页码未变化时最多回读 3 帧，测试只需声明关键页码，
    不必精确凑齐每轮 loop 次数。
    """
    return itertools.chain(pages, itertools.repeat(pages[-1]))


def _red_dot_frame(centers, width=800, height=450):
    """构造含若干红色可进化圆点的合成帧(浅色草地 + 高饱和红圆)。"""
    img = np.full((height, width, 3), (180, 200, 190), dtype=np.uint8)  # BGR 浅草地
    # 高饱和红：BGR(0,0,220) -> H≈0 S≈255 V≈220。半径5 => 面积约78（实机70-110）。
    for cx, cy in centers:
        cv2_circle(img, (int(cx), int(cy)), 5, (0, 0, 220), -1)
    return img


def cv2_circle(img, center, radius, color, thickness):
    import cv2

    cv2.circle(img, center, radius, color, thickness)


def _evo_icon_frame(available: bool):
    """构造含进化图标的合成帧。可进化=青+黄闪电；不可进化=灰白火焰。"""
    img = np.full((450, 800, 3), (200, 210, 205), dtype=np.uint8)
    # 图标区基准 (497,50,528,86)，中心 (512,68)
    if available:
        # 青色 H≈90 -> BGR(220,200,40)? 用 HSV 反推：青 H90 S200 V220 -> BGR 约(40,220,180)
        img[58:78, 502:512] = (180, 220, 40)  # 青色块(BGR) -> H约90
        img[58:78, 514:522] = (40, 200, 230)  # 黄色块(BGR) -> H约25
    else:
        img[58:78, 502:522] = (235, 235, 235)  # 灰白火焰，无青黄
    return img


def _evo_icon_final_stage_frame():
    """最终阶段图标：棕圆底色会产生黄色像素，但完全没有青色闪电。

    这是实机误判的根因：旧逻辑用「青+黄合计 > 25」，最终阶段图标仅靠
    棕底就能贡献 30+ 黄色像素，从而被误判为可进化并点出「已成长到最终阶段」。
    """
    img = np.full((450, 800, 3), (200, 210, 205), dtype=np.uint8)
    # HSV(25,200,200) 的棕色，32 像素 > 旧黄色阈值；白色火焰无青色。
    img[58:66, 502:510] = (43, 174, 200)
    img[58:78, 512:518] = (235, 235, 235)
    return img


def _evo_icon_second_evolution_frame():
    """二次进化图标：青黄信号明显变弱，但仍清晰可见闪电。

    实机截图换算后 cyan≈21/yellow≈7；若黄色阈值设到 10 会漏掉二次进化。
    """
    img = np.full((450, 800, 3), (200, 210, 205), dtype=np.uint8)
    # 12 像素青色 + 4 像素黄色，模拟二次进化后变细的闪电。
    img[58:64, 503:505] = (180, 220, 40)
    img[58:62, 507:509] = (40, 200, 230)
    return img


class TestDetectEvolveDots(unittest.TestCase):
    def test_detects_red_dots(self):
        centers = [(67, 90), (137, 90), (208, 158)]
        dots = detect_evolve_dots(_red_dot_frame(centers))
        self.assertEqual(len(dots), 3)
        for cx, cy in centers:
            self.assertTrue(any(abs(x - cx) < 4 and abs(y - cy) < 4 for x, y in dots))

    def test_no_dots_returns_empty(self):
        img = np.full((450, 800, 3), (180, 200, 190), dtype=np.uint8)
        self.assertEqual(detect_evolve_dots(img), [])

    def test_outside_grid_is_ignored(self):
        # 右侧详情面板区域(x>500基准)的红点不算网格红点。
        dots = detect_evolve_dots(_red_dot_frame([(600, 90), (700, 200)]))
        self.assertEqual(dots, [])

    def test_none_and_wrong_shape_are_safe(self):
        self.assertEqual(detect_evolve_dots(None), [])
        self.assertEqual(detect_evolve_dots(np.zeros((10, 10), dtype=np.uint8)), [])


class TestEvolveIconAvailable(unittest.TestCase):
    def test_available_icon(self):
        self.assertTrue(evolve_icon_available(_evo_icon_frame(True)))

    def test_unavailable_icon(self):
        self.assertFalse(evolve_icon_available(_evo_icon_frame(False)))

    def test_final_stage_brown_icon_is_not_available(self):
        # 最终阶段图标的棕底会被黄色阈值捕获，但没有青色闪电，必须判不可进化。
        self.assertFalse(evolve_icon_available(_evo_icon_final_stage_frame()))

    def test_second_evolution_weak_icon_is_available(self):
        # 二次进化图标信号变弱（cyan≈21/yellow≈7），仍必须判可进化。
        self.assertTrue(evolve_icon_available(_evo_icon_second_evolution_frame()))

    def test_none_and_wrong_shape_are_safe(self):
        self.assertFalse(evolve_icon_available(None))
        self.assertFalse(evolve_icon_available(np.zeros((10, 10), dtype=np.uint8)))


class TestEvolutionAnimation(unittest.TestCase):
    def _frame(self, orange_ratio: float):
        img = np.full((450, 800, 3), (200, 210, 205), dtype=np.uint8)
        n = int(orange_ratio * img.shape[0] * img.shape[1])
        img.flat[: n * 3] = np.tile(np.array([30, 180, 230], dtype=np.uint8), n)
        return img

    def test_orange_screen_is_animation(self):
        self.assertTrue(evolution_animation_active(self._frame(0.9)))

    def test_normal_screen_is_not_animation(self):
        self.assertFalse(evolution_animation_active(self._frame(0.0)))

    def test_green_screen_is_animation(self):
        # 颜色无关：实机进化动画是满屏深绿（BGR≈(60,200,90)），也应判为动画。
        img = np.full((450, 800, 3), (60, 200, 90), dtype=np.uint8)
        self.assertTrue(evolution_animation_active(img))

    def test_any_vivid_color_is_animation(self):
        # 不同奇波动画颜色各异；高饱和紫色过场同样应被识别。
        img = np.full((450, 800, 3), (180, 40, 200), dtype=np.uint8)
        self.assertTrue(evolution_animation_active(img))

    def test_low_saturation_ui_is_not_animation(self):
        # 普通小屋/弹窗界面饱和度均值仅约 25-28，不应误判。
        img = np.full((450, 800, 3), (200, 210, 205), dtype=np.uint8)
        self.assertFalse(evolution_animation_active(img))

    def test_none_is_safe(self):
        self.assertFalse(evolution_animation_active(None))


class TestEvoWaitAnimation(unittest.TestCase):
    """验证「等进化完、逐屏点继续、绝不盲点」的收尾逻辑。"""

    def _task_with_frames(self, frames, ocr_results):
        task = _task()
        task.sleep = mock.Mock()
        task.click_relative = mock.Mock()
        task.is_loading_screen = mock.Mock(return_value=False)
        frame_iter = iter(frames)
        task.next_frame = mock.Mock(side_effect=lambda: next(frame_iter, frames[-1]))
        ocr_iter = iter(ocr_results)
        task.ocr = mock.Mock(side_effect=lambda *a, **k: next(ocr_iter, []))
        task._read_detail_name = mock.Mock(return_value="奇波")
        return task

    def _item(self, name):
        item = mock.MagicMock()
        item.name = name
        return item

    def test_clicks_continue_each_screen_then_stops(self):
        # 高饱和动画帧 -> 两屏「点击继续」-> 低饱和详情帧。
        anim = np.full((450, 800, 3), (60, 200, 90), dtype=np.uint8)
        detail = np.full((450, 800, 3), (205, 210, 200), dtype=np.uint8)
        task = self._task_with_frames(
            [anim, anim, anim, detail, detail],
            [[self._item("点击继续")], [self._item("点击继续")], [], []],
        )
        task._evo_wait_animation(0.01)
        # 只在 OCR 命中「点击继续」的两次点击，位置为实测基准 (399,426)。
        self.assertEqual(task.click_relative.call_count, 2)
        for call in task.click_relative.call_args_list:
            self.assertAlmostEqual(call.args[0], 399 / 800, places=4)
            self.assertAlmostEqual(call.args[1], 426 / 450, places=4)

    def test_clicks_finish_text_screen(self):
        # 第二屏是「点击结束」而非「点击继续」：也必须点击推进。
        anim = np.full((450, 800, 3), (60, 200, 90), dtype=np.uint8)
        detail = np.full((450, 800, 3), (205, 210, 200), dtype=np.uint8)
        task = self._task_with_frames(
            [anim, anim, anim, detail, detail],
            [[self._item("点击继续")], [self._item("点击结束")], [], []],
        )
        task._evo_wait_animation(0.01)
        self.assertEqual(task.click_relative.call_count, 2)

    def test_no_blind_click_without_continue(self):
        # 动画帧但没有「点击继续」文字：绝不点击（防误触小屋设置）。
        anim = np.full((450, 800, 3), (60, 200, 90), dtype=np.uint8)
        detail = np.full((450, 800, 3), (205, 210, 200), dtype=np.uint8)
        task = self._task_with_frames([anim, detail, detail], [[], [], []])
        task._evo_wait_animation(0.01)
        task.click_relative.assert_not_called()

    def test_returns_true_when_detail_is_restored(self):
        """审查回归：确认回到详情后返回成功，调用方才能继续扫描。"""
        anim = np.full((450, 800, 3), (60, 200, 90), dtype=np.uint8)
        detail = np.full((450, 800, 3), (205, 210, 200), dtype=np.uint8)
        task = self._task_with_frames([anim, detail], [[], []])
        self.assertTrue(task._evo_wait_animation(0.01))

    def test_returns_false_when_wait_exhausted(self):
        """审查回归：动画一直不结束时必须返回失败，不能当作界面已恢复。"""
        anim = np.full((450, 800, 3), (60, 200, 90), dtype=np.uint8)
        # next_frame 耗尽后 helper 一直返回最后一帧（仍是满屏动画）。
        task = self._task_with_frames([anim], [[]])
        self.assertFalse(task._evo_wait_animation(0.01))
        task.click_relative.assert_not_called()

    def test_rejected_continue_clicks_never_restore_detail(self):
        """审查回归(P1)：结果页「点击结束」推进全被拒时不得判为已恢复详情。

        复现：12 次「点击结束」点击全部被输入层拒绝，结果页仍有提示和名字，
        旧实现收尾循环只读名字就把结果页当成详情返回 True。修复后只要还有
        继续/结束提示就不算恢复，等待耗尽返回 False。
        """
        detail = np.full((450, 800, 3), (205, 210, 200), dtype=np.uint8)
        task = self._task_with_frames([detail], [[self._item("点击结束")]])
        task.click_relative = mock.Mock(return_value=False)  # 全部被拒
        # 结果页始终显示「点击结束」（推进被拒不会消失）。
        task.ocr = mock.Mock(return_value=[self._item("点击结束")])
        self.assertFalse(task._evo_wait_animation(0.01))

    def test_continue_text_without_animation_is_not_evidence(self):
        """审查回归：只点了通用「继续」文字、从未见过过场，不算已证实完成的证据。

        结果页/其它弹窗也可能有「继续」字样。这里全程低饱和（无过场动画），
        但 OCR 命中「点击继续」并点击，随后回到详情；animation_seen 必须仍为 False。
        """
        detail = np.full((450, 800, 3), (205, 210, 200), dtype=np.uint8)
        task = self._task_with_frames(
            [detail, detail, detail],
            [[self._item("点击继续")], [], []],
        )
        self.assertTrue(task._evo_wait_animation(0.01))
        self.assertEqual(task.click_relative.call_count, 1)
        info = task._evo_last_wait
        self.assertFalse(info["animation_seen"])
        self.assertTrue(info["continued"])
        self.assertTrue(info["detail_restored"])


class TestEvolveConfig(unittest.TestCase):
    def setUp(self):
        self.task = _task()

    def test_evolve_mode_is_third_option(self):
        self.assertEqual(WORK_MODES, (MODE_ATTR, MODE_CLEAN, MODE_EVOLVE))
        options = self.task.config_type[WORK_MODE_KEY]["options"]
        self.assertIn(MODE_EVOLVE, options)

    def test_evolve_configs_isolated(self):
        rule = self.task.config_type[WORK_MODE_KEY]["sub_configs"]
        self.assertIn(EVOLVE_ENABLE_KEY, rule[MODE_EVOLVE])
        self.assertNotIn(EVOLVE_ENABLE_KEY, rule[MODE_ATTR])
        self.assertNotIn(EVOLVE_ENABLE_KEY, rule[MODE_CLEAN])

    def test_confirm_nested_under_enable(self):
        self.assertEqual(
            self.task.config_type[EVOLVE_ENABLE_KEY]["sub_configs"],
            {True: [EVOLVE_CONFIRM_KEY]},
        )

    def test_defaults_are_off(self):
        self.assertFalse(self.task.default_config[EVOLVE_ENABLE_KEY])
        self.assertFalse(self.task.default_config[EVOLVE_CONFIRM_KEY])

    def test_evolve_risk_descriptions(self):
        # 文案须覆盖"提前进化"和"不可逆"，且不再误导为"有红点奇波"。
        with mock.patch.object(KiboHutLockTask, "tr", lambda self, key: key):
            task = _task()
        self.assertEqual(
            task.config_description[EVOLVE_ENABLE_KEY],
            "危险：点击所有可进化奇波并点击进化，进化不可逆。",
        )
        self.assertEqual(
            task.config_description[EVOLVE_CONFIRM_KEY],
            "我已知晓进化可能会导致想要培养的奇波提前进化，进化不可逆，需同时开启才可正常使用",
        )


class TestEvolveDetail(unittest.TestCase):
    """_evolve_detail：已在详情，反复进化到不可进化，返回进化次数。"""

    def setUp(self):
        self.task = _task()
        self.task._evo_aborted = False
        self.click = mock.Mock()
        self.task.click_relative = self.click
        self.task.sleep = mock.Mock()
        # 等待动画成功时同步写入"已观察到过场+详情恢复+阶段已变化"的证据。
        # 恢复帧用不可进化图标（青黄归零），与确认前的可进化图标签名不同，模拟
        # 真实进化后阶段变化（审查意见 P1：需核实同一只进入下一阶段）。
        self.evolved_frame = _evo_icon_frame(False)
        self.wait_mock = mock.Mock(
            side_effect=lambda _s: (
                setattr(
                    self.task,
                    "_evo_last_wait",
                    {
                        "animation_seen": True,
                        "continued": True,
                        "detail_restored": True,
                        "frame": self.evolved_frame,
                    },
                )
                or True
            )
        )
        self.task._evo_wait_animation = self.wait_mock

    def test_no_evolve_icon_returns_zero(self):
        # 详情图标不可进化 -> 不点进化图标。
        self.task.next_frame = mock.Mock(return_value=_evo_icon_frame(False))
        self.task.is_loading_screen = mock.Mock(return_value=False)
        count = self.task._evolve_detail(0.35)
        self.assertEqual(count, 0)
        self.click.assert_not_called()

    def test_single_evolution(self):
        # 循环开头取帧判定：第1次可进化->进化->第2次复查不可进化->结束。
        available = _evo_icon_frame(True)
        unavailable = _evo_icon_frame(False)
        self.task.next_frame = mock.Mock(side_effect=[available, unavailable])
        self.task.is_loading_screen = mock.Mock(return_value=False)
        self.task._evo_confirm_dialog = mock.Mock(return_value=True)
        count = self.task._evolve_detail(0.35)
        self.assertEqual(count, 1)

    def test_double_evolution(self):
        # 部分奇波可进化两次：可->进化->可->进化->不可。
        available = _evo_icon_frame(True)
        unavailable = _evo_icon_frame(False)
        self.task.next_frame = mock.Mock(
            side_effect=[
                available,
                available,
                unavailable,
            ]
        )
        self.task.is_loading_screen = mock.Mock(return_value=False)
        self.task._evo_confirm_dialog = mock.Mock(return_value=True)
        count = self.task._evolve_detail(0.35)
        self.assertEqual(count, 2)
        self.assertEqual(self.task._evo_confirm_dialog.call_count, 2)

    def test_confirm_dialog_missing_does_not_count(self):
        # 确认框两次都没出现（含重试）-> 不计次、不等动画。
        available = _evo_icon_frame(True)
        self.task.next_frame = mock.Mock(return_value=available)
        self.task.is_loading_screen = mock.Mock(return_value=False)
        self.task._evo_confirm_dialog = mock.Mock(return_value=False)
        count = self.task._evolve_detail(0.35)
        self.assertEqual(count, 0)
        self.assertEqual(self.task._evo_confirm_dialog.call_count, 2)  # 首轮 + 重试
        self.wait_mock.assert_not_called()

    def test_animation_timeout_aborts_further_evolution(self):
        """审查回归：动画等待超时后不再复查第二次进化，并置中止标记。"""
        self.task._evo_aborted = False
        available = _evo_icon_frame(True)
        self.task.next_frame = mock.Mock(return_value=available)
        self.task.is_loading_screen = mock.Mock(return_value=False)
        self.task._evo_confirm_dialog = mock.Mock(return_value=True)
        wait = mock.Mock(return_value=False)
        self.task._evo_wait_animation = wait
        count = self.task._evolve_detail(0.35)
        # 审查回归：超时只算「已请求 / 结果未知」，不得计入已证实完成。
        self.assertEqual(count, 0)
        self.assertEqual(count.requested, 1)
        self.assertEqual(count.unknown, 1)
        self.assertTrue(self.task._evo_aborted)
        self.assertEqual(self.task._evo_confirm_dialog.call_count, 1)
        wait.assert_called_once()

    def test_no_animation_evidence_is_unknown_not_confirmed(self):
        """审查回归：回到详情但无进化过场证据，只算已请求/结果未知。"""
        available = _evo_icon_frame(True)
        unavailable = _evo_icon_frame(False)
        self.task.next_frame = mock.Mock(side_effect=[available, unavailable])
        self.task.is_loading_screen = mock.Mock(return_value=False)
        self.task._evo_confirm_dialog = mock.Mock(return_value=True)
        # 等待成功返回 True 但无过场证据：不能虚报完成。
        self.task._evo_wait_animation = mock.Mock(return_value=True)
        self.task._evo_last_wait = {"animation_seen": False, "continued": True, "detail_restored": True}
        result = self.task._evolve_detail(0.35)
        self.assertEqual(result, 0)
        self.assertEqual(result.requested, 1)
        self.assertEqual(result.unknown, 1)

    def test_single_anim_frame_with_same_detail_is_unknown_not_repeated(self):
        """审查回归(P1)：一帧高饱和过场 + 完全相同的详情/图标，不得连续提交 4 次。

        复现：每次确认后只给一帧高饱和画面，随后返回同名同图标的可进化详情。
        旧实现 seen_anim=True 就记完成并继续点，4 次请求 4 次完成。修复后
        图标签名未变化即视为"未核实到阶段变化"：记 1 次请求、结果未知并中止。
        """
        available = _evo_icon_frame(True)
        self.task.next_frame = mock.Mock(return_value=available)  # 详情始终相同
        self.task.is_loading_screen = mock.Mock(return_value=False)
        self.task._evo_confirm_dialog = mock.Mock(return_value=True)
        self.task._evo_wait_animation = mock.Mock(return_value=True)
        # 恢复帧与确认前完全相同（同一阶段）-> 无阶段变化证据。
        self.task._evo_last_wait = {
            "animation_seen": True,
            "continued": False,
            "detail_restored": True,
            "frame": available,
        }
        result = self.task._evolve_detail(0.35)
        self.assertEqual(result.requested, 1)
        self.assertEqual(result, 0)
        self.assertEqual(result.unknown, 1)
        self.assertEqual(self.task._evo_confirm_dialog.call_count, 1)  # 不再重复提交
        self.assertTrue(self.task._evo_aborted)

    def test_unknown_result_stops_even_if_icon_still_available(self):
        """审查回归(P1)：结果未知但进化图标仍可用时，不得重复提交确认。

        实测同轮出现 4 次请求/4 次未知且 _evo_aborted 仍为 False。修复后第一次
        结果不明就保留待核对记录并中止，绝不因为图标还亮着就再点一次。
        """
        available = _evo_icon_frame(True)
        # 每帧都显示可进化（图标持续可用），等待成功但无过场证据。
        self.task.next_frame = mock.Mock(return_value=available)
        self.task.is_loading_screen = mock.Mock(return_value=False)
        self.task._evo_confirm_dialog = mock.Mock(return_value=True)
        self.task._evo_wait_animation = mock.Mock(return_value=True)  # 成功但无证据
        self.task._evo_last_wait = {"animation_seen": False, "continued": False, "detail_restored": True}
        result = self.task._evolve_detail(0.35)
        self.assertEqual(result.requested, 1)
        self.assertEqual(result.unknown, 1)
        self.assertEqual(result, 0)  # 无已证实完成
        self.assertEqual(self.task._evo_confirm_dialog.call_count, 1)  # 只提交一次
        self.assertTrue(self.task._evo_aborted)

    def test_confirm_retry_allows_second_evolution(self):
        # 二次进化确认框偶发延迟：首轮漏读、重试命中 -> 仍计入进化（不再跳过）。
        available = _evo_icon_frame(True)
        unavailable = _evo_icon_frame(False)
        # 三次取帧：第1次进化、第2次复查(仍可进化)、第3次不可进化结束。
        self.task.next_frame = mock.Mock(side_effect=[available, available, unavailable])
        self.task.is_loading_screen = mock.Mock(return_value=False)
        # _evo_confirm_dialog 每轮可能调用1-2次（首轮/重试）：
        # 第1轮 失败+重试成功 -> 计1次；第2轮 失败+重试成功 -> 计1次，共2次进化。
        self.task._evo_confirm_dialog = mock.Mock(side_effect=[False, True, False, True])
        count = self.task._evolve_detail(0.35)
        self.assertEqual(count, 2)
        self.assertEqual(self.wait_mock.call_count, 2)


class TestScanEvolveScreen(unittest.TestCase):
    """验证「遍历所有数字牌 + 详情进化图标判定」，不依赖网格红点颜色。"""

    def _task(self, centers, icon_available):
        from contextlib import contextmanager

        @contextmanager
        def ctx():
            task = _task()
            task.sleep = mock.Mock()
            task.click_relative = mock.Mock()
            task.next_frame = mock.Mock(return_value=mock.MagicMock())
            task.is_loading_screen = mock.Mock(return_value=False)
            task._read_detail_name = mock.Mock(side_effect=lambda f: "kibo")
            task._wait_grid_settled = mock.Mock()
            task.log_info = mock.Mock()
            task._evolve_detail = mock.Mock(return_value=1)
            task._click_slot_until_selected = mock.Mock(return_value=(True, mock.MagicMock()))
            task._evo_aborted = False
            with (
                mock.patch(
                    "src.tasks.onetime.kibo_hut_lock_task.detect_badge_centers",
                    return_value=centers,
                ),
                mock.patch(
                    "src.tasks.onetime.kibo_hut_lock_task.evolve_icon_available",
                    return_value=icon_available,
                ),
            ):
                yield task

        return ctx()

    def test_evolves_all_badges_when_available(self):
        centers = [(67, 89), (137, 89), (208, 89)]  # 3 只
        with self._task(centers, True) as task:
            n = task._scan_evolve_screen(0.35)
        self.assertEqual(n, 3)
        self.assertEqual(task._evolve_detail.call_count, 3)

    def test_firetype_without_icon_not_evolved(self):
        # 火系奇波也有数字牌，但进化图标不可进化 -> 跳过（不会误进化）。
        centers = [(67, 89), (137, 89)]
        with self._task(centers, False) as task:
            n = task._scan_evolve_screen(0.35)
        self.assertEqual(n, 0)
        task._evolve_detail.assert_not_called()

    def test_clicks_all_badges_including_firetype(self):
        # 所有数字牌都会被点开检查（火系也要点开看图标），不能只看红点。
        centers = [(67, 89), (137, 89), (208, 89)]
        with self._task(centers, False) as task:
            task._scan_evolve_screen(0.35)
        self.assertEqual(task._click_slot_until_selected.call_count, 3)

    def test_same_name_kibo_not_repeatedly_clicked(self):
        # 同种奇波名字相同也不影响：选择来自卡片高亮，名字恒定仍逐只点中一次。
        centers = [(67, 89), (137, 89)]  # 两只同名
        with self._task(centers, False) as task:
            task._read_detail_name = mock.Mock(return_value="怯影之翼")  # 名字恒定
            task._scan_evolve_screen(0.35)
        self.assertEqual(task._click_slot_until_selected.call_count, 2)

    def test_aborted_scan_stops_remaining_badges(self):
        """审查回归：界面等待超时后不再继续点本页其它奇波。"""
        centers = [(67, 89), (137, 89), (208, 89)]
        with self._task(centers, True) as task:
            task._evolve_detail = mock.Mock(side_effect=lambda _s: setattr(task, "_evo_aborted", True) or 1)
            n = task._scan_evolve_screen(0.35)
        self.assertEqual(n, 1)
        self.assertEqual(task._click_slot_until_selected.call_count, 1)


class TestClickSlotSelected(unittest.TestCase):
    """验证「卡片选中高亮」是唯一点中判据，名字与同名个体不再影响点击。"""

    def _task(self):
        task = _task()
        task.sleep = mock.Mock()
        task.click_relative = mock.Mock(return_value=None)
        task.next_frame = mock.Mock(return_value=mock.MagicMock())
        task.is_loading_screen = mock.Mock(return_value=False)
        task._card_selected = mock.Mock(return_value=True)
        return task

    def test_same_name_counts_as_hit(self):
        # 详情名字始终不变也不影响：第一次点击命中选中态即返回成功。
        task = self._task()
        task._read_detail_name = mock.Mock(return_value="怯影之翼")
        ok, _frame = task._click_slot_until_selected(67, 89, 0.35, badge_y=109)
        self.assertTrue(ok)
        self.assertEqual(task.click_relative.call_count, 1)

    def test_no_selection_retries_offsets(self):
        task = self._task()
        task._card_selected = mock.Mock(return_value=False)
        ok, _frame = task._click_slot_until_selected(67, 89, 0.35, badge_y=109)
        self.assertFalse(ok)
        self.assertEqual(task.click_relative.call_count, 8)


class TestConfirmDialog(unittest.TestCase):
    """位置证据：标题/正文/确认按钮须同帧各就各位，名字栏同名文字不算弹窗。"""

    # 归一化中心坐标（实测 evo_confirm_dialog.png）：标题 y≈0.40、正文 y≈0.46、
    # 确认按钮 (0.65,0.61)；名字栏 y≈0.13。
    TITLE_POS = (0.30, 0.40)
    BODY_POS = (0.50, 0.46)
    CONFIRM_POS = (0.65, 0.61)
    NAME_BAR_POS = (0.55, 0.13)

    def _ready_task(self, ocr_texts, positions=None):
        """ocr_texts 为文字列表；positions 为等长的 (cx,cy) 列表，缺省按内容推断。"""
        task = _task()
        task.click = mock.Mock(return_value=True)
        task.click_relative = mock.Mock()
        task.sleep = mock.Mock()
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        task.next_frame = mock.Mock(return_value=frame)
        task.is_loading_screen = mock.Mock(return_value=False)
        if positions is None:
            positions = []
            for text in ocr_texts:
                if "确认要继续" in text or "不可逆" in text:
                    positions.append(self.BODY_POS)
                elif "确认" in text and "奇波成长" not in text:
                    positions.append(self.CONFIRM_POS)
                else:
                    positions.append(self.TITLE_POS)
        items = []
        for text, (cx, cy) in zip(ocr_texts, positions, strict=False):
            item = mock.MagicMock()
            item.name = text
            item.x = cx * 1920 - 30
            item.y = cy * 1080 - 10
            item.width = 60
            item.height = 20
            items.append(item)
        task.ocr = mock.Mock(return_value=items)
        return task

    def _full_dialog(self):
        """同帧完整弹窗证据：标题 + 进化专属正文 + 确认按钮。"""
        return self._ready_task(
            ["奇波成长", "奇波成长不可逆，确认要继续吗?", "确认"],
            [self.TITLE_POS, self.BODY_POS, self.CONFIRM_POS],
        )

    def test_confirm_clicks_when_full_dialog_found(self):
        task = self._full_dialog()
        result = task._evo_confirm_dialog(0.35)
        self.assertTrue(result)
        # 点 OCR 定位到的确认按钮（不是固定坐标），且只点一次。
        task.click.assert_called_once()
        clicked = task.click.call_args.args[0]
        self.assertEqual(clicked.name, "确认")

    def test_title_only_without_body_and_button_rejected(self):
        """审查回归(P1)：只有名字栏/标题位置的文字、缺正文或按钮时不点。"""
        task = self._ready_task(["奇波成长"], [self.TITLE_POS])
        self.assertFalse(task._evo_confirm_dialog(0.05))
        task.click.assert_not_called()

    def test_name_bar_title_without_dialog_rejected(self):
        """审查回归(P1)：名字栏(0.55,0.13)出现「奇波成长」但无弹窗，绝不点击。

        复现条件：进化图标点击返回 False，上半屏仅在名字栏位置识别到标题，
        画面没有确认弹窗。旧实现把所有文字拼接做子串匹配仍点固定坐标。
        """
        task = self._ready_task(
            ["奇波成长", "确认要继续其他操作吗"],
            [self.NAME_BAR_POS, self.BODY_POS],
        )
        self.assertFalse(task._evo_confirm_dialog(0.05))
        task.click.assert_not_called()
        task.click_relative.assert_not_called()

    def test_body_without_title_at_dialog_position_rejected(self):
        # 通用正文（不含进化专属标题）+ 确认按钮：不算进化弹窗。
        task = self._ready_task(["确认要继续其他操作吗", "确认"], [self.BODY_POS, self.CONFIRM_POS])
        self.assertFalse(task._evo_confirm_dialog(0.05))
        task.click.assert_not_called()

    def test_ocr_uses_large_upper_half_region(self):
        task = self._full_dialog()
        task._evo_confirm_dialog(0.01)
        kwargs = task.ocr.call_args.kwargs
        self.assertEqual(kwargs["x"], 0.0)
        self.assertEqual(kwargs["y"], 0.0)
        self.assertEqual(kwargs["to_x"], 1.0)
        self.assertAlmostEqual(kwargs["to_y"], 0.5, places=4)
        self.assertNotIn("box", kwargs)

    def test_no_title_returns_false(self):
        task = self._ready_task(["其它"], [self.TITLE_POS])
        self.assertFalse(task._evo_confirm_dialog(0.05))
        task.click.assert_not_called()

    def test_generic_confirm_body_without_evolution_title_rejected(self):
        """审查回归(P1)：无关弹窗的通用正文不得触发进化确认点击。"""
        task = self._ready_task(["确认要继续其他操作吗"], [self.BODY_POS])
        self.assertFalse(task._evo_confirm_dialog(0.05))
        task.click.assert_not_called()

    def test_rejected_click_is_not_counted_as_confirmed(self):
        """审查回归：点击被输入层拒绝(False)时不得当成已确认，须等待后重试。"""
        task = self._full_dialog()
        task.click = mock.Mock(side_effect=[False, True])
        result = task._evo_confirm_dialog(0.01)
        self.assertTrue(result)
        self.assertEqual(task.click.call_count, 2)

    def test_all_clicks_rejected_returns_false(self):
        """点击始终被拒绝：即使弹窗一直在，也不能返回成功。"""
        task = self._full_dialog()
        task.click = mock.Mock(return_value=False)
        self.assertFalse(task._evo_confirm_dialog(0.01))


class TestRunEvolve(unittest.TestCase):
    def _ready_task(self):
        task = _task()
        task.config_int = mock.Mock(
            side_effect=lambda k, d=0: {
                EVOLVE_ENABLE_KEY: 1,
                EVOLVE_CONFIRM_KEY: 1,
            }.get(k, d)
        )
        task.config_float = mock.Mock(return_value=0.35)
        task.log_info = mock.Mock()
        task.info_set = mock.Mock()
        # 审查回归：tr 用原文映射，让断言能按具体键校验，避免 mock.ANY
        # 让「已进化次数」与「结果未知次数」两条断言被同一次调用满足。
        task.tr = lambda message: message
        task._try_enter_hut = mock.Mock(return_value=True)
        task._wait_grid_settled = mock.Mock()
        task.next_frame = mock.Mock(return_value=np.full((450, 800, 3), (180, 200, 190), dtype=np.uint8))
        task.is_loading_screen = mock.Mock(return_value=False)
        task._grid_frame = mock.Mock(return_value=np.zeros((100, 100, 3), dtype=np.uint8))
        task.click_relative = mock.Mock()
        # 审查回归：翻页生效以页码回读为准（网格区域含改名后的奇波，不能当证据）。
        # loop 每轮提供三张有效帧，_read_page 按用例给的页码序列返回。
        page_frame = task.next_frame.return_value
        task.loop = mock.Mock(side_effect=lambda *_a, **_k: iter([page_frame] * 3))
        task._read_page = mock.Mock(return_value=1)
        # 默认每页扫描返回0（无进化），用 side_effect 覆盖具体用例。
        task._scan_evolve_screen = mock.Mock(return_value=0)
        return task

    def test_requires_both_confirmations(self):
        task = _task()
        task.config_int = mock.Mock(
            side_effect=lambda k, d=0: {
                EVOLVE_ENABLE_KEY: 1,
                EVOLVE_CONFIRM_KEY: 0,
            }.get(k, d)
        )
        task.log_info = mock.Mock()
        task._try_enter_hut = mock.Mock()
        task._run_evolve()
        task._try_enter_hut.assert_not_called()

    def test_stops_when_no_evolution(self):
        task = self._ready_task()
        # 本页无进化 -> 扫描返回0；页码回读未变化 -> 停止翻页。
        # 页码序列：翻页前=1，翻页后仍=1（末页）。
        task._read_page.side_effect = _page_seq(1, 1)
        task._run_evolve()
        task._scan_evolve_screen.assert_called_once()
        task.info_set.assert_any_call("已进化次数", "0")
        task.info_set.assert_any_call("结果未知次数", "0")

    def test_scans_once_per_page_no_rescan(self):
        # 进化不改变位置：每页只扫一次，不重扫。
        task = self._ready_task()
        task._scan_evolve_screen = mock.Mock(return_value=1)
        task._read_page.side_effect = _page_seq(1, 1)  # 页码未变 -> 末页
        task._run_evolve()
        task._scan_evolve_screen.assert_called_once()
        task.info_set.assert_any_call("已进化次数", "1")
        task.info_set.assert_any_call("结果未知次数", "0")

    def test_scans_all_pages_until_page_number_stops(self):
        task = self._ready_task()
        # 每页进化1只，两页后页码不再变化停止。
        # 页码序列：页1翻页前=1、翻页后=2；页2翻页前后都=3（末页）。
        task._read_page.side_effect = _page_seq(1, 2, 3, 3)
        task._scan_evolve_screen = mock.Mock(return_value=1)
        task._run_evolve()
        # 每页扫1次：页1、页2 各1 -> total=2
        self.assertEqual(task._scan_evolve_screen.call_count, 2)
        task.info_set.assert_any_call("已进化次数", "2")
        task.info_set.assert_any_call("结果未知次数", "0")

    def test_reports_unknown_results(self):
        """审查回归：完成/未知按各自键上报，且用不同计数防止字段交换或未知固定为 0。

        三个计数 2/3/1 互不相同：若实现把完成与未知写到同一键、把未知固定上报 0、
        或把请求/未知字段交换，本测试都会失败。
        """
        task = self._ready_task()
        task._scan_evolve_screen = mock.Mock(return_value=EvolveResult(2, 3, 1))
        task._read_page.side_effect = _page_seq(1, 1)  # 页码未变 -> 末页
        task._run_evolve()
        task.info_set.assert_any_call("已进化次数", "2")
        task.info_set.assert_any_call("结果未知次数", "1")
        self.assertEqual(task.info_set.call_count, 2)
        # 完成与未知必须写到不同键，不能靠同一次调用同时满足两条断言。
        self.assertEqual(len(task.info_set.call_args_list), 2)

    def test_abort_stops_paging(self):
        """审查回归：界面等待超时后不再翻到下一页。"""
        task = self._ready_task()
        task._scan_evolve_screen = mock.Mock(side_effect=lambda _s: setattr(task, "_evo_aborted", True) or 1)
        task._run_evolve()  # 中止发生在翻页前，不应再翻页
        self.assertEqual(task._scan_evolve_screen.call_count, 1)
        task.info_set.assert_any_call("已进化次数", "1")
        task.info_set.assert_any_call("结果未知次数", "0")

    def test_exception_still_publishes_accumulated_result(self):
        """审查回归(minor)：异常退出时也要发布已累计的请求/未知记录。

        进化不可逆，游戏可能已收到确认。即便扫描中抛异常，操作者也必须能看到
        至此的结果面板，而不是什么都没有。
        """
        task = self._ready_task()
        # 第一页正常完成 1 次，第二页抛异常。
        task._scan_evolve_screen = mock.Mock(side_effect=[EvolveResult(1, 1, 0), RuntimeError("boom")])
        task._read_page.side_effect = _page_seq(1, 2, 3, 3)  # 第一页成功翻页
        with self.assertRaises(RuntimeError):
            task._run_evolve()
        # 异常仍未吞掉第一页已累计的结果。
        task.info_set.assert_any_call("已进化次数", "1")
        task.info_set.assert_any_call("结果未知次数", "0")

    def test_inflight_request_survives_page_exception(self):
        """审查回归(minor)：确认已发出、整页尚未返回就抛异常，在途请求不能丢。

        旧实现只在 _scan_evolve_screen 正常返回后才把计数写入 accumulator，
        第一页若在动画等待中抛异常，finally 会报告全零。修复后确认点击成功
        即写入运行级记录，异常时由运行级记录兜底。
        """

        def send_then_fail(_settle):
            # 模拟 _evolve_detail：确认已发出(requested=1)，动画等待抛异常(unknown=1)。
            task._evo_bump(requested=1)
            task._evo_bump(unknown=1)
            raise RuntimeError("boom during animation")

        task = self._ready_task()
        task._scan_evolve_screen = mock.Mock(side_effect=send_then_fail)
        with self.assertRaises(RuntimeError):
            task._run_evolve()  # 第一页扫描即抛异常，尚未翻页
        # 页面累计为 0，但运行级记录保留了已发出的 1 次请求与 1 次未知。
        log_text = " ".join(str(c) for c in task.log_info.call_args_list)
        self.assertIn("已请求 1 次", log_text)
        self.assertIn("结果未知 1 次", log_text)
        task.info_set.assert_any_call("已进化次数", "0")
        task.info_set.assert_any_call("结果未知次数", "1")

    def test_animation_exception_records_request_and_unknown(self):
        """审查回归(P2)：确认后动画等待抛异常 -> 请求与未知各记 1，异常继续传播。"""
        task = _task()
        task._evo_aborted = False
        task._evo_run_stats = [EvolveResult(0, 0, 0)]
        available = _evo_icon_frame(True)
        task.next_frame = mock.Mock(return_value=available)
        task.is_loading_screen = mock.Mock(return_value=False)
        task.click_relative = mock.Mock()
        task.sleep = mock.Mock()
        task._evo_confirm_dialog = mock.Mock(return_value=True)
        task._evo_wait_animation = mock.Mock(side_effect=RuntimeError("boom"))
        with self.assertRaises(RuntimeError):
            task._evolve_detail(0.35)
        live = task._evo_run_stats[0]
        self.assertEqual(live.requested, 1)
        self.assertEqual(live.unknown, 1)

    def test_settle_wait_exception_still_records_request(self):
        """审查回归：确认点击被接受后 settle 等待抛异常，请求仍须计入统计。

        旧实现在 _evo_confirm_dialog 内 sleep(settle)，若此时抛异常，计数语句
        还没执行；修复后等待移到 _evolve_detail 计数之后、try 内，异常时
        requested=1 与 unknown=1 都保留。
        """
        task = _task()
        task._evo_aborted = False
        task._evo_run_stats = [EvolveResult(0, 0, 0)]
        task.next_frame = mock.Mock(return_value=_evo_icon_frame(True))
        task.is_loading_screen = mock.Mock(return_value=False)
        task.click_relative = mock.Mock()
        # 第一次 sleep(0.25) 是点图标后的短暂等待（计数前），放行；第二次是
        # _evolve_detail 计数之后的 settle 等待，抛异常模拟任务被停止。
        task.sleep = mock.Mock(side_effect=[None, RuntimeError("task stopped")])
        task._evo_wait_animation = mock.Mock(return_value=True)
        # 本用例只验证确认后 settle 异常仍计入请求；弹窗定位由 TestConfirmDialog 覆盖。
        task._evo_confirm_dialog = mock.Mock(return_value=True)
        with self.assertRaises(RuntimeError):
            task._evolve_detail(0.35)
        live = task._evo_run_stats[0]
        self.assertEqual(live.requested, 1)
        self.assertEqual(live.unknown, 1)

    def test_rejected_page_click_retries_not_misreported_as_last_page(self):
        """审查回归(P2)：翻页点击被拒时重试，不把"没翻动"误报成末页而漏扫。"""
        task = self._ready_task()
        # 翻页点击：第一次被拒(False)，重试成功(True)，第二次翻页再点(True)。
        task.click_relative = mock.Mock(side_effect=[False, True, True])
        task._scan_evolve_screen = mock.Mock(return_value=1)
        # 页码回读：第一次翻页 1->2 成功；第二次翻页前后都是 3（末页）。
        task._read_page.side_effect = _page_seq(1, 2, 3, 3)
        with mock.patch.object(task, "log_info"):
            task._run_evolve()
        # 点击被拒后重试成功，继续翻页扫了第二页（而不是第一页就误报末页停止）。
        self.assertGreaterEqual(task._scan_evolve_screen.call_count, 2)
        self.assertEqual(task.click_relative.call_count, 3)  # 拒绝1 + 重试1 + 第二页翻页1

    def test_all_page_clicks_rejected_does_not_claim_last_page(self):
        """审查回归(P2)：翻页点击始终被拒时报告"未完成"，不谎称末页。"""
        task = self._ready_task()
        task.click_relative = mock.Mock(return_value=False)
        with mock.patch.object(task, "log_info") as log_info:
            task._run_evolve()  # 点击全被拒，翻页前就停止，不读页码
        self.assertEqual(task._scan_evolve_screen.call_count, 1)  # 只扫了第一页
        self.assertFalse(any("最后一页" in str(c) for c in log_info.call_args_list))
        self.assertTrue(any("被拒绝" in str(c) for c in log_info.call_args_list))


class TestRunDispatch(unittest.TestCase):
    def test_dispatches_evolve_mode(self):
        task = _task()
        task.config_str = mock.Mock(
            side_effect=lambda k, d="": {
                WORK_MODE_KEY: MODE_EVOLVE,
            }.get(k, d)
        )
        task._run_evolve = mock.Mock()
        task.run()
        task._run_evolve.assert_called_once()

    def test_default_dispatches_attr(self):
        task = _task()
        task.config_str = mock.Mock(
            side_effect=lambda k, d="": {
                WORK_MODE_KEY: MODE_ATTR,
            }.get(k, d)
        )
        task._run_attr_lock = mock.Mock()
        task.run()
        task._run_attr_lock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
