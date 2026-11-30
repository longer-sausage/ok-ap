"""自动选选项：剧情对话出现分支时，替你点掉。

和「跳剧情」配合使用：那个负责把剧情跳过去/推过去，本任务负责
在出选项的那一刻帮你选，不用你回来点。

判定：屏幕中上部（0.18~0.82 宽 / 0.22~0.66 高）出现两条以上文字，
视为选项列表。

延迟机制（重点）：
    选项出现后先倒计时「选择延迟(秒)」，时间到才点。这样你可以先扫一眼
    选项内容，来不及就让它自己选。想完全自己决定，把延迟设大一点
    （比如 30），相当于只提示不自动点。

风险提示：
    官方说「玩家选择影响故事走向」，所以这里点的是"第几个"，
    不是"最有用的那个"。想按关键词挑，用 PREFER_KEYWORDS。
"""

import re

from ok import Logger, TriggerTask

from src.core.base_game_task import BaseGameTask
from src.icons import Icons

logger = Logger.get_logger(__name__)

# 选项区域：屏幕中上部。对话框在底部，所以这块有字基本就是选项
OPTION_AREA = (0.25, 0.34, 0.75, 0.58)

# 剧情对话框区域（屏幕底部）。只作为「是否在剧情里」的闸门：
# 底部没字就完全不动，避免把大世界的任务追踪、地名、距离当成选项去点。
DIALOG_AREA = (0.10, 0.70, 0.90, 0.95)

# 关键词优先：选项文字里含这些词就优先选它，比序号更聪明
# 留空则完全按「选第几个」走
PREFER_KEYWORDS = ()

# 选项文字的长度范围。太短/太长基本都不是对话分支
MIN_TEXT_LEN = 1
MAX_TEXT_LEN = 16

# 明显不是选项的文本：纯数字、距离、等级、百分比
_JUNK_RE = re.compile(r"^[\s\d\.]*(m|km|Lv\.?\s*\d*|%)?$", re.IGNORECASE)


class AutoDialogTask(BaseGameTask, TriggerTask):
    """自动选选项：出现对话分支时，倒计时结束后替你点。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "自动选选项"
        self.description = (
            "剧情出现分支选项时，等「选择延迟」秒后自动点掉；"
            "可指定选第几个，也可用关键词优先"
        )
        self.icon = Icons.Trigger

        # 保留 TriggerTask 的 _enabled，否则配置加载时会丢弃已保存的开关。
        self.default_config.update({
            "选择延迟(秒)": 3.0,
            "选第几个": 1,
            "_最少选项数": 2,
        })

        self._last_texts = ()
        self._picked_texts = ()
        self._pending_since = 0.0

    def _cfg(self, key):
        cfg = self.config if self.config else self.default_config
        return cfg.get(key, self.default_config.get(key))

    def _in_dialog(self):
        """底部是否有对话框文字。粗判当前是否处于剧情对话中。"""
        try:
            return bool(self.ocr(*DIALOG_AREA))
        except Exception:
            return False

    def _find_options(self):
        """返回选项文字框列表。

        OCR 失败时返回 None，与「成功识别但没有文字」（返回 []）区分开：
        前者不能当作选项消失，否则会把已点记录清掉，恢复后重复点击同一组。
        """
        try:
            boxes = self.ocr(*OPTION_AREA)
        except Exception as e:
            logger.debug(f"自动选选项：OCR 失败 {e}")
            return None
        if not boxes:
            return []
        kept = []
        for box in boxes:
            text = (getattr(box, "name", "") or "").strip()
            if not (MIN_TEXT_LEN <= len(text) <= MAX_TEXT_LEN):
                continue
            if _JUNK_RE.match(text):
                continue
            kept.append(box)
        return sorted(kept, key=lambda b: (b.y, b.x))

    def _pick(self, boxes):
        """按关键词优先，其次按序号。"""
        if PREFER_KEYWORDS:
            for kw in PREFER_KEYWORDS:
                for box in boxes:
                    text = getattr(box, "name", "") or ""
                    if kw in text:
                        return box, f"关键词「{kw}」"
        try:
            idx = int(self._cfg("选第几个")) - 1
        except (TypeError, ValueError):
            idx = 0
        idx = max(0, min(idx, len(boxes) - 1))
        return boxes[idx], f"第 {idx + 1} 个"

    def run(self):
        try:
            min_opts = int(self._cfg("_最少选项数"))
        except (TypeError, ValueError):
            min_opts = 2

        # 前置闸门：不在剧情对话中就直接退出，状态清零。
        # 大世界里底部是空的，这一步能挡掉绝大多数误判。
        if not self._in_dialog():
            self._last_texts = ()
            self._picked_texts = ()
            self._pending_since = 0.0
            return

        boxes = self._find_options()
        if boxes is None:
            # OCR 异常：本轮不做任何判断，保留全部状态，等下一帧
            return
        if not boxes:
            # 一个字都没认出来：确认没有选项了，状态归零，等下一组。
            # _picked_texts 也要清：否则下一组文字完全相同（例如循环询问「是/否」）
            # 时会被误判成"已点过"而永远跳过。
            self._last_texts = ()
            self._picked_texts = ()
            self._pending_since = 0.0
            return

        if len(boxes) < min_opts:
            # 认出了文字但不足「最少选项数」：多半是 OCR 漏字（短词、低对比度）。
            # 不能当成选项消失，否则记录被清掉、下一轮识别恢复后会重复点同一组。
            return

        now = self.active_time()
        texts = tuple((getattr(b, "name", "") or "") for b in boxes)

        try:
            delay = float(self._cfg("选择延迟(秒)"))
        except (TypeError, ValueError):
            delay = 3.0

        # 新出现的一组选项：重新倒计时。
        if texts != self._last_texts:
            self._last_texts = texts
            self._pending_since = now
            # 只有出现「上次点击那组里没有的文字」才算真的换组。
            # 否则只是 OCR 漏字造成的集合变化（三项→两项→三项），
            # 无条件清记录会让同一组被反复点击。
            if self._picked_texts and not set(texts) <= set(self._picked_texts):
                self._picked_texts = ()
            logger.info(f"自动选选项：检测到 {len(texts)} 项，{delay:g} 秒后自动选")
            if delay > 0:
                return

        # 倒计时未到
        if now - self._pending_since < delay:
            return

        # 这组（或它的子集，可能是 OCR 漏字）已经点过了，别重复
        if self._picked_texts and set(texts) <= set(self._picked_texts):
            return

        target, why = self._pick(boxes)
        label = getattr(target, "name", "") or ""
        logger.info(f"自动选选项：选「{label}」（{why}）")
        self.click(target)
        self._picked_texts = texts
