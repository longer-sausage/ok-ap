import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import cv2

from src.data.home_orders import CRAFTS_BY_BUILDING, ITEM_RECIPES
from src.home.market import SHOP, green_arrow, quote
from src.home.planning import estimates, inventory_plan, release, surplus
from src.home.terminal import TerminalState, TerminalStore
from src.image.home_recipes import find_recipe_cards
from src.super_queue.model import Member, Plan, Schedule

MON = datetime(2026, 12, 14, 4, tzinfo=timezone(timedelta(hours=8)))


def plan(targets, budget=0):
    return Member(
        "planner", "home", schedule=Schedule(clock="04:00", grace=86399), options={"targets": targets, "budget": budget}
    )


def inventory(rules, keep=None, targets=None):
    return Member(
        "planner",
        "home",
        schedule=Schedule(clock="04:00", grace=86399),
        options={"targets": targets or {}, "budget": 0, "inventory": rules, "keep": keep or {}},
    )


class InventoryGoalTests(unittest.TestCase):
    def test_max_leaves_grain_for_the_remaining_daily_rations(self):
        state = TerminalState()
        state.snapshot({400101: 590})
        member = inventory({"1400101": ["MAX", 1, False]}, targets={"9002901": [20, 0]})
        release(state, member, MON.timestamp(), 480)
        self.assertEqual(inventory_plan(state, member, MON.date()).production, {9002901: 20, 1400101: 10})
        state.running[9002901] = 20
        state.snapshot({400101: 510, 9002901: 20})
        self.assertFalse(release(state, member, MON.timestamp(), 480))
        self.assertEqual(inventory_plan(state, member, MON.date()).production, {1400101: 10})

    def test_daily_floor_overlaps_weekly_quota_and_ends_on_sunday(self):
        for offset, weekly, today, future in [(0, 50, 20, 120), (0, 210, 30, 180), (5, 0, 20, 20), (6, 0, 20, 0)]:
            with self.subTest(offset=offset, weekly=weekly):
                state = TerminalState()
                state.snapshot({400101: 1000})
                slot = MON + timedelta(days=offset)
                release(state, plan({"9002901": [20, weekly]}), slot.timestamp(), 480)
                self.assertEqual(state.pending[0].remaining, today)
                self.assertEqual(surplus(state, slot.date())[400101], 1000 - 4 * (today + future))

    def test_top_up_counts_pending_and_running_once(self):
        state = TerminalState()
        state.snapshot({1400401: 320, 400501: 180})
        state.request(1400401, 50)
        state.running[1400401] = 20
        member = inventory({"1400401": [400, 0, False]})
        for _ in range(2):
            result = inventory_plan(state, member, MON.date())
            self.assertEqual([(j.quantity, j.priority) for j in result.jobs], [(30, 0), (30, 1)])
            self.assertEqual(result.used, {400501: 180})
        self.assertEqual(state.pending[0].remaining, 50)
        self.assertEqual(state.running[1400401], 20)

    def test_counted_starts_are_not_deducted_twice_from_pending(self):
        state = TerminalState()
        state.snapshot({1400401: 320, 400501: 180})
        from dataclasses import replace

        release(state, plan({"1400401": [50, 0]}), MON.timestamp(), 480)
        state.running[1400401] = 20
        state.planner_start(replace(state.schedule().jobs[0], quantity=20), True)
        member = inventory({"1400401": [400, 0, False]})
        result = inventory_plan(state, member, MON.date())
        self.assertEqual([(j.quantity, j.priority) for j in result.jobs], [(30, 0), (30, 1)])

    def test_extra_max_and_intermediate_do_not_pay_another_quota(self):
        from dataclasses import replace

        state = TerminalState()
        state.snapshot({400501: 120})
        member = plan({"1400401": [20, 0]})
        release(state, member, MON.timestamp(), 480)
        batch = state.schedule().jobs[0]
        key = state.pending[0].plan_key
        self.assertEqual(batch.plan_key, key)
        state.request(batch.item, 2, "queue")
        extra = state.requests[-1]
        extra.plan_key, extra.price = key, 25
        state.planner_start(replace(batch, quantity=2, price=25), True)
        state.planner_start(replace(batch, priority=1, plan_key=""), True)
        state.planner_start(replace(batch, plan_key=""), True)
        self.assertEqual(extra.remaining, 0)
        self.assertEqual(state.pending[0].remaining, 20)
        self.assertEqual(state.cycles[key].completed, {})
        state.planner_start(replace(batch, quantity=5), True)
        self.assertEqual(state.cycles[key].completed, {"1400401": 5})

    def test_held_recipe_yields_shared_stock_to_max_and_blocks_recursive_reissue(self):
        state = TerminalState()
        state.snapshot({1400501: 100, 1400401: 170, 1400301: 90, 400601: 100, 308003: 200, 360005: 200})
        state.held_starts[9001401] = (9, state.updated + 600)
        state.request(9001401, 40)
        member = inventory({"9005301": ["MAX", 2, False], "9001401": ["MAX", 1, False]})
        result = inventory_plan(state, member, MON.date())
        self.assertEqual(result.production, {9005301: 45})
        self.assertEqual(state.pending[0].remaining, 40)

        state = TerminalState()
        state.snapshot({400501: 12, 400701: 12, 360004: 2})
        state.held_starts[1400401] = (3, state.updated + 600)
        member = inventory({"9001101": ["MAX", 0, True], "1400401": [4, 5, False]})
        self.assertFalse(inventory_plan(state, member, MON.date()).jobs)

    def test_max_shared_stock_and_reserve(self):
        state = TerminalState()
        member = inventory({"9005301": ["MAX", 2, False], "9001401": ["MAX", 1, False]}, {"1400401": 10})
        for sauce, stew, drink in ((170, 40, 5), (410, 45, 0)):
            state.snapshot({1400501: 100, 1400401: sauce, 1400301: 90, 400601: 100, 308003: 200, 360005: 200})
            p = inventory_plan(state, member, MON.date())
            self.assertEqual((p.production[9001401], p.production[9005301]), (stew, drink))
            self.assertEqual(p.used[1400301], 90)
            self.assertFalse(state.pending)
        state.snapshot({1400501: 1000, 1400401: 1000, 1400301: 1000, 400601: 1000})
        self.assertEqual(inventory_plan(state, member, MON.date()).production[9001401], 50)
        state.stale = True
        self.assertFalse(inventory_plan(state, member, MON.date()).jobs)

    def test_stock_only_and_expansion(self):
        state = TerminalState()
        state.snapshot({400501: 12, 400701: 12, 360004: 2})
        target = {"9001101": ["MAX", 0, False]}
        self.assertFalse(inventory_plan(state, inventory(target), MON.date()).jobs)
        target["9001101"][2] = True
        self.assertEqual(
            inventory_plan(state, inventory(target), MON.date()).production, {1400401: 4, 1400301: 4, 9001101: 2}
        )
        target["1400401"] = [4, 5, False]
        self.assertEqual(inventory_plan(state, inventory(target), MON.date()).production, {1400401: 4})

    def test_downstream_expansion_does_not_duplicate_a_later_mill_target(self):
        state = TerminalState()
        state.snapshot({400501: 120, 400701: 12, 360004: 2})
        member = inventory({"9001101": [2, 1, True], "1400401": [4, 2, False]})
        self.assertEqual(inventory_plan(state, member, MON.date()).production[1400401], 4)

    def test_zero_wrong_grade_and_new_inventory(self):
        member = inventory({"1400301": [3, 0, False]})
        state = TerminalState()
        for stock, expected in (
            ({}, 0),
            ({400702: 90}, 0),
            ({400701: 9}, 3),
            ({400701: 9, 1400301: 3}, 0),
            ({400701: 9, 1400301: 1}, 2),
        ):
            state.snapshot(stock)
            self.assertEqual(inventory_plan(state, member, MON.date()).production[1400301], expected)
            self.assertFalse(state.pending)
        state.uncertain[1400301] = 1
        self.assertFalse(inventory_plan(state, member, MON.date()).jobs)

    def test_fixed_orders_and_delivery_respect_floor(self):
        member = inventory({}, {"400701": 6}, {"1400301": [4, 0]})
        state = TerminalState()
        state.snapshot({400701: 18})
        state.delivery[400701] = 3
        release(state, member, MON.timestamp(), 480)
        self.assertEqual(inventory_plan(state, member, MON.date()).production, {1400301: 3})
        self.assertEqual(state.stock[400701], 18)

    def test_inventory_validation(self):
        for rule in ([0, 0, True], [-1, 0, False], ["MAX", 0, 1], ["MAX", -1, True]):
            with self.assertRaises(ValueError):
                inventory({"1400301": rule})
        with self.assertRaises(ValueError):
            inventory({"1400301": ["MAX", 1, False]}, targets={"1400301": [1, 1]})
        with self.assertRaises(ValueError):
            inventory({}, {"400701": -3})


class PlanningTest(unittest.TestCase):
    def test_missing_sugar_reserves_tomatoes(self):
        member = plan({"9001101": [1, 0]}, 60)
        s = TerminalState()
        s.snapshot({400501: 6, 400701: 6})
        release(s, member, MON.timestamp(), 480, [(1400401, 30)])
        self.assertEqual(s.schedule().missing, {360004: 1})
        self.assertFalse(s.schedule().jobs)
        self.assertFalse(surplus(s, MON.date()))
        self.assertEqual(len(s.pending), 1)
        s.snapshot({400501: 6, 400701: 6, 360004: 1})
        p = s.schedule()
        self.assertEqual(p.production, {1400401: 2, 1400301: 2, 9001101: 1})
        timeline = list(estimates(p.jobs))
        self.assertEqual(timeline[-1][1], timeline[-2][2])

    def test_only_inflight_confirmations_count(self):
        s = TerminalState()
        s.snapshot({1400301: 10})
        release(s, plan({"1400301": [2, 0]}), MON.timestamp(), 480)
        s.snapshot({1400301: 12})
        self.assertEqual(s.pending[0].remaining, 2)
        from src.home.planner import Batch

        s.running[1400301] = 1
        s.planner_start(Batch(1400301, 1, (), plan_key=s.pending[0].plan_key), False)
        s.snapshot({1400301: 15})
        self.assertEqual(s.pending[0].remaining, 1)
        self.assertEqual(next(iter(s.cycles.values())).completed, {"1400301": 1})

    def test_restart_and_shortage(self):
        store = TerminalStore(Path(self.enterContext(TemporaryDirectory())) / "terminal.json")
        member = plan({"1400101": [0, 700]})
        done = 0
        for i in range(7):
            slot = MON.timestamp() + i * 86400
            with store.edit() as state:
                state.snapshot({400101: 120 if i == 0 else 330, 1400101: done})
                self.assertTrue(release(state, member, slot, 480))
                jobs = state.schedule().production
                self.assertEqual(jobs[1400101], 110 if i else 40)
                state.running.update(jobs)
                for batch in state.schedule().jobs:
                    state.planner_start(batch, False)
                done += jobs[1400101]
            with store.edit() as state:
                self.assertFalse(release(state, member, slot, 480))
                state.snapshot({1400101: done})
        self.assertEqual(done, 700)
        self.assertFalse(store.read().pending)

    def test_surplus_after_weekly_and_ordinary_orders(self):
        s = TerminalState()
        s.snapshot({300000: 36})
        s.request(350000, 2)
        release(s, plan({"350000": [0, 7]}, 20), MON.timestamp(), 480, [(350000, 5)])
        self.assertEqual([(r.remaining, r.price) for r in s.pending], [(2, 0), (1, 0), (3, 5)])
        s.expire(MON.timestamp() + 86400)
        self.assertEqual(len(s.pending), 2)

    def test_market_budget_and_quantity(self):
        s = TerminalState()
        s.snapshot({300000: 1000, 300001: 30})
        release(s, plan({}, 51), MON.timestamp(), 480, [(350000, 5), (350001, 10)])
        self.assertLessEqual(sum(r.quantity * r.price for r in s.pending), 51)
        self.assertEqual(s.pending[0].quantity, 10)
        self.assertTrue(all(j.price for j in s.schedule().jobs))

    def test_value_search_and_new_stock(self):
        s = TerminalState()
        s.snapshot({300000: 300, 300001: 30})
        release(s, plan({}, 10), MON.timestamp(), 480, [(350000, 6), (350001, 5)])
        self.assertEqual([(r.item, r.quantity) for r in s.pending], [(350001, 2)])
        with patch("src.home.terminal.time.time", return_value=MON.timestamp() + 60):
            s.snapshot({300001: 3})
        self.assertEqual(s.schedule().production, {350001: 1})

    def test_reservations_follow_account_and_stock(self):
        s = TerminalState(account="first")
        s.snapshot({300000: 36})
        release(s, plan({"350000": [0, 7]}, 20), MON.timestamp(), 480, [(350000, 5)])
        with patch("src.home.terminal.time.time", return_value=MON.timestamp() + 60):
            s.snapshot({300000: 21})
        self.assertTrue(any(r.price for r in s.pending))
        self.assertFalse(any(j.price for j in s.schedule().jobs))
        s.requests.clear()
        s.rebind("second")
        s.snapshot({300000: 21})
        self.assertEqual(surplus(s, MON.date())[300000], 21)

    def test_extra_does_not_count_toward_weekly_quota(self):
        state = TerminalState()
        state.snapshot({353000: 30})
        member = plan({"1200017": [1, 2]}, 157)
        release(state, member, MON.timestamp(), 480, [(1200017, 157)])
        self.assertEqual([j.price for j in state.schedule().jobs], [0, 157])
        state.running[1200017] = 2
        for batch in state.schedule().jobs:
            state.planner_start(batch, False)
        state.snapshot({1200017: 2, 353000: 24})
        self.assertFalse(state.pending)
        self.assertEqual(next(iter(state.cycles.values())).completed, {"1200017": 1})

    def test_validation(self):
        for targets in ({}, {"1400101": [-1, 1]}, {"0": [1, 0]}, {"1400101": [0, 0]}):
            with self.assertRaises(ValueError):
                plan(targets)
        m = plan({"1400101": [2, 3]})
        from dataclasses import asdict

        self.assertEqual(Plan.parse(asdict(Plan((m,)))).members, (m,))

    def test_arrow_on_game_frames(self):
        frame = cv2.imread("ok_templates/home_recipes_workshop_merchandise_0.png")
        items = []
        for r in CRAFTS_BY_BUILDING[SHOP].values():
            cards = find_recipe_cards(frame, r, SHOP)
            if cards and green_arrow(frame, cards[0]):
                items.append(r.products[0].item.item_id)
        self.assertEqual(set(items), {1200026, 1200027, 1200028, 1200029, 1200030, 1200031, 1200033})
        panel = Mock()
        panel.on_recipe.return_value = True
        with patch("src.home.market.recognize", return_value=["124"]):
            self.assertEqual(quote(panel, frame, ITEM_RECIPES[1200026]), 124)
            self.assertEqual(quote(panel, frame, ITEM_RECIPES[350000]), 0)
            panel.on_recipe.return_value = False
            self.assertEqual(quote(panel, frame, ITEM_RECIPES[1200026]), 0)
