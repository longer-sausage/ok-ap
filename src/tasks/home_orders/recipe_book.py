"""Stable recipe identifiers and per-profile coordinates from manual inventory."""

import hashlib
import json
from pathlib import Path

from src.tasks.home_orders import locations


def recipe_key(facility, name):
    return "r_" + hashlib.sha256((facility + "\n" + name).encode()).hexdigest()[:20]


def book_path(account=""):
    path = locations.location_path(account)
    return path.with_name(path.name.replace("locations-", "recipes-"))


def _check_page(facility, tab, page):
    if not locations.valid_name(facility) or tab not in ("all", "goods", "default"):
        raise ValueError("Invalid recipe facility or tab")
    if type(page) is not int or not 0 <= page < 80:
        raise ValueError("Invalid recipe page")


def _check_card(name, x, y):
    if not isinstance(name, str) or not name.strip() or not name.isprintable() or name != name.strip():
        raise ValueError("Invalid recipe name")
    if type(x) is not int or type(y) is not int or not (460 <= x <= 1219 and 240 <= y <= 929):
        raise ValueError("Invalid recipe coordinates")


def _validate(catalog):
    if not isinstance(catalog, dict):
        raise ValueError("Expected a recipe dictionary")
    for key, entry in catalog.items():
        if not isinstance(entry, dict) or set(entry) != {"name", "facility", "page", "x", "y", "tab"}:
            raise ValueError("Malformed recipe record")
        _check_page(entry["facility"], entry["tab"], entry["page"])
        _check_card(entry["name"], entry["x"], entry["y"])
        if key != recipe_key(entry["facility"], entry["name"]):
            raise ValueError("Recipe key mismatch")
    return catalog


def save(path, catalog):
    locations.write_json(Path(path), {"version": 1, "size": [1920, 1080], "recipes": _validate(catalog)})


def load(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf8"))
    except FileNotFoundError:
        return {}
    if (
        not isinstance(data, dict)
        or type(data.get("version")) is not int
        or data["version"] != 1
        or data.get("size") != [1920, 1080]
    ):
        raise ValueError("Rescan recipes")
    return _validate(data.get("recipes"))


def merge_page(catalog, facility, tab, page, cards):
    """Validate the entire page before mutation. Ties preserve the first sighting."""
    _check_page(facility, tab, page)
    additions = {}
    for name, x, y in cards:
        _check_card(name, x, y)
        key = recipe_key(facility, name)
        entry = {"name": name, "facility": facility, "page": page, "x": x, "y": y, "tab": tab}
        previous = additions.get(key, catalog.get(key))
        if previous and previous["tab"] == tab and previous["page"] == page and previous != entry:
            raise ValueError("Ambiguous recipe positions on one page")
        additions[key] = entry
    for key, entry in additions.items():
        if key not in catalog or abs(entry["y"] - 580) < abs(catalog[key]["y"] - 580):
            catalog[key] = entry
    return catalog
