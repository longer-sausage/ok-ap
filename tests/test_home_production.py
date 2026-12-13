import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication

from src.gui.home_tab import HomeTab
from src.tasks.home_orders import locations
from src.tasks.home_orders import production as prod
from src.tasks.home_orders.interface import OrderReadError, QueueSlot
from src.tasks.onetime.home_hub_task import HomeHubTask, _submit_and_wait
from src.tasks.onetime.home_scan_task import HomeScanTask


class HubTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(locations, "USER_DATA", Path(folder)))
        self.items = [{"number": i + 1, "name": "熔炉", "page": 0, "x": x, "y": 310} for i, x in enumerate((310, 658))]
        locations.save(locations.location_path(), self.items)
        self.path = prod.progress_path()
        data = prod.plan({"charcoal": 501})
        prod.persist(self.path, data)
        self.batch = data["batch_id"]

    def dispatch(self, fn):
        return prod.dispatch(self.path, self.batch, self.items, fn)

    def test_cross_furnace_and_no_replay(self):
        calls = []

        def send(item, key, n, reserve, confirm):
            calls.append((item["number"], n))
            reserve(min(n, 500))
            self.assertTrue(prod.read(self.path)["blocked"])
            confirm(min(n, 500))

        result = self.dispatch(send)
        self.assertEqual(result["totals"]["remaining"], 0)
        self.dispatch(send)
        self.assertEqual(calls, [(1, 501), (2, 1)])

    def test_missing_receipt_blocks_restart(self):
        def uncertain(item, key, n, reserve, confirm):
            reserve(500)
            raise TimeoutError

        with self.assertRaises(TimeoutError):
            self.dispatch(uncertain)
        with self.assertRaises(ValueError):
            self.dispatch(uncertain)
        self.assertEqual(prod.read(self.path)["totals"]["pending_confirmation"], 500)

    def test_confirmed_before_interruption(self):
        def interrupted(item, key, n, reserve, confirm):
            reserve(500)
            confirm(500)
            raise TimeoutError

        with self.assertRaises(TimeoutError):
            self.dispatch(interrupted)
        idle = Mock(return_value=0)
        result = self.dispatch(idle)
        self.assertEqual(result["totals"]["remaining"], 1)
        self.assertEqual(idle.call_args_list[0].args[:3], (self.items[1], "charcoal", 1))

    def test_reject_stale_or_invalid(self):
        with self.assertRaises(ValueError):
            prod.dispatch(self.path, "old", self.items, Mock())
        for n in (-1, True, 10000):
            with self.assertRaises(ValueError):
                prod.plan({"wood": n})

    def test_changed_slot_only(self):
        task = Mock(_manual_delay=0, _auto_delay=1.6)
        task._ready.return_value = ((9925, 1),)
        task._quantity.return_value = 500
        task._free.return_value = {2, 3}
        task._queue.return_value = [QueueSlot(0.54, 0, 500)]
        task._receipt.side_effect = lambda *args: HomeHubTask._receipt(task, *args)

        def wait(check, *args, **kwargs):
            if not any(check(frame) for frame in (None, object(), object())):
                raise OrderReadError("Missing receipt")

        task._wait_view.side_effect = wait
        reserve, confirm = Mock(), Mock()
        with self.assertRaises(OrderReadError):
            HomeHubTask._send(task, "charcoal", 501, {1, 2, 3}, reserve, confirm)
        confirm.assert_not_called()
        self.assertEqual(task._restore.call_count, 2)
        task._queue.return_value = [QueueSlot(0.632, 0, 500)]
        HomeHubTask._send(task, "charcoal", 501, {1, 2, 3}, reserve, confirm)
        confirm.assert_called_once_with(500)

    def test_task_requires_page_request(self):
        task = HomeHubTask(Mock(), Mock())
        with self.assertRaises(OrderReadError):
            task.run()

    def test_failed_restore_cannot_acknowledge(self):
        task = Mock(_manual_delay=0, _auto_delay=1.6)
        task.tr = str
        task._ready.return_value = ((500, 1),)
        task._restore.side_effect = [None, OrderReadError("restore")]
        task._quantity.return_value = 30
        reserve, confirm = Mock(), Mock()
        with self.assertRaises(OrderReadError):
            HomeHubTask._send(task, "charcoal", 30, {0}, reserve, confirm)
        reserve.assert_called_once_with(30)
        confirm.assert_not_called()
        self.assertIn("1", task.preview_status)

    def test_batch_uses_available_ingredients_even_if_total_target_is_larger(self):
        task = Mock(_station=(1, "recipe", Mock()))
        task._queue.return_value = []
        task._free.return_value = {1, 2}
        task._ready.return_value = ((100, 2), (24, 3))
        reserve, confirm = Mock(), Mock()
        free = HomeHubTask._produce(task, {"number": 1, "name": "磨坊"}, "recipe", 900, reserve, confirm)
        self.assertEqual(free, 2)
        task._send.assert_called_once_with("recipe", 8, {1, 2}, reserve, confirm)

    def test_recovery_failure_before_stock_read_stops_the_run(self):
        task = Mock(_station=(1, "recipe", Mock()))
        task._queue.return_value = []
        task._free.return_value = {1}
        task._quantity.return_value = 3
        task._restore.side_effect = OrderReadError("restore")
        with self.assertRaises(OrderReadError):
            HomeHubTask._produce(task, {"number": 1, "name": "磨坊"}, "recipe", 9, Mock(), Mock())
        task._ready.assert_not_called()
        task._send.assert_not_called()

    def test_receipt_requires_two_frames_of_the_same_slot(self):
        task = Mock(_manual_delay=0, _auto_delay=1.6)
        task._receipt.side_effect = [1, 0, 0]

        def wait(check, *args, **kwargs):
            self.assertFalse(check(object()))
            self.assertFalse(check(object()))
            self.assertTrue(check(object()))

        task._wait_view.side_effect = wait
        _submit_and_wait(task, "charcoal", {0, 1}, 30, ((90, 1),))
        task.click.assert_called_once()

    def test_delay_and_recheck_without_duplicate_production(self):
        task = Mock(_manual_delay=2.5, _auto_delay=1.6)
        task._wait_view.side_effect = [OrderReadError("slow"), None]
        _submit_and_wait(task, "charcoal", {0}, 30, ((90, 1),))
        task.click.assert_called_once_with(1574, 906, after_sleep=2.5)
        self.assertEqual(task._wait_view.call_count, 2)
        self.assertEqual(task._auto_delay, 1.6)

    def test_retry_only_if_not_dispatched_and_unchanged(self):
        task = Mock(_manual_delay=0, _auto_delay=1.6)
        task.click.side_effect = [False, True]
        task._ready.return_value = ((90, 1),)
        with patch("src.tasks.onetime.home_hub_task.time.monotonic", side_effect=[1, 2, 5]):
            _submit_and_wait(task, "charcoal", {0}, 30, ((90, 1),))
        self.assertEqual(task.click.call_count, 2)
        self.assertGreater(task._auto_delay, 1.6)
        task.click.reset_mock()
        task.click.side_effect = [False]
        with self.assertRaises(OrderReadError):
            _submit_and_wait(task, "charcoal", {0}, 30, ((91, 1),))
        task.click.assert_called_once()

    def test_queue_limit_without_capacity_feedback_uses_distinct_furnaces(self):
        prod.archive(self.path, self.batch)
        data = prod.plan({"charcoal": 32}, queue_limit=30)
        self.batch = data["batch_id"]
        prod.persist(self.path, data)

        def submit(item, key, n, reserve, confirm):
            reserve(n)
            confirm(n)

        result = self.dispatch(submit)
        self.assertEqual(
            result["orders"][0]["facilities"], [{"station": 1, "executed": 30}, {"station": 2, "executed": 2}]
        )
        for invalid in (-1, True, 10000):
            with self.assertRaises(ValueError):
                prod.plan({"wood": 1}, queue_limit=invalid)

    def test_slash_needs_two_consistent_explicit_reads(self):
        import numpy as np

        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        task = Mock()
        task._text.return_value = "99713"

        def result(value):
            box = Mock()
            box.name = value
            return [box]

        task.ocr.side_effect = [result("997/3"), result("997/3")]
        self.assertEqual(HomeHubTask._material_ratio(task, frame, 3), ("997", 3))
        task.ocr.side_effect = [result("997/3"), result("99713")]
        self.assertIsNone(HomeHubTask._material_ratio(task, frame, 3))
        task.ocr.side_effect = [result("997/3"), result("997/4")]
        self.assertIsNone(HomeHubTask._material_ratio(task, frame, 3))
        task._text.return_value = "1万/30"
        task.ocr.side_effect = [result("1万/30"), result("1万/30")]
        self.assertEqual(HomeHubTask._material_ratio(task, frame, 30), ("500", 30))
        task._text.return_value = "1万/501"
        task.ocr.side_effect = [result("1万/501"), result("1万/501")]
        self.assertIsNone(HomeHubTask._material_ratio(task, frame, 501))

    def test_ui_scan_start_and_completion(self):
        app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])
        tab = HomeTab()
        scan = Mock(enabled=False, current_account_id="")
        task = Mock(enabled=False, current_account_id="")
        executor = Mock(current_task=None, current_job=None, exclusive_owner=None, onetime_tasks=[scan, task])
        executor.get_task_by_class.side_effect = {HomeScanTask: scan, HomeHubTask: task}.get
        tab.executor = executor
        self.enterContext(patch.object(tab, "connected", return_value=True))
        with patch("src.gui.home_tab.start_task") as start, patch("src.gui.home_tab.start_pending", return_value=False):
            tab.refresh()
            tab.scan.click()
            start.assert_called_once_with(scan, tab)
            tab.run.click()
            self.assertIsNone(task.request)
            start.assert_called_with(task, tab)

            def send(item, key, n, reserve, confirm):
                reserve(min(n, 500))
                confirm(min(n, 500))

            self.dispatch(send)
            tab.refresh()
            self.assertFalse(tab.run.isEnabled())
            self.assertEqual(tab.cells["charcoal"][0].text(), "501")
            tab.new.click()
            self.assertEqual(tab.inputs["charcoal"].value(), 0)
            tab.inputs["wood"].setValue(1)
            self.assertFalse(tab.run.isEnabled())
            tab.inputs["wood"].setValue(0)
            tab.inputs["charcoal"].setValue(20)
            tab.save.click()
            tab.run.click()
            self.assertNotEqual(prod.read(self.path)["batch_id"], self.batch)
            self.assertEqual(prod.read(self.path)["totals"]["target"], 20)
        tab.close()
        app.processEvents()
