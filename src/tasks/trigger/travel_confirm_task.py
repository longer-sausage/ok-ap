"""自动传送确认：追踪面板出现「前往」时点击，并自动确认传送提示。

流程：
1. 地图右侧追踪面板出现「前往」按钮 → 点击
   （要求同屏检测到「取消追踪」，避免误触其它界面的「前往」按钮）
2. 弹出「当前并未身处…是否传送至附近」提示 → 点击「确认」
"""

from ok import Logger, TriggerTask

import re

from src.core.base_game_task import BaseGameTask
from src.icons import Icons

logger = Logger.get_logger(__name__)

# 屏幕相对区域（比例，按画面自动缩放；1920x1080 标定后留了余量）
MESSAGE_BOX = (0.30, 0.40, 0.64, 0.48)       # 传送提示正文
CONFIRM_BOX = (0.53, 0.49, 0.76, 0.61)       # 提示框右下「确认」按钮
GO_BOX = (0.745, 0.885, 0.885, 0.97)            # 追踪面板「前往」按钮
CANCEL_TRACK_BOX = (0.87, 0.885, 1.00, 0.97)  # 追踪面板「取消追踪」按钮（锚点）

MESSAGE_KEYWORD = re.compile("传送至附近")
CONFIRM_TEXT = re.compile("确认")
GO_TEXT = re.compile("前往")
CANCEL_TRACK_TEXT = re.compile("取消追踪")


class TravelConfirmTask(BaseGameTask, TriggerTask):
    """追踪面板「前往」与传送确认框的自动点击。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = self.tr("自动传送确认")
        self.description = self.tr("检测到追踪面板「前往」时点击，并自动确认传送提示。")
        self.icon = Icons.Trigger
        self.trigger_interval = 0.2

    def _ocr(self, frame, box, match):
        return self.ocr(box=self.box_of_screen(*box), match=match, frame=frame)

    def run(self):
        frame = self.executor.nullable_frame()
        if frame is None:
            return

        # 1) 传送确认框优先处理
        if self._ocr(frame, MESSAGE_BOX, MESSAGE_KEYWORD):
            confirms = self._ocr(frame, CONFIRM_BOX, CONFIRM_TEXT)
            if confirms:
                logger.info("检测到传送提示，点击确认")
                self.click(confirms[0])
                return
            logger.info("检测到传送提示，但未找到确认按钮")

        # 2) 同屏有「取消追踪」时才认为存在「前往」按钮，避免误触其它界面
        if self._ocr(frame, CANCEL_TRACK_BOX, CANCEL_TRACK_TEXT):
            goes = self._ocr(frame, GO_BOX, GO_TEXT)
            if goes:
                logger.info("检测到追踪面板，点击前往")
                self.click(goes[0])
