"""Queue only an explicitly started HomeTab plan, without waiting for crafting."""

import re
import time

import cv2
from ok import TaskDisabledException

from src.core.base_game_task import BaseGameTask
from src.core.detector.ocr_detector import restore_ocr_slash
from src.data.feature_list import FeatureList
from src.data.page import page_home_building
from src.icons import Icons
from src.tasks.home_orders import locations, production, recipe_book, recipe_grid, supplies
from src.tasks.home_orders.catalog import MILL_KEYS
from src.tasks.home_orders.interface import OrderInterface, OrderReadError, is_workshop, item_name, ratio
from src.tasks.home_orders.priority import batch_limit, requires_intermediate
from src.tasks.home_orders.queue_reader import confirmed_idle, read_queue
from src.tasks.onetime.home_scan_task import BuildingList


class _Shortage(OrderReadError):
    """Stock is insufficient before any quantity edit or reservation."""


class HomeHubTask(OrderInterface, BaseGameTask):
    ensure_main_on_start = False
    request = None
    stock_result = None
    preview_status = ""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "家园排产"
        self.icon = Icons.Task
        self.visible = False

    def _guard_input(self):
        if not self.enabled or self.paused or self.executor.paused:
            raise TaskDisabledException()
        self.executor.check_enabled()

    def click(self, *args, **kwargs):
        self._guard_input()
        return super().click(*args, **kwargs)

    def send_key(self, *args, **kwargs):
        self._guard_input()
        return super().send_key(*args, **kwargs)

    def move(self, *args, **kwargs):
        self._guard_input()
        return super().move(*args, **kwargs)

    def scroll(self, *args, **kwargs):
        self._guard_input()
        return super().scroll(*args, **kwargs)

    def run(self):
        self.stock_result = None
        request, self.request = self.request, None
        if not request:
            raise OrderReadError("Start from HomeTab")
        account = getattr(self, "current_account_id", "")
        path = production.progress_path(account)
        items = locations.load(locations.location_path(account))
        self.book = recipe_book.load(recipe_book.book_path(account))
        if items != request[1]:
            raise OrderReadError(self.tr("请打开生产建筑列表并重新扫描设施"))
        self.preview_status = self.tr("请检查游戏页面")
        self._list_ui = BuildingList(self)
        if request[0] is None:
            self._list_ui.ensure_list()
            self.preview_status = self.tr("预检未完成")
            if len(request) == 4:
                counts = self._read_stocks(items, request[2])
                self._guard_input()
                self.preview_status = self.tr("库存检查完成")
                self.stock_result = (request[3], counts)
                return
            self._preview(items, request[2])
            return
        self.preview_status = ""
        self._manual_delay = request[2] if len(request) > 2 else 0
        self._auto_delay = 1.6
        self._station = None
        prepared = False

        def produce(item, key, remaining, reserve, confirm):
            nonlocal prepared
            # Only dispatch knows whether any order is due under the locked plan.
            if not prepared:
                self._list_ui.ensure_list()
                self._collect_all()
                prepared = True
            return self._produce(item, key, remaining, reserve, confirm)

        try:
            result = production.dispatch(path, request[0], items, produce)
            self._finish_station()
        finally:
            # Never send a recovery click from an unverified or interrupted screen.
            self._station = None
        self.info_set(self.tr("已排产"), result["totals"]["executed"])

    def _collect_all(self):
        """One list-level claim per run. Facility-level collection handles any leftovers."""
        for _ in range(2):
            frame = self._list_ui.check_list()
            if not _active_chest(frame):
                return
            labels = self.ocr(0.022, 0.724, 0.084, 0.77, frame=frame, threshold=0.94)
            if len(labels) != 1 or not self._matches("hub_collect_all", labels[0].name):
                return
        if self.click(94, 893, down_time=0.06, after_sleep=1.5) is False:
            return
        previous = False
        for frame in self.loop(6, raise_if_time_out=False):
            confirmed = False
            if frame is not None and frame.shape[:2] == (1080, 1920):
                labels = self.ocr(0.444, 0.297, 0.556, 0.352, frame=frame, threshold=0.90)
                confirmed = bool(self.find_one(FeatureList.home_claim_cross, frame=frame, threshold=0.93)) or (
                    len(labels) == 1 and self._matches("hub_collected", labels[0].name)
                )
            if previous and confirmed:
                self.send_key("esc", after_sleep=0.65)
                self._list_ui.check_list()
                return
            previous = confirmed
            self.sleep(0.15)
        raise OrderReadError(self.tr("请检查游戏页面"))

    def _queue(self, frame):
        return read_queue(self, frame)

    def _exact_stock(self, frame):
        # _workshop_stock alone accepts any numeric suffix (including a denominator).
        # Require a full labelled counter and corroborate it with the native narrower crop.
        labels = self.ocr(0.651, 0.220, 0.774, 0.257, frame=frame, threshold=0.93)
        if len(labels) == 1:
            match = re.fullmatch(
                r"([^:：]+)[:：]\s*(0|[1-9][0-9]*|[1-9][0-9]{0,2}(?:,[0-9]{3})+)", labels[0].name.strip()
            )
            if match and self._matches("hub_stock_label", match[1].strip()):
                n = int(match[2].replace(",", ""))
                if self._workshop_stock(frame) == n:
                    return n
        raise OrderReadError(self.tr("无法确认成品库存，请检查配方和数量"))

    def _read_stocks(self, items, keys):
        if not keys:
            raise OrderReadError(self.tr("请重新扫描配方"))
        groups = {}
        related = set()
        for key in dict.fromkeys(keys):
            facility, title = self._product(key)
            groups.setdefault(facility, []).append(key)
            related.update(supplies._BUILDINGS.get(title.removeprefix("普通"), ()))
        # Even a station with no scanned recipe card may hold unclaimed shared stock.
        for item in items:
            if item["name"] in related:
                groups.setdefault(item["name"], [])
        counts = {}
        for facility, recipes in groups.items():
            stations = [s for s in items if s["name"] == facility]
            if not stations:
                self.preview_status = f"{facility} · {self.tr('未找到设施')}"
                raise OrderReadError(self.preview_status)
            for station in stations:
                prefix = f"{facility} #{station['number']}"
                self.preview_status = f"{prefix} · {self.tr('请检查游戏页面')}"
                first = recipes[0] if recipes else None
                ui = self._enter_cached(station, first)
                # Stock is shared. Check every station for pending products, but select
                # each recipe only once. Never infer the queued item from the open card.
                pending = [key for key in recipes if key not in counts]
                for key in pending or [first]:
                    if pending:
                        self.preview_status = f"{prefix} · {self.tr('请检查游戏页面')}"
                        self._pick(key)
                    value = None
                    for _ in range(2):
                        frame = self.next_frame()
                        if frame is None or frame.shape[:2] != (1080, 1920):
                            raise OrderReadError(self.tr("请检查游戏页面"))
                        if key is None:
                            self._verify_facility(frame, facility)
                        else:
                            self._verified(frame, key, bool(pending))
                        self.preview_status = f"{prefix} · {self.tr('请检查游戏页面')}"
                        if self._queue(frame):
                            self.preview_status = f"{prefix} · {self.tr('存在在产或待领取的队列，请清空后重试')}"
                            raise OrderReadError(self.preview_status)
                        if self._free(frame) != set(range(4)):
                            raise OrderReadError(self.preview_status)
                        if pending:
                            self.preview_status = (
                                f"{prefix} · {self._product(key)[1]} · {self.tr('无法确认成品库存，请检查配方和数量')}"
                            )
                            current = self._exact_stock(frame)
                            if value is not None and value != current:
                                raise OrderReadError(self.preview_status)
                            value = current
                    if value is not None:
                        counts[key] = value
                self._leave_cached(ui)
        return counts

    def _preview(self, items, keys):
        groups = {}
        for key in keys:
            name, title = self._product(key)
            groups.setdefault(name, []).append((key, title))
        results = []

        def record(title, number, reason):
            line = f"{title} #{number} · {reason}"
            results.append(line)
            self.logger.info(f"Home preview {line}")
            self.preview_status = "\n".join(results)

        for name, recipes in groups.items():
            matches = [item for item in items if item["name"] == name]
            if not matches:
                for _, title in recipes:
                    record(title, name, self.tr("未找到设施"))
                continue
            for item in matches:
                number = item["number"]
                ui = self._enter_cached(item, recipes[0][0])
                for key, title in recipes:
                    self.preview_status = f"{self.tr('运行中')} · {title} #{number}"
                    try:
                        self._pick(key)
                        frame = self.next_frame()
                        free = self._free(frame)
                        if not free:
                            record(title, number, self.tr("没有空闲队列"))
                            continue
                        self._ready(key, frame, 1, free)
                    except OrderReadError as exc:
                        record(title, number, f"{self.tr('已跳过')} · {exc}")
                        # Do not advance from an unknown page or changed station.
                        self._verified(self.next_frame(), key, False)
                        continue
                    record(title, number, f"{self.tr('单份检查通过')} · {len(free)}")
                self._leave_cached(ui)
        self.preview_status = self.tr("检查完成") + "\n" + "\n".join(results)

    def _product(self, key):
        if key in production.PRODUCTS:
            return production.PRODUCTS[key][:2]
        if key not in self.book:
            raise OrderReadError(self.tr("请重新扫描配方"))
        entry = self.book[key]
        return entry["facility"], entry["name"]

    def _selected(self, frame, key):
        title = self._product(key)[1]
        selected = item_name(self._text(frame, (0.652, 0.185, 0.79, 0.225)))
        return selected == title or (key not in production.PRODUCTS and selected == "普通" + title)

    def _verify_facility(self, frame, facility):
        if frame is None or not is_workshop(frame):
            raise OrderReadError("Expected workshop")
        name, _ = self._workshop_names(frame)
        if name != facility:
            raise OrderReadError(self.tr("请打开生产建筑列表并重新扫描设施"))

    def _verified(self, frame, key, recipe=True):
        self._verify_facility(frame, self._product(key)[0])
        if recipe and not self._selected(frame, key):
            raise OrderReadError(self.tr("请打开生产建筑列表并重新扫描设施"))

    def _pick(self, key):
        frame = self.next_frame()
        self._verified(frame, key, False)
        if self._selected(frame, key):
            return
        if key not in production.PRODUCTS:
            recipe_grid.select(self, self.book[key])
            self._wait_view(lambda f: self._selected_here(f, key), "recipe", timeout=2)
            return
        if key == "wood":
            frame = recipe_grid.first_page(self, self._product(key)[0], "goods")

        def matches(text):
            if key in MILL_KEYS:
                return any(
                    m == text if isinstance(m, str) else m.fullmatch(text)
                    for m in self.lang.home_mill.matchers_for_all_locales(MILL_KEYS[key])
                )
            return self._matches("hub_" + key, text)

        choices = [b for b in self.ocr(0.24, 0.22, 0.636, 0.82, frame=frame, threshold=0.93) if matches(b.name)]
        if len(choices) != 1:
            raise OrderReadError("Recipe not uniquely identified")
        self.click(*choices[0].center(), after_sleep=0.2)
        self._wait_view(lambda f: self._selected_here(f, key), "recipe", timeout=2)

    def _selected_here(self, frame, key):
        self._verified(frame, key)
        return True

    def _free(self, frame):
        if frame is None:
            raise OrderReadError("Missing queue frame")
        words = self._words(frame, (0.149, 0.50, 0.237, 0.88))
        free = set()
        for i in range(4):
            center = 0.554 + i * 0.092
            labels = [t for t, _, y in words if abs(y - center) < 0.04]
            if any(abs(y - center) < 0.03 and self._matches("queue_idle", t) for t, _, y in words) or (
                not labels and confirmed_idle(self, frame, i)
            ):
                free.add(i)
        return free

    def _material_ratio(self, frame, cost):
        raw = self._text(frame, (0.644, 0.354, 0.71, 0.391))
        amount = ratio(raw)
        compact = amount and re.fullmatch(r"[1-9]\d*(?:\.\d)?万", amount[0])
        if not compact and (amount or not raw.isdecimal()):
            return amount
        # A merged OCR string alone never authorizes a click. Require two explicit fractions.
        expected = amount or ratio(restore_ocr_slash(raw, cost))
        if not expected or frame.shape[:2] != (1080, 1920):
            return None
        if _read_fraction(self, frame, 1300, 402) != expected:
            return None
        if compact:
            # Budget at most 500 units against a verified display of one 万 or more.
            # Never infer an exact inventory from a rounded counter.
            if expected[1] != cost or cost > 500:
                return None
            return ("500", cost)
        return expected

    def _quantity(self, frame):
        if frame is None:
            raise OrderReadError("Missing quantity frame")
        text = self._text(frame, (0.731, 0.732, 0.797, 0.79))
        return int(text) if text.isdecimal() else None

    def _dynamic_materials(self, frame, quantity):
        # Compare every ingredient's stock and per-unit requirement across frames.
        result = []
        for part in self._ingredients(frame):
            stock = part.displayed_stock
            cost = part.cost
            if frame is not None and (part.merged or stock.endswith("万")):
                x, y = round(part.x * 1920), round((part.y + 0.039) * 1080)
                if abs(x - 1300) < 7:
                    x, y = 1300, 402
                read = _read_fraction(self, frame, x, y)
                if (
                    not read
                    or (part.merged and f"{read[0]}1{read[1]}" != part.merged)
                    or (not part.merged and read != (stock, cost))
                ):
                    raise OrderReadError(self.tr("原料不足或无法确认"))
                stock, cost = read
                if re.fullmatch(r"[1-9]\d*(?:\.\d)?万", stock) and cost <= 500:
                    stock = "500"
            if not stock.isdecimal() or not cost or cost % quantity:
                raise OrderReadError(self.tr("请确认普通品质和原料数量"))
            result.append((int(stock), cost // quantity))
        if not 1 <= len(result) <= 4:
            raise OrderReadError("Unexpected ingredient count")
        for owned, unit in result:
            if owned < unit * quantity:
                raise _Shortage(f"{self.tr('原料不足或无法确认')} · {owned}/{unit * quantity}")
        return tuple(result)

    def _ready(self, key, frame, quantity, free):
        self._verified(frame, key)
        if self._free(frame) != free or self._quantity(frame) != quantity:
            raise OrderReadError("Changed queue or quantity")
        if any(abs(slot.y - (0.540 + i * 0.092)) < 0.03 for slot in self._queue(frame) for i in free):
            raise OrderReadError("Ambiguous queue")
        if not self._matches("hub_start", self._text(frame, (0.783, 0.805, 0.864, 0.862))):
            raise OrderReadError("Unexpected action")
        if key not in production.PRODUCTS:
            return self._dynamic_materials(frame, quantity)
        amount = self._material_ratio(frame, production.PRODUCTS[key][2] * quantity)
        if not amount or not amount[0].isdecimal() or amount[1] != production.PRODUCTS[key][2] * quantity:
            raise OrderReadError(self.tr("原料不足或无法确认"))
        if int(amount[0]) < amount[1]:
            raise _Shortage(self.tr("原料不足或无法确认"))
        return ((int(amount[0]), production.PRODUCTS[key][2]),)

    def _bar_y(self, key):
        return 0.755 if self._product(key)[0] in ("料理铺", "烹饪锅") else 0.77

    def _restore(self, key):
        frame = self.next_frame()
        self._verified(frame, key)
        if self._quantity(frame) != 1:
            self.click(0.665, self._bar_y(key), after_sleep=0.45)
        for _ in range(2):
            frame = self.next_frame()
            self._verified(frame, key)
            if self._quantity(frame) != 1:
                raise OrderReadError("RESTORE UNVERIFIED")

    def _send(self, key, target, free, reserve, confirm):
        self._restore(key)
        try:
            stock = self._ready(key, self.next_frame(), 1, free)
        except _Shortage as exc:
            return str(exc)
        if any(owned < target * cost for owned, cost in stock):
            return self.tr("原料不足或无法确认")
        reserved = False
        try:
            if target > 1:
                self.click(0.765, self._bar_y(key), after_sleep=0.2)
                for digit in str(target):
                    self.send_key(digit)
                self.send_key("enter", after_sleep=0.6)
            frame = self.next_frame()
            n = self._quantity(frame)
            if not n or n > target or (n == 1 and target > 1):
                raise OrderReadError("Invalid applied amount")
            for _ in range(2):
                if self._ready(key, self.next_frame(), n, free) != stock:
                    raise OrderReadError("Stock changed")
            self._guard_input()
            reserve(n)
            reserved = True
            _submit_and_wait(self, key, free, n, stock)
            # The receipt is final even if the cooldown or quantity reset is interrupted.
            confirm(n)
            self.sleep(0.35)
        except _Shortage as exc:
            # Only skip before writing an intent, and only if the reset below succeeds.
            if reserved:
                raise
            return str(exc)
        finally:
            if target > 1:
                try:
                    self._guard_input()
                    self._restore(key)
                except Exception:
                    self.preview_status = self.tr("数量未确认恢复为 1，请检查后继续")
                    raise

    def _receipt(self, frame, key, free, n):
        self._verified(frame, key)
        now = self._free(frame)
        changed = free - now
        if len(changed) != 1 or now - free:
            return None
        index = changed.pop()
        y = 0.54 + index * 0.092
        slots = [s for s in self._queue(frame) if abs(s.y - y) < 0.03]
        return index if len(slots) == 1 and slots[0].total == n else None

    def _enter_cached(self, item, key):
        self._recipe_page = None
        ui = self._list_ui
        frame = ui.open_item(item)
        if key is None:
            self._verify_facility(frame, item["name"])
        else:
            self._verified(frame, key, False)
        return ui

    def _finish_station(self):
        if self._station is not None:
            _, key, ui = self._station
            self._verified(self.next_frame(), key, False)
            self._leave_cached(ui)
            self._station = None

    def _produce(self, item, key, remaining, reserve, confirm):
        if self._station is None or self._station[0] != item["number"]:
            self._finish_station()
            self._station = (item["number"], key, self._enter_cached(item, key))
        frame = self.next_frame()
        self._verified(frame, key, False)
        for _ in range(4):
            completed = next((s for s in self._queue(frame) if s.done == s.total and s.done > 0), None)
            if not completed:
                break
            self._collect(completed)
            frame = self.next_frame()
            self._verified(frame, key, False)
        free = self._free(frame)
        if free:
            recipe = self._product(key)[1]
            remaining = min(remaining, batch_limit(item["name"], recipe))
            try:
                self._pick(key)
            except OrderReadError as exc:
                self._verified(self.next_frame(), key, False)
                self._skip(item, key, str(exc))
                return len(free)
            if self._quantity(self.next_frame()) != 1:
                self._restore(key)
            try:
                stock = self._ready(key, self.next_frame(), 1, free)
                # Bound this batch by verified supplies, not the whole outstanding order.
                available = min(owned // cost for owned, cost in stock)
                if available < remaining and requires_intermediate(recipe):
                    raise _Shortage(self.tr("原料不足或无法确认"))
                remaining = min(remaining, available)
                if remaining < 1:
                    raise OrderReadError(self.tr("原料不足或无法确认"))
            except OrderReadError as exc:
                self._verified(self.next_frame(), key, False)
                self._skip(item, key, str(exc))
            else:
                # Once quantity editing starts, errors are never automatically retried.
                skipped = self._send(key, remaining, free, reserve, confirm)
                if isinstance(skipped, str):
                    self._verified(self.next_frame(), key, False)
                    self._skip(item, key, skipped)
        else:
            self._skip(item, key, self.tr("没有空闲队列"))
        return len(free)

    def _skip(self, item, key, reason):
        line = f"{self.tr('已跳过')} · {self._product(key)[1]} #{item['number']} · {reason}"
        self.logger.info(line)
        self.preview_status = (self.preview_status + "\n" + line).strip()

    def _leave_cached(self, ui):
        self.send_key("esc", after_sleep=0.25)
        self._wait_view(lambda f: self._ui_page_appear_in_frame(page_home_building, f), "production list", timeout=6)
        ui.check_list()


def _active_chest(frame):
    """Disabled chests can retain the OCR label. Require the gold caption and a colored chest."""
    if frame is None or frame.shape[:2] != (1080, 1920):
        return False
    h, s, v = cv2.split(cv2.cvtColor(frame[788:825, 51:151, :3], cv2.COLOR_BGR2HSV))
    gold = (h >= 8) & (h <= 26) & (s >= 80) & (v >= 170)
    chest = cv2.cvtColor(frame[857:937, 55:130, :3], cv2.COLOR_BGR2HSV)
    return gold.sum() > 300 and (chest[:, :, 1] > 95).sum() > 1800


def _submit_and_wait(task, key, free, n, stock):
    manual = task._manual_delay
    automatic = task._auto_delay
    delay = manual or automatic
    started = time.monotonic()
    if task.click(1574, 906, after_sleep=delay) is False:
        # ok-script returns False for a local interval rejection before dispatch.
        task.sleep(0.5)
        if task._ready(key, task.next_frame(), n, free) != stock:
            raise OrderReadError("Production view changed before retry")
        started = time.monotonic()
        if task.click(1574, 906, after_sleep=delay) is False:
            raise OrderReadError("Production input not dispatched")

    last_slot = None

    def received(frame):
        nonlocal last_slot
        previous, last_slot = last_slot, None
        if frame is not None:
            last_slot = task._receipt(frame, key, free, n)
        return last_slot is not None and last_slot == previous

    try:
        task._wait_view(received, "new queue receipt", timeout=5)
    except OrderReadError:
        # A dispatched click may already have consumed stock. Retry observation only.
        task.sleep(0.5)
        task._wait_view(received, "delayed queue receipt", timeout=3)
    if not manual:
        elapsed = time.monotonic() - started
        task._auto_delay = min(4.0, max(1.4, automatic + 0.4 if elapsed > automatic + 0.8 else automatic - 0.1))


def _read_fraction(task, frame, x, y):
    """A merged counter must have two explicit, matching reads before use."""
    crop = frame[y - 13 : y + 14, x - 65 : x + 65, :3]
    result = None
    for width in (4, 3):
        tile = cv2.resize(crop, None, fx=width, fy=2, interpolation=cv2.INTER_CUBIC)
        binary = cv2.threshold(tile, 150, 255, cv2.THRESH_BINARY)[1]
        boxes = task.ocr(0, 0, 1, 1, frame=binary, threshold=0.93)
        current = ratio(boxes[0].name) if len(boxes) == 1 else None
        if not current or (result and current != result):
            return None
        result = current
    return result
