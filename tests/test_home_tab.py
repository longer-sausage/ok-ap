import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication

from src.gui.home_tab import HomeTab
from src.tasks.home_orders import locations, production, recipe_book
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

    def test_missing_recipe_disables_resume_but_preserves_plan(self):
        key = next(iter(self.book))
        production.persist(production.progress_path(), production.plan({key: 9}, self.book))
        recipe_book.save(recipe_book.book_path(), {})
        self.tab.refresh()
        self.assertFalse(self.tab.run.isEnabled())
        self.assertEqual(self.tab.cells[key][1].text(), "9")
        self.assertTrue(self.tab.archive.isEnabled())
