"""CN 1080p recipe cards. Coordinates are learned on scan and verified on replay."""

import re

from src.image.stability import hamming_distance, perceptual_hash
from src.tasks.home_orders.interface import OrderReadError, is_workshop, item_name
from src.tasks.home_orders.recipe_book import merge_page

TABS = {
    "料理铺": "all",
    "烹饪锅": "all",
    "工作室": "goods",
    "工作台": "goods",
    "磨坊": "default",
    "熔炉": "default",
    "熔炼铺": "default",
    "纺车": "default",
    "纺织铺": "default",
    "制革台": "default",
    "制革铺": "default",
}
STEP = -9


def read_column(words, x):
    """Join wrapped names within one column. Adjacent columns often merge in full-frame OCR."""
    lines = []
    for text, y in sorted(words, key=lambda word: word[1]):
        label = item_name(text)
        if not label or not re.search(r"[\u4e00-\u9fff]", label):
            continue
        if lines and y - lines[-1][1] <= 29:
            lines[-1][0] += label
        else:
            lines.append([label, y])
    return [(name, x, y - 65) for name, y in lines if 335 <= y <= 896 and 2 <= len(name) <= 20]


def cards(task, frame, tab):
    result = []
    if tab == "default":
        for box in task.ocr(0.25, 0.20, 0.622, 0.852, frame=frame, threshold=0.94):
            x, y = map(int, box.center())
            name = item_name(box.name)
            if 240 <= y <= 884 and re.fullmatch(r"[\u4e00-\u9fff]{1,12}", name):
                result.append((name, x, y))
    else:
        for x in (592, 719, 846, 973, 1100):
            boxes = task.ocr((x - 63) / 1920, 248 / 1080, (x + 63) / 1920, 928 / 1080, frame=frame, threshold=0.92)
            result.extend(read_column([(b.name, int(b.center()[1])) for b in boxes], x))
    return result


def check(task, facility):
    frame = task.next_frame()
    if (
        frame is None
        or frame.shape[:2] != (1080, 1920)
        or not is_workshop(frame)
        or task._workshop_names(frame)[0] != facility
    ):
        raise OrderReadError(task.tr("请打开生产建筑列表并重新扫描设施"))
    return frame


def scroll(task, facility, delta):
    check(task, facility)
    task._guard_input()
    task.move(860, 540)
    task.sleep(0.2)
    task.scroll(860, 540, delta, after_sleep=0.9)
    return check(task, facility)


def _tab(task, frame, tab):
    choices = [
        b
        for b in task.ocr(0.25, 0.186, 0.628, 0.216, frame=frame, threshold=0.92)
        if task._matches("hub_" + tab, b.name)
    ]
    if len(choices) != 1:
        raise OrderReadError("Unknown recipe tab")
    x, y = map(int, choices[0].center())
    if not (480 <= x <= 1206 and 199 <= y <= 235):
        raise OrderReadError("Unsafe recipe tab")
    # Selected tab captions and icons are amber, unselected ones are grey.
    tile = frame[y - 49 : y + 14, x - 26 : x + 26, :3].astype("int16")
    active = ((tile[:, :, 2] - tile[:, :, 0] > 65) & (tile[:, :, 2] > 170)).sum() > 25
    return x, y, active


def first_page(task, facility, tab):
    if TABS.get(facility) != tab:
        raise OrderReadError("Unknown facility tab")
    frame = check(task, facility)
    if tab != "default":
        x, y, active = _tab(task, frame, tab)
        if not active:
            task.click(x, y, after_sleep=0.85)
            if not _tab(task, check(task, facility), tab)[2]:
                raise OrderReadError("Tab switch not confirmed")
    frame = scroll(task, facility, 144)
    if tab != "default" and not _tab(task, frame, tab)[2]:
        raise OrderReadError("Recipe tab changed")
    return frame


def fingerprint(frame):
    return perceptual_hash(frame[260:910, 509:1185, :3], hash_size=16)


def discover(task, facility, book):
    tab = TABS[facility]
    frame = first_page(task, facility, tab)
    for page in range(80):
        rows = cards(task, frame, tab)
        if not rows:
            raise OrderReadError(f"No readable recipes in {facility} page {page}")
        merge_page(book, facility, tab, page, rows)
        before = fingerprint(frame)
        for _ in range(2):
            frame = scroll(task, facility, STEP)
            if hamming_distance(before, fingerprint(frame)) > 5:
                break
        else:
            return
    raise OrderReadError("Too many recipe pages")


def _card(frame, task, entry):
    matches = [
        (x, y)
        for name, x, y in cards(task, frame, entry["tab"])
        if name == entry["name"] and abs(x - entry["x"]) < 30 and abs(y - entry["y"]) < 45
    ]
    if len(matches) != 1:
        raise OrderReadError(task.tr("请重新扫描配方"))
    return matches[0]


def select(task, entry):
    facility, tab = entry["facility"], entry["tab"]
    # A previous selection may already have left the exact target card in view.
    if getattr(task, "_recipe_page", None) == (facility, tab, entry["page"]):
        frame = check(task, facility)
        if tab == "default" or _tab(task, frame, tab)[2]:
            try:
                point = _card(frame, task, entry)
            except OrderReadError:
                pass
            else:
                _click_card(task, entry, frame, point)
                return
    frame = first_page(task, facility, tab)
    for _ in range(entry["page"]):
        before = fingerprint(frame)
        for _attempt in range(2):
            frame = scroll(task, facility, STEP)
            if hamming_distance(before, fingerprint(frame)) > 5:
                break
        else:
            raise OrderReadError(task.tr("请重新扫描配方"))
    _click_card(task, entry, frame, _card(frame, task, entry))


def _click_card(task, entry, frame, point):
    fresh = check(task, entry["facility"])
    if hamming_distance(fingerprint(frame), fingerprint(fresh)) > 5:
        # Animated badges can change the hash. Re-read the actual label before clicking.
        x, y = _card(fresh, task, entry)
        if abs(x - point[0]) > 5 or abs(y - point[1]) > 5:
            raise OrderReadError(task.tr("请重新扫描配方"))
    task.click(*point, after_sleep=0.3)
    task._recipe_page = (entry["facility"], entry["tab"], entry["page"])
