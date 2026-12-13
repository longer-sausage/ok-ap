"""Expand supported finished goods into net work orders before the first run."""

from collections import Counter
from dataclasses import dataclass
from itertools import pairwise

from src.tasks.home_orders import production
from src.tasks.home_orders.priority import stage

# One craft per unit; bonus drops and material refunds are not guaranteed.
# Only manufactured inputs appear here. Gathering, farming and purchases stay external.
INPUTS = {
    "南瓜杰克蛋糕": {"金麦面粉": 2, "玉米粉": 2},
    "暖洋洋炖菜": {"玉米粉": 2, "红茄酱": 4, "狼椒粉": 2},
    "金麦腿扒千层": {"派派粉": 4, "金麦面粉": 6, "新月薯泥": 4},
    "跑得快": {"狼椒粉": 2},
    "浮浮云朵糖": {},
    "红萝排骨汤": {},
    "奶香薯泥": {"新月薯泥": 4},
    "苗鸡木雕": {"软木板": 5},
    "古力炉": {"坚岩砖": 5},
    "木关节岩蹄玩具": {"硬木板": 5},
    "旋转小马音乐盒": {"硬木板": 5, "空铁锭": 5},
    "浮音风铃": {"风铜锭": 3},
    "公正之仪摆件": {"镜铁锭": 5},
    "雕花首饰盒": {"尘石砖": 5, "软木板": 5},
    "轻羽冠": {"青铜锭": 4},
    **{name: {"木炭": 1} for name in ("青铜锭", "风铜锭", "镜铁锭", "空铁锭")},
}
_BUILDINGS = {
    "金麦面粉": ("磨坊",),
    "玉米粉": ("磨坊",),
    "新月薯泥": ("磨坊",),
    "狼椒粉": ("磨坊",),
    "红茄酱": ("磨坊",),
    "派派粉": ("磨坊",),
    "木炭": ("熔炉", "熔炼铺"),
    "尘石砖": ("熔炉", "熔炼铺"),
    "坚岩砖": ("熔炼铺",),
    "硬木板": ("工作室",),
    "软木板": ("工作台", "工作室"),
    "青铜锭": ("熔炉", "熔炼铺"),
    "风铜锭": ("熔炼铺", "熔炉"),
    "镜铁锭": ("熔炼铺",),
    "空铁锭": ("熔炼铺",),
}


class SupplyLimitError(ValueError):
    """A single intermediate target exceeds the per-day plan limit."""


@dataclass(frozen=True)
class Supplies:
    targets: dict[str, int]
    producers: dict[str, str]

    def expand(self, inventory, *, daily):
        """Recalculate each cumulative horizon from the same opening balance."""
        if set(inventory) != set(self.producers.values()) or any(
            type(n) is not int or n < 0 for n in inventory.values()
        ):
            raise ValueError("Incomplete stock")
        curves = {key: [] for key in self.producers.values()}
        for day in range(1, 8 if daily else 2):
            needs = Counter()
            for name, count in self.targets.items():
                for ingredient, cost in INPUTS[name].items():
                    needs[ingredient] += cost * count * day
            # Producers are in ascending stage. Aggregate consumers before debiting a shared input.
            for name, key in reversed(self.producers.items()):
                work = max(0, needs[name] - inventory[key])
                curves[key].append(work)
                for ingredient, cost in INPUTS.get(name, {}).items():
                    needs[ingredient] += cost * work
        return {key: tuple(values) for key, values in curves.items()}

    def build(self, base, book, limit, inventory, *, daily):
        curves = self.expand(inventory, daily=daily)
        quantities = {
            key: max(b - a for a, b in pairwise((0, *values))) for key, values in curves.items() if values[-1]
        }
        for name, key in self.producers.items():
            if quantities.get(key, 0) > 9999:
                raise SupplyLimitError(f"{name}   {quantities[key]} > 9999")
        if quantities.keys() & base.keys():
            raise ValueError("Mixed intermediate and finished targets")
        goals = {key: curves[key] for key in quantities} if daily else {}
        data = production.plan({**quantities, **base}, book, limit, daily=daily, goals=goals)
        data["generated"] = list(quantities)
        return data


def resolve(base, book, items):
    available = {item["name"] for item in items}
    index = {(entry["facility"], entry["name"].removeprefix("普通")): key for key, entry in book.items()}
    for key, (facility, name, _) in production.PRODUCTS.items():
        index[facility, name.removeprefix("普通")] = key
    targets = Counter()
    needed = set()

    def visit(name):
        for ingredient in INPUTS.get(name, {}):
            if ingredient in needed:
                continue
            if ingredient not in _BUILDINGS or stage("", ingredient) >= stage("", name):
                raise ValueError(ingredient)
            needed.add(ingredient)
            visit(ingredient)

    for row in production.plan(base, book)["orders"]:
        name = row["recipe"].removeprefix("普通")
        if name not in INPUTS or name in _BUILDINGS or row["facility"] not in available:
            raise ValueError(name)
        targets[name] += row["target"]
        visit(name)
    if not needed:
        raise ValueError("No intermediate inputs")
    producers = {}
    for name in sorted(needed, key=lambda n: (stage("", n), n)):
        for facility in _BUILDINGS[name]:
            if facility in available and (facility, name) in index:
                producers[name] = index[facility, name]
                break
        else:
            raise ValueError(name)
    return Supplies(dict(targets), producers)
