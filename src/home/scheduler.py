"""Unified wave scheduler coordinating planning, building crafters, and tab-batch verification."""

import math
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from src.data.home_buildings import HomeBuilding
from src.data.home_forging import EQUIPMENT_TARGETS_BY_ID
from src.data.home_orders import FOOD_PRIORITIES, PARTICLE_IDS, output_ids
from src.data.page import page_home
from src.home.buildings import BuildingNavigator
from src.home.crafter import BuildingCrafter, EnqueueResult, EnqueueStatus, OrdinaryCrafter, crafter_for
from src.home.forge import ForgeTargetingOccupiedError
from src.home.harvest import claim_home
from src.home.planner import (
    PARTICLES,
    REGULAR_TABS,
    ExecutionPlan,
    PlannedJob,
    TabKey,
    item_output_tabs,
    plan_orders,
    recipe_input_tabs,
)
from src.home.production import QUEUE_CAPACITY, BatchUnconfirmed
from src.home.reading import HomeReadError
from src.home.terminal import MAX_QUANTITY, ScanOutcome, TerminalState, terminal_store
from src.home.verifier import HomeVerifier
from src.image.home_buildings import building_scroll_distance
from src.interaction.cloud_game import CloudInteraction


@dataclass(frozen=True)
class Visit:
    check_at: float = 0
    yielded: bool = False
    progressed: bool = False
    blocked: bool = False
    remaining: int = 0
    materials_consumed: bool = False


@dataclass(slots=True)
class _DispatchOutcome:
    active: dict[HomeBuilding, list[EnqueueResult]] = field(default_factory=lambda: defaultdict(list))
    replan_needed: bool = False
    short_only: bool = False


class TerminalScheduler:
    """Schedule item and equipment waves with merged tab verification and Super Queue yielding."""

    def __init__(self, task, store=terminal_store):
        self.store = store
        self.issued: set[int] = set()
        self.task = task
        self.nav = BuildingNavigator(task)
        self.verifier = HomeVerifier(task)
        self.locations: defaultdict[HomeBuilding, list] = defaultdict(list)
        self.page = 0
        self.current: BuildingCrafter | None = None

    def _index_buildings(
        self,
        buildings: set[HomeBuilding],
        *,
        exhaustive: bool = False,
        ready: Callable[[], bool] | None = None,
    ) -> Counter[HomeBuilding]:
        if not buildings:
            return Counter()
        self.locations.clear()
        self.page = 0
        self.nav.ensure_list()
        visible: Counter[HomeBuilding] = Counter()
        cloud = isinstance(getattr(getattr(self.task, "executor", None), "interaction", None), CloudInteraction)
        previous = None
        seen: defaultdict[HomeBuilding, list[tuple[float, float]]] = defaultdict(list)
        offset = 0
        for page in range(self.nav.MAX_SCROLLS):
            if page and self.nav.scroll(down=True):
                break
            self.page = page
            frame = self.nav.list_frame()
            if cloud:
                if previous is not None:
                    distance = building_scroll_distance(previous, frame)
                    if distance is None:
                        seen.clear()
                        offset = 0
                    else:
                        offset += distance
                previous = frame.copy()
            for building in buildings:
                cards = self.nav.cards(building, frame)
                visible[building] = max(visible[building], len(cards))
                for target in cards.values():
                    if cloud:
                        x, y = target.center()
                        y += offset
                        if any(abs(x - a) < 12 and abs(y - b) < 14 for a, b in seen[building]):
                            continue
                        seen[building].append((x, y))
                    self.locations[building].append((page, target))
            if not exhaustive and (ready() if ready is not None else all(b in self.locations for b in buildings)):
                break
        self.task.log_info(f"Terminal building positions: { {b.value: len(v) for b, v in self.locations.items()} }")
        return visible

    def _index(self, jobs: list[PlannedJob], *, exhaustive: bool = False) -> Counter[HomeBuilding]:
        needed = {b for job in jobs for b in job.buildings}
        return self._index_buildings(
            needed,
            exhaustive=exhaustive,
            ready=lambda: all(any(b in self.locations for b in j.buildings) for j in jobs),
        )

    def _close(self) -> None:
        if self.current:
            self.nav.close()
            self.current = None

    def _open(self, building: HomeBuilding, *, location=None) -> BuildingCrafter:
        if location is None and self.current and self.current.building == building:
            return self.current
        self._close()
        page, target = location if location is not None else self.locations[building][0]
        self.nav.seek(self.page, page)
        self.page = page
        self.nav.open(building, target)
        self.current = crafter_for(self.nav, building)
        return self.current

    def _finish_visit(self) -> None:
        self._close()
        self.nav.leave_list()
        if self.task.ui_ensure(page_home) is False:
            raise HomeReadError("Could not leave production")
        self.locations.clear()
        self.page = 0

    @staticmethod
    def _wave_changed(current: TerminalState, expected: TerminalState) -> bool:
        return (
            current.updated != expected.updated
            or current.stock != expected.stock
            or current.wave_stock != expected.wave_stock
            or current.running != expected.running
            or current.uncertain != expected.uncertain
        )

    def _notify_queue_progress(self) -> None:
        ctx = vars(self.task).get("queue_context")
        if ctx is not None and callable(progress := getattr(ctx, "progress", None)):
            progress()

    def refresh(self, *, collected: bool = False, replenish: bool = True) -> TerminalState:
        """Collect home output and perform a full regular backpack scan."""
        state = self.store.read()
        if not collected and not state.has_item_work:
            self.issued.clear()
        current, _ = self._scan_full(state, collected=collected, replenish=replenish)
        return current

    def _scan_full(
        self,
        state: TerminalState,
        *,
        collected: bool = False,
        replenish: bool = True,
    ) -> tuple[TerminalState, ScanOutcome]:
        with self.store.edit(account=state.account) as current:
            if self._wave_changed(current, state):
                raise HomeReadError(self.task.tr("运行记录已变化，请重新核对。"))
            current.mark_stale()
            if current.has_item_work:
                self.issued.update(current.issued)
                self.issued.update(r.target for r in current.item_requests if r.source == "rule")
            else:
                current.issued.clear()
        scan = self.verifier.scan_full_regular(claim=not collected)
        with self.store.edit(account=state.account) as current:
            if self._wave_changed(current, state):
                raise HomeReadError(self.task.tr("运行记录已变化，请重新核对。"))
            outcome = current.apply_full_scan(scan.bag_counts)
            if replenish:
                current.replenish(self.issued)
            current.issued = sorted(self.issued) if current.has_item_work else []
            return current, outcome

    def _verify_tabs(
        self,
        state: TerminalState,
        tabs: set[TabKey],
        *,
        equip_ids: set[int] | None = None,
        collected: bool = False,
        replenish: bool = False,
    ) -> tuple[TerminalState, ScanOutcome]:
        """Scan only the specified ingredient + output tabs in one backpack visit."""
        scan_tabs = set(tabs)
        scan_equip_ids = set(equip_ids or ())
        equip_slots = {tab_id for kind, tab_id in scan_tabs if kind == "equip"}
        equip_slots.update(EQUIPMENT_TARGETS_BY_ID[eid].slot for eid in scan_equip_ids)
        if equip_slots:
            for req in state.equip_requests:
                if req.verify_output and EQUIPMENT_TARGETS_BY_ID[req.target].slot in equip_slots:
                    scan_equip_ids.add(req.target)
            for slot in equip_slots:
                scan_tabs.add(("equip", slot))
        with self.store.edit(account=state.account) as current:
            if self._wave_changed(current, state):
                raise HomeReadError(self.task.tr("运行记录已变化，请重新核对。"))
            current.mark_tabs_stale(scan_tabs)
            self.issued.update(current.issued)
            self.issued.update(r.target for r in current.item_requests if r.source == "rule")
        scan = self.verifier.verify_tabs(scan_tabs, equip_ids=scan_equip_ids, claim=not collected)
        with self.store.edit(account=state.account) as current:
            if self._wave_changed(current, state):
                raise HomeReadError(self.task.tr("运行记录已变化，请重新核对。"))
            outcome = current.apply_tab_scan(
                scan.tabs,
                scan.bag_counts,
                scan.equip_counts,
                full_regular=scan.full_regular,
            )
            if replenish and scan.full_regular:
                current.replenish(self.issued)
            current.issued = sorted(self.issued) if current.has_item_work else []
            return current, outcome

    def _particles(self, jobs, required: int | None = None) -> int:
        if HomeBuilding.ELEMENTAL_KILN not in self.locations:
            return 0
        job = next(j for j in jobs if any(k == PARTICLES for k, _ in j.inputs))
        worker = self._open(HomeBuilding.ELEMENTAL_KILN)
        assert isinstance(worker, OrdinaryCrafter)
        return worker.particle_stock(job.recipe, job.quantity if required is None else required)

    def fulfil_orders(self, orders, *, kiln: bool, followup: bool = False) -> int:
        """Share the board's harvest and baseline scan to reserve complete deliverable cards."""
        state = self.refresh(collected=True, replenish=False)
        if any(b.recipe_kind == "item" for b in state.running):
            return 0
        if state.uncertain:
            raise HomeReadError(self.task.tr("上次开工结果不明，请核对生产槽后更新背包库存。"))
        stock = state.stock.copy()
        if any(state.stock[pid] for pid in PARTICLE_IDS):
            stock[PARTICLES] = sum(state.stock[pid] for pid in PARTICLE_IDS)
        accepted, plan = plan_orders(orders, stock, kiln=kiln)
        if plan.jobs:
            buildings = {b for j in plan.jobs for b in j.recipe.buildings}
            self._index_buildings(buildings)
            if plan.used[PARTICLES] and PARTICLES not in stock:
                stock[PARTICLES] = self._particles(plan.jobs, plan.used[PARTICLES])
            if PARTICLES in stock or any(self.locations.keys().isdisjoint(j.recipe.buildings) for j in plan.jobs):
                accepted, plan = plan_orders(orders, stock, kiln=kiln, buildings=self.locations.keys())
            self._finish_visit()
        with self.store.edit() as current:
            current.order(plan.targets + plan.kept, kiln=kiln, followup=accepted if followup else ())
            current.replenish(self.issued)
        return len(accepted)

    @staticmethod
    def _select_wave_jobs(jobs: list[PlannedJob]) -> list[PlannedJob]:
        """Select a conflict-free parallel wave: never produce and consume the same verified item."""
        verified_items = [
            j for j in jobs if j.recipe_kind == "item" and j.verify_output and j.target not in FOOD_PRIORITIES
        ]
        verified_products = {j.target for j in verified_items}

        wave: list[PlannedJob] = []
        for job in verified_items:
            if all(key not in verified_products for key, _ in job.inputs):
                wave.append(job)

        verified_inputs = {key for job in wave for key, _ in job.inputs}
        occupied = verified_products | {key for job in verified_items for key, _ in job.inputs}

        for job in jobs:
            if job.recipe_kind == "item" and job.verify_output and job.target in FOOD_PRIORITIES:
                affected = set(output_ids(job.target))
                affected.update(o.item.item_id for s in job.recipe.ingredients if s.affects_quality for o in s.options)
                if occupied.isdisjoint(affected):
                    wave.append(job)
                    verified_inputs.update(key for key, _ in job.inputs)
                occupied.update(affected)

        for job in jobs:
            if job.recipe_kind == "forge" and job.verify_output:
                all_forge_non_particles = {
                    opt.item.item_id
                    for slot in job.recipe.ingredients
                    for opt in slot.options
                    if opt.item.item_type != 10
                }
                if not all(key not in verified_products for key, _ in job.inputs):
                    continue
                if not all_forge_non_particles.isdisjoint(verified_products):
                    continue
                wave.append(job)
                for key, _ in job.inputs:
                    verified_inputs.add(key)
                    occupied.add(key)
                    if key in PARTICLE_IDS:
                        verified_inputs.add(PARTICLES)
                        occupied.add(PARTICLES)

        for job in jobs:
            if job.recipe_kind == "item" and not job.verify_output:
                direct_inputs = {
                    PARTICLES if opt.item.item_type == 10 else opt.item.item_id
                    for slot in job.recipe.ingredients
                    for opt in slot.options
                }
                direct_outputs = set(output_ids(job.target))
                if (
                    all(key not in verified_products for key, _ in job.inputs)
                    and direct_inputs.isdisjoint(verified_products)
                    and direct_inputs.isdisjoint(verified_inputs)
                    and direct_outputs.isdisjoint(occupied)
                ):
                    wave.append(job)
            elif job.recipe_kind == "forge" and not job.verify_output:
                all_forge_non_particles = {
                    opt.item.item_id
                    for slot in job.recipe.ingredients
                    for opt in slot.options
                    if opt.item.item_type != 10
                }
                all_forge_inputs = {opt.item.item_id for slot in job.recipe.ingredients for opt in slot.options}
                uses_particles = any(
                    opt.item.item_type == 10 for slot in job.recipe.ingredients for opt in slot.options
                )
                if (
                    all(key not in verified_products for key, _ in job.inputs)
                    and all_forge_non_particles.isdisjoint(verified_products)
                    and all_forge_inputs.isdisjoint(verified_inputs)
                    and not (uses_particles and PARTICLES in verified_inputs)
                ):
                    wave.append(job)
        return wave

    def _dispatch(
        self,
        plan: ExecutionPlan,
        available: Counter[int],
        visible: Counter[HomeBuilding],
        *,
        refreshed_short_rids: set[str] | None = None,
        skipped_recipes: set[tuple[str, int, str]] | None = None,
        cooling_buildings: set[HomeBuilding] | None = None,
    ) -> _DispatchOutcome:
        """Dispatch parallel batches across buildings (both ordinary workshops and forge)."""
        outcome = _DispatchOutcome()
        skipped = set() if skipped_recipes is None else skipped_recipes
        pending = [
            j for j in self._select_wave_jobs(plan.jobs) if (j.recipe_kind, j.recipe_id, j.recipe_key) not in skipped
        ]
        full: set[HomeBuilding] = set(cooling_buildings) if cooling_buildings else set()
        saw_short = False
        refreshed = set() if refreshed_short_rids is None else refreshed_short_rids

        for _ in self.task.loop(3600, yield_frame=False):
            choices = [
                (j, [b for b in j.buildings if b in self.locations and b not in full])
                for j in pending
                if j.available(available) > 0
            ]
            choices = [(j, bs) for j, bs in choices if bs]
            if not choices:
                outcome.short_only = saw_short and not outcome.active and not outcome.replan_needed
                return outcome

            job, buildings = min(choices, key=lambda pair: (len(pair[1]), -pair[0].seconds))
            building = min(
                buildings,
                key=lambda b: (len(outcome.active.get(b, ())), sum(b in bs for _, bs in choices), b),
            )
            quantity = min(MAX_QUANTITY, job.available(available))
            if job.batch_limit is not None:
                quantity = min(quantity, job.batch_limit)
            dispatched_job = replace(job, quantity=quantity)
            worker = self._open(building)

            uncertain_ids: list[str] = []

            def before_start(
                actual: int,
                cur_job=dispatched_job,
                cur_building=building,
                ids=uncertain_ids,
            ) -> None:
                with self.store.edit() as st:
                    entry = st.reserve_start(cur_job, cur_building, actual)
                    ids.append(entry.id)

            res = worker.enqueue(dispatched_job, before_start=before_start)

            if res.status is EnqueueStatus.QUEUE_FULL:
                if building not in outcome.active and len(self.locations[building]) > 1:
                    self._close()
                    self.locations[building].pop(0)
                else:
                    full.add(building)
                continue

            if res.status is EnqueueStatus.ENQUEUED:
                count = res.quantity
                with self.store.edit() as st:
                    st.confirm_start(
                        uncertain_ids[-1],
                        job=dispatched_job,
                        building=building,
                        slot=res.slot,
                        count=count,
                        visible_buildings=visible[building],
                    )
                    st.issued = sorted(self.issued)
                outcome.active[building].append(res)
                if not job.direct_run or job.constrained_by_delivery:
                    for key, cost in job.inputs:
                        spent = cost * count
                        available[key] = max(0, available[key] - spent)
                        if key == PARTICLES:
                            pool = available[PARTICLES]
                            for pid in PARTICLE_IDS:
                                if available[pid] > pool:
                                    available[pid] = pool
                        elif key in PARTICLE_IDS:
                            available[PARTICLES] = max(0, available[PARTICLES] - spent)
                            pool = available[PARTICLES]
                            for pid in PARTICLE_IDS:
                                if available[pid] > pool:
                                    available[pid] = pool
                pending.remove(job)
                if job.recipe_kind == "item" and job.quantity > count:
                    pending.append(replace(job, quantity=job.quantity - count))
                elif job.recipe_kind == "forge" and (
                    res.slot + count >= QUEUE_CAPACITY or count < dispatched_job.quantity
                ):
                    full.add(building)
                continue

            if res.status is EnqueueStatus.RECIPE_LOCKED:
                with self.store.edit() as st:
                    for req in st.requests:
                        if req.id in job.request_ids:
                            if job.recipe_key and job.recipe_key not in req.locked_recipes:
                                req.locked_recipes.append(job.recipe_key)
                            req.status = "该套装或难度尚未解锁"
                self.task.log_warning(f"{building.value}: {res.detail or '该套装或难度尚未解锁'}")
                pending.remove(job)
                if job.recipe_kind == "forge":
                    outcome.replan_needed = True
                continue

            if res.status is EnqueueStatus.RECIPE_NOT_FOUND:
                with self.store.edit() as st:
                    for req in st.requests:
                        if req.id in job.request_ids:
                            req.status = "未找到配方"
                self.task.log_warning(f"{building.value}: {res.detail or '未找到配方'}")
                skipped.add((job.recipe_kind, job.recipe_id, job.recipe_key))
                pending.remove(job)
                continue

            if res.status is EnqueueStatus.INSUFFICIENT_MATERIALS:
                unseen = [rid for rid in job.request_ids if rid not in refreshed]
                if job.verify_output and unseen:
                    refreshed.update(unseen)
                    input_tabs = recipe_input_tabs(job.recipe)
                    if input_tabs:
                        with self.store.edit() as st:
                            st.mark_tabs_stale(input_tabs)
                        self.task.log_warning(
                            f"{building.value}: {res.detail or 'Insufficient materials'}; refreshing input tabs"
                        )
                        pending.remove(job)
                        outcome.replan_needed = True
                        continue
                with self.store.edit() as st:
                    for req in st.requests:
                        if req.id in job.request_ids:
                            req.status = "原材料不足"
                self.task.log_warning(f"{building.value}: {res.detail or 'Insufficient materials'}")
                pending.remove(job)
                saw_short = True
                continue

            if res.status is EnqueueStatus.TARGETING_SLOT_OCCUPIED:
                raise ForgeTargetingOccupiedError(self.task.tr("锻造定向槽非空，请清空后再试。"))

            if res.status is EnqueueStatus.BATCH_UNCONFIRMED:
                raise BatchUnconfirmed(res.detail or self.task.tr("上次开工结果不明，请核对生产槽后更新背包库存。"))

        outcome.short_only = saw_short and not outcome.active and not outcome.replan_needed
        return outcome

    def _idle_replan_clear(self, state: TerminalState, *, include_equipment: bool = True) -> bool:
        """Return True only when every building running the current wave is visible and idle."""
        scoped = state.running if include_equipment else [b for b in state.running if b.recipe_kind == "item"]
        required: dict[HomeBuilding, int] = {}
        for batch in scoped:
            building = HomeBuilding(batch.building)
            required[building] = max(required.get(building, 0), batch.visible_buildings)
        if not required:
            return True
        has_forge = include_equipment and any(b.recipe_kind == "forge" and b.verify_output for b in scoped)
        running_items = {b.target for b in scoped if b.recipe_kind == "item" and b.verify_output}
        replan_targets = {
            j.target for j in state.plan_execution(include_equipment=include_equipment, check_freshness=False).jobs
        }
        if not has_forge and (not running_items or not (running_items <= replan_targets)):
            return False
        visible = self._index_buildings(set(required), exhaustive=True)
        try:
            if any(visible[b] < count for b, count in required.items()):
                return False
            for building, locations in self.locations.items():
                if any(not self._open(building, location=location).idle() for location in locations):
                    return False
            return True
        finally:
            self._finish_visit()

    def _finish_wave(
        self,
        state: TerminalState,
        *,
        started: bool = False,
        threshold: float = math.inf,
        should_yield=None,
        include_equipment: bool = True,
    ) -> Visit:
        """Wait/yield for active batches, then verify only the wave's ingredient and output tabs."""

        def scoped_batches(cur: TerminalState):
            return cur.running if include_equipment else [b for b in cur.running if b.recipe_kind == "item"]

        if started:
            self._finish_visit()
            scoped = scoped_batches(state)
            if not scoped:
                return Visit(progressed=True)
            check_at = state.next_check if include_equipment else min(b.eta_at for b in scoped)
            delay = check_at - time.time()
            if delay > threshold:
                return Visit(check_at)
            if should_yield and should_yield():
                return Visit(check_at, yielded=True)
            if delay > 0:
                self.task.sleep(min(10, delay))

        best: int | None = None
        stalls = 0
        for _ in self.task.loop(86400, yield_frame=False, raise_if_time_out=False):
            self.task.executor.check_enabled()
            state = self.store.read()
            scoped = scoped_batches(state)
            if not scoped:
                if state.uncertain:
                    raise HomeReadError(self.task.tr("上次开工结果不明，请核对生产槽后更新背包库存。"))
                return Visit(progressed=True)

            verified_batches = [b for b in scoped if b.verify_output]
            if not verified_batches:
                # Direct (unverified) cooldown batches only need slots cleared without scanning backpack.
                earliest = min(b.eta_at for b in scoped)
                delay = earliest - time.time()
                if delay > 0:
                    if should_yield:
                        return Visit(earliest, remaining=sum(r.remaining for r in state.pending))
                    self.task.sleep(min(10, delay))
                    continue
                claim_home(self.task)
                now = time.time()
                with self.store.edit(account=state.account) as current:
                    if self._wave_changed(current, state):
                        raise HomeReadError(self.task.tr("运行记录已变化，请重新核对。"))
                    current.running = [
                        b
                        for b in current.running
                        if b.verify_output or (not include_equipment and b.recipe_kind == "forge") or b.eta_at > now
                    ]
                    current.next_check = current._compute_next_check(now)
                    if not current.running and not current.uncertain:
                        current.wave_stock = None
                    still_uncertain = bool(current.uncertain)
                self._notify_queue_progress()
                if still_uncertain:
                    raise HomeReadError(self.task.tr("上次开工结果不明，请核对生产槽后更新背包库存。"))
                return Visit(progressed=True)

            tabs: set[TabKey] = set()
            equip_ids: set[int] = set()
            req_by_id = {r.id: r for r in state.pending}
            for batch in verified_batches:
                tabs.update(batch.verify_tabs)
                if batch.recipe_kind == "forge":
                    equip_ids.add(batch.target)
                for rid in batch.request_ids:
                    if (parent := req_by_id.get(rid)) is not None and parent.kind == "item":
                        tabs.update(item_output_tabs(parent.target))
            if state.deliver_after:
                tabs.update(
                    tab for key in state.delivery for tab in item_output_tabs(key) if not state.is_tab_fresh(tab)
                )

            state, outcome = self._verify_tabs(state, tabs, equip_ids=equip_ids)
            if state.uncertain:
                raise HomeReadError(self.task.tr("上次开工结果不明，请核对生产槽后更新背包库存。"))
            scoped = scoped_batches(state)
            if not scoped:
                if outcome.output_progressed or outcome.materials_consumed:
                    self._notify_queue_progress()
                return Visit(progressed=True, materials_consumed=outcome.materials_consumed)
            if not any(b.verify_output for b in scoped):
                # All verified batches settled; immediately handle any remaining unverified cooldown.
                if outcome.output_progressed or outcome.materials_consumed:
                    self._notify_queue_progress()
                continue

            if self._idle_replan_clear(state, include_equipment=include_equipment):
                with self.store.edit(account=state.account) as current:
                    if self._wave_changed(current, state) or current.uncertain:
                        raise HomeReadError(self.task.tr("运行记录已变化，请重新核对。"))
                    if include_equipment:
                        current.running.clear()
                    else:
                        current.running = [b for b in current.running if b.recipe_kind == "forge"]
                    still_active = {rid for b in current.running for rid in b.request_ids}
                    for req in current.requests:
                        if req.status == "制作中" and req.id not in still_active:
                            req.status = ""
                    current.next_check = current._compute_next_check(time.time())
                    if not current.running:
                        current.wave_stock = None
                if outcome.output_progressed or outcome.materials_consumed:
                    self._notify_queue_progress()
                return Visit(progressed=True, materials_consumed=outcome.materials_consumed)

            active_rids = {rid for b in scoped for rid in b.request_ids}
            active_targets = {("equip" if b.recipe_kind == "forge" else "item", b.target) for b in scoped}
            remaining = sum(
                r.remaining for r in state.pending if r.id in active_rids or (r.kind, r.target) in active_targets
            ) or sum(b.quantity for b in scoped)
            max_sec = max((max(10.0, b.eta_at - b.started_at) for b in scoped), default=60.0)
            interval = max(5.0, min(120.0, max_sec / 2))
            self.task.log_info(f"Active wave pending ({remaining} units), recheck interval {interval:g}s")
            if should_yield:
                return Visit(
                    time.time() + interval,
                    remaining=remaining,
                    materials_consumed=outcome.materials_consumed,
                )
            progressed = (
                outcome.output_progressed or outcome.materials_consumed or (best is not None and remaining < best)
            )
            if best is None or progressed:
                if outcome.materials_consumed or best is not None:
                    self._notify_queue_progress()
                best = remaining if best is None else min(best, remaining)
                stalls = 0
            else:
                stalls += 1
                if stalls >= 6:
                    break
            self.task.sleep(interval)

        self.task.log_info(self.task.tr("已停止。下次运行时会继续处理已开工的批次。"))
        scoped = scoped_batches(state)
        active_rids = {rid for b in scoped for rid in b.request_ids}
        active_targets = {("equip" if b.recipe_kind == "forge" else "item", b.target) for b in scoped}
        remaining = sum(
            r.remaining for r in state.pending if r.id in active_rids or (r.kind, r.target) in active_targets
        ) or sum(b.quantity for b in scoped)
        return Visit(remaining=remaining)

    def advance(
        self,
        *,
        threshold: float = math.inf,
        should_yield=None,
        refresh: bool = False,
        include_equipment: bool = True,
    ) -> Visit:
        """Advance at most one production wave (items and/or equipment)."""
        state = self.store.read()
        active_running = state.running if include_equipment else [b for b in state.running if b.recipe_kind == "item"]
        cooling_buildings: set[HomeBuilding] = set()
        if active_running:
            if refresh:
                with self.store.edit(account=state.account) as current:
                    if current.running:
                        current.mark_stale()
                state = self.store.read()
            now = time.time()
            if all(not b.verify_output and b.eta_at > now for b in active_running):
                cooling = {HomeBuilding(b.building) for b in active_running}
                probe = state.plan_execution(include_equipment=include_equipment, check_freshness=False)
                if any(not set(j.buildings) <= cooling for j in probe.jobs):
                    cooling_buildings = cooling
            if not cooling_buildings:
                return self._finish_wave(
                    state,
                    threshold=threshold,
                    should_yield=should_yield,
                    include_equipment=include_equipment,
                )

        self.issued.update(state.issued)
        if refresh and not active_running:
            state = self.refresh()
        elif (
            not active_running
            and state.deliver_after
            and not state.ready_to_deliver
            and not state.pending
            and not state.uncertain
        ):
            state = self.refresh(replenish=False)
        if state.uncertain:
            raise HomeReadError(self.task.tr("上次开工结果不明，请核对生产槽后更新背包库存。"))

        refreshed_short_rids: set[str] = set()
        skipped_recipes: set[tuple[str, int, str]] = set()
        for _ in range(32):
            plan = state.plan_execution(include_equipment=include_equipment)
            if plan.needed_fresh_tabs:
                if plan.needed_fresh_tabs >= REGULAR_TABS and not plan.needed_equip_ids:
                    state, _ = self._scan_full(state, replenish=True)
                else:
                    state, _ = self._verify_tabs(
                        state,
                        plan.needed_fresh_tabs,
                        equip_ids=plan.needed_equip_ids,
                        replenish=plan.needed_fresh_tabs >= REGULAR_TABS,
                    )
                if state.uncertain:
                    raise HomeReadError(self.task.tr("上次开工结果不明，请核对生产槽后更新背包库存。"))
                continue

            runnable_jobs = [
                j
                for j in plan.jobs
                if not set(j.buildings) <= cooling_buildings
                and (j.recipe_kind, j.recipe_id, j.recipe_key) not in skipped_recipes
            ]
            if not runnable_jobs:
                if cooling_buildings:
                    return self._finish_wave(
                        self.store.read(),
                        threshold=threshold,
                        should_yield=should_yield,
                        include_equipment=include_equipment,
                    )
                if plan.blocked_request_ids:
                    with self.store.edit(account=state.account) as current:
                        for req in current.requests:
                            if req.id in plan.locked_request_ids:
                                req.status = "该套装或难度尚未解锁"
                            elif req.id in plan.blocked_request_ids:
                                req.status = "原材料不足"
                if skipped_recipes:
                    raise HomeReadError(self.task.tr("没有可用的建筑、空位或原料，已保留请求。"))
                relevant_pending = state.pending if include_equipment else state.item_requests
                if relevant_pending:
                    self.task.log_warning(self.task.tr("原料不足，已保留请求。"))
                return Visit(blocked=bool(relevant_pending))

            visible = self._index(runnable_jobs)
            available = state.stock - state.delivery
            available[PARTICLES] = sum(available[pid] for pid in PARTICLE_IDS)

            dispatched = self._dispatch(
                replace(plan, jobs=runnable_jobs),
                available,
                visible,
                refreshed_short_rids=refreshed_short_rids,
                skipped_recipes=skipped_recipes,
                cooling_buildings=cooling_buildings,
            )
            if dispatched.active:
                return self._finish_wave(
                    self.store.read(),
                    started=True,
                    threshold=threshold,
                    should_yield=should_yield,
                    include_equipment=include_equipment,
                )
            self._finish_visit()
            if dispatched.replan_needed:
                state = self.store.read()
                continue
            if cooling_buildings:
                return self._finish_wave(
                    self.store.read(),
                    threshold=threshold,
                    should_yield=should_yield,
                    include_equipment=include_equipment,
                )
            if dispatched.short_only:
                self.task.log_warning(self.task.tr("原料不足，已保留请求。"))
                return Visit(blocked=True)
            raise HomeReadError(self.task.tr("没有可用的建筑、空位或原料，已保留请求。"))

        return Visit(blocked=bool(self.store.read().pending))

    def run(self, *, refresh: bool = False, include_equipment: bool = True) -> bool:
        """Run consecutive waves until all craftable work finishes, blocks, or needs revisit."""
        first = refresh
        for _ in self.task.loop(float("inf"), yield_frame=False):
            self.task.executor.check_enabled()
            visit = self.advance(refresh=first, include_equipment=include_equipment)
            first = False
            if visit.remaining:
                return False
            if not visit.progressed:
                break
        return True


# Backwards-friendly export alias within the home subsystem.
TerminalRunner = TerminalScheduler
