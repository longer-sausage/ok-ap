"""自动跳过奇波进化动画：右上角固定位置的「跳过」按钮出现时自动点击。

进化动画的背景会随奇波属性变化颜色（紫 / 红 / 蓝 / 绿等），不能按固定颜色判断，
按钮本体又是半透明图标，白色像素特征不稳定。因此改用与颜色无关的场景特征：

1. **高饱和占比**：进化动画几乎全屏是高饱和像素（实测紫色画面 98.6%）
2. **色相集中度**：色相集中在少数几个桶里（实测最大桶 81.5%）

普通游戏画面颜色分散、含大量低饱和区域，两条都达不到。
满足场景条件后点击右上角固定位置的按钮，并保留冷却避免连点。
"""

import time

import cv2
import numpy as np
from ok import Logger, TriggerTask

from src.core.base_game_task import BaseGameTask
from src.icons import Icons

logger = Logger.get_logger(__name__)

# 右上角「跳过」按钮的屏幕相对区域（比例，按画面自动缩放）
SKIP_BOX = (0.95, 0.01, 1.00, 0.08)

# 场景特征（降采样后计算，降低开销）
SAMPLE_STEP = 8
SAT_MIN = 90                 # 高饱和阈值（HSV S 通道）
VAL_MIN = 60                 # 排除过暗像素
SAT_RATIO_MIN = 0.70         # 高饱和像素占比下限
HUE_BINS = 36
HUE_PAIR_RATIO_MIN = 0.75    # 相邻两桶合计占比下限

# 点击后的冷却时间（秒）
CLICK_COOLDOWN = 2.0


class EvolveSkipTask(BaseGameTask, TriggerTask):
    """检测到奇波进化动画时点击右上角「跳过」按钮。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = self.tr("自动跳过进化动画")
        self.description = self.tr("检测到奇波进化动画时自动点击右上角的跳过按钮。")
        self.icon = Icons.Trigger
        self.trigger_interval = 0.2
        self._last_click = 0.0

    @staticmethod
    def _is_evolve_scene(frame) -> bool:
        """颜色无关的场景判断：高饱和 + 色相集中。"""
        sample = frame[::SAMPLE_STEP, ::SAMPLE_STEP, :3]
        if sample.size == 0:
            return False
        hsv = cv2.cvtColor(sample, cv2.COLOR_BGR2HSV)
        sat = hsv[:, :, 1].astype(np.int32)
        val = hsv[:, :, 2].astype(np.int32)
        mask = (sat > SAT_MIN) & (val > VAL_MIN)
        total = mask.size
        if total == 0:
            return False
        selected = mask.sum()
        if selected / total < SAT_RATIO_MIN:
            return False
        hues = hsv[:, :, 0][mask].astype(np.int32)
        # OpenCV 的色相范围是 0..179，按 180 分桶
        bins = np.bincount((hues * HUE_BINS) // 180, minlength=HUE_BINS)
        # 进化动画可能是单色或相邻两色的渐变，取相邻两桶之和更抗桶边界抖动
        pair = bins + np.roll(bins, -1)
        return float(pair.max()) / float(selected) >= HUE_PAIR_RATIO_MIN

    def run(self):
        frame = self.executor.nullable_frame()
        if frame is None:
            return
        now = time.monotonic()
        if now - self._last_click < CLICK_COOLDOWN:
            return
        if not self._is_evolve_scene(frame):
            return
        logger.info("检测到进化动画，点击跳过按钮")
        # 传 Box 给 click，内部会点击框中心；不能传 box.center() 元组，
        # click 的第一个参数只接受 int / Box / List[Box]。
        self.click(self.box_of_screen(*SKIP_BOX))
        self._last_click = now
