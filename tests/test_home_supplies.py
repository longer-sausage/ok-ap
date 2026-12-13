import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.tasks.home_orders import production, supplies
from src.tasks.home_orders.recipe_book import recipe_key


class SupplyTest(unittest.TestCase):
    def setUp(self):
        self.book = {}
        self.items = []
        for station, names in {
            "工作室": ["旋转小马音乐盒", "木关节岩蹄玩具", "硬木板", "软木板", "浮音风铃"],
            "工作台": ["软木板"],
            "熔炼铺": ["空铁锭", "风铜锭", "木炭"],
            "熔炉": ["木炭"],
            "磨坊": [],
            "料理铺": ["金麦腿扒千层", "南瓜杰克蛋糕", "红萝排骨汤"],
        }.items():
            self.items.append({"name": station})
            for name in names:
                self.book[recipe_key(station, name)] = {"name": name, "facility": station}
        self.music = recipe_key("工作室", "旋转小马音乐盒")
        self.toy = recipe_key("工作室", "木关节岩蹄玩具")
        self.iron = recipe_key("熔炼铺", "空铁锭")
        self.board = recipe_key("工作室", "硬木板")

    def resolve(self, base):
        return supplies.resolve(base, self.book, self.items)

    def test_shared_stock_and_nested_stock_charged_once(self):
        base = {self.music: 100, self.toy: 40}
        req = self.resolve(base)
        net = req.expand({self.iron: 100, self.board: 55, "charcoal": 15}, daily=False)
        self.assertEqual(net, {self.iron: (400,), self.board: (645,), "charcoal": (385,)})

    def test_no_charcoal_needed_if_ingots_covered(self):
        base = {self.music: 2}
        data = self.resolve(base).build(base, self.book, 0, {self.board: 10, self.iron: 10, "charcoal": 0}, daily=False)
        self.assertEqual(data["generated"], [])
        self.assertEqual(len(data["orders"]), 1)

    def test_opening_balance_and_restart(self):
        base = {self.music: 10}
        stock = {self.board: 175, self.iron: 50, "charcoal": 25}
        plan = self.resolve(base).build(base, self.book, 0, stock, daily=True)
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "p.json"
        production.persist(path, plan)
        rows = {r["order"]: r for r in production.read(path)["orders"]}
        self.assertEqual(rows[self.board]["day_goals"], [0, 0, 0, 25, 75, 125, 175])
        self.assertEqual(rows["charcoal"]["day_goals"], [0, 25, 75, 125, 175, 225, 275])
        self.assertEqual(rows[self.iron]["target"], 300)
        with patch.object(production, "day_index", return_value=2):
            self.assertEqual(production.due(plan, rows["charcoal"]), 25)
            self.assertEqual(production.due(plan, rows[self.board]), 0)
        self.assertEqual(rows[self.music]["target"], 70)

    def test_shared_flour(self):
        req = self.resolve({recipe_key("料理铺", "南瓜杰克蛋糕"): 3, recipe_key("料理铺", "金麦腿扒千层"): 2})
        self.assertEqual(
            req.expand({"flour": 9, "potato": 0, "pie": 0, "corn": 3}, daily=False),
            {"flour": (9,), "potato": (8,), "pie": (8,), "corn": (3,)},
        )

    def test_mixed_unavailable_invalid_and_overflow(self):
        base = {self.music: 9999}
        req = self.resolve(base)
        for stock in (
            {},
            {self.board: 0, self.iron: -1, "charcoal": 0},
            {self.board: False, self.iron: 0, "charcoal": 0},
            {self.board: 0, self.iron: 0, "charcoal": 0},
        ):
            with self.assertRaises(ValueError):
                req.build(base, self.book, 0, stock, daily=True)
        with self.assertRaises(ValueError):
            self.resolve({self.music: 10, "charcoal": 2})
        del self.book[self.iron]
        with self.assertRaises(ValueError):
            self.resolve(base)

    def test_fallback_producer(self):
        self.items = [item for item in self.items if item["name"] != "工作台"]
        self.assertEqual(self.resolve({"wood": 1}).producers["软木板"], recipe_key("工作室", "软木板"))
