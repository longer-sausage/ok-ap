"""从花会活动或修行中途接管。以页面变化确认每次操作。"""

from __future__ import annotations

from ok import WaitFailedException

from src.combat.flash_defense import suppress_standalone_flash_defense
from src.combat.flower_trial import FlowerTrial
from src.core.base_game_task import BaseGameTask
from src.icons import Icons
from src.image import flower_festival as vision
from src.interaction.child_session import is_child_session_interaction
from src.interaction.cloud_game import CloudInteraction
from src.tasks.flower_festival.flow import DIRECTIONS, SETTLE_SECONDS, FestivalRun, Step
from src.tasks.flower_festival.planner import FestivalPlanner


class FlowerFestivalTask(BaseGameTask):
    ensure_main_on_start = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = self.tr("花会缘结之约")
        self.icon = Icons.Task
        self.description = self.tr("从活动首页或修行中途开始。遇到无法识别的页面会停止，不进行商店兑换。")
        self.default_config.update(
            {
                "修行方向": "结缘",
                "修行轮数": "1",
                "优先解锁新结局": True,
                "高分修行": False,
                "优先完成奇遇": True,
                "领取活动奖励": True,
                "领取奖励后停止": False,
                "允许本机前台操作": False,
            }
        )
        self.config_type["修行方向"] = {"type": "drop_down", "options": DIRECTIONS}
        self.config_type["修行轮数"] = {"type": "drop_down", "options": ("1", "2", "3", "4", "5")}
        self.config_description["修行轮数"] = self.tr("完成指定轮数后停止。每轮结束后请核对奖励进度。")
        self.config_description["优先解锁新结局"] = self.tr("上一轮结束后按未完成的结局选择修行方向。")
        self.config_description["高分修行"] = self.tr(
            "选择六人开局，比较四项修行收益，优先游历情谊奇遇。开启后可重玩已有结局。"
        )
        self.config_description["允许本机前台操作"] = self.tr(
            "开启后会使用本机键鼠。关闭时仅在子会话或云游戏中操作，普通窗口只识别画面。"
        )
        self.config_description["优先完成奇遇"] = self.tr(
            "游历时优先选择目标属性，其次选择情谊和其他奇遇。关闭后直接结束游历。"
        )
        self.planner = FestivalPlanner(self)

    def _input(self, method, *args, **kwargs):
        self.executor.check_enabled()
        interaction = self.executor.interaction
        if interaction is not self._input_backend:
            raise WaitFailedException(self.tr("活动点击失败，已停止。"))
        # ok-script 3.0.23 的任务包装会丢弃子会话代理返回的 False。
        if is_child_session_interaction(interaction) or isinstance(interaction, CloudInteraction):
            sent = getattr(interaction, method)(*args, **kwargs)
            self.executor.reset_scene()
        else:
            sent = getattr(self, method)(*args, **kwargs)
        if sent is False:
            raise WaitFailedException(self.tr("活动点击失败，已停止。"))

    def _battle(self):
        # 这支试用队伍由活动固定，不依赖玩家是否已绑定头像。
        moved = False
        rotation = FlowerTrial()
        lost_since = self.active_time()
        # 破阵的倒计时为 210 秒，星决技演出会暂停游戏内的计时。
        for frame in self.loop(time_out=330):
            phase = vision.exam_arena(frame) if frame is not None else None
            if phase is None:
                if self.active_time() - lost_since > 9:
                    return
                self.sleep(0.12)
                continue
            lost_since = self.active_time()
            if phase == "approach":
                if not moved:
                    self._input("send_key", "w", down_time=1.55)
                    moved = True
                self.sleep(0.2)
                continue
            moved = True
            alive = vision.trial_party(frame)
            key = rotation.step(frame, alive, self.active_time()) if alive else None
            if key == "parry":
                self._input("click", key="right", down_time=0.08)
            elif key == "middle":
                self._input("click", key="middle", down_time=0.05)
                self.sleep(0.20)
            elif key in ("attack", "heavy"):
                self._input("click", down_time=0.65 if key == "heavy" else 0.065)
            elif key:
                self._input("send_key", key, down_time=0.08)
            self.sleep(0.095)

    def _execute(self, frame, step: Step):
        name, x, y = step
        if name == "battle":
            self.info_set(self.tr("活动进度"), self.tr("考核战斗"))
            with suppress_standalone_flash_defense():
                self._battle()
            return
        h, w = frame.shape[:2]
        x, y = round(x * w / 1920), round(y * h / 1080)
        if name == "scroll_team":
            # 普通窗口滚轮需要移动本机鼠标。云游戏直接在远端派发滚轮事件。
            self._input("scroll", x, y, -3)
        else:
            self._input("click", x, y, down_time=0.06)
        if name == "practice":
            self.planner.reset_training()

    def _finished(self, run: FestivalRun, name: str) -> bool:
        if run.independent:
            return False
        if name == "all_endings":
            self.log_info(self.tr("已达成全部修行结局。"))
            return True
        if name != "open" or (run.completed < run.rounds and not run.rewards_only):
            return False
        if run.completed:
            self.log_info(self.tr("已完成本轮修行。"))
        elif run.claimed:
            self.log_info(self.tr("已领取活动奖励。"))
        else:
            self.log_info(self.tr("未发现可领取的活动奖励。"))
        return True

    def run(self):
        self._input_backend = self.executor.interaction
        self.planner.reset_training()
        run = FestivalRun(
            direction=DIRECTIONS.index(self.config_str("修行方向")),
            rounds=max(1, min(5, int(self.config_str("修行轮数")))),
            rewards_only=bool(self.config["领取奖励后停止"]),
            high_score=bool(self.config["高分修行"]),
        )
        deadline = self.active_time() + run.timeout
        for frame in self.loop(time_out=1800 * run.rounds):
            if self.active_time() > deadline:
                raise WaitFailedException(self.tr("活动页面未按预期变化，请检查当前画面。"))
            step = self.planner.decide(frame, run.target, run.last) if frame is not None else None
            if not run.confirm(step) or step is None:
                self.sleep(0.13 if run.candidate else 0.23)
                continue
            name = step[0]
            if self._finished(run, name):
                return
            if not run.allows(name):
                raise WaitFailedException(self.tr("活动页面未按预期变化，请检查当前画面。"))
            if not (
                self.config["允许本机前台操作"]
                or is_child_session_interaction(self._input_backend)
                or isinstance(self._input_backend, CloudInteraction)
            ):
                self.log_info(self.tr("当前仅识别画面。请使用子会话或允许本机前台操作。"))
                return
            self._execute(frame, step)
            run.advance(step)
            deadline = self.active_time() + run.timeout
            self.sleep(SETTLE_SECONDS.get(name, 0.5))
