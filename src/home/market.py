"""Read the workshop merchandise grid. Quotes are valid only on the selected card."""

import cv2
import numpy as np

from src.data.home_buildings import HomeBuilding
from src.data.home_orders import CRAFTS_BY_BUILDING
from src.home.production import MAX_RECIPE_SCROLLS
from src.home.reading import recognize
from src.image.home_items import crop
from src.image.home_recipes import (
    RECIPE_GRID,
    active_recipe_tab,
    find_recipe_cards,
    recipe_tab_pos,
    visible_recipe_tabs,
)


class OfferChanged(Exception):
    pass


SHOP = HomeBuilding.WORKSHOP
MERCHANDISE = 1008


def green_arrow(frame, card):
    x, y = card.center()
    scale = frame.shape[0] / 1080
    # At 1080p the arrow spans x+33..52, y-51..-21. Exclude the item artwork.
    roi = frame[round(y - 57 * scale) : round(y - 15 * scale), round(x + 27 * scale) : round(x + 58 * scale)]
    if not roi.size:
        return False
    hsv = cv2.cvtColor(cv2.resize(roi, (31, 42)), cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, np.array([50, 80, 90], np.uint8), np.array([90, 255, 255], np.uint8))
    return any(
        15 <= w <= 24 and 25 <= h <= 36 and 145 <= pixels <= 340
        for _, _, w, h, pixels in cv2.connectedComponentsWithStats(mask)[2][1:]
    )


def quote(panel, frame, recipe):
    if not panel.on_recipe(frame, recipe):
        return 0
    cards = find_recipe_cards(frame, recipe, SHOP)
    if not cards or not green_arrow(frame, cards[0]):
        return 0
    (value,) = recognize(panel.task, [crop(frame, 1356 / 1920, 276 / 1080, 1460 / 1920, 302 / 1080)])
    return int(value) if value.isdecimal() and len(value) <= 6 else 0


def scan(panel):
    task = panel.task
    for frame in task.loop(6, raise_if_time_out=False):
        if frame is None or not panel.on_building(frame):
            continue
        if active_recipe_tab(frame, SHOP) == MERCHANDISE:
            break
        tabs = visible_recipe_tabs(frame, SHOP)
        if tabs and MERCHANDISE in tabs:
            task.click(*recipe_tab_pos(len(tabs), tabs.index(MERCHANDISE)), after_sleep=0.45)
    else:
        return {}
    recipes = [
        r
        for r in CRAFTS_BY_BUILDING[SHOP].values()
        if r.tab_id == MERCHANDISE
        and len(r.products) == 1
        and r.products[0].count == 1
        and r.ingredients
        and all(len(s.options) == 1 and s.options[0].item.item_type == 3 for s in r.ingredients)
    ]
    prices = {}

    def pages(ticks):
        return panel._scroll_views(
            RECIPE_GRID,
            lambda: task.scroll_relative(0.46, 0.49, ticks, after_sleep=0.35),
            MAX_RECIPE_SCROLLS,
            ticks=ticks,
        )

    for frame in pages(90):
        if active_recipe_tab(frame, SHOP) != MERCHANDISE:
            return {}
    for frame in pages(-18):
        if active_recipe_tab(frame, SHOP) != MERCHANDISE:
            break
        for recipe in recipes:
            item = recipe.products[0].item.item_id
            if item in prices:
                continue
            cards = find_recipe_cards(frame, recipe, SHOP)
            if cards and green_arrow(frame, cards[0]):
                selected = panel._select_visible_recipe(frame, recipe)
                if selected is not None and (value := quote(panel, selected, recipe)):
                    prices[item] = value
    return prices
