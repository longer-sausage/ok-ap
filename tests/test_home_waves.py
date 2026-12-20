import unittest
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime

from src.data.home_buildings import QUEUE_CAPACITY, HomeBuilding
from src.home import planning, waves
from src.home.planner import Batch, Order, plan_items
from src.home.terminal import TerminalState
from src.super_queue.model import Member, Schedule


class WaveTests(unittest.TestCase):
    def setUp(self):
        self.stock = Counter({303000: 1980, 300000: 660, 301001: 2295})
        self.jobs = plan_items([Order(1200017, 220), Order(1200016, 153)], self.stock).jobs

    def test_keep_slots_inputs_and_real_collection_boundaries(self):
        schedule = waves.optimize(self.jobs, set(HomeBuilding))
        self.assertTrue(schedule)
        assert schedule
        stock = self.stock.copy()
        for wave in schedule:
            loads, gains, slots = Counter(), Counter(), Counter()
            for job, building in wave.batches:
                self.assertIn(building, job.recipe.buildings)
                self.assertLessEqual(job.quantity, job.recipe.batch_limit)
                self.assertEqual(job.available(stock), job.quantity)
                slots[building] += 1
                loads[building] += job.seconds
                for item, count in job.inputs:
                    stock[item] -= count * job.quantity
                gains[job.item] += job.quantity
            self.assertLessEqual(max(slots.values()), QUEUE_CAPACITY)
            self.assertEqual(max(loads.values()), wave.seconds)
            stock.update(gains)
        self.assertEqual(stock, Counter({1200017: 220, 1200016: 153}))
        self.assertEqual(self.stock[303000], 1980)
        # Mandatory brick and furnace assembly work gives a tight lower bound.
        self.assertEqual(sum(w.seconds for w in schedule), 765 * 12 + 153 * 40)
        preview = list(planning.estimates(self.jobs))
        self.assertEqual(max(end for _, _, end in preview), 15300)
        self.assertEqual(schedule, waves.optimize(self.jobs, set(HomeBuilding)))

    def test_same_item_different_inputs_remain_distinct(self):
        jobs = [*self.jobs, Batch(350006, 3, ((300001, 1),))]
        result = waves.optimize(jobs, set(HomeBuilding))
        assert result
        wood = Counter()
        for wave in result:
            for job, _ in wave.batches:
                if job.item == 350006:
                    wood[job.inputs[0][0]] += job.quantity
        self.assertEqual(wood, {300000: 660, 300001: 3})

    def test_keep_native_dispatch_for_unavailable_special_and_large_workloads(self):
        self.assertIsNone(waves.optimize(self.jobs, {HomeBuilding.MILL}))
        for special in (replace(self.jobs[0], price=30), replace(self.jobs[0], quantity=99999)):
            self.assertIsNone(waves.optimize([*self.jobs, special], set(HomeBuilding)))
        self.assertIsNone(waves.optimize([Batch(3100001, 1, ())], set(HomeBuilding)))

    def test_today_before_refill_before_future_before_max(self):
        state = TerminalState()
        m = Member(
            "planner",
            "home",
            schedule=Schedule(),
            options={
                "targets": {"9005301": [0, 14]},
                "inventory": {"9001101": [1, 1, True], "9001401": ["MAX", 2, False]},
                "budget": 0,
            },
        )
        monday = datetime(2026, 12, 21, tzinfo=UTC)
        planning.release(state, m, monday.timestamp(), 480)
        for pepper, refill, extra in [(4, 0, 0), (6, 1, 0), (30, 1, 0), (32, 1, 1)]:
            state.snapshot({1400301: pepper, 1400401: 30, 1400501: 30, 400601: 30, 360004: 1, 308003: 30, 360005: 30})
            p = planning.inventory_plan(state, m, monday.date())
            self.assertEqual((p.production[9005301], p.production[9001101], p.production[9001401]), (2, refill, extra))
