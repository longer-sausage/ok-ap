"""Conservative per-slot fallback for the PC home production queue."""

import re

import cv2

from src.tasks.home_orders.interface import OrderInterface, OrderReadError, QueueSlot, clean


def _fraction(text):
    match = re.fullmatch(r"([0-9]{1,4})/([1-9][0-9]{0,3})", text)
    if not match or int(match[1]) > int(match[2]):
        raise OrderReadError("Invalid queue fraction")
    return int(match[1]), int(match[2])


def _read(task, tile, threshold):
    return [clean(box.name) for box in task.ocr(0, 0, 1, 1, frame=tile.copy(), threshold=threshold)]


def _merged_count(task, frame, y, raw):
    # A digit string such as 313 is never parsed as a count. Two independently
    # transformed crops must show the same explicit fraction with a real slash.
    color = cv2.resize(frame[y - 15 : y + 17, 298:418, :3], None, fx=5, fy=2, interpolation=cv2.INTER_CUBIC)
    wide = cv2.resize(frame[y - 16 : y + 19, 294:425, :3], None, fx=5, fy=2, interpolation=cv2.INTER_CUBIC)
    mask = cv2.threshold(cv2.cvtColor(wide, cv2.COLOR_BGR2GRAY), 200, 255, cv2.THRESH_BINARY_INV)[1]
    first = _read(task, color, 0.92)
    second = _read(task, cv2.cvtColor(mask, cv2.COLOR_GRAY2BGR), 0.92)
    if len(first) != 1 or first != second or first[0].replace("/", "1") != raw:
        raise OrderReadError("Unconfirmed queue separator")
    return _fraction(first[0])


def _slot(task, frame, y):
    reads = [
        _read(task, frame[y - 22 : y + height, x:right, :3], 0.80)
        for x, right, height in ((292, 425, 47), (296, 420, 45))
    ]
    if all(len(words) == 1 and task._matches("queue_idle", words[0]) for words in reads):
        field = cv2.cvtColor(frame[y - 14 : y + 14, 300:378, :3], cv2.COLOR_BGR2HSV)
        gold = (field[:, :, 0] < 43) & (field[:, :, 1] > 50) & (field[:, :, 2] > 152)
        if gold.mean() > 0.028:
            raise OrderReadError("Idle label on occupied slot")
        return None
    counts = []
    complete = []
    for words in reads:
        if len(words) != 2 or any(task._matches("queue_idle", word) for word in words):
            raise OrderReadError("Missing or ambiguous queue slot")
        amounts = [word for word in words if word.isdecimal() or "/" in word]
        if len(amounts) != 1:
            raise OrderReadError("Unclear queue count")
        counts.append(amounts[0])
        state = next(word for word in words if word != amounts[0])
        finished = any(
            m == state if isinstance(m, str) else bool(m.fullmatch(state))
            for m in task.lang.home_mill.matchers_for_all_locales("crafted")
        )
        if not finished and not any(char.isdecimal() for char in state):
            raise OrderReadError("Missing queue status")
        complete.append(finished)
    if counts[0] != counts[1] or complete[0] != complete[1]:
        raise OrderReadError("Conflicting queue reads")
    text = counts[0]
    done, total = _merged_count(task, frame, y, text) if text.isdecimal() else _fraction(text)
    if (done == total) != complete[0]:
        raise OrderReadError("Queue completion disagrees with count")
    return QueueSlot(y / 1080, done, total)


def confirmed_idle(task, frame, index):
    """Only a positive dual-crop idle reading can fill a gap in the wide OCR."""
    if frame.shape[:2] != (1080, 1920):
        return False
    try:
        return _slot(task, frame, 583 + 99 * index) is None
    except OrderReadError:
        return False


def read_queue(task, frame):
    if frame is None:
        raise OrderReadError("Missing queue frame")
    try:
        return OrderInterface._queue(task, frame)
    except OrderReadError:
        if frame.shape[:2] != (1080, 1920):
            raise
    return [slot for i in range(4) if (slot := _slot(task, frame, 583 + 99 * i)) is not None]
