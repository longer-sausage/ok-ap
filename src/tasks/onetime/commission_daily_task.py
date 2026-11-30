from __future__ import annotations

import re

from ok import CannotFindException

from src.core.account_override_mixin import AccountOverrideMixin
from src.core.base_game_task import BaseGameTask
from src.core.detector.ocr_detector import OcrDetector
from src.data.feature_list import FeatureList
from src.data.page import (
    Page,
    page_commission_daily_boss,
    page_commission_daily_equipment,
    page_commission_daily_material,
    page_main,
)
from src.icons import Icons
from src.image.button_detector import ButtonThresholds

# 中文名用于持久化配置，语义键对应 assets/lang/commission.json 的游戏内名称。
COMMISSION_NAME_KEYS = {
    "daily_material": {
        "银光闪闪": "silver_glimmer",
        "结晶萃取": "crystal_extraction",
        "千锤百炼": "hundredfold_tempering",
    },
    "daily_boss": {
        "无惧之战砧": "fearless_anvil",
        "凋零的挽歌": "withering_elegy",
        "温和的雷鸣": "gentle_thunder",
        "深巢梦魇": "deep_nest_nightmare",
        "林间幻梦": "forest_dream",
        "吞噬之渊": "devouring_abyss",
        "焚灼之域": "scorching_domain",
    },
    "daily_equipment": {
        "苍雷之卫": "azure_thunder_guard",
        "烈炎之佑": "blazing_flame_guard",
        "常青之庇": "evergreen_shelter",
        "湍流之守": "torrent_guard",
        "丘薮之陲": "hill_frontier",
        "长风之护": "gale_guard",
        "厚岩之盾": "stone_shield",
        "严寒之屏": "frost_barrier",
        "日月之捍": "sun_moon_guard",
        "急炽之御": "searing_guard",
    },
}
ALL_COMISSIONS = {group: list(stages) for group, stages in COMMISSION_NAME_KEYS.items()}

COMMISSION_PAGES = {
    'daily_material': page_commission_daily_material,
    'daily_boss': page_commission_daily_boss,
    'daily_equipment': page_commission_daily_equipment,
}

COMMISSION_COSTS = {
    'daily_material': 30,
    'daily_boss': 30,
    'daily_equipment': 40,
}

# 卡片名称随卡面高低错落，详情标题的高度也随界面布局变化。
COMMISSION_LABEL_BOX = (0.082, 0.52, 0.645, 0.743)
COMMISSION_TITLE_BOX = (0.681, 0.219, 0.981, 0.320)
# 两种布局中「单人挑战」都位于「多人匹配」右侧。
COMMISSION_SOLO_BOXES = ((0.863, 0.716, 0.953, 0.746), (0.837, 0.800, 0.956, 0.838))
COMMISSION_SOLO_BUTTON = ButtonThresholds.for_dark_button(
    require_backdrop=True, min_backdrop_ratio=0.78, center_x_range=(0.1, 0.9), box_name="commission_solo",
)

# 取按钮内侧避开圆角，中央检测区域为不同语言的文字留出宽度。
COMMISSION_START_BOX = (0.728, 0.851, 0.914, 0.897)
COMMISSION_START_BUTTON = ButtonThresholds.for_button(
    text_hsv=((8, 65, 35), (36, 255, 155)),
    backdrop_hsv=((18, 60, 195), (35, 255, 255)),
    name="commission_start",
    center_x_range=(0.15, 0.85),
    min_backdrop_ratio=0.80,
)
# 结算页两个深灰按钮并排，「返回」在「再次挑战」左侧。
COMMISSION_RETURN_BOX = (0.608, 0.853, 0.727, 0.894)
COMMISSION_RETURN_BUTTON = ButtonThresholds.for_dark_button(
    require_backdrop=True,
    min_backdrop_ratio=0.80,
    center_x_range=(0.15, 0.85),
    box_name="commission_return",
)

# ── 战斗结束后的宝箱结算弹窗 ──
# 移植自蔚蓝助手 CommissionTask 的奖励页流程：先确认「打开宝箱」标题，
# 再 OCR 点击「领取结算」，避免 ok-ap 只找旧版结算页「返回」按钮而静默空转。
# 坐标取自 3840×2160 实机截图归一化，搜索框略放大以适配不同分辨率。
COMMISSION_CHEST_TITLE_BOX = (0.19, 0.25, 0.29, 0.31)
COMMISSION_CHEST_BUTTONS_BOX = (0.50, 0.65, 0.80, 0.73)
COMMISSION_CHEST_TITLE_NAMES = ('打开宝箱',)
COMMISSION_CHEST_CLAIM_NAMES = ('领取结算', '领取并结算')
COMMISSION_CHEST_SKIP_NAMES = ('不领取结算',)
# 倍数下拉：顶部门票显示「消耗 N 倍领取」，点开后列出「消耗 1/2/3 倍领取」。
# 坐标取自 3840x2160 全屏帧归一化：按钮在 x≈0.605-0.670 / y≈0.366-0.392，
# 下拉列表在其正下方 x≈0.56-0.63 / y≈0.41-0.52。框留余量以适配不同分辨率。
COMMISSION_CHEST_MULTIPLIER_BOX = (0.59, 0.35, 0.70, 0.40)
COMMISSION_CHEST_DROPDOWN_BOX = (0.60, 0.40, 0.72, 0.52)
COMMISSION_MULTIPLIER_PATTERN = re.compile(r'消耗\s*([1-3])\s*倍领取')
# 「原初之流不足」提示弹窗：点了领取但体力不够时会弹出，需点「取消」退出。
COMMISSION_LOW_STAMINA_TITLE_BOX = (0.44, 0.09, 0.57, 0.15)
# 用正则兼容「原初之流不足！/！/无标点」；字符串是精确匹配会因感叹号漏掉。
COMMISSION_LOW_STAMINA_TITLE_NAMES = (re.compile(r'原初之流不足'),)
COMMISSION_LOW_STAMINA_BUTTONS_BOX = (0.55, 0.80, 0.85, 0.92)
COMMISSION_LOW_STAMINA_CANCEL_NAMES = ('取消',)
COMMISSION_MAX_MULTIPLIER = 3


class CommissionDailyTask(BaseGameTask):
    """委托每日任务：消耗体力反复刷选定的每日委托。

    独立运行；也可由 ``DailyFeature`` 包装后接入一键日常（日常不继承本类）。
    """

    # ── 子任务参数（供 DailyFeature 接入日常时复用） ──
    # 账号覆盖存储挂的任务名；参数配置文件即 configs/<sub_task_config_name>.json，
    # 由框架加载进本实例的 self.config。
    sub_task_config_name = "CommissionDailyTask"
    # 参数声明：{配置键: 默认值}。声明后：
    #   1. 本任务面板可编辑（_init_commission_daily_config 注册）
    #   2. 被日常执行时经 _sub_task_cfg 读取（多账号覆盖 → 自身配置 → 默认值）
    #   3. 「账号配置」页可按账号覆盖（account_config_tab 收集声明了参数的子任务）
    sub_task_default_config: dict = {
        "选择委托": "银光闪闪",
    }
    # 与 sub_task_default_config 同键的说明文案
    sub_task_config_description: dict = {}
    # 与 sub_task_default_config 同键的控件类型
    sub_task_config_type: dict = {
        "选择委托": {
            "type": "drop_down",
            "options": [stage for stages in ALL_COMISSIONS.values() for stage in stages],
            "option_groups": {
                "每日委托-基础材料": ALL_COMISSIONS["daily_material"],
                "每日委托-首领挑战": ALL_COMISSIONS["daily_boss"],
                "每日委托-武备获取": ALL_COMISSIONS["daily_equipment"],
            },
        },
    }
    # 运行时由 DailyFeature 注入：宿主的账号覆盖查询 fn(config_name) -> dict。
    # 独立运行时为 None，参数直接读自身配置。
    _account_override_provider = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "委托每日"
        self.icon = Icons.Task
        self.description = "完成委托家园每日任务，需要在游戏设置中打开“自动托管领取原初之流宝箱”并且至少通关过副本一遍解锁自动战斗。"
        # 注册子任务参数声明（含控件类型）
        self._init_commission_daily_config()

        self.commission_types = {name: group for group, stages in COMMISSION_NAME_KEYS.items() for name in stages}

    def _init_commission_daily_config(self):
        """把参数声明注册进本任务的 default_config / config_description / config_type。"""
        self.default_config.update(self.sub_task_default_config)
        self.config_description.update(self.sub_task_config_description)
        if not hasattr(self, "config_type") or self.config_type is None:
            self.config_type = {}
        self.config_type.update(self.sub_task_config_type)

    def _sub_task_cfg(self, key, default=None):
        """子任务参数取值。业务代码读参数一律走本方法，不要直接 self.config。

        解析顺序：
        1. 多账号覆盖：由 DailyFeature 注入的宿主查询（内部已判断
           任务运行中、多账户独立配置开启、已设置当前账号），命中时
           以自身配置值为基准做类型校正；
        2. 自身配置（框架已加载 configs/<任务名>.json），缺键回落默认值。
        """
        declared_default = self.sub_task_default_config.get(key, default)
        provider = self._account_override_provider
        if provider is not None:
            try:
                overrides = provider(self.sub_task_config_name) or {}
            except Exception:
                overrides = {}
            if key in overrides:
                base = self.config.get(key, declared_default)
                return AccountOverrideMixin._coerce_override_value(base, overrides.get(key))
        return self.config.get(key, declared_default)

    @property
    def commission_name(self):
        return self._sub_task_cfg("选择委托")

    @property
    def commission_type(self):
        return self.commission_types[self.commission_name]

    @property
    def scroll_box(self):
        return self.box_of_screen(*COMMISSION_LABEL_BOX)

    def _single_challenge_button(self, frame):
        for bounds in COMMISSION_SOLO_BOXES:
            if button := self.find_button(self.box_of_screen(*bounds), frame=frame, thresholds=COMMISSION_SOLO_BUTTON):
                return button
        return None

    def ui_page_appear(self, page):
        if super().ui_page_appear(page):
            return True
        # 部分布局的页签图标偏离模板位置，可用挑战按钮和该分类下的关卡标题确认页面。
        page = Page.get(page)
        group = next((group for group, target in COMMISSION_PAGES.items() if target == page), None)
        if group is None:
            return False
        frame = self.frame
        if frame is None or not self._single_challenge_button(frame):
            return False
        box = self.box_of_screen(*COMMISSION_TITLE_BOX)
        keys = COMMISSION_NAME_KEYS[group].values()
        names = [name for key in keys for name in self.lang.commission.matchers_for_all_locales(key)]
        return bool(names and self.ocr(match=names, box=box, frame=frame))

    def _get_power(self):
        # 体力文本位于右上角深灰条内。框需覆盖整条数值区域（含半透明遮罩状态），
        # 过窄会把「49/300」裁成「49/3」导致解析失败；相邻噪声字符不影响解析。
        for _ in self.loop(3, raise_if_time_out=CannotFindException('Failed to get power.')):
            boxes = self.ocr(box=self.box_of_screen(0.82, 0.0, 1.0, 0.08))
            for box in boxes:
                result = box.name
                if not result or result.count('/') != 1:
                    continue
                try:
                    return int(result.split('/')[0])
                except ValueError:
                    continue

    def _read_multiplier(self, frame=None):
        """读宝箱弹窗当前选中的领取倍数（1/2/3），读不到返回 None。"""
        boxes = self.ocr(box=self.box_of_screen(*COMMISSION_CHEST_MULTIPLIER_BOX), frame=frame)
        for box in boxes:
            if box.name and (match := COMMISSION_MULTIPLIER_PATTERN.search(box.name)):
                return int(match.group(1))
        return None

    def _select_multiplier(self, target, frame=None):
        """把领取倍数切到 target。对齐蔚蓝助手 SelectMultiplierAsync：
        点开下拉 → 选中目标倍数 → 重新读取确认，任一环节失败返回 False 不领取。"""
        button = self.ocr(box=self.box_of_screen(*COMMISSION_CHEST_MULTIPLIER_BOX), frame=frame)
        if not button:
            return False
        self.click(button[0])
        self.sleep(self.once_sleep_time)
        wanted = re.compile(rf'消耗\s*{target}\s*倍领取')
        for _ in self.loop(10, raise_if_time_out=False):
            options = self.ocr(match=wanted, box=self.box_of_screen(*COMMISSION_CHEST_DROPDOWN_BOX))
            if options:
                self.click(options[0])
                self.sleep(self.once_sleep_time)
                return self._read_multiplier() == target
            self.sleep(0.1)
        return False

    def _handle_low_stamina_popup(self, frame=None):
        """点了领取后若弹出「原初之流不足」，点「取消」关掉，返回 True。"""
        if not self.ocr(match=COMMISSION_LOW_STAMINA_TITLE_NAMES,
                        box=self.box_of_screen(*COMMISSION_LOW_STAMINA_TITLE_BOX), frame=frame):
            return False
        cancel = self.ocr(match=COMMISSION_LOW_STAMINA_CANCEL_NAMES,
                          box=self.box_of_screen(*COMMISSION_LOW_STAMINA_BUTTONS_BOX), frame=frame)
        if cancel:
            self.click(cancel[0])
            self.sleep(self.once_sleep_time)
        return True

    def run_once(self):
        stage = self.commission_name
        group = self.commission_types[stage]
        page = COMMISSION_PAGES[group]
        key = COMMISSION_NAME_KEYS[group][stage]
        names = self.lang.commission.matchers_for_all_locales(key) or [stage]
        self.ui_ensure(page)
        scroll_box = self.scroll_box
        title_box = self.box_of_screen(*COMMISSION_TITLE_BOX)
        listing = OcrDetector(match=names, box=scroll_box)

        for frame in self.loop(120):
            if self.find_one(FeatureList.auto_combat_setting, frame=frame):
                break

            if self.find_one(FeatureList.auto_combat_check, frame=frame):
                self.send_key('f1')
                self.sleep(self.once_sleep_time)
                continue

            if box := self.find_button(
                self.box_of_screen(*COMMISSION_START_BOX), frame=frame, thresholds=COMMISSION_START_BUTTON,
            ):
                self.click(box)
                self.sleep(0.1)
                continue

            if self.ocr(match=names, box=title_box, frame=frame) and (button := self._single_challenge_button(frame)):
                self.click(button)
                self.sleep(self.once_sleep_time)
                continue

            if self.ui_page_appear(page) and (result := self.detect_with_scroll(
                detector=listing,
                box=scroll_box,
                scroll_count=10,
                raise_if_not_found=False,
            )):
                self.click(result)
                self.sleep(0.1)
                continue

        # 战斗结束后等待结算。按蔚蓝助手的流程分两段：
        # 1) 宝箱奖励弹窗 → OCR 识别「打开宝箱」并点「领取结算」；
        # 2) 结算页 → 旧版「返回」按钮或委托页出现即结束。
        # 原实现只认旧版结算页按钮，新版宝箱弹窗会导致静默空转至超时。
        for frame in self.loop(480):
            if self._handle_low_stamina_popup(frame):
                continue

            if self.ocr(match=COMMISSION_CHEST_TITLE_NAMES,
                        box=self.box_of_screen(*COMMISSION_CHEST_TITLE_BOX), frame=frame):
                cost = COMMISSION_COSTS[group]
                power = self._get_power()
                # 按当前体力算可负担倍数，对齐蔚蓝助手 CommissionResourcePlan.Multiplier：
                # 宁可少领几倍，也不按默认 2 倍硬领导致「原初之流不足」。
                affordable = min(power // cost, COMMISSION_MAX_MULTIPLIER) if power is not None else 0
                if affordable <= 0:
                    # 一次都领不起：按蔚蓝助手的 skip 分支，不领取直接结算。
                    skip = self.ocr(match=COMMISSION_CHEST_SKIP_NAMES,
                                    box=self.box_of_screen(*COMMISSION_CHEST_BUTTONS_BOX), frame=frame)
                    if skip:
                        self.click(skip[0])
                        self.sleep(self.once_sleep_time)
                    continue

                current = self._read_multiplier(frame)
                if current is None:
                    self.log_info(f'宝箱弹窗：读不到当前领取倍数（体力{power}/消耗{cost}，可领{affordable}倍），等待重试')
                    self.sleep(self.once_sleep_time)
                    continue
                if current > affordable:
                    if not self._select_multiplier(affordable, frame):
                        # 切档失败就不要点领取，等下一帧重试，避免误按高消耗。
                        self.sleep(self.once_sleep_time)
                        continue
                    # 切档成功后 current 仍是旧值（如 2），日志会误报「以 2 倍领取」。
                    # 重新读回实际倍数，保证日志与真实点击一致。
                    current = self._read_multiplier() or affordable

                if button := self.ocr(match=COMMISSION_CHEST_CLAIM_NAMES,
                                      box=self.box_of_screen(*COMMISSION_CHEST_BUTTONS_BOX)):
                    self.log_info(f'宝箱弹窗：体力{power}/消耗{cost}，以{current}倍领取结算')
                    self.click(button[0])
                    self.sleep(self.once_sleep_time)
                    # 体力判断有偏差时游戏会弹「原初之流不足」，下一帧由上面的分支取消掉。
                    # 等弹窗真正消失再继续，防止关闭动画期间重复点击导致多扣体力。
                    for _ in self.loop(10, raise_if_time_out=False):
                        if not self.ocr(match=COMMISSION_CHEST_TITLE_NAMES,
                                        box=self.box_of_screen(*COMMISSION_CHEST_TITLE_BOX)):
                            break
                        self.sleep(0.1)
                    continue

            if self.find_one(FeatureList.auto_combat_setting, frame=frame):
                self.sleep(self.once_sleep_time)
                continue
            if box := self.find_button(
                self.box_of_screen(*COMMISSION_RETURN_BOX), frame=frame, thresholds=COMMISSION_RETURN_BUTTON,
            ):
                self.click(box)
                self.sleep(0.1)
                continue
            if any(self.ui_page_appear(page) for page in COMMISSION_PAGES.values()):
                break

    def run(self):
        self.ui_ensure(COMMISSION_PAGES[self.commission_type])
        while self._get_power() >= COMMISSION_COSTS[self.commission_type]:
            self.run_once()
        self.ui_ensure(page_main)
