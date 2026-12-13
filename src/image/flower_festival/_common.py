"""花会各页面共用的取色与裁切。所有坐标均为 1920×1080 客户区的逻辑坐标。"""

from typing import TypeGuard

import cv2
import numpy as np


def valid_frame(frame: np.ndarray | None) -> TypeGuard[np.ndarray]:
    if frame is None or frame.ndim != 3 or frame.shape[2] < 3:
        return False
    h, w = frame.shape[:2]
    return h >= 540 and abs(w / h - 16 / 9) <= 0.01


def crop(frame, left, top, right, bottom):
    h, w = frame.shape[:2]
    return frame[round(top * h / 1080) : round(bottom * h / 1080), round(left * w / 1920) : round(right * w / 1920), :3]


def white_ratio(region, threshold=210) -> float:
    return float(np.mean(region.min(axis=2) > threshold))


def coverage(region, low, high) -> float:
    return cv2.countNonZero(cv2.inRange(region, low, high)) / (region.shape[0] * region.shape[1])


def close_visible(frame, *, threshold=210) -> bool:
    """右上角关闭按钮的四瓣白色斜叉，多个页面共用，需另行核对标题。"""

    def brightness(x, y):
        return white_ratio(crop(frame, x - 4, y - 4, x + 4, y + 4), threshold)

    return (
        all(brightness(x, y) > 0.42 for x in (1859, 1879) for y in (35, 55))
        and brightness(1869, 45) < 0.4
        and brightness(1859, 45) < 0.4
        and brightness(1879, 45) < 0.4
    )
