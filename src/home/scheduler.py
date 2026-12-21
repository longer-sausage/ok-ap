"""Dispatch independent production batches and reconcile them with a single shared scan."""

import math
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, replace

from src.data.home_buildings import QUEUE_CAPACITY, HomeBuilding
from src.data.home_forging import EQUIPMENT_TARGETS_BY_ID
from src.data.home_orders import FOOD_PRIORITIES, TERMINAL_RECIPES, output_ids
from src.data.page import page_home
from src.home import market, planning, waves
from src.home.buildings import BuildingNavigator
from src.home.forge import ForgeRunner, ForgeRunResult, ForgeStatus
from src.home.harvest import claim_home
from src.home.inventory import HomeInventory
from src.home.planner import (
    PARTICLES,
    Batch,
    forging_direct_intermediates,
    max_forging_quantity,
    max_ready_forging_quantity,
    plan_orders,
)
from src.home.production import ProductionPanel
from src.home.reading import HomeReadError
from src.home.terminal import MAX_QUANTITY, EquipRequest, Slot, terminal_store
from src.home.workshop import Running, Workshop
from src.image.home_buildings import building_scroll_distance
from src.interaction.cloud_game import CloudInteraction
from src.super_queue.model import Schedule


class BatchReviewRequired(HomeReadError):
    """A rolling visit could not refresh the stock snapshot."""


@dataclass(frozen=True)
class Visit:
    check_at: float = 0
    yielded: bool = False
    progressed: bool = False
    blocked: bool = False
    remaining: int = 0


def building_ends(slots):
    # Jobs on one building are serial. Buildings work in parallel.
    ends = {}
    for slot in slots:
        batch = Batch(slot.item, slot.quantity, ())
        ends[slot.building] = max(ends.get(slot.building, 0), slot.started) + batch.seconds
    return ends


def estimated_check(slots):
    return max(building_ends(slots).values(), default=0)


def rolling_check(state):
    return min((state.building_checks or building_ends(state.slots)).values(), default=0)


class TerminalRunner:
    def __init__(self, task, store=terminal_store, *, count_on_start=False, offset=None, rolling=False):
        self.offset = offset
        self.count_on_start = count_on_start
        self.rolling = rolling and count_on_start
        self.store = store
        self.issued = set()
        self.task = task
        self.nav = BuildingNavigator(task)
        self.locations = defaultdict(list)
        self.page = 0
        self.current = None

    def _index(self, jobs, *, exhaustive=False):
        return self._locate([self._buildings(job) for job in jobs], exhaustive)

    @staticmethod
    def _buildings(job):
        return (market.SHOP,) if job.price else job.recipe.buildings

    def market_prices(self):
        self._locate([(market.SHOP,)], False)
        try:
            if not self.locations[market.SHOP]:
                return {}
            return market.scan(self._open(market.SHOP).panel)
        finally:
            self._finish_visit()

    def _locate(self, groups, exhaustive):
        needed = {b for group in groups for b in group}
        self.nav.ensure_list()
        visible = Counter()
        cloud = isinstance(getattr(getattr(self.task, "executor", None), "interaction", None), CloudInteraction)
        previous = None
        seen = defaultdict(list)
        offset = 0
        for page in range(self.nav.MAX_SCROLLS):
            if page and self.nav.scroll(down=True):
                break
            self.page = page
            frame = self.nav.list_frame()
            # The cloud client can advance just 34 px per wheel event. A single
            # workshop must not become several matching candidates on resume.
            if cloud:
                if previous is not None:
                    distance = building_scroll_distance(previous, frame)
                    if distance is None:
                        seen.clear()
                        offset = 0
                    else:
                        offset += distance
                previous = frame.copy()
            for building in needed:
                cards = self.nav.cards(building, frame)
                # Overlapping pages may show the same card twice. Count only simultaneous matches.
                visible[building] = max(visible[building], len(cards))
                for target in cards.values():
                    if cloud:
                        x, y = target.center()
                        y += offset
                        if any(abs(x - a) < 12 and abs(y - b) < 14 for a, b in seen[building]):
                            continue
                        seen[building].append((x, y))
                    self.locations[building].append((page, target))
            if not exhaustive and all(any(b in self.locations for b in group) for group in groups):
                break
        self.task.log_info(f"Terminal building positions: { {b.value: len(v) for b, v in self.locations.items()} }")
        return visible

    def _close(self):
        if self.current:
            self.nav.close()
            self.current = None

    def _open(self, building, *, location=None):
        if location is None and self.current and self.current.building == building:
            return self.current
        self._close()
        page, target = location if location is not None else self.locations[building][0]
        self.nav.seek(self.page, page)
        self.page = page
        self.nav.open(building, target)
        self.current = Workshop(ProductionPanel(self.nav, building))
        return self.current

    def _finish_visit(self):
        self._close()
        self.nav.leave_list()
        if self.task.ui_ensure(page_home) is False:
            raise HomeReadError("Could not leave production")
        self.locations.clear()
        self.page = 0

    def refresh(self, *, collected=False, replenish=True):
        """A manual refresh always collects and reads the current backpack once."""
        state = self.store.read()
        if not collected and not state.has_item_work:
            self.issued.clear()
        current, _ = self._scan(state, collected=collected, replenish=replenish)
        return current

    def _scan(self, state, *, collected=False, replenish=True, settle=False):
        def check_wave(current):
            if (
                current.updated != state.updated
                or current.stock != state.stock
                or current.wave_stock != state.wave_stock
                or current.running != state.running
                or current.running_buildings != state.running_buildings
                or current.slots != state.slots
                or current.uncertain != state.uncertain
            ):
                raise HomeReadError(self.task.tr("运行记录已变化，请重新核对。"))

        with self.store.edit(account=state.account) as current:
            check_wave(current)
            current.stale = True
            self.issued.update(current.issued)
            self.issued.update(r.item for r in current.pending if r.source == "rule")
        if not collected:
            claim_home(self.task)
        counts = HomeInventory(self.task).scan()
        with self.store.edit(account=state.account) as current:
            check_wave(current)
            missing = current.snapshot(counts, settle=settle)
            if self.rolling and state.uncertain:
                _, until = Schedule(clock="04:00").window(current.updated, self.offset)
                for item, count in state.uncertain.items():
                    current.held_starts[item] = (count, until)
                current.uncertain.clear()
                self.task.log_warning(f"Unconfirmed starts deferred until {until}: {dict(state.uncertain)}")
            if replenish:
                current.replenish(self.issued)
            # A backpack refresh can settle the last blocked request without a running wave.
            # Keep the runner's in-memory set until this operation itself returns.
            current.issued = sorted(self.issued) if current.has_item_work else []
        return current, missing

    def _particles(self, plan):
        if HomeBuilding.ELEMENTAL_KILN not in self.locations:
            return 0
        job = next(j for j in plan.jobs if any(k == PARTICLES for k, _ in j.inputs))
        return self._open(HomeBuilding.ELEMENTAL_KILN).particle_stock(job.recipe, plan.used[PARTICLES])

    def fulfil_orders(self, orders, *, kiln, followup=False):
        """The board has already harvested and submitted ready cards. Share its one baseline scan."""
        state = self.refresh(collected=True, replenish=False)
        if state.running:
            return 0
        if state.uncertain:
            raise HomeReadError(self.task.tr("上次开工结果不明，请核对生产槽后更新背包库存。"))
        accepted, plan = plan_orders(orders, state.stock, kiln=kiln)
        if plan.jobs:
            self._index(plan.jobs)
            stock = state.stock.copy()
            if plan.used[PARTICLES]:
                stock[PARTICLES] = self._particles(plan)
            if PARTICLES in stock or any(self.locations.keys().isdisjoint(j.recipe.buildings) for j in plan.jobs):
                accepted, plan = plan_orders(orders, stock, kiln=kiln, buildings=self.locations.keys())
            self._finish_visit()
        with self.store.edit() as state:
            state.order(plan.targets + plan.kept, kiln=kiln, followup=accepted if followup else ())
            state.replenish(self.issued)
        return len(accepted)

    def _reserve_start(self, item, count):
        with self.store.edit() as state:
            state.reserve_start(item, count)

    def _dispatch(self, jobs, available, visible):
        """Use only inputs physically present in this snapshot. Fill free slots before scanning again."""
        # Never consume and produce the same item between two scans. Only its
        # net change would be observable, hiding completed batches.
        fixed = [j for j in jobs if j.item not in FOOD_PRIORITIES]
        products = {j.item for j in fixed}
        pending = [j for j in fixed if all(key not in products for key, _ in j.inputs)]
        # Native priorities operate on the game's entire stock. Run competing
        # fixed batches first, then replan after collection. Keep the planned
        # order when a priority request spans several ingredient grades.
        occupied = products | {key for job in fixed for key, _ in job.inputs}
        for job in jobs:
            if job.item not in FOOD_PRIORITIES:
                continue
            affected = set(output_ids(job.item))
            affected.update(o.item.item_id for s in job.recipe.ingredients if s.affects_quality for o in s.options)
            if occupied.isdisjoint(affected):
                pending.append(job)
            occupied.update(affected)
        active = defaultdict(list)
        free_at = defaultdict(float)
        full = set()
        planned = any(job.plan_key or job.priority for job in jobs)
        schedule = waves.optimize(jobs, self.locations) if planned else None
        if schedule:
            # Keep future waves speculative. A full building invalidates the preferred
            # assignments, so retain only jobs that are ready on this inventory scan.
            self.task.log_info(f"Production schedule: {len(schedule)} waves, {sum(w.seconds for w in schedule)} s")
            order = iter(schedule[0].batches)
            pending = [
                job for wave in schedule for job, _ in wave.batches if all(k not in products for k, _ in job.inputs)
            ]
        for _ in self.task.loop(3600, yield_frame=False):
            if schedule:
                choice = next(order, None)
                if choice is None:
                    return active
                job, building = choice
                if job not in pending or not job.available(available):
                    schedule = None
                    continue
            else:
                choices = [
                    (j, [b for b in self._buildings(j) if b in self.locations and b not in full])
                    for j in pending
                    if j.available(available)
                ]
                choices = [(j, bs) for j, bs in choices if bs]
                if not choices:
                    return active
                job, buildings = min(
                    choices, key=lambda pair: (bool(pair[0].price), pair[0].priority, len(pair[1]), -pair[0].seconds)
                )
                building = min(
                    buildings,
                    key=lambda b: (
                        free_at[b] if planned else len(active.get(b, ())),
                        sum(b in bs for _, bs in choices),
                        b,
                    ),
                )
            quantity = min(MAX_QUANTITY, job.available(available))
            if (limit := job.recipe.batch_limit) is not None:
                quantity = min(quantity, limit)
            if job.price:
                seconds = job.expires - max(time.time(), free_at[building])
                quantity = min(quantity, int(seconds / max(1, job.recipe.seconds)))
                if quantity < 1:
                    pending.remove(job)
                    continue
            worker = self._open(building)
            try:
                running = worker.enqueue(
                    replace(job, quantity=quantity),
                    before_start=lambda n, item=job.item: self._reserve_start(item, n),
                )
            except market.OfferChanged:
                with self.store.edit() as state:
                    state.requests = [
                        r for r in state.requests if not (r.price and r.item == job.item and r.expires == job.expires)
                    ]
                pending.remove(job)
                continue
            if running is None:
                schedule = None
                # Never change the indexed building for a batch we must still observe.
                if building not in active and len(self.locations[building]) > 1:
                    self._close()
                    self.locations[building].pop(0)
                else:
                    full.add(building)
                continue
            count = running.batch.quantity
            with self.store.edit() as state:
                state.uncertain -= Counter({job.item: count})
                state.running[job.item] += count
                if self.rolling or job.plan_key or job.priority:
                    state.planner_start(running.batch, self.count_on_start)
                state.running_buildings.setdefault(job.item, {})[building.value] = visible[building]
                started = time.time()
                state.slots.append(Slot(building.value, running.slot, job.item, count, started, state.updated))
                if self.rolling:
                    checks = state.building_checks
                    key = building.value
                    checks[key] = max(started, checks.get(key, 0)) + running.batch.seconds
                    state.next_check = min(checks.values())
                else:
                    state.next_check = min(estimated_check(state.slots), started + 300)
                state.issued = sorted(self.issued)
            active[building].append(running)
            free_at[building] = max(free_at[building], time.time()) + running.batch.seconds
            for key, cost in job.inputs:
                available[key] -= cost * count
            pending.remove(job)
            if job.quantity > count:
                schedule = None
                pending.append(replace(job, quantity=job.quantity - count))
        return active

    def _can_replan(self, state):
        """Only inspect queues to prevent a duplicate start for an outstanding shortage."""
        jobs = [job for job in state.schedule().jobs if job.item in state.running]
        # MAX and already credited targets have no pending request to reconstruct.
        for item, count in state.planner_wave.items():
            if item not in {j.item for j in jobs}:
                jobs.append(Batch(item, count, ()))
        if not state.running.keys() <= {job.item for job in jobs}:
            return False
        visible = self._index(jobs, exhaustive=True)
        try:
            for job in jobs:
                # With no surviving slot or building record, any eligible type could have been used.
                required = state.running_buildings.get(job.item) or dict.fromkeys(job.recipe.buildings, 1)
                if any(visible[b] < count for b, count in required.items()):
                    return False
            for building, locations in self.locations.items():
                for location in locations:
                    if not self._open(building, location=location).idle():
                        return False
            return True
        finally:
            self._finish_visit()

    def _finish_wave(self, state, *, started=False, threshold=math.inf, should_yield=None):
        """Always scan on return, even if the original slots or ETA say work is outstanding."""
        if started:
            self._finish_visit()
            delay = state.next_check - time.time()
            if delay > threshold:
                return Visit(state.next_check)
            if should_yield and should_yield():
                return Visit(state.next_check, yielded=True)
            if delay > 0:
                self.task.sleep(min(10, delay))

        best = None
        stalls = 0
        for _ in self.task.loop(86400, yield_frame=False, raise_if_time_out=False):
            self.task.executor.check_enabled()
            state, missing = self._scan(state, settle=True)
            if state.uncertain:
                raise HomeReadError(self.task.tr("上次开工结果不明，请核对生产槽后更新背包库存。"))
            if not missing:
                return Visit(progressed=True)
            if self._can_replan(state):
                with self.store.edit(account=state.account) as current:
                    if (
                        current.updated != state.updated
                        or current.running != state.running
                        or current.running_buildings != state.running_buildings
                        or current.uncertain
                    ):
                        raise HomeReadError(self.task.tr("运行记录已变化，请重新核对。"))
                    current.finish_planner_wave()
                    current.running.clear()
                    current.running_buildings.clear()
                    current.wave_stock = None
                return Visit(progressed=True)

            remaining = missing.total()
            interval = max(5, min(120, max(Batch(k, n, ()).seconds for k, n in missing.items()) / 2))
            self.task.log_info(f"Backpack shortfall: {dict(missing)}, recheck interval {interval:g}s")
            if should_yield:
                return Visit(time.time() + interval, remaining=remaining)
            if best is None or remaining < best:
                if best is not None and (session := vars(self.task).get("queue_context")):
                    session.progress()
                best, stalls = remaining, 0
            else:
                stalls += 1
                if stalls >= 6:
                    break
            self.task.sleep(interval)
        self.task.log_info(self.task.tr("已停止。下次运行时会继续处理已开工的批次。"))
        return Visit(remaining=state.running.total())

    def _remaining_slots(self, building, rows):
        """Only retire a collected prefix after identifying the surviving queue."""
        candidates = self.locations[building]
        if not candidates:
            raise HomeReadError(f"{building.value}: building not found")
        matches = []
        occupied = False
        for location in candidates:
            worker = self._open(building, location=location)
            _, free = worker.panel.read_queue("production slots after claim")
            count = QUEUE_CAPACITY - free
            if not count:
                continue
            if len(candidates) == 1 and count == len(rows):
                return count
            occupied = True
            if count > len(rows):
                continue
            suffix = [Running(Batch(s.item, s.quantity, ()), i, s.started) for i, s in enumerate(rows[-count:])]
            if worker.matches_slots(suffix):
                matches.append(count)
        if not occupied:
            return 0
        if len(matches) != 1:
            raise HomeReadError(f"{building.value}: {len(matches)} matching queues")
        return matches[0]

    def _collect_due(self, state):
        # claim_home collects across buildings. A receipt alone cannot identify which
        # slots disappeared, especially after manual production or a restart.
        checks = state.building_checks or building_ends(state.slots)
        started = time.time()
        reason = "unconfirmed start" if state.uncertain else f"{started - min(checks.values()):.0f}s after due"
        self.task.log_info(f"Rolling production visit: {reason}")
        try:
            scanned, _ = self._scan(state)
        except HomeReadError as exc:
            raise BatchReviewRequired(str(exc)) from exc
        groups = defaultdict(list)
        for row in state.slots:
            groups[HomeBuilding(row.building)].append(row)
        self._locate([(b,) for b in groups], exhaustive=True)
        positions = {}
        for building, rows in groups.items():
            key = building.value
            try:
                count = self._remaining_slots(building, rows)
                # Completed slots leave from the front. Preserve the verified tail.
                positions.update((s.id, i) for i, s in enumerate(rows[len(rows) - count :]))
            except HomeReadError as exc:
                positions.update((s.id, s.index) for s in rows)
                self.task.log_warning(f"Retaining production slots: {exc}")
            if checks[key] <= started:
                # A delayed queue or an unreadable panel must not cause an immediate wake loop.
                checks[key] = time.time() + 300
        self._finish_visit()
        with self.store.edit(account=scanned.account) as updated:
            if updated.slots != scanned.slots or updated.updated != scanned.updated:
                raise HomeReadError(self.task.tr("运行记录已变化，请重新核对。"))
            updated.retain_slots(positions, checks)
        if not updated.slots and not updated.pending:
            self.issued.clear()
        self.task.log_info(f"Rolling production: kept {len(updated.slots)}/{len(state.slots)} slots")
        return updated

    def advance(self, *, threshold=math.inf, should_yield=None, refresh=False, allow_equip_prep=False, policy=None):
        """Visit at most one production wave. A later visit rebuilds all UI coordinates."""
        state = self.store.read()
        # Ordinary requests retain upstream receipt accounting. Finish mixed
        # waves before starting a new rolling run of planner-only batches.
        if self.rolling and state.rolling_slots:
            if not state.uncertain and rolling_check(state) > time.time():
                return Visit(rolling_check(state))
            state = self._collect_due(state)
            if state.slots and any(not r.plan_key for r in state.pending):
                return Visit(state.next_check)
        elif state.running:
            visit = self._finish_wave(state, threshold=threshold, should_yield=should_yield)
            if not allow_equip_prep:
                self._clear_equip_prep()
            return visit
        if not allow_equip_prep:
            self._clear_equip_prep()
            state = self.store.read()
        self.issued.update(state.issued)
        if any(r.expires and r.expires <= time.time() for r in state.pending):
            with self.store.edit() as state:
                state.expire(time.time())
        if (
            refresh
            or (self.rolling and state.uncertain)
            or (
                not state.uncertain
                and (not state.updated or state.stale or (policy and time.time() - state.updated >= 900))
            )
        ):
            state = self.refresh()
        if state.uncertain:
            raise HomeReadError(self.task.tr("上次开工结果不明，请核对生产槽后更新背包库存。"))

        # A receipt for an ordinary stock-based request cannot also pay a planner target.
        ordinary = {k for r in state.pending if not r.plan_key for k in output_ids(r.item)}

        if any(not r.plan_key for r in state.pending):
            self.rolling = False

        def schedule(particles=None):
            plan = planning.inventory_plan(state, *policy, particles=particles) if policy else state.schedule(particles)
            plan.jobs = [j for j in plan.jobs if not ((j.plan_key or j.priority) and j.item in ordinary)]
            if self.rolling:
                plan.jobs = [j for j in plan.jobs if j.item not in state.running]
            return plan

        plan = schedule()
        if not plan.jobs:
            if state.slots:
                return Visit(state.next_check)
            waiting = any(r.item not in state.held_starts for r in state.pending)
            if waiting:
                self.task.log_warning(self.task.tr("原料不足，已保留请求。"))
            return Visit(blocked=waiting)
        visible = self._index(plan.jobs, exhaustive=True) if state.slots else self._index(plan.jobs)
        for row in state.slots:
            self.locations.pop(HomeBuilding(row.building), None)
        source = planning.with_reserves(state, policy[0]) if policy else state
        available = source.stock - state.delivery
        if any(k == PARTICLES for j in plan.jobs for k, _ in j.inputs):
            available[PARTICLES] = self._particles(plan)
            plan = schedule(available[PARTICLES])
        active = self._dispatch(plan.jobs, available, visible)
        if self.rolling and (active or state.slots):
            self._finish_visit()
            return Visit(self.store.read().next_check)
        if not active:
            self._finish_visit()
            if policy and any(j.priority for j in plan.jobs):
                return Visit(blocked=True)
            if all(j.price for j in plan.jobs):
                return Visit(blocked=bool(self.store.read().pending))
            raise HomeReadError(self.task.tr("没有可用的建筑、空位或原料，已保留请求。"))
        return self._finish_wave(self.store.read(), started=True, threshold=threshold, should_yield=should_yield)

    def _forge_one(self, req: EquipRequest, reserved: Counter[int]) -> ForgeRunResult:
        target = EQUIPMENT_TARGETS_BY_ID[req.item]
        expected = req

        def save(result: ForgeRunResult, *, final: bool = False) -> None:
            nonlocal expected
            with self.store.edit() as state:
                entry = next((r for r in state.equip_requests if r.item == req.item), None)
                if entry is None or entry != expected or state.delivery != reserved:
                    raise HomeReadError(self.task.tr("运行记录已变化，请重新核对。"))
                # The initial notification precedes claim_home. Even an interrupted
                # forge can change the ordinary backpack and its next delta.
                state.stale = True
                if result.checked:
                    entry.current = state.equip_stock[req.item] = result.current_count
                    entry.checked = True
                if final and result.status is ForgeStatus.COMPLETED:
                    state.remove_equipment_request(req.item)
                    return
                if result.baseline is not None:
                    entry.baseline = result.baseline
                entry.done = min(entry.quantity, max(0, result.done))
                entry.started = req.started + result.started
                entry.in_flight = result.in_flight if not final or result.status is ForgeStatus.UNCONFIRMED else 0
                entry.recipe = result.active_recipe_key or ""
                entry.status = result.status.value
                expected = replace(entry)

        result = None
        try:
            result = ForgeRunner(self.task, reserved=reserved).run(
                target,
                (req.baseline or 0) + req.quantity,
                additional=req.quantity,
                baseline=req.baseline,
                done=req.done,
                on_progress=save,
            )
            save(result, final=True)
            return result
        finally:
            if result is None and expected.status == ForgeStatus.IN_PROGRESS.value:
                with self.store.edit() as state:
                    for entry in state.equip_requests:
                        if entry == expected:
                            entry.in_flight = 0
                            entry.status = ""
                            break

    @staticmethod
    def _has_craftable_equipment_intermediates(entry: EquipRequest, skip_recipes: set[str]) -> bool:
        target = EQUIPMENT_TARGETS_BY_ID[entry.item]
        for cand in target.candidates:
            if cand.recipe_key in skip_recipes:
                continue
            for slot in cand.recipe.ingredients:
                for option in slot.options:
                    if option.item.item_id in TERMINAL_RECIPES:
                        return True
        return False

    def _clear_equip_prep(self, owner: str | None = None) -> None:
        """Drop idle temporary equipment-prep requests without disturbing active waves."""
        if not any(r.source == "equip" and (owner is None or r.owner == owner) for r in self.store.read().requests):
            return
        with self.store.edit() as current:
            if current.running or current.uncertain:
                return
            kept = []
            for r in current.requests:
                if r.source == "equip" and (owner is None or r.owner == owner):
                    if r.item in current.request_base:
                        current.request_base[r.item] += r.done
                    continue
                kept.append(r)
            if len(kept) != len(current.requests):
                current.requests = kept
                retained = {k for r in kept for k in output_ids(r.item)}
                current.request_base = Counter({k: v for k, v in current.request_base.items() if k in retained})

    def _prepare_equipment_materials(
        self,
        req: EquipRequest,
        *,
        skip_recipes: set[str],
        allow_refresh: bool,
    ) -> tuple[bool, bool]:
        """Craft missing intermediate backpack inputs for ``req`` before or between forge waves."""
        owner = f"equip:{req.item}"
        self._clear_equip_prep(owner)
        state = self.store.read()
        if state.uncertain or state.running:
            return False, False
        if not state.updated or state.stale:
            if not allow_refresh or not self._has_craftable_equipment_intermediates(req, skip_recipes):
                return False, False
            state = self.refresh(replenish=False)
        if state.uncertain or state.running:
            return False, False
        entry = next((r for r in state.equip_requests if r.item == req.item), None)
        if entry is None or entry.remaining <= 0:
            return False, False

        available = state._available_stock(for_equipment=True, include_equip=False)
        target = EQUIPMENT_TARGETS_BY_ID[entry.item]
        chosen_needs: Counter[int] = Counter()
        for cand in target.candidates:
            if cand.recipe_key in skip_recipes:
                continue
            ready = max_ready_forging_quantity(cand.recipe, available, limit=entry.remaining)
            if ready >= entry.remaining:
                return False, False
            craftable = max_forging_quantity(cand.recipe, available, limit=entry.remaining)
            if craftable <= ready:
                continue
            needs = forging_direct_intermediates(cand.recipe, craftable, available)
            if needs:
                chosen_needs = needs
                break
        if not chosen_needs:
            return False, False

        with self.store.edit() as current:
            if current.uncertain or current.running:
                return False, False
            if any(r.source == "equip" and r.owner == owner for r in current.pending):
                return False, False
            for item_id, qty in chosen_needs.items():
                current.request(item_id, qty, source="equip", kiln=False)
                current.requests[-1].owner = owner

        progressed = False
        try:
            for _ in self.task.loop(float("inf"), yield_frame=False):
                self.task.executor.check_enabled()
                visit = self.advance(allow_equip_prep=True)
                if visit.remaining:
                    return progressed, True
                if visit.progressed:
                    progressed = True
                    continue
                break
        finally:
            self._clear_equip_prep(owner)
        return progressed, False

    def _run_equipment(self) -> bool:
        for req in self.store.read().equip_requests:
            self.task.executor.check_enabled()
            skip_recipes: set[str] = set()
            prepared_skip: frozenset[str] | None = None
            if req.baseline is None:
                progressed, paused = self._prepare_equipment_materials(
                    req, skip_recipes=skip_recipes, allow_refresh=False
                )
                if paused:
                    return False
                if progressed:
                    prepared_skip = frozenset(skip_recipes)
            for _ in self.task.loop(float("inf"), yield_frame=False):
                self.task.executor.check_enabled()
                state = self.store.read()
                current = next((r for r in state.equip_requests if r.item == req.item), None)
                if current is None:
                    break
                if any(r.needs_review for r in state.equip_requests):
                    raise HomeReadError(self.task.tr("批次待核对"))
                result = self._forge_one(current, state.delivery)
                skip_recipes.update(result.locked_recipes)
                if result.status is ForgeStatus.COMPLETED:
                    break
                if result.status is ForgeStatus.OUT_OF_MATERIALS:
                    if result.started > 0:
                        prepared_skip = None
                    current_skip = frozenset(skip_recipes)
                    if prepared_skip != current_skip:
                        progressed, paused = self._prepare_equipment_materials(
                            current, skip_recipes=skip_recipes, allow_refresh=True
                        )
                        if paused:
                            return False
                        if progressed:
                            prepared_skip = current_skip
                            continue
                    self.task.log_warning(f"{result.equipment.item.name}: {self.task.tr(result.status.value)}")
                    break
                if result.status in (ForgeStatus.RECIPE_LOCKED, ForgeStatus.RECIPE_NOT_FOUND):
                    self.task.log_warning(f"{result.equipment.item.name}: {self.task.tr(result.status.value)}")
                    break
                raise HomeReadError(self.task.tr(result.status.value))
        return True

    def run(self, *, refresh=False, include_equipment=True) -> bool:
        """Return False when an unfinished confirmed wave needs another visit."""
        self._clear_equip_prep()
        state = self.store.read()
        if include_equipment and any(r.needs_review for r in state.equip_requests):
            if state.running:
                self._finish_wave(state)
                self._clear_equip_prep()
            raise HomeReadError(self.task.tr("批次待核对"))
        if refresh or state.has_item_work or state.deliver_after:
            for _ in self.task.loop(float("inf"), yield_frame=False):
                self.task.executor.check_enabled()
                visit = self.advance(refresh=refresh)
                refresh = False
                if visit.remaining:
                    return False
                if not visit.progressed:
                    break
        return not include_equipment or self._run_equipment()
