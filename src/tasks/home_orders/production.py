"""Durable queue receipts for one explicit plan per local profile."""

import json
import os
from contextlib import contextmanager
from datetime import datetime
from uuid import uuid4

from src.tasks.home_orders import locations
from src.tasks.home_orders.catalog import PRODUCTS
from src.tasks.home_orders.recipe_book import recipe_key

_FIELDS = ("target", "executed", "remaining", "pending_confirmation")


def progress_path(account=""):
    p = locations.location_path(account)
    return p.with_name(p.name.replace("locations-", "progress-"))


def plan(quantities, catalog=None, queue_limit=0):
    """Only store recipe identity. Positions belong to the latest inventory."""
    if any(type(n) is not int or not 0 <= n <= 9999 for n in quantities.values()):
        raise ValueError("Invalid quantities")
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
    return validate({"batch_id": uuid4().hex, "orders": rows, "blocked": False, "queue_limit": queue_limit})


def _totals(data):
    return {k: sum(row[k] for row in data["orders"]) for k in _FIELDS}


def _check_dynamic_recipe(key, facility, title):
    if any(not isinstance(s, str) or not s or not s.isprintable() or s != s.strip() for s in (facility, title)):
        raise ValueError("Invalid recipe name")
    if key != recipe_key(facility, title):
        raise ValueError("Unexpected recipe")


def _validate_row(row):
    key = row["order"]
    if key in PRODUCTS:
        if (row["facility"], row["recipe"]) != PRODUCTS[key][:2]:
            raise ValueError("Unexpected recipe")
    else:
        _check_dynamic_recipe(key, row["facility"], row["recipe"])
    target, done, left, uncertain = (row[k] for k in _FIELDS)
    if (
        any(type(n) is not int or n < 0 for n in (target, done, left, uncertain))
        or not 0 < target <= 9999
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
    try:
        limit = data.get("queue_limit", 0)
        if type(limit) is not int or not 0 <= limit <= 9999:
            raise ValueError("Invalid queue limit")
        if not isinstance(data["batch_id"], str) or not data["batch_id"].strip():
            raise ValueError("Invalid batch id")
        rows = data["orders"]
        if not isinstance(rows, list) or not rows or len({r["order"] for r in rows}) != len(rows):
            raise ValueError("Invalid order list")
        for row in rows:
            _validate_row(row)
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


def archive(path, batch_id):
    """Explicitly retire a plan without changing any game queue."""
    with _exclusive(path):
        _current(path, batch_id)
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


def _attempt(path, data, row, item, produce):
    reserved = False
    active = True
    amount = min(row["remaining"], data.get("queue_limit") or row["remaining"])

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
    """Fill the same station first, bounded by its first observed capacity per run."""
    with _exclusive(path):
        data = _current(path, batch_id)
        capacities = {}
        for row in data["orders"]:
            matching = {i["number"]: i for i in items if i["name"] == row["facility"]}
            used = {entry["station"] for entry in row["facilities"]}
            # Finish visiting distinct stations before reusing any on a later explicit resume.
            for number in sorted(matching, key=used.__contains__):
                if not row["remaining"]:
                    break
                for _ in range(capacities.get(number, 4)):
                    before = row["remaining"]
                    free = _attempt(path, data, row, matching[number], produce)
                    # Older adapters cannot report capacity. Never infer another free slot.
                    if free is None:
                        break
                    if type(free) is not int or not 0 <= free <= 4:
                        raise ValueError("Invalid free slot count")
                    capacities[number] = min(capacities.get(number, 4), free)
                    if before == row["remaining"]:
                        break
                    if not capacities[number]:
                        raise ValueError("Confirmed without a free slot")
                    capacities[number] -= 1
                    if not row["remaining"] or not capacities[number]:
                        break
        return data
