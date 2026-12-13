"""花会单次运行的进度与动作限制。只在输入成功后推进状态。"""

from dataclasses import dataclass, field

DIRECTIONS = ("法力", "勇气", "结缘", "洞察")
type Step = tuple[str, int, int]

REPEATS = {
    "choose": 2,
    "rest": 2,
    "practice": 2,
    "close_missions": 2,
    "close_endings": 2,
    "encounter_next": 12,
    "ending_help": 2,
    "skip_seen": 3,
    # 最终考核前的黑屏对白会先显示跳过图标，数秒后才允许跳过。
    "skip": 6,
    "battle": 2,
    "team_help": 2,
    "bonds_help": 2,
    "add_helper": 3,
    "scroll_team": 3,
}
REWARD_ENTRIES = {"open_ending_rewards": (82, 1010), "open_missions": (193, 1011)}

REWARD_STEPS = {
    *REWARD_ENTRIES,
    "switch_missions",
    "claim_ending",
    "claim_mission",
    "close_endings",
    "close_missions",
    "close_essence",
    "collected",
}
TRIAL_STEPS = {"start_trial", "exam_start", "battle", "skip", "skip_yes", "skip_seen", "trial_result"}
LOADING_STEPS = {
    "start_trial",
    "trial_result",
    "exam_start",
    "exam_result",
    "open",
    "skip_yes",
    "skip_seen",
    "battle",
    "confirm_team",
}
# 切换动画期间旧按钮仍可见。等待实机转场，再从新帧确认下一步。
SETTLE_SECONDS = {"open": 1.9, "train": 1.3, "rest": 1.2, "recap": 3, "skip": 1.3}


@dataclass
class FestivalRun:
    direction: int
    rounds: int
    rewards_only: bool
    high_score: bool
    target: int = field(init=False)
    completed: int = 0
    claimed: bool = False
    independent: bool = False
    opened: set[str] = field(default_factory=set)
    last_step: Step | None = None
    candidate: Step | None = None
    repeats: int = 0

    def __post_init__(self):
        self.target = self.direction

    @property
    def last(self) -> str:
        return self.last_step[0] if self.last_step else ""

    @property
    def timeout(self) -> int:
        return 65 if self.last in LOADING_STEPS else 24

    def confirm(self, step: Step | None) -> bool:
        """需连续两帧相同，且上一步不能超出重试次数或选错圆盘。"""
        if (
            step is None
            or (step[0] == self.last and self.repeats >= REPEATS.get(self.last, 1))
            or (
                self.last_step is not None
                and self.last == "choose"
                and (step == self.last_step or (step[0] == "train" and step[1] != self.last_step[1]))
            )
        ):
            self.candidate = None
            return False
        if self.candidate != step:
            self.candidate = step
            return False
        self.candidate = None
        return True

    def allows(self, name: str) -> bool:
        if self.independent:
            return name in TRIAL_STEPS
        if self.rewards_only and name not in REWARD_STEPS:
            return False
        return name not in self.opened

    def advance(self, step: Step) -> None:
        name = step[0]
        if name in REWARD_ENTRIES:
            self.opened.add(name)
        elif name == "recap":
            self.completed += 1
            self.opened.clear()
            self.target = self.direction
        elif name == "guide_courage":
            self.target = DIRECTIONS.index("勇气")
        elif name.startswith("focus_") and not self.high_score:
            self.target = int(name.removeprefix("focus_"))
        elif name in ("close_essence", "collected"):
            self.claimed = True
        elif name == "start_trial":
            self.independent = True
        elif name == "trial_result":
            # 独立试炼离开后直接回活动首页，至多领奖一次，不触发新修行。
            self.independent = False
            self.rewards_only = True
        self.repeats = self.repeats + 1 if name == self.last else 1
        self.last_step = step
