"""孵化桩补蛋。同一颗蛋的选择和开工逐帧核实，确认空位减少后再选下一颗。"""

import re
from functools import partial

import cv2
from ok import Box, WaitFailedException

from src.data.feature_list import FeatureList
from src.home.hatch import HatchCollector
from src.home.production import IDLE_SLOT_BOX, QUEUE_CAPACITY, count_idle_slots
from src.home.reading import clean
from src.image.home_buildings import matches_building_detail
from src.image.home_hatch import Egg, has_card_cost, scroll_position, visible_eggs
from src.image.home_items import crop
from src.image.stability import changed_pixel_ratio, stability_sample
from src.interaction.cloud_game import cloud_scroll_budget

_EGG_BOOK_BOX = (0.268, 0.156, 0.630, 0.870)


def _join_prompt_boxes(boxes) -> str:
    """按阅读顺序拼接弹窗文本，忽略夹在文中的低置信度星结卡图标噪点，并去除横向重叠框的重复字。"""
    if not boxes:
        return ""
    if any(b.width <= 1 or b.height <= 1 for b in boxes):
        return clean("".join(b.name for b in boxes))

    def overlaps_y(a: Box, b: Box) -> bool:
        return min(a.y + a.height, b.y + b.height) > max(a.y, b.y)

    kept: list[Box] = []
    for box in boxes:
        text = clean(box.name)
        if len(text) <= 1 and box.confidence < 0.85:
            cx = box.x + box.width / 2
            left_boxes = [
                other for other in boxes if other is not box and overlaps_y(other, box) and other.x + other.width <= cx
            ]
            right_boxes = [other for other in boxes if other is not box and overlaps_y(other, box) and other.x >= cx]
            if left_boxes and right_boxes:
                left_neighbor = max(left_boxes, key=lambda item: item.x + item.width)
                right_neighbor = min(right_boxes, key=lambda item: item.x)
                # 只忽略夹在普通正文之间的图标噪点，绝不删掉可能紧邻乘号或数字的数量位。
                if not re.search(r"[*×xX0-9]$", clean(left_neighbor.name)) and not re.match(
                    r"^[0-9]", clean(right_neighbor.name)
                ):
                    continue
        kept.append(box)
    if not kept:
        return ""

    lines: list[list[Box]] = []
    for box in sorted(kept, key=lambda item: (item.y + item.height / 2, item.x)):
        cy = box.y + box.height / 2
        for line in lines:
            ref = line[0]
            ref_cy = ref.y + ref.height / 2
            if abs(cy - ref_cy) <= 0.5 * max(ref.height, box.height):
                line.append(box)
                break
        else:
            lines.append([box])

    parts: list[str] = []
    for line in lines:
        line.sort(key=lambda item: item.x)
        merged = ""
        prev: Box | None = None
        for box in line:
            piece = clean(box.name)
            if not piece:
                continue
            if prev is not None and merged:
                overlap_px = (prev.x + prev.width) - box.x
                char_w = box.width / max(len(piece), 1)
                if overlap_px > 0.35 * char_w:
                    max_dup = min(len(merged), len(piece), max(1, round(overlap_px / char_w)))
                    for count in range(max_dup, 0, -1):
                        head = piece[:count]
                        if merged.endswith(head) and not any(ch.isdigit() or ch in "*×xX" for ch in head):
                            piece = piece[count:]
                            break
            merged += piece
            prev = box
        parts.append(merged)
    return "".join(parts)


class _EggPreviewTimeout(WaitFailedException):
    """仅用于未提交孵化操作的选蛋预览超时。"""


class HatchIncubator(HatchCollector):
    MAX_EGG_SCROLLS = 18
    SETTLE_MAX_RATIO = 0.02

    def __init__(self, task, *, include_special: bool = False):
        super().__init__(task)
        self.include_special = include_special
        self.started = 0
        self._occupied_prefix = 0

    def _on_station(self, frame) -> bool:
        return self._queue_settled(frame) and matches_building_detail(frame, self.building)

    def _frames(self, time_out: float):
        """正常沿用原超时；遇到危机讨伐通知遮挡时在总上限内等待通知消失后重新计时。"""
        grace = self.nav.NOTICE_GRACE_SECONDS
        used_grace = 0.0
        while True:
            yielded = 0
            saw_notice = False
            notice_start = None
            for frame in self.task.loop(time_out, raise_if_time_out=False):
                yielded += 1
                if frame is not None and self._notice_visible(frame):
                    if notice_start is None:
                        notice_start = self.task.active_time()
                    saw_notice = True
                    yield frame
                    self.task.sleep(0.2)
                    continue
                if notice_start is not None:
                    used_grace += max(0.0, self.task.active_time() - notice_start)
                    notice_start = None
                yield frame
            if notice_start is not None:
                used_grace += max(0.0, self.task.active_time() - notice_start)
            if not yielded or not saw_notice or used_grace >= grace:
                return

    @staticmethod
    def _shelf_snapshot(frame, *, require_eggs: bool = False):
        eggs = tuple(visible_eggs(frame))
        scroll = scroll_position(frame)
        # 刚开工或收蛋重排时会短暂出现空白书页，不能作为稳态画面。
        if not eggs and (scroll is not None or require_eggs):
            return None
        book = stability_sample(crop(frame, *_EGG_BOOK_BOX))
        slots = stability_sample(crop(frame, *IDLE_SLOT_BOX))
        return eggs, scroll, book, slots

    def _shelf_settled(self, previous, current) -> bool:
        if previous is None or current is None:
            return False
        prev_eggs, prev_scroll, prev_book, prev_slots = previous
        eggs, scroll, book, slots = current
        return (
            eggs == prev_eggs
            and scroll == prev_scroll
            and changed_pixel_ratio(prev_book, book) < self.SETTLE_MAX_RATIO
            and changed_pixel_ratio(prev_slots, slots) < self.SETTLE_MAX_RATIO
        )

    def process_building(self) -> None:
        super().process_building()
        # 只有本桩的蛋移到最前面。去掉本桩状态条和不孵的特殊蛋后，之前顺序放入的蛋仍占据列表前部。
        self._occupied_prefix = self.started
        frame, free = self._queue(min_free=self.claimed) if self.claimed else self._queue()
        for _ in range(free):
            if not (egg := self._select_next(frame, free)):
                break
            frame, free = self._queue(after_start=free, egg=egg)
            self.started += 1
            self.task.logger.info(f"自动孵蛋：已放入 {self.started} 颗，本桩剩余 {free} 个空位")

    def _queue(
        self,
        *,
        after_start: int | None = None,
        egg: Egg | None = None,
        min_free: int = 0,
        require_eggs: bool = False,
    ):
        """空位连续两帧恰好减少一个才记账，待蛋架与空位停稳后再返回。出现消耗弹窗或空位变化后不再点开始。"""
        task = self.task
        ctx = vars(task).get("queue_context")
        previous = None
        prev_shelf = None
        confirmed_start = False
        submitted = False
        dialog_seen = False
        prompt = None
        prompt_mismatch = 0
        confirmations = 0
        start_at = check_at = confirm_at = 0.0
        observe_only = False
        for frame in self._frames(10):
            if frame is None:
                previous = None
                prev_shelf = None
                prompt_mismatch = 0
                if dialog_seen and (confirmations or observe_only):
                    observe_only = True
                continue
            if task.is_loading_screen(frame) or self._notice_visible(frame):
                previous = None
                prev_shelf = None
                prompt_mismatch = 0
                if dialog_seen:
                    observe_only = True
                continue

            # 弹窗淡出时可能同时看见队列。空位变化立即停止输入，等弹窗消失后再核实结果。
            free = count_idle_slots(task, frame) if self._on_station(frame) else None
            if after_start is not None and free is not None and free != after_start:
                observe_only = True
            dialog = self._card_dialog(frame) if submitted else None
            if dialog is not None:
                dialog_seen = True
                previous = None
                prev_shelf = None
                if observe_only:
                    continue
                # 首次确认前，空帧、漏检、正文不可读、勾选未知或单帧正文不一致只跳过当前帧。
                action, text = dialog
                confirming = action is not None and action.name == FeatureList.confirm_button_2
                if text is None:
                    prompt_mismatch = 0
                    if confirmations:
                        observe_only = True
                    continue
                if prompt is None:
                    prompt = text
                if text != prompt:
                    if confirmations:
                        observe_only = True
                    else:
                        prompt_mismatch += 1
                        if prompt_mismatch >= 2:
                            observe_only = True
                    continue
                prompt_mismatch = 0
                if confirmations and not confirming:
                    observe_only = True
                    continue
                if action is None:
                    continue
                if confirming and task.active_time() >= confirm_at:
                    if task.click(action, after_sleep=0) is not False:
                        confirmations += 1
                        observe_only = confirmations == 2
                    confirm_at = task.active_time() + 1.5
                elif not confirming and task.active_time() >= check_at:
                    task.click(action, after_sleep=0)
                    check_at = task.active_time() + 0.5
                continue

            if dialog_seen:
                prompt_mismatch = 0
                if confirmations or observe_only:
                    observe_only = True
            if free is None:
                previous = None
                prev_shelf = None
                task.sleep(0.12)
                continue
            if after_start is None:
                if free < min_free:
                    previous = None
                    prev_shelf = None
                    task.sleep(0.12)
                    continue
                shelf = self._shelf_snapshot(frame, require_eggs=require_eggs)
                if shelf is None:
                    previous = None
                    prev_shelf = None
                    task.sleep(0.12)
                    continue
                if free == previous and self._shelf_settled(prev_shelf, shelf):
                    return frame, free
                previous = free
                prev_shelf = shelf
                task.sleep(0.12)
                continue
            if submitted and free == after_start - 1:
                shelf = self._shelf_snapshot(frame) if free > 0 else None
                if free == previous:
                    confirmed_start = True
                    if ctx:
                        ctx.pending_review = ""
                    if free == 0 or self._shelf_settled(prev_shelf, shelf):
                        return frame, free
                previous = free
                prev_shelf = shelf
                task.sleep(0.12)
                continue
            prev_shelf = None
            if (
                free == previous
                and egg is not None
                and not dialog_seen
                and free == after_start
                and not observe_only
                and task.active_time() >= start_at
                and self._ready(frame, egg)
            ):
                if task.click(0.82, 0.838, after_sleep=0) is not False:
                    submitted = True
                    if ctx:
                        ctx.pending_review = task.tr("未能确认孵化已开始，已停止放入奇波蛋。")
                start_at = task.active_time() + 1.5
                continue
            previous = free
            task.sleep(0.12)
        if after_start is not None and not confirmed_start:
            raise WaitFailedException(task.tr("未能确认孵化已开始，已停止放入奇波蛋。"))
        raise WaitFailedException(task.tr("无法确认孵化桩的空位。"))

    def _scroll_eggs(self, position, free, *, top=False):
        attempts = 0
        ticks = 100 if top else -12
        timeout = 5 + cloud_scroll_budget(self.task, ticks, 3)
        for frame in self._frames(timeout):
            if frame is None or not self._on_station(frame) or self._notice_visible(frame):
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
        # 领完最后一颗或刚开工刷新时，左侧空位可能先于蛋架稳定。只在尚未提交时重新读一次列表。
        prefix = self._occupied_prefix
        if not visible_eggs(frame) and free < QUEUE_CAPACITY:
            frame, current_free = self._queue(min_free=free, require_eggs=True)
            if current_free != free:
                raise _EggPreviewTimeout(self.task.tr("未能确认选中的奇波蛋可以孵化。"))
        try:
            return self._scan_eggs(frame, free)
        except _EggPreviewTimeout:
            self.task.logger.warning("自动孵蛋：选蛋预览超时，重新核对空位和蛋架一次")
            fresh, current_free = self._queue()
            if current_free != free:
                raise
            self._occupied_prefix = prefix
            return self._scan_eggs(fresh, free)

    def _scan_eggs(self, frame, free: int) -> Egg | None:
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

    def _matched_text(self, frame, area, key, *, prompt: bool = False):
        boxes = self.task.ocr(*area, frame=frame, threshold=0.6)
        text = _join_prompt_boxes(boxes) if prompt else clean("".join(b.name for b in boxes))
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
        for frame in self._frames(4):
            if frame is None or not self._on_station(frame) or self._notice_visible(frame):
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
        task.logger.warning(f"自动孵蛋：预览超时，目标格 ({egg.x}, {egg.y})，特殊标志 {egg.special}，空位 {free}")
        raise _EggPreviewTimeout(task.tr("未能确认选中的奇波蛋可以孵化。"))

    def _card_dialog(self, frame) -> tuple[Box | None, str | None] | None:
        """没有弹窗返回 None。弹窗可见时分别返回本帧允许的操作和已核对的消耗正文。"""
        task = self.task
        confirm = task.find_one(
            FeatureList.confirm_button_2, box=task.box_of_screen(0.565, 0.58, 0.61, 0.65), frame=frame
        )
        if not confirm:
            return None
        # 日文问句会换行，勾选框也随之下移。正文还可能被卡片图标分成两段。
        text = self._matched_text(frame, (0.27, 0.443, 0.73, 0.502), "hatch_card_prompt", prompt=True)
        if not text:
            return None, None
        band = task.box_of_screen(0.34, 0.494, 0.49, 0.55)
        checked = self._remember_icon(frame, band, FeatureList.dialog_remember_check)
        empty = self._remember_icon(frame, band, FeatureList.dialog_remember_uncheck)
        checked_score = checked.confidence if checked else 0
        empty_score = empty.confidence if empty else 0
        if checked_score >= 0.65 and checked_score - empty_score >= 0.1:
            action = confirm
        elif empty_score >= 0.8 and empty_score - checked_score >= 0.1:
            action = empty
        else:
            action = None
        return action, text

    def _remember_icon(self, frame, band: Box, feature: FeatureList) -> Box | None:
        best = self.task.find_one(feature, box=band, frame=frame, threshold=0.55)
        # 1080p 的勾选图标也只有约 18 像素。相邻像素取均值可补偿半像素偏移和高频噪声。
        if frame.shape[0] <= 1080:
            for kernel in ((2, 1), (1, 2), (2, 2)):
                match = self.task.find_one(
                    feature, box=band, frame=frame, threshold=0.55, frame_processor=partial(cv2.blur, ksize=kernel)
                )
                if match and (not best or match.confidence > best.confidence):
                    best = match
        return best
