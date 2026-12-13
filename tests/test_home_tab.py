import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication

from src.gui.home_tab import HomeTab
from src.tasks.home_orders import locations, plan_file, production, recipe_book, supplies
from src.tasks.home_orders.locations import CENTERS
from src.tasks.onetime.home_hub_task import HomeHubTask
from src.tasks.onetime.home_recipe_task import HomeRecipeTask
from src.tasks.onetime.home_scan_task import HomeScanTask


class HomeTabTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["home-tab", "-platform", "offscreen"])

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(locations, "USER_DATA", root))
        self.items = [{"number": 1, "name": "料理铺", "page": 0, "x": 310, "y": 310}]
        locations.save(locations.location_path(), self.items)
        self.book = {}
        for i in range(200):
            self.add_recipe("料理铺", f"料理{i:03}")
        self.add_recipe("磨坊", "金麦面粉")
        recipe_book.save(recipe_book.book_path(), self.book)
        self.start = self.enterContext(patch("src.gui.home_tab.start_task"))
        self.enterContext(patch("src.gui.home_tab.start_pending", return_value=False))
        self.tasks = {
            cls: Mock(enabled=False, current_account_id="", preview_status="")
            for cls in (HomeScanTask, HomeHubTask, HomeRecipeTask)
        }
        self.tab = HomeTab()
        self.addCleanup(self.tab.close)
        executor = Mock(
            current_task=None, current_job=None, exclusive_owner=None, onetime_tasks=list(self.tasks.values())
        )
        executor.get_task_by_class.side_effect = self.tasks.get
        self.tab.executor = executor
        self.enterContext(patch.object(self.tab, "connected", return_value=True))
        self.tab.refresh()

    def add_recipe(self, facility, name):
        self.book[recipe_book.recipe_key(facility, name)] = {
            "name": name,
            "facility": facility,
            "tab": "all",
            "page": 0,
            "x": 530,
            "y": 320,
        }

    def test_paging_search_and_selected_only_preserve_quantities(self):
        tab = self.tab
        tab.search.setText("金麦面粉")
        self.assertEqual(tab.visible_keys, ["flour"])
        tab.search.clear()
        tab.facility.setCurrentText("料理铺")
        self.assertEqual(len(tab.inputs), 10)
        first = tab.visible_keys[0]
        tab.inputs[first].setValue(2)
        tab.next_page.click()
        self.assertNotIn(first, tab.inputs)
        tab.search.setText("料理199")
        last = tab.visible_keys[0]
        tab.inputs[last].setValue(8)
        tab.search.clear()
        tab.selected.click()
        self.assertEqual(tab.visible_keys, [first, last])
        self.assertEqual(tab.inputs[first].value(), 2)
        self.assertEqual(tab.inputs[last].value(), 8)
        tab.search.setText("料理199")
        tab.save.click()
        tab.run.click()
        self.start.assert_called_once_with(self.tasks[HomeHubTask], tab)
        data = production.read(production.progress_path())
        self.assertEqual(data["totals"]["target"], 10)
        self.assertEqual([row["order"] for row in data["orders"]], [first, last])

    def test_preview_is_read_only_and_includes_hidden_rows(self):
        tab = self.tab
        tab.search.setText("料理100")
        key = tab.visible_keys[0]
        tab.inputs[key].setValue(5)
        tab.search.setText("料理101")
        requests = []
        self.start.side_effect = lambda task, _: requests.append(task.request)
        tab.save.click()
        tab.preview.click()
        self.assertEqual(requests, [(None, self.items, [key])])
        self.assertFalse(production.progress_path().exists())

    def test_recipe_scan_is_exclusive(self):
        tab = self.tab
        tab.scan_recipes.click()
        self.start.assert_called_once_with(self.tasks[HomeRecipeTask], tab)
        self.tasks[HomeRecipeTask].enabled = True
        tab.refresh()
        self.assertFalse(tab.scan.isEnabled())
        self.assertFalse(tab.scan_recipes.isEnabled())
        self.assertFalse(tab.preview.isEnabled())
        self.assertFalse(tab.run.isEnabled())

    def test_experimental_supply_is_opt_in_for_each_new_plan(self):
        tab = self.tab
        self.assertEqual(tab.auto_supply.text(), tab.tr("自动补半成品（实验功能）"))
        self.assertFalse(tab.auto_supply.isChecked())
        self.assertTrue(tab.calculate.isHidden())
        tab.auto_supply.click()
        self.assertTrue(tab.auto_supply.isChecked())
        tab.edit(True)
        self.assertFalse(tab.auto_supply.isChecked())
        self.assertTrue(tab.calculate.isHidden())

    def test_supply_preview_is_read_only_and_requires_an_exact_snapshot(self):
        self.enterContext(patch.object(production, "_today", return_value=date(2026, 1, 1)))
        self.add_recipe("料理铺", "南瓜杰克蛋糕")
        recipe_book.save(recipe_book.book_path(), self.book)
        self.items.append({"number": 2, "name": "磨坊", "page": 0, "x": CENTERS[1], "y": 310})
        locations.save(locations.location_path(), self.items)
        tab = self.tab
        tab.search.setText("南瓜杰克蛋糕")
        tab.refresh()
        tab.inputs[tab.visible_keys[0]].setValue(10)
        tab.daily.click()
        tab.auto_supply.click()
        tab.save.click()
        self.assertFalse(tab.run.isEnabled())
        self.assertTrue(tab.calculate.isEnabled())
        task = self.tasks[HomeHubTask]

        def start(t, _):
            t.enabled = True

        self.start.side_effect = start
        tab.calculate.click()
        self.assertEqual(task.request[:2], (None, self.items))
        self.assertEqual(set(task.request[2]), {"flour", "corn"})
        task.stock_result = ("wrong", {"flour": 3, "corn": 2})
        task.enabled = False
        tab.refresh()
        self.assertFalse(tab.run.isEnabled())
        tab.calculate.click()
        task.stock_result = (task.request[3], {"flour": 30, "corn": 2})
        task.enabled = False
        with patch.object(tab, "popup") as popup:
            tab.refresh()
            popup.assert_called_once()
        self.assertFalse(production.progress_path().exists())
        self.assertTrue(tab.run.isEnabled())
        tab.run.click()
        task.request = None  # Worker accepted the request.
        data = production.read(production.progress_path())
        rows = {r["order"]: r for r in data["orders"]}
        self.assertEqual(rows["flour"]["day_goals"][:2], [0, 10])
        self.assertEqual(rows["corn"]["target"], 138)
        self.assertEqual(len(rows), 3)
        task.enabled = False
        tab.refresh()
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "export.csv"
            with patch("src.gui.home_tab.QFileDialog.getSaveFileName", return_value=(str(file), "")):
                tab.export_plan.click()
            self.assertEqual(file.read_text(encoding="utf-8-sig").splitlines()[1:], ["料理铺,南瓜杰克蛋糕,10,"])

    def test_order_and_save_gate(self):
        tab = self.tab
        first = tab.visible_keys[0]
        self.assertEqual(self.book[first]["facility"], "料理铺")
        tab.inputs[first].setValue(3)
        self.assertFalse(tab.preview.isEnabled())
        self.assertFalse(tab.run.isEnabled())
        tab.save.click()
        self.assertTrue(tab.run.isEnabled())
        tab.queue_limit.setValue(2)
        self.assertFalse(tab.run.isEnabled())
        tab.load.click()
        self.assertEqual(tab.queue_limit.value(), 0)
        self.assertTrue(tab.preview.isEnabled())
        tab.inputs[first].setValue(1)
        self.assertFalse(tab.preview.isEnabled())

    def test_portable_round_trip_needs_save(self):
        tab = self.tab
        first = tab.visible_keys[0]
        tab.inputs[first].setValue(5)
        tab.queue_limit.setValue(3)
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "sample.json")
            with patch("src.gui.home_tab.QFileDialog.getSaveFileName", return_value=(path, "")):
                tab.export_plan.click()
            tab.inputs[first].setValue(1)
            with patch("src.gui.home_tab.QFileDialog.getOpenFileName", return_value=(path, "")):
                tab.import_plan.click()
        self.assertEqual(tab.quantities, {first: 5})
        self.assertFalse(tab.run.isEnabled())
        tab.save.click()
        self.assertTrue(tab.run.isEnabled())
        self.start.assert_not_called()

    def test_daily_template_sets_mode_and_does_not_run_ahead(self):
        self.enterContext(patch.object(production, "_today", return_value=date(2026, 1, 1)))
        tab = self.tab
        file = self.path_for_template()
        file.write_text("设施,产物,每日数量,已执行数量\n料理铺,料理000,30,\n", encoding="utf8")
        with patch("src.gui.home_tab.QFileDialog.getOpenFileName", return_value=(str(file), "")):
            tab.import_plan.click()
        self.assertTrue(tab.daily.isChecked())
        self.assertFalse(tab.run.isEnabled())
        tab.save.click()
        tab.daily.click()
        self.assertFalse(tab.run.isEnabled())
        tab.load.click()
        self.assertTrue(tab.daily.isChecked())
        tab.run.click()
        data = production.read(production.progress_path())
        self.assertEqual(data["orders"][0]["target"], 210)

        def submit(item, key, n, reserve, confirm):
            self.assertEqual(n, 30)
            reserve(n)
            confirm(n)
            return 1

        production.dispatch(production.progress_path(), data["batch_id"], self.items, submit)
        tab.refresh()
        self.assertFalse(tab.run.isEnabled())
        self.assertFalse(tab.new.isEnabled())
        self.assertEqual(tab.cells[next(iter(self.book))][1].text(), "180")
        with patch("src.tasks.home_orders.production.day_index", return_value=2):
            tab.refresh()
            self.assertTrue(tab.run.isEnabled())
        self.start.assert_called_once()

    def path_for_template(self):
        return Path(self.enterContext(tempfile.TemporaryDirectory())) / "daily.csv"

    def test_scan_summary_only_once_after_completion(self):
        task = self.tasks[HomeScanTask]
        self.start.side_effect = lambda *_: setattr(task, "enabled", True)
        with patch.object(self.tab, "popup") as popup:
            self.tab.scan.click()
            popup.assert_not_called()
            task.scan_count = 31
            task.enabled = False
            self.tab.refresh()
            self.tab.refresh()
            popup.assert_called_once()
            self.assertIn("31", popup.call_args.args[1])

    def test_csv_exports_confirmed_only_and_imports_remainder_as_draft(self):
        tab = self.tab
        key = next(iter(self.book))
        data = production.plan({key: 8}, self.book)
        path = production.progress_path()
        production.persist(path, data)

        def submit(item, order, n, reserve, confirm):
            reserve(3)
            confirm(3)

        production.dispatch(path, data["batch_id"], self.items, submit)
        tab.refresh()
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "sample.csv"
            with patch("src.gui.home_tab.QFileDialog.getSaveFileName", return_value=(str(file), "CSV (*.csv)")):
                tab.export_plan.click()
            self.assertEqual(file.read_text(encoding="utf-8-sig").splitlines()[1], "料理铺,料理000,8,3")
            self.assertFalse(tab.import_plan.isEnabled())
            production.archive(path, data["batch_id"])
            tab.refresh()
            with patch("src.gui.home_tab.QFileDialog.getOpenFileName", return_value=(str(file), "")):
                tab.import_plan.click()
        self.assertEqual(tab.quantities, {key: 5})
        self.assertFalse(tab.run.isEnabled())
        self.start.assert_not_called()

    def test_rescan_keeps_valid_draft_and_invalidates_save(self):
        tab = self.tab
        key = next(iter(self.book))
        tab.quantities = {key: 3, "charcoal": 2}
        tab.refresh()
        tab.save.click()
        recipe_book.save(recipe_book.book_path(), {})
        tab.refresh()
        self.assertEqual(tab.quantities, {"charcoal": 2})
        self.assertTrue(tab.save.isEnabled())

    def test_completed_recipe_can_export_without_rescan(self):
        key = next(iter(self.book))
        data = production.plan({key: 8, "charcoal": 4}, self.book)
        path = production.progress_path()
        production.persist(path, data)

        def submit(item, order, n, reserve, confirm):
            reserve(n)
            confirm(n)

        production.dispatch(path, data["batch_id"], self.items, submit)
        recipe_book.save(recipe_book.book_path(), {})
        self.tab.refresh()
        for suffix in (".csv", ".json"):
            file = self.path_for_template().with_suffix(suffix)
            with patch("src.gui.home_tab.QFileDialog.getSaveFileName", return_value=(str(file), "")):
                self.tab.export_plan.click()
            self.assertIn("料理000", file.read_text(encoding="utf-8-sig"))

    def test_bad_daily_header_retains_daily_quantity(self):
        p = self.path_for_template()
        p.write_text("设施,产物,每日数量,已执行数量,未知", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "每日数量.*单队列上限"):
            plan_file.load_schedule(p, {})

    def test_supply_limit_identifies_excess(self):
        supply = supplies.Supplies({"轻羽冠": 2500}, {"青铜锭": "bronze"})
        with self.assertRaisesRegex(supplies.SupplyLimitError, "青铜锭.*10000"):
            supply.build({}, {}, 0, {"bronze": 0}, daily=False)

    def prepare_stock(self, *, fixed_day=True):
        if fixed_day:
            self.enterContext(patch.object(production, "_today", return_value=date(2026, 1, 1)))
        self.add_recipe("料理铺", "南瓜杰克蛋糕")
        recipe_book.save(recipe_book.book_path(), self.book)
        self.items.append({"number": 2, "name": "磨坊", "page": 0, "x": CENTERS[1], "y": 310})
        locations.save(locations.location_path(), self.items)
        tab = self.tab
        key = recipe_book.recipe_key("料理铺", "南瓜杰克蛋糕")
        tab.quantities = {key: 1}
        tab.refresh()
        tab.daily.click()
        tab.auto_supply.click()
        tab.save.click()
        self.assertTrue(tab.preview.isEnabled())
        self.assertFalse(tab.run.isEnabled())
        task = self.tasks[HomeHubTask]
        self.start.side_effect = lambda t, _: setattr(t, "enabled", True)
        tab.calculate.click()
        task.stock_result = (task.request[3], {"flour": 0, "corn": 0})
        return task

    def test_hidden_tab_does_not_extend_stock_deadline(self):
        with patch("src.gui.home_tab.time.monotonic", return_value=100) as clock:
            task = self.prepare_stock()
            task.enabled = False
            clock.return_value = 401
            with patch.object(self.tab, "popup") as popup:
                self.tab.refresh()
            popup.assert_not_called()
            self.assertFalse(self.tab.run.isEnabled())
            self.assertTrue(self.tab.calculate.isEnabled())
            self.assertIsNone(self.tab.stock_preview)

    def test_no_intermediates_uses_local_preview(self):
        tab = self.tab
        for title in ("红萝排骨汤", "浮浮云朵糖"):
            self.add_recipe("料理铺", title)
        recipe_book.save(recipe_book.book_path(), self.book)
        goals = {recipe_book.recipe_key("料理铺", title): 2 for title in ("红萝排骨汤", "浮浮云朵糖")}
        tab.quantities = goals.copy()
        tab.refresh()
        tab.auto_supply.click()
        tab.save.click()
        with patch.object(tab, "popup"):
            tab.calculate.click()
        self.start.assert_not_called()
        self.assertTrue(tab.run.isEnabled())
        assert tab.stock_preview is not None
        data = tab.stock_preview[2]
        self.assertEqual(data["generated"], [])
        self.assertEqual({r["order"]: r["target"] for r in data["orders"]}, goals)
        self.assertFalse(production.progress_path().exists())

    def test_archive_retries_after_lock_release(self):
        task = self.prepare_stock()
        tab = self.tab
        task.enabled = False
        with patch.object(tab, "popup"):
            tab.refresh()
        draft = tab.quantities.copy()
        tab.run.click()
        task.enabled = False
        request = task.request
        with production._exclusive(production.progress_path()):
            tab.refresh()
            self.assertIs(task.request, request)
            self.assertIsNotNone(tab.pending_supply)
            self.assertFalse(tab.run.isEnabled())
            self.assertEqual(tab.status.text(), tab.tr("请检查设施缓存和排产记录"))
        tab.refresh()
        self.assertIsNone(tab.pending_supply)
        self.assertEqual(tab.quantities, draft)
        self.assertTrue(tab.calculate.isEnabled())
        self.assertFalse(production.progress_path().exists())

    def test_cancel_discards_stock_token(self):
        task = self.prepare_stock()
        with patch("src.gui.home_tab.stop_task"), patch.object(self.tab, "popup") as popup:
            self.tab.halt()
            task.enabled = False
            self.tab.refresh()
            popup.assert_not_called()
        self.assertFalse(self.tab.run.isEnabled())

    def test_supply_launch_failure_preserves_recalculation(self):
        task = self.prepare_stock()
        tab = self.tab
        task.enabled = False
        with patch.object(tab, "popup"):
            tab.refresh()
        original = tab.quantities.copy()
        tab.run.click()
        self.assertTrue(production.progress_path().exists())
        task.enabled = False
        tab.refresh()
        self.assertFalse(production.progress_path().exists())
        self.assertEqual(tab.quantities, original)
        self.assertTrue(tab.calculate.isEnabled())
        self.assertFalse(tab.run.isEnabled())

    def cancel_supply(self, *, consumed):
        task = self.prepare_stock()
        task.__class__ = HomeHubTask
        tab = self.tab
        task.enabled = False
        with patch.object(tab, "popup"):
            tab.refresh()
        original = tab.quantities.copy()
        tab.run.click()
        self.assertEqual(tab.pending_supply, (task.request, original))
        if consumed:
            task.request = None
        task.enabled = consumed
        with (
            patch("src.gui.home_tab.start_pending", side_effect=lambda t: t is task and not consumed),
            patch("src.gui.home_tab.stop_task") as stop,
        ):
            tab.halt()
            stop.assert_called_once_with(task)
        task.enabled = False
        tab.refresh()
        self.assertIsNone(task.request)
        self.assertIsNone(tab.pending_supply)
        self.assertIsNone(tab.stock_preview)
        return original

    def test_cancel_before_supply_start_recovers_draft(self):
        original = self.cancel_supply(consumed=False)
        self.assertFalse(production.progress_path().exists())
        self.assertEqual(self.tab.quantities, original)
        self.assertTrue(self.tab.calculate.isEnabled())
        self.assertFalse(self.tab.run.isEnabled())

    def test_cancel_after_supply_start_keeps_plan(self):
        self.cancel_supply(consumed=True)
        self.assertTrue(production.progress_path().exists())
        self.assertFalse(self.tab.editing)

    def test_supply_midnight_during_connection(self):
        with patch.object(production, "_today", return_value=date(2026, 1, 1)) as today:
            task = self.prepare_stock(fixed_day=False)
            task.enabled = False
            with patch.object(self.tab, "popup"):
                self.tab.refresh()

            def midnight():
                today.return_value = date(2026, 1, 2)
                return True

            with patch.object(self.tab, "connected", side_effect=midnight):
                self.tab.run.click()
            self.assertFalse(production.progress_path().exists())
            self.assertFalse(self.tab.run.isEnabled())

    def test_missing_recipe_disables_resume_but_preserves_plan(self):
        key = next(iter(self.book))
        production.persist(production.progress_path(), production.plan({key: 9}, self.book))
        recipe_book.save(recipe_book.book_path(), {})
        self.tab.refresh()
        self.assertFalse(self.tab.run.isEnabled())
        self.assertEqual(self.tab.cells[key][1].text(), "9")
        self.assertTrue(self.tab.archive.isEnabled())
