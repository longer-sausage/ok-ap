"""分辨率校验、缩放系数与按分辨率选择模板资源。"""

from __future__ import annotations

import time

from src.config import config as app_config
from src.core.base_mixin._typing import TaskMixinBase
from src.data.feature_list import FeatureList as fL

feature_values = [f.value for f in fL]


class ResolutionMixin(TaskMixinBase):
    """分辨率校验、缩放系数与按分辨率选择模板资源。"""

    BASE_WIDTH = 1920

    BASE_HEIGHT = 1080

    RESOLUTION_STABLE_SECONDS = 2.0

    RESOLUTION_STABLE_TIMEOUT = 6.0

    RESOLUTION_STABLE_INTERVAL = 0.1

    _resolution_warned = False

    def _wait_for_stable_resolution(self):
        """等待捕获帧尺寸稳定，避免启动阶段的中间帧触发误报。"""
        next_frame = getattr(self, "next_frame", None)
        if not callable(next_frame):
            width = getattr(self, "width", self.BASE_WIDTH) or self.BASE_WIDTH
            height = getattr(self, "height", self.BASE_HEIGHT) or self.BASE_HEIGHT
            return int(width), int(height)

        deadline = time.monotonic() + self.RESOLUTION_STABLE_TIMEOUT
        last_resolution = None
        stable_since = None
        resolution = None

        while time.monotonic() < deadline:
            try:
                frame = next_frame()
                if frame is not None and getattr(frame, "ndim", 0) >= 2:
                    resolution = (int(frame.shape[1]), int(frame.shape[0]))
            except Exception:
                pass

            if resolution is None:
                width = getattr(self, "width", self.BASE_WIDTH) or self.BASE_WIDTH
                height = getattr(self, "height", self.BASE_HEIGHT) or self.BASE_HEIGHT
                resolution = (int(width), int(height))

            now = time.monotonic()
            if resolution != last_resolution:
                last_resolution = resolution
                stable_since = now
            elif stable_since is not None and now - stable_since >= self.RESOLUTION_STABLE_SECONDS:
                return resolution

            time.sleep(self.RESOLUTION_STABLE_INTERVAL)

        return resolution or (self.BASE_WIDTH, self.BASE_HEIGHT)

    def check_resolution(self):
        if ResolutionMixin._resolution_warned:
            return
        width, height = self._wait_for_stable_resolution()
        min_size = app_config.get("supported_resolution", {}).get("min_size", (1920, 1080))
        min_w, min_h = min_size
        if width < min_w or height < min_h:
            self.log_info(
                f"当前分辨率 {width}x{height} 低于要求最小值 {min_w}x{min_h}（1080P），不保证正常运行", notify=True
            )
        ResolutionMixin._resolution_warned = True

    def resolution_scale(self) -> float:
        """
        返回当前分辨率相对于基准分辨率的缩放系数。

        Returns:
            float: 当前窗口分辨率相对于基准分辨率的缩放比例。
        """
        width = getattr(self, "width", self.BASE_WIDTH) or self.BASE_WIDTH
        height = getattr(self, "height", self.BASE_HEIGHT) or self.BASE_HEIGHT
        return min(width / self.BASE_WIDTH, height / self.BASE_HEIGHT)

    def scale_distance(self, value: int | float, minimum: int = 1) -> int:
        """
        按当前分辨率缩放距离并保证不小于最小值。

        Args:
            value: 原始距离值。
            minimum: 缩放后的最小返回值。

        Returns:
            int: 缩放后的距离。
        """
        return max(minimum, round(value * self.resolution_scale()))

    def get_feature_by_resolution(self, base_name: str):
        """
        根据当前分辨率选择最合适的资源后缀。

        Args:
            base_name: 资源基础名称。

        Returns:
            str: 匹配到的资源名称。

        Raises:
            AttributeError: 当没有任何可用资源时抛出。
        """
        cache_key = (base_name, self.width)

        if not hasattr(self, "_feature_cache"):
            self._feature_cache = {}

        if cache_key in self._feature_cache:
            return self._feature_cache[cache_key]

        if self.width >= 3800:
            suffixes = ("_4k", "_2k", "")
        elif self.width >= 2500:
            suffixes = ("_2k", "_4k", "")
        else:
            suffixes = ("", "_2k", "_4k")

        for suffix in suffixes:
            feature_name = base_name + suffix
            if feature_name in feature_values:
                self._feature_cache[cache_key] = feature_name
                return feature_name

        raise AttributeError(f"未找到任何可用资源: {base_name}")

