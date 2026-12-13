"""Durable queue receipts for one explicit plan per local profile."""

import json
import os
from contextlib import contextmanager
from datetime import date, datetime
from heapq import heappop, heappush
from uuid import uuid4

from src.tasks.home_orders import locations
from src.tasks.home_orders.catalog import PRODUCTS
from src.tasks.home_orders.priority import stage
from src.tasks.home_orders.recipe_book import recipe_key

_FIELDS = ("target", "executed", "remaining", "pending_confirmation")


def progress_path(account=""):
    p = locations.location_path(account)
    return p.with_name(p.name.replace("locations-", "progress-"))


def _today():
    return date.today()


def day_index(data):
    """Day one is the local calendar date of starting the plan. No eighth-day reset."""
    if "start_date" not in data:
        return 1
    return min(7, max(1, (_today() - date.fromisoformat(data["start_date"])).days + 1))


def _goal(row, day):
    if "day_goals" in row:
        return row["day_goals"][day - 1]
    return row["daily_target"] * day if "daily_target" in row else row["target"]


def due(data, row):
    if "start_date" not in data:
        return row["remaining"]
    return max(0, _goal(row, day_index(data)) - row["executed"])


def plan(quantities, catalog=None, queue_limit=0, *, daily=False, goals=None):
    """Only store recipe identity. Positions belong to the latest inventory."""
    if type(daily) is not bool or any(type(n) is not int or not 0 <= n <= 9999 for n in quantities.values()):
        raise ValueError("Invalid quantities")
    if goals is None:
        goals = {}
    if not isinstance(goals, dict) or any(
        not daily or not quantities.get(k) or not isinstance(v, tuple) or len(v) != 7 for k, v in goals.items()
    ):
        raise ValueError("Invalid weekly goals")
    rows = []
    for key, count in quantities.items():
        if key in PRODUCTS:
            facility, title = PRODUCTS[key][:2]
        else:
            record = catalog.get(key) if catalog else None
            if not isinstance(record, dict):
                raise ValueError("Unknown recipe")
            facility, title = record.get("facility"), record.get("name")
            _check_dynamic_recipe(key, facility, title)
        if count:
            rows.append(
                {
                    "order": key,
                    "facility": facility,
                    "recipe": title,
                    "target": count,
                    "executed": 0,
                    "remaining": count,
                    "pending_confirmation": 0,
                    "facilities": [],
                }
            )
    if not rows:
        raise ValueError("Empty plan")
    data = {"batch_id": uuid4().hex, "orders": rows, "blocked": False, "queue_limit": queue_limit}
    if daily:
        data["start_date"] = _today().isoformat()
        for row in rows:
            row["daily_target"] = row["target"]
            if row["order"] in goals:
                row["day_goals"] = list(goals[row["order"]])
            row["target"] = row["remaining"] = _goal(row, 7)
    return validate(data)


def _totals(data):
    return {k: sum(row[k] for row in data["orders"]) for k in _FIELDS}


def _check_dynamic_recipe(key, facility, title):
    if any(not isinstance(s, str) or not s or not s.isprintable() or s != s.strip() for s in (facility, title)):
        raise ValueError("Invalid recipe name")
    if key != recipe_key(facility, title):
        raise ValueError("Unexpected recipe")


def _validate_daily(row):
    peak = row["daily_target"]
    if type(peak) is not int or not 1 <= peak <= 9999:
        raise ValueError("Invalid daily target")
    if "day_goals" in row:
        values = row["day_goals"]
        if not isinstance(values, list) or len(values) != 7 or any(type(v) is not int for v in values):
            raise ValueError("Invalid cumulative targets")
        increments = [value - previous for previous, value in zip([0, *values[:-1]], values, strict=True)]
        if min(increments) < 0 or max(increments) != peak:
            raise ValueError("Invalid daily increments")
    if row["target"] != _goal(row, 7):
        raise ValueError("Invalid weekly target")


def _validate_row(row, daily):
    key = row["order"]
    if key in PRODUCTS:
        if (row["facility"], row["recipe"]) != PRODUCTS[key][:2]:
            raise ValueError("Unexpected recipe")
    else:
        _check_dynamic_recipe(key, row["facility"], row["recipe"])
    target, done, left, uncertain = (row[k] for k in _FIELDS)
    if daily:
        _validate_daily(row)
    elif "daily_target" in row or "day_goals" in row:
        raise ValueError("Missing start date")
    if (
        any(type(n) is not int or n < 0 for n in (target, done, left, uncertain))
        or not 0 < target <= (69993 if daily else 9999)
        or done + left != target
        or uncertain > left
    ):
        raise ValueError("Invalid progress")
    entries = row["facilities"]
    if not isinstance(entries, list):
        raise ValueError("Invalid receipts")
    confirmed = 0
    pending = 0
    for i, entry in enumerate(entries):
        if type(entry["station"]) is not int or entry["station"] <= 0:
            raise ValueError("Invalid station")
        if set(entry) == {"station", "executed"} and type(entry["executed"]) is int and entry["executed"] > 0:
            confirmed += entry["executed"]
        elif (
            set(entry) == {"station", "pending_confirmation"}
            and i == len(entries) - 1
            and type(entry["pending_confirmation"]) is int
            and entry["pending_confirmation"] > 0
        ):
            pending = entry["pending_confirmation"]
        else:
            raise ValueError("Invalid receipt")
    if (confirmed, pending) != (done, uncertain):
        raise ValueError("Missing receipt")


def validate(data):
    if not isinstance(data, dict):
        raise ValueError("Malformed plan")
    try:
        limit = data.get("queue_limit", 0)
        if type(limit) is not int or not 0 <= limit <= 9999:
            raise ValueError("Invalid queue limit")
        if not isinstance(data["batch_id"], str) or not data["batch_id"].strip():
            raise ValueError("Invalid batch id")
        rows = data["orders"]
        if not isinstance(rows, list) or not rows or len({r["order"] for r in rows}) != len(rows):
            raise ValueError("Invalid order list")
        daily = "start_date" in data
        if daily and date.fromisoformat(data["start_date"]).isoformat() != data["start_date"]:
            raise ValueError("Invalid start date")
        for row in rows:
            _validate_row(row, daily)
        pending = sum(bool(r["pending_confirmation"]) for r in rows)
        if pending > 1 or data["blocked"] is not bool(pending) or data.get("totals", _totals(data)) != _totals(data):
            raise ValueError("Inconsistent plan")
    except (TypeError, KeyError) as exc:
        raise ValueError("Malformed plan") from exc
    return data


def read(path):
    return validate(json.loads(path.read_text(encoding="utf8"))) if path.exists() else None


@contextmanager
def _exclusive(path):
    """Nonblocking OS lock released on close, including after abrupt process exit."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _write(path, data):
    data["totals"] = _totals(data)
    data["updated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    locations.write_json(path, validate(data))


def _current(path, batch_id, *, blocked=False):
    data = read(path)
    if not data or data["batch_id"] != batch_id or data["blocked"] != blocked:
        raise ValueError("Missing, changed or uncertain plan")
    return data


def _destination(path):
    return path.parent / "history" / f"{path.stem}-{uuid4().hex}.json"


def persist(path, data):
    """Publish a new plan. Never replace unfinished orders, including pending clicks."""
    validate(data)
    with _exclusive(path):
        old = read(path)
        if old:
            if old["batch_id"] == data["batch_id"] or _totals(old)["remaining"]:
                raise ValueError("Active plan must be resolved first")
            locations.write_json(_destination(path), old)
        _write(path, data)


def archive(path, batch_id, *, unstarted=False):
    """Explicitly retire a plan without changing any game queue."""
    with _exclusive(path):
        data = _current(path, batch_id)
        if unstarted and any(row["executed"] for row in data["orders"]):
            raise ValueError("Plan already started")
        target = _destination(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        return path.rename(target)


def _settle(data, row, accepted):
    count = row["pending_confirmation"]
    if accepted:
        entry = row["facilities"][-1]
        entry["executed"] = entry.pop("pending_confirmation")
        row["executed"] += count
        row["remaining"] -= count
    else:
        row["facilities"].pop()
    row["pending_confirmation"] = 0
    data["blocked"] = False


def reconcile(path, batch_id, accepted: bool, *, snapshot=None):
    """The player checked the game. This operation never submits an order."""
    if type(accepted) is not bool:
        raise ValueError("Explicit decision required")
    with _exclusive(path):
        data = _current(path, batch_id, blocked=True)
        if snapshot is not None and snapshot != data:
            raise ValueError("Plan changed during review")
        row = next(r for r in data["orders"] if r["pending_confirmation"])
        data.setdefault("reconciliations", []).append(
            {
                "order": row["order"],
                **row["facilities"][-1],
                "accepted": accepted,
            }
        )
        _settle(data, row, accepted)
        _write(path, data)
        return data


def _attempt(path, data, row, item, produce, amount):
    reserved = False
    active = True

    def reserve(count):
        nonlocal reserved
        if not active or reserved or type(count) is not int or not 0 < count <= amount:
            raise ValueError("Unexpected quantity")
        reserved = True
        row["pending_confirmation"] = count
        row["facilities"].append({"station": item["number"], "pending_confirmation": count})
        data["blocked"] = True
        _write(path, data)

    def confirm(accepted):
        if not active or not data["blocked"] or type(accepted) is not int or accepted != row["pending_confirmation"]:
            raise ValueError("Unverified queue")
        _settle(data, row, True)
        _write(path, data)

    try:
        free = produce(item, row["order"], amount, reserve, confirm)
    finally:
        active = False
    if data["blocked"]:
        raise ValueError("Unverified queue")
    return free


def dispatch(path, batch_id, items, produce):
    """Freeze today's budget on entry. Rebalance after every confirmed queue slot."""
    with _exclusive(path):
        data = _current(path, batch_id)
        stations = {i["number"]: i for i in items}
        capacities = dict.fromkeys(stations, 4)
        pending = {}
        day = day_index(data)
        for index, row in enumerate(data["orders"]):
            daily = row.get("daily_target")
            goal = _goal(row, day)
            if goal <= row["executed"]:
                continue
            used = {entry["station"] for entry in row["facilities"]}
            matching = [n for n, i in stations.items() if i["name"] == row["facility"]]
            # Pop from the end. Prefer previously unused stations after resuming.
            choices = sorted(matching, key=used.__contains__)[::-1]
            priority = stage(row["facility"], row["recipe"]) if daily else 0
            ratio = row["executed"] / goal if daily else 0
            heappush(pending.setdefault(row["facility"], []), (ratio, priority, index, goal, choices))

        # Within a shared facility, let underfilled recipes go first. Between
        # facilities, run the earlier production stage first. Ties keep plan order.
        def rank(facility):
            ratio, priority, index, _, _ = pending[facility][0]
            return priority, ratio, index

        while pending:
            facility = min(pending, key=rank)
            _, priority, index, goal, choices = heappop(pending[facility])
            if not pending[facility]:
                del pending[facility]
            row = data["orders"][index]
            while choices and not capacities[choices[-1]]:
                choices.pop()
            if not choices:
                continue
            number = choices[-1]
            before = row["executed"]
            amount = min(goal - before, data.get("queue_limit") or 9999)
            free = _attempt(path, data, row, stations[number], produce, amount)
            progressed = row["executed"] > before
            if free is not None:
                if type(free) is not int or not 0 <= free <= 4 or (progressed and free == 0):
                    raise ValueError("Invalid free slot count")
                capacities[number] = min(capacities[number], free) - int(progressed)
            # Every step spends a slot or retires this recipe/station pair for the pass.
            if free is None or not progressed:
                choices.pop()
            if choices and row["executed"] < goal:
                ratio = row["executed"] / goal if "daily_target" in row else 0
                heappush(pending.setdefault(facility, []), (ratio, priority, index, goal, choices))
        return data
