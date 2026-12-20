"""Bulk editor for one recurring home production member."""

import time
from datetime import timedelta

from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.dialogs import Dialog
from ok.ui.qt.kit.inputs import NumberBox, require_focus_for_wheel
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.table import Table
from PySide6.QtCore import Qt, QTime
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QPlainTextEdit,
    QTableWidgetItem,
    QTimeEdit,
)

from src.account.store import account_key
from src.data.home_orders import ITEM_RECIPES
from src.gui.home_item_grid import backpack_item_names, build_recipe_choices, format_graded_name
from src.home.planning import estimates, inventory_plan, period, release
from src.super_queue.model import Member, Schedule, new_id


class PlannerDialog(Dialog):
    def __init__(self, page, store, member=None):
        self.page = page
        super().__init__(page, page.tr("家园排产"), ok_text=page.tr("确认"), cancel_text=page.tr("取消"), width=900)
        self.store = store
        self.member = member
        self.state = store.read()
        self.matches = account_key(page.plan.account) == self.state.account
        self.names = backpack_item_names(page)
        self.enabled = QCheckBox(page.tr("启用"))
        self.enabled.setChecked(not member or member.enabled)
        self.label = QLineEdit(member.label if member else "")
        self.label.setPlaceholderText(page.tr("备注"))
        self.clock = QTimeEdit(
            QTime.fromString(member.schedule.clock, "HH:mm") if member and member.schedule else QTime(4, 0)
        )
        self.clock.setDisplayFormat("HH:mm")
        require_focus_for_wheel(self.clock)
        self.budget = NumberBox(member.options["budget"] if member else 0, 0, 99999999)
        self.row(
            self.enabled,
            self.label,
            Label(page.tr("每日")),
            self.clock,
            Label(page.tr("绿箭头加产售价上限")),
            self.budget,
        )
        self.body.addWidget(
            Label(
                page.tr("每日保底计入周目标。加产上限为零时关闭，仅在运行时读取工作室售价，不自动出售。"),
                "secondary",
                word_wrap=True,
            )
        )
        self.search = QLineEdit()
        self.search.setPlaceholderText(page.tr("搜索物品"))
        self.search.setClearButtonEnabled(True)
        self.selected = QCheckBox(page.tr("仅看已选"))
        self.preview = Button(page.tr("预览排程"))
        self.row(self.search, self.selected, self.preview)
        targets = member.options["targets"] if member else {}
        inventory = member.options.get("inventory", {}) if member else {}
        keep = member.options.get("keep", {}) if member else {}
        self.items = build_recipe_choices(self.names, self.names, key_transform=str)
        selected = targets.keys() | inventory.keys() | keep.keys()
        self.items.sort(key=lambda c: (c.key not in selected, int(str(c.key)) not in ITEM_RECIPES))
        self.table = Table(len(self.items), 9)
        self.table.setHorizontalHeaderLabels(
            [
                page.tr("道具"),
                page.tr("库存"),
                page.tr("每日保底"),
                page.tr("周目标"),
                page.tr("本周完成"),
                page.tr("补至 / MAX"),
                page.tr("优先级"),
                page.tr("自动前置"),
                page.tr("保留量"),
            ]
        )
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.AllEditTriggers & ~QAbstractItemView.EditTrigger.CurrentChanged
        )
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for i, width in enumerate((58, 74, 68, 74, 98, 66, 76, 68), 1):
            self.table.setColumnWidth(i, width)
        self.table.setMinimumHeight(220)
        self.body.addWidget(self.table, 1)
        cycle = self.state.cycles.get(f"{member.id}/{self.state.account}") if member else None
        slot, _ = Schedule(clock=self.clock.time().toString("HH:mm")).window(time.time(), page.plan.offset)
        day, _ = period(slot, page.plan.offset)
        for row, c in enumerate(self.items):
            key = int(str(c.key))
            daily, weekly = targets.get(c.key, (0, 0))
            goal, rank, expand = inventory.get(c.key, ("", 0, False))
            craftable = key in ITEM_RECIPES
            complete = (
                cycle.completed.get(c.key, 0)
                if cycle and cycle.day >= (day - timedelta(days=day.weekday())).isoformat()
                else 0
            )
            stock = self.state.stock[key] if self.matches and self.state.updated else "—"
            for col, value in enumerate(
                (
                    format_graded_name(c.label, c.grade),
                    stock,
                    daily or "",
                    weekly or "",
                    complete if self.matches and craftable else "—",
                    goal,
                    rank or "",
                    "",
                    keep.get(c.key, ""),
                )
            ):
                cell = QTableWidgetItem(str(value))
                if col != 8 and (not craftable or col not in (2, 3, 5, 6)):
                    cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if col == 7 and craftable:
                    cell.setCheckState(Qt.CheckState.Checked if expand else Qt.CheckState.Unchecked)
                if not craftable and col in (2, 3, 5, 6, 7):
                    cell.setFlags(Qt.ItemFlag.NoItemFlags)
                if not col and c.icon_path:
                    cell.setIcon(QIcon(str(c.icon_path)))
                self.table.setItem(row, col, cell)
        self.body.addWidget(
            Label(
                page.tr(
                    "库存目标填数字或 MAX，同一物品不再填日周量。先补库存再做 MAX，数字小的优先。勾选自动前置可制作缺少的材料，保留量不可消耗。"
                ),
                "secondary",
                word_wrap=True,
            )
        )
        self.summary = QPlainTextEdit()
        self.summary.setReadOnly(True)
        self.summary.setFixedHeight(100)
        self.summary.setPlainText(page.tr("双击数量列填写目标。预览使用上次背包记录，不含实时行情。"))
        self.body.addWidget(self.summary)
        self.search.textChanged.connect(self.filter_rows)
        self.selected.toggled.connect(self.filter_rows)
        self.preview.clicked.connect(self.show_preview)

    def row(self, *widgets):
        layout = QHBoxLayout()
        for w in widgets:
            layout.addWidget(w)
        self.body.addLayout(layout)

    def amounts(self, row):
        return [self.table.model().index(row, c).data().strip() or "0" for c in (2, 3, 5, 6, 8)]

    def filter_rows(self):
        text = self.search.text().strip().casefold()
        for i, c in enumerate(self.items):
            self.table.setRowHidden(
                i, text not in c.label.casefold() or (self.selected.isChecked() and self.amounts(i) == ["0"] * 5)
            )

    def build(self):
        targets = {}
        inventory = {}
        keep = {}
        for i, c in enumerate(self.items):
            daily, weekly, goal, rank, floor = self.amounts(i)
            row = [int(daily), int(weekly)]
            if any(row):
                targets[c.key] = row
            if goal != "0":
                checkbox = self.table.item(i, 7)
                assert checkbox
                inventory[c.key] = [
                    "MAX" if goal.upper() == "MAX" else int(goal),
                    int(rank),
                    checkbox.checkState() == Qt.CheckState.Checked,
                ]
            elif int(rank):
                raise ValueError("Priority needs a target")
            if int(floor):
                keep[c.key] = int(floor)
        options = {"targets": targets, "budget": self.budget.value()}
        if inventory:
            options["inventory"] = inventory
        if keep:
            options["keep"] = keep
        schedule = Schedule(clock=self.clock.time().toString("HH:mm"), grace=86399)
        return Member(
            "planner",
            "home",
            id=self.member.id if self.member else new_id(),
            label=self.label.text().strip(),
            enabled=self.enabled.isChecked(),
            schedule=schedule,
            options=options,
        )

    def validate(self):
        try:
            self.member = self.build()
            return True
        except ValueError:
            self.summary.setPlainText(
                self.page.tr("请检查目标和保留量。填写 0 至 99999 的整数或 MAX，同一物品只能选一种目标。")
            )
            return False

    def show_preview(self):
        if not self.validate():
            return
        state = self.store.read()
        tr = self.page.tr
        if state.account != account_key(self.page.plan.account) or not state.updated or state.stale:
            self.summary.setPlainText(tr("请先为当前账号更新背包库存。"))
            return
        member = self.member
        assert member and member.schedule
        slot, _ = member.schedule.window(time.time(), self.page.plan.offset)
        state.expire(time.time())
        dynamic = member.options.get("inventory") or member.options.get("keep")
        if not release(state, member, slot, self.page.plan.offset) and not dynamic:
            self.summary.setPlainText(tr("本周期已下单，修改将在下次触发时生效。"))
            return
        day, _ = period(slot, self.page.plan.offset)
        plan = inventory_plan(state, member, day) if dynamic else state.schedule()
        rows = [tr("预览排程") + " · " + tr("含终端待办，不含实时行情。工时按配方估算。")]
        for job, start, end in estimates(plan.jobs):
            rows.append(f"{start}–{end} s   {self.names.get(job.item, job.item)} × {job.quantity}")
        for item, n in plan.missing.items():
            rows.append(f"{tr('原材料不足')}   {self.names.get(item, item)} × {n}")
        if len(rows) == 1:
            rows.append(tr("本轮没有可开工的批次。"))
        self.summary.setPlainText("\n".join(rows))
