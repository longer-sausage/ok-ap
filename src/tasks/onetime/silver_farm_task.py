"""自动奇波练级：日渡尘影 · 塑流圆影 反复重挑本间，切人放奇波技刷技能次数。

思路来自社区视频：深渊开局就能放奇波技，且「重新挑战本间」几乎无成本，
因此每轮入场 → 放完三个奇波技 → 重挑，一轮约十秒，15 轮刚好把奇波升两级，
再去心灵图鉴领等级奖励换银币。
"""

from __future__ import annotations

from ok import WaitFailedException, find_boxes_by_name

from src.core.base_game_task import BaseGameTask
from src.data import silver_farm as cfg
from src.data.feature_list import FeatureList
from src.data.page import page_commission
from src.icons import Icons


class AutoSilverFarmTask(BaseGameTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "自动奇波练级"
        self.description = self.tr(
            "在日渡尘影·塑流圆影反复重新挑战本间，切人放奇波技刷释放次数，自动提升奇波等级。"
        )
        self.icon = Icons.Task
        self.default_config = {
            "使用小队": "1",
            "重复次数": 15,
            "前进时长(秒)": 3.0,
        }
        self.config_description = {
            "使用小队": "预设编队里的第几队（1~4）。5 队以后列表要滚动，暂不支持。",
            "重复次数": "一共刷多少轮，社区做法是 15 轮。",
            "前进时长(秒)": "入场后按住 W 走向光柱的时长，视距离微调。",
        }
        self.config_type = {
            "使用小队": {"type": "drop_down", "options": [str(i) for i in range(1, cfg.TEAM_VISIBLE_ROWS + 1)]},
        }

    # ── 基础动作 ──

    def _click_template(self, feature, time_out=10.0):
        """等模板出现再点击，返回是否点到。"""
        for frame in self.loop(time_out, raise_if_time_out=False):
            if box := self.find_one(feature, frame=frame):
                self.click(box)
                self.sleep(0.4)
                return True
        self.log_warning(f"没找到界面元素：{feature}")
        return False

    def _wait_template(self, feature, time_out=30.0):
        return self.wait_until(lambda: self.find_one(feature) is not None, time_out=time_out, raise_if_not_found=False)

    def _buff_visible(self, frame) -> bool:
        boxes = self.ocr(box=self.box_of_screen(*cfg.BUFF_BOX), frame=frame)
        return bool(find_boxes_by_name(boxes, [cfg.BUFF_MARK]))

    def _enemy_present(self, frame) -> bool:
        boxes = self.ocr(box=self.box_of_screen(*cfg.OBJECTIVE_BOX), frame=frame)
        return bool(find_boxes_by_name(boxes, [cfg.ENEMY_MARK]))

    def _drag_levels(self):
        """把关卡列表往右推，让塑流圆影 I 回到最左。"""
        from src.interaction.mouse import smooth_drag

        sx = int(cfg.LEVEL_DRAG[0] * self.width)
        sy = int(cfg.LEVEL_DRAG[1] * self.height)
        ex = int(cfg.LEVEL_DRAG[2] * self.width)
        ey = int(cfg.LEVEL_DRAG[3] * self.height)
        interaction = self.executor.interaction
        # smooth_drag 只移动指针，必须自己按下和释放左键
        interaction.mouse_down(x=sx, y=sy, key="left")
        try:
            smooth_drag(self.get_game_hwnd(), (sx, sy), (ex, ey), 0.4)
        finally:
            interaction.mouse_up(key="left")
        self.sleep(0.5)

    # ── 导航 ──

    def _enter_stage(self):
        """主界面 → 塑流圆影 I 关卡详情页。"""
        self.send_key("f4")
        self.log_info("进入委托界面")
        self.wait_until(lambda: self.ui_page_appear(page_commission), time_out=20, raise_if_not_found=True)

        self.log_info("切到星协集会")
        if not self._click_template(FeatureList.silver_tab_society):
            self.sleep(1.0)
            self._click_template(FeatureList.silver_tab_society)

        self.log_info("打开日渡尘影")
        if not self._click_template(FeatureList.silver_card_abyss):
            # 卡片在右侧固定位置，模板匹配失败时退回比例坐标
            self.click_relative(0.86, 0.66)
        self.sleep(cfg.ENTER_ANIM)
        self.send_key("esc")
        self._wait_template(FeatureList.silver_shop)

        self.log_info("选择塑流圆影")
        self.click_relative(*cfg.CARD_SULIU)
        self.sleep(cfg.ENTER_ANIM)

        self.log_info("拖动关卡列表到最左")
        for _ in range(cfg.LEVEL_DRAG_TIMES):
            self._drag_levels()
        self.click_relative(*cfg.LEVEL_1)
        self.sleep(1.0)

    def _start_round(self):
        """关卡详情页：预设编队 → 选队 → 开始挑战。"""
        if not self._click_template(FeatureList.silver_team_btn):
            self.log_warning("没找到预设编队按钮，直接开始挑战")
        else:
            self.sleep(1.0)
            team = int(self.config.get("使用小队", 1))
            row_y = cfg.TEAM_ROW_FIRST_Y + (team - 1) * cfg.TEAM_ROW_PITCH
            self.log_info(f"选择第 {team} 小队")
            self.click_relative(cfg.TEAM_ROW_X, row_y)
            self.sleep(0.6)
        self._click_template(FeatureList.silver_start_btn)
        self.sleep(1.0)

    # ── 战斗 ──

    def _fight(self):
        """一轮：关提示 → 前进 → 等怪 → 依次切人放奇波技。"""
        for frame in self.loop(30, raise_if_time_out=False):
            if self._buff_visible(frame):
                break
        self.click_relative(*cfg.BUFF_CLOSE)
        self.sleep(1.0)

        self.log_info("向前走到光柱")
        self.send_key("w", down_time=float(self.config.get("前进时长(秒)", 3.0)))
        self.sleep(0.5)

        for frame in self.loop(30, raise_if_time_out=False):
            if self._enemy_present(frame):
                break
        self.sleep(0.8)

        self.log_info("依次切人放奇波技")
        for key, wait in cfg.SKILL_SEQUENCE:
            self.send_key(key)
            self.sleep(wait)
        self.sleep(1.5)

    def _retry(self):
        self.send_key("esc")
        self.sleep(1.5)
        if not self._click_template(FeatureList.silver_retry):
            raise WaitFailedException("没找到「重新挑战本间」，停止刷关")
        self.sleep(cfg.ROUND_READY)

    def _leave(self):
        """从时序暂停页点左下角圆形图标退出副本。"""
        self.send_key("esc")
        self.sleep(1.5)
        self.click_relative(*cfg.EXIT_ICON)
        self.sleep(1.5)

    # ── 入口 ──

    def run(self):
        rounds = int(self.config.get("重复次数", 15))
        self.ensure_main()
        self.info_set(self.tr("已完成"), 0)
        self._enter_stage()
        self._start_round()
        for i in range(rounds):
            self._fight()
            if i + 1 < rounds:
                self._retry()
            self.info_set(self.tr("已完成"), i + 1)
            self.log_info(f"第 {i + 1}/{rounds} 轮完成")
        self._leave()
        self.ensure_main()
        self.log_info("奇波练级完成")
