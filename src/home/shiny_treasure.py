"""闪亮奇珍折扣采购。"""

from ok import TaskDisabledException

from src.core.base_game_task import BaseGameTask
from src.data.feature_list import FeatureList
from src.data.page import page_home, page_home_shiny_treasure, page_main
from src.image.stability import hamming_distance, perceptual_hash


class ItemRule:
    """定义同一商品卡必须包含和排除的模板。"""

    def __init__(
        self, requires: list[FeatureList], excludes: list[FeatureList] | None = None, max_purchases: int | None = 1
    ):
        """设置本轮购物的购买次数上限，None 表示不限次数，每次确认领奖计一次。"""
        assert max_purchases is None or max_purchases > 0
        self.requires = requires
        self.excludes = excludes or []
        self.remaining_purchases = max_purchases


class PurchaseSession:
    """管理当前屏的购买进度，购物清单与同分类的其他屏共享。"""

    def __init__(self, rules: list[ItemRule]):
        self.rules = rules
        self.selected: ItemRule | None = None
        self.purchase_clicks = 0
        self.idle_since: float | None = None

    @property
    def finished(self) -> bool:
        """清单中是否已无待购商品。"""
        return not self.rules

    def select(self, rule: ItemRule) -> None:
        """选中商品，开始新一轮购买。"""
        self.selected = rule
        self.purchase_clicks = 0
        self.reset_idle()

    def confirm_purchase(self) -> None:
        """领奖时只扣减已点击购买的商品次数，重复关闭弹窗不会重复扣减。"""
        rule = self.selected
        if self.purchase_clicks and rule is not None and rule.remaining_purchases is not None:
            rule.remaining_purchases -= 1
            if rule.remaining_purchases == 0:
                self.rules.remove(rule)
        self.selected = None
        self.purchase_clicks = 0
        self.reset_idle()

    def reset_idle(self) -> None:
        """中断连续未找到商品的计时。"""
        self.idle_since = None

    def is_idle(self, now: float) -> bool:
        """按任务活跃时间判断是否已连续两秒未找到商品。"""
        if self.idle_since is None:
            self.idle_since = now
        return now - self.idle_since >= 2


class ShinyTreasureShop:
    """在家园每日中购买折扣商品，星结卡只买幻彩。"""

    GIFTS = {
        "水晶饰品套装": FeatureList.shiny_gift_jewelry,
        "桌上游戏组合": FeatureList.shiny_gift_games,
        "皮革手帐本": FeatureList.shiny_gift_journal,
        "烤肉饭兑换券": FeatureList.shiny_gift_voucher,
        "特制花草茶": FeatureList.shiny_gift_tea,
        "冷香蜡烛": FeatureList.shiny_gift_candle,
        "苗鸡玩偶": FeatureList.shiny_gift_plush,
        "满盛果篮": FeatureList.shiny_gift_fruit,
        "手捧花束": FeatureList.shiny_gift_bouquet,
        "红宝虫手帕": FeatureList.shiny_gift_hanky,
    }
    CHARACTER, CARDS, KIBO, TREASURE, GIFT = CATEGORIES = (222, 334, 446, 558, 670)
    SWITCHES = {CHARACTER: "购买角色养成", CARDS: "购买幻彩星结卡", KIBO: "购买奇波养成", GIFT: "购买礼物"}
    PURCHASE = -1
    PURCHASE_MAX = -2
    MAX_PURCHASE_CLICKS = 3

    def __init__(self, task: BaseGameTask):
        self.task = task

    def _get_page(self, frame) -> int | None:
        """优先识别购买弹窗，再按左栏光圈位置识别分类。未识别时返回 None。"""
        track = self.task.box_of_screen(0.57, 0.54, 0.715, 0.60)
        if slider := self.task.find_one(FeatureList.shiny_slider, box=track, frame=frame):
            x = slider.center()[0] * 1920 / self.task.width
            return self.PURCHASE_MAX if abs(x - 1338) <= 3 else self.PURCHASE
        shop = page_home_shiny_treasure
        if shop.relative_box is None:
            raise ValueError("闪亮奇珍未配置分类搜索区域。")
        kwargs = dict(shop.check_kwargs)
        kwargs["box"] = self.task.box_of_screen(*shop.relative_box)
        if selected := self.task.find_one(shop.check_feature, frame=frame, **kwargs):
            # 光圈模板中心在分类点击位置下方 28 像素（1080p）。
            y = selected.center()[1] * 1080 / self.task.height - 28
            for page in self.CATEGORIES:
                if abs(y - page) <= 18:
                    return page
        return None

    def _wait_page(self, target: int) -> None:
        """点击目标分类，直到对应光圈亮起。"""
        for frame in self.task.loop(10):
            if frame is None:
                continue
            current = self._get_page(frame)
            if current == target:
                return
            if current in self.CATEGORIES:
                self.task.click(0.07, target / 1080, name=self.SWITCHES[target], after_sleep=1)

    def _scroll_page(self, page: int) -> None:
        """在目标分类内下翻一屏，列表未变化时重试。"""
        self._wait_page(page)
        before = None
        for frame in self.task.loop(10):
            if frame is None or self._get_page(frame) != page:
                continue
            h, w = frame.shape[:2]
            current = perceptual_hash(frame[h // 6 : 3 * h // 4, w // 6 : 9 * w // 10])
            if before is not None and hamming_distance(before, current) > 8:
                return
            before = current
            self.task.scroll(0.5, 0.5, -24, after_sleep=1, step=4, step_sleep=0.06)

    def _find_item(self, frame, rules: list[ItemRule], offset: float = 0):
        """每组以折扣标记定位商品，同一张卡内满足任一组的全部模板即可。"""
        area = self.task.box_of_screen(0.13, 0.09 + offset, 0.94, 0.80 + offset)
        for item in self.task.find_feature(FeatureList.shiny_discount, box=area, frame=frame):
            x, y = item.center()
            left, top = x / self.task.width, y / self.task.height
            card = self.task.box_of_screen(left, top, left + 210 / 1920, top + 200 / 1080)
            for rule in rules:
                if rule.excludes and self.task.find_one(rule.excludes, box=card, frame=frame):
                    continue
                if all(self.task.find_one(key, box=card, frame=frame) for key in rule.requires):
                    return item, rule
        return None

    def _handle_purchase_dialog(self, current: int, session: PurchaseSession) -> bool:
        """选择最大数量或点击购买，重试耗尽时返回 False。"""
        session.reset_idle()
        if session.purchase_clicks >= self.MAX_PURCHASE_CLICKS:
            self.task.log_info(f"闪亮奇珍：点击购买 {session.purchase_clicks} 次后弹窗仍在，可能余额不足，结束采购")
            return False
        if current == self.PURCHASE_MAX:
            self.task.click(0.665, 0.628, name="闪亮奇珍购买", after_sleep=1)
            session.purchase_clicks += 1
        else:
            self.task.click(0.762, 0.57, name="闪亮奇珍 MAX")
        return True

    def _buy_page(self, page: int, rules: list[ItemRule]) -> bool:
        """购买当前屏商品，购齐或连续 2 秒未找到目标时结束。

        Args:
            page: 允许点击商品的分类。
            rules: 当前分类的购物清单，达到购买次数上限后移除对应规则。

        Returns:
            当前分类完成时返回 True，购买重试耗尽时返回 False，停止后续采购。
        """
        # 礼物页停在列表底部，上方仍露出珍品道具。
        offset = 0.11 if page == self.GIFT else 0
        session = PurchaseSession(rules)
        for frame in self.task.loop(120):
            if frame is None or self.task.is_loading_screen(frame):
                session.reset_idle()
                continue
            if self.task.handle_claim_popup(frame):
                if session.purchase_clicks:
                    self.task.log_info(
                        f"闪亮奇珍：{self.SWITCHES[page]}，已获奖励，购买点击 {session.purchase_clicks} 次"
                    )
                session.confirm_purchase()
                # 等待领奖动画退场后再取帧，避免下一次点击被吞。
                self.task.sleep(0.5)
                continue
            current = self._get_page(frame)
            # 关闭领奖弹窗的点击可能被吞，确认回到分类页再结束。
            if session.finished:
                if current in self.CATEGORIES:
                    return True
                continue
            if session.selected is not None and current in (self.PURCHASE, self.PURCHASE_MAX):
                if not self._handle_purchase_dialog(current, session):
                    return False
            elif current == page and (match := self._find_item(frame, session.rules, offset)):
                item, rule = match
                session.select(rule)
                self.task.click_box(item)
            elif session.is_idle(self.task.active_time()):
                break
            self.task.sleep(0.2)
        return True

    def _buy_category(self, page: int, rules: list[ItemRule], page_count: int) -> bool:
        """从当前屏开始逐页采购，任一页购买重试耗尽时返回 False。"""
        for index in range(page_count):
            if not rules:
                break
            if index:
                self._scroll_page(page)
            if not self._buy_page(page, rules):
                return False
        return True

    def run(self) -> None:
        """家园中枢 → 闪亮奇珍 → 角色养成 → 幻彩星结卡 → 奇波养成 → 可选礼物。"""
        pages: list[tuple[int, list[ItemRule], int]] = []
        for page, page_count in ((self.CHARACTER, 1), (self.CARDS, 1), (self.KIBO, 2)):
            if self.task.config.get(self.SWITCHES[page], True):
                if page == self.CARDS:
                    rule = ItemRule(requires=[FeatureList.shiny_rainbow])
                else:
                    skip_eggs = page == self.KIBO and not self.task.config.get("购买奇波蛋", False)
                    rule = ItemRule(
                        requires=[], max_purchases=None, excludes=[FeatureList.shiny_egg] if skip_eggs else []
                    )
                pages.append((page, [rule], page_count))
        if self.task.config.get(self.SWITCHES[self.GIFT], False):
            gifts: list[ItemRule] = [
                ItemRule(requires=[icon]) for name, icon in self.GIFTS.items() if self.task.config.get(name, False)
            ]
            if gifts:
                pages.append((self.GIFT, gifts, 1))

        if not pages:
            return
        if not self.task.ui_ensure(page_home_shiny_treasure):
            raise TaskDisabledException()
        for page, rules, page_count in pages:
            self._wait_page(page)
            self.task.log_info(f"闪亮奇珍：开始{self.SWITCHES[page]}")
            if not self._buy_category(page, rules, page_count):
                break
        for frame in self.task.loop(10):
            if frame is None:
                continue
            current = self._get_page(frame)
            if current in (self.PURCHASE, self.PURCHASE_MAX):
                self.task.send_key("esc", after_sleep=1)
            elif current in self.CATEGORIES or self.task._ui_page_appear_in_frame(page_home, frame):
                break
        if not self.task.ui_ensure(page_main):
            raise TaskDisabledException()
