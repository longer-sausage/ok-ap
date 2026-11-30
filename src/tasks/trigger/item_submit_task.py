"""自动提交任务物品：任务物品提交界面出现「提交」按钮时自动点击。

右侧面板的物品数量与种类不固定，因此不使用模板图或格子数量判断，
只检测右下角的「提交」按钮文本（区域限定 + OCR），点击一次即可完成提交。
"""

from ok import Logger, TriggerTask

import re

from src.core.base_game_task import BaseGameTask
from src.icons import Icons

logger = Logger.get_logger(__name__)

# 右下角「提交」按钮的屏幕相对区域（比例，按画面自动缩放）
SUBMIT_BOX = (0.70, 0.80, 0.96, 0.90)
SUBMIT_TEXT = re.compile("提交")


class ItemSubmitTask(BaseGameTask, TriggerTask):
    """检测到任务物品提交界面的「提交」按钮时自动点击。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = self.tr("自动提交物品")
        self.description = self.tr("检测到任务物品提交界面时自动点击「提交」。")
        self.icon = Icons.Trigger
        self.trigger_interval = 0.3

    def run(self):
        frame = self.executor.nullable_frame()
        if frame is None:
            return
        submits = self.ocr(
            box=self.box_of_screen(*SUBMIT_BOX),
            match=SUBMIT_TEXT,
            frame=frame,
        )
        if not submits:
            return
        logger.info("检测到物品提交按钮，点击提交")
        self.click(submits[0])
