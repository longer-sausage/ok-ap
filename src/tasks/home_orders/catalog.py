"""Supported PC recipes. The cost is checked against the live quantity preview."""

PRODUCTS = {
    "wood": ("工作室", "苗鸡木雕", 5),
    "flour": ("磨坊", "普通金麦面粉", 3),
    "charcoal": ("熔炉", "木炭", 1),
    "leather": ("制革台", "粗糙皮革", 3),
    "salt": ("磨坊", "盐", 3),
    "potato": ("磨坊", "普通新月薯泥", 3),
    "pepper": ("磨坊", "普通狼椒粉", 3),
    "tomato": ("磨坊", "普通红茄酱", 3),
    "corn": ("磨坊", "普通玉米粉", 3),
    "pie": ("磨坊", "普通派派粉", 3),
}

MILL_KEYS = {
    "salt": "product_salt",
    "potato": "product_moon_potato",
    "pepper": "product_wolf_pepper",
    "tomato": "product_tomato_sauce",
    "corn": "product_corn_flour",
    "pie": "product_pie_flour",
}
