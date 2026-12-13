"""花会缘结之约的画面识别接口。仅处理传入帧，不直接取帧或发送输入。"""

from ._common import close_visible, valid_frame
from .home import event_home, first_recap_action, mission_other_tab, mission_ready, reward_badge, reward_page
from .preparation import focus_action, preparation_action
from .training import (
    TRAINING_X,
    day_summary,
    last_training_action,
    rest_result,
    selected_training,
    stamina,
    training_bonuses,
    training_goal_met,
    training_menu,
    training_preview,
    training_result,
)
from .travel import encounter_action, travel_energy, travel_labels, travel_map
from .trial import (
    EXAM_EXIT,
    EXAM_SKIP,
    TRIAL_EXIT,
    ending_action,
    exam_arena,
    exam_page,
    trial_detail,
    trial_party,
    trial_result,
)

__all__ = [
    "EXAM_EXIT",
    "EXAM_SKIP",
    "TRAINING_X",
    "TRIAL_EXIT",
    "close_visible",
    "day_summary",
    "encounter_action",
    "ending_action",
    "event_home",
    "exam_arena",
    "exam_page",
    "first_recap_action",
    "focus_action",
    "last_training_action",
    "mission_other_tab",
    "mission_ready",
    "preparation_action",
    "rest_result",
    "reward_badge",
    "reward_page",
    "selected_training",
    "stamina",
    "training_bonuses",
    "training_goal_met",
    "training_menu",
    "training_preview",
    "training_result",
    "travel_energy",
    "travel_labels",
    "travel_map",
    "trial_detail",
    "trial_party",
    "trial_result",
    "valid_frame",
]
