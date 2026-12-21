"""孵化桩补蛋。同一颗蛋的选择和开工逐帧核实，确认空位减少后再选下一颗。"""

import re

from ok import WaitFailedException

from src.data.feature_list import FeatureList
from src.home.hatch import HatchCollector
from src.home.production import count_idle_slots
from src.home.reading import clean
from src.image.home_hatch import Egg, has_card_cost, scroll_position, visible_eggs
from src.interaction.cloud_game import cloud_scroll_budget


class HatchIncubator(HatchCollector):
    MAX_EGG_SCROLLS = 18

    def __init__(self, task, *, include_special: bool = False):
        super().__init__(task)
        self.include_special = include_special
        self.started = 0
        self._occupied_prefix = 0

    def process_building(self) -> None:
        super().process_building()
        # 只有本桩的蛋移到最前面。去掉本桩状态条和不孵的特殊蛋后，之前顺序放入的蛋仍占据列表前部。
        self._occupied_prefix = self.started
        frame, free = self._queue()
        for _ in range(free):
            if not (egg := self._select_next(frame, free)):
                break
            frame, free = self._queue(after_start=free, egg=egg)
            self.started += 1
            self.task.logger.info(f"自动孵蛋：已放入 {self.started} 颗，本桩剩余 {free} 个空位")

    def _queue(self, *, after_start: int | None = None, egg: Egg | None = None):
        """空位连续两帧恰好减少一个才记账。出现消耗弹窗或空位变化后不再点开始。"""
        task = self.task
        ctx = vars(task).get("queue_context")
        previous = None
        retry_at = 0.0
        submitted = False
        prompt = None
        confirmations = 0
        observe_only = False
        for frame in task.loop(10, raise_if_time_out=False):
            if frame is None:
                previous = None
                if prompt:
                    observe_only = True
                continue
            if self.nav.on_building(frame, self.building) and not self._notice_visible(frame):
                free = count_idle_slots(task, frame)
                if (
                    free is not None
                    and free == previous
                    and (after_start is None or (submitted and free == after_start - 1))
                ):
                    if ctx and submitted:
                        ctx.pending_review = ""
                    return frame, free
                if prompt or (after_start is not None and free is not None and free != after_start):
                    observe_only = True
                if (
                    egg is not None
                    and not observe_only
                    and free == previous == after_start
                    and task.active_time() >= retry_at
                    and self._ready(frame, egg)
                ):
                    if task.click(0.82, 0.838, after_sleep=0) is not False:
                        submitted = True
                        if ctx:
                            ctx.pending_review = task.tr("未能确认孵化已开始，已停止放入奇波蛋。")
                    retry_at = task.active_time() + 1.5
                previous = free
            else:
                previous = None
                if submitted and not observe_only:
                    card = self._card_action(frame)
                    if card is None:
                        observe_only = bool(prompt)
                    else:
                        action, text = card
                        confirming = action.name == FeatureList.confirm_button_2
                        if (prompt and text != prompt) or (confirmations and not confirming):
                            observe_only = True
                        elif not confirmations or task.active_time() >= retry_at:
                            prompt = text
                            task.click(action, after_sleep=0.5)
                            if confirming:
                                confirmations += 1
                                retry_at = task.active_time() + 1.5
                                observe_only = confirmations == 2
            task.sleep(0.12)
        if after_start is not None:
            raise WaitFailedException(task.tr("未能确认孵化已开始，已停止放入奇波蛋。"))
        raise WaitFailedException(task.tr("无法确认孵化桩的空位。"))

    def _scroll_eggs(self, position, free, *, top=False):
        attempts = 0
        ticks = 100 if top else -12
        timeout = 5 + cloud_scroll_budget(self.task, ticks, 3)
        for frame in self.task.loop(timeout, raise_if_time_out=False):
            if frame is None or not self.nav.on_building(frame, self.building) or self._notice_visible(frame):
                continue
            if count_idle_slots(self.task, frame) != free:
                continue
            current = scroll_position(frame)
            if current is None:
                continue
            if current <= 3 if top else current > position + 3:
                return frame
            if not top and attempts >= 3:
                return None
            self.task.scroll_relative(0.44, 0.49, ticks, after_sleep=0.4)
            attempts += 1
        raise WaitFailedException(self.task.tr("无法确认孵化桩的空位。"))

    def _select_next(self, frame, free: int) -> Egg | None:
        if (position := scroll_position(frame)) is not None and position > 3:
            frame = self._scroll_eggs(position, free, top=True)
        for page in range(self.MAX_EGG_SCROLLS + 1):
            position = scroll_position(frame)
            eggs = [e for e in visible_eggs(frame) if not e.busy and (self.include_special or not e.special)]
            for egg in eggs[self._occupied_prefix if page == 0 else 0 :]:
                if self._preview(egg, free):
                    return egg
                if page == 0:
                    self._occupied_prefix += 1
            if position is None or page == self.MAX_EGG_SCROLLS:
                break
            frame = self._scroll_eggs(position, free)
            if frame is None:
                break
        return None

    def _matched_text(self, frame, area, key):
        text = clean("".join(b.name for b in self.task.ocr(*area, frame=frame, threshold=0.6)))
        if any(re.search(p, text) for p in self.task.lang.home_production.matchers_for_all_locales(key)):
            return text
        return None

    def _ready(self, frame, egg):
        return (
            any(
                e.selected
                and not e.busy
                and e.x == egg.x
                and abs(e.y - egg.y) < 4
                and e.special == egg.special
                and (self.include_special or not e.special)
                for e in visible_eggs(frame)
            )
            and has_card_cost(frame)
            and self._matched_text(frame, (0.774, 0.811, 0.875, 0.864), "start_hatching") is not None
        )

    def _preview(self, egg: Egg, free: int) -> bool:
        """只在仍能定位到原格时点选，等到右页也显示可开工。"""
        task = self.task
        for frame in task.loop(4, raise_if_time_out=False):
            if frame is None or not self.nav.on_building(frame, self.building) or self._notice_visible(frame):
                continue
            if count_idle_slots(task, frame) != free:
                continue
            current = next((e for e in visible_eggs(frame) if e.x == egg.x and abs(e.y - egg.y) < 4), None)
            if current is None or current.special != egg.special:
                continue
            if current.busy or (current.special and not self.include_special):
                return False
            if not current.selected:
                task.click(current.x / 1920, current.y / 1080, after_sleep=0.35)
            elif not has_card_cost(frame):
                return False
            elif self._ready(frame, egg):
                return True
            task.sleep(0.12)
        raise WaitFailedException(task.tr("未能确认选中的奇波蛋可以孵化。"))

    def _card_action(self, frame):
        """正文可能被卡片图标分成两段。只在新帧同时读到消耗提示和勾选标记时返回确认。"""
        task = self.task
        confirm = task.find_one(
            FeatureList.confirm_button_2, box=task.box_of_screen(0.565, 0.58, 0.61, 0.65), frame=frame
        )
        if not confirm:
            return None
        # 缩放后勾选图标可能低于默认阈值。空框和勾选框轮廓相似，必须比较两者，分数接近时不操作。
        band = task.box_of_screen(0.34, 0.494, 0.49, 0.534)
        checked = task.find_one(FeatureList.dialog_remember_check, box=band, frame=frame, threshold=0.55)
        empty = task.find_one(FeatureList.dialog_remember_uncheck, box=band, frame=frame, threshold=0.55)
        checked_score = checked.confidence if checked else 0
        empty_score = empty.confidence if empty else 0
        if checked_score >= 0.65 and checked_score - empty_score >= 0.1:
            action = confirm
        elif empty_score >= 0.8 and empty_score - checked_score >= 0.1:
            action = empty
        else:
            return None
        text = self._matched_text(frame, (0.27, 0.443, 0.73, 0.502), "hatch_card_prompt")
        return (action, text) if text else None
