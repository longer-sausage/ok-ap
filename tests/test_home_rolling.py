import time
import unittest
from collections import Counter
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from src.data.home_buildings import HomeBuilding
from src.home.planning import Cycle
from src.home.reading import HomeReadError
from src.home.scheduler import BatchReviewRequired, TerminalRunner, estimated_check, rolling_check
from src.home.terminal import Slot, TerminalStore
from src.home.workshop import Running
from src.super_queue.model import Member, Schedule

WHEAT, FLOUR, TOY = 400101, 1400101, 1200020


class RollingTests(unittest.TestCase):
    def setUp(self):
        self.store = TerminalStore(Path(self.enterContext(TemporaryDirectory())) / "terminal.json")
        self.task = Mock(config={}, tr=str)
        self.task.loop.side_effect = lambda *a, **kw: range(100)
        self.runner = TerminalRunner(self.task, self.store, count_on_start=True, rolling=True)
        self.claim = self.enterContext(patch("src.home.scheduler.claim_home"))
        self.scan = self.enterContext(patch("src.home.scheduler.HomeInventory")).return_value.scan
        self.scan.return_value = Counter({WHEAT: 130, FLOUR: 82, TOY: 12})
        self.nav = Mock(MAX_SCROLLS=1)
        self.runner.nav = self.nav
        self.nav.cards.return_value = {(1, 0): Mock()}
        self.mill, self.shop = Mock(), Mock()
        self.mill.panel.read_queue.return_value = (None, 4)
        self.shop.panel.read_queue.return_value = (None, 3)
        self.shop.matches_slots.return_value = True
        self.runner._open = Mock(side_effect=lambda b, **kw: self.mill if b == HomeBuilding.MILL else self.shop)

        def start(job, before_start):
            before_start(job.quantity)
            return Running(job, 0, 0)

        self.mill.enqueue.side_effect = start
        member = Member(
            "planner",
            "home",
            schedule=Schedule(),
            options={
                "targets": {},
                "budget": 0,
                "inventory": {str(FLOUR): ["MAX", 1, False], str(TOY): ["MAX", 2, False]},
                "keep": {str(WHEAT): 100},
            },
        )
        self.policy = (member, date.today())
        now = time.time()
        with self.store.edit() as s:
            s.snapshot({WHEAT: 136})
            s.cycles["week"] = Cycle(date.today().isoformat(), {str(TOY): 23})
            s.slots = [
                Slot("mill", 0, FLOUR, 2, now - 60, s.updated),
                Slot("workshop", 0, TOY, 3, now - 150, s.updated),
                Slot("workshop", 1, TOY, 20, now - 148, s.updated),
            ]
            s.running.update({FLOUR: 2, TOY: 23})
            s.counted_on_start = True
            s.next_check = estimated_check(s.slots)
        self.old = self.store.read()

    def test_legacy_slots_partial_claim_and_restart(self):
        self.assertLess(rolling_check(self.old), time.time())
        self.assertGreater(self.old.next_check, time.time())
        visit = self.runner.advance(policy=self.policy)
        state = self.store.read()
        self.claim.assert_called_once()
        self.scan.assert_called_once()
        self.assertEqual(state.running, {TOY: 20, FLOUR: 10})
        self.assertEqual(state.slots[0].id, self.old.slots[-1].id)
        self.assertEqual(state.slots[0].index, 0)
        self.assertTrue(all(s.baseline == state.updated for s in state.slots))
        self.assertEqual(state.building_checks["workshop"], self.old.next_check)
        self.assertEqual(visit.check_at, state.building_checks["mill"])
        self.assertEqual(state.cycles, self.old.cycles)
        self.shop.enqueue.assert_not_called()
        again = TerminalRunner(self.task, self.store, count_on_start=True, rolling=True)
        self.assertEqual(again.advance(policy=self.policy).check_at, visit.check_at)
        self.assertEqual(self.mill.enqueue.call_count, 1)
        self.scan.assert_called_once()

    def test_empty_inventory_keeps_slow_building_and_updated_stock(self):
        self.scan.return_value = Counter({WHEAT: 99})
        visit = self.runner.advance(policy=self.policy)
        state = self.store.read()
        self.assertEqual(state.running, {TOY: 20})
        self.assertEqual(state.stock, {WHEAT: 99})
        self.assertEqual(visit.check_at, self.old.next_check)
        self.mill.enqueue.assert_not_called()

    def test_inventory_task_during_production_never_closes_slots(self):
        TerminalRunner(self.task, self.store).refresh()
        scanned = self.store.read()
        self.assertEqual([s.id for s in scanned.slots], [s.id for s in self.old.slots])
        self.assertEqual(scanned.running, self.old.running)
        self.assertEqual(scanned.cycles, self.old.cycles)
        self.assertTrue(all(s.baseline == scanned.updated for s in scanned.slots))
        self.runner.advance(policy=self.policy)
        self.assertEqual(self.store.read().running, {TOY: 20, FLOUR: 10})
        self.mill.enqueue.assert_called_once()

    def test_shared_claim_keeps_other_building_with_same_item(self):
        with self.store.edit() as state:
            state.slots = [
                Slot("workbench", 0, 1200001, 3, time.time() - 60, state.updated),
                Slot("workshop", 0, 1200001, 10, time.time(), state.updated),
            ]
            state.running = Counter({1200001: 13})
            state.running_buildings = {1200001: {"workbench": 1, "workshop": 1}}
            state.next_check = estimated_check(state.slots)
        self.scan.return_value = Counter({1200001: 500})
        self.runner._open = Mock(side_effect=lambda b, **kw: self.mill if b == HomeBuilding.WORKBENCH else self.shop)
        self.runner.advance(policy=self.policy)
        state = self.store.read()
        self.assertEqual(state.running, {1200001: 10})
        self.assertEqual(list(state.building_checks), ["workshop"])
        self.assertEqual(state.running_buildings, {1200001: {"workshop": 1}})
        self.assertEqual(state.cycles, self.old.cycles)

    def test_unreadable_building_does_not_hold_other_production(self):
        self.shop.panel.read_queue.side_effect = HomeReadError("no frame")
        self.runner.advance(policy=self.policy)
        self.assertEqual(self.store.read().running, {TOY: 23, FLOUR: 10})
        self.shop.enqueue.assert_not_called()

    def test_identical_buildings_must_not_discard_ambiguous_slots(self):
        self.nav.cards.return_value = {(1, 0): Mock(), (2, 0): Mock()}
        self.runner.advance(policy=self.policy)
        self.assertEqual(self.store.read().running, {TOY: 23, FLOUR: 10})
        self.assertEqual(self.shop.matches_slots.call_count, 2)

    def test_no_receipt_on_failed_scan(self):
        self.scan.side_effect = HomeReadError("inventory unavailable")
        with self.assertRaises(BatchReviewRequired):
            self.runner.advance(policy=self.policy)
        state = self.store.read()
        self.assertEqual(state.slots, self.old.slots)
        self.assertEqual(state.running, self.old.running)
        self.mill.enqueue.assert_not_called()

    def test_unconfirmed_click_cannot_reissue_or_clear_slow_slots(self):
        with self.store.edit() as state:
            state.uncertain[FLOUR] = 3
        self.runner.advance(policy=self.policy)
        state = self.store.read()
        self.assertEqual(state.held_starts[FLOUR][0], 3)
        self.assertEqual(state.running, {TOY: 20})
        self.mill.enqueue.assert_not_called()

    def test_unfinished_overdue_slot_is_not_paid_by_positive_delta(self):
        self.mill.panel.read_queue.return_value = (None, 3)
        self.mill.matches_slots.return_value = True
        visit = self.runner.advance(policy=self.policy)
        self.assertGreater(visit.check_at, time.time() + 290)
        self.assertEqual(self.store.read().running, {FLOUR: 2, TOY: 20})
        self.mill.enqueue.assert_not_called()

    def test_final_claim_clears_only_finished_records(self):
        self.shop.panel.read_queue.return_value = (None, 4)
        self.scan.return_value = Counter()
        self.runner.advance(policy=self.policy)
        state = self.store.read()
        self.assertFalse(state.slots or state.running or state.counted_on_start or state.building_checks)
        self.assertEqual(state.next_check, 0)
        self.assertEqual(state.cycles, self.old.cycles)

    def test_unknown_first_click_held_without_confirmed_slots_until_reset(self):
        with self.store.edit() as s:
            s.cancel_pending()
            s.reserve_start(FLOUR, 9)
        self.runner.advance(policy=self.policy)
        state = self.store.read()
        self.assertEqual(state.held_starts[FLOUR][0], 9)
        self.assertFalse(state.uncertain)
        self.mill.enqueue.assert_not_called()
        with patch("time.time", return_value=state.held_starts[FLOUR][1]):
            self.assertNotIn(FLOUR, self.store.read().held_starts)

    def test_inventory_refresh_after_partial_claim_keeps_the_new_wave(self):
        self.runner.advance(policy=self.policy)
        before = self.store.read()
        self.scan.return_value = Counter({WHEAT: 100, FLOUR: 999, TOY: 999})
        TerminalRunner(self.task, self.store).refresh()
        after = self.store.read()
        self.assertEqual(before.planner_wave, after.planner_wave)
        self.assertEqual(before.running, after.running)
        self.assertEqual(before.building_checks, after.building_checks)
        self.assertEqual(before.cycles, after.cycles)
        self.assertTrue(all(r.baseline == after.updated for r in after.slots))
