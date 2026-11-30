"""自动选选项任务单元测试。

覆盖判定链路：选项识别 -> 延迟倒计时 -> 点击 -> 去重 -> 状态重置。
所有用例都用 mock 的 ocr / click / active_time，不依赖真实截图与游戏窗口。
"""

import unittest
from unittest import mock

import numpy as np

from src.tasks.trigger.auto_dialog_task import AutoDialogTask


def _make_box(y: int, name: str):
    """构造一个只带 OCR 结果所需属性的假 Box（按 y 排序用）。"""
    box = mock.MagicMock()
    box.y = y
    box.x = 100
    box.name = name
    return box


def _build_task(options=None, config=None):
    """构造 AutoDialogTask，ocr 与 click 全部替换为 mock。"""
    executor = mock.MagicMock()
    executor.debug = False
    executor.frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    executor.pause_start = None
    executor.method.width = 1920
    executor.method.height = 1080
    executor.device_manager.supported_ratio = 16 / 9

    task = AutoDialogTask(executor, mock.MagicMock())
    task.out_of_ratio = mock.Mock(return_value=False)

    if config is not None:
        task.config = dict(config)

    state = {"now": 100.0, "options": list(options or [])}
    task.active_time = mock.Mock(side_effect=lambda: state["now"])
    task.ocr = mock.Mock(side_effect=lambda *a, **kw: state["options"])
    task.click = mock.Mock()
    # 默认视为「在剧情对话中」，闸门单独用例验证
    task._in_dialog = mock.Mock(return_value=True)
    return task, state


class TestAutoDialogTask(unittest.TestCase):
    """验证延迟选择、去重与状态重置。"""

    def test_no_options_does_nothing(self):
        """没有任何文字时不应点击，也不应记状态。"""
        task, _ = _build_task(options=[])
        task.run()
        task.click.assert_not_called()
        self.assertEqual(task._last_texts, ())

    def test_gate_blocks_outside_dialog(self):
        """底部没有对话框时，中部有文字也不动作（防止大世界 UI 被误判）。"""
        task, _ = _build_task(options=[_make_box(300, "狼嚎平原"), _make_box(360, "230m")])
        task._in_dialog = mock.Mock(return_value=False)
        task.run()
        task.click.assert_not_called()
        self.assertEqual(task._last_texts, ())

    def test_below_min_options_does_nothing(self):
        """只有一条文字（普通字幕）不算选项。"""
        task, _ = _build_task(options=[_make_box(300, "你好")])
        task.run()
        task.click.assert_not_called()

    def test_waits_for_delay_before_click(self):
        """选项刚出现时不能立刻点，要等够「选择延迟」。"""
        options = [_make_box(300, "选项甲"), _make_box(360, "选项乙")]
        task, state = _build_task(options=options, config={"选择延迟(秒)": 3.0, "选第几个": 1})

        task.run()  # t=100，开始倒计时
        task.click.assert_not_called()

        state["now"] = 101.5  # 过了 1.5 秒
        task.run()
        task.click.assert_not_called()

        state["now"] = 103.1  # 过了 3.1 秒
        task.run()
        task.click.assert_called_once()
        self.assertIs(task.click.call_args[0][0], options[0])

    def test_zero_delay_clicks_immediately(self):
        """延迟设为 0 时，第一个轮次就应点击。"""
        options = [_make_box(300, "选项甲"), _make_box(360, "选项乙")]
        task, _ = _build_task(options=options, config={"选择延迟(秒)": 0, "选第几个": 1})
        task.run()
        task.click.assert_called_once()

    def test_does_not_repeat_same_options(self):
        """同一组选项点过一次后，再次轮询不应重复点击。"""
        options = [_make_box(300, "选项甲"), _make_box(360, "选项乙")]
        task, state = _build_task(options=options, config={"选择延迟(秒)": 0, "选第几个": 1})

        task.run()
        task.click.assert_called_once()

        state["now"] = 110.0
        task.run()
        task.run()
        self.assertEqual(task.click.call_count, 1)

    def test_picks_configured_index(self):
        """「选第几个」= 2 时应点第二条。"""
        options = [
            _make_box(300, "选项甲"),
            _make_box(360, "选项乙"),
            _make_box(420, "选项丙"),
        ]
        task, _ = _build_task(options=options, config={"选择延迟(秒)": 0, "选第几个": 2})
        task.run()
        task.click.assert_called_once()
        self.assertIs(task.click.call_args[0][0], options[1])

    def test_resets_after_options_disappear(self):
        """选项消失后状态归零，新一组选项重新计时并可再点。"""
        first = [_make_box(300, "选项甲"), _make_box(360, "选项乙")]
        task, state = _build_task(options=first, config={"选择延迟(秒)": 0, "选第几个": 1})

        task.run()
        self.assertEqual(task.click.call_count, 1)

        state["options"] = []  # 选项消失
        state["now"] = 120.0
        task.run()
        self.assertEqual(task._last_texts, ())

        second = [_make_box(300, "选项丙"), _make_box(360, "选项丁")]
        state["options"] = second
        state["now"] = 130.0
        task.run()
        self.assertEqual(task.click.call_count, 2)

    def test_same_options_after_disappear_can_click_again(self):
        """选项消失后，文字完全相同的一组成员再次出现时仍应能点（回归）。"""
        task, state = _build_task(
            options=[_make_box(300, "是"), _make_box(360, "否")],
            config={"选择延迟(秒)": 0, "选第几个": 1},
        )

        task.run()
        self.assertEqual(task.click.call_count, 1)

        state["options"] = []  # 选项消失
        state["now"] = 110.0
        task.run()

        # 同样两个字的选项再次出现
        state["options"] = [_make_box(300, "是"), _make_box(360, "否")]
        state["now"] = 120.0
        task.run()
        self.assertEqual(task.click.call_count, 2)

    def test_partial_recognition_above_threshold_does_not_reclick(self):
        """三项点击后漏认一项（仍达阈值）不得当成换组重复点（回归）。"""
        three = [_make_box(300, "甲"), _make_box(360, "乙"), _make_box(420, "丙")]
        task, state = _build_task(options=list(three), config={"选择延迟(秒)": 0, "选第几个": 1})
        task.run()
        self.assertEqual(task.click.call_count, 1)

        # 漏掉「丙」，剩两项，仍达到「最少选项数」
        state["options"] = [_make_box(300, "甲"), _make_box(360, "乙")]
        state["now"] = 110.0
        task.run()
        self.assertEqual(task.click.call_count, 1, "子集不应触发重复点击")

        # 恢复三项
        state["options"] = [_make_box(300, "甲"), _make_box(360, "乙"), _make_box(420, "丙")]
        state["now"] = 120.0
        task.run()
        self.assertEqual(task.click.call_count, 1, "恢复后也不应重复点击")

        # 真正换组（出现全新文字）才允许再点
        state["options"] = [_make_box(300, "丁"), _make_box(360, "戊")]
        state["now"] = 130.0
        task.run()
        self.assertEqual(task.click.call_count, 2)

    def test_partial_ocr_result_keeps_picked_state(self):
        """OCR 只认出部分选项时不得当作消失，恢复后不能重复点（回归）。"""
        options = [_make_box(300, "是"), _make_box(360, "否")]
        task, state = _build_task(options=list(options), config={"选择延迟(秒)": 0, "选第几个": 1})
        task.run()
        self.assertEqual(task.click.call_count, 1)

        # 只认出一条（漏了「否」），数量不足但字还在
        state["options"] = [_make_box(300, "是")]
        state["now"] = 110.0
        task.run()
        self.assertEqual(task.click.call_count, 1)
        self.assertNotEqual(task._picked_texts, (), "部分识别不应清掉已点记录")

        # 恢复两条，同一组仍在屏幕上：不得再点
        state["options"] = [_make_box(300, "是"), _make_box(360, "否")]
        state["now"] = 120.0
        task.run()
        self.assertEqual(task.click.call_count, 1)

        # 真正一个字都没有之后，才允许重新点
        state["options"] = []
        state["now"] = 130.0
        task.run()
        state["options"] = [_make_box(300, "是"), _make_box(360, "否")]
        state["now"] = 140.0
        task.run()
        self.assertEqual(task.click.call_count, 2)

    def test_ocr_failure_keeps_picked_state(self):
        """点击后 OCR 异常不得清掉已点记录，恢复后不能重复点同一组（回归）。"""
        options = [_make_box(300, "是"), _make_box(360, "否")]
        task, state = _build_task(options=list(options), config={"选择延迟(秒)": 0, "选第几个": 1})
        task.run()
        self.assertEqual(task.click.call_count, 1)

        # OCR 抛异常：本轮应完全跳过，不当作选项消失
        task.ocr = mock.Mock(side_effect=RuntimeError("ocr boom"))
        state["now"] = 110.0
        task.run()
        self.assertEqual(task.click.call_count, 1)
        self.assertNotEqual(task._picked_texts, ())

        # OCR 恢复，同样这组选项还在屏幕上：不得再点
        task.ocr = mock.Mock(side_effect=lambda *a, **kw: state["options"])
        state["options"] = list(options)
        state["now"] = 120.0
        task.run()
        self.assertEqual(task.click.call_count, 1)

        # 真正消失后再出现，才允许再点一次
        state["options"] = []
        state["now"] = 130.0
        task.run()
        state["options"] = [_make_box(300, "是"), _make_box(360, "否")]
        state["now"] = 140.0
        task.run()
        self.assertEqual(task.click.call_count, 2)

    def test_same_options_after_direct_replacement_can_click_again(self):
        """A 组点过 → 被 C 组（与 A 同文字）直接替换，C 组仍应能点（回归）。"""
        task, state = _build_task(
            options=[_make_box(300, "是"), _make_box(360, "否")],
            config={"选择延迟(秒)": 0, "选第几个": 1},
        )
        task.run()
        self.assertEqual(task.click.call_count, 1)

        # B 组直接出现，中间没有「选项消失」阶段
        state["options"] = [_make_box(300, "甲"), _make_box(360, "乙")]
        state["now"] = 110.0
        task.run()
        self.assertEqual(task.click.call_count, 2)

        # C 组与 A 组文字完全相同，直接替换 B
        state["options"] = [_make_box(300, "是"), _make_box(360, "否")]
        state["now"] = 120.0
        task.run()
        self.assertEqual(task.click.call_count, 3)

    def test_new_options_restart_countdown(self):
        """换了一组选项要重新计时，不能沿用上一组的时间。"""
        first = [_make_box(300, "选项甲"), _make_box(360, "选项乙")]
        task, state = _build_task(options=first, config={"选择延迟(秒)": 5.0, "选第几个": 1})

        task.run()  # t=100 开始计时
        task.click.assert_not_called()

        second = [_make_box(300, "选项丙"), _make_box(360, "选项丁")]
        state["options"] = second
        state["now"] = 104.0  # 距第一组 4 秒，但距新组 0 秒
        task.run()
        task.click.assert_not_called()

        state["now"] = 109.1  # 新组出现 5.1 秒后
        task.run()
        task.click.assert_called_once()
        self.assertIs(task.click.call_args[0][0], second[0])


if __name__ == "__main__":
    unittest.main()
