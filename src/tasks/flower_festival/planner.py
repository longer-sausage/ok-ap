"""依据当前帧、上一动作和本轮方向推荐下一步。识别失败时等待，不直接发送输入。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import cv2

from src.data.feature_list import FeatureList
from src.image import flower_festival as vision
from src.tasks.flower_festival.flow import REWARD_ENTRIES, Step

if TYPE_CHECKING:
    from src.core.base_game_task import BaseGameTask

ATTRIBUTE_KEYS = ("mana", "courage", "bonds", "insight")
EXAM_STEPS = {
    "ending_help": (960, 135),
    "ending_enter": (960, 966),
    "exam_day": (960, 968),
    "exam": (1610, 716),
    "exam_skip": vision.EXAM_SKIP,
    "exam_start": (1370, 980),
    "exam_result": vision.EXAM_EXIT,
}
RECAP_STEPS = {
    "recap",
    "recap_help",
    "open_bonds",
    "bonds_help",
    "open_trial",
    "trial_help",
    "trial_use",
    "trial_record",
    "close_trial",
}


class FestivalPlanner:
    def __init__(self, task: BaseGameTask):
        self.task = task
        self._previews: dict[int, tuple[int, tuple[int, int, int, int] | None]] = {}

    def reset_training(self):
        self._previews.clear()

    def _match(self, frame, key, region):
        terms = self.task.lang.flower_festival.matchers_for_all_locales(key)
        return bool(terms and self.task.ocr(*region, frame=frame, match=terms, threshold=0.52))

    def _reward_step(self, frame, page, last) -> Step | None:
        if page == "recap":
            if self._match(frame, "recall", (0.032, 0.01, 0.16, 0.08)) and self._match(
                frame, "back", (0.748, 0.808, 0.945, 0.87)
            ):
                return "recap", 1628, 906
            return None
        if not self.task.config["领取活动奖励"]:
            return None
        if page == "ending_rewards" and self._match(frame, "essence", (0.38, 0.534, 0.55, 0.611)):
            for x, y in ((916, 819), (1147, 735), (1306, 735), (1467, 735)):
                # 不将「已领取」或「进行中」当成可点按钮。
                matches = self.task.lang.flower_festival.matchers_for_all_locales("claim")
                boxes = self.task.ocr(
                    (x - 74) / 1920, (y - 30) / 1080, (x + 74) / 1920, (y + 30) / 1080, frame=frame, threshold=0.55
                )
                if any(box.name.strip() in matches for box in boxes):
                    return "claim_ending", x, y
            return "close_endings", 1638, 341
        # 点领取后，红点和按钮会先消失，随后才弹出「获得」。不要提前关闭或切换页签。
        if (
            page == "missions"
            and last != "claim_mission"
            and self._match(frame, "rewards", (0.035, 0.008, 0.212, 0.079))
        ):
            if vision.mission_ready(frame):
                return (
                    ("claim_mission", 1684, 243) if self._match(frame, "claim", (0.838, 0.192, 0.916, 0.255)) else None
                )
            if x := vision.mission_other_tab(frame):
                return "switch_missions", x, 60
            return "close_missions", 1869, 45
        if page == "essence" and last == "claim_ending":
            return "close_essence", 1870, 47
        if (
            last in ("claim_ending", "claim_mission", "close_essence")
            and self._match(frame, "got", (0.424, 0.274, 0.576, 0.369))
            and self._match(frame, "dismiss", (0.32, 0.711, 0.68, 0.79))
        ):
            return "collected", 960, 887
        return None

    def _travel_target(self, frame, target):
        # 图标下方的小字在全屏 OCR 时会漏检，先按颜色找到标签再放大。
        labels = vision.travel_labels(frame)
        if not labels:
            return None
        base = cv2.resize(frame, (1920, 1080)) if frame.shape[:2] != (1080, 1920) else frame
        terms = self.task.lang.flower_festival.matchers_for_all_locales(ATTRIBUTE_KEYS[target])
        friendship = self.task.lang.flower_festival.matchers_for_all_locales("friendship")
        other = [
            term
            for i, key in enumerate((*ATTRIBUTE_KEYS, "core", "random"))
            if i != target
            for term in self.task.lang.flower_festival.matchers_for_all_locales(key)
        ]
        companion = preferred = fallback = None
        for left, top, right, bottom in labels:
            if top < 50:
                continue
            label = cv2.resize(base[top:bottom, left:right], None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
            if boxes := self.task.ocr(frame=label, match=terms + friendship + other, threshold=0.69):
                event = "visit", (left + right) // 2, (top + bottom) // 2 - 39
                if any(box.name in friendship for box in boxes):
                    if self.task.config["高分修行"]:
                        return event
                    companion = companion or event
                if any(box.name in terms for box in boxes):
                    if not self.task.config["高分修行"]:
                        return event
                    preferred = preferred or event
                fallback = fallback or event
        return preferred or companion or fallback

    def _compare_training(self, frame, selected: int, target: int, last: str) -> Step | None:
        # 预览只点未选中的圆盘。切换动画期间即使检测到旧圆盘，也不连点。
        if last == "train" or (last.startswith("preview_") and last != f"preview_{selected}"):
            return None
        if len(self._previews) < 4:
            preview = vision.training_preview(frame, self.task.ocr)
            if preview is None:
                return None
            self._previews[selected] = preview
        for index in (target, 2, 1, 0, 3):
            if index not in self._previews:
                return f"preview_{index}", vision.TRAINING_X[index], 919

        # 比较整组真实增量。若任一项目缺字，四项统一改用百分比，以免混用两种量纲。
        complete = all(gains is not None for _, gains in self._previews.values())

        def score(index):
            bonus, gains = self._previews[index]
            value = sum(gains) if complete and gains is not None else bonus
            # 收益相近时稍偏向指定方向，保障目标结局的属性门槛。
            return (value * (1.12 if index == target else 1), bonus, index == selected)

        best = max(self._previews, key=score)
        x = vision.TRAINING_X[best]
        return ("train", x, 875) if selected == best else (f"preview_{best}", x, 919)

    def _training_menu(self, frame, high_score: bool) -> Step | None:
        sp = vision.stamina(frame)
        if sp is None:
            return None
        # 最后一步也不能无视体力，实机 29 SP 时修行失败率可达 97%。
        if sp < (50 if high_score else 55) and not (
            high_score and sp >= 45 and vision.last_training_action(frame, self.task.ocr)
        ):
            return "rest", 1721, 681
        return "practice", 1600, 514

    def _training_step(
        self, frame, selected: int, target: int, last: str, high_score: bool, prefer_new: bool
    ) -> Step | None:
        if high_score:
            return self._compare_training(frame, selected, target, last)
        # 主属性达标后优先带协助标记的项目，兼顾勇气和结缘的组合加成。
        # 选中项目会预览训练后的评级。刚从其他项目切回主属性时，按切换前的实值执行。
        if not prefer_new and target == 1:
            # 重玩狐拳时兼顾试用队等级。勇气能结缘时仍然优先，法力达到 S 即止。
            bonuses = vision.training_bonuses(frame, selected)
            if (
                0 in bonuses
                and 1 not in bonuses
                and ((last == "choose" and selected == 0) or not vision.training_goal_met(frame, 0))
            ):
                target = 0
        elif prefer_new and not (last == "choose" and selected == target) and vision.training_goal_met(frame, target):
            bonuses = vision.training_bonuses(frame, selected)
            target = next((i for i in (1, 2, 0, 3) if i in bonuses), target)
        x = vision.TRAINING_X[target]
        return ("train", x, 875) if selected == target else ("choose", x, 919)

    def _home(self, frame, prefer_new: bool) -> Step:
        if self.task.config["领取活动奖励"] and (badge := vision.reward_badge(frame)):
            return badge, *REWARD_ENTRIES[badge]
        if prefer_new and not self.task.config["领取奖励后停止"]:
            h, w = frame.shape[:2]
            counter = frame[
                round(h * 979 / 1080) : round(h * 1020 / 1080), round(w * 1771 / 1920) : round(w * 1874 / 1920)
            ]
            terms = self.task.lang.flower_festival.matchers_for_all_locales("all_endings")
            boxes = self.task.ocr(frame=cv2.resize(counter, (309, 123)), threshold=0.85)
            if any(box.name.replace(" ", "") in terms for box in boxes):
                return "all_endings", 0, 0
        return "open", 1394, 694

    def _exam_step(self, frame, last: str) -> Step | None:
        if page := vision.exam_page(frame):
            if page == "exam_start" and not self._match(frame, "enter_exam", (0.61, 0.87, 0.82, 0.94)):
                return None
            if page == "exam_result" and not self._match(frame, "exit", (0.755, 0.85, 0.89, 0.90)):
                return None
            return page, *EXAM_STEPS[page]
        if last in ("day2", "") and self._match(frame, "unlock_skip", (0.32, 0.4, 0.68, 0.476)):
            return "unlock_skip", 960, 985
        if last in (
            "start_trial",
            "exam_start",
            "skip",
            "skip_yes",
            "skip_seen",
            "battle",
            "exam_result",
            "result",
            "recovered",
            "confirm_team",
            "ending_enter",
            "day2",
        ):
            if vision.exam_arena(frame):
                return "battle", 0, 0
            if self._match(frame, "seen_story", (0.27, 0.44, 0.73, 0.505)) and self._match(
                frame, "confirm", (0.57, 0.58, 0.73, 0.65)
            ):
                return "skip_seen", 1250, 662
            if last == "skip":
                prompts = self.task.lang.skip_dialog.matchers_for_all_locales("skip_story_prompt")
                if (
                    prompts
                    and self.task.ocr(0.27, 0.44, 0.73, 0.505, frame=frame, match=prompts)
                    and self._match(frame, "confirm", (0.57, 0.58, 0.73, 0.65))
                ):
                    return "skip_yes", 1250, 662
            if self.task.find_one(FeatureList.skip_dialog, box=self.task.box_of_screen(0.91, 0, 1, 0.09), frame=frame):
                return "skip", 1825, 45
        return None

    def decide(self, frame, target: int, last: str) -> Step | None:
        if not vision.valid_frame(frame):
            return None
        if last in RECAP_STEPS and (intro := vision.first_recap_action(frame, last)):
            return intro
        # 只有用户从已选好结局的试炼详情页启动时才进行独立挑战。
        if last in ("", "start_trial") and vision.trial_detail(frame):
            if not last and self._match(frame, "enter_exam", (0.764, 0.829, 0.925, 0.918)):
                return "start_trial", 1780, 972
            return None
        if last in ("", "battle", "trial_result") and vision.trial_result(frame):
            if self._match(frame, "leave_trial", (0.76, 0.766, 0.89, 0.811)):
                return "trial_result", *vision.TRIAL_EXIT
            return None
        if page := vision.reward_page(frame):
            return self._reward_step(frame, page, last)
        if last in ("claim_mission", "claim_ending", "close_essence"):
            return self._reward_step(frame, None, last)
        if step := vision.preparation_action(frame):
            return step
        high_score = bool(self.task.config["高分修行"])
        prefer_new = bool(self.task.config["优先解锁新结局"]) and not high_score
        if step := vision.focus_action(frame, 0 if high_score else target, prefer_new):
            return step
        if vision.training_menu(frame):
            return self._training_menu(frame, high_score)
        selected = vision.selected_training(frame)
        if selected is not None:
            return self._training_step(frame, selected, target, last, high_score, prefer_new)
        if vision.training_result(frame):
            return "result", 960, 995
        if vision.rest_result(frame):
            return "recovered", 960, 995
        if day := vision.day_summary(frame):
            return f"day{day}", 960, 990
        if vision.travel_map(frame):
            if (
                self.task.config["优先完成奇遇"]
                and vision.travel_energy(frame)
                and (event := self._travel_target(frame, target))
            ):
                return event
            return "leave_map", 1870, 1005
        if event := vision.encounter_action(frame):
            return event
        if (
            last == "leave_map"
            and self._match(frame, "leave_travel", (0.277, 0.435, 0.72, 0.503))
            and self._match(frame, "confirm", (0.57, 0.58, 0.73, 0.65))
        ):
            return "leave", 1250, 662
        if vision.event_home(frame) and self._match(frame, "title", (0.03, 0.01, 0.27, 0.09)):
            return self._home(frame, prefer_new)
        if vision.close_visible(frame) and self._match(frame, "rest", (0.03, 0.005, 0.18, 0.08)):
            return "close_rest", 1870, 45
        if ending := vision.ending_action(frame, target, allow_replay=not prefer_new, high_score=high_score):
            return ending
        if prefer_new and (ending := vision.ending_action(frame, -1)):
            return ending
        return self._exam_step(frame, last)
