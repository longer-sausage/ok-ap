import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.tasks.home_orders import locations, plan_file, production, recipe_book


class PlanFileTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(locations, "USER_DATA", root))
        self.path = plan_file.path_for()
        self.key = recipe_book.recipe_key("料理铺", "炖菜")
        self.book = {self.key: {"facility": "料理铺", "name": "炖菜", "x": 600, "y": 300, "page": 1, "tab": "all"}}
        self.counts = {self.key: 23, "charcoal": 501}
        plan_file.save(self.path, self.counts, 500, self.book)

    def test_portable_order_and_local_positions(self):
        data = json.loads(self.path.read_text(encoding="utf8"))
        self.assertEqual(
            data,
            {
                "version": 1,
                "queue_limit": 500,
                "orders": [
                    {"facility": "料理铺", "recipe": "炖菜", "quantity": 23},
                    {"facility": "熔炉", "recipe": "木炭", "quantity": 501},
                ],
            },
        )
        self.book[self.key].update(x=1024, y=450, page=5)
        counts, limit = plan_file.load(self.path, self.book)
        self.assertEqual(list(counts.items()), list(self.counts.items()))
        self.assertEqual(limit, 500)
        self.assertFalse(production.progress_path().exists())

    def test_account_isolation_and_auto_limit(self):
        other = plan_file.path_for("../second")
        self.assertNotEqual(other, self.path)
        self.assertEqual(other.parent, self.path.parent)
        plan_file.save(other, {"wood": 1, "salt": 0}, 0, {})
        self.assertEqual(plan_file.load(other, {}), ({"wood": 1}, 0))
        self.assertEqual(plan_file.load(self.path, self.book), (self.counts, 500))

    def test_csv_roundtrip_credits_only_reduce_targets(self):
        path = self.path.with_suffix(".csv")
        plan_file.save(path, self.counts, 500, self.book, executed={"charcoal": 500, self.key: 23})
        self.assertTrue(path.read_bytes().startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r\r\n", path.read_bytes())
        self.assertEqual(plan_file.load(path, self.book), ({"charcoal": 1}, 500))
        self.assertFalse(production.progress_path().exists())

    def test_csv_empty_quantities_and_normal_prefix(self):
        path = self.path.with_suffix(".csv")
        path.write_text("设施,产物,数量,已执行数量\n料理铺,普通炖菜,7,2\n磨坊,盐,,\n熔炉,木炭,0,\n", encoding="utf8")
        self.assertEqual(plan_file.load(path, self.book), ({self.key: 5}, 0))
        plan_file.save(path, {"flour": 2}, 0, self.book)
        self.assertEqual(
            path.read_text(encoding="utf-8-sig").splitlines(), ["设施,产物,数量,已执行数量", "磨坊,普通金麦面粉,2,"]
        )

    def test_daily_template_round_trip_and_strict_separation(self):
        for ext in (".csv", ".json"):
            template = self.path.with_suffix(ext)
            plan_file.save(template, self.counts, 40, self.book, daily=True)
            self.assertEqual(plan_file.load_schedule(template, self.book), (self.counts, 40, True))
            with self.assertRaises(ValueError):
                plan_file.load(template, self.book)
        template = self.path.with_suffix(".csv")
        template.write_text("设施,产物,每日数量,已执行数量\n磨坊,盐,10,5\n", encoding="utf8")
        with self.assertRaises(ValueError):
            plan_file.load_schedule(template, self.book)

    def test_csv_invalid_progress_and_duplicates(self):
        path = self.path.with_suffix(".csv")
        for rows in (
            "磨坊,盐,2,3",
            "磨坊,盐,1,1",
            "磨坊,盐,=3,",
            "磨坊,盐,-1,",
            "磨坊,盐,10000,",
            "磨坊,盐,1,1\n磨坊,盐,1,",
            "磨坊,盐,1,0,extra",
        ):
            path.write_text("设施,产物,数量,已执行数量\n" + rows, encoding="utf8")
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                plan_file.load(path, self.book)
        with self.assertRaises(ValueError):
            plan_file.save(path, self.counts, 0, self.book, executed={"charcoal": 502})

    def test_requires_current_catalog(self):
        with self.assertRaises(ValueError):
            plan_file.load(self.path, {})
        with self.assertRaises(FileNotFoundError):
            plan_file.load(plan_file.path_for("missing"), {})

    def test_builtin_wins_and_alias_cannot_duplicate(self):
        key = recipe_book.recipe_key("磨坊", "金麦面粉")
        book = {key: {"facility": "磨坊", "name": "金麦面粉"}}
        plan_file.save(self.path, {key: 8}, 1, book)
        self.assertEqual(plan_file.load(self.path, book), ({"flour": 8}, 1))
        with self.assertRaises(ValueError):
            plan_file.save(self.path, {key: 8, "flour": 8}, 1, book)

    def test_reject_foreign_data_and_bad_quantities(self):
        raw = self.path.read_text(encoding="utf8")
        for extra in (
            {"station": 1},
            {"x": 700},
            {"executed": 2},
            {"quantity": True},
            {"quantity": -1},
            {"quantity": 0},
            {"quantity": 10000},
        ):
            data = json.loads(raw)
            data["orders"][0].update(extra)
            self.path.write_text(json.dumps(data), encoding="utf8")
            with self.assertRaises(ValueError):
                plan_file.load(self.path, self.book)
        for extra in (
            {"orders": []},
            {"batch_id": "old"},
            {"queue_limit": 10000},
            {"queue_limit": False},
            {"version": 2},
            {"version": True},
        ):
            self.path.write_text(json.dumps({**json.loads(raw), **extra}), encoding="utf8")
            with self.assertRaises(ValueError):
                plan_file.load(self.path, self.book)
        self.path.write_text('{"version":1,' + raw[1:], encoding="utf8")
        with self.assertRaises(ValueError):
            plan_file.load(self.path, self.book)

    def test_bad_save_and_replace_failure_leave_previous_plan(self):
        with self.assertRaises(ValueError):
            plan_file.save(self.path, {}, 0, {})
        with patch.object(locations.os, "replace", side_effect=PermissionError), self.assertRaises(PermissionError):
            plan_file.save(self.path, {"wood": 8}, 0, {})
        self.assertEqual(plan_file.load(self.path, self.book), (self.counts, 500))
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
