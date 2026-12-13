"""修行行程、体力、训练项目与属性预览。"""

import re

import cv2
import numpy as np

from ._common import coverage, crop, valid_frame, white_ratio

TRAINING_X = (712, 877, 1042, 1207)  # 法力、勇气、结缘、洞察


def training_menu(frame) -> bool:
    """同时核对修行白底和朱印、休息小字、第一片可用行程花瓣。"""
    if white_ratio(crop(frame, 1554, 323, 1642, 729)) < 0.80:
        return False
    stamp = crop(frame, 1611, 670, 1631, 699)
    return (
        coverage(stamp, (50, 40, 120), (115, 120, 190)) > 0.35
        and 0.05 < white_ratio(crop(frame, 1701, 668, 1745, 688)) < 0.5
        and white_ratio(crop(frame, 1769, 85, 1781, 97)) > 0.45
    )


def last_training_action(frame, ocr) -> bool:
    """最终考核前的最后一步。天数在每次考核后重置，须同时确认推荐境界。"""
    if not training_menu(frame) or any(white_ratio(crop(frame, x - 6, 85, x + 6, 97)) > 0.10 for x in (1799, 1824)):
        return False

    def read(left, top, right, bottom, scale):
        region = crop(frame, left, top, right, bottom)
        size = ((right - left) * scale, (bottom - top) * scale)
        enlarged = cv2.resize(region, size, interpolation=cv2.INTER_CUBIC)
        return "".join(box.name for box in ocr(frame=enlarged, threshold=0.85))

    if read(1690, 72, 1764, 106, 3).replace(" ", "").strip("·-") != "1/3":
        return False
    if read(1558, 36, 1612, 114, 2).strip() != "1":
        return False
    recommendation = read(110, 430, 397, 465, 2)
    return "".join(c for c in recommendation if c.isdecimal()) == "6"


def stamina(frame) -> int | None:
    """仅在行程页读取 SP。填充应从左端连续延伸，余下部分为深色槽底。"""
    if not training_menu(frame):
        return None
    # 弹出「获得奇缘」时，右侧行程按钮仍在，左侧体力条会整体消失。
    # 同时检查槽两侧的 SP 字母和上限数字，避免把暗背景当作零体力。
    for left, right in ((110, 148), (427, 465)):
        if not 0.052 < white_ratio(crop(frame, left, 402, right, 426), 175) < 0.35:
            return None
    bar = crop(frame, 156, 413, 386, 416)
    if bar.max() < 15:  # 遮挡体力条时不能把全黑区域当作空槽。
        return None
    # 体力下降时填充会从黄绿变为橙色，底槽始终是深色。
    hsv = cv2.cvtColor(bar, cv2.COLOR_BGR2HSV)
    filled = cv2.inRange(hsv, np.array([0, 70, 193]), np.array([47, 205, 255])).mean(axis=0) > 127
    # 2048 像素宽时圆形左端盖的首列会变暗，只容许首列缺失，不填补槽内断点。
    if filled[1:4].all():
        filled[0] = True
    length = int(filled.sum())
    if not filled[:length].all() or np.count_nonzero(bar[:, length:, :].mean(axis=(0, 2)) > 145) > 2:
        return None
    # 圆角端盖约占 5px，实测 100/80/60/40 SP 分别填充 229/184/140/95 px。
    return max(0, min(100, round((length * 230 / len(filled) - 5) * 100 / 224)))


def rest_result(frame) -> bool:
    """休息结算浮层。体力恢复数值随动画增加，检查白底细绿条和其右侧的文字。"""
    bar = crop(frame, 940, 537, 1115, 545)
    if coverage(bar, (75, 160, 87), (139, 215, 152)) < 0.45:
        return False
    return (
        white_ratio(crop(frame, 940, 515, 1115, 530)) > 0.85
        and white_ratio(crop(frame, 940, 552, 1115, 567)) > 0.85
        and 0.60 < white_ratio(crop(frame, 1140, 528, 1236, 550)) < 0.95
    )


def selected_training(frame) -> int | None:
    """只有一个圆盘上移 44px，且其余三个都在原位时，才可再次点选。"""
    selected = None
    for index, x in enumerate(TRAINING_X):
        # 白色圆盘上缘和中央深色图案。上移后的右上角可能有失败率提示。
        upper = white_ratio(crop(frame, x - 26, 839, x - 6, 851), 186)
        middle = white_ratio(crop(frame, x - 20, 875, x + 20, 891), 186)
        if middle < 0.68:
            if upper < 0.70 or selected is not None:
                return None
            selected = index
        elif middle < 0.78 or white_ratio(crop(frame, x - 20, 911, x + 20, 929), 186) > 0.68:
            return None
    return selected


def training_bonuses(frame, selected: int) -> set[int]:
    """在已确认的修行选择页读取圆盘左上方的绳结标记。"""
    bonuses = set()
    if selected not in range(len(TRAINING_X)):
        return bonuses
    for index, x in enumerate(TRAINING_X):
        y = 875 if index == selected else 919
        # 同时检查上端橙色绳环和下端紫红色穗子，排除人物衣饰、圆盘光效和飘落花瓣。
        loop = cv2.cvtColor(crop(frame, x - 48, y - 56, x - 34, y - 45), cv2.COLOR_BGR2HSV)
        tassels = cv2.cvtColor(crop(frame, x - 53, y - 29, x - 29, y - 9), cv2.COLOR_BGR2HSV)
        if (
            coverage(loop, (0, 85, 181), (19, 230, 255)) > 0.12
            and coverage(tassels, (145, 100, 148), (164, 255, 245)) > 0.10
        ):
            bonuses.add(index)
    return bonuses


def training_goal_met(frame, target: int) -> bool:
    """仅在修行选择页判断指定属性的当前评级，排除圆环进度和右上角的预计增量。"""
    if target not in range(len(TRAINING_X)) or selected_training(frame) is None:
        return False
    x, y = ((1570, 396), (1750, 396), (1570, 580), (1750, 580))[target]
    grade = cv2.cvtColor(crop(frame, x - 30, y - 18, x + 30, y + 18), cv2.COLOR_BGR2HSV)
    # S 的金色笔画比 A 的浅橘色渐变更饱和。
    if 0.11 < coverage(grade, (11, 112, 205), (30, 255, 255)) < 0.39:
        return True
    # SS 两侧的笔画均由上方的白色渐变到下方的粉色。
    return all(
        white_ratio(crop(frame, left, y - 17, left + 18, y - 2), 190) > 0.18
        and coverage(crop(frame, left, y + 1, left + 18, y + 17), (153, 152, 226), (226, 231, 255)) > 0.13
        for left in (x - 26, x + 8)
    )


def training_preview(frame: np.ndarray | None, ocr) -> tuple[int, tuple[int, int, int, int] | None] | None:
    """在已确认的修行选择页读取百分比及法力、勇气、结缘、洞察增量。"""
    if not valid_frame(frame):
        return None
    panel = crop(frame, 1577, 210, 1868, 556)
    if panel.shape[:2] != (346, 291):
        panel = cv2.resize(panel, (291, 346), interpolation=cv2.INTER_CUBIC)

    # 去掉属性名和当前值，五个数字只做一次 OCR。零增量没有气泡，底色与两侧相近。
    rows = [np.hstack((panel[y : y + 56, :110], panel[y : y + 56, -110:])) for y in (106, 290)]
    gains = {}
    for i, row in enumerate(rows):
        for j, x in enumerate((55, 165)):
            center = row[14:42, x - 28 : x + 28].min(axis=2)
            white = np.mean(center > 192)
            if white >= 0.56:
                continue
            # 三气泡布局至多缺一项。淡入动画和缺字的可见气泡不能按零分处理。
            sides = row[4:24, (x - 46, x + 46)].min(axis=2)
            if gains or white > 0.08 or center.std() > 20 or abs(center.mean() - sides.mean()) > 24:
                return None
            gains[2 * i + j] = 0
    image = np.vstack((panel[:80, 55:275], *rows))
    percent = None
    for box in ocr(frame=image, threshold=0.80):
        x, y = box.x + box.width / 2, box.y + box.height / 2
        value = box.name.strip()
        if y < 80:
            if match := re.fullmatch(r"([1-9][0-9]{0,3})[%％]", value):
                if percent is not None:
                    return None
                percent = int(match[1])
        elif match := re.fullmatch(r"[+＋]([0-9]{1,3})", value):
            slot = int(y >= 136) * 2 + int(x >= 110)
            if slot in gains:
                return None
            gains[slot] = int(match[1])
    if percent is None:
        return None
    if len(gains) != 4:
        return percent, None
    return percent, (gains[0], gains[1], gains[2], gains[3])


def training_result(frame) -> bool:
    """四项数值同时出现，且能看到属性环右上角的绿色上升箭头。"""
    arrows = 0
    for x in (700, 875, 1050, 1225):
        if not 0.12 < white_ratio(crop(frame, x - 33, 906, x + 33, 922)) < 0.68:
            return False
        hsv = cv2.cvtColor(crop(frame, x + 13, 760, x + 80, 804), cv2.COLOR_BGR2HSV)
        if coverage(hsv, (60, 30, 166), (100, 150, 255)) > 0.30:
            arrows += 1
    return arrows >= 2


def day_summary(frame) -> int | None:
    """「新」印章和斜向粉色横幅。第 1 页显示剩余天数，第 2 页显示属性变化。"""
    seal = crop(frame, 1278, 253, 1330, 307)
    if coverage(seal, (150, 130, 137), (235, 200, 248)) < 0.43 or not 0.12 < white_ratio(seal) < 0.55:
        return None

    def pink(x, y):
        patch = crop(frame, x - 15, y - 10, x + 15, y + 10)
        return coverage(patch, (118, 90, 216), (185, 169, 255)) > 0.35

    lower = pink(1460, 740) and pink(1650, 680) and pink(1840, 618)
    upper = pink(1310, 388) and pink(1490, 330) and pink(1660, 279)
    if lower == upper:
        return None
    return 1 if lower else 2
