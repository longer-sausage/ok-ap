"""识别敌人招式的红黄十字，坐标统一到 960×540。"""

import cv2
import numpy as np

from src.image.team_portraits import valid_frame

_H_CLOSE = np.ones((1, 9), np.uint8)
_V_CLOSE = _H_CLOSE.T.copy()
_H_LONG = np.ones((1, 67), np.uint8)
_V_LONG = np.ones((65, 1), np.uint8)
_JOIN = np.ones((5, 5), np.uint8)


def _has_clipped_yellow_cross(mask, x, y):
    row = mask[max(0, y - 2) : y + 3].max(axis=0)
    column = mask[:, max(0, x - 2) : x + 3].max(axis=1)
    arms = (row[:x][::-1], row[x + 1 :], column[:y][::-1], column[y + 1 :])
    short = [arm for arm in arms if arm[23:63].sum() < 28]
    if not short:
        return True
    if len(short) != 1:
        return False
    # 只有一条臂可以不足，且实际可见长度受屏幕边缘限制。
    arm = short[0]
    return len(arm) < 52 and (len(arm) < 8 or bool(arm[-4:].any()))


def _has_thin_arm(mask, x, y, *, trial_brightness=None, distance=24, required=1):
    # 光晕会盖住中心附近的细线。普通战斗在每条轴上只要求一侧清晰。
    top = max(0, y - 12)
    bottom = y + 13
    width = mask.shape[1]
    left, right = x - distance + 1, x + distance
    arms = ((max(0, left - 40), max(0, left)), (min(width, right), min(width, right + 40)))
    for start, stop in arms:
        if stop <= start:
            continue
        strip = mask[top:bottom, start:stop]
        if trial_brightness is None:
            on_axis = strip[max(0, y - 2) - top : y + 3 - top].any(axis=0)
        else:
            # 血条与发亮的尾巴交叉时也有四臂。每臂的红黄像素本身要足够亮，且高于两侧背景。
            light = trial_brightness[top:bottom, start:stop]
            sides = np.maximum(light[:6].mean(axis=0), light[-6:].mean(axis=0))
            peak = (light[9:16] * strip[9:16]).max(axis=0)
            on_axis = (peak > 220) & (peak > sides + 20)
        thin = on_axis & (strip.sum(axis=0) <= 10)
        if np.count_nonzero(thin) >= 12:
            required -= 1
            if required == 0:
                return True
    return False


def _is_overdrive_glow(mask, brightness, x, y):
    # 小玉的 OverDrive 圆心大面积发白，四条短臂都在光圈内结束。
    # 精英预警若刚好叠在亮背景上，仍可通过圈外任一条细长光臂确认。
    core = brightness[y - 12 : y + 13, x - 12 : x + 13]
    if np.count_nonzero(core >= 245) < core.size * 0.8:
        return False
    return not (
        _has_thin_arm(mask, x, y, trial_brightness=brightness, distance=100)
        or _has_thin_arm(mask.T, y, x, trial_brightness=brightness.T, distance=100)
    )


def _has_cross(mask, brightness, *, yellow=False, center_bounds=None, trial=False):
    horizontal = cv2.morphologyEx(cv2.morphologyEx(mask, cv2.MORPH_CLOSE, _H_CLOSE), cv2.MORPH_OPEN, _H_LONG)
    vertical = cv2.morphologyEx(cv2.morphologyEx(mask, cv2.MORPH_CLOSE, _V_CLOSE), cv2.MORPH_OPEN, _V_LONG)
    intersections = cv2.bitwise_and(cv2.dilate(horizontal, _JOIN), cv2.dilate(vertical, _JOIN))
    _, _, _, centers = cv2.connectedComponentsWithStats(intersections)
    for cx, cy in centers[1:]:
        x, y = round(cx), round(cy)
        if center_bounds is not None:
            x_min, x_max, y_min, y_max = center_bounds
            if not (x_min <= x < x_max and y_min <= y < y_max):
                continue
        if brightness[max(0, y - 8) : y + 9, max(0, x - 8) : x + 9].max() < 240:
            continue
        if 64 <= x < mask.shape[1] - 64 and 64 <= y < mask.shape[0] - 64:
            # 考核精英的黄光横线略有倾斜，缩放后末端可偏离中心三像素。
            radius = 3 if trial else 2
            row = mask[y - radius : y + radius + 1, x - 64 : x + 64].max(axis=0)
            column = mask[y - 64 : y + 64, x - radius : x + radius + 1].max(axis=1)
            if min(row[:40].sum(), row[-40:].sum(), column[:40].sum(), column[-40:].sum()) < 28:
                continue
        elif not (yellow and not trial and _has_clipped_yellow_cross(mask, x, y)):
            continue
        if trial and yellow and _is_overdrive_glow(mask, brightness, x, y):
            continue
        required = 2 if trial else 1
        if _has_thin_arm(
            mask, x, y, trial_brightness=brightness if trial else None, required=required
        ) and _has_thin_arm(mask.T, y, x, trial_brightness=brightness.T if trial else None, required=required):
            return True
    return False


def read_combat_flash(frame):
    return _read_flash(frame, trial=False)


def read_trial_flash(frame):
    """花会考核只响应四臂清晰的完整预警，忽略边缘残光。"""
    return _read_flash(frame, trial=True)


def _read_flash(frame, *, trial):
    if not valid_frame(frame):
        return None
    view = cv2.resize(frame[:, :, :3], (960, 540), interpolation=cv2.INTER_AREA)
    hue, saturation, brightness = cv2.split(cv2.cvtColor(view, cv2.COLOR_BGR2HSV))
    red = ((hue <= 12) | (hue >= 166)) & (saturation >= 58) & (brightness >= 150)
    if _has_cross(red.astype(np.uint8), brightness, center_bounds=(112, 851, 65, 485), trial=trial):
        return "red"
    yellow = (hue >= 12) & (hue <= 39) & (saturation >= 30) & (brightness >= 151)
    if _has_cross(yellow.astype(np.uint8), brightness, yellow=True, trial=trial):
        return "yellow"
    return None
