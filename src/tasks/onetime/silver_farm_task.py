"""自动奇波练级：在日渡尘影·塑流圆影反复重挑本间，切人释放奇波技刷技能次数。

思路来自社区：该副本开局即可释放奇波技，且「重新挑战本间」几乎无成本，
每轮入场放完三个奇波技后重挑，约 15 轮可把奇波升两级，再去心灵图鉴领奖换银币。
"""

from __future__ import annotations

from typing import ClassVar

from ok import WaitFailedException

from src.core.base_game_task import BaseGameTask
from src.data import silver_farm as cfg
from src.data.feature_list import FeatureList
from src.data.page import page_commission
from src.icons import Icons


class AutoSilverFarmTask(BaseGameTask):
    MAX_ROUNDS = 30
    TEAM_MIN = 1
    TEAM_MAX = 4

    # 配置键从 PR 初稿的中文键迁移为语义化英文键，保护已试用过的用户配置。
    config_key_migrations: ClassVar[dict[str, str]] = {
        "使用小队": "team",
        "重复次数": "rounds",
        "前进时长(秒)": "forward_seconds",
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = self.tr("自动奇波练级")
        self.description = self.tr(
            "在日渡尘影·塑流圆影反复重新挑战本间，切人放奇波技刷释放次数，自动提升奇波等级。"
        )
        self.icon = Icons.Task
        self.default_config = {
            "team": "1",
            "rounds": 15,
            "forward_seconds": 3.0,
        }
        self.config_description = {
            "team": self.tr("预设编队里的第几队（1~4）。5 队以后列表要滚动，暂不支持。"),
            "rounds": self.tr("一共刷多少轮，社区做法是 15 轮。"),
            "forward_seconds": self.tr("入场后按住 W 走向光柱的时长，视距离微调。"),
        }
        self.config_type = {
            "team": {
                "type": "drop_down",
                "options": [str(i) for i in range(self.TEAM_MIN, self.TEAM_MAX + 1)],
            },
        }

    # ── 页面识别 ──

    def _buff_visible(self, frame) -> bool:
        """关卡内的「星沙颂痕」提示条是否出现。"""
        box = self.box_of_screen(*cfg.BUFF_BOX)
        return bool(self.ocr(box=box, match=self.lang.silver_farm.stardust_echo, frame=frame))

    def _enemy_present(self, frame) -> bool:
        """左上角挑战目标是否已变为「击败所有敌人」。"""
        box = self.box_of_screen(*cfg.OBJECTIVE_BOX)
        return bool(self.ocr(box=box, match=self.lang.silver_farm.defeat_all_enemies, frame=frame))

    def _drag_levels(self) -> None:
        """把关卡列表向右推，让「塑流圆影 I」回到最左。

        smooth_drag 只移动指针，这里显式管理左键按下/释放，
        并用 finally 保证异常时也不会留下按住状态。
        """
        from src.interaction.mouse import smooth_drag

        start, end = cfg.LEVEL_DRAG
        sx, sy = self.width * start[0], self.height * start[1]
        ex, ey = self.width * end[0], self.height * end[1]
        interaction = self.executor.interaction
        interaction.mouse_down(x=sx, y=sy, key="left")
        try:
            smooth_drag(self.get_game_hwnd(), (sx, sy), (ex, ey), 0.4)
        finally:
            interaction.mouse_up(key="left")
        self.sleep(0.5)

    # ── 导航 ──

    def _enter_stage(self) -> None:
        """主界面 → 塑流圆影 I 关卡详情页。"""
        self.send_key("f4")
        self.ui_ensure(page_commission)
        self.logger.info(self.tr("进入委托界面"))

        self.logger.info(self.tr("切到星协集会"))
        self.wait_click_feature(
            FeatureList.silver_tab_society,
            time_out=15,
            raise_if_not_found=True,
            after_sleep=1,
        )

        self.logger.info(self.tr("打开日渡尘影"))
        self.wait_click_feature(
            FeatureList.silver_card_abyss,
            time_out=15,
            raise_if_not_found=True,
            after_sleep=cfg.ENTER_ANIM,
        )
        self.send_key("esc", after_sleep=1)
        self.wait_feature(FeatureList.silver_shop, time_out=20, raise_if_not_found=True)

        self.logger.info(self.tr("选择塑流圆影"))
        self.click_relative(*cfg.CARD_SULIU)
        self.sleep(cfg.ENTER_ANIM)

        self.logger.info(self.tr("拖动关卡列表到最左"))
        for _ in range(cfg.LEVEL_DRAG_TIMES):
            self._drag_levels()
        self.click_relative(*cfg.LEVEL_1)
        self.sleep(1)

    def _start_round(self) -> bool:
        """关卡详情页：选预设编队并开始挑战，返回是否成功进入关卡。"""
        self.wait_click_feature(
            FeatureList.silver_team_btn,
            time_out=15,
            raise_if_not_found=False,
            after_sleep=1,
        )
        team = int(self.config.get("team", 1))
        if not (self.TEAM_MIN <= team <= self.TEAM_MAX):
            raise ValueError(f"invalid team: {team}")
        row_y = cfg.TEAM_ROW_FIRST_Y + (team - 1) * cfg.TEAM_ROW_PITCH
        self.logger.info(self.tr("选择第 {team} 小队").format(team=team))
        self.click_relative(cfg.TEAM_ROW_X, row_y)
        self.sleep(0.6)

        if not self.wait_click_feature(
            FeatureList.silver_start_btn,
            time_out=15,
            raise_if_not_found=False,
            after_sleep=1,
        ):
            self.logger.warning(self.tr("未找到开始挑战按钮，停止任务"))
            return False
        return True

    # ── 战斗 ──

    def _fight(self) -> None:
        """一轮：关提示 → 前进 → 等怪 → 依次切人放奇波技。"""
        for frame in self.loop(cfg.WAIT_TIMEOUT, raise_if_time_out=False):
            if self._buff_visible(frame):
                break
        else:
            self.logger.warning(self.tr("未等到增益提示，按预设坐标关闭"))
        self.click_relative(*cfg.BUFF_CLOSE, after_sleep=1)

        self.logger.info(self.tr("向前走到光柱"))
        self.send_key("w", down_time=float(self.config.get("forward_seconds", 3.0)), after_sleep=0.5)

        for frame in self.loop(cfg.WAIT_TIMEOUT, raise_if_time_out=False):
            if self._enemy_present(frame):
                break
        else:
            self.logger.warning(self.tr("未等到敌人出现，仍按预设序列释放奇波技"))
        self.sleep(0.8)

        self.logger.info(self.tr("依次切人放奇波技"))
        for key, wait in cfg.SKILL_SEQUENCE:
            self.send_key(key)
            self.sleep(wait)
        self.sleep(1.5)

    def _retry(self) -> None:
        self.send_key("esc", after_sleep=1.5)
        if not self.wait_click_feature(
            FeatureList.silver_retry,
            time_out=15,
            raise_if_not_found=False,
            after_sleep=cfg.ROUND_READY,
        ):
            raise WaitFailedException(self.tr("未找到「重新挑战本间」，停止刷关"))

    def _leave(self) -> None:
        """从时序暂停页点左下角圆形图标退出副本。"""
        self.send_key("esc", after_sleep=1.5)
        self.click_relative(*cfg.EXIT_ICON, after_sleep=1.5)

    # ── 入口 ──

    def run(self) -> None:
        rounds = min(int(self.config.get("rounds", 15)), self.MAX_ROUNDS)
        self.ensure_main()
        self.info_set(self.tr("已完成"), 0)
        self._enter_stage()
        if not self._start_round():
            return
        for i in range(rounds):
            self._fight()
            self.info_set(self.tr("已完成"), i + 1)
            self.logger.info(self.tr("第 {current}/{total} 轮完成").format(current=i + 1, total=rounds))
            if i + 1 < rounds:
                self._retry()
        self._leave()
        self.ensure_main()
        self.logger.info(self.tr("奇波练级完成"))
