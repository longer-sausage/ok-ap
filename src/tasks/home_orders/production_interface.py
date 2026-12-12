"""Navigate directly from Building Management to a verified production recipe."""

import re
from dataclasses import dataclass

import cv2
from ok import WaitFailedException

from src.data.home_products import (
    BUILDINGS,
    COOKING_POT,
    COOKING_SHOP,
    ELEMENTAL_KILN,
    HOME_PRODUCTS,
    RESONANCE,
    WORKBENCH,
    WORKSHOP,
)
from src.data.page import page_home_building
from src.image.stability import hamming_distance, perceptual_hash
from src.tasks.home_orders.interface import (
    OrderInterface,
    OrderReadError,
    QueueSlot,
    clean,
    crop,
    is_workshop,
    item_name,
    ratio,
)

BUILDING_GRID = (0.088, 0.121, 0.800, 0.870)
BUILDING_TITLE = (0.044, 0.144, 0.221, 0.197)
RECIPE_GRID = (0.245, 0.155, 0.627, 0.861)
RECIPE_TITLE = (0.653, 0.185, 0.797, 0.226)
QUALITY_SWITCH = (0.636, 0.483, 0.827, 0.546)
INGREDIENT_COUNTS = ((0.676, 0.373), (0.703, 0.469), (0.777, 0.496), (0.840, 0.489))
QUANTITY_ROW_Y = 0.762
QUEUE_WORDS = (0.149, 0.500, 0.237, 0.874)
QUEUE_SLOT_COUNT = 4
QUEUE_SLOT_CENTERS = tuple(0.540 + index * 0.092 for index in range(QUEUE_SLOT_COUNT))
MAX_BUILDING_SCROLLS = 10
MAX_RECIPE_SCROLLS = 18
RECIPE_TABS = {
    COOKING_POT: ("all_recipes",),
    COOKING_SHOP: ("all_recipes",),
    WORKBENCH: ("merchandise", "exploration_tools", "other_recipes"),
    WORKSHOP: ("merchandise", "exploration_tools", "other_recipes"),
    ELEMENTAL_KILN: ("elemental_fusion", "elemental_conversion"),
    RESONANCE: ("starbond_cards", "memories"),
}


@dataclass(frozen=True)
class ProductionStation:
    building: str
    number: int | None


@dataclass(frozen=True)
class ObservedQueue:
    slots: list[tuple[QueueSlot, int]]
    has_free_slot: bool


class ProductionInterface(OrderInterface):
    _active_station: ProductionStation | None = None

    def _production_match(self, key, text, *, suffix=False):
        original = clean(text).casefold()
        name = item_name(text).casefold()
        spellings = (original, name) if original != name else (name,)
        for match in self.lang.home_production.matchers_for_all_locales(key):
            if isinstance(match, re.Pattern):
                if any(
                    match.fullmatch(spelling)
                    or (suffix and any(m.end() == len(spelling) for m in match.finditer(spelling)))
                    for spelling in spellings
                ):
                    return True
            else:
                expected = item_name(match).casefold()
                if name == expected or (suffix and name.endswith(expected)):
                    return True
        return False

    def _words(self, frame, region):
        words = super()._words(frame, region)
        if region != QUEUE_WORDS:
            return words

        recovered = []
        for y in QUEUE_SLOT_CENTERS:
            if any(abs(word_y - y) < 0.028 and ratio(word) for word, _, word_y in words):
                continue
            finished = any(
                abs(word_y - (y + 0.029)) < 0.019 and self._production_match("queue_finished", word)
                for word, _, word_y in words
            )
            if finished:
                number = self._text(frame, (0.154, y - 0.015, 0.207, y + 0.018))
            elif any(x < 0.196 and abs(word_y - y) < 0.014 and clean(word).isdecimal() for word, x, word_y in words):
                # The slash in a running count such as 0/9 can be read as a digit.
                count = crop(frame, 0.150, y - 0.016, 0.196, y + 0.018)
                enlarged = cv2.resize(count, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
                number = self._text(enlarged, (0, 0, 1, 1))
            else:
                continue
            amount = ratio(number)
            if not amount and finished and (repeated := re.fullmatch(r"([1-9]\d{0,4})1\1", number)):
                amount = repeated[1], int(repeated[1])
            if amount and amount[0].isdecimal() and int(amount[0]) <= amount[1]:
                recovered.append((f"{amount[0]}/{amount[1]}", 0.18, y))
        return words + recovered

    def _on_building(self, frame, building):
        return (
            frame is not None
            and is_workshop(frame)
            and self._production_match(building, self._text(frame, BUILDING_TITLE))
        )

    def _on_product(self, frame, station, product):
        if self._active_station != station or not self._on_building(frame, station.building):
            return False
        quality = HOME_PRODUCTS[product].selectable_quality
        for region in (RECIPE_TITLE, (0.653, 0.185, 0.874, 0.226)):
            title = clean(self._text(frame, region))
            if self._production_match(product, title, suffix=quality):
                return True
            if (
                quality
                and title.endswith(")")
                and self._production_match(product, title.rsplit("(", 1)[0], suffix=True)
            ):
                return True
        return False

    def _building_scroll(self, *, down):
        self.scroll_relative(0.5, 0.5, -9 if down else 9, after_sleep=0.45)

    def _next_production_frame(self):
        frame = self.next_frame()
        if frame is None:
            raise OrderReadError("Screenshot timed out while reading home production")
        return frame

    def _scroll_views(self, region, scroll, limit):
        """Yield the initial view and each changed view, including the last page."""
        previous = None
        for index in range(limit + 1):
            frame = self._next_production_frame()
            fingerprint = perceptual_hash(crop(frame, *region))
            if previous is not None and hamming_distance(previous, fingerprint) <= 2:
                return
            yield frame
            previous = fingerprint
            if index < limit:
                scroll()

    def _building_icon_center(self, x, y):
        # A tile name sits to the left of its icon. Keep the central artwork,
        # above the status ribbon, to find this building after it gets busy.
        column = min(3, max(0, int((x - BUILDING_GRID[0]) / 0.181)))
        return 0.169 + column * 0.181, y + 0.077

    def _grid_tile_numbers(self, words):
        for label, _, y in words:
            if match := re.fullmatch(r"no\.?\s*([1-9]\d?)", label, re.IGNORECASE):
                yield int(match[1]), y + 0.108

    def _grid_tile_target(self, words, number):
        row, column = divmod(number - 1, 4)
        reference = min(self._grid_tile_numbers(words), key=lambda item: abs((item[0] - 1) // 4 - row), default=None)
        if reference is None:
            return None
        other, y = reference
        y += (row - (other - 1) // 4) * 0.284
        return (0.169 + column * 0.181, y) if 0.19 < y < 0.82 else None

    def _grid_tile_at(self, words, x, y):
        column = min(3, max(0, round((x - 0.169) / 0.181)))
        for number, center_y in self._grid_tile_numbers(words):
            if abs(center_y - y) < 0.047:
                return ((number - 1) // 4) * 4 + column + 1
        return None

    def _building_pages(self, *, try_current=False):
        frame = self._next_production_frame()
        self._active_station = None
        if is_workshop(frame):
            self.send_key("esc", after_sleep=0.6)
        try:
            reached = self.ui_ensure(page_home_building)
        except WaitFailedException as exc:
            raise OrderReadError("Could not reach Building Management") from exc
        if not reached:
            raise OrderReadError("Could not reach Building Management")

        if try_current:
            yield self._next_production_frame()
        for _ in self._scroll_views(BUILDING_GRID, lambda: self._building_scroll(down=False), MAX_BUILDING_SCROLLS):
            pass
        yield from self._scroll_views(BUILDING_GRID, lambda: self._building_scroll(down=True), MAX_BUILDING_SCROLLS)

    def _building_targets(self, frame, words, building):
        _, feature = BUILDINGS[building]
        for name, x, y in words:
            if self._production_match(building, name):
                yield self._building_icon_center(x, y)
        if feature is None:
            return
        area = self.box_of_screen(*BUILDING_GRID)
        height, width = frame.shape[:2]
        for match in self.find_feature(feature, frame=frame, box=area, threshold=0.76):
            x, y = match.center()
            yield x / width, y / height

    def _discover_stations(self, buildings):
        numbers = {building: set() for building in buildings}
        for frame in self._building_pages():
            words = self._words(frame, BUILDING_GRID)
            for building in buildings:
                for x, y in self._building_targets(frame, words, building):
                    if 0.19 < y < 0.82:
                        numbers[building].add(self._grid_tile_at(words, x, y))
        return {
            building: [ProductionStation(building, number) for number in sorted(value for value in found if value)]
            or ([ProductionStation(building, None)] if found else [])
            for building, found in numbers.items()
        }

    def _open_station(self, station):
        frame = self._next_production_frame()
        if self._active_station == station and self._on_building(frame, station.building):
            return frame
        for frame in self._building_pages(try_current=True):
            words = self._words(frame, BUILDING_GRID)
            targets = self._building_targets(frame, words, station.building)
            if station.number is not None:
                fallback = self._grid_tile_target(words, station.number)
                targets = (target for target in targets if self._grid_tile_at(words, *target) == station.number)
                target = next((target for target in targets if 0.19 < target[1] < 0.82), fallback)
            else:
                target = next((target for target in targets if 0.19 < target[1] < 0.82), None)
            if target is not None:
                self.click(*target)
                selected = self._wait_view(
                    lambda current: self._on_building(current, station.building), station.building
                )
                self._active_station = station
                return selected
        raise OrderReadError(f"Building not found: {station.building} / {station.number}")

    def _recipe_cards(self, frame, product, *, tabbed=False, compact=False):
        names = [
            item_name(label).casefold()
            for label in self.lang.home_production.matchers_for_all_locales(product)
            if isinstance(label, str)
        ]
        top = 0.242 if tabbed else RECIPE_GRID[1]
        # The workbench can put a card directly over the split. Scan the seam after the two halves.
        seam = (0.398, 0.474)
        columns = (
            ((RECIPE_GRID[0], RECIPE_GRID[2]),) if compact else ((RECIPE_GRID[0], 0.436), (0.436, RECIPE_GRID[2]), seam)
        )
        found = False
        for left, right in columns:
            if (left, right) == seam and found:
                break
            for label, x, y in self._words(frame, (left, top, right, RECIPE_GRID[3])):
                name = item_name(label).casefold().rstrip(".。…")
                if self._production_match(product, name) or (
                    len(name) >= 3 and any(value.startswith(name) for value in names)
                ):
                    found = True
                    yield x, y
                elif compact and any(value in name for value in names):
                    yield from self._split_cooking_card_label(frame, product, x, y, top)

    def _split_cooking_card_label(self, frame, product, x, y, top):
        # A broad OCR pass can combine adjacent food names on the same row.
        column_width = 0.067
        centers = (0.306 + column * column_width for column in range(5))
        for center in sorted(centers, key=lambda center: abs(center - x))[:2]:
            region = (center - column_width / 2, max(top, y - 0.017), center + column_width / 2, y + 0.017)
            for label, card_x, card_y in self._words(frame, region):
                if self._production_match(product, label):
                    yield card_x, card_y

    def _recipe_tab_positions(self, frame, building):
        tabs = RECIPE_TABS.get(building)
        if not tabs:
            return {}
        positions = {}
        for label, x, y in self._words(frame, (0.245, 0.185, 0.627, 0.224)):
            for tab in tabs:
                if self._production_match(tab, label):
                    positions[tab] = (x, y - 0.033)
                    break
        return positions

    def _select_visible_recipe(self, frame, station, product, *, tabbed):
        offsets = ((0, -0.055), (0, 0), (0.075, 0)) if tabbed else ((0, 0), (0, -0.055), (0.075, 0))
        compact = station.building in (COOKING_POT, COOKING_SHOP)
        for x, y in self._recipe_cards(frame, product, tabbed=tabbed, compact=compact):
            for dx, dy in offsets:
                self.click(min(x + dx, RECIPE_GRID[2] - 0.012), y + dy)
                try:
                    return self._wait_view(lambda current: self._on_product(current, station, product), product, 1.5)
                except OrderReadError:
                    continue
        return None

    def _search_recipe_panel(self, frame, station, product, *, tabbed, title_checked=False):
        if not title_checked and self._on_product(frame, station, product):
            return frame
        if (selected := self._select_visible_recipe(frame, station, product, tabbed=tabbed)) is not None:
            return selected
        self.scroll_relative(0.46, 0.49, 90, after_sleep=0.35)
        views = self._scroll_views(
            RECIPE_GRID,
            lambda: self.scroll_relative(0.46, 0.49, -5, after_sleep=0.30),
            MAX_RECIPE_SCROLLS,
        )
        for current in views:
            if self._on_product(current, station, product):
                return current
            if (selected := self._select_visible_recipe(current, station, product, tabbed=tabbed)) is not None:
                return selected
        return None

    def _open_product(self, station, product, *, frame=None):
        if frame is None:
            frame = self._open_station(station)
        if self._on_product(frame, station, product):
            return frame
        tabs = self._recipe_tab_positions(frame, station.building)
        cooking = station.building in (COOKING_POT, COOKING_SHOP)
        preferred_tab = "all_recipes" if cooking else HOME_PRODUCTS[product].preferred_tab
        preferred = tabs.pop(preferred_tab, None)
        if cooking and preferred is None:
            raise OrderReadError("The All recipes tab could not be found")
        tabbed = preferred is not None or bool(tabs)
        if preferred is not None:
            self.click(*preferred, after_sleep=0.45)
            frame = self._next_production_frame()
        if (
            selected := self._search_recipe_panel(
                frame, station, product, tabbed=tabbed, title_checked=preferred is None
            )
        ) is not None:
            return selected
        for point in tabs.values():
            self.click(*point, after_sleep=0.45)
            if (
                selected := self._search_recipe_panel(self._next_production_frame(), station, product, tabbed=True)
            ) is not None:
                return selected
        raise OrderReadError(f"Recipe details could not be verified: {product}")

    def _quality_control(self, frame):
        for label, x, y in self._words(frame, QUALITY_SWITCH):
            if self._production_match("prefer_high_quality", label):
                return "high", x, y
            if self._production_match("prefer_low_quality", label):
                return "low", x, y
        return None

    def _quantity(self, frame):
        quantity = super()._quantity(frame)
        if quantity is not None:
            return quantity
        # A slim digit can touch the standard crop's top edge on cooking panels.
        value = self._text(frame, (0.730, 0.735, 0.798, 0.789))
        return int(value) if value.isdecimal() else None

    def _refresh_quality(self, station, product, target):
        control = None

        def at_priority(frame, priority=None):
            nonlocal control
            if not self._on_product(frame, station, product):
                return False
            found = self._quality_control(frame)
            if found is None or (priority is not None and found[0] != priority):
                return False
            control = found
            return True

        frame = self._wait_view(at_priority, "ingredient quality control")
        assert control is not None
        if control[0] == target:
            if target == "low":
                return frame
            priorities = ("low", "high")
        else:
            priorities = (target,)
        for priority in priorities:
            self.click(*control[1:], after_sleep=0.30)
            frame = self._wait_view(
                lambda frame, expected=priority: at_priority(frame, expected), f"{priority} ingredient quality priority"
            )
        return frame

    @staticmethod
    def _has_red_ingredient_count(frame):
        height, width = frame.shape[:2]
        for x, y in INGREDIENT_COUNTS:
            number = crop(frame, x - 0.035, y - 0.012, x + 0.035, y + 0.012)
            hue, saturation, brightness = cv2.split(cv2.cvtColor(number, cv2.COLOR_BGR2HSV))
            red = ((hue <= 9) | (hue >= 173)) & (saturation >= 108) & (brightness >= 175)
            _, _, glyphs, _ = cv2.connectedComponentsWithStats(red.astype("uint8"))
            # Only count red marks with the size of a digit. Nearby ingredient artwork can also be red.
            if any(
                top > 0
                and top + h < number.shape[0]
                and width * 0.001 <= w <= width * 0.013
                and height * 0.007 <= h <= height * 0.021
                and area >= 0.16 * w * h
                for _, top, w, h, area in glyphs[1:]
            ):
                return True
        return False

    def _wait_quantity_preview(self, verify, limit=None):
        previous = None

        def settled(frame):
            nonlocal previous
            number = None
            if verify(frame):
                number = 0 if self._has_red_ingredient_count(frame) else (self._quantity(frame) or None)
            if number is not None and limit is not None and number > limit:
                number = None
            unchanged = number is not None and number == previous
            previous = number
            return unchanged

        frame = self._wait_view(settled, "production quantity preview")
        assert previous is not None
        return frame, previous

    def _enqueue_batch(self, remaining, *, verify, before_start, queue_ready, after_start):
        self.click(0.865, QUANTITY_ROW_Y, after_sleep=0.4)
        frame, actual = self._wait_quantity_preview(verify)
        if actual > remaining:
            self.click(0.765, QUANTITY_ROW_Y)
            for digit in str(remaining):
                self.send_key(digit)
            self.send_key("enter", after_sleep=0.4)
            frame, actual = self._wait_quantity_preview(verify, limit=remaining)
        if actual == 0:
            return 0
        try:
            has_free_slot = queue_ready(frame)
        except OrderReadError:
            # Retry a transient queue read only while the same batch is still ready.
            self._wait_view(
                lambda current: (
                    verify(current)
                    and self._quantity(current) == actual
                    and not self._has_red_ingredient_count(current)
                    and queue_ready(current)
                ),
                "the same production quantity with a free slot",
            )
        else:
            if not has_free_slot:
                raise OrderReadError("Production queue changed before confirming the batch")
        before_start(actual)
        self.click(0.820, 0.839)
        after_start(actual)
        return actual

    @staticmethod
    def _queue_slot_icon(frame, y):
        return perceptual_hash(crop(frame, 0.118, y - 0.003, 0.148, y + 0.035))

    def _observed_slot(self, frame, index):
        y = QUEUE_SLOT_CENTERS[index]
        counts = {
            amount
            for text, _, word_y in self._words(frame, QUEUE_WORDS)
            if abs(word_y - y) <= 0.027 and (amount := ratio(text)) is not None
        }
        if len(counts) != 1:
            return None
        ((done, total),) = counts
        if not done.isdecimal() or int(done) > total:
            return None
        return QueueSlot(y, int(done), total), self._queue_slot_icon(frame, y)

    def _observed_queue(self, frame):
        words = self._words(frame, QUEUE_WORDS)
        slots = sorted(self._queue(frame, words=words), key=lambda slot: slot.y)
        if len(slots) > QUEUE_SLOT_COUNT:
            raise OrderReadError("Could not verify the positions of the production slots")
        observed = []
        for slot, y in zip(slots, QUEUE_SLOT_CENTERS, strict=False):
            if abs(slot.y - y) > 0.027:
                raise OrderReadError("Could not verify the positions of the production slots")
            observed.append((slot, self._queue_slot_icon(frame, y)))
        has_free_slot = len(slots) < QUEUE_SLOT_COUNT and any(
            abs(y - QUEUE_SLOT_CENTERS[len(slots)]) <= 0.027 and self._matches("queue_idle", label)
            for label, _, y in words
        )
        return ObservedQueue(observed, has_free_slot)
