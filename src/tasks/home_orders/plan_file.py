"""Portable home plans. Coordinates and queue receipts stay local."""

import csv
import io
import json
from pathlib import Path

from src.tasks.home_orders import locations, production
from src.tasks.home_orders.recipe_book import recipe_key


def path_for(account="") -> Path:
    path = locations.location_path(account)
    return path.with_name(path.name.replace("locations-", "plan-"))


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate plan field")
    return obj


def _identity(facility, recipe):
    if any(
        not isinstance(s, str) or not s.strip() or s != s.strip() or not s.isprintable() for s in (facility, recipe)
    ):
        raise ValueError("Invalid facility or recipe")
    return facility, recipe.removeprefix("普通")


def _resolve(rows, book):
    if not isinstance(rows, list):
        raise ValueError("Expected a recipe list")
    # Use the same aliases and priority as the home tab.
    keys = {_identity(f, r): k for k, (f, r, _) in production.PRODUCTS.items()}
    if not isinstance(book, dict):
        raise ValueError("Invalid recipe book")
    for key, entry in book.items():
        if not isinstance(entry, dict):
            raise ValueError("Invalid recipe record")
        identity = _identity(entry.get("facility"), entry.get("name"))
        if key != recipe_key(entry["facility"], entry["name"]):
            raise ValueError("Recipe key mismatch")
        keys.setdefault(identity, key)
    quantities = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"facility", "recipe", "quantity"}:
            raise ValueError("Invalid plan entry")
        identity = _identity(row["facility"], row["recipe"])
        key = keys.get(identity)
        if key is None:
            raise ValueError(f"Recipe not available: {identity}")
        if key in quantities:
            raise ValueError(f"Duplicate recipe: {identity}")
        if type(row["quantity"]) is not int or row["quantity"] <= 0:
            raise ValueError("Expected positive quantity")
        quantities[key] = row["quantity"]
    return quantities


_HEADER = ["设施", "产物", "数量", "已执行数量"]
_DAILY_HEADER = ["设施", "产物", "每日数量", "已执行数量"]
_LIMIT = "单队列上限"


def _number(text, line):
    value = text.strip()
    if not value:
        return 0
    if not value.isascii() or not value.isdecimal() or len(value) > 4:
        raise ValueError(f"Invalid count at CSV line {line}")
    return int(value)


def _load_csv(path, book):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream, strict=True)
        header = next(rows, [])
        daily = header[:4] == _DAILY_HEADER
        base = _DAILY_HEADER if daily else _HEADER
        if header not in (base, [*base, _LIMIT]):
            raise ValueError("Expected CSV columns: " + ", ".join([*base, _LIMIT] if len(header) == 5 else base))
        orders = []
        counts = []
        limits = set()
        for row in rows:
            if not any(s.strip() for s in row):
                continue
            if len(row) != len(header):
                raise ValueError(f"Unexpected CSV columns at line {rows.line_num}")
            facility, recipe = row[:2]
            target, done = (_number(s, rows.line_num) for s in row[2:4])
            if daily and done:
                raise ValueError("Resume daily progress locally")
            if done > target:
                raise ValueError(f"Executed exceeds target at CSV line {rows.line_num}")
            if len(row) == 5 and row[4].strip():
                limits.add(_number(row[4], rows.line_num))
            if target:
                orders.append({"facility": facility.strip(), "recipe": recipe.strip(), "quantity": target})
                counts.append(done)
    if len(limits) > 1:
        raise ValueError("Conflicting queue limits")
    # Resolve aliases and reject duplicate identities before subtracting credited work.
    targets = _resolve(orders, book)
    amounts = {key: n - done for (key, n), done in zip(targets.items(), counts, strict=True) if n > done}
    limit = next(iter(limits), 0)
    production.plan(amounts, book, limit)
    return amounts, limit, daily


def load(path, book) -> tuple[dict[str, int], int]:
    amounts, limit, daily = load_schedule(path, book)
    if daily:
        raise ValueError("Daily plan requires schedule-aware import")
    return amounts, limit


def load_schedule(path, book) -> tuple[dict[str, int], int, bool]:
    if Path(path).suffix.lower() == ".csv":
        try:
            return _load_csv(Path(path), book)
        except csv.Error as exc:
            raise ValueError("Malformed CSV") from exc
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_object)
    except RecursionError as exc:
        raise ValueError("Plan nesting too deep") from exc
    daily = (
        isinstance(data, dict) and data.get("version") == 2 and data.get("days") == 7 and type(data.get("days")) is int
    )
    if (
        not isinstance(data, dict)
        or set(data) != ({"version", "orders", "queue_limit"} | ({"days"} if daily else set()))
        or type(data["version"]) is not int
        or data["version"] != (2 if daily else 1)
    ):
        raise ValueError("Invalid or unsupported plan format")
    quantities = _resolve(data["orders"], book)
    limit = data["queue_limit"]
    production.plan(quantities, book, limit)
    return quantities, limit, daily


def save(path, quantities, queue_limit, book, *, executed=None, daily=False):
    if type(daily) is not bool or (daily and executed):
        raise ValueError("Daily templates cannot carry live progress")
    if not isinstance(quantities, dict) or not isinstance(book, dict):
        raise ValueError("Expected recipe quantities")
    data = production.plan(quantities, book, queue_limit)
    rows = [{"facility": r["facility"], "recipe": r["recipe"], "quantity": r["target"]} for r in data["orders"]]
    _resolve(rows, book)
    if Path(path).suffix.lower() == ".csv":
        credits = {} if executed is None else executed
        if not isinstance(credits, dict) or credits.keys() - quantities.keys():
            raise ValueError("Invalid progress")
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow((_DAILY_HEADER if daily else _HEADER) + ([_LIMIT] if queue_limit else []))
        for row in data["orders"]:
            done = credits.get(row["order"], 0)
            if type(done) is not int or not 0 <= done <= row["target"]:
                raise ValueError("Invalid executed count")
            if any(row[k].lstrip().startswith(("=", "+", "-", "@")) for k in ("facility", "recipe")):
                raise ValueError("Unsafe CSV label")
            writer.writerow(
                [row["facility"], row["recipe"], row["target"], done or ""] + ([queue_limit] if queue_limit else [])
            )
        locations.write_text(Path(path), "\ufeff" + output.getvalue())
        return
    version = {"version": 2, "days": 7} if daily else {"version": 1}
    locations.write_json(Path(path), {**version, "queue_limit": queue_limit, "orders": rows})
