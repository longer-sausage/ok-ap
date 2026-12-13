"""结局选择、修行考核、独立试炼和战斗状态。"""

import cv2
import numpy as np

from ._common import close_visible, coverage, crop, white_ratio

# 按壹至伍记录对应修行方向和花朵中心，壹为无专属属性的初始结局。
_ENDINGS = ((None, 960, 135), (1, 595, 226), (2, 1321, 226), (3, 365, 430), (0, 1554, 430))
EXAM_SKIP = (1740, 783)  # 考核页右侧双箭头
EXAM_EXIT = (1581, 945)  # 计分页的右侧深灰按钮，左侧黄色按钮是重新挑战。
TRIAL_EXIT = (1585, 850)  # 独立试炼的离开按钮比修行考核更靠上。


def trial_detail(frame) -> bool:
    """独立试炼的切换结局按钮、右下方箭头和右上角关闭图标同时可见。"""
    return (
        coverage(crop(frame, 1454, 647, 1662, 684), (161, 94, 68), (232, 198, 181)) > 0.72
        and coverage(crop(frame, 1760, 952, 1800, 992), (174, 125, 115), (239, 211, 204)) > 0.70
        and close_visible(frame, threshold=238)
    )


def _result_exit(frame, x, y) -> bool:
    button = crop(frame, x - 115, y - 15, x + 115, y + 15)
    return (
        coverage(button, (25, 25, 25), (90, 90, 90)) > 0.80
        and 0.10 < white_ratio(crop(frame, x - 22, y - 11, x + 22, y + 11)) < 0.45
    )


def trial_result(frame) -> bool:
    """独立试炼结算要有重新挑战、离开和两行积分明细，不依赖分数或最高分标记。"""
    gold = (54, 169, 193), (150, 245, 255)
    return (
        _result_exit(frame, *TRIAL_EXIT)
        and coverage(crop(frame, 1159, 835, 1389, 865), *gold) > 0.70
        and 0.09 < coverage(crop(frame, 1237, 604, 1369, 628), *gold) < 0.42
        and 0.08 < white_ratio(crop(frame, 1237, 661, 1369, 685)) < 0.42
    )


def ending_action(
    frame, target: int, *, allow_replay: bool = False, high_score: bool = False
) -> tuple[str, int, int] | None:
    """非引导结局选择。-1 按壹至伍选择新结局。高分模式先检查指定路线，再选择已解锁路线。"""
    if target not in (-1, 0, 1, 2, 3) or not 0.16 < white_ratio(crop(frame, 901, 327, 1025, 351), 195) < 0.62:
        return None
    button = cv2.cvtColor(crop(frame, 790, 947, 1130, 983), cv2.COLOR_BGR2HSV)
    if coverage(button, (100, 42, 150), (131, 156, 237)) < 0.70:
        return None

    selected = candidate = None
    replay = False
    order = (target, 2, 1, 0, 3, None)
    endings = sorted(_ENDINGS, key=lambda entry: order.index(entry[0])) if high_score else _ENDINGS
    for direction, x, y in endings:
        # 选中的花朵为粉色，未选且已解锁时是白色，锁定时为蓝紫色。
        flower = crop(frame, x - 27, y - 28, x + 27, y + 28)
        hsv = cv2.cvtColor(flower, cv2.COLOR_BGR2HSV)
        if coverage(hsv, (145, 32, 156), (179, 183, 255)) > 0.65:
            if selected is not None:
                return None
            selected = x, y
        elif coverage(hsv, (108, 27, 138), (134, 157, 255)) > 0.65:
            continue
        elif white_ratio(flower) < 0.72:
            return None
        if candidate is not None or (not high_score and target not in (-1, direction)):
            continue
        badge = cv2.cvtColor(crop(frame, x + 30, y - 42, x + 53, y - 11), cv2.COLOR_BGR2HSV)
        if (
            coverage(badge, (162, 88, 79), (179, 255, 181)) > 0.37
            and white_ratio(crop(frame, x + 37, y - 36, x + 48, y - 16), 184) > 0.04
        ):
            candidate = x, y
        elif allow_replay and (high_score or target == direction):
            candidate = x, y
            replay = True

    if selected is None or candidate is None:
        return None
    if candidate != selected:
        return "select_ending", *candidate
    # 切换动画中「完结」红章和花朵状态可能不一致，等待下一帧。
    complete = coverage(crop(frame, 935, 785, 987, 806), (45, 42, 140), (135, 120, 245)) > 0.30
    if complete != replay:
        return None
    return "ending_enter", 960, 966


def exam_page(frame) -> str | None:
    """区分结局选择、考核通知、考核按钮、出战成员和试炼计分页。"""
    red = (50, 48, 125), (129, 123, 225)
    if coverage(crop(frame, 1654, 375, 1674, 405), *red) > 0.45:
        arrow = crop(frame, 1590, 695, 1634, 739)
        if white_ratio(arrow) > 0.45 and 0.08 < coverage(arrow, *red) < 0.35 and close_visible(frame):
            x, y = EXAM_SKIP
            skip = crop(frame, x - 12, y - 39, x + 12, y + 31)
            chevrons = crop(frame, x - 10, y - 17, x + 11, y + 11)
            if white_ratio(skip, 193) > 0.76 and 0.09 < coverage(chevrons, (50, 48, 125), (153, 150, 230)) < 0.30:
                return "exam_skip"
            return "exam"

    # 出战成员页同时显示黄色试炼按钮、左侧得分倍率和三张队员卡的等级栏。
    gold = (54, 169, 193), (150, 245, 255)
    if coverage(crop(frame, 1195, 962, 1541, 995), *gold) > 0.75 and close_visible(frame):
        levels = (crop(frame, x, 786, x + 144, 817) for x in (1060, 1298, 1536))
        if coverage(crop(frame, 555, 437, 662, 460), *gold) > 0.06 and all(
            coverage(level, (25, 25, 25), (100, 100, 100)) > 0.62 and white_ratio(level) > 0.03 for level in levels
        ):
            return "exam_start"

    # 跳过考核后没有重新挑战按钮。两种结算都有退出按钮和四行白色箭头、金色评分。
    if _result_exit(frame, *EXAM_EXIT) and all(
        0.16 < white_ratio(crop(frame, 1501, row + 3, 1510, row + 14), 179) < 0.53
        and 0.04 < coverage(crop(frame, 1512, row, 1565, row + 18), *gold) < 0.42
        for row in (574, 635, 695, 756)
    ):
        return "exam_result"

    # 通知标题长度随考核阶段变化，朱印沿文字右下方向右移动。
    title = crop(frame, 855, 470, 1065, 539)
    if 0.67 < white_ratio(title) < 0.94 and white_ratio(crop(frame, 846, 562, 1074, 584)) > 0.90:
        strip = crop(frame, 1030, 530, 1195, 554)
        if coverage(strip, *red) > 0.033 and white_ratio(strip) > 0.75:
            return "exam_day"

    # 引导遮罩会压暗底部按钮和未选中的花朵。仅在五个结局的位置与按钮同时匹配时操作。
    button = cv2.cvtColor(crop(frame, 790, 947, 1130, 983), cv2.COLOR_BGR2HSV)
    if coverage(button, (100, 42, 50), (131, 156, 237)) < 0.70:
        return None
    for _, x, y in _ENDINGS:
        flower = cv2.cvtColor(crop(frame, x - 31, y - 31, x + 31, y + 31), cv2.COLOR_BGR2HSV)
        if coverage(flower, (108, 29, 55), (179, 160, 255)) < 0.55:
            return None
    if white_ratio(crop(frame, 1115, 101, 1375, 185)) > 0.70 and coverage(button, (100, 42, 50), (131, 156, 95)) > 0.70:
        return "ending_help"
    if (
        coverage(button, (100, 42, 150), (131, 156, 237)) > 0.70
        and white_ratio(crop(frame, 840, 812, 1080, 882)) > 0.65
    ):
        return "ending_enter"
    return None


def _trial_tags(frame) -> bool:
    """三位成员均带有蓝底白字的试用标记，排除蓝天背景。"""
    for y in (199, 284, 369):
        tag = crop(frame, 1828, y, 1872, y + 22)
        hsv = cv2.cvtColor(tag, cv2.COLOR_BGR2HSV)
        if coverage(hsv, (98, 85, 186), (125, 219, 255)) <= 0.50 or white_ratio(tag, 170) < 0.045:
            return False
    return True


def trial_party(frame) -> tuple[bool, bool, bool] | None:
    """按槽位返回三位试用成员的存活状态。战斗是否仍在进行需由 exam_arena 判断。"""
    if not _trial_tags(frame):
        return None
    alive = []
    for y in (263, 348, 433):
        bar = crop(frame, 1686, y, 1770, y + 5)
        filled = bar.min(axis=2).max(axis=0) > 210
        # 残血实测最短只剩左侧 4px，缩放至 720p 后只有两列为白色。
        if filled[: round(len(filled) * 4 / 84)].mean() >= 0.65:
            alive.append(True)
        elif not filled.any() and 8 < bar.mean() < 125:
            alive.append(False)
        else:
            return None
    return alive[0], alive[1], alive[2]


def exam_arena(frame) -> str | None:
    """仅在考核场内识别开战光柱或倒计时，过渡画面不触发操作。"""
    if not 0.38 < white_ratio(crop(frame, 32, 32, 61, 62), 190) < 0.76:
        return None
    # 积分位数会改变倍率标签的横坐标。
    if coverage(crop(frame, 175, 274, 315, 294), (25, 98, 166), (153, 206, 255)) < 0.18:
        return None
    if not _trial_tags(frame):
        return None

    timer = white_ratio(crop(frame, 901, 160, 1019, 183), 172)
    if 0.12 < timer < 0.50 and white_ratio(crop(frame, 865, 160, 895, 183), 146) < 0.08:
        return "fighting"
    if timer < 0.04:
        # 向前移动时光柱会偏离中线，检查窄长的金色连通域。
        hsv = cv2.cvtColor(crop(frame, 710, 315, 1210, 484), cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, np.array([9, 56, 227]), np.array([27, 169, 255]))
        for _, _, w, h, area in cv2.connectedComponentsWithStats(mask)[2][1:]:
            if h > len(mask) * 0.22 and h > w * 4 and area > mask.size * 0.001:
                return "approach"
    return None
