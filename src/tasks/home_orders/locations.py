"""Manual facility inventory. Store only stable positions, never queue state."""

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np

from src.core.user_data import USER_DATA
from src.image.stability import hamming_distance, perceptual_hash

CENTERS = (310, 658, 1005, 1353)
MAX_PAGES = 16


def location_path(account=""):
    scope = hashlib.sha256((account or "local").encode()).hexdigest()[:24]
    return USER_DATA / "home" / f"locations-{scope}.json"


def ribbons(frame):
    if frame is None or frame.shape[:2] != (1080, 1920) or frame.ndim != 3 or frame.shape[2] < 3:
        raise ValueError("Expected 1920x1080")
    rows = {}
    for col, x in enumerate(CENTERS):
        strips = np.concatenate([frame[:, x + d : x + d + 14, :3] for d in (-82, 63)], axis=1)
        light = ((strips[:, :, 0] > 214) & (strips[:, :, 1] > 240) & (strips[:, :, 2] > 249)).mean(axis=1) > 0.8
        edges = np.flatnonzero(np.diff(np.r_[False, light, False]))
        for a, b in edges.reshape(-1, 2):
            y = int((a + b) // 2 - 72)
            if 28 <= b - a <= 50 and 265 <= y <= 845:
                row = next((r for r in rows if abs(r - y) < 6), y)
                rows.setdefault(row, {})[col] = x
    return sorted(rows.items())


def valid_name(name):
    return isinstance(name, str) and bool(re.fullmatch(r"[\u4e00-\u9fff]{2,10}", name))


def _grid(frame):
    rows = ribbons(frame)
    if not rows or len(rows) > 2 or (len(rows) == 2 and abs(rows[1][0] - rows[0][0] - 307) > 5):
        raise ValueError("Incomplete grid")
    return rows


def _icons(frame, row):
    # Exclude the product bubble, name and queue label; those can change mid-scan.
    y, cols = row
    return [perceptual_hash(frame[y - 52 : y + 48, x - 90 : x + 90]) for x in cols.values()]


def _same_icons(before, after):
    return len(before) == len(after) and all(hamming_distance(a, b) <= 16 for a, b in zip(before, after, strict=True))


def scan(ui):
    ui.scroll(144)
    found = []
    previous = None
    top_icons = last_icons = []
    for page in range(MAX_PAGES):
        frame = ui.check_list()
        rows = _grid(frame)
        if not page:
            if abs(rows[0][0] - 310) > 4:
                raise ValueError("Production list not at top")
            top_icons = _icons(frame, rows[0])
        if previous == rows:
            # A single dropped wheel event is not evidence of reaching the end.
            ui.scroll(-144)
            end = ui.check_list()
            if _grid(end) != rows or not _same_icons(last_icons, _icons(end, rows[-1])):
                raise ValueError("Scroll interrupted")
            if len(rows[-1][1]) == 4 and len(rows) == 2 and rows[-1][0] < 690:
                # A clipped third row with a grassy platform still visible means scrolling stalled.
                b, g, r = np.moveaxis(end[rows[-1][0] + 243 : 914, 205:1485, :3].astype(np.int16), -1, 0)
                if ((g > r + 12) & (g > b + 20)).sum() > 90:
                    raise ValueError("Unconfirmed bottom of a full grid")
            break
        if previous and (
            len(rows) != 2
            or previous[-1][1] != rows[0][1]
            or abs(rows[0][0] - previous[0][0]) > 130
            or not _same_icons(last_icons, _icons(frame, rows[0]))
        ):
            raise ValueError("Grid overlap lost")
        for y, cols in rows[int(previous is not None) :]:
            if list(cols) != list(range(len(cols))) or len(found) % 4:
                raise ValueError("Missing facility")
            for x in cols.values():
                name = ui.name_at(frame, x, y)
                if not valid_name(name):
                    name = ui.inspect_title(x, y)
                    frame = ui.check_list()
                    if ribbons(frame) != rows:
                        raise ValueError("List moved")
                if not valid_name(name):
                    raise ValueError(f"Unknown building {len(found) + 1}")
                found.append({"number": len(found) + 1, "name": name, "page": page, "x": x, "y": y})
        previous = rows
        last_icons = _icons(frame, rows[-1])
        ui.scroll(-9)
    else:
        raise ValueError("Scroll limit")
    ui.scroll(144)
    top = ui.check_list()
    expected = rows_top(found)
    if _grid(top) != expected or not _same_icons(top_icons, _icons(top, expected[0])):
        raise ValueError("Top not restored")
    return validate(found)


def rows_top(found):
    rows = {}
    for entry in found:
        if not entry["page"]:
            rows.setdefault(entry["y"], {})[(entry["number"] - 1) % 4] = entry["x"]
    return sorted(rows.items())


def _check_position(item):
    if not isinstance(item, dict) or any(type(item.get(key)) is not int for key in ("page", "x", "y")):
        raise ValueError("Malformed location")
    page, y = item["page"], item["y"]
    if not 0 <= page < MAX_PAGES or item["x"] not in CENTERS:
        raise ValueError("Invalid column or page")
    if not (605 <= y <= 750 if page else abs(y - 310) <= 4 or abs(y - 617) <= 9):
        raise ValueError("Invalid facility row")


def validate(items):
    if not isinstance(items, list) or not 1 <= len(items) <= (MAX_PAGES + 1) * 4:
        raise ValueError("Empty inventory")
    for i, item in enumerate(items):
        _check_position(item)
        if type(item.get("number")) is not int:
            raise ValueError("Missing or malformed location")
        y = item["y"]
        if (
            item["number"] != i + 1
            or item["page"] != max(0, i // 4 - 1)
            or item["x"] != CENTERS[i % 4]
            or (i < 4 and abs(y - 310) > 4)
            or (4 <= i < 8 and abs(y - 617) > 9)
            or (i % 4 and items[i - 1]["y"] != y)
            or not valid_name(item.get("name"))
        ):
            raise ValueError("Invalid inventory")
    return items


def save(path, items):
    write_json(path, {"version": 1, "size": [1920, 1080], "items": validate(items)})


def write_json(path, data):
    write_text(path, json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))


def write_text(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with NamedTemporaryFile("w", dir=path.parent, encoding="utf8", newline="", delete=False) as out:
            tmp = Path(out.name)
            out.write(payload)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def load(path):
    data = json.loads(Path(path).read_text(encoding="utf8"))
    if (
        not isinstance(data, dict)
        or type(data.get("version")) is not int
        or data["version"] != 1
        or data.get("size") != [1920, 1080]
    ):
        raise ValueError("Rescan facilities")
    return validate(data.get("items"))


@dataclass(frozen=True)
class ListView:
    """Transient row alignment for one navigation session, independent of status bubbles."""

    page: int
    rows: tuple[tuple[int, tuple[int, ...]], ...]
    strips: tuple[int, ...]

    @classmethod
    def read(cls, frame, page):
        # Compare horizontal bands, without matching individual facility types or reading names.
        rows = tuple((y, tuple(cols.values())) for y, cols in _grid(frame))
        strips = tuple(perceptual_hash(frame[y - 52 : y + 48, 205:1490, :3], hash_size=12) for y, _ in rows)
        return cls(page, rows, strips)

    def verify(self, frame):
        actual = self.read(frame, self.page)
        if actual.rows != self.rows or not _same_icons(self.strips, actual.strips):
            raise ValueError("Production list moved")

    def advance(self, frame):
        new = self.read(frame, self.page + 1)
        if self.rows == new.rows:
            raise ValueError("Production list failed to scroll")
        if (
            len(new.rows) != 2
            or len(self.rows) != 2
            or new.rows[0][1] != self.rows[-1][1]
            or not 0 < new.rows[0][0] - self.rows[0][0] <= 130
            or hamming_distance(self.strips[-1], new.strips[0]) > 16
        ):
            raise ValueError("Unexpected production row after scrolling")
        return new


def locate(ui, item):
    _check_position(item)
    view = getattr(ui, "list_view", None)
    ui.list_view = None
    page = item["page"]
    # Page zero includes rows 0 and 1. Every subsequent page repeats the previous bottom row.
    row = page + 1 if page or item["y"] > 500 else 0
    if isinstance(view, ListView):
        view.verify(ui.check_list())
    if not isinstance(view, ListView) or row < view.page:
        ui.scroll(144)
        view = ListView.read(ui.check_list(), 0)
        if abs(view.rows[0][0] - 310) > 4:
            raise ValueError("Production list not at top")
    while view.page < page:
        ui.scroll(-9)
        view = view.advance(ui.check_list())
    index = row - view.page
    if not 0 <= index < len(view.rows):
        raise ValueError("Missing cached row")
    y, columns = view.rows[index]
    if item["x"] not in columns or (page == view.page and abs(item["y"] - y) > 3):
        raise ValueError("Cached facility position changed")
    ui.list_view = view
    return item["x"], y
