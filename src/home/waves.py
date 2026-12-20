"""Compare whole-wave dispatches on the terminal's dependency and slot boundaries."""

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from itertools import combinations

from src.data.home_buildings import QUEUE_CAPACITY, HomeBuilding
from src.data.home_orders import FOOD_PRIORITIES
from src.home.planner import PARTICLES, Batch


@dataclass(frozen=True)
class Wave:
    batches: list[tuple[Batch, HomeBuilding]]
    seconds: int


def _pack(rows, window):
    """Choose a subset of the first four slots that fits the current wave."""
    if sum(row[2] for row in rows) <= window:
        return rows
    best, elapsed = [], 0
    for size in range(1, len(rows)):
        for subset in combinations(rows, size):
            seconds = sum(row[2] for row in subset)
            if elapsed < seconds <= window:
                best, elapsed = list(subset), seconds
    return best


def optimize(jobs, buildings):
    """Return only a strict improvement over earliest-free dispatch, or no change.

    Use job positions, not product IDs: two batches of one dish may use different grades.
    A search never materializes one entry per unit or changes the input allocation.
    """
    if any(j.price or j.item in FOOD_PRIORITIES or any(k == PARTICLES for k, _ in j.inputs) for j in jobs):
        return None
    modes = [tuple(b for b in j.recipe.buildings if b in buildings) for j in jobs]
    if not all(modes) or len(set().union(*modes)) < 2:
        return None
    caps = [j.recipe.batch_limit or j.quantity for j in jobs]
    slots = sum((j.quantity + cap - 1) // cap for j, cap in zip(jobs, caps, strict=True))
    # Bound work by slot count, including recipes that only accept a single unit.
    if not QUEUE_CAPACITY < slots <= 192:
        return None
    seconds = [j.recipe.seconds for j in jobs]
    inputs = [{k for k, _ in j.inputs} for j in jobs]
    parents = set().union(*inputs)
    load = Counter()
    for j, choices in zip(jobs, modes, strict=True):
        if len(choices) == 1:
            load[choices[0]] += j.seconds
    preferred = [min(bs, key=lambda b: load[b]) for bs in modes]
    bottleneck = max(preferred, key=lambda b: load[b])

    def greedy(ready, left):
        busy, used = Counter(), Counter()
        while ready:
            choices = {i: [b for b in modes[i] if used[b] < QUEUE_CAPACITY] for i in ready}
            ready = [i for i in ready if choices[i]]
            if not ready:
                return
            i = min(ready, key=lambda k: (jobs[k].priority, len(choices[k]), -left[k] * seconds[k]))
            b = min(choices[i], key=lambda b: (busy[b], sum(b in bs for bs in choices.values()), b))
            qty = min(left[i], caps[i])
            busy[b] += qty * seconds[i]
            used[b] += 1
            yield i, b, qty
            ready.remove(i)
            if i in left:
                ready.append(i)

    def packed(ready, left, window, direction):
        queues = defaultdict(list)
        for i in ready:
            b = preferred[i]
            for start in range(0, min(left[i], QUEUE_CAPACITY * caps[i]), caps[i]):
                count = min(left[i] - start, caps[i])
                queues[b].append((i, count, count * seconds[i]))
        for b in sorted(queues, key=lambda b: b != bottleneck):
            rows = queues[b]
            rows.sort(key=lambda row: (jobs[row[0]].priority, jobs[row[0]].item not in parents, direction * row[2]))
            rows = rows[:QUEUE_CAPACITY]
            mixed = jobs[rows[0][0]].priority != jobs[rows[-1][0]].priority
            chosen = rows if mixed else _pack(rows, window)
            if not chosen and (bottleneck not in queues or b == bottleneck or jobs[rows[0][0]].item in parents):
                chosen = rows[:1]
            span = sum(r[2] for r in chosen)
            window = span if b == bottleneck else max(span, window)
            for i, count, _ in chosen:
                yield i, b, count

    def simulate(window=0, direction=1):
        left = {i: j.quantity for i, j in enumerate(jobs)}
        duration = 0
        waves = []
        while left:
            products = {jobs[i].item for i in left}
            ready = [i for i in left if inputs[i].isdisjoint(products)]
            if not ready:
                return None
            wave, busy = [], Counter()
            choices = packed(ready, left, window, direction) if window else greedy(ready, left)
            for i, b, qty in choices:
                wave.append((i, b, qty))
                busy[b] += qty * seconds[i]
                left[i] -= qty
                if not left[i]:
                    del left[i]
            span = max(busy.values())
            duration += span
            waves.append((wave, span))
        return duration, waves

    baseline = simulate()
    if not baseline:
        return None
    best, result = baseline
    longest = max(min(j.quantity, caps[i]) * seconds[i] for i, j in enumerate(jobs))
    # Sample windows from half a long batch to 1.75 batches. Compare longest,
    # request order and shortest first with the same wave barriers.
    for multiplier in range(4, 15):
        for direction in (-1, 0, 1):
            candidate = simulate(max(1, longest * multiplier // 8), direction)
            if candidate and candidate[0] < best:
                best, result = candidate
    if best == baseline[0]:
        return None
    return [Wave([(replace(jobs[i], quantity=n), b) for i, b, n in rows], span) for rows, span in result]
