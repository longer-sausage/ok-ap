"""家园订单性价比表（由 promilia.wiki 家园订单目录整理）。

数据来源：https://promilia.wiki/home?section=家园订单
553 条订单按（订单标题, 档位）合并为 174 条；不分级仅用于判断订单价值。
刷新后需求物品会换，订单标题也随之更新（标题包含需求物品），档位与星识等级不变；
每次刷新后应重新扫描看板读取新标题再查表。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from src.tasks.home_orders.interface import item_name


class OrderVerdict(Enum):
    RECOMMENDED = "推荐做"
    OK = "可做"
    AVOID = "不推荐做"


@dataclass(frozen=True)
class OrderValue:
    item: str
    verdict: OrderVerdict


# 刷新优先级：高级 → 中级 → 普通
REFRESH_TIER_ORDER = ("advanced", "intermediate", "normal")

# key: (订单标题, 档位 normal/intermediate/advanced)
ORDER_VALUES: dict[tuple[str, str], OrderValue] = {
    ("古力炉大量委托", "advanced"): OrderValue("古力炉", OrderVerdict.RECOMMENDED),
    ("木矿特级委托", "advanced"): OrderValue("旋转小马音乐盒", OrderVerdict.RECOMMENDED),
    ("森镜木鼓大量委托", "advanced"): OrderValue("森镜木鼓", OrderVerdict.RECOMMENDED),
    ("森镜木鼓批量委托", "advanced"): OrderValue("森镜木鼓", OrderVerdict.OK),
    ("浮音风铃委托", "advanced"): OrderValue("浮音风铃", OrderVerdict.RECOMMENDED),
    ("浮音风铃批量委托", "advanced"): OrderValue("浮音风铃", OrderVerdict.OK),
    ("狼神石俑批量委托", "advanced"): OrderValue("迷你狼神石俑", OrderVerdict.AVOID),
    ("石矿特级委托", "advanced"): OrderValue("彩窗装饰", OrderVerdict.RECOMMENDED),
    ("空铁工艺特级委托", "advanced"): OrderValue("铁艺花园雕塑", OrderVerdict.AVOID),
    ("苗鸡木雕委托", "advanced"): OrderValue("苗鸡木雕", OrderVerdict.RECOMMENDED),
    ("苗鸡木雕批量委托", "advanced"): OrderValue("苗鸡木雕", OrderVerdict.OK),
    ("轻羽冠大量委托", "advanced"): OrderValue("轻羽冠", OrderVerdict.RECOMMENDED),
    ("轻羽冠批量委托", "advanced"): OrderValue("轻羽冠", OrderVerdict.RECOMMENDED),
    ("迷你狼神石俑委托", "advanced"): OrderValue("迷你狼神石俑", OrderVerdict.AVOID),
    ("镜铁工艺特级委托", "advanced"): OrderValue("公正之仪摆件", OrderVerdict.OK),
    ("首饰盒大量委托", "advanced"): OrderValue("雕花首饰盒", OrderVerdict.RECOMMENDED),
    ("首饰盒批量委托", "advanced"): OrderValue("雕花首饰盒", OrderVerdict.OK),
    ("高级木制工艺品", "advanced"): OrderValue("木关节岩蹄玩具", OrderVerdict.RECOMMENDED),
    ("高级皮革工艺品", "advanced"): OrderValue("拼色皮革风景画", OrderVerdict.RECOMMENDED),
    ("高级镜铁工艺品", "advanced"): OrderValue("公正之仪摆件", OrderVerdict.RECOMMENDED),
    ("云棉布海量供应", "intermediate"): OrderValue("云棉布", OrderVerdict.RECOMMENDED),
    ("坚岩砖大量供应", "intermediate"): OrderValue("坚岩砖", OrderVerdict.OK),
    ("坚岩砖海量供应", "intermediate"): OrderValue("坚岩砖", OrderVerdict.OK),
    ("尘石砖供应", "intermediate"): OrderValue("尘石砖", OrderVerdict.OK),
    ("尘石砖大量供应", "intermediate"): OrderValue("尘石砖", OrderVerdict.OK),
    ("尘石砖海量供应", "intermediate"): OrderValue("尘石砖", OrderVerdict.OK),
    ("尘石砖订单", "intermediate"): OrderValue("尘石砖", OrderVerdict.OK),
    ("月麻布大量供应", "intermediate"): OrderValue("月麻布", OrderVerdict.RECOMMENDED),
    ("月麻布海量供应", "intermediate"): OrderValue("月麻布", OrderVerdict.RECOMMENDED),
    ("月麻布订单", "intermediate"): OrderValue("月麻布", OrderVerdict.RECOMMENDED),
    ("木炭供应", "intermediate"): OrderValue("木炭", OrderVerdict.AVOID),
    ("木炭大量供应", "intermediate"): OrderValue("木炭", OrderVerdict.AVOID),
    ("木炭订单", "intermediate"): OrderValue("木炭", OrderVerdict.AVOID),
    ("硬木板大量供应", "intermediate"): OrderValue("硬木板", OrderVerdict.OK),
    ("硬木板海量供应", "intermediate"): OrderValue("硬木板", OrderVerdict.OK),
    ("空铁锭海量供应", "intermediate"): OrderValue("空铁锭", OrderVerdict.AVOID),
    ("粗糙皮革大量供应", "intermediate"): OrderValue("粗糙皮革", OrderVerdict.OK),
    ("粗糙皮革海量供应", "intermediate"): OrderValue("粗糙皮革", OrderVerdict.OK),
    ("粗糙皮革订单", "intermediate"): OrderValue("粗糙皮革", OrderVerdict.OK),
    ("精鞣皮革大量供应", "intermediate"): OrderValue("精鞣皮革", OrderVerdict.OK),
    ("精鞣皮革海量供应", "intermediate"): OrderValue("精鞣皮革", OrderVerdict.OK),
    ("软木板供应", "intermediate"): OrderValue("软木板", OrderVerdict.OK),
    ("软木板大量供应", "intermediate"): OrderValue("软木板", OrderVerdict.OK),
    ("软木板海量供应", "intermediate"): OrderValue("软木板", OrderVerdict.OK),
    ("软木板订单", "intermediate"): OrderValue("软木板", OrderVerdict.OK),
    ("镜铁锭大量供应", "intermediate"): OrderValue("镜铁锭", OrderVerdict.OK),
    ("镜铁锭海量供应", "intermediate"): OrderValue("镜铁锭", OrderVerdict.OK),
    ("青铜锭大量供应", "intermediate"): OrderValue("青铜锭", OrderVerdict.OK),
    ("青铜锭海量供应", "intermediate"): OrderValue("青铜锭", OrderVerdict.OK),
    ("青铜锭订单", "intermediate"): OrderValue("青铜锭", OrderVerdict.OK),
    ("风铜锭供应", "intermediate"): OrderValue("风铜锭", OrderVerdict.OK),
    ("风铜锭大量供应", "intermediate"): OrderValue("风铜锭", OrderVerdict.OK),
    ("风铜锭海量供应", "intermediate"): OrderValue("风铜锭", OrderVerdict.OK),
    ("风铜锭订单", "intermediate"): OrderValue("风铜锭", OrderVerdict.OK),
    ("云棉海量收购", "normal"): OrderValue("云棉", OrderVerdict.RECOMMENDED),
    ("元素凝质大批收购", "normal"): OrderValue("元素凝质", OrderVerdict.OK),
    ("元素凝质海量收购", "normal"): OrderValue("元素凝质", OrderVerdict.OK),
    ("兽灵之角大批收购", "normal"): OrderValue("兽灵之角", OrderVerdict.OK),
    ("兽灵之角海量收购", "normal"): OrderValue("兽灵之角", OrderVerdict.OK),
    ("兽肉大批收购", "normal"): OrderValue("新鲜的兽肉", OrderVerdict.RECOMMENDED),
    ("兽肉收购", "normal"): OrderValue("新鲜的兽肉", OrderVerdict.RECOMMENDED),
    ("兽肉海量收购", "normal"): OrderValue("新鲜的兽肉", OrderVerdict.RECOMMENDED),
    ("凝形晶核大批收购", "normal"): OrderValue("凝形晶核", OrderVerdict.OK),
    ("凝形晶核海量收购", "normal"): OrderValue("凝形晶核", OrderVerdict.OK),
    ("坚岩大批收购", "normal"): OrderValue("坚岩", OrderVerdict.OK),
    ("坚岩海量收购", "normal"): OrderValue("坚岩", OrderVerdict.OK),
    ("完整兽皮大批收购", "normal"): OrderValue("完整的兽皮", OrderVerdict.OK),
    ("完整兽皮海量收购", "normal"): OrderValue("完整的兽皮", OrderVerdict.OK),
    ("密文轮盘大批收购", "normal"): OrderValue("密文轮盘", OrderVerdict.OK),
    ("密文轮盘海量收购", "normal"): OrderValue("密文轮盘", OrderVerdict.OK),
    ("尘石大批收购", "normal"): OrderValue("尘石", OrderVerdict.OK),
    ("尘石征集", "normal"): OrderValue("尘石", OrderVerdict.OK),
    ("尘石收购", "normal"): OrderValue("尘石", OrderVerdict.OK),
    ("尘石海量收购", "normal"): OrderValue("尘石", OrderVerdict.OK),
    ("幽光鳞片大批收购", "normal"): OrderValue("幽光鳞片", OrderVerdict.OK),
    ("幽光鳞片海量收购", "normal"): OrderValue("幽光鳞片", OrderVerdict.OK),
    ("恒定核心大批收购", "normal"): OrderValue("恒定核心", OrderVerdict.OK),
    ("恒定核心海量收购", "normal"): OrderValue("恒定核心", OrderVerdict.OK),
    ("斑斓飞羽大批收购", "normal"): OrderValue("斑斓飞羽", OrderVerdict.OK),
    ("斑斓飞羽海量收购", "normal"): OrderValue("斑斓飞羽", OrderVerdict.OK),
    ("斑红菇大批收购", "normal"): OrderValue("斑红菇", OrderVerdict.RECOMMENDED),
    ("斑红菇征集", "normal"): OrderValue("斑红菇", OrderVerdict.RECOMMENDED),
    ("斑红菇收购", "normal"): OrderValue("斑红菇", OrderVerdict.RECOMMENDED),
    ("斑红菇海量收购", "normal"): OrderValue("斑红菇", OrderVerdict.RECOMMENDED),
    ("新鲜的蛋大批收购", "normal"): OrderValue("新鲜的蛋", OrderVerdict.RECOMMENDED),
    ("新鲜的蛋征集", "normal"): OrderValue("新鲜的蛋", OrderVerdict.RECOMMENDED),
    ("新鲜的蛋收购", "normal"): OrderValue("新鲜的蛋", OrderVerdict.RECOMMENDED),
    ("新鲜的蛋海量收购", "normal"): OrderValue("新鲜的蛋", OrderVerdict.RECOMMENDED),
    ("星质原液大批收购", "normal"): OrderValue("星质原液", OrderVerdict.OK),
    ("星质原液海量收购", "normal"): OrderValue("星质原液", OrderVerdict.OK),
    ("月麻大批收购", "normal"): OrderValue("月麻", OrderVerdict.RECOMMENDED),
    ("月麻收购", "normal"): OrderValue("月麻", OrderVerdict.RECOMMENDED),
    ("月麻海量收购", "normal"): OrderValue("月麻", OrderVerdict.RECOMMENDED),
    ("本质之砂大批收购", "normal"): OrderValue("本质之砂", OrderVerdict.OK),
    ("本质之砂海量收购", "normal"): OrderValue("本质之砂", OrderVerdict.OK),
    ("桃荔子大批收购", "normal"): OrderValue("桃荔子", OrderVerdict.RECOMMENDED),
    ("桃荔子征集", "normal"): OrderValue("桃荔子", OrderVerdict.RECOMMENDED),
    ("桃荔子收购", "normal"): OrderValue("桃荔子", OrderVerdict.RECOMMENDED),
    ("桃荔子海量收购", "normal"): OrderValue("桃荔子", OrderVerdict.RECOMMENDED),
    ("汁石大批收购", "normal"): OrderValue("汁石", OrderVerdict.OK),
    ("汁石征集", "normal"): OrderValue("汁石", OrderVerdict.OK),
    ("汁石收购", "normal"): OrderValue("汁石", OrderVerdict.OK),
    ("汁石海量收购", "normal"): OrderValue("汁石", OrderVerdict.OK),
    ("清月果大批收购", "normal"): OrderValue("清月果", OrderVerdict.RECOMMENDED),
    ("清月果征集", "normal"): OrderValue("清月果", OrderVerdict.RECOMMENDED),
    ("清月果收购", "normal"): OrderValue("清月果", OrderVerdict.RECOMMENDED),
    ("清月果海量收购", "normal"): OrderValue("清月果", OrderVerdict.RECOMMENDED),
    ("烟花工坊大采购", "normal"): OrderValue("闪硝矿", OrderVerdict.RECOMMENDED),
    ("破碎兽皮大批收购", "normal"): OrderValue("破损的兽皮", OrderVerdict.OK),
    ("破碎兽皮海量收购", "normal"): OrderValue("破损的兽皮", OrderVerdict.OK),
    ("破碎的兽皮收购", "normal"): OrderValue("破损的兽皮", OrderVerdict.OK),
    ("硬木大批收购", "normal"): OrderValue("硬木", OrderVerdict.OK),
    ("硬木海量收购", "normal"): OrderValue("硬木", OrderVerdict.OK),
    ("磨损部件大批收购", "normal"): OrderValue("磨损部件", OrderVerdict.OK),
    ("磨损部件海量收购", "normal"): OrderValue("磨损部件", OrderVerdict.OK),
    ("禽肉大批收购", "normal"): OrderValue("新鲜的禽肉", OrderVerdict.RECOMMENDED),
    ("禽肉收购", "normal"): OrderValue("新鲜的禽肉", OrderVerdict.RECOMMENDED),
    ("禽肉海量收购", "normal"): OrderValue("新鲜的禽肉", OrderVerdict.RECOMMENDED),
    ("移形软壳大批收购", "normal"): OrderValue("移形软壳", OrderVerdict.OK),
    ("移形软壳海量收购", "normal"): OrderValue("移形软壳", OrderVerdict.OK),
    ("空脉叶片大批收购", "normal"): OrderValue("空脉叶片", OrderVerdict.OK),
    ("空脉叶片海量收购", "normal"): OrderValue("空脉叶片", OrderVerdict.OK),
    ("空铁海量收购", "normal"): OrderValue("空铁矿", OrderVerdict.AVOID),
    ("红果大批收购", "normal"): OrderValue("红果", OrderVerdict.RECOMMENDED),
    ("红果征集", "normal"): OrderValue("红果", OrderVerdict.RECOMMENDED),
    ("红果收购", "normal"): OrderValue("红果", OrderVerdict.RECOMMENDED),
    ("红果海量收购", "normal"): OrderValue("红果", OrderVerdict.RECOMMENDED),
    ("纤维大批收购", "normal"): OrderValue("纤维", OrderVerdict.RECOMMENDED),
    ("纤维征集", "normal"): OrderValue("纤维", OrderVerdict.RECOMMENDED),
    ("纤维收购", "normal"): OrderValue("纤维", OrderVerdict.RECOMMENDED),
    ("纤维海量收购", "normal"): OrderValue("纤维", OrderVerdict.RECOMMENDED),
    ("细密软绒大批收购", "normal"): OrderValue("细密软绒", OrderVerdict.OK),
    ("细密软绒海量收购", "normal"): OrderValue("细密软绒", OrderVerdict.OK),
    ("苔覆土壤大批收购", "normal"): OrderValue("苔覆土壤", OrderVerdict.OK),
    ("苔覆土壤海量收购", "normal"): OrderValue("苔覆土壤", OrderVerdict.OK),
    ("苦阳果大批收购", "normal"): OrderValue("苦阳果", OrderVerdict.RECOMMENDED),
    ("苦阳果征集", "normal"): OrderValue("苦阳果", OrderVerdict.RECOMMENDED),
    ("苦阳果收购", "normal"): OrderValue("苦阳果", OrderVerdict.RECOMMENDED),
    ("苦阳果海量收购", "normal"): OrderValue("苦阳果", OrderVerdict.RECOMMENDED),
    ("蓝晶大批收购", "normal"): OrderValue("蓝晶", OrderVerdict.RECOMMENDED),
    ("蓝晶海量收购", "normal"): OrderValue("蓝晶", OrderVerdict.RECOMMENDED),
    ("蜜汁大批收购", "normal"): OrderValue("蜜汁", OrderVerdict.RECOMMENDED),
    ("蜜汁征集", "normal"): OrderValue("蜜汁", OrderVerdict.RECOMMENDED),
    ("蜜汁收购", "normal"): OrderValue("蜜汁", OrderVerdict.RECOMMENDED),
    ("蜜汁海量收购", "normal"): OrderValue("蜜汁", OrderVerdict.RECOMMENDED),
    ("软木大批收购", "normal"): OrderValue("软木", OrderVerdict.OK),
    ("软木征集", "normal"): OrderValue("软木", OrderVerdict.OK),
    ("软木收购", "normal"): OrderValue("软木", OrderVerdict.OK),
    ("软木海量收购", "normal"): OrderValue("软木", OrderVerdict.OK),
    ("迷你狼神石俑委托", "normal"): OrderValue("迷你狼神石俑", OrderVerdict.OK),
    ("遗落旧蜕大批收购", "normal"): OrderValue("遗落旧蜕", OrderVerdict.OK),
    ("遗落旧蜕海量收购", "normal"): OrderValue("遗落旧蜕", OrderVerdict.OK),
    ("醇厚的奶大批收购", "normal"): OrderValue("醇厚的奶", OrderVerdict.RECOMMENDED),
    ("醇厚的奶征集", "normal"): OrderValue("醇厚的奶", OrderVerdict.RECOMMENDED),
    ("醇厚的奶收购", "normal"): OrderValue("醇厚的奶", OrderVerdict.RECOMMENDED),
    ("醇厚的奶海量收购", "normal"): OrderValue("醇厚的奶", OrderVerdict.RECOMMENDED),
    ("锋锐利喙大批收购", "normal"): OrderValue("锋锐利喙", OrderVerdict.OK),
    ("锋锐利喙海量收购", "normal"): OrderValue("锋锐利喙", OrderVerdict.OK),
    ("镜铁大批收购", "normal"): OrderValue("镜铁矿", OrderVerdict.OK),
    ("镜铁海量收购", "normal"): OrderValue("镜铁矿", OrderVerdict.OK),
    ("闪锡大批收购", "normal"): OrderValue("闪锡矿", OrderVerdict.OK),
    ("闪锡收购", "normal"): OrderValue("闪锡矿", OrderVerdict.OK),
    ("闪锡海量收购", "normal"): OrderValue("闪锡矿", OrderVerdict.OK),
    ("顺滑凝脂大批收购", "normal"): OrderValue("顺滑凝脂", OrderVerdict.OK),
    ("顺滑凝脂海量收购", "normal"): OrderValue("顺滑凝脂", OrderVerdict.OK),
    ("风铜大批收购", "normal"): OrderValue("风铜矿", OrderVerdict.OK),
    ("风铜征集", "normal"): OrderValue("风铜矿", OrderVerdict.OK),
    ("风铜收购", "normal"): OrderValue("风铜矿", OrderVerdict.OK),
    ("风铜海量收购", "normal"): OrderValue("风铜矿", OrderVerdict.OK),
    ("鳞光薄膜大批收购", "normal"): OrderValue("鳞光薄膜", OrderVerdict.OK),
    ("鳞光薄膜海量收购", "normal"): OrderValue("鳞光薄膜", OrderVerdict.OK),
    ("黄玉大批收购", "normal"): OrderValue("黄玉", OrderVerdict.RECOMMENDED),
    ("黄玉收购", "normal"): OrderValue("黄玉", OrderVerdict.RECOMMENDED),
    ("黄玉海量收购", "normal"): OrderValue("黄玉", OrderVerdict.RECOMMENDED),
}

# 已知本地化标题别名（目前只覆盖已有测试样本的日语标题）。
# 未收录的本地化标题按未知保守处理：不主动刷新，也不在做推荐订单时被筛掉。
ORDER_VALUE_ALIASES: dict[tuple[str, str], OrderValue] = {
    (item_name("ユースベリーの調達"), "normal"): OrderValue("ユースベリー", OrderVerdict.RECOMMENDED),
    (item_name("ムーンベリーの買取"), "normal"): OrderValue("ムーンベリー", OrderVerdict.RECOMMENDED),
}


def order_value(title: str, tier: str) -> OrderValue | None:
    """按订单标题和档位查性价比；查不到返回 None。"""
    normalized = item_name(title)
    return ORDER_VALUES.get((normalized, tier)) or ORDER_VALUE_ALIASES.get((normalized, tier))
