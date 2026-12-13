"""活动首页、首次追忆引导和任务领奖。"""

import cv2

from ._common import close_visible, coverage, crop, white_ratio
from .trial import trial_detail


def _entrance(frame, x, y) -> bool:
    icon = crop(frame, x - 22, y - 22, x + 22, y + 22)
    return coverage(icon, (183, 136, 120), (240, 199, 180)) >= 0.70 and white_ratio(icon) >= 0.015


def event_home(frame) -> bool:
    """同时查找缘起、邂逅的蓝底圆形箭头，供任务层配合活动标题判断。"""
    return _entrance(frame, 1394, 694) and _entrance(frame, 1518, 665)


def _back_arrow(frame) -> bool:
    return 0.07 < coverage(crop(frame, 1848, 26, 1887, 64), (54, 54, 49), (166, 154, 146)) < 0.36


def first_recap_action(frame, last: str | None = None) -> tuple[str, int, int] | None:
    """前两次追忆后的邂逅、试炼引导。试炼仅推进引导和退出，不进入挑战。"""
    # 引导遮罩会压暗缘起，只高亮邂逅。普通首页不能从这里进入邂逅。
    if (
        _entrance(frame, 1518, 665)
        and coverage(crop(frame, 1372, 672, 1416, 716), (58, 32, 33), (101, 88, 84)) > 0.75
        and white_ratio(crop(frame, 1080, 367, 1411, 446)) > 0.72
        and white_ratio(crop(frame, 1450, 288, 1455, 455)) > 0.23
    ):
        return "open_bonds", 1518, 665

    # 第二次引导反过来压暗邂逅，只高亮带朱印的试炼竖条。
    if (
        coverage(crop(frame, 1496, 643, 1540, 672), (58, 32, 33), (101, 88, 84)) > 0.75
        and white_ratio(crop(frame, 1310, 681, 1541, 763)) > 0.80
        and white_ratio(crop(frame, 1587, 538, 1592, 854)) > 0.33
        and coverage(crop(frame, 1623, 784, 1639, 803), (50, 40, 122), (150, 125, 220)) > 0.19
    ):
        return "open_trial", 1620, 679

    # 对话框内有两行文字，右下角的蓝色向下箭头会闪烁。
    panel = white_ratio(crop(frame, 820, 498, 1120, 580))
    dialogue = (
        panel > 0.72
        and coverage(crop(frame, 1105, 556, 1127, 576), (171, 113, 20), (255, 215, 162)) > 0.024
        and coverage(crop(frame, 826, 516, 1093, 536), (62, 54, 45), (162, 146, 151)) > 0.09
        and coverage(crop(frame, 826, 542, 1012, 564), (62, 54, 45), (162, 146, 151)) > 0.06
    )
    if dialogue and event_home(frame):
        return "recap_help", 1114, 562

    # 邂逅页同时核对红绳计数图标、返回箭头及中央花瓣。加载时左上方的名称尚未出现。
    if (
        coverage(crop(frame, 1640, 28, 1675, 60), (23, 19, 103), (142, 125, 208)) > 0.25
        and _back_arrow(frame)
        and 0.06 < coverage(crop(frame, 536, 374, 601, 395), (38, 27, 38), (169, 154, 178)) < 0.36
        and all(
            coverage(crop(frame, x, 612, x + 32, 631), (221, 134, 103), (255, 208, 196)) > 0.60 for x in (725, 1171)
        )
    ):
        if dialogue:
            return "bonds_help", 1114, 562
        if 0.04 < panel < 0.35:
            return "back_bonds", 1867, 44
    return _trial_guide(frame, dialogue, last)


def _trial_guide(frame, dialogue: bool, last: str | None) -> tuple[str, int, int] | None:
    """试炼列表和详情页的按钮位置相邻。只在遮罩和提示框同时存在时推进。"""
    # 列表右下为绿色「使用结局」。没有引导时只能从详情页返回后关闭。
    if coverage(crop(frame, 1476, 956, 1806, 991), (56, 108, 111), (149, 203, 197)) > 0.74:
        current = crop(frame, 1144, 254, 1262, 284)
        if coverage(current, (50, 40, 122), (150, 125, 220)) > 0.52 and close_visible(frame, threshold=238):
            if dialogue:
                return "trial_help", 1114, 562
            if last == "close_trial":
                return "close_trial_list", 1869, 45
        if (
            coverage(current, (18, 13, 44), (61, 59, 89)) > 0.55
            and white_ratio(crop(frame, 1537, 817, 1745, 884)) > 0.75
            and white_ratio(crop(frame, 1424, 934, 1853, 941)) > 0.42
        ):
            return "trial_use", 1622, 976

    # 详情页遮罩下「切换结局」呈深蓝色。仅点击左侧成绩区域，解除遮罩后点关闭。
    switch = crop(frame, 1454, 647, 1662, 684)
    if (
        coverage(switch, (64, 36, 18), (96, 76, 75)) > 0.72
        and white_ratio(crop(frame, 279, 670, 597, 773)) > 0.76
        and white_ratio(crop(frame, 116, 885, 564, 1006)) > 0.78
        and coverage(crop(frame, 85, 841, 157, 932), (130, 81, 191), (216, 200, 255)) > 0.18
    ):
        return "trial_record", 412, 978
    if trial_detail(frame):
        return "close_trial", 1869, 45
    return None


def _reward_dot(frame, x, y) -> bool:
    """红色菱形中央有白色感叹号。"""
    dot = crop(frame, x - 9, y - 9, x + 9, y + 9)
    return (
        0.26 < coverage(dot, (45, 45, 190), (163, 159, 255)) < 0.68
        and white_ratio(crop(frame, x - 2, y - 6, x + 3, y + 6), 185) > 0.15
    )


def reward_badge(frame) -> str | None:
    """仅检查首页的修行结局奖励和任务入口。"""
    if event_home(frame):
        if _reward_dot(frame, 105, 986):
            return "open_ending_rewards"
        if _reward_dot(frame, 213, 986):
            return "open_missions"
    return None


def _mission_tab(frame) -> int | None:
    """白底的活动页签中心。还要确认右上角关闭按钮和前三行任务的红绳。"""
    if not close_visible(frame):
        return None
    left = white_ratio(crop(frame, 698, 42, 780, 77), 215)
    right = white_ratio(crop(frame, 1147, 42, 1215, 77), 215)
    if min(left, right) > 0.15 or max(left, right) < 0.85:
        return None
    for y in (256, 395, 534):
        knot = crop(frame, 744, y, 772, y + 50)
        # 领取后整行变浅，末几项任务可能与已领取的行同屏。
        dark = coverage(knot, (43, 36, 113), (153, 145, 210))
        faded = coverage(knot, (138, 110, 153), (207, 188, 231))
        if not (0.08 < dark < 0.32 or 0.12 < faded < 0.32):
            return None
    return 832 if left > right else 1092


def _reward_seal(frame, x: int) -> bool:
    """结局奖励列领取后，白底朱印变成暗紫底的浅红印章。"""
    seal = crop(frame, x - 6, 405, x + 6, 419)
    card = crop(frame, x - 21, 396, x + 19, 428)
    return (0.20 < coverage(seal, (50, 40, 122), (150, 125, 220)) < 0.70 and white_ratio(card) > 0.70) or (
        0.20 < coverage(seal, (123, 100, 146), (181, 149, 210)) < 0.70
        and coverage(card, (172, 136, 145), (229, 200, 206)) > 0.70
    )


def reward_page(frame) -> str | None:
    """识别结局奖励、修行任务、灵子展示和修行追忆页。"""
    if _mission_tab(frame) is not None:
        return "missions"

    # 结局奖励的关闭叉在卡片外侧。三列朱印固定，不受下方领取状态影响。
    close = crop(frame, 1627, 329, 1651, 353)
    if (
        coverage(close, (12, 12, 12), (107, 103, 105)) > 0.50
        and 0.06 < white_ratio(close, 153) < 0.40
        and all(_reward_seal(frame, x) for x in (1193, 1353, 1512))
    ):
        return "ending_rewards"

    # 获得灵子时右上为快进、右下为分享，右侧显示紫色灵子名。
    skip = crop(frame, 1858, 35, 1886, 61)
    if coverage(skip, (76, 76, 76), (153, 153, 153)) > 0.64 and white_ratio(skip) > 0.05:
        share = crop(frame, 1784, 902, 1814, 932)
        if (
            coverage(share, (122, 122, 122), (192, 192, 192)) > 0.64
            and white_ratio(share) > 0.06
            and coverage(crop(frame, 1356, 494, 1781, 560), (117, 20, 55), (211, 123, 170)) > 0.11
        ):
            return "essence"

    # 追忆页的绿色返回按钮、右上回退箭头和三次试炼的编号印章。
    if (
        coverage(crop(frame, 1452, 889, 1784, 924), (56, 108, 111), (149, 203, 197)) > 0.74
        and _back_arrow(frame)
        and all(
            coverage(crop(frame, 1235, y - 12, 1261, y + 13), (55, 50, 132), (160, 152, 220)) > 0.30
            for y in (501, 555, 608)
        )
    ):
        return "recap"
    return None


def mission_ready(frame) -> bool:
    """首行可领时页签带红点，花朵上、下花瓣颜色同时加深。"""
    tab = _mission_tab(frame)
    if tab is None or not _reward_dot(frame, tab + 96, 34):
        return False
    for region in (crop(frame, 1674, 210, 1692, 229), crop(frame, 1656, 259, 1711, 278)):
        hsv = cv2.cvtColor(region, cv2.COLOR_BGR2HSV)
        if coverage(hsv, (90, 45, 130), (179, 140, 255)) < 0.44:
            return False
    return True


def mission_other_tab(frame) -> int | None:
    """另一页签存在红点时返回其中心横坐标。"""
    tab = _mission_tab(frame)
    if tab is None:
        return None
    other = 1092 if tab == 832 else 832
    return other if _reward_dot(frame, other + 96, 34) else None
