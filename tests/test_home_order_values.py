import unittest

from src.tasks.home_orders.interface import item_name
from src.tasks.home_orders.values import ORDER_VALUES, OrderVerdict, order_value


class OrderValueTests(unittest.TestCase):
    def test_table_size(self):
        self.assertEqual(len(ORDER_VALUES), 174)

    def test_screenshot_orders(self):
        self.assertIs(order_value("空铁工艺特级委托", "advanced").verdict, OrderVerdict.AVOID)
        self.assertIs(order_value("精鞣皮革海量供应", "intermediate").verdict, OrderVerdict.OK)
        self.assertIs(order_value("硬木海量收购", "normal").verdict, OrderVerdict.OK)
        self.assertIs(order_value("蓝晶海量收购", "normal").verdict, OrderVerdict.RECOMMENDED)

    def test_avoid_items(self):
        self.assertIs(order_value("木炭供应", "intermediate").verdict, OrderVerdict.AVOID)
        self.assertIs(order_value("空铁锭海量供应", "intermediate").verdict, OrderVerdict.AVOID)
        self.assertIs(order_value("迷你狼神石俑委托", "advanced").verdict, OrderVerdict.AVOID)
        self.assertIs(order_value("狼神石俑批量委托", "advanced").verdict, OrderVerdict.AVOID)
        self.assertEqual(order_value("空铁工艺特级委托", "advanced").item, "铁艺花园雕塑")

    def test_recommended_items(self):
        self.assertIs(order_value("月麻布订单", "intermediate").verdict, OrderVerdict.RECOMMENDED)
        self.assertIs(order_value("浮音风铃委托", "advanced").verdict, OrderVerdict.RECOMMENDED)
        self.assertIs(order_value("苗鸡木雕批量委托", "advanced").verdict, OrderVerdict.OK)
        self.assertIs(order_value("轻羽冠批量委托", "advanced").verdict, OrderVerdict.RECOMMENDED)

    def test_unknown_order(self):
        self.assertIsNone(order_value("不存在的订单", "normal"))

    def test_localized_title_aliases(self):
        self.assertIs(order_value(item_name("ユースベリーの調達"), "normal").verdict, OrderVerdict.RECOMMENDED)
        self.assertIs(order_value(item_name("ムーンベリーの買取"), "normal").verdict, OrderVerdict.RECOMMENDED)


if __name__ == "__main__":
    unittest.main()
