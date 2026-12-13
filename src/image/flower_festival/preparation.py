"""花会修行的初次引导、专注方向与助战编队。"""

import cv2
import numpy as np

from ._common import close_visible, coverage, crop, valid_frame, white_ratio

# 依次为壹至伍。壹无专属属性，默认修行结缘。
_FOCUS_CARDS = ((795, 692), (1032, 756), (1270, 692), (1507, 742), (1745, 692))
_FOCUS_TARGETS = (2, 1, 2, 3, 0)


def focus_action(frame: np.ndarray | None, target: int, prefer_new: bool) -> tuple[str, int, int] | None:
    """优先选指定属性。未解锁的伍不可选，优先新结局时跳过有「已选」标记的卡片。"""
    if not valid_frame(frame) or target not in range(4):
        return None

    ink = ((50, 40, 165), (180, 170, 240))
    selected = []
    for x, y in _FOCUS_CARDS:
        # 等五张卡片都显出深色标题和朱印，避开出场动画和初次引导的暗色遮罩。
        title = crop(frame, x - 43, y - 5, x + 43, y + 16)
        seal = crop(frame, x - 18, y + 52, x + 18, y + 93)
        if not 0.14 < (title.max(axis=2) < 155).mean() < 0.50 or coverage(seal, *ink) < 0.04:
            return None
        badge = crop(frame, x - 26, y - 36, x + 26, y - 14)
        selected.append(coverage(badge, *ink) > 0.55)

    # 锁定提示有两行红字，第二行与「已选」位置重叠，另查第一行。
    locked = not all(selected[:4]) or coverage(crop(frame, 1696, 623, 1794, 645), *ink) > 0.14
    preferred = _FOCUS_TARGETS.index(target, 1)
    for card in (preferred, 1, 2, 3, 4, 0):
        if (card == 4 and locked) or (prefer_new and selected[card]):
            continue
        x, y = _FOCUS_CARDS[card]
        return f"focus_{_FOCUS_TARGETS[card]}", x, y
    return None


def _team_full(frame, left) -> bool | None:
    # 末位头像可能在显示区域外。用同帧分母比对分子，兼容普通队伍 5/5 和第五张卡的 6/6。
    count = cv2.cvtColor(frame[260:283, left : left + 53], cv2.COLOR_BGR2GRAY)
    current = count[2:21, 7:21]
    if not (
        42 <= (current < 185).sum() <= 110
        and 20 <= (count[:, 21:30] < 185).sum() <= 52
        and 42 <= (count[2:21, 30:44] < 185).sum() <= 110
    ):
        return None
    score = cv2.matchTemplate(count[1:22, 28:46], current, cv2.TM_CCOEFF_NORMED).max()
    if score > 0.91:
        return True
    if score < 0.84:
        return False
    return None


def _helper_rows(mask, min_fill):
    for x, top, w, h, area in cv2.connectedComponentsWithStats(mask)[2][1:]:
        if 16 <= x <= 23 and 195 <= w <= 206 and 25 <= h <= 40 and area > w * h * min_fill:
            yield 200 + int(top), int(h)


def _helper_action(frame) -> tuple[str, int, int] | None:
    # 滚动后行的位置会变化，只点蓝色「选择」按钮。文字尚未显示时等待下一帧。
    panel = frame[200:935, 1590:1830]
    blue = cv2.inRange(panel, np.array((175, 125, 70)), np.array((230, 185, 150)))
    for y, h in _helper_rows(blue, 0.70):
        if white_ratio(frame[y + 4 : y + h - 3, 1632:1689], 214) <= 0.04:
            return None
        return "add_helper", 1706, y + (h + 1) // 2

    # 六人队可能需要连续滚动。至少看清相邻两行白底深色「已选择」才继续向下。
    white = cv2.inRange(panel, np.array((247, 247, 247)), np.array((255, 255, 255)))
    previous = None
    for y, h in _helper_rows(white, 0.62):
        text = frame[y + 4 : y + h - 3, 1632:1712]
        if (text.max(axis=2) < 160).mean() < 0.08:
            continue
        if previous is not None and 165 <= y - previous <= 174:
            return "scroll_team", 1620, 712
        previous = y
    return None


def preparation_action(frame: np.ndarray | None) -> tuple[str, int, int] | None:
    """返回单个引导或编队动作及 1920×1080 逻辑坐标。"""
    if not valid_frame(frame):
        return None
    frame = frame[:, :, :3]
    if frame.shape[:2] != (1080, 1920):
        frame = cv2.resize(frame, (1920, 1080))

    # 高亮「以勇退敌」时，同时识别白色气泡中的蓝字和第二张卡上的朱印。
    if (
        coverage(frame[539:570, 739:840], (200, 141, 62), (255, 216, 156)) > 0.08
        and white_ratio(frame[527:606, 590:890], 200) > 0.70
        and coverage(frame[809:850, 1014:1048], (49, 41, 169), (190, 184, 255)) > 0.12
    ):
        return "guide_courage", 1032, 615

    # 两步编队提示遮暗底部按钮，只高亮编辑按钮和指示气泡。
    if (
        coverage(frame[835:865, 750:1010], (60, 40, 30), (95, 75, 65)) > 0.75
        and coverage(frame[244:253, 969:1087], (130, 128, 0), (255, 255, 190)) > 0.18
        and white_ratio(frame[259:282, 973:1085], 200) > 0.72
        and white_ratio(frame[339:413, 897:1189], 200) > 0.70
    ):
        return "team_help", 1029, 271

    if coverage(frame[124:155, 55:86], (171, 149, 235), (215, 210, 255)) < 0.35:
        return None
    # 卡片展开时整组按钮随卡片平移。打开右侧助战列表后固定在最左位置。
    for shift in (-238, 0, 238, 476, 714):
        confirm = frame[829:869, 727 + shift : 1036 + shift]
        edit = frame[259:282, 973 + shift : 1085 + shift]
        if coverage(confirm, (155, 97, 71), (227, 190, 157)) < 0.75 or not 0.72 < white_ratio(edit, 200) < 0.97:
            continue
        full = _team_full(frame, 819 + shift)
        if full is None:
            return None
        if shift == -238:
            close = frame[83:115, 1804:1836]
            if 0.05 < white_ratio(close, 200) < 0.25 and white_ratio(close, 175) < 0.32:
                return ("close_team", 1820, 99) if full else _helper_action(frame)
            if not close_visible(frame):
                return None
        return ("confirm_team", 871 + shift, 849) if full else ("edit_team", 1029 + shift, 271)
    return None
