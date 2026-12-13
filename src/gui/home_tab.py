"""Native production dashboard. The UI never controls the game directly."""

import time
from pathlib import Path
from typing import cast
from uuid import uuid4

from ok import Icon
from ok.device.capture_methods.windows_graphics import WindowsGraphicsCaptureMethod
from ok.device.DeviceManager import DeviceManager
from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.dialogs import Dialog
from ok.ui.qt.kit.inputs import ComboBox, require_focus_for_wheel
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.tasks.tasks_page import start_pending, start_task, stop_task
from ok.ui.qt.widget.CustomTab import CustomTab
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QProgressBar,
    QSpinBox,
    QWidget,
)

from src.core.game_window import ManualCaptureError, capture_manual_frame
from src.tasks.home_orders import locations, plan_file, production, recipe_book, supplies
from src.tasks.home_orders.priority import stage
from src.tasks.onetime.home_hub_task import HomeHubTask
from src.tasks.onetime.home_recipe_task import HomeRecipeTask
from src.tasks.onetime.home_scan_task import HomeScanTask


class HomeTab(CustomTab):
    name = "家园中枢"
    icon = Icon.GAME
    add_after_default_tabs = False

    def __init__(self):
        super().__init__()
        self.stock_request = None
        self.pending_supply = None
        self.stock_preview = None
        self.editing = False
        self.saved_config = None
        self.pending_scan = None
        self.file_notice = ""
        self.inputs = {}
        self.cells = {}
        self.targets = {}
        self.allocations = {}
        self.inputs_scope = None
        self.quantities = {}
        self.page = 0
        self.visible_keys = []
        self.widgets = []
        self.book = {}
        self.saved = None
        self.items = []
        self.facility_names = []
        bar = QHBoxLayout()
        bar.addWidget(Label(self.tr("家园中枢"), "title"))
        self.summary = Label("", "secondary")
        self.scan = Button(self.tr("扫描设施"))
        bar.addWidget(self.summary, 1)
        bar.addWidget(self.scan)
        self.scan_recipes = Button(self.tr("扫描配方"))
        bar.addWidget(self.scan_recipes)
        self.addLayout(bar)
        self.add_widget(
            Label(self.tr("自动前往家园。调整设施后请重新扫描，解锁新配方后请扫描配方。"), "secondary", word_wrap=True)
        )
        files = QHBoxLayout()
        self.save = Button(self.tr("保存计划"), variant="primary")
        self.load = Button(self.tr("载入已保存计划"))
        self.import_plan = Button(self.tr("导入计划"))
        self.export_plan = Button(self.tr("导出计划"))
        self.file_state = Label("", "secondary", word_wrap=True)
        for button in (self.save, self.load, self.import_plan, self.export_plan):
            files.addWidget(button)
        files.addWidget(self.file_state, 1)
        self.addLayout(files)
        materials = QHBoxLayout()
        self.auto_supply = QCheckBox(self.tr("自动补半成品（实验功能）"))
        self.calculate = Button(self.tr("核算库存"))
        self.stock_summary = Label("", "secondary", word_wrap=True)
        materials.addWidget(self.auto_supply)
        materials.addWidget(self.calculate)
        materials.addWidget(self.stock_summary, 1)
        self.addLayout(materials)
        self.auto_supply.toggled.connect(self.changed)
        self.calculate.clicked.connect(lambda: self.launch(False, stock=True))
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        self.add_widget(self.progress)
        self.status = Label("", "strong", word_wrap=True)
        self.add_widget(self.status)
        self.preview_result = Label("", "secondary", word_wrap=True)
        self.add_widget(
            Label(
                self.tr("保存后可检查或生产。检查只读单份原料与空位；生产会领取成品并消耗当前所选材料。"),
                "secondary",
                word_wrap=True,
            )
        )
        actions = QHBoxLayout()
        self.new = Button(self.tr("新建计划"))
        self.cancel = Button(self.tr("取消"))
        self.stop = Button(self.tr("停止"))
        self.run = Button(self.tr("领取并生产"), variant="primary")
        self.preview = Button(self.tr("检查可制作项（不消耗）"))
        self.preview.setToolTip(self.tr("只检查配方、原料和空位，不领取或排产。"))
        self.resolve = Button(self.tr("核对提交"))
        self.archive = Button(self.tr("结束计划"))
        actions.addWidget(self.new)
        actions.addWidget(self.cancel)
        actions.addWidget(self.archive)
        actions.addWidget(self.resolve)
        actions.addStretch()
        self.delay = QDoubleSpinBox()
        self.delay.setRange(0, 10)
        self.delay.setDecimals(1)
        self.delay.setSingleStep(0.5)
        self.delay.setSpecialValueText(self.tr("自动"))
        self.delay.setToolTip(self.tr("自动按队列回执调整等待时间，也可手动设置最短间隔。"))
        require_focus_for_wheel(self.delay)
        actions.addWidget(Label(self.tr("生产后等待（秒）"), "secondary"))
        actions.addWidget(self.delay)
        actions.addWidget(self.preview)
        actions.addWidget(self.stop)
        actions.addWidget(self.run)
        self.addLayout(actions)
        self.add_widget(self.preview_result)
        filters = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText(self.tr("搜索配方或设施"))
        self.facility = ComboBox()
        self.facility.addItem(self.tr("全部设施"), "")
        self.selected = QCheckBox(self.tr("仅看已选"))
        filters.addWidget(self.search, 1)
        filters.addWidget(self.facility)
        filters.addWidget(self.selected)
        self.addLayout(filters)
        panel = QWidget()
        grid = QGridLayout(panel)
        grid.setVerticalSpacing(7)
        grid.setHorizontalSpacing(16)
        for i, title in enumerate(
            (self.tr("设施"), self.tr("配方"), self.tr("目标数量"), self.tr("已排产"), self.tr("待排产"))
        ):
            grid.addWidget(Label(title, "secondary"), 0, i)
        for i in range(1, 11):
            name, recipe = Label(), Label("", "strong")
            grid.addWidget(name, i, 0)
            grid.addWidget(recipe, i, 1)
            count = QSpinBox()
            require_focus_for_wheel(count)
            count.setRange(0, 9999)
            count.setMinimumWidth(94)
            count.valueChanged.connect(lambda n, index=i - 1: self.quantity_changed(index, n))
            target = Label("", "mono")
            grid.addWidget(count, i, 2)
            grid.addWidget(target, i, 2)
            done, left, allocation = Label("", "mono"), Label("", "mono"), Label("", "secondary", word_wrap=True)
            for col, widget in enumerate((done, left, allocation), 3):
                grid.addWidget(widget, i, col)
            self.widgets.append((name, recipe, count, target, done, left, allocation))
        self.empty = Label(self.tr("没有匹配的配方"), "secondary")
        grid.addWidget(self.empty, 11, 0, 1, 6)
        grid.addWidget(Label(self.tr("队列分配"), "secondary"), 0, 5)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 2)
        grid.setColumnStretch(2, 1)
        grid.setColumnStretch(5, 2)
        grid.setColumnStretch(3, 1)
        grid.setColumnStretch(4, 1)
        self.add_card(self.tr("生产计划"), panel)
        pages = QHBoxLayout()
        self.first = Button(self.tr("上一页"))
        self.next_page = Button(self.tr("下一页"))
        self.counter = Label("", "secondary")
        self.selection_count = Label("", "secondary")
        pages.addWidget(self.selection_count)
        pages.addStretch()
        self.daily = QCheckBox(self.tr("每日数量 × 7 天"))
        self.daily.setToolTip(self.tr("首次排产当天开始，欠量随下次执行补排。导出仅含每日目标。"))
        pages.addWidget(self.daily)
        self.queue_limit = QSpinBox()
        self.queue_limit.setRange(0, 9999)
        require_focus_for_wheel(self.queue_limit)
        pages.addWidget(Label(self.tr("单队列上限（0 为自动）"), "secondary"))
        pages.addWidget(self.queue_limit)
        pages.addWidget(self.first)
        pages.addWidget(self.counter)
        pages.addWidget(self.next_page)
        self.addLayout(pages)
        self.new.clicked.connect(lambda: self.edit(True))
        self.save.clicked.connect(lambda: self.transfer("save"))
        self.load.clicked.connect(lambda: self.transfer("load"))
        self.import_plan.clicked.connect(lambda: self.transfer("import"))
        self.export_plan.clicked.connect(lambda: self.transfer("export"))
        self.daily.toggled.connect(self.limit_changed)
        self.queue_limit.valueChanged.connect(self.limit_changed)
        self.cancel.clicked.connect(lambda: self.edit(False))
        self.scan.clicked.connect(lambda: self.launch(True))
        self.run.clicked.connect(lambda: self.launch(False))
        self.preview.clicked.connect(lambda: self.launch(False, preview=True))
        self.resolve.clicked.connect(lambda: self.review(True))
        self.archive.clicked.connect(lambda: self.review(False))
        self.stop.clicked.connect(self.halt)
        self.scan_recipes.clicked.connect(lambda: self.launch(True, recipes=True))
        self.first.clicked.connect(lambda: self.browse(self.page - 1))
        self.next_page.clicked.connect(lambda: self.browse(self.page + 1))
        self.facility.currentIndexChanged.connect(lambda: self.browse(0))
        self.search.textChanged.connect(lambda: self.browse(0))
        self.selected.toggled.connect(lambda: self.browse(0))
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(750)
        self.refresh()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
        self.timer.start()

    def edit(self, enabled):
        self.editing = enabled
        self.auto_supply.setChecked(False)
        self.saved_config = None
        self.daily.setChecked(False)
        self.queue_limit.setValue(0)
        self.preview_result.clear()
        self.page = 0
        self.quantities.clear()
        self.reset_filters()
        self.changed()

    def limit_changed(self):
        if self.editing or not self.saved:
            self.changed()

    def transfer(self, action):
        scope = self.inputs_scope
        path = plan_file.path_for(scope)
        button = {"save": self.save, "load": self.load, "import": self.import_plan, "export": self.export_plan}[action]
        if action in ("import", "export"):
            choose = QFileDialog.getOpenFileName if action == "import" else QFileDialog.getSaveFileName
            filters = "CSV / JSON (*.csv *.json)" if action == "import" else "CSV (*.csv);;JSON (*.json)"
            filename, selected_filter = choose(self, button.text(), "" if action == "import" else "home-plan", filters)
            if not filename:
                return
            path = Path(filename)
            if action == "export" and not path.suffix:
                path = path.with_suffix(".json" if selected_filter.startswith("JSON") else ".csv")
                if path.exists():
                    self.popup(self.tr("导出计划"), str(path))
                    return
        self.refresh()
        if scope != self.inputs_scope or not button.isEnabled():
            return
        try:
            if action in ("load", "import"):
                values, limit, daily = plan_file.load_schedule(path, self.book)
                self.edit(True)
                self.quantities = values
                self.daily.setChecked(daily)
                self.queue_limit.setValue(limit)
                self.selected.setChecked(True)
                if action == "load":
                    self.saved_config = (values.copy(), limit, daily)
                else:
                    self.file_notice = self.tr("导入后请先保存")
            else:
                if action == "export" and (
                    path.suffix.lower() not in (".json", ".csv")
                    or path.resolve().is_relative_to(self.path.parent.resolve())
                ):
                    raise ValueError("Protected home storage")
                limit = self.queue_limit.value()
                credits = None
                if action == "export" and self.saved and not self.editing and not self.daily.isChecked():
                    credits = {row["order"]: row["executed"] for row in self.saved["orders"]}
                values = self.quantities
                if self.saved and not self.editing and self.saved.get("generated"):
                    values = {k: v for k, v in values.items() if k not in self.saved["generated"]}
                    if credits:
                        credits = {k: credits[k] for k in values}
                book = self.book.copy()
                if action == "export" and self.saved and not self.editing:
                    for row in self.saved["orders"]:
                        key = row["order"]
                        if key in values and key not in production.PRODUCTS and not row["remaining"]:
                            book.setdefault(key, {"facility": row["facility"], "name": row["recipe"]})
                plan_file.save(path, values, limit, book, executed=credits, daily=self.daily.isChecked())
                if action == "save":
                    self.saved_config = (self.quantities.copy(), limit, self.daily.isChecked())
                    self.file_notice = ""
                else:
                    self.file_notice = self.tr("已导出")
        except (ValueError, OSError) as exc:
            self.popup(self.tr("计划文件无效或配方未收录，请检查文件并扫描配方。"), str(exc))
        self.refresh()

    def popup(self, title, message):
        dialog = Dialog(self, title, message, ok_text=self.tr("确认"), scroll_message=True)
        dialog.cancel_button.hide()
        dialog.accepted.connect(dialog.deleteLater)
        dialog.rejected.connect(dialog.deleteLater)
        dialog.open()

    def reset_filters(self):
        for field in (self.search, self.facility, self.selected):
            field.blockSignals(True)
        self.search.clear()
        self.facility.setCurrentIndex(0)
        self.selected.setChecked(False)
        for field in (self.search, self.facility, self.selected):
            field.blockSignals(False)

    def quantity_changed(self, index, n):
        if index >= len(self.visible_keys):
            return
        key = self.visible_keys[index]
        if n:
            self.quantities[key] = n
        else:
            self.quantities.pop(key, None)
        self.changed()

    def browse(self, page):
        self.page = max(0, page)
        self.refresh()

    def render_rows(self, products, rows, editable, locked):
        facilities = list(dict.fromkeys(f for f, _ in products.values()))
        if facilities != self.facility_names:
            current = self.facility.currentData()
            self.facility_names = facilities
            self.facility.blockSignals(True)
            self.facility.clear()
            self.facility.addItem(self.tr("全部设施"), "")
            for name in facilities:
                self.facility.addItem(name, name)
            self.facility.setCurrentIndex(max(0, self.facility.findData(current)))
            self.facility.blockSignals(False)
        text = self.search.text().strip().casefold()
        facility = self.facility.currentData()
        keys = [
            k
            for k, (f, r) in products.items()
            if (not facility or facility == f)
            and text in (f + " " + r).casefold()
            and (not self.selected.isChecked() or k in self.quantities)
        ]
        size = len(self.widgets)
        pages = max(1, (len(keys) + size - 1) // size)
        self.page = min(self.page, pages - 1)
        self.visible_keys = keys[self.page * size : (self.page + 1) * size]
        self.counter.setText(f"{self.page + 1} / {pages}")
        self.selection_count.setText(f"{self.tr('已选')}   {len(self.quantities)} / {len(products)}")
        self.first.setEnabled(self.page > 0)
        self.next_page.setEnabled(self.page + 1 < pages)
        self.empty.setVisible(not keys)
        self.inputs.clear()
        self.cells.clear()
        self.allocations.clear()
        self.targets.clear()
        for index, group in enumerate(self.widgets):
            if index >= len(self.visible_keys):
                for widget in group:
                    widget.hide()
                continue
            key = self.visible_keys[index]
            name, recipe, count, target, done, left, allocation = group
            for widget in (name, recipe, done, left, allocation):
                widget.show()
            name.setText(products[key][0])
            recipe.setText(products[key][1])
            amount = self.quantities.get(key, 0)
            row = rows.get(key, {})
            count.setAccessibleName(products[key][1])
            count.setVisible(editable)
            count.setEnabled(editable and not locked)
            if count.value() != amount:
                count.blockSignals(True)
                count.setValue(amount)
                count.blockSignals(False)
            target.setVisible(not editable)
            amount = row.get("target", amount)
            target.setText(str(amount))
            executed = row.get("executed", 0)
            done.setText(str(executed))
            left.setText(str(amount - executed))
            left.setToolTip(
                self.tr("今日待排（含补排）") + f" {production.due(self.saved, row)}" if "daily_target" in row else ""
            )
            receipts = row.get("facilities", [])
            recent = "    ".join(f"#{e['station']} × {e.get('executed', '?')}" for e in receipts[-3:])
            allocation.setText(("…    " if len(receipts) > 3 else "") + (recent or "—"))
            self.inputs[key] = count
            self.targets[key] = target
            self.cells[key] = [done, left]
            self.allocations[key] = allocation

    def changed(self):
        self.file_notice = ""
        self.stock_request = self.stock_preview = None
        _, task, _ = self.tasks()
        if task:
            task.preview_status = ""
        self.refresh()

    def tasks(self):
        return (
            [self.get_task(t) for t in (HomeScanTask, HomeHubTask, HomeRecipeTask)]
            if self.executor
            else [None, None, None]
        )

    def active(self, task):
        return task and (task.enabled or start_pending(task) or (self.executor and self.executor.current_task is task))

    def halt(self):
        self.stock_request = self.stock_preview = None
        for task in self.tasks():
            if task and (task.enabled or start_pending(task)):
                # Keep an unconsumed supply request until refresh sees the worker idle.
                # Only the worker may clear it before then, signalling it started.
                if isinstance(task, HomeHubTask) and self.pending_supply is None:
                    task.request = None
                stop_task(task)

    def refresh(self):
        scan, task, recipe_task = self.tasks()
        account = getattr(task, "current_account_id", "")
        if self.inputs_scope != account:
            self.stock_request = self.stock_preview = None
            self.auto_supply.blockSignals(True)
            self.auto_supply.setChecked(False)
            self.auto_supply.blockSignals(False)
            self.saved_config = None
            self.file_notice = ""
            self.pending_scan = None
            self.pending_supply = None
            self.daily.blockSignals(True)
            self.daily.setChecked(False)
            self.daily.blockSignals(False)
            self.queue_limit.blockSignals(True)
            self.queue_limit.setValue(0)
            self.queue_limit.blockSignals(False)
            self.editing = False
            self.inputs_scope = account
            self.quantities.clear()
            self.preview_result.clear()
            self.reset_filters()
            self.page = 0
        self.path = production.progress_path(account)
        path = locations.location_path(account)
        retry_archive = False
        busy = bool(self.active(scan) or self.active(task) or self.active(recipe_task))
        if task and not self.active(task):
            if self.pending_supply:
                request, draft = self.pending_supply
                if task.request is request:
                    # The worker clears request on entry. An untouched request means startup failed.
                    try:
                        production.archive(self.path, request[0], unstarted=True)
                    except OSError:
                        # Preserve identity for the next idle refresh after a transient file lock.
                        retry_archive = True
                    except ValueError:
                        # The batch changed or already has a receipt. Reload it below.
                        pass
                    else:
                        self.quantities = draft
                        self.editing = True
                if not retry_archive:
                    self.pending_supply = None
            if not retry_archive:
                task.request = None
        locked = busy or bool(
            self.executor
            and (
                self.executor.current_job
                or self.executor.exclusive_owner
                or self.executor.current_task in self.executor.onetime_tasks
            )
        )
        self.scan.setEnabled(bool(scan and not locked and account == getattr(scan, "current_account_id", "")))
        self.stop.setEnabled(busy)
        self.scan_recipes.setEnabled(False)
        self.run.setEnabled(False)
        self.calculate.setEnabled(False)
        self.preview.setEnabled(False)
        self.resolve.setVisible(False)
        self.archive.setVisible(False)
        self.new.setEnabled(False)
        for button in (self.save, self.load, self.export_plan, self.import_plan):
            button.setEnabled(False)
        self.resolve.setEnabled(False)
        self.archive.setEnabled(False)
        self.cancel.setVisible(self.editing and not busy)
        if retry_archive:
            self.scan.setEnabled(False)
            self.stop.setEnabled(False)
            self.status.setText(self.tr("请检查设施缓存和排产记录"))
            return
        try:
            self.items = locations.load(path) if path.exists() else []
            self.saved = production.read(self.path)
            self.scan_recipes.setEnabled(
                bool(
                    self.items
                    and recipe_task
                    and not locked
                    and account == getattr(recipe_task, "current_account_id", "")
                )
            )
            self.book = recipe_book.load(recipe_book.book_path(account))
        except (OSError, KeyError, TypeError, ValueError):
            self.summary.setText(self.tr("请检查设施缓存和排产记录"))
            self.status.setText(self.tr("请检查设施缓存和排产记录"))
            return
        self.summary.setText(f"{self.tr('已记录设施')}   {len(self.items)}")
        self.summary.setToolTip("\n".join(f"{s['number']:02}   {s['name']}" for s in self.items))
        blocked = bool(self.saved and self.saved["blocked"])
        editable = (self.editing or not self.saved) and not blocked
        self.daily.setEnabled(editable and not locked)
        self.queue_limit.setEnabled(editable and not locked)
        self.delay.setEnabled(not locked)
        if not editable:
            self.daily.setChecked("start_date" in self.saved)
            self.queue_limit.setValue(self.saved.get("queue_limit", 0))
        rows = {r["order"]: r for r in self.saved["orders"]} if self.saved and not editable else {}
        products = {k: (f, r) for k, (f, r, _) in production.PRODUCTS.items()}
        known = {(f, r.removeprefix("普通")) for f, r in products.values()}
        for key, entry in self.book.items():
            identity = (entry["facility"], entry["name"].removeprefix("普通"))
            if identity not in known:
                products[key] = (entry["facility"], entry["name"])
                known.add(identity)
        missing_recipe = False
        if not editable:
            self.quantities = {k: row.get("daily_target", row["target"]) for k, row in rows.items()}
            missing_recipe = any(k not in products and row["remaining"] for k, row in rows.items())
            products = {k: (row["facility"], row["recipe"]) for k, row in rows.items()}
        else:
            if self.quantities.keys() - products.keys():
                self.quantities = {k: v for k, v in self.quantities.items() if k in products}
                self.saved_config = None
                self.preview_result.clear()
                if task:
                    task.preview_status = self.tr("请重新扫描配方")
        priority = {"料理铺": 0, "工作室": 1}
        if self.daily.isChecked():
            products = dict(sorted(products.items(), key=lambda pair: stage(*pair[1])))
        else:
            products = dict(sorted(products.items(), key=lambda pair: priority.get(pair[1][0], 2)))
        self.render_rows(products, rows, editable, locked)
        self.remaining_keys = sorted(
            [key for key, n in self.quantities.items() if (production.due(self.saved, rows[key]) if rows else n)],
            key=lambda k: stage(*products[k]),
        )
        total = sum(row["target"] for row in rows.values()) if rows else sum(self.quantities.values())
        done = sum(row["executed"] for row in rows.values())
        available = {item["name"] for item in self.items}
        missing = any(products[k][0] not in available for k in self.remaining_keys)
        self.progress.setRange(0, max(1, total))
        self.progress.setValue(done)
        self.new.setEnabled(bool(self.saved and not locked and not blocked and not editable and done == total))
        can_edit = not locked and not blocked and (editable or done == total)
        clean = self.saved_config == (self.quantities, self.queue_limit.value(), self.daily.isChecked())
        self.load.setEnabled(can_edit and plan_file.path_for(account).exists())
        self.import_plan.setEnabled(can_edit)
        self.export_plan.setEnabled(bool(total and not locked and not blocked and not missing_recipe))
        self.save.setVisible(editable)
        self.save.setEnabled(bool(editable and can_edit and total and not clean))
        state = self.tr("计划已保存") if clean else self.tr("修改未保存")
        self.file_state.setText(self.file_notice or (state if editable and total else ""))
        self.run.setEnabled(
            bool(
                task
                and self.items
                and not locked
                and not blocked
                and not missing_recipe
                and self.remaining_keys
                and (not editable or clean)
            )
        )
        self.auto_supply.setVisible(editable)
        self.auto_supply.setEnabled(editable and not locked)
        auto = editable and self.auto_supply.isChecked()
        self.calculate.setVisible(auto)
        self.stock_summary.setVisible(auto)
        self.preview.setEnabled(self.run.isEnabled())
        self.calculate.setEnabled(auto and self.run.isEnabled() and not missing)
        if auto:
            self.refresh_supply(task, busy)
            self.run.setEnabled(self.run.isEnabled() and self.stock_preview is not None and not missing)
        self.preview.setVisible(bool(editable or total > done) and not blocked and not busy)
        self.resolve.setVisible(blocked and not busy)
        self.resolve.setEnabled(blocked and not locked)
        self.archive.setVisible(not editable and not blocked and not busy and total > done)
        self.archive.setEnabled(not editable and not blocked and not locked and total > done)
        notice = recipe_task if self.active(recipe_task) else task
        if notice and isinstance(notice.preview_status, str):
            self.preview_result.setText(notice.preview_status)
        self.preview_result.setVisible(bool(self.preview_result.text()))
        self.run.setText(self.tr("领取并生产") if editable else self.tr("继续领取并生产"))
        self.run.setVisible(bool(editable or total > done))
        self.stop.setVisible(busy)
        self.new.setVisible(bool(not editable and done == total))
        text = f"{self.tr('已排产')}  {done} / {total}     ·     {self.tr('待排产')}  {total - done}"
        if self.daily.isChecked():
            if rows:
                outstanding = sum(production.due(self.saved, row) for row in rows.values())
                text = (
                    f"{production.day_index(self.saved)} / 7  ·  "
                    + self.tr("今日待排（含补排）")
                    + f" {outstanding}  ·  "
                    + text
                )
            else:
                text = self.tr("每日数量 × 7 天") + f"   {total} × 7 = {total * 7}"
        if blocked and not busy:
            text = self.tr("存在未确认的提交，请核对游戏队列，禁止重复排产。")
        elif missing_recipe:
            text = self.tr("请重新扫描配方")
        elif not self.items:
            text = self.tr("请打开生产建筑列表并重新扫描设施")
        elif missing:
            text += " · " + self.tr("未找到设施")
        elif editable and total and not clean:
            text += " · " + self.tr("请先保存计划")
        self.status.setText(text)
        if self.pending_scan is not None and not busy:
            pending, self.pending_scan = self.pending_scan, None
            count = pending.scan_count
            if type(count) is int and count > 0:
                label = self.tr("已记录配方") if pending is recipe_task else self.tr("已记录设施")
                self.popup(self.tr("扫描完成"), f"{label}   {count}")
            else:
                self.popup(self.tr("扫描未完成，原记录已保留"), self.tr("请检查游戏页面"))

    def supply_context(self):
        return (
            self.inputs_scope,
            self.items,
            self.book,
            self.quantities.copy(),
            self.daily.isChecked(),
            self.queue_limit.value(),
        )

    def refresh_supply(self, task, busy):
        context = self.supply_context()
        if self.stock_preview:
            previous, deadline, data, _ = self.stock_preview
            if (
                context != previous
                or time.monotonic() >= deadline
                or ("start_date" in data and data["start_date"] != production._today().isoformat())
            ):
                self.stock_preview = None
        if self.stock_request and not busy:
            token, snapshot, supply, deadline = self.stock_request
            self.stock_request = None
            response = getattr(task, "stock_result", None)
            if snapshot == context and isinstance(response, tuple) and len(response) == 2 and response[0] == token:
                task.stock_result = None
                if time.monotonic() >= deadline:
                    self.stock_summary.setText(self.tr("仅填成品，保存后核算。按每次产一件估算，5 分钟内有效。"))
                    return
                try:
                    stock = response[1]
                    data = supply.build(
                        self.quantities, self.book, self.queue_limit.value(), stock, daily=self.daily.isChecked()
                    )
                    generated = {r["order"]: r["target"] for r in data["orders"] if r["order"] in data["generated"]}
                    details = [
                        f"{name}   {stock[key]} → +{generated.get(key, 0)}" for name, key in supply.producers.items()
                    ]
                    title = self.tr("库存 → 本期补排")
                    self.stock_preview = (
                        snapshot,
                        deadline,
                        data,
                        title + "  +" + str(sum(generated.values())),
                    )
                    self.popup(title, "\n".join(details) or self.stock_preview[3])
                except supplies.SupplyLimitError as exc:
                    self.popup(self.tr("补料数量超过上限，请减少成品数量。"), str(exc))
                except (TypeError, ValueError, KeyError) as exc:
                    self.popup(self.tr("计划文件无效或配方未收录，请检查文件并扫描配方。"), str(exc))
        self.stock_summary.setText(
            self.stock_preview[3]
            if self.stock_preview
            else self.tr("仅填成品，保存后核算。按每次产一件估算，5 分钟内有效。")
        )

    def review(self, pending):
        self.refresh()
        data = self.saved
        if not data or pending != data["blocked"] or not (self.resolve if pending else self.archive).isEnabled():
            return
        path = self.path
        if pending:
            row = next(r for r in data["orders"] if r["pending_confirmation"])
            title = f"{row['recipe']}  #{row['facilities'][-1]['station']} × {row['pending_confirmation']}"
            dialog = Dialog(
                self,
                title,
                self.tr("请先在游戏内核对该队列。此操作只更新记录，不会提交生产。"),
                ok_text=self.tr("已入队"),
                cancel_text=self.tr("取消"),
            )
            dialog.add_button("miss", self.tr("未入队"))
        else:
            dialog = Dialog(
                self,
                self.tr("结束计划"),
                self.tr("归档当前记录并放弃未排数量，游戏队列保持不变。"),
                ok_text=self.tr("结束计划"),
                cancel_text=self.tr("取消"),
                danger=True,
            )
        accepted = dialog.exec()
        dialog.deleteLater()
        try:
            if pending and (accepted or dialog.choice == "miss"):
                production.reconcile(path, data["batch_id"], bool(accepted), snapshot=data)
            elif accepted:
                production.archive(path, data["batch_id"])
                self.edit(True)
        except (OSError, ValueError):
            self.status.setText(self.tr("请检查设施缓存和排产记录"))
            return
        self.refresh()

    def connected(self):
        if not self.executor:
            return False
        device = cast(DeviceManager, self.executor.device_manager)
        method = device.capture_method
        if not isinstance(method, WindowsGraphicsCaptureMethod) or device.uses_child_session():
            return False
        try:
            frame = capture_manual_frame(device)
        except ManualCaptureError:
            return False
        return frame.shape[:2] == (1080, 1920) and method.connected()

    def launch(self, scan_only, preview=False, recipes=False, stock=False):
        scope = self.inputs_scope
        daily = self.daily.isChecked()
        quantities = self.quantities.copy()
        batch = self.saved["batch_id"] if self.saved else None
        self.refresh()
        if not scan_only and (
            scope != self.inputs_scope
            or daily != self.daily.isChecked()
            or quantities != self.quantities
            or batch != (self.saved["batch_id"] if self.saved else None)
        ):
            return
        scan, task, recipe_task = self.tasks()
        button = self.scan_recipes if recipes else self.scan if scan_only else self.preview if preview else self.run
        if stock:
            button = self.calculate
        if not button.isEnabled():
            return
        if not self.connected():
            if task:
                task.preview_status = self.tr("请先连接国服 PC 游戏窗口，使用 WGC 和 1920×1080 分辨率。")
            self.refresh()
            return
        if scan_only:
            self.stock_preview = self.stock_request = None
            if task:
                task.preview_status = ""
            selected_task = recipe_task if recipes else scan
            selected_task.scan_count = 0
            self.pending_scan = selected_task
            start_task(selected_task, self)
        elif (self.editing or not self.saved) and not self.matches_saved_config(scope):
            self.saved_config = None
            self.refresh()
        elif stock:
            self.stock_preview = self.stock_request = None
            try:
                supply = supplies.resolve(self.quantities, self.book, self.items)
            except ValueError as exc:
                self.popup(self.tr("请只选择支持的成品，并扫描对应设施和配方。"), str(exc))
                self.refresh()
                return
            token = uuid4().hex
            # Bound freshness from before the first read, even if the tab stays hidden.
            self.stock_request = (token, self.supply_context(), supply, time.monotonic() + 300)
            task.stock_result = None
            task.preview_status = ""
            if supply.producers:
                task.request = (None, self.items, list(supply.producers.values()), token)
                start_task(task, self)
            else:
                task.stock_result = (token, {})
        elif preview:
            task.preview_status = ""
            keys = list(self.remaining_keys)
            task.request = (None, self.items, keys)
            start_task(task, self)
        else:
            task.preview_status = ""
            if self.editing or not self.saved:
                try:
                    if self.auto_supply.isChecked():
                        self.refresh_supply(task, False)
                        if not self.stock_preview:
                            self.refresh()
                            return
                        data = self.stock_preview[2]
                    else:
                        data = production.plan(
                            {key: self.quantities[key] for key in self.remaining_keys},
                            self.book,
                            self.queue_limit.value(),
                            daily=daily,
                        )
                    production.persist(self.path, data)
                except (OSError, ValueError):
                    self.status.setText(self.tr("请检查设施缓存和排产记录"))
                    return
                self.saved = data
                self.stock_preview = None
                self.editing = False
            task.request = (self.saved["batch_id"], self.items, self.delay.value())
            if self.auto_supply.isChecked() and "generated" in self.saved and self.saved["batch_id"] != batch:
                self.pending_supply = (task.request, quantities)
            try:
                start_task(task, self)
            finally:
                self.refresh()
            return
        self.refresh()

    def matches_saved_config(self, scope):
        try:
            return plan_file.load_schedule(plan_file.path_for(scope), self.book) == (
                self.quantities,
                self.queue_limit.value(),
                self.daily.isChecked(),
            )
        except (ValueError, OSError):
            return False
