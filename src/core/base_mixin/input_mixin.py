"""按键、鼠标位移、拖动与画面稳定判定。"""

from __future__ import annotations

import threading

import cv2
import numpy as np
from ok import Box

from src.core.base_mixin._typing import TaskMixinBase
from src.interaction.key import move_keys as send_move_keys
from src.interaction.mouse import (
    active_and_send_mouse_delta as send_mouse_delta,
)
from src.interaction.mouse import (
    move_to_target_once as move_to_target_once_impl,
)


class InputMixin(TaskMixinBase):
    """按键、鼠标位移、拖动与画面稳定判定。"""

    def safe_back(self, match=None, feature=None, box=None, time_out: float = 30, once_time_out: float = 2):
        """
        安全返回：持续点击返回直到找到指定目标（OCR文本或特征）。

        Args:
            match: 需要等待出现的 OCR 文本。
            feature: 需要等待出现的特征名。
            box: 识别范围。
            time_out: 总超时时间。
            once_time_out: 单次等待超时。

        Returns:
            bool: 是否成功找到目标。
        """
        if match is None and feature is None:
            self.log_warning("safe_back 被调用时 match 和 feature 都为空")
            return False

        start_time = self.active_time()

        while True:
            if self.active_time() - start_time > time_out:
                self.log_info(self.tr("safe_back 超时（{time_out}s），目标未出现").format(time_out=time_out))
                return False

            remaining = time_out - (self.active_time() - start_time)

            def target_visible():
                if match is not None and self.ocr(match=match, box=box):
                    return True
                return bool(feature is not None and self.find_one(feature, vertical_variance=0.05, horizontal_variance=0.05, box=box))

            if self.wait_until(
                target_visible,
                time_out=max(0.01, min(once_time_out, remaining)),
                raise_if_not_found=False,
            ):
                return True

            self.log_info("safe_back 观察超时，发送返回键")
            self.back()

    def click_at(
        self,
        x: int = -1,
        y: int = -1,
        alt: bool = False,
        activate: bool = False,
        after_sleep: float = 0,
    ):
        """统一点击入口，通过 pyautogui 在窗口指定位置点击。

        Args:
            x, y: 窗口客户区坐标（-1 表示窗口中心）。
            alt: True 时按住 Alt 再点击。
            activate: True 时先激活窗口到前台。
            after_sleep: 点击后等待时间。
        """
        import pyautogui

        from src.interaction.mouse import run_at_window_pos

        if activate:
            self.active_and_send_mouse_delta(0, 0, activate=True, only_activate=True)
            self.sleep(0.1)

        hwnd = self.get_game_hwnd()
        if x < 0 or y < 0:
            x = round(self.width * 0.5)
            y = round(self.height * 0.5)

        if alt:
            self.send_key_down("alt")
            self.sleep(0.5)
            run_at_window_pos(hwnd, pyautogui.click, x, y)
            self.send_key_up("alt")
        else:
            run_at_window_pos(hwnd, pyautogui.click, x, y)

        if after_sleep > 0:
            self.sleep(after_sleep)

    def click_at_box(self, box, relative_x=0.5, relative_y=0.5, alt=False, activate=True, after_sleep=0):
        """点击 Box 对象的指定相对位置。"""
        if isinstance(box, list):
            box = box[0]
        x, y = box.relative_with_variance(relative_x, relative_y)
        self.click_at(x, y, alt=alt, activate=activate, after_sleep=after_sleep)

    def wait_ui_stable(
        self,
        method="phash",
        threshold: int | float = 5,
        stable_time: float = 0.5,
        max_wait: float = 5,
        refresh_interval: float = 1,
        box: Box | tuple | list | None = None,
        ssim_threshold: float = 0.95,
    ):
        """
        等待指定区域在视觉上稳定下来。

        Args:
            method: 稳定性判断方法（phash/dhash/pixel/ssim）。
            threshold: 稳定阈值（phash/dhash 为汉明距离，pixel 为像素差异均值）。
            stable_time: 持续稳定时长。
            max_wait: 最长等待时间。
            refresh_interval: 帧刷新间隔。
            box: 需要监测的区域。
            ssim_threshold: SSIM 方法专用阈值（0-1 范围，默认 0.95）。

        Returns:
            bool: 稳定后返回 True，超时返回 False。

        Raises:
            ValueError: 当 method 不支持或 box 非法时抛出。
        """

        def parse_box(frame, box: Box | tuple | list | None):
            if box is None:
                return frame

            if isinstance(box, (tuple, list)):
                if len(box) == 4:
                    x, y, w, h = map(int, box)
                    return frame[y : y + h, x : x + w]
                raise ValueError("box must be None / (x,y,w,h) / object(x,y,width,height)")

            if hasattr(box, "x"):
                x = int(box.x)
                y = int(box.y)
                w = int(box.width)
                h = int(box.height)
                return frame[y : y + h, x : x + w]

            raise ValueError("box must be None / (x,y,w,h) / object(x,y,width,height)")

        last_frame = parse_box(self.next_frame(), box)
        stable_start = None
        last_hash: int | None = None
        if method in ("phash", "dhash"):
            from src.image.stability import hamming_distance, perceptual_hash

            last_hash = perceptual_hash(last_frame, method=method)

        for raw_frame in self.loop(max_wait, yield_frame=True, raise_if_time_out=False):
            current_frame = parse_box(raw_frame, box)

            if method in ("phash", "dhash"):
                h2 = perceptual_hash(current_frame, method=method)
                is_stable = last_hash is not None and hamming_distance(last_hash, h2) <= threshold
                last_hash = h2

            elif method == "pixel":
                if last_frame.shape != current_frame.shape:
                    is_stable = False
                else:
                    diff = cv2.absdiff(last_frame, current_frame)
                    is_stable = np.mean(diff) <= threshold

            elif method == "ssim":
                from src.image.stability import ssim_score

                if last_frame.shape != current_frame.shape:
                    is_stable = False
                else:
                    is_stable = ssim_score(last_frame, current_frame) >= ssim_threshold

            else:
                raise ValueError(f"Unknown method {method}")

            if is_stable:
                if stable_start is None:
                    stable_start = self.active_time()
                elif self.active_time() - stable_start >= stable_time:
                    return True
            else:
                stable_start = None

            last_frame = current_frame
            self.sleep(refresh_interval)

        return False

    def press_key(self, key: str, down_time: float = 0.02, after_sleep: float = 0, interval: int = -1):
        """
        按下指定的通用按键。

        Args:
            key: 按键名称。
            down_time: 按下时长。
            after_sleep: 释放后等待时间。
            interval: 按键间隔。

        Returns:
            Any: send_key 的返回值。
        """
        return self.send_key(key, interval=interval, down_time=down_time, after_sleep=after_sleep)

    def press_combat_key(self, key: str, down_time: float = 0.02, after_sleep: float = 0, interval: int = -1):
        """
        按下指定的战斗按键。

        Args:
            key: 按键名称。
            down_time: 按下时长。
            after_sleep: 释放后等待时间。
            interval: 按键间隔。

        Returns:
            Any: send_key 的返回值。
        """
        return self.send_key(key, interval=interval, down_time=down_time, after_sleep=after_sleep)

    def move_keys(self, keys, duration, need_back=False):
        """
        在窗口中持续按下移动键。

        Args:
            keys: 按键序列。
            duration: 持续时间。
            need_back: 结束后是否恢复窗口焦点。

        Returns:
            None
        """
        send_move_keys(self, keys, duration)

    def _dodge_with_direction(
        self, direction_key: str, pre_hold: float = 0.004, dodge_down_time: float = 0.003, after_sleep: float = 0.005
    ):
        """
        按指定方向执行闪避。

        Args:
            direction_key: 方向键。
            pre_hold: 闪避前预按时长。
            dodge_down_time: 闪避键按下时长。
            after_sleep: 闪避后等待时间。

        Returns:
            None
        """
        move_thread = threading.Thread(target=self.move_keys, args=(direction_key, pre_hold), daemon=True)
        move_thread.start()
        self.sleep(0.005)
        self.press_key("lshift", down_time=dodge_down_time)
        move_thread.join(timeout=max(pre_hold + 0.002, 0.05))
        if after_sleep > 0:
            self.sleep(after_sleep)

    def dodge_forward(self, pre_hold: float = 0.004, dodge_down_time: float = 0.003, after_sleep: float = 0.005):
        """
        向前闪避。

        Args:
            pre_hold: 闪避前预按时长。
            dodge_down_time: 闪避键按下时长。
            after_sleep: 闪避后等待时间。

        Returns:
            None
        """
        self._dodge_with_direction("w", pre_hold=pre_hold, dodge_down_time=dodge_down_time, after_sleep=after_sleep)

    def screen_center(self) -> tuple[int, int]:
        """
        返回当前屏幕中心点坐标。

        Returns:
            tuple[int, int]: 屏幕中心点坐标。
        """
        return int(self.width / 2), int(self.height / 2)

    def move_to_target_once(self, ocr_obj, max_step=100, min_step=20, slow_radius=200, deadzone=4):
        """
        移动一次以逼近 OCR 目标。

        Args:
            ocr_obj: OCR 目标对象。
            max_step: 最大步长。
            min_step: 最小步长。
            slow_radius: 减速半径。
            deadzone: 误差死区。

        Returns:
            Any: move_to_target_once_impl 的返回值。
        """
        scaled_max_step = self.scale_distance(max_step)
        scaled_min_step = min(scaled_max_step, self.scale_distance(min_step))
        scaled_slow_radius = self.scale_distance(slow_radius)
        scaled_deadzone = self.scale_distance(deadzone)
        return move_to_target_once_impl(
            self.get_game_hwnd(),
            ocr_obj,
            self.screen_center,
            max_step=scaled_max_step,
            min_step=scaled_min_step,
            slow_radius=scaled_slow_radius,
            deadzone=scaled_deadzone,
        )

    def active_and_send_mouse_delta(self, dx=1, dy=1, activate=True, only_activate=False, delay=0.02, steps=3) -> bool:
        """
        激活窗口后发送鼠标位移。

        Args:
            dx: 水平位移。
            dy: 垂直位移。
            activate: 是否激活窗口。
            only_activate: 是否只激活不移动。
            delay: 步进间隔延迟。
            steps: 步进次数。

        Returns:
            bool: 请求激活时窗口是否成功成为前台窗口；未请求激活时返回 True。
        """
        return send_mouse_delta(self.get_game_hwnd(), dx, dy, activate, only_activate, delay, steps)

    def click_with_alt(
        self,
        x: int | float | Box | list[Box] = -1,
        y: int | float = -1,
        move_back: bool = False,
        name: str | None = None,
        interval: int = -1,
        move: bool = True,
        down_time: float = 0.01,
        after_sleep: float = 0,
        key: str = "left",
    ):
        self.send_key_down("alt")
        try:
            self.sleep(0.5)
            self.click(
                x=x,
                y=y,
                move_back=move_back,
                name=name,
                interval=interval,
                move=move,
                down_time=down_time,
                after_sleep=after_sleep,
                key=key,
            )
        finally:
            self.send_key_up("alt")

