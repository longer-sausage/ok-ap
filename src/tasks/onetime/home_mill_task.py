"""家园中枢 · 磨坊：按产物开关把配方排进生产队列。

流程与其它家园任务一致：主界面 → 家园中枢(page_home) → 建筑管理(page_home_building) → 磨坊。

- 磨坊在建筑管理网格里的位置因人而异，而且建筑「工作中 / 待收取」时格子上的建筑名不显示
  （OCR 读不到「磨坊」），所以先用图标模板定位；找不到再从网格空白处自下而上拖动翻页重试，
  最后才退回按建筑名匹配（只有空闲建筑才有名字）。
- 配方按 OCR 名称定位（排队后卡片顺序会变），点开后再用详情页标题复核一次，避免后面的
  MAX / 开始生产落在别的配方上；灰色卡片表示该产物所有品质都没原料，直接跳过。
- 队列 4 格：先给每种产物各排 1 个，还有空位再来一轮；可循环执行，等队列空出位置
  （或出现待领取的成品）再排下一轮，等待期间自动领掉成品。
- 坐标一律用相对比例，模板缩放交给框架，适配不同分辨率和磨坊摆放位置。
"""

from __future__ import annotations

import re
import unicodedata

import numpy as np
from ok import TaskDisabledException

from src.core.base_game_task import BaseGameTask
from src.data.feature_list import FeatureList
from src.data.page import page_home, page_home_building
from src.icons import Icons
from src.image.stability import hamming_distance, perceptual_hash
from src.tasks.onetime.home_daily_task import HomeDailyTask

# 建筑管理网格里磨坊的图标模板名（assets/templates 下按标注导出的拆分模板）
_MILL_TEMPLATE = FeatureList.home_building_mill
_MILL_MATCH_THRESHOLD = 0.76

# ── 建筑管理 ──────────────────────────────────────────────
# 建筑格子的可点区域：左侧工具列与右侧「生产建筑」说明列之间。
_BUILDING_GRID = (0.08, 0.10, 0.82, 0.95)
_BUILDING_GRID_DRAG = (0.45, 0.80, 0.45, 0.34)      # 自下而上：向下翻页
_BUILDING_GRID_DRAG_BACK = (0.45, 0.34, 0.45, 0.80)  # 自上而下：滚回顶部
_MAX_GRID_PAGES = 4
# 队列只有 4 格；先每种排 1 个，再来一轮补空位。
_FILL_ROUNDS = 4

# ── 磨坊界面（1920x1080 实测比例） ────────────────────────
# 配方卡片列表（2 列），标题在卡片左下角。
_RECIPE_GRID = (0.24, 0.14, 0.63, 0.82)
# 左侧生产队列（4 格），行首图标这一列可以点击领取。
_QUEUE_BOX = (0.08, 0.49, 0.25, 0.95)
_QUEUE_SLOT_X = 0.12
_QUEUE_SLOTS = 4
# 详情面板：可替换原料图标 / 数量加减 / 开始生产。
_DETAIL_TITLE = (0.635, 0.170, 0.800, 0.250)
_INGREDIENT = (0.661, 0.364)
_INGREDIENT_COUNT = (0.645, 0.385, 0.705, 0.420)
_QUANTITY_MAX = (0.866, 0.760)
_QUANTITY_MIN = (0.673, 0.760)
_START_BUTTON = (0.766, 0.839)
# 「选择使用的原料」弹窗：5 个品质槽位按品质从低到高排列。
_PICKER_SLOTS = (0.354, 0.419, 0.483, 0.547, 0.612)
_PICKER_SLOT_Y = 0.417
_PICKER_CONFIRM = (0.729, 0.694)
# 「使用」按钮区域：深色底 + 亮色文字，用按钮检测确认弹窗真的开着。
_PICKER_BUTTON_BOX = (0.640, 0.665, 0.820, 0.725)
_PICKER_CLOSE = (0.831, 0.260)
# 配方卡片图标相对标题框中心的横向偏移（占屏宽）
_CARD_CLICK_ICON = 0.09
# 卡片底色低于这个亮度就是「所有品质都没原料」的灰卡，直接跳过
_CARD_DIM_LEVEL = 215
# 相对模式下：比同帧其它卡片暗这么多才算灰卡
_CARD_DIM_DELTA = 10
# 磨坊界面左上角的建筑标题区域（熔炉/工作台用的是同一套外壳，必须靠标题区分）
_MILL_TITLE = (0.055, 0.145, 0.175, 0.210)


# 磨坊的 7 种产物：配置标签（可翻译）→ assets/lang/home_mill.json 里的匹配键。
PRODUCTS = (
    ("生产·盐", "product_salt"),
    ("生产·金麦面粉", "product_wheat_flour"),
    ("生产·新月薯泥", "product_moon_potato"),
    ("生产·狼椒粉", "product_wolf_pepper"),
    ("生产·红茄酱", "product_tomato_sauce"),
    ("生产·玉米粉", "product_corn_flour"),
    ("生产·派派粉", "product_pie_flour"),
)
PRODUCT_LABELS = {key: label for label, key in PRODUCTS}


def normalize(text) -> str:
    """OCR 文本归一化：全角转半角、去掉空白、忽略大小写。"""
    return "".join(unicodedata.normalize("NFKC", text or "").split()).casefold()


class HomeMillTask(BaseGameTask):
    """磨坊生产：先收菜，再按配置的优先级把配方排进磨坊队列。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "磨坊生产"
        self.description = "在家园中枢的磨坊里按优先级自动生产。"
        self.icon = Icons.Task
        self.default_config = {label: True for label, _ in PRODUCTS}
        self.default_config.update({
            "优先高品质食材": False,
            "先执行家园每日收菜": True,
            "生产数量取最大": True,
            "循环执行": False,
            "循环间隔(秒)": 0,
            "灰卡用相对亮度判定": False,
        })
        produce_note = "要在磨坊里生产的产物；按下面的先后顺序排队，原料不够的自动跳过。"
        self.config_description = {label: produce_note for label, _ in PRODUCTS}
        self.config_description.update({
            "优先高品质食材": "配方原料可替换时，从左往右（低品质→高品质）挑哪一端。",
            "先执行家园每日收菜": "开始生产前先跑一次「家园每日」的收菜，保证原料入账。",
            "生产数量取最大": "点「MAX」按现有原料尽量排满；关闭时每次只排 1 个（同一种产物可能占多格），"
                                 "方便把多种产物都排上去。",
            "循环执行": "排满 4 个队列后不结束，等队列空出位置再排下一轮（每轮从下一个产物开始试，顺序会轮转）；"
                        "没有可排产物且队列已空时自动结束，其余情况一直运行到手动停止。",
            "循环间隔(秒)": "两轮之间等多久；0 表示自动等队列空出位置（推荐），填正数就固定等这么多秒。",
            "灰卡用相对亮度判定": "默认按绝对亮度判灰卡（1080p SDR 实测）。开 HDR 或显卡色彩增强时勾上，"
                                 "改成与同帧其它卡片比亮度：只有明显更暗才算灰卡；同帧其它产物卡片不足 2 张时不判灰卡。",
        })

    # ── 像素判据 ─────────────────────────────────────────
    @staticmethod
    def _level(frame, x, y, radius=4):
        """取一小块像素的中位亮度（与 home_orders 的 is_workshop 一致）。

        用中位数而不是均值：判定点上偶尔会压到文字或高光，均值会被单像素拉偏。
        """
        h, w = frame.shape[:2]
        y0, y1 = int(y * h) - radius, int(y * h) + radius
        x0, x1 = int(x * w) - radius, int(x * w) + radius
        region = frame[max(y0, 0):y1, max(x0, 0):x1]
        return float(np.median(region)) if region.size else 0.0

    def _in_mill(self, frame) -> bool:
        """磨坊界面：左侧深色队列（两处）+ 右下深色「开始生产」+ 中间浅色配方面板。

        探针都放在固定控件上：队列面板与「开始生产」按钮底色恒定，配方面板取
        卡片内部（0.30,0.30）而不是卡片之间的空隙——空隙亮度会随卡片增减浮动
        （实测 194~235），用空隙做判据会把开着的磨坊认成没打开。
        """
        if frame is None:
            return False
        return (
            self._level(frame, 0.150, 0.600) < 80
            and self._level(frame, 0.150, 0.750) < 80
            and self._level(frame, 0.760, 0.838) < 80
            and self._level(frame, 0.300, 0.300) > 200
            and self._mill_title_ok(frame)
        )

    def _mill_title_ok(self, frame) -> bool:
        """左上角建筑标题必须是「磨坊」。

        熔炉 / 工作台等生产建筑用的是同一套界面外壳，只靠像素探针会把它们认成磨坊，
        然后在错误的建筑里找配方。标题 OCR 读不到时退回纯像素判据，别把正常界面判成离开。
        """
        text = "".join(word.name for word in self._words(frame, _MILL_TITLE))
        if not normalize(text):
            return True
        return self._match("building", text)

    def _mill_visible(self, time_out=1.5) -> bool:
        """磨坊界面判据：开始生产后的动画会让像素判据短暂失效，给它一点时间。"""
        if self._in_mill(self.next_frame()):
            return True
        if time_out <= 0:
            return False
        return any(self._in_mill(frame) for frame in self.loop(time_out, raise_if_time_out=False))

    def _in_picker(self, frame) -> bool:
        """「选择使用的原料」弹窗：外面压暗 + 浅色面板 + 右下深色「使用」按钮。

        只看压暗与亮度会误判成其它界面，误判时点击会打到配方卡片上，所以必须
        同时命中按钮；没有可替换原料的配方（例如盐）不会开这个弹窗。
        """
        if frame is None:
            return False
        if not (
            self._level(frame, 0.300, 0.200) < 120
            and self._level(frame, 0.050, 0.500) < 120
            and self._level(frame, 0.500, 0.420) > 200
        ):
            return False
        return self._picker_button(frame) is not None

    def _picker_button(self, frame=None):
        return self.find_button(
            self.box_of_screen(*_PICKER_BUTTON_BOX),
            frame=frame,
            name="mill_material_use",
        )

    # ── 语言匹配 ─────────────────────────────────────────
    def _match(self, key: str, text: str) -> bool:
        """按 ``assets/lang/home_mill.json`` 里所有已收录语言匹配一段文字。"""
        clean = normalize(text)
        for matcher in self.lang.home_mill.matchers_for_all_locales(key):
            if isinstance(matcher, str):
                if normalize(matcher) == clean:
                    return True
            elif matcher.search(clean):
                return True
        return False

    def _match_exact(self, key: str, text: str) -> bool:
        """卡片标题用整串匹配，避免「盐」命中「石盐」这类名单里的其它物品。"""
        clean = normalize(text)
        for matcher in self.lang.home_mill.matchers_for_all_locales(key):
            if isinstance(matcher, str):
                if normalize(matcher) == clean:
                    return True
            elif matcher.fullmatch(clean):
                return True
        return False

    def _tap(self, x, y=None, **kwargs) -> bool:
        """点击包装。截图窗口偶尔会短暂失效（get_abs_cords 返回 None → TypeError），
        这种情况下重试一次，别让整个任务因为一次点击崩掉。"""
        for _ in range(2):
            try:
                if y is None:
                    self.click(x, **kwargs)
                else:
                    self.click(x, y, **kwargs)
                return True
            except TypeError as exc:
                self.log_warning(f"click skipped: {exc}")
                self.sleep(0.4)
        return False

    def _tap_relative(self, x, y, **kwargs) -> bool:
        return self._tap(self.box_of_screen(x, y, x + 0.001, y + 0.001), **kwargs)

    def _drag(self, from_x, from_y, to_x, to_y, duration=0.25) -> bool:
        """滑动包装：截图窗口短暂失效时同样会抛 TypeError。"""
        try:
            self.swipe_relative(from_x, from_y, to_x, to_y, duration=duration)
            return True
        except TypeError as exc:
            self.log_warning(f"drag skipped: {exc}")
            return False

    def _words(self, frame, box, threshold=0.35):
        x, y, to_x, to_y = box
        return self.ocr(x, y, to_x, to_y, frame=frame, threshold=threshold)

    # ── 入口 ─────────────────────────────────────────────
    def run(self):
        self.total_started = 0
        self._product_offset = 0
        self.info_set(self.tr("已排产"), 0)
        self._recover_known_page()
        if self.config.get("先执行家园每日收菜", True):
            self._claim_home_daily()
        rounds = 0
        misses = 0
        while True:
            self._open_mill()
            self._collect()
            started = self._produce()
            self._collect()
            rounds += 1
            frame = self.next_frame()
            if started <= 0 and getattr(self, "_recipe_ocr_miss", False):
                # 配方卡片没被读到 ≠ 没原料：有界重试，别直接收工
                misses += 1
                if misses >= 3:
                    self.log_warning("Mill recipes could not be recognized after 3 tries")
                    break
                self.log_info(f"Recipe not recognized, retrying ({misses}/3)")
                self.sleep(2.0)
                continue
            misses = 0
            if (started <= 0 and not getattr(self, "_produce_stopped_full", False)
                    and self._in_mill(frame) and not self._queue_busy(frame)):
                # 可能刚好有一格做完还没领：再收一次，确认队列真空了才结束
                self._collect()
                if self._queue_empty(self.next_frame()):
                    self.log_info("Mill production finished: no producible material left")
                    break
            if not self.config.get("循环执行", False):
                break
            self.log_info(f"Mill round {rounds} queued {started}, waiting for the next slot")
            if started <= 0:
                self.sleep(10)  # 全都没材料，别空转
            self._wait_next_round()
        self._close_mill()

    def _recover_known_page(self):
        """上一次运行可能停在磨坊或材料弹窗里，先退回到页面拓扑认得的界面。

        弹窗按一层处理（Esc 关弹窗），磨坊再按一层处理，最多退三次；退不出来就
        交给后面的导航自己报错，不做无限重试。
        """
        unknown = 0
        for _ in range(4):
            frame = self.next_frame()
            if frame is None:
                self.sleep(0.3)
                continue
            if self._in_picker(frame):
                # 上次中断可能把「选择使用的原料」留在界面上，先关掉再继续判断
                self._close_picker()
                continue
            if self._in_mill(frame):
                return  # 已经在磨坊里，不要按 Esc
            if self._on_known_page(frame):
                return
            unknown += 1
            if unknown < 2:
                self.sleep(0.5)  # 单帧脏画面不算，连续两帧才动手
                continue
            self.log_info("Not on a known page, pressing esc")
            try:
                self.send_key("esc")
            except TypeError as exc:
                self.log_warning(f"key skipped: {exc}")
            unknown = 0
            self.sleep(0.8)

    def _on_known_page(self, frame) -> bool:
        from src.data.page import Page

        for page in Page.iter_pages():
            if page.check_feature is None:
                continue
            if self.ui_page_appear(page):
                return True
        return False

    def _wait_next_round(self):
        """等下一轮：默认等队列空出位置，配了秒数就固定等待。

        队列里的成品不会自动进背包，格子在领取前一直算「占用」，所以等待期间
        一发现「制作完成 / 进度已满」就先替玩家领掉，再继续等空位。
        """
        interval = 0.0
        try:
            interval = float(self.config.get("循环间隔(秒)", 0) or 0)
        except (TypeError, ValueError):
            interval = 0.0
        if interval > 0:
            self.sleep(interval)
            self._collect()  # 固定间隔模式下也顺手把成品领了
            return
        for frame in self.loop(6 * 3600, raise_if_time_out=False):
            if not self._in_mill(frame):
                return  # 界面被切走了，下一轮重新打开
            if any(done for _, done in self._queue_rows(frame)):
                self.log_info("Mill slot finished, collecting before the next round")
                self._collect()
                frame = self.next_frame()
                if not self._in_mill(frame):
                    return
            if self._free_slots(frame) > 0:
                return
            self.sleep(3)

    def _close_mill(self):
        """关掉弹窗和磨坊回建筑管理，再回到家园中枢，保证任务结束后停在已知页面。"""
        if self._picker_visible(0):
            self._close_picker()
        if self._in_mill(self.next_frame()):
            self.send_key("esc")
            self.sleep(0.6)
        self._recover_known_page()
        self.ui_ensure(page_home)

    def _claim_home_daily(self):
        """直接复用已注册的「家园每日」任务：同一个 executor 实例、同一份配置。"""
        # 上次可能停在磨坊里：先退出来，否则 claim() 里的 ui_ensure(page_home) 必然失败
        try:
            if self._mill_visible(0.2) or self._picker_visible(0):
                self._close_mill()
        except TaskDisabledException:
            raise  # 用户在退出过程中停止任务，别当成「退不出去」继续跑
        except Exception as exc:
            self.log_warning(f"Could not leave the mill before claiming: {exc}")

        try:
            task = self.get_task_by_class(HomeDailyTask)
        except Exception as exc:
            task = None
            self.log_warning(f"Home daily lookup failed: {exc}")
        if task is None:
            self.log_info("Home daily task is not registered, skip claiming")
            return
        try:
            self.log_info("Running home daily claim first")
            task.claim()
        except TaskDisabledException:
            raise  # 用户在收菜期间停止任务，不能吞掉
        except Exception as exc:
            self.log_warning(f"Home daily claim failed, continue with the mill: {exc}")

    # ── 定位磨坊 ─────────────────────────────────────────
    def _open_mill(self):
        if self._mill_visible(0.3):
            return
        self._recover_known_page()
        if self._mill_visible(0.3):
            return  # 恢复时发现本来就在磨坊里，别再导航
        self.ui_ensure(page_home_building)
        # 建筑管理不会记忆滚动位置：上次停在下方时，只往下翻会漏掉上面的磨坊，
        # 所以先滚回顶部，再从头向下找。
        self._reset_building_grid()
        # 初始页 + 最多 _MAX_GRID_PAGES 次翻页；每翻一页都要重新检查，避免漏掉最后一页
        for attempt in range(_MAX_GRID_PAGES + 1):
            if self._click_mill_tile():
                return
            if attempt == _MAX_GRID_PAGES or not self._scroll_building_grid():
                break
        raise RuntimeError(self.tr("未在建筑管理中找到磨坊，请确认磨坊建在「生产建筑」里"))

    def _click_mill_tile(self) -> bool:
        frame = self.next_frame()
        tile = self.find_one(
            _MILL_TEMPLATE,
            frame=frame,
            box=self.box_of_screen(*_BUILDING_GRID),
            threshold=_MILL_MATCH_THRESHOLD,
        )
        if tile is None:
            # 「空闲中」的建筑会显示名字，图标模板匹配不到时再试 OCR。
            tile = next(
                (word for word in self._words(frame, _BUILDING_GRID) if self._match("building", word.name)),
                None,
            )
        if tile is None:
            return False
        self._tap(tile)
        return self._wait_mill()

    def _wait_mill(self, time_out=5.0) -> bool:
        return any(self._in_mill(frame) for frame in self.loop(time_out, raise_if_time_out=False))

    def _reset_building_grid(self):
        """把建筑网格滚回顶部（最多翻 _MAX_GRID_PAGES 页）。"""
        for _ in range(_MAX_GRID_PAGES):
            before = self._grid_hash(self.next_frame())
            if not self._drag(*_BUILDING_GRID_DRAG_BACK):
                return
            self.sleep(0.35)
            after = self._grid_hash(self.next_frame())
            if before is None or after is None or hamming_distance(before, after) <= 2:
                return

    def _scroll_building_grid(self) -> bool:
        """在网格空白处自下而上拖动翻页，返回画面是否真的滚动过。"""
        before = self._grid_hash(self.next_frame())
        if not self._drag(*_BUILDING_GRID_DRAG):
            return False
        self.sleep(0.45)
        after = self._grid_hash(self.next_frame())
        return before is not None and after is not None and hamming_distance(before, after) > 2

    def _grid_hash(self, frame):
        if frame is None:
            return None
        box = self.box_of_screen(*_BUILDING_GRID)
        return perceptual_hash(box.crop_frame(frame))

    # ── 队列 ─────────────────────────────────────────────
    def _queue_rows(self, frame):
        """返回 [(中心 y 比例, 是否已做好)]；分母读不到的行不计入。

        一格队列会同时 OCR 出进度分数和「制作完成」，按 y 分桶合并成一行。
        """
        if frame is None:
            frame = self.next_frame()
            if frame is None:
                return []
        buckets = {}
        for word in self._words(frame, _QUEUE_BOX):
            text = normalize(word.name)
            ready = self._match("crafted", word.name)
            if not ready:
                match = re.fullmatch(r"(\d+)/(\d+)", text)
                if match is None:
                    continue
                ready = int(match[1]) >= int(match[2])
            y = word.center()[1] / frame.shape[0]
            entry = buckets.setdefault(round(y / 0.03), [y, False])
            entry[0] = min(entry[0], y)
            entry[1] = entry[1] or ready
        return [(y, ready) for y, ready in sorted(buckets.values(), key=lambda item: item[0])]

    def _collect(self):
        """把「制作完成 / 已完成数量」的队列格逐个领取。"""
        for _ in self.loop(12, yield_frame=False, raise_if_time_out=False):
            frame = self.next_frame()
            if not self._in_mill(frame):
                return
            ready = [y for y, done in self._queue_rows(frame) if done]
            if not ready:
                return
            for y in ready:
                if not self._tap_relative(_QUEUE_SLOT_X, y):
                    continue  # 点击没送达，这一格留到下一轮再试，别记成功
                self.sleep(0.35)
                still = [yy for yy, done in self._queue_rows(self.next_frame()) if done]
                if any(abs(yy - y) < 0.02 for yy in still):
                    self.log_warning(f"Collect did not take effect at y={y:.3f}")
                    continue
                self.log_info(f"Collected mill queue slot at y={y:.3f}")
            self.sleep(0.3)

    def _queue_busy(self, frame) -> bool:
        """队列里是否还有没做完的格子。空闲格不会出现在 _queue_rows 里。"""
        return any(not done for _, done in self._queue_rows(frame))

    def _queue_empty(self, frame) -> bool:
        """四格都确认「空闲中」才算空队列。

        只靠「没识别到占用行」不够：OCR 漏读一格生产中的格子时，那格不会出现在
        _queue_rows 里，会被误判成空队列。
        """
        if frame is None:
            return False
        idle = sum(1 for word in self._words(frame, _QUEUE_BOX) if self._match("idle", word.name))
        return idle >= _QUEUE_SLOTS

    def _free_slots(self, frame) -> int:
        """空闲队列格数量：磨坊一屏 _QUEUE_SLOTS 格，空着的格子会显示「空闲中」。

        「空闲中」OCR 失败时按「已占用的行数」兜底，避免把空队列误判成满队列。
        """
        idle = sum(1 for word in self._words(frame, _QUEUE_BOX) if self._match("idle", word.name))
        occupied = len(self._queue_rows(frame))
        if idle == 0 and occupied == 0:
            # 一个读数都没有说明这帧 OCR 不可信：再取一帧复查，仍读不到就按「没空位」处理，
            # 宁可等一轮，也不要把满队列当成空队列去点开始生产。
            frame = self.next_frame()
            idle = sum(1 for word in self._words(frame, _QUEUE_BOX) if self._match("idle", word.name))
            occupied = len(self._queue_rows(frame))
            if idle == 0 and occupied == 0:
                return 0
        return max(idle, _QUEUE_SLOTS - occupied)

    # ── 排产 ─────────────────────────────────────────────
    def _enabled_products(self):
        """按声明顺序返回勾选的产物匹配键；配置文件缺键时按默认（全开）处理。"""
        return [key for label, key in PRODUCTS if self.config.get(label, True)]

    def _produce(self):
        """把 4 个队列位排满：先每种产物各 1 个，还有空位就再来一轮。

        循环模式下通常每轮只空出 1 格。如果每次都从第一个产物开始，靠后的产物永远
        轮不到，所以跨轮记住起点，下一轮从下一个产物接着试。
        """
        started = 0
        self._produce_stopped_full = False
        self._recipe_ocr_miss = False
        keys = self._enabled_products()
        if not keys:
            return started
        offset = getattr(self, "_product_offset", 0) % len(keys)
        for _ in range(_FILL_ROUNDS):
            progress = False
            for step in range(len(keys)):
                key = keys[(offset + step) % len(keys)]
                frame = self.next_frame()
                if self._in_picker(frame):
                    self._close_picker()
                    frame = self.next_frame()
                if not self._mill_visible(1.5):
                    self.log_warning("Left the mill screen during production, reopening")
                    self._open_mill()
                    if not self._mill_visible(1.0):
                        return started
                    frame = self.next_frame()  # 重开后的新画面，别用旧帧判断空位
                if self._free_slots(frame) <= 0:
                    self.log_info("Mill queue is full")
                    self._produce_stopped_full = True
                    # 满队列也要推进起点，否则下一轮还会挑同一个产物，
                    # 靠后的产物永远等不到空位。
                    self._product_offset = (offset + 1) % len(keys)
                    return started
                label = PRODUCT_LABELS.get(key, key)
                if self._produce_one(key):
                    started += 1
                    progress = True
                    self.total_started += 1
                    self.info_set(self.tr("已排产"), self.total_started)
                else:
                    self.log_info(f"Skipped product: {label}")
            if not progress:
                break
        self._product_offset = (offset + 1) % len(keys)
        self.log_info(f"Mill production started: {started}")
        return started

    def _produce_one(self, key) -> bool:
        """选配方 → 确认详情 → 挑原料 → 数量 → 开始生产。

        配方不可制作时游戏会把详情标题压灰，OCR 读不出内容；这种「选不中/读不到」
        当作原料不足跳过，不重试、也不许后面硬点「开始生产」。
        """
        label = PRODUCT_LABELS.get(key, key)
        card = self._find_recipe(key)
        if card is None:
            return False
        # 详情页标题带品质前缀（普通/优质/完美…），用它确认真的选中了目标配方，
        # 避免后面的 MAX / 开始生产落在别的配方上。
        if not self._select_recipe(card, key):
            self.log_info(f"Recipe not selectable (no material?): {label}")
            return False
        self._pick_material(key)
        if not self._wait_detail(key, 2.5):
            self.log_info(f"Recipe left the detail panel, skipped: {label}")
            self._close_picker()
            return False
        if not self._detail_has_materials():
            self.log_info(f"Not enough material for {label}, skipped")
            return False
        if self.config.get("生产数量取最大", True):
            self._tap_relative(*_QUANTITY_MAX)
            self.sleep(0.3)
        before = len(self._queue_rows(self.next_frame()))
        self._tap_relative(*_START_BUTTON)
        for frame in self.loop(4.0, raise_if_time_out=False):
            if not self._in_mill(frame):
                continue
            if len(self._queue_rows(frame)) > before:
                self.log_info(f"Queued {label}")
                return True
        self.log_warning(f"Production did not start for {label}")
        return False

    def _select_recipe(self, card, key) -> bool:
        """点开配方卡片并确认详情切到了它。

        卡片标题的 OCR 框贴着左下角，点框中心偶尔会落在卡片之间的空档或分隔线上
        （派派粉这种靠下的卡尤其明显），所以按「图标一侧 → 标题 → 更右」试几个点。
        """
        x, y = card.center()
        for dx in (_CARD_CLICK_ICON, 0.0, 0.05, 0.12):
            self._tap(int(x + dx * self.width), int(y))
            self.sleep(0.35)
            if self._wait_detail(key, 1.2):
                return True
        return False

    def _detail_name(self, frame) -> str:
        words = self._words(frame, _DETAIL_TITLE)
        return "".join(word.name for word in sorted(words, key=lambda box: box.x))

    def _detail_has_materials(self) -> bool:
        """详情里的原料计数读成「拥有/需求」；读不到就当作够用，不拦着生产。"""
        text = normalize("".join(word.name for word in self._words(self.next_frame(), _INGREDIENT_COUNT))).replace(",", "")
        match = re.search(r"(\d+)/(\d+)", text)
        if match is None:
            return True
        owned, required = int(match[1]), int(match[2])
        return required <= 0 or owned >= required

    def _match_suffix(self, key: str, text: str) -> bool:
        """详情标题 = 品质前缀 + 产物名，所以要求匹配落在结尾。

        不能用 _match 的 search：西语「Salsa de tomate」里含有「sal」，
        会把红茄酱误判成盐，进而用错原料开工。
        """
        clean = normalize(text)
        if not clean:
            return False
        for matcher in self.lang.home_mill.matchers_for_all_locales(key):
            if isinstance(matcher, str):
                if clean.endswith(normalize(matcher)):
                    return True
            else:
                found = matcher.search(clean)
                if found is not None and found.end() == len(clean):
                    return True
        return False

    def _detail_matches(self, frame, key) -> bool:
        if frame is None:
            return False
        return self._match_suffix(key, self._detail_name(frame))

    def _wait_detail(self, key, time_out) -> bool:
        return any(self._detail_matches(frame, key) for frame in self.loop(time_out, raise_if_time_out=False))

    def _card_level(self, frame, word):
        """卡片标题上方那块底色的平均亮度；取不到返回 None。"""
        h, w = frame.shape[:2]
        cx, cy = word.center()
        x1, x2 = max(int(cx - 0.02 * w), 0), max(int(cx + 0.02 * w), 0)
        y1, y2 = max(int(cy - 0.035 * h), 0), max(int(cy - 0.012 * h), 0)
        roi = frame[y1:y2, x1:x2]
        return float(roi.mean()) if roi.size else None

    def _product_levels(self, frame, words, exclude=None) -> list[float]:
        """同一帧里产物卡片的底色亮度，用于相对判定（排除被比较的那张卡）。"""
        levels = []
        for word in words:
            if word is exclude:
                continue
            if not any(self._match_exact(key, word.name) for _, key in PRODUCTS):
                continue
            level = self._card_level(frame, word)
            if level is not None:
                levels.append(level)
        return levels

    def _card_dimmed(self, frame, word, key=None, words=None) -> bool:
        """灰色卡片 = 该产物所有品质都没有原料。取标题上方那块卡片底色判断。

        默认绝对亮度（1080p SDR 实测）。``灰卡用相对亮度判定`` 打开时改成「比同帧其它
        卡片暗 _CARD_DIM_DELTA 以上」，避免 HDR / 色彩增强下整体亮度漂移导致误判。
        """
        level = self._card_level(frame, word)
        if level is None:
            return False
        if self.config.get("灰卡用相对亮度判定", False):
            peers = self._product_levels(
                frame,
                words if words is not None else self._words(frame, _RECIPE_GRID),
                exclude=word,
            )
            if len(peers) < 2:
                return False  # 同帧其它卡片不足 2 张：宁可不跳过，也不按失准的参照判死
            reference = float(np.median(peers))
            dimmed = level < reference - _CARD_DIM_DELTA
        else:
            dimmed = level < _CARD_DIM_LEVEL
        if dimmed:
            self.log_info(f"Card looks grey (level {level:.0f}), skipped: {PRODUCT_LABELS.get(key, '')}")
        return dimmed

    def _find_recipe(self, key):
        """按名称找配方卡片：磨坊一屏就能看到全部配方，不翻页以免打乱网格。"""
        frame = self.next_frame()
        if not self._in_mill(frame):
            return None
        words = self._words(frame, _RECIPE_GRID)
        for word in words:
            if self._match_exact(key, word.name):
                if self._card_dimmed(frame, word, key, words):
                    return None
                return word
        # 卡片本身没被 OCR 读到：这不算「没原料」，上层会重试而不是直接收工
        self._recipe_ocr_miss = True
        self.log_warning(f"Recipe not on screen: {PRODUCT_LABELS.get(key, key)}")
        return None

    # ── 原料品质 ─────────────────────────────────────────
    def _pick_material(self, key):
        """配方原料可替换时打开「选择使用的原料」，按配置挑低品质或高品质一端。

        槽位从左到右按品质由低到高排列；选中后点「使用」，弹窗关掉即视为生效，
        没关掉（该品质没有库存）就换下一格。界面语言不影响这套判定。
        """
        if not self._picker_stable_mill():
            return
        # 数量大于单格库存时「使用」按钮是禁用的，先归一到 1，确认原料后再取最大。
        self._tap_relative(*_QUANTITY_MIN)
        self.sleep(0.25)
        self._tap_relative(*_INGREDIENT)
        if not self._picker_visible(1.2) and not self._picker_visible(0.8):
            self.log_info("Recipe has no substitutable material")
            # 有的原料点下去会弹物品详情挡住磨坊。只有「详情标题读不到」才按 Esc，
            # 否则可能把整个磨坊界面关掉（之前就踩过）。
            if not self._wait_detail(key, 1.0):
                self.send_key("esc")
                self.sleep(0.6)
            return
        self.log_info("Material picker opened")
        order = list(reversed(_PICKER_SLOTS)) if self.config.get("优先高品质食材", False) else list(_PICKER_SLOTS)
        for x in order:
            # 每次都用最新的一张帧判断，避免弹窗刚关掉还把点击送给配方列表。
            if not self._picker_visible(0):
                return
            if not self._tap_relative(x, _PICKER_SLOT_Y):
                # tap did not land: retry once, then give up on this recipe so the
                # confirm button cannot lock in the previously selected material
                self.sleep(0.3)
                if not self._tap_relative(x, _PICKER_SLOT_Y):
                    self.log_warning(f"Material slot click failed at x={x:.3f}, aborting this recipe")
                    self._close_picker()
                    return
            self.sleep(0.7)  # 等槽位高亮与「使用」按钮刷新
            confirm = self._picker_button(self.next_frame())
            if confirm is not None:
                self._tap(confirm)
            else:
                self._tap_relative(*_PICKER_CONFIRM)
            if not self._picker_visible(1.0):
                self.log_info(f"Material quality picked at x={x:.3f}")
                self.sleep(0.2)
                return
        self.log_warning("Material picker rejected every quality, closing it")
        self._close_picker()

    def _picker_stable_mill(self) -> bool:
        """等详情面板滑入完成（选中配方后马上点原料会点空）。"""
        if self._in_mill(self.next_frame()):
            return True
        return any(self._in_mill(frame) for frame in self.loop(1.5, raise_if_time_out=False))

    def _picker_visible(self, time_out) -> bool:
        """弹窗是否仍在。time_out 为 0 时只看当前帧。"""
        if self._in_picker(self.next_frame()):
            return True
        if time_out <= 0:
            return False
        return any(self._in_picker(frame) for frame in self.loop(time_out, raise_if_time_out=False))

    def _close_picker(self):
        for _ in self.loop(3.0, yield_frame=False, raise_if_time_out=False):
            if not self._in_picker(self.next_frame()):
                return
            self._tap_relative(*_PICKER_CLOSE)
            self.sleep(0.4)
            if self._in_picker(self.next_frame()):
                try:
                    self.send_key("esc")
                except TypeError as exc:
                    self.log_warning(f"key skipped: {exc}")
                self.sleep(0.4)
