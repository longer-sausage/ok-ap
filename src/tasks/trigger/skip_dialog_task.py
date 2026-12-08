from threading import Lock
from time import monotonic

import win32con
from ok import Logger, TriggerTask
from pynput import mouse

from src.core.base_game_task import BaseGameTask
from src.data.feature_list import FeatureList
from src.icons import Icons
from src.image.button_detector import ButtonThresholds
from src.tasks.onetime.home_hatch_task import (
    HATCH_CLAIM_AREA,
    HATCH_RESULT_TIMEOUT,
    dismiss_hatch_result,
    wait_hatch_station,
)

logger = Logger.get_logger(__name__)

# 选项整行居中，文案长度会改变复选框的横坐标。两侧留出完整模板和缩放取整的余量。
REMEMBER_BOX = (0.36, 0.497, 0.48, 0.53)
CONFIRM_BOX = (0.5755, 0.5935, 0.5979, 0.6352)
SKIP_PROMPT_BOX = (0.27, 0.443, 0.73, 0.502)

HATCH_ASSIST = "半自动领取孵化结果"
HATCH_READY_MAX_AGE = 1.0
MOUSE_INJECTED = 0x03  # LLMHF_INJECTED | LLMHF_LOWER_IL_INJECTED

TUTORIAL_CLOSE_BOX = (0.4120, 0.7741, 0.5854, 0.8231)
TUTORIAL_CLOSE_BUTTON = ButtonThresholds.for_button(
    text_hsv=((0, 0, 200), (180, 25, 255)),
    backdrop_hsv=((84, 40, 34), (96, 68, 52)),
    name="tutorial_close",
    min_backdrop_ratio=0.75,
)


class SkipDialogTask(BaseGameTask, TriggerTask):
    """跳过剧情触发式任务：自动点击跳过对话框和确认按钮。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "跳剧情"
        self.description = "跳过剧情触发式任务：自动点击跳过对话框和确认按钮。"
        self.icon = Icons.Trigger
        self.default_config[HATCH_ASSIST] = False
        self.config_description[HATCH_ASSIST] = "手动领取孵好的蛋后，只关闭本次领取结果页。"
        self._hatch_lock = Lock()
        self._hatch_mouse = None
        self._hatch_ready = None
        self._hatch_request = None

    def _hatch_assist_enabled(self) -> bool:
        return self.config is not None and self.config.get(HATCH_ASSIST) is True

    def _on_hatch_mouse(self, msg, data):
        # 不拦截输入，不在监听线程上抓帧或点击。
        if msg == win32con.WM_LBUTTONDOWN and not (data.flags & MOUSE_INJECTED):
            with self._hatch_lock:
                if self._hatch_ready and self._hatch_request is None:
                    hwnd, seen_at = self._hatch_ready
                    now = monotonic()
                    if now - seen_at <= HATCH_READY_MAX_AGE and self.can_input_in_foreground(hwnd):
                        self._hatch_ready = None
                        self._hatch_request = (hwnd, now + HATCH_RESULT_TIMEOUT)
        return False

    def _stop_hatch_mouse(self):
        with self._hatch_lock:
            listener = self._hatch_mouse
            self._hatch_mouse = self._hatch_ready = self._hatch_request = None
        if listener is not None:
            listener.stop()

    def disable(self):
        super().disable()
        self._stop_hatch_mouse()

    def on_destroy(self):
        self._stop_hatch_mouse()
        super().on_destroy()

    def _handle_manual_hatch(self, frame) -> bool:
        if not self._hatch_assist_enabled():
            if self._hatch_mouse is not None:
                self._stop_hatch_mouse()
            return False
        hwnd = getattr(self.hwnd, "hwnd", None)
        if frame is None or not self.can_input_in_foreground(hwnd):
            with self._hatch_lock:
                self._hatch_ready = self._hatch_request = None
            return False
        with self._hatch_lock:
            if self._hatch_mouse is None:
                self._hatch_mouse = mouse.Listener(win32_event_filter=self._on_hatch_mouse)
                self._hatch_mouse.start()
            now = monotonic()
            pending = self._hatch_request
            if pending and (pending[0] != hwnd or now > pending[1]):
                pending = self._hatch_request = None
        if pending:
            if self.find_one(FeatureList.home_hatch_result, frame=frame):
                with self._hatch_lock:
                    if self._hatch_request is not pending:
                        return False
                    self._hatch_request = None
                if self._hatch_assist_enabled() and self.can_input_in_foreground(hwnd):
                    logger.info("孵化领取：手动点击后检测到结果页，关闭本次结果")
                    self._close_manual_hatch_result(hwnd)
            return True

        ready = self.find_one(
            FeatureList.home_hatch_collect, box=self.box_of_screen(*HATCH_CLAIM_AREA), frame=frame,
        )
        with self._hatch_lock:
            if self._hatch_mouse is not None and self._hatch_request is None:
                self._hatch_ready = (hwnd, now) if ready else None
            return self._hatch_request is not None

    def _close_manual_hatch_result(self, hwnd):
        clicked = False

        def dismiss_once():
            nonlocal clicked
            if clicked or not self._hatch_assist_enabled() or not self.can_input_in_foreground(hwnd):
                self.sleep(0.1)
                return
            clicked = dismiss_hatch_result(self)

        wait_hatch_station(self, dismiss_once, raise_if_not_found=False)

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

    def run(self):
        frame = self.frame
        if self._handle_manual_hatch(frame):
            return
        if self.find_one(FeatureList.skip_dialog, frame=frame) or self._is_open_skip_popup(frame):
            logger.info("检测到跳过对话框，开始处理")
            self.handle_dialog()
            return

        if self.find_one(FeatureList.tutorial_arrow_right) or self._find_tutorial_close():
            logger.info("检测到教程，开始处理")
            self.handle_tutorial()
            return
