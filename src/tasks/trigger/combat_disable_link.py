"""自动冲刺与自动战斗之间的轻量联动，避免两个任务互相 import。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from src.tasks.trigger.auto_combat_task import AutoCombatTask

_disable_callback: Callable[[], None] | None = None


def register_combat_task(task: AutoCombatTask | None) -> None:
    """自动战斗任务在创建/销毁时登记自己，供联动关闭使用。"""
    global _disable_callback
    _disable_callback = task.force_disable if task is not None else None


def disable_combat_on_sprint() -> None:
    """长按 Shift 开始连续闪避时调用，彻底关闭自动战斗。"""
    if _disable_callback is not None:
        _disable_callback()
