"""Account-local hints for the building list. Only live detections can supply a click box."""

import hashlib
import json
import time
from collections import Counter
from dataclasses import dataclass, field

from ok.feature.Box import Box

from src.core.user_data import HOME_LAYOUT_DIR
from src.data.home_buildings import HomeBuilding
from src.data.home_orders import TERMINAL_BUILDINGS
from src.home.reading import HomeReadError
from src.workshop.store import atomic_write

BUILDINGS = sorted({*TERMINAL_BUILDINGS, HomeBuilding.FORGE})
# A new instance on an unvisited page cannot be inferred from a matching page.
REFRESH_SECONDS = 3600


class LayoutChanged(HomeReadError):
    pass


def _path(account: str):
    return HOME_LAYOUT_DIR / (hashlib.sha256(account.encode()).hexdigest() + ".json")


@dataclass
class BuildingLayout:
    cloud: bool
    size: tuple[int, int] = (0, 0)
    fresh: bool = True
    # Navigator order, including visible overlaps as anchors but not as new instances.
    pages: list[list[tuple[HomeBuilding, int, int, bool]]] = field(default_factory=list)

    @property
    def counts(self):
        return Counter(b for page in self.pages for b, _, _, overlap in page if not overlap and b in BUILDINGS)

    def match(self, page: int, live: list[tuple[HomeBuilding, Box, bool]]):
        """Allow the whole viewport to shift vertically, never a single replacement card."""
        expected = self.pages[page]
        if len(live) != len(expected):
            return None
        height, _ = self.size
        result = []
        shift = None
        for (kind, x, y, overlap), (building, box, duplicate) in zip(expected, live, strict=True):
            cx, cy = box.center()
            if shift is None:
                shift = cy - y
            if (
                kind != building
                or overlap != duplicate
                or abs(cx - x) >= box.width / 2
                or abs(cy - y - shift) >= box.height / 2
                or abs(shift) >= height / 8
            ):
                return None
            if not overlap:
                result.append((building, box))
        return result

    def save(self, account: str):
        if not all(self.pages) or not self.counts:
            return
        payload = [2, self.cloud, self.size, self.pages]
        digest = hashlib.sha256(json.dumps(payload).encode()).hexdigest()
        atomic_write(_path(account), json.dumps([digest, payload]).encode())

    @classmethod
    def load(cls, account: str, cloud: bool):
        path = _path(account)
        try:
            fresh = 0 <= time.time() - path.stat().st_mtime < REFRESH_SECONDS
            digest, payload = json.loads(path.read_bytes())
            if hashlib.sha256(json.dumps(payload).encode()).hexdigest() != digest:
                return None
            version, mode, size, pages = payload
            if version != 2 or mode is not cloud:
                return None
            height, width = size
            if not all(type(n) is int and n > 0 for n in size):
                return None
            layout = cls(cloud, (height, width), fresh)
            for page in pages:
                layout.pages.append([])
                for b, x, y, overlap in page:
                    if type(x) is not int or type(y) is not int or type(overlap) is not bool:
                        return None
                    if not (0 <= x < width and 0 <= y < height) or (overlap and not cloud):
                        return None
                    layout.pages[-1].append((HomeBuilding(b), x, y, overlap))
            return layout if layout.counts and all(layout.pages) else None
        except (OSError, ValueError, TypeError, RecursionError):
            return None
