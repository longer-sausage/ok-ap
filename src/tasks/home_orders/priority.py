"""PC recipe stages and conservative single-queue limits. Always recheck in-game stock."""

_MILL = {"金麦面粉", "玉米粉", "新月薯泥", "狼椒粉", "红茄酱", "派派粉"}
_PRIMARY = _MILL | {"木炭", "尘石砖", "软木板", "坚岩砖", "硬木板"}
_INGOTS = {"青铜锭", "风铜锭", "镜铁锭", "空铁锭"}
_MEALS = {"南瓜杰克蛋糕", "暖洋洋炖菜", "金麦腿扒千层", "跑得快", "浮浮云朵糖", "红萝排骨汤", "奶香薯泥"}
_GOODS = {"苗鸡木雕", "古力炉", "木关节岩蹄玩具", "旋转小马音乐盒", "浮音风铃", "公正之仪摆件", "雕花首饰盒", "轻羽冠"}


def stage(facility: str, recipe: str) -> int:
    name = recipe.removeprefix("普通")
    if name in _PRIMARY:
        return 0
    return 1 if name in _INGOTS else 2


def requires_intermediate(recipe: str) -> bool:
    return recipe.removeprefix("普通") in _INGOTS | _GOODS | (_MEALS - {"浮浮云朵糖", "红萝排骨汤"})


def batch_limit(facility: str, recipe: str) -> int:
    name = recipe.removeprefix("普通")
    if name in _MEALS:
        return 50
    if name in _MILL | _GOODS:
        return 100
    if name in _PRIMARY | _INGOTS or facility == "熔炉":
        return 500
    return 9999
