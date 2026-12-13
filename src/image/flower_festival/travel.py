"""游历地图与奇遇侧栏。只识别免费对话和扣一次行动力的开启按钮。"""

import cv2
import numpy as np

from ._common import coverage, crop, valid_frame, white_ratio

# 右侧面板统一到 1080p，以下图像切片的 x 从 1320 起算，y 不变。
_LEFT = 1320
_RIGHT = 1860
_BLUE = ((98, 55, 132), (123, 158, 230))
_GREEN = ((25, 57, 115), (47, 165, 220))


def travel_map(frame) -> bool:
    """游历地图稳定后同时显示侧栏箭头、行动力栏、结束游历朱印和深色箭头。"""
    stamp = crop(frame, 1817, 1021, 1835, 1045)
    if coverage(stamp, (50, 40, 130), (125, 122, 210)) < 0.40:
        return False
    arrow = crop(frame, 1855, 989, 1887, 1021)
    sidebar = crop(frame, 36, 514, 66, 568)
    return (
        coverage(arrow, (50, 65, 72), (155, 150, 171)) > 0.65
        and coverage(sidebar, (132, 76, 61), (210, 175, 150)) > 0.65
        and white_ratio(crop(frame, 1728, 40, 1848, 100)) > 0.65
    )


def travel_energy(frame) -> bool:
    """右上两枚闪电均为灰色时不再点击地图上的事件。"""
    icons = crop(frame, 1712, 75, 1769, 104).astype(np.int16)
    return bool(np.mean(icons[:, :, 2] - icons[:, :, 0] > 32) > 0.04)


def travel_labels(frame) -> list[tuple[int, int, int, int]]:
    """按从上到下的顺序返回游历地图标签的 1080p 逻辑框 (左, 上, 右, 下)。"""
    if not travel_map(frame):
        return []
    image = cv2.resize(frame, (1920, 1080)) if frame.shape[:2] != (1080, 1920) else frame
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    blue = cv2.inRange(hsv, np.array([113, 38, 149]), np.array([131, 110, 209]))
    # 蓝紫色胶囊宽约 74 像素，文字可能把底色分断。将左右圆角平移重合，排除单侧同色建筑。
    ends = cv2.bitwise_and(blue[:, :-60], blue[:, 60:])
    ends = cv2.morphologyEx(ends, cv2.MORPH_OPEN, np.ones((3, 3), dtype=np.uint8))
    boxes = []
    for x, y, w, h, area in cv2.connectedComponentsWithStats(ends)[2][1:]:
        if not (8 <= w <= 19 and 15 <= h <= 23 and area >= 125):
            continue
        cx, cy = int(x + 30 + w // 2), int(y + h // 2)
        if not (42 <= cx <= 1878 and 13 <= cy <= 1067):
            continue
        # 两个相邻标签也可能产生一对圆角，再核对中间蓝底和白字。
        if blue[cy - 8 : cy + 8, cx - 32 : cx + 32].mean() < 0.45 * 255:
            continue
        if white_ratio(image[cy - 9 : cy + 9, cx - 19 : cx + 19, :3], 194) > 0.08:
            boxes.append((cx - 42, cy - 13, cx + 42, cy + 13))
    return sorted(boxes, key=lambda box: (box[1], box[0]))


def _has_heading(hsv, gray):
    # 「奇遇」竖排标题左下方的朱印、上下两字的横画。集市等侧栏外观相近。
    return (
        coverage(hsv[227:253, 220:240], (169, 65, 122), (179, 205, 230)) > 0.4
        and (gray[94:107, 226:296] < 178).sum(axis=1).max() >= 46
        and (gray[243:259, 266:334] < 178).sum(axis=1).max() >= 30
    )


def _costs_one_action(gray):
    # 必须同时出现白色闪电、横杠和窄长的「1」。不接受只有蓝色底的按钮。
    cost = (gray[856:894, 414:478] > 188).astype(np.uint8)
    components = cv2.connectedComponentsWithStats(cost)[2][1:]
    parts = sorted(tuple(map(int, c)) for c in components if c[4] >= 5)
    if len(parts) != 3:
        return False
    (x, y, w, h, area), (mx, my, mw, mh, _), (nx, ny, nw, nh, _) = parts
    return (
        4 <= x <= 10
        and 5 <= y <= 11
        and 11 <= w <= 18
        and 18 <= h <= 27
        and 88 <= area <= 164
        and 31 <= mx <= 37
        and 16 <= my <= 21
        and 5 <= mw <= 11
        and mh <= 4
        and 46 <= nx <= 53
        and 10 <= ny <= 15
        and nw <= 7
        and 11 <= nh <= 18
    )


def _has_flower(gray, y):
    # 确定和结束的右端是四瓣花和两点，离开是门形图标。
    petals = gray[y - 9 : y + 9, 444:469] > 189
    return 0.25 < petals.mean() < 0.65 and (gray[y - 4 : y + 4, 482:491] > 200).sum() >= 6


def _answer_rows(hsv, gray):
    # 按选项序号定位，不假定对白长度，也不把正文内普通的数字当选项。
    digits = (gray[350:932, 33:57] < 135).astype(np.uint8)
    rows = []
    for x, top, w, h, area in cv2.connectedComponentsWithStats(digits)[2][1:]:
        if not (3 <= x <= 11 and 4 <= w <= 13 and 11 <= h <= 19 and 20 <= area <= 120):
            continue
        y = int(350 + top + h // 2)
        line = hsv[y - 11 : y + 11, 60:505]
        if coverage(line[:, :160], (95, 45, 110), (125, 180, 215)) < 0.05:
            continue
        # 底图颜色会透出，长回答、判定图标和半透明蓝条会降低覆盖率。
        highlighted = coverage(line, (100, 17, 215), (125, 50, 255)) > 0.25
        if not highlighted:
            # 暖色场景透过半透明底纹时，选中条会接近灰色。与上下空隙对比，排除蓝色背景。
            pale_blue = ((96, 7, 209), (126, 50, 255))
            edge = max(coverage(hsv[y + dy - 2 : y + dy + 2, 60:505], *pale_blue) for dy in (-24, 24))
            highlighted = coverage(line, *pale_blue) > edge + 0.18
        rows.append((y, highlighted))
    return rows


def _has_next_arrow(gray):
    # 箭头上下浮动、明暗渐变。中心线上星号和箭头尖形成两个暗峰，中间留白。
    profile = gray[987:1019, 262:266].mean(axis=1)
    return any(profile[i] < 190 and profile[i + 5] > 210 and profile[i + 11] < 210 for i in range(3, 17))


def encounter_action(frame: np.ndarray) -> tuple[str, int, int] | None:
    """返回单个奇遇操作及 1920×1080 逻辑坐标。未识别时不操作。"""
    if not valid_frame(frame):
        return None
    panel = crop(frame, _LEFT, 0, _RIGHT, 1080)
    if panel.shape[:2] != (1080, _RIGHT - _LEFT):
        panel = cv2.resize(panel, (_RIGHT - _LEFT, 1080))
    gray = cv2.cvtColor(panel, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(panel, cv2.COLOR_BGR2HSV)
    if not _has_heading(hsv, gray):
        return None

    energy = coverage(hsv[327:350, 420:518], *_GREEN) > 0.55
    leave = coverage(hsv[944:985, 44:499], *_GREEN) > 0.75
    start = coverage(hsv[854:896, 44:499], *_BLUE) > 0.75
    if energy or leave or start:
        if energy and leave and start and _costs_one_action(gray):
            return "encounter_start", 1530, 875
        return None
    if coverage(hsv[978:1017, 44:499], *_GREEN) > 0.75 and _has_flower(gray, 997):
        return "encounter_finish", 1530, 997
    if _has_next_arrow(gray):
        return "encounter_next", 1584, 1000

    rows = _answer_rows(hsv, gray)
    selected = sum(highlighted for _, highlighted in rows)
    if coverage(hsv[944:985, 44:499], *_BLUE) > 0.75:
        if selected == 1 and _has_flower(gray, 965):
            return "encounter_confirm", 1530, 965
        return None
    if rows and not selected:
        # 默认选第二项。若该行不可选，不跨过它去点第三项。
        first = rows[0][0]
        y = rows[1][0] if len(rows) > 1 and 55 <= rows[1][0] - first <= 72 else first
        return "encounter_choose", 1430, y
    return None
