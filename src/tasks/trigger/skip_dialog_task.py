import time

import cv2
import numpy as np
from ok import Logger, TriggerTask

from src.core.base_game_task import BaseGameTask
from src.data.feature_list import FeatureList
from src.icons import Icons
from src.image.button_detector import ButtonThresholds

logger = Logger.get_logger(__name__)

# ---------------------------------------------------------------------------
# 跳过对话框 / 通用确认弹窗
# ---------------------------------------------------------------------------
# 选项整行居中，文案长度会改变复选框的横坐标。两侧留出完整模板和缩放取整的余量。
REMEMBER_BOX = (0.36, 0.497, 0.48, 0.53)
CONFIRM_BOX = (0.5755, 0.5935, 0.5979, 0.6352)
SKIP_PROMPT_BOX = (0.27, 0.443, 0.73, 0.502)

# 通用「提示」弹窗的按钮栏。这类弹窗是同一个组件：白色面板固定 960x260 且以屏幕
# 中心居中（三张实拍弹窗的面板中心分别为 0.5000/0.5009、0.4987/0.5116），确认按钮
# 固定贴在面板底边、横向约 0.672 处。因此以面板为基准取「面板横向整宽 + 底部 30%」
# 再加 3% 余量。实测三张弹窗得分 0.91~1.00 全部命中；59 张非弹窗截图无一误报。
CONFIRM_BUTTON_BAND = (0.22, 0.518, 0.78, 0.65)
REMEMBER_CHECKBOX_BAND = (0.435, 0.482, 0.495, 0.545)
CONFIRM_BUTTON_TEMPLATES = (FeatureList.confirm_button_2, FeatureList.confirm_button_3)
CONFIRM_THRESHOLD = 0.8

# ---------------------------------------------------------------------------
# 教程指引
# ---------------------------------------------------------------------------
TUTORIAL_CLOSE_BOX = (0.4120, 0.7741, 0.5854, 0.8231)
TUTORIAL_CLOSE_BUTTON = ButtonThresholds.for_button(
    text_hsv=((0, 0, 200), (180, 25, 255)),
    backdrop_hsv=((84, 40, 34), (96, 68, 52)),
    name="tutorial_close",
    min_backdrop_ratio=0.75,
)

# ---------------------------------------------------------------------------
# 奇波进化动画跳过
# ---------------------------------------------------------------------------
# 右上角「跳过」按钮：背景随奇波属性变色（紫/红/蓝/绿等），按钮是半透明图标，
# 不能用固定颜色匹配。用两个与颜色无关的场景特征：高饱和像素占比 + 色相集中度。
# 普通游戏画面颜色分散、含大量低饱和区域，两条都达不到。
EVOLVE_SKIP_BOX = (0.95, 0.01, 1.00, 0.08)
EVOLVE_SAMPLE_STEP = 8
EVOLVE_SAT_MIN = 90
EVOLVE_VAL_MIN = 60
# 紫色进化动画实测：高饱和 0.986 / 相邻色相桶 0.998；
# 叠叠乐对局画面约 0.75 / 0.77。阈值取 0.80 可挡住后者，同时保留足够余量。
EVOLVE_SAT_RATIO_MIN = 0.80
EVOLVE_HUE_BINS = 36
EVOLVE_HUE_PAIR_RATIO_MIN = 0.80
# 进化动画右上角白色占比实测约 0.009；只作为「按钮确实存在」的最低校验。
EVOLVE_SKIP_WHITE_MIN = 0.006
# 连续两帧命中才点击，避免单帧抖动导致误触。
EVOLVE_CONFIRM_FRAMES = 2
EVOLVE_CLICK_COOLDOWN = 2.0

# ---------------------------------------------------------------------------
# 任务物品提交（深灰圆角底 + 白色文字，框取内缩区域避开圆角露出的背景）
# ---------------------------------------------------------------------------
TASK_ITEM_SUBMIT_BOX = (0.7240, 0.8241, 0.9375, 0.8657)
TASK_ITEM_SUBMIT_BUTTON = ButtonThresholds.for_dark_button(box_name="task_item_submit")

# ---------------------------------------------------------------------------
# 地图追踪：前往 + 传送确认（比例坐标，按画面自动缩放）
# ---------------------------------------------------------------------------
TRAVEL_MESSAGE_BOX = (0.30, 0.40, 0.64, 0.48)
TRAVEL_CONFIRM_BOX = (0.53, 0.49, 0.76, 0.61)
TRAVEL_GO_BOX = (0.745, 0.885, 0.885, 0.97)
CANCEL_TRACK_BOX = (0.87, 0.885, 1.00, 0.97)
# 地图相关 OCR 文本走 assets/lang/skip_dialog.json，正则做包含匹配。


class SkipDialogTask(BaseGameTask, TriggerTask):
    """跳剧情触发式任务：跳过对话框、教程引导、奇波进化动画，并代点确认/提交/传送。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "跳剧情"
        self.description = (
            "自动跳过剧情对话框、教程引导和奇波进化动画；"
            "并可确认系统提示、提交任务物品、确认地图传送。"
        )
        self.icon = Icons.Trigger
        self.default_config.update({"确认提示弹窗": False})
        self.config_description["确认提示弹窗"] = (
            "识别到带「取消 / 确认」按钮的系统提示框时自动点击确认；弹窗上有「本次登录不再提示」时一并勾选。"
        )
        self._last_evolve_click = 0.0
        self._evolve_hits = 0

    def _switch_on(self, key: str) -> bool:
        """读取布尔开关；config 尚未加载时回落到 default_config。"""
        value = self.config.get(key) if self.config is not None else None
        if value is None:
            value = self.default_config.get(key)
        return value is True

    # ---------------- 通用确认弹窗 ----------------
    def _confirm_popup_button(self, frame):
        """在按钮栏内匹配确认按钮模板，返回命中位置或 None。"""
        band = self.box_of_screen(*CONFIRM_BUTTON_BAND)
        for feature in CONFIRM_BUTTON_TEMPLATES:
            if hit := self.find_one(feature, box=band, frame=frame, threshold=CONFIRM_THRESHOLD):
                return hit
        return None

    def _remember_checkbox(self, frame):
        """只在「未勾选」时返回复选框位置；已勾选或找不到时返回 None。"""
        band = self.box_of_screen(*REMEMBER_CHECKBOX_BAND)
        if self.find_one(FeatureList.dialog_remember_check, box=band, frame=frame):
            return None
        return self.find_one(FeatureList.dialog_remember_uncheck, box=band, frame=frame)

    def handle_confirm_popup(self) -> bool:
        """处理系统提示弹窗：能勾就勾「本次登录不再提示」，然后点确认。

        只认按钮外观，不读弹窗文字，因此孵化消耗、微粒溢出、邮件已领完等
        各种提示框都由同一段逻辑处理。
        """
        frame = self.frame
        if frame is None:
            return False
        confirm = self._confirm_popup_button(frame)
        if confirm is None:
            return False
        if checkbox := self._remember_checkbox(frame):
            self.click(checkbox, after_sleep=0.2)
        logger.info("检测到提示弹窗，点击确认")
        self.click(confirm)
        return True

    # ---------------- 教程 ----------------
    def _find_tutorial_close(self, frame=None):
        if frame is None:
            frame = getattr(getattr(self, "executor", None), "frame", None)
        if frame is None:
            frame = self.frame
        if frame is None:
            return None
        return self.find_button(
            self.box_of_screen(*TUTORIAL_CLOSE_BOX),
            frame=frame,
            name="tutorial_close",
            thresholds=TUTORIAL_CLOSE_BUTTON,
        )

    # ---------------- 跳过对话框 ----------------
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

    # ---------------- 奇波进化动画跳过 ----------------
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
        if frame is None:
            return False
        now = time.monotonic()
        if now - self._last_evolve_click < EVOLVE_CLICK_COOLDOWN:
            return False
        # 先查右上角小区域（便宜），绝大多数普通画面在这里就返回，避免每帧全屏 HSV。
        if not self._has_evolve_skip_icon(frame) or not self._is_evolve_scene(frame):
            self._evolve_hits = 0
            return False
        self._evolve_hits += 1
        if self._evolve_hits < EVOLVE_CONFIRM_FRAMES:
            return False
        self._evolve_hits = 0
        logger.info("检测到进化动画，点击跳过按钮")
        # click 的第一个参数只接受 int / Box / List[Box]，传元组会抛 TypeError
        self.click(self.box_of_screen(*EVOLVE_SKIP_BOX))
        self._last_evolve_click = now
        return True

    # ---------------- 任务物品提交 ----------------
    def _try_item_submit(self, frame) -> bool:
        """右下角「提交」按钮：深灰圆角底 + 白色文字，用 find_button 而非 OCR。"""
        if frame is None:
            return False
        button = self.find_button(
            self.box_of_screen(*TASK_ITEM_SUBMIT_BOX),
            frame=frame,
            name="task_item_submit",
            thresholds=TASK_ITEM_SUBMIT_BUTTON,
        )
        if not button:
            return False
        logger.info("检测到任务物品提交按钮，点击提交")
        self.click(button)
        self.sleep(0.5)
        return True

    # ---------------- 地图追踪：前往 + 传送确认 ----------------
    def _try_travel_confirm(self, frame) -> bool:
        """追踪面板「前往」→ 传送提示「确认」，两步都做同屏锚点校验防误触。"""
        if frame is None:
            return False

        # 传送确认框优先：提示正文出现时，才在提示框内找「确认」。
        message = self.lang.skip_dialog.matchers_for_all_locales("travel_message")
        if message and self.ocr(box=self.box_of_screen(*TRAVEL_MESSAGE_BOX), match=message, frame=frame):
            confirms = self.ocr(
                box=self.box_of_screen(*TRAVEL_CONFIRM_BOX),
                match=self.lang.skip_dialog.matchers_for_all_locales("travel_confirm"),
                frame=frame,
            )
            if confirms:
                logger.info("检测到传送提示，点击确认")
                self.click(confirms[0])
                return True
            logger.info("检测到传送提示，但未找到确认按钮")
            return False

        # 同屏有「取消追踪」才认为存在追踪面板，避免误触其它界面的「前往」。
        cancel = self.lang.skip_dialog.matchers_for_all_locales("cancel_track")
        if cancel and self.ocr(box=self.box_of_screen(*CANCEL_TRACK_BOX), match=cancel, frame=frame):
            goes = self.ocr(
                box=self.box_of_screen(*TRAVEL_GO_BOX),
                match=self.lang.skip_dialog.matchers_for_all_locales("travel_go"),
                frame=frame,
            )
            if goes:
                logger.info("检测到追踪面板，点击前往")
                self.click(goes[0])
                return True
        return False

    def run(self):
        frame = self.frame
        if frame is None:
            self._evolve_hits = 0
            return

        # 强特征优先：剧情跳过 / 教程各有专属模板，先让它们处理自己的画面。
        if self.find_one(FeatureList.skip_dialog, frame=frame) or self._is_open_skip_popup(frame):
            self._evolve_hits = 0
            logger.info("检测到跳过对话框，开始处理")
            self.handle_dialog()
            return

        if self.find_one(FeatureList.tutorial_arrow_right) or self._find_tutorial_close(frame):
            self._evolve_hits = 0
            logger.info("检测到教程，开始处理")
            self.handle_tutorial()
            return

        # 传送确认框优先于通用确认弹窗，避免「确认」被通用弹窗逻辑抢先点掉。
        if self._try_travel_confirm(frame):
            self._evolve_hits = 0
            return

        if self._try_item_submit(frame):
            self._evolve_hits = 0
            return

        if self._try_evolve_skip(frame):
            return

        # 放在最后：以上功能各有更强的特征，通用确认弹窗兜底。
        if self._switch_on("确认提示弹窗") and self.handle_confirm_popup():
            self._evolve_hits = 0
