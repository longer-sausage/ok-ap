"""Plan one daily release. Inventory, recipes and confirmations stay with the terminal."""

from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone

from src.data.home_orders import ITEM_RECIPES
from src.home import waves
from src.home.planner import PARTICLES, Order, Plan, plan_items


@dataclass
class Cycle:
    day: str
    completed: dict[str, int] = field(default_factory=dict)
    reserve: dict[str, int] = field(default_factory=dict)
    prices: dict[str, int] = field(default_factory=dict)


def period(slot, offset):
    zone = timezone(timedelta(minutes=offset)) if offset is not None else None
    start = datetime.fromtimestamp(slot, zone)
    return start.date(), (start + timedelta(days=1)).timestamp()


def release(state, member, slot, offset, offers=()):
    day, end = period(slot, offset)
    key = f"{member.id}/{state.account}"
    previous = state.cycles.get(key)
    if previous and previous.day == day.isoformat():
        return False
    monday = (day - timedelta(days=day.weekday())).isoformat()
    same_week = previous and previous.day >= monday
    cycle = Cycle(day.isoformat(), previous.completed if previous and same_week else {})
    state.cycles[key] = cycle
    # Already queued units, including in-flight units, belong to the outstanding request.
    existing = {r.item: r for r in state.pending if r.plan_key == key and not r.price}
    days = 7 - day.weekday()
    for name, (daily, weekly) in member.options["targets"].items():
        item = int(name)
        left = max(0, weekly - cycle.completed.get(name, 0))
        today = max(daily, (left + days - 1) // days)
        request = existing.get(item)
        if request:
            carry = (
                request.remaining if same_week else min(request.remaining, state.running[item] + state.uncertain[item])
            )
            today = max(today, carry)
            request.quantity = request.done + today
        elif today:
            state.request(item, today, "queue")
            state.requests[-1].plan_key = key
        # Future daily minimums count toward the same weekly quota.
        future = max(left - today, daily * (days - 1))
        if future:
            cycle.reserve[name] = future
    state.requests = state.pending
    cycle.prices = {str(item): price for item, price in offers}
    if cycle.prices:
        available = surplus(with_reserves(state, member), day)
        for item, amount, price in choose_extras(available, cycle.prices, member.options["budget"]):
            state.request(item, amount, "queue")
            extra = state.requests[-1]
            extra.plan_key, extra.price, extra.expires = key, price, end
    return True


def surplus(state, day, *, include_extras=True):
    """Expand the entire protected bill, even if one of its ingredients is unavailable."""
    stock = state.stock - state.delivery
    monday = (day - timedelta(days=day.weekday())).isoformat()
    for item, rule in state.rules.items():
        if rule.enabled:
            stock[item] = max(0, stock[item] - rule.threshold)
    orders = [
        Order(r.item, r.remaining)
        for r in state.pending
        if not r.price or (include_extras and r.expires > state.updated)
    ]
    for key, cycle in state.cycles.items():
        if key.endswith(f"/{state.account}") and cycle.day >= monday:
            orders.extend(Order(int(k), v) for k, v in cycle.reserve.items())
    return stock - plan_items(orders, stock).used


def costs(item):
    bill = Counter()
    plan = plan_items([Order(item, 1)], Counter())
    job = next(j for j in plan.jobs if j.item == item)
    for key, count in job.inputs:
        bill[key] += count
    return bill


def choose_extras(stock, prices, budget):
    """Bounded knapsack with shared ingredient capacities. Visit the greedy solution first."""
    candidates = []
    for key, price in prices.items():
        bill = costs(int(key))
        if price <= budget and bill <= stock:
            scarcity = sum(n / stock[k] for k, n in bill.items())
            candidates.append((price / scarcity, price, int(key), bill))
    candidates.sort(reverse=True)
    available = stock.copy()
    best = ()
    value = 0
    nodes = 0

    def search(index, total, rows):
        nonlocal best, value, nodes
        nodes += 1
        if total > value:
            best, value = rows, total
        if index == len(candidates):
            return
        # Independent maxima overestimate what can be made from shared materials.
        limits = [
            min(*(available[k] // n for k, n in bill.items()), (budget - total) // p)
            for _, p, _, bill in candidates[index:]
        ]
        tail = sum(n * row[1] for n, row in zip(limits[1:], candidates[index + 1 :], strict=True))
        _, price, item, bill = candidates[index]
        for count in range(limits[0], -1, -1):
            subtotal = total + count * price
            if nodes >= 4096 or value == budget or subtotal + tail <= value:
                break
            used = {k: count * n for k, n in bill.items()}
            available.subtract(used)
            search(index + 1, subtotal, (*rows, (item, count, price)) if count else rows)
            available.update(used)

    search(0, 0, ())
    return best


def affordable(order, stock, *, expand=True):
    """Resolve dependencies once per candidate quantity, never once per piece."""
    full = plan_items([order], stock, expand=expand)
    if not full.missing:
        return full
    lo, hi = 0, order.quantity
    while hi - lo > 1:
        mid = (lo + hi) // 2
        part = plan_items([Order(order.item, mid)], stock, expand=expand)
        if part.missing:
            hi = mid
        else:
            lo = mid
    result = plan_items([Order(order.item, lo)], stock, expand=expand) if lo else Plan()
    result.missing = full.missing
    result.targets = full.targets
    return result


def schedule(state, particles):
    ordinary = [r for r in state.pending if not r.plan_key]
    result = replace(state, requests=ordinary).schedule(particles)
    stock = state.stock - state.delivery - result.used
    if particles is not None:
        stock[PARTICLES] = max(0, particles - result.used[PARTICLES])
    extra_stock = None
    for r in sorted((r for r in state.pending if r.plan_key), key=lambda r: bool(r.price)):
        order = Order(r.item, r.remaining)
        if r.price:
            if extra_stock is None:
                day = date.fromisoformat(state.cycles[r.plan_key].day)
                extra_stock = surplus(state, day, include_extras=False)
            free = stock & extra_stock
            bill = costs(r.item)
            count = min(r.remaining, *(free[k] // n for k, n in bill.items()))
            if not count:
                continue
            part = plan_items([Order(r.item, count)], free)
            extra_stock.subtract(part.used)
            part.jobs = [replace(j, price=r.price, expires=r.expires) for j in part.jobs]
        else:
            part = affordable(order, stock)
        result.jobs.extend(replace(j, plan_key=r.plan_key) if j.item == r.item else j for j in part.jobs)
        result.used.update(part.used)
        result.targets.update(part.targets)
        result.missing.update(part.missing)
        stock.subtract(part.used)
    return result


def with_reserves(state, member):
    """Apply hard floors to every batch in this queue without changing the inventory baseline."""
    keep = Counter({int(k): n for k, n in member.options.get("keep", {}).items()})
    return replace(state, stock=state.stock - keep)


def inventory_plan(state, member, day, particles=None):
    """Plan a single inventory wave. Only started slots persist, never a standing MAX debt."""
    if not state.updated or state.stale:
        return Plan()
    # The runner waits for in-flight batches. A preview also needs to exclude
    # their input bill, while counting their output once toward stock targets.
    committed = state.running + state.uncertain
    # With start-based credit the confirmed quantities have already left pending requests.
    active = committed - state.planner_wave if state.counted_on_start else committed.copy()
    unstarted = []
    for request in sorted(state.pending, key=lambda r: (bool(r.plan_key), bool(r.price))):
        if request.item in state.held_starts:
            continue
        covered = min(active[request.item], request.remaining)
        active[request.item] -= covered
        committed[request.item] += request.remaining - covered
        if covered < request.remaining:
            unstarted.append(replace(request, done=request.done + covered))
    state = replace(with_reserves(state, member), requests=unstarted)
    result = state.schedule(particles)
    rules = member.options.get("inventory", {})
    if not rules:
        return result
    # Refill current stock before reserving future days. Today's blocked orders
    # and delivery still take precedence. Only MAX may spend the final surplus.
    today = surplus(replace(state, cycles={}), day)
    future = today - surplus(state, day)
    available = today & (state.stock - state.delivery - result.used)
    if particles is not None:
        available[PARTICLES] = max(0, particles - result.used[PARTICLES])
    scheduled = set(result.production)
    intermediates = scheduled - result.targets.keys()
    ordered = sorted(rules.items(), key=lambda pair: (pair[1][0] == "MAX", pair[1][1]))
    for priority, (name, (target, _, expand)) in enumerate(ordered, 1):
        if target == "MAX" and future:
            available -= future
            future.clear()
        item = int(name)
        if (
            item in state.held_starts
            or item in intermediates
            or state.uncertain[item]
            or (target == "MAX" and state.running[item])
        ):
            continue
        limit = ITEM_RECIPES[item].batch_limit or 1
        if target != "MAX":
            on_hand = max(0, state.stock[item] + committed[item] - state.delivery[item])
            limit = min(limit, target - on_hand)
        if limit <= 0:
            continue
        order = Order(item, limit)
        part = affordable(order, available, expand=expand)
        if any(j.item in state.held_starts for j in part.jobs):
            continue
        # A separately requested intermediate will become spendable on the next scan.
        if any(j.item != item and j.item in scheduled for j in part.jobs):
            available -= part.used
            continue
        if target != "MAX" and part.missing:
            result.missing.update(part.missing)
            available -= plan_items([order], available, expand=expand).used | part.used
        else:
            available -= part.used
        result.jobs.extend(replace(job, priority=priority) for job in part.jobs)
        result.used.update(part.used)
        result.targets[item] += part.production[item]
        intermediates.update(j.item for j in part.jobs if j.item != item)
        scheduled.update(part.production)
    return result


def estimates(jobs):
    """Preview optimized waves when possible, otherwise estimate by earliest free building."""
    remaining = list(jobs)
    if schedule := waves.optimize(remaining, {b for j in remaining for b in j.recipe.buildings}):
        elapsed = 0
        for wave in schedule:
            loads = Counter()
            for job, building in wave.batches:
                start = elapsed + loads[building]
                loads[building] += job.seconds
                yield job, start, start + job.seconds
            elapsed += wave.seconds
        return
    ends = {}
    free = {}
    while remaining:
        outputs = {j.item for j in remaining}
        ready = [j for j in remaining if all(k not in outputs for k, _ in j.inputs)]
        if not ready:
            break
        job = min(ready, key=lambda j: (bool(j.price), j.priority, len(j.recipe.buildings), -j.seconds))
        start = max((ends.get(k, 0) for k, _ in job.inputs), default=0)
        building = min(job.recipe.buildings, key=lambda b: free.get(b, 0))
        start = max(start, free.get(building, 0))
        end = start + job.seconds
        free[building] = end
        ends[job.item] = max(ends.get(job.item, 0), end)
        remaining.remove(job)
        yield job, start, end
