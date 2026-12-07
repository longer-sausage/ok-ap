"""按键、鼠标位移、拖动与画面稳定判定。"""

from __future__ import annotations

import cv2
import numpy as np
from ok import Box

from src.core.base_mixin._typing import TaskMixinBase
from src.interaction.mouse import (
    active_and_send_mouse_delta as send_mouse_delta,
)
from src.interaction.mouse import (
    smooth_drag,
)


class InputMixin(TaskMixinBase):
    """按键与鼠标输入，以及基于画面的稳定判定。"""

    def smooth_drag(self, start, end, duration=0.12):
        smooth_drag(
            self.get_game_hwnd(),
            self.normalize_pos(start),
            self.normalize_pos(end),
            duration,
        )

    # ── 全局点击 ───────────────────────────────────────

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

            if hasattr(box, "x"):
                x = int(box.x)
                y = int(box.y)
                w = int(box.width)
                h = int(box.height)
                return frame[y : y + h, x : x + w]

            if isinstance(box, (tuple, list)):
                if len(box) == 4:
                    x, y, w, h = map(int, box)
                    return frame[y : y + h, x : x + w]
                raise ValueError("box must be None / (x,y,w,h) / object(x,y,width,height)")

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

    # ── 按键 / 移动 ────────────────────────────────────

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

    def screen_center(self) -> tuple[int, int]:
        """
        返回当前屏幕中心点坐标。

        Returns:
            tuple[int, int]: 屏幕中心点坐标。
        """
        return int(self.width / 2), int(self.height / 2)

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
