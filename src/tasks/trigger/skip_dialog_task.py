import time

import cv2
import numpy as np
from ok import Logger, TriggerTask

from src.core.base_game_task import BaseGameTask
from src.data.feature_list import FeatureList
from src.icons import Icons
from src.image.button_detector import ButtonThresholds

logger = Logger.get_logger(__name__)

# 选项整行居中，文案长度会改变复选框的横坐标。两侧留出完整模板和缩放取整的余量。
REMEMBER_BOX = (0.36, 0.497, 0.48, 0.53)
CONFIRM_BOX = (0.5755, 0.5935, 0.5979, 0.6352)
SKIP_PROMPT_BOX = (0.27, 0.443, 0.73, 0.502)

TUTORIAL_CLOSE_BOX = (0.4120, 0.7741, 0.5854, 0.8231)
TUTORIAL_CLOSE_BUTTON = ButtonThresholds.for_button(
    text_hsv=((0, 0, 200), (180, 25, 255)),
    backdrop_hsv=((84, 40, 34), (96, 68, 52)),
    name="tutorial_close",
    min_backdrop_ratio=0.75,
)

# 奇波进化动画：右上角有固定位置的「跳过」按钮。背景会随奇波属性变色（紫/红/蓝/绿等），
# 按钮本体又是半透明图标，白色像素特征不稳定，因此按与颜色无关的场景特征判断：
# 高饱和像素占比 + 色相集中度。普通游戏画面颜色分散、含大量低饱和区域，两条都达不到。
EVOLVE_SKIP_BOX = (0.95, 0.01, 1.00, 0.08)
EVOLVE_SAMPLE_STEP = 8
EVOLVE_SAT_MIN = 90
EVOLVE_VAL_MIN = 60
EVOLVE_SAT_RATIO_MIN = 0.70
EVOLVE_HUE_BINS = 36
EVOLVE_HUE_PAIR_RATIO_MIN = 0.75
EVOLVE_CLICK_COOLDOWN = 2.0
# 叠叠乐等对局画面也能满足全屏颜色判据（实测高饱和 0.75 / 色相集中 0.77），
# 所以还要确认右上角确实有白色的「跳过」图标（进化动画实测约 0.009）。
EVOLVE_SKIP_WHITE_MIN = 0.003


class SkipDialogTask(BaseGameTask, TriggerTask):
    """跳过剧情触发式任务：自动点击跳过对话框、确认按钮、教程引导和奇波进化动画的跳过按钮。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "跳剧情"
        self.description = "跳过剧情触发式任务：自动点击跳过对话框和确认按钮。"
        self.icon = Icons.Trigger
        self._last_evolve_click = 0.0

    def _find_tutorial_close(self, frame=None):
        if frame is None:
            frame = getattr(getattr(self, "executor", None), "frame", None)
        if frame is None:
            return None
        return self.find_button(
            self.box_of_screen(*TUTORIAL_CLOSE_BOX),
            frame=frame,
            name="tutorial_close",
            thresholds=TUTORIAL_CLOSE_BUTTON,
        )

    def _skip_popup_target(self, frame):
        """只在同一帧看见已勾选图标和确认按钮时才返回确认按钮。"""
        confirm = self.find_one(FeatureList.confirm_button_2, box=self.box_of_screen(*CONFIRM_BOX), frame=frame)
        if not confirm:
            return None
        checkbox = self.find_one(
            [FeatureList.dialog_remember_uncheck, FeatureList.dialog_remember_check],
            box=self.box_of_screen(*REMEMBER_BOX),
            frame=frame,
        )
        if checkbox and checkbox.name == FeatureList.dialog_remember_check:
            return confirm
        return checkbox

    def _is_open_skip_popup(self, frame):
        # 单独接手已打开的弹窗时，通用的确认按钮和复选框不足以区分其他操作。
        if not self._skip_popup_target(frame):
            return False
        prompts = self.lang.skip_dialog.matchers_for_all_locales("skip_story_prompt")
        return bool(prompts and self.ocr(box=self.box_of_screen(*SKIP_PROMPT_BOX), match=prompts, frame=frame))

    def handle_dialog(self):
        time = self.active_time()
        for frame in self.loop(5, raise_if_time_out=False):
            # 优先处理 Skip
            if skip_dialog := self.find_one(FeatureList.skip_dialog, frame=frame):
                self.click(skip_dialog)
                time = self.active_time()
                continue

            if target := self._skip_popup_target(frame):
                self.click(target)
                self.sleep(0.5)
                time = self.active_time()
                continue

            if confirm := self.find_skip_story_button(frame=frame):
                self.click(confirm)
                time = self.active_time()
                continue

            if self.active_time() - time >= 1:
                break

    def handle_tutorial(self):
        while True:
            clicked = False
            for frame in self.loop(5, raise_if_time_out=False):
                if close_btn := self._find_tutorial_close(frame=frame):
                    self.click(close_btn)
                    clicked = True
                    break

                if feat := self.find_one(FeatureList.tutorial_arrow_right):
                    self.click(feat)
                    clicked = True
                    break

                self.sleep(0.05)

            if not clicked:
                break

    @staticmethod
    def _is_evolve_scene(frame) -> bool:
        """颜色无关的进化动画判断：高饱和 + 色相集中。"""
        sample = frame[::EVOLVE_SAMPLE_STEP, ::EVOLVE_SAMPLE_STEP, :3]
        if sample.size == 0:
            return False
        hsv = cv2.cvtColor(sample, cv2.COLOR_BGR2HSV)
        sat = hsv[:, :, 1].astype(np.int32)
        val = hsv[:, :, 2].astype(np.int32)
        mask = (sat > EVOLVE_SAT_MIN) & (val > EVOLVE_VAL_MIN)
        total = mask.size
        if total == 0:
            return False
        selected = int(mask.sum())
        if selected / total < EVOLVE_SAT_RATIO_MIN:
            return False
        hues = hsv[:, :, 0][mask].astype(np.int32)
        # OpenCV 色相范围 0..179，按桶统计；相邻两桶之和更抗桶边界抖动
        bins = np.bincount((hues * EVOLVE_HUE_BINS) // 180, minlength=EVOLVE_HUE_BINS)
        pair = bins + np.roll(bins, -1)
        return float(pair.max()) / float(selected) >= EVOLVE_HUE_PAIR_RATIO_MIN

    @staticmethod
    def _has_evolve_skip_icon(frame) -> bool:
        """右上角「跳过」图标的白色校验：按钮是白色圆环箭头，普通画面该区域通常没有白色。"""
        height, width = frame.shape[:2]
        x1, y1 = int(EVOLVE_SKIP_BOX[0] * width), int(EVOLVE_SKIP_BOX[1] * height)
        x2, y2 = int(EVOLVE_SKIP_BOX[2] * width), int(EVOLVE_SKIP_BOX[3] * height)
        crop = frame[y1:y2, x1:x2, :3]
        if crop.size == 0:
            return False
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        white = (hsv[:, :, 2] >= 200) & (hsv[:, :, 1] <= 60)
        return float(white.mean()) >= EVOLVE_SKIP_WHITE_MIN

    def _try_evolve_skip(self, frame) -> bool:
        now = time.monotonic()
        if now - self._last_evolve_click < EVOLVE_CLICK_COOLDOWN:
            return False
        if not self._is_evolve_scene(frame):
            return False
        if not self._has_evolve_skip_icon(frame):
            return False
        logger.info("检测到进化动画，点击跳过按钮")
        # click 的第一个参数只接受 int / Box / List[Box]，传元组会抛 TypeError
        self.click(self.box_of_screen(*EVOLVE_SKIP_BOX))
        self._last_evolve_click = now
        return True

    def run(self):
        frame = self.frame
        if self.find_one(FeatureList.skip_dialog, frame=frame) or self._is_open_skip_popup(frame):
            logger.info("检测到跳过对话框，开始处理")
            self.handle_dialog()
            return

        if self.find_one(FeatureList.tutorial_arrow_right) or self._find_tutorial_close():
            logger.info("检测到教程，开始处理")
            self.handle_tutorial()
            return

        if self._try_evolve_skip(frame):
            return
