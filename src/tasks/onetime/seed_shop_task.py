"""在已打开的栗栗花小铺购买所选种子。"""

import cv2

from src.core.base_game_task import BaseGameTask
from src.icons import Icons

PURCHASE_OPTIONS = {
    "每日必买": ("tomato", "pie_fruit"),
    "金麦种子": ("wheat",),
    "新月薯种子": ("newmoon_potato",),
    "丰盈玉米种子": ("corn",),
    "糖心包菜种子": ("cabbage",),
    "狼椒种子": ("wolfpepper",),
}


class SeedShopTask(BaseGameTask):
    """每种所选种子最多操作一次，不使用游戏内批量购买开关。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "自动买种子"
        self.description = "仅支持简体中文游戏客户端。在已打开的栗栗花小铺把所选种子按本日限购买满。"
        self.icon = Icons.Task
        self.default_config.update(dict.fromkeys(PURCHASE_OPTIONS, False))
        self.config_description["每日必买"] = "红茄种子、派派种子"

    def _match(self, suffix, frame):
        return self.find_one(
            f"seed_shop_{suffix}", frame=frame, use_gray_scale=True,
            horizontal_variance=0.012, vertical_variance=0.018, threshold=0.85,
        )

    @staticmethod
    def _supported(frame) -> bool:
        return frame is not None and frame.shape[1] * 9 == frame.shape[0] * 16

    def run(self) -> None:
        config = self.config if self.config is not None else self.default_config
        products = [
            product for option, members in PURCHASE_OPTIONS.items()
            if config.get(option) is True for product in members
        ]
        if not products:
            return

        for product in products:
            frame = self.next_frame()
            if not self._supported(frame) or not self._match("title", frame):
                self.logger.info("种子商店：未识别到栗栗花小铺，停止购买")
                return
            if self._match("buy", frame) or self._match("max", frame):
                self.logger.info("种子商店：已有待购买商品，停止以免一并购买")
                return
            card = self._match(product, frame)
            if not card:
                continue
            icon = card.crop_frame(frame)[:, :, :3]
            if float(cv2.cvtColor(icon, cv2.COLOR_BGR2HSV)[..., 1].mean()) < 40:
                continue
            if not self.click(card, after_sleep=0.5):
                return

            frame = self.next_frame()
            if not self._supported(frame) or not self._match("title", frame):
                return
            maximum = self._match("max", frame)
            if not maximum or not self._match("min", frame) or not self._match("buy", frame):
                return
            if not self.click(maximum, after_sleep=0.6):
                return

            frame = self.next_frame()
            if not self._supported(frame) or not self._match("title", frame):
                return
            buy = self._match("buy", frame)
            if not buy or not self.click(buy, after_sleep=0.5):
                return
