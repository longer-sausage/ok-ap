"""Dispatch a product-priority queue and report confirmed production quantities."""

import math
from dataclasses import dataclass, replace
from itertools import combinations

from src.core.base_game_task import BaseGameTask
from src.data.home_products import (
    BUILDINGS,
    HOME_PRODUCTS,
    MAX_REQUESTED_QUANTITY,
    QUEUE_KEY,
    migrate_production_rows,
    production_row_building,
)
from src.icons import Icons
from src.image.stability import hamming_distance
from src.tasks.home_orders.interface import OrderReadError, QueueSlot
from src.tasks.home_orders.production_interface import QUEUE_SLOT_COUNT, ProductionInterface, ProductionStation


@dataclass
class ProductionEntry:
    building: str
    product: str
    quantity: int
    scheduled: int = 0
    reason: str = ""
    uncertain: bool = False
    out_of_materials: bool = False

    @property
    def selection(self):
        return self.building, self.product, self.quantity

    @property
    def needs_batch(self):
        return not (self.uncertain or self.out_of_materials) and self.scheduled < self.quantity


@dataclass
class TrackedSlot:
    slot: QueueSlot
    icon: int
    owned: bool = False

    def matches(self, observed, *, shifted=False):
        slot, icon = observed
        return (
            self.slot.total == slot.total
            and self.slot.done <= slot.done
            and (shifted or hamming_distance(self.icon, icon) <= 12)
        )


class HomeProductionTask(ProductionInterface, BaseGameTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = self.tr("生产队列")
        self.description = self.tr("在家园建筑中为指定产品安排生产。")
        self.icon = Icons.Task
        self.default_config = {QUEUE_KEY: []}
        self.config_type = {QUEUE_KEY: {"type": "home_production_queue"}}
        self.production_progress: tuple[tuple[tuple[str, str, int], str, str, str], ...] = ()

    def load_config(self):
        super().load_config()
        self.config[QUEUE_KEY] = migrate_production_rows(self.config[QUEUE_KEY])

    def info_clear(self):
        super().info_clear()
        self.production_progress = ()

    def _configured_entries(self):
        return self.production_entries(self.config.get(QUEUE_KEY, []))

    def production_entries(self, rows):
        if not isinstance(rows, list) or not rows:
            raise OrderReadError(self.tr("请先添加家园产品和数量。"))
        entries = []
        for position, row in enumerate(rows, 1):
            if not isinstance(row, dict):
                raise OrderReadError(self.tr("生产队列含有无效的产品或数量。"))
            building = production_row_building(row)
            if building not in BUILDINGS:
                raise OrderReadError(self.tr("请为队列第 {number} 项选择建筑。").format(number=position))
            product = row.get("product")
            if (
                not isinstance(product, str)
                or product not in HOME_PRODUCTS
                or building not in HOME_PRODUCTS[product].buildings
            ):
                raise OrderReadError(self.tr("请为队列第 {number} 项选择产品。").format(number=position))
            quantity = row.get("quantity", 1)
            if type(quantity) is not int or not 1 <= quantity <= MAX_REQUESTED_QUANTITY:
                raise OrderReadError(self.tr("生产队列含有无效的产品或数量。"))
            entries.append(ProductionEntry(building, product, quantity))
        return entries

    def _publish_progress(self, entries):
        progress = []
        for index, entry in enumerate(entries, 1):
            count = f"{entry.scheduled} / {entry.quantity}"
            if entry.scheduled == entry.quantity:
                status = f"✓ {self.tr('已排产')}"
            elif entry.uncertain:
                status = self.tr("批次待核对")
            elif entry.scheduled:
                status = self.tr("已排产")
            else:
                status = self.tr("待生产")
            progress.append((entry.selection, count, status, entry.reason))
            if self.production_progress[index - 1 : index] != (progress[-1],):
                name = self.tr(HOME_PRODUCTS[entry.product].name)
                self.info_set(f"{index}. {name}", " · ".join(filter(None, (count, status, entry.reason))))
        self.production_progress = tuple(progress)

    def _require_station(self, frame, station):
        if self._active_station != station or not self._on_building(frame, station.building):
            raise OrderReadError("The production building changed")

    def _observe_at_station(self, frame, station):
        self._require_station(frame, station)
        return self._observed_queue(frame)

    def _align_slots(self, station, observed, collected_index=None):
        previous = self._queues.get(station, [])
        if collected_index is None and not any(row.owned for row in previous):
            return [(None, slot, icon) for slot, icon in observed]

        compacted = collected_index is not None and len(observed) < len(previous)
        retained = []
        for indices in combinations(range(len(previous)), min(len(previous), len(observed))):
            if collected_index in indices:
                continue
            if any(
                row.slot.done < row.slot.total and (compacted or row.owned)
                for index, row in enumerate(previous)
                if index not in indices
            ):
                continue
            # Collecting a row moves those below it. The icon crop varies by position.
            if all(
                previous[index].matches(view, shifted=compacted and index != position)
                for position, (index, view) in enumerate(zip(indices, observed, strict=False))
            ):
                retained.append(indices)
        if not retained:
            raise OrderReadError("The recorded production slots could not be verified")
        for choices in zip(*retained, strict=True):
            if len(set(choices)) > 1:
                candidates = [previous[index] for index in choices]
                # Identical finished rows are interchangeable when their ownership agrees.
                if len({row.owned for row in candidates}) != 1 or any(
                    row.slot.done != row.slot.total for row in candidates
                ):
                    raise OrderReadError("The recorded production slots could not be verified")

        matched = {
            position: replace(previous[index], icon=observed[position][1])
            if compacted and index != position
            else previous[index]
            for position, index in enumerate(retained[0])
        }
        return [(matched.get(position), slot, icon) for position, (slot, icon) in enumerate(observed)]

    def _update_queue(self, station, aligned):
        self._queues[station] = [
            TrackedSlot(slot, old.icon, owned=True) if old is not None and old.owned else TrackedSlot(slot, icon)
            for old, slot, icon in aligned
        ]

    def _refresh_queue(self, station, collected_index=None):
        aligned = []
        has_free_slot = False
        before_count = len(self._queues.get(station, ()))

        def read(frame):
            nonlocal has_free_slot
            observation = self._observe_at_station(frame, station)
            if collected_index is not None and (
                not observation.has_free_slot or len(observation.slots) >= before_count
            ):
                return False
            aligned[:] = self._align_slots(station, observation.slots, collected_index)
            has_free_slot = observation.has_free_slot
            return True

        label = "a free slot after collection" if collected_index is not None else "recorded production slots"
        frame = self._wait_view(read, label, timeout=4)
        self._update_queue(station, aligned)
        return frame, has_free_slot

    def _block_station(self, station, error):
        self._blocked_stations.add(station)
        details = f"{error} ({error.__cause__})" if error.__cause__ is not None else str(error)
        self.log_warning(f"{station.building} / {station.number}: {details}")

    def _make_room(self, station):
        """Return a frame with a free slot, and whether collection changed inventory."""
        frame, has_free_slot = self._refresh_queue(station)
        queue = self._queues[station]
        if has_free_slot:
            return frame, False
        index = next((index for index, row in enumerate(queue) if row.slot.done == row.slot.total), None)
        if index is None:
            return None, False
        self.click(*self._collection_point(queue[index].slot))
        frame, _ = self._refresh_queue(station, collected_index=index)
        return frame, True

    def _enqueue_on_station(self, entry, station):
        product = HOME_PRODUCTS[entry.product]
        remaining = entry.quantity - entry.scheduled
        may_have_started = False

        def queue_ready(frame):
            # This frame already shows the verified recipe.
            observation = self._observed_queue(frame)
            self._update_queue(station, self._align_slots(station, observation.slots))
            return observation.has_free_slot

        def verify_recipe(frame):
            if not self._on_product(frame, station, entry.product):
                return False
            if not product.selectable_quality:
                return True
            control = self._quality_control(frame)
            return control is not None and control[0] == "high"

        def record_start(_actual):
            nonlocal may_have_started
            may_have_started = True

        def confirm(actual):
            before = self._queues[station]
            new_index = len(before)
            added = None
            candidate_icon = None
            stable_since = 0.0

            def check(frame):
                nonlocal added, candidate_icon, stable_since
                self._require_station(frame, station)
                observed = self._observed_slot(frame, new_index)
                if observed is None or observed[0].total != actual:
                    candidate_icon = None
                    return False
                # The new row is readable before its product icon finishes fading in.
                _, icon = observed
                now = self.active_time()
                if candidate_icon is None or hamming_distance(candidate_icon, icon) > 4:
                    candidate_icon = icon
                    stable_since = now
                    return False
                if now - stable_since < 0.5:
                    return False
                added = observed
                return True

            self._wait_view(check, "new production slot")
            assert added is not None
            slot, icon = added
            entry.scheduled += actual
            before.append(TrackedSlot(slot, icon, owned=True))

        try:
            actual = self._enqueue_batch(
                remaining,
                verify=verify_recipe,
                before_start=record_start,
                queue_ready=queue_ready,
                after_start=confirm,
            )
            if actual == 0:
                raise OrderReadError("Ingredient counts became red while setting the batch quantity")
        except OrderReadError as exc:
            if may_have_started:
                entry.uncertain = True
                self._block_station(station, exc)
                return False
            raise
        entry.reason = ""
        self.log_info(f"Queued {station.building} / {station.number}: {product.name} x{actual} (remaining {remaining})")
        return True

    def _mark_material_shortage(self, entry, station):
        entry.out_of_materials = True
        entry.reason = self.tr("原材料不足以再制作 1 件")
        self.log_info(
            f"{station.building} / {station.number}: {HOME_PRODUCTS[entry.product].name} has insufficient ingredients"
        )

    def _schedule_on_station(self, entry, station):
        selectable_quality = HOME_PRODUCTS[entry.product].selectable_quality
        previous_selection_lacked_materials = False
        retry_at_scheduled_count = None
        batches_started = 0
        while entry.needs_batch and batches_started < QUEUE_SLOT_COUNT:
            try:
                self._open_station(station)
                frame, collected = self._make_room(station)
            except OrderReadError as exc:
                self._block_station(station, exc)
                entry.reason = self.tr("无法读取建筑队列")
                return
            if frame is None:
                entry.reason = self.tr("建筑忙碌")
                return
            if collected:
                previous_selection_lacked_materials = False
                retry_at_scheduled_count = None

            try:
                frame = self._open_product(station, entry.product, frame=frame)
            except OrderReadError as exc:
                self._unavailable_recipes.add((station, entry.product))
                self.log_warning(f"{entry.product} / {station.number}: {exc}")
                entry.reason = self.tr("未找到产品")
                return

            if selectable_quality:
                frame = self._refresh_quality(station, entry.product, "high")
            selection_lacks_materials = self._has_red_ingredient_count(frame)
            if selection_lacks_materials and (not selectable_quality or previous_selection_lacked_materials):
                self._mark_material_shortage(entry, station)
                return

            if not selection_lacks_materials:
                if not self._enqueue_on_station(entry, station):
                    return
                batches_started += 1
            if not selectable_quality or not entry.needs_batch or batches_started >= QUEUE_SLOT_COUNT:
                continue

            # Another refresh can use different stock once a batch starts or products are collected.
            if selection_lacks_materials and retry_at_scheduled_count == entry.scheduled:
                raise OrderReadError("Ingredient counts became red again after restoring high quality priority")
            frame = self._refresh_quality(station, entry.product, "low")
            low_selection_lacks_materials = self._has_red_ingredient_count(frame)
            if low_selection_lacks_materials and selection_lacks_materials:
                self._mark_material_shortage(entry, station)
                return
            if selection_lacks_materials:
                retry_at_scheduled_count = entry.scheduled
            previous_selection_lacked_materials = low_selection_lacks_materials

    def _dispatch(self, entry, stations):
        if not entry.needs_batch:
            return
        if not stations:
            entry.reason = self.tr("未找到建筑")
            return
        if all(station in self._blocked_stations for station in stations):
            entry.reason = self.tr("无法读取建筑队列")
            return
        for station in stations:
            if not entry.needs_batch:
                return
            if not self._can_visit(station, entry.product):
                continue
            try:
                self._schedule_on_station(entry, station)
            except OrderReadError as exc:
                self.log_warning(f"{entry.product} / {station.number}: {exc}")
                entry.reason = self.tr("无法核对制作数量")

    def _can_visit(self, station, product):
        return station not in self._blocked_stations and (station, product) not in self._unavailable_recipes

    def _can_wait_for_slot(self, station):
        queue = self._queues.get(station, ())
        return len(queue) == QUEUE_SLOT_COUNT or any(row.slot.done < row.slot.total for row in queue)

    def run(self):
        entries = self._configured_entries()
        self._queues: dict[ProductionStation, list[TrackedSlot]] = {}
        self._blocked_stations: set[ProductionStation] = set()
        self._unavailable_recipes: set[tuple[ProductionStation, str]] = set()
        self.production_progress = ()
        self._publish_progress(entries)
        stations = self._discover_stations(tuple(dict.fromkeys(entry.building for entry in entries)))
        for _ in self.loop(math.inf, yield_frame=False):
            for entry in entries:
                self._dispatch(entry, stations[entry.building])
                self._publish_progress(entries)
            if not any(
                entry.needs_batch
                and any(
                    self._can_visit(station, entry.product) and self._can_wait_for_slot(station)
                    for station in stations[entry.building]
                )
                for entry in entries
            ):
                return
            self.sleep(8)
