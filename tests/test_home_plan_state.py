import hashlib
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

from src.tasks.home_orders import production as prod


class PlanStateTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "active.json"
        self.items = [{"number": n, "name": "熔炉"} for n in (3, 4)]
        data = prod.plan({"charcoal": 501})
        self.batch = data["batch_id"]
        prod.persist(self.path, data)

    def dispatch(self, fn):
        return prod.dispatch(self.path, self.batch, self.items, fn)

    def start_week(self, quantities, limit=0, goals=None):
        self.today = self.enterContext(patch.object(prod, "_today", return_value=date(2026, 12, 30)))
        prod.archive(self.path, self.batch)
        data = prod.plan(quantities, queue_limit=limit, daily=True, goals=goals)
        prod.persist(self.path, data)
        self.batch = data["batch_id"]
        return data

    def test_daily_caps_and_carry_over_without_replaying(self):
        data = self.start_week({"charcoal": 10})
        self.assertEqual(data["start_date"], "2026-12-30")
        calls = []

        def send(item, key, n, reserve, confirm):
            calls.append(n)
            reserve(n)
            confirm(n)
            return 4

        self.assertEqual(self.dispatch(send)["totals"]["remaining"], 60)
        self.dispatch(send)
        self.today.return_value = date(2027, 1, 1)
        self.assertEqual(prod.day_index(data), 3)
        self.assertEqual(self.dispatch(send)["totals"]["remaining"], 40)
        self.today.return_value = date(2027, 2, 1)
        self.assertEqual(prod.day_index(data), 7)
        result = self.dispatch(send)
        self.assertEqual(prod.due(result, result["orders"][0]), 0)
        self.assertEqual(calls, [10, 20, 40])

    def test_non_linear_goals_round_trip_and_carry_on_plateau(self):
        goals = (0, 3, 3, 5, 5, 5, 9)
        self.start_week({"charcoal": 4, "wood": 1}, goals={"charcoal": goals})
        saved = prod.read(self.path)
        row, linear = saved["orders"]
        self.assertEqual(row["day_goals"], list(goals))
        self.assertEqual((row["daily_target"], row["target"], row["remaining"]), (4, 9, 9))
        self.assertNotIn("day_goals", linear)
        self.assertEqual(prod.due(saved, row), 0)
        self.assertEqual(prod.due(saved, linear), 1)
        calls = []

        def send(item, key, n, reserve, confirm):
            calls.append(n)
            reserve(n)
            confirm(n)
            return 4

        self.dispatch(send)
        self.assertFalse(calls)
        self.today.return_value = date(2027, 1, 1)
        self.assertEqual(prod.due(saved, row), 3)
        self.dispatch(send)
        self.dispatch(send)
        self.today.return_value = date(2027, 1, 4)
        self.dispatch(send)
        self.today.return_value = date(2027, 1, 12)
        result = self.dispatch(send)
        self.assertEqual(calls, [3, 2, 4])
        self.assertEqual(result["orders"][0]["remaining"], 0)

    def test_balance_by_current_goal_not_peak(self):
        self.items = [{"number": 1, "name": "磨坊"}]
        self.start_week({"salt": 10, "corn": 4}, 1, {"salt": (2, 12, 12, 12, 12, 12, 12)})
        calls = []

        def send(item, key, n, reserve, confirm):
            calls.append(key)
            reserve(1)
            confirm(1)
            return 4

        with patch.object(prod, "stage", return_value=2):
            self.dispatch(send)
        self.assertEqual(calls, ["salt", "corn", "corn", "salt"])

    def test_invalid_daily_goals(self):
        valid = (0, 0, 0, 2, 2, 2, 2)
        with self.assertRaises(ValueError):
            prod.plan({"salt": 2}, goals={"salt": valid})
        for goals in [
            False,
            [],
            {"corn": valid},
            {"salt": list(valid)},
            {"salt": valid[:-1]},
            {"salt": (0, 0, 1, 1, 1, 2, 2)},
            {"salt": (0, 0, 1, 0, 2, 2, 2)},
            {"salt": (-1, 0, 0, 2, 2, 2, 2)},
            {"salt": (0, False, 0, 2, 2, 2, 2)},
            {"salt": (0, 0, 0, 0, 0, 0, 3)},
            {"salt": (0, 0, 0, 2, 2, 2, 2.0)},
        ]:
            with self.subTest(goals=goals), self.assertRaises(ValueError):
                prod.plan({"salt": 2}, daily=True, goals=goals)
        with self.assertRaises(ValueError):
            prod.plan({"salt": 0, "corn": 1}, daily=True, goals={"salt": valid})
        for data in [prod.plan({"salt": 2}), prod.plan({"salt": 2}, daily=True)]:
            data["orders"][0]["day_goals"] = list(valid)
            with self.assertRaises(ValueError):
                prod.validate(data)

    def test_daily_stages_and_proportional_rebalance(self):
        self.items = [{"number": 1, "name": "磨坊"}, {"number": 2, "name": "磨坊"}]
        self.start_week({"salt": 2, "corn": 4, "flour": 1, "pepper": 1}, 1)
        calls = []

        def send(item, key, n, reserve, confirm):
            calls.append((item["number"], key))
            reserve(n)
            confirm(n)
            return 4

        def stage(facility, title):
            return {"普通金麦面粉": 0, "普通狼椒粉": 1}.get(title, 2)

        with patch.object(prod, "stage", stage):
            data = self.dispatch(send)
        self.assertEqual(
            calls,
            [(1, "flour"), (1, "pepper"), (1, "salt"), (1, "corn"), (2, "corn"), (2, "salt"), (2, "corn"), (2, "corn")],
        )
        self.assertEqual(data["totals"]["executed"], 8)

    def test_basic_material_cannot_monopolize_same_furnace(self):
        prod.archive(self.path, self.batch)
        with patch.dict(prod.PRODUCTS, {"ingot": ("熔炉", "青铜锭", 1)}):
            data = prod.plan({"ingot": 10, "charcoal": 10}, queue_limit=1, daily=True)
            self.batch = data["batch_id"]
            prod.persist(self.path, data)
            calls = []

            def send(item, key, n, reserve, confirm):
                calls.append(key)
                reserve(n)
                confirm(n)
                return 4

            self.dispatch(send)
            self.assertEqual(calls, ["charcoal", "ingot"] * 4)

    def test_daily_earlier_stage_precedes_distinct_facility(self):
        self.start_week({"wood": 2, "charcoal": 2}, 1)
        self.items.append({"number": 5, "name": "工作室"})
        calls = []

        def send(item, key, n, reserve, confirm):
            calls.append(key)
            reserve(n)
            confirm(n)
            return 4

        self.dispatch(send)
        self.assertEqual(calls, ["charcoal", "charcoal", "wood", "wood"])

    def test_daily_skip_shortage_and_recover(self):
        self.items = [{"number": 1, "name": "磨坊"}]
        self.start_week({"salt": 2, "corn": 4})
        calls = []

        def send(item, key, n, reserve, confirm):
            calls.append((key, n))
            if key == "salt" and len(calls) == 1:
                return 4
            reserve(n)
            confirm(n)
            return 4

        with patch.object(prod, "stage", return_value=2):
            self.dispatch(send)
            self.today.return_value = date(2026, 12, 31)
            self.dispatch(send)
        self.assertEqual(calls, [("salt", 2), ("corn", 4), ("salt", 4), ("corn", 4)])

    def test_daily_max_and_invalid_data(self):
        data = self.start_week({"charcoal": 9999})
        row = data["orders"][0]
        self.assertEqual(row["target"], 69993)
        self.assertEqual(prod.due(data, row), 9999)
        for invalid in [None, "20261230", "garbage", "2026-02-30"]:
            with self.assertRaises(ValueError):
                prod.validate(dict(data, start_date=invalid))
        with self.assertRaises(ValueError):
            prod.validate({k: v for k, v in data.items() if k != "start_date"})
        for invalid in (True, 0, 9998):
            with self.assertRaises(ValueError):
                prod.validate(dict(data, orders=[dict(row, daily_target=invalid)]))
        self.today.return_value = date(2027, 1, 30)
        calls = []

        def send(item, key, n, reserve, confirm):
            calls.append(n)
            reserve(n)
            confirm(n)
            return 4

        self.assertEqual(self.dispatch(send)["totals"]["remaining"], 0)
        self.assertEqual(calls, [9999] * 7)

    def test_daily_uncertain_click_blocks_tomorrow(self):
        self.start_week({"charcoal": 501})
        self.pending()
        self.today.return_value = date(2026, 12, 31)
        with self.assertRaises(ValueError):
            self.dispatch(Mock())
        data = prod.reconcile(self.path, self.batch, True)
        self.assertEqual(prod.due(data, data["orders"][0]), 502)

    def test_legacy_targets_unchanged(self):
        data = prod.read(self.path)
        self.assertEqual(prod.day_index(data), 1)
        self.assertEqual(prod.due(data, data["orders"][0]), 501)
        self.assertNotIn("start_date", data)
        with self.assertRaises(ValueError):
            prod.plan({"charcoal": 10000})
        with self.assertRaises(ValueError):
            prod.plan({"charcoal": 10}, daily="1")

    def test_dynamic_catalog_persists_only_identity(self):
        prod.archive(self.path, self.batch)
        catalog = {}
        for i in range(48):
            name = f"料理{i}"
            key = "r_" + hashlib.sha256(f"料理铺\n{name}".encode()).hexdigest()[:20]
            catalog[key] = {"name": name, "facility": "料理铺", "page": i // 8, "x": 600, "y": 350, "tab": "美食"}
        data = prod.plan({"charcoal": 1, **dict.fromkeys(catalog, 2)}, catalog)
        self.batch = data["batch_id"]
        prod.persist(self.path, data)
        saved = prod.read(self.path)
        self.assertEqual(len(saved["orders"]), 49)
        for row in saved["orders"][1:]:
            self.assertEqual(row["recipe"], catalog[row["order"]]["name"])
            self.assertFalse({"x", "y", "page", "tab"} & row.keys())
        self.items.append({"number": 7, "name": "料理铺"})

        def submit(item, key, n, reserve, confirm):
            self.assertEqual(item["number"], 3 if key == "charcoal" else 7)
            reserve(n)
            confirm(n)

        self.assertEqual(self.dispatch(submit)["totals"]["executed"], 97)

    def test_dynamic_recipe_mismatch_is_rejected(self):
        key = "r_" + hashlib.sha256("料理铺\n炖菜".encode()).hexdigest()[:20]
        for catalog in (
            None,
            {},
            {key: {"name": "炖肉", "facility": "料理铺"}},
            {key: {"name": "炖菜", "facility": "烹饪锅"}},
        ):
            with self.assertRaises(ValueError):
                prod.plan({key: 1}, catalog)
        data = prod.plan({key: 1}, {key: {"name": "炖菜", "facility": "料理铺"}})
        data["orders"][0]["recipe"] = "甜点"
        with self.assertRaises(ValueError):
            prod.validate(data)

    def pending(self):
        def submit(item, key, n, reserve, confirm):
            reserve(500)
            raise TimeoutError

        with self.assertRaises(TimeoutError):
            self.dispatch(submit)

    def test_no_overwrite_while_uncertain(self):
        self.pending()
        with self.assertRaises(ValueError):
            prod.persist(self.path, prod.plan({"wood": 2}))
        with self.assertRaises(ValueError):
            prod.archive(self.path, self.batch)
        with self.assertRaises(ValueError):
            prod.reconcile(self.path, self.batch, 1)  # ty: ignore[invalid-argument-type]
        with self.assertRaises(ValueError):
            prod.reconcile(self.path, "other", True)
        self.assertTrue(prod.read(self.path)["blocked"])

    def test_stale_review_cannot_confirm_a_different_attempt(self):
        self.pending()
        old = prod.read(self.path)
        prod.reconcile(self.path, self.batch, False, snapshot=old)
        self.pending()
        with self.assertRaises(ValueError):
            prod.reconcile(self.path, self.batch, True, snapshot=old)
        self.assertTrue(prod.read(self.path)["blocked"])

    def test_accept_once_and_resume(self):
        self.pending()
        data = prod.reconcile(self.path, self.batch, True)
        self.assertEqual(data["totals"]["remaining"], 1)
        with self.assertRaises(ValueError):
            prod.reconcile(self.path, self.batch, True)

        def finish(item, key, n, reserve, confirm):
            self.assertEqual((item["number"], n), (4, 1))
            reserve(1)
            confirm(1)

        self.dispatch(finish)
        prod.persist(self.path, prod.plan({"wood": 2}))
        (history,) = (self.path.parent / "history").glob("*.json")
        self.assertEqual(prod.read(history)["totals"]["executed"], 501)

    def test_reject_preserves_remaining_and_archives(self):
        self.pending()
        data = prod.reconcile(self.path, self.batch, False)
        self.assertEqual(data["totals"]["remaining"], 501)
        self.assertFalse(data["blocked"])
        self.assertFalse(data["reconciliations"][0]["accepted"])
        target = prod.archive(self.path, self.batch)
        self.assertEqual(prod.read(target), data)
        self.assertIsNone(prod.read(self.path))
        with self.assertRaises(ValueError):
            self.dispatch(Mock())

    def test_incorrect_confirmation_leaves_intent(self):
        def submit(item, key, n, reserve, confirm):
            reserve(500)
            confirm(501)

        with self.assertRaises(ValueError):
            self.dispatch(submit)
        self.assertTrue(prod.read(self.path)["blocked"])

    def test_lost_confirmation_write_does_not_clear_intent(self):
        def submit(item, key, n, reserve, confirm):
            reserve(500)
            with patch.object(prod.locations, "write_json", side_effect=OSError):
                confirm(500)

        with self.assertRaises(OSError):
            self.dispatch(submit)
        self.assertTrue(prod.read(self.path)["blocked"])

    def test_reentry_and_repeat_reserve_blocked(self):
        def submit(item, key, n, reserve, confirm):
            with self.assertRaises(OSError):
                self.dispatch(Mock())
            with self.assertRaises(OSError):
                prod.archive(self.path, self.batch)
            reserve(1)
            confirm(1)
            with self.assertRaises(ValueError):
                reserve(1)

        self.assertEqual(self.dispatch(submit)["totals"]["executed"], 2)

    def test_one_visit_per_pass_and_explicit_resume(self):
        self.items *= 2
        calls = []

        def submit(item, key, n, reserve, confirm):
            calls.append(item["number"])
            reserve(1)
            confirm(1)

        self.dispatch(submit)
        self.dispatch(submit)
        self.assertEqual(calls, [3, 4, 3, 4])

    def test_prefers_same_station_for_capped_batch(self):
        calls = []

        def submit(item, key, n, reserve, confirm):
            calls.append((item["number"], n))
            reserve(min(n, 500))
            confirm(min(n, 500))
            return 2

        result = self.dispatch(submit)
        self.assertEqual(calls, [(3, 501), (3, 1)])
        self.assertEqual(result["totals"]["remaining"], 0)
        self.dispatch(submit)
        self.assertEqual(len(calls), 2)

    def test_initial_capacity_cannot_grow_and_shared_across_recipes(self):
        prod.archive(self.path, self.batch)
        calls = []
        with patch.dict(prod.PRODUCTS, {"other": ("熔炉", "测试", 1)}):
            data = prod.plan({"charcoal": 1, "other": 8}, queue_limit=1)
            self.batch = data["batch_id"]
            prod.persist(self.path, data)

            def submit(item, key, n, reserve, confirm):
                calls.append(item["number"])
                reserve(n)
                confirm(n)
                return 2 if len(calls) == 1 else 4

            result = self.dispatch(submit)
            self.assertEqual(calls, [3, 3, 4, 4, 4, 4])
            self.assertEqual(result["totals"]["remaining"], 3)

    def test_no_progress_moves_on_and_capacity_can_shrink(self):
        calls = []

        def submit(item, key, n, reserve, confirm):
            calls.append(item["number"])
            if item["number"] == 3:
                return 3
            reserve(2)
            confirm(2)
            return 4 if len(calls) == 2 else 1

        result = self.dispatch(submit)
        self.assertEqual(calls, [3, 4, 4])
        self.assertEqual(result["totals"]["remaining"], 497)

    def test_stale_confirmation_cannot_consume_new_intent(self):
        callbacks = []

        def submit(item, key, n, reserve, confirm):
            reserve(1)
            callbacks.append(confirm)
            callbacks[0](1)
            return 4

        with self.assertRaises(ValueError):
            self.dispatch(submit)
        data = prod.read(self.path)
        self.assertTrue(data["blocked"])
        self.assertEqual(data["totals"]["executed"], 1)
        self.assertEqual(data["totals"]["pending_confirmation"], 1)

    def test_distinct_recipes_may_share_station(self):
        prod.archive(self.path, self.batch)
        with patch.dict(prod.PRODUCTS, {"other": ("熔炉", "测试", 1)}):
            data = prod.plan({"charcoal": 1, "other": 1})
            self.batch = data["batch_id"]
            prod.persist(self.path, data)

            def submit(item, key, n, reserve, confirm):
                self.assertEqual(item["number"], 3)
                reserve(n)
                confirm(n)

            self.assertEqual(self.dispatch(submit)["totals"]["executed"], 2)

    def test_busy_next_station_allows_reuse_on_resume(self):
        self.pending()
        prod.reconcile(self.path, self.batch, True)
        calls = []

        def submit(item, key, n, reserve, confirm):
            calls.append(item["number"])
            if item["number"] == 3:
                reserve(n)
                confirm(n)

        self.assertEqual(self.dispatch(submit)["totals"]["remaining"], 0)
        self.assertEqual(calls, [4, 3])

    def test_bad_progress_fails_closed(self):
        self.pending()
        for fault in ("totals", "receipt", "station", "multiple", "flag"):
            data = prod.read(self.path)
            entries = data["orders"][0]["facilities"]
            if fault == "totals":
                data["totals"]["remaining"] = 2
            elif fault == "receipt":
                entries[0]["executed"] = 0
            elif fault == "station":
                entries[0]["station"] = False
            elif fault == "multiple":
                entries[:] = [{"station": n, "pending_confirmation": 250} for n in (3, 4)]
            else:
                data["blocked"] = False
            with self.assertRaises(ValueError):
                prod.validate(data)
