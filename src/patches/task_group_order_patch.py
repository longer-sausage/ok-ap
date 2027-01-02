"""为 ok-script 3.0.36 的任务页补上 task_group_order，仅调整分组标签。"""

from collections.abc import Callable
from functools import wraps
from typing import Protocol, cast

from ok.ui.qt.tasks import tasks_page

from src.config import config


class _TasksPageModule(Protocol):
    task_groups: Callable[..., dict]


_original_task_groups = tasks_page.task_groups


@wraps(_original_task_groups)
def _ordered_task_groups(tasks):
    groups = _original_task_groups(tasks)
    return {name: groups[name] for name in config["task_group_order"] if name in groups} | groups


def install_task_group_order_patch() -> None:
    cast(_TasksPageModule, tasks_page).task_groups = _ordered_task_groups
