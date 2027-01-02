import json
import logging
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
from ok import Box, og
from ok.ui.qt.tasks.config_form import ConfigForm
from ok.util.config import Config
from onnxocr.onnx_paddleocr import ONNXPaddleOcr
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication

from src.account import store
from src.account.context import AccountScope
from src.config import config
from src.data.page import page_commission, page_main
from src.data.weekly import BOSSES, WeeklyQueue
from src.tasks.onetime import commission_weekly_task as weekly
from src.tasks.onetime.commission_weekly_task import HEADER, QUEUE_KEY, CommissionWeeklyTask, Resources
from src.tasks.onetime.daily_task import DailyTask
from tools.sync_game_text import weekly_bosses


def make_task():
    executor = Mock(config=config, locale="zh_CN", pause_start=None, text_fix={}, ocr_po_translation=None)
    executor.device_manager.supported_ratio = 16 / 9
    executor.method.width, executor.method.height = 1920, 1080
    executor.blocked_by_pause.return_value = False
    task = CommissionWeeklyTask(executor, SimpleNamespace(tr=str))
    task.config = task.default_config.copy()
    task.send_key = Mock()
    task.click = Mock()
    task.is_loading_screen = Mock(return_value=False)
    return task


class WeeklyQueueTests(unittest.TestCase):
    def test_unpack_groups_difficulties_in_sort_order_and_checks_cost(self):
        game = Mock()
        rows = {i: {"id": i, "sortId": i, "dungeongroup": i // 100, "stamina": "10#3#40"} for i in (201, 102, 101)}
        game.index.return_value = rows
        game.text.side_effect = lambda table, i: str(i // 100)
        self.assertEqual(list(weekly_bosses(game)), [1, 2])
        rows[102]["stamina"] = "10#3#60"
        with self.assertRaises(ValueError):
            weekly_bosses(game)

    def test_default_and_saved_duplicate_positions(self):
        task = make_task()
        self.assertIn([CommissionWeeklyTask.__module__, "CommissionWeeklyTask"], config["onetime_tasks"])
        queue = WeeklyQueue.load(task.config[QUEUE_KEY])
        self.assertEqual(queue.groups, tuple(BOSSES))
        self.assertEqual(queue.current, BOSSES[1])
        dup = WeeklyQueue((1, 2, 1), 2)
        self.assertEqual(dup.move(2, -1), WeeklyQueue((1, 1, 2), 1))
        self.assertEqual(dup.move(0, 0), WeeklyQueue((2, 1), 1))
        self.assertEqual(dup.move(2, 0), WeeklyQueue((1, 2)))
        self.assertEqual(dup.advance(), WeeklyQueue((1, 2, 1)))
        self.assertEqual(WeeklyQueue.load([{}, {"group": 999}, True]), WeeklyQueue(()))

    def test_qt_editor_persists_changes_and_refreshes_after_run(self):
        app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])
        task = make_task()
        with tempfile.TemporaryDirectory() as folder, patch.object(og, "app", task._app):
            task.config = Config("weekly", task.default_config, folder=folder)
            form = ConfigForm(task, task.config, task.default_config, task.config_description, task.config_type)
            editor = form.config_widget_by_key[QUEUE_KEY]

            def click(row, col):
                editor.grid.itemAtPosition(row + 2, col).widget().click()

            editor.add_button.click()
            click(3, 0)
            click(3, 2)
            self.assertEqual(editor.queue, WeeklyQueue((1, 2, 1, 3), 2))
            click(1, 4)
            click(1, 3)
            saved = Config("weekly", task.default_config, folder=folder)
            self.assertEqual(WeeklyQueue.load(saved[QUEUE_KEY]), WeeklyQueue((1, 3, 1), 2))
            form.setEnabled(False)
            task.config[QUEUE_KEY] = editor.queue.advance().dump()
            form.setEnabled(True)
            self.assertTrue(editor.grid.itemAtPosition(2, 0).widget().isChecked())
            form.setEnabled(False)
            task.config[QUEUE_KEY] = WeeklyQueue(editor.queue.groups, pending=2).dump()
            form.setEnabled(True)
            click(0, 4)
            self.assertEqual(editor.queue.pending, 2)
            self.assertEqual(len(editor.queue.groups), 3)
            click(0, 0)
            self.assertEqual(WeeklyQueue.load(task.config[QUEUE_KEY]).pending, 0)
            for _ in range(3):
                click(0, 4)
            self.assertEqual(task.config[QUEUE_KEY], [])
            editor.choice.setCurrentIndex(1)
            editor.add_button.click()
            self.assertEqual(editor.queue, WeeklyQueue((2,)))
            self.assertEqual(task.default_config[QUEUE_KEY], WeeklyQueue().dump())
            form.deleteLater()
            app.sendPostedEvents(form, QEvent.Type.DeferredDelete)


class WeeklyOcrTests(unittest.TestCase):
    def test_real_board_team_single_claim_and_results(self):
        task = make_task()
        task.executor.ocr_lib.return_value = ONNXPaddleOcr(
            logger=logging.getLogger(__name__), use_angle_cls=False, use_npu=False, use_openvino=True
        )
        # Mock 会循环引用执行器，测完即释放原生 OCR 实例。
        self.addCleanup(setattr, task.executor.ocr_lib, "return_value", None)
        for width, height in ((1920, 1080), (2560, 1440)):
            with self.subTest(width=width):
                task.executor.method.width, task.executor.method.height = width, height

                def read(name):
                    path = Path(__file__).parent / "fixtures" / "commission" / f"zh_weekly_{name}.webp"
                    image = cv2.imread(str(path))
                    assert image is not None, path
                    return cv2.resize(image, (width, height))

                board, team, chest, result = map(read, ("board", "team", "chest", "result"))
                self.assertTrue(task._label(board, HEADER, "title"))
                before = Resources(2, 163)
                self.assertEqual(task._resources(board), before)
                self.assertIsNone(task._resources(team))
                self.assertTrue(task._label(board, (1344, 195, 1889, 315), "boss_2"))
                for group in BOSSES:
                    self.assertTrue(task._label(board, (31, 866, 1260, 1030), f"boss_{group}"))
                self.assertTrue(task._label(team, HEADER, "solo"))
                self.assertTrue(task._label(team, (210, 171, 880, 284), "boss_2"))
                self.assertTrue(task._cost_matches(team, (197, 667, 840, 808), BOSSES[2]))
                self.assertTrue(task._label(team, (1370, 886, 1790, 990), "start"))
                claimed, button = task._claim(chest, BOSSES[2], before)
                self.assertEqual(claimed, before)
                self.assertAlmostEqual(button.center()[0] * 1920 / width, 1399, delta=4)
                self.assertIsNone(task._claim(chest, BOSSES[2], Resources(1, 163)))
                self.assertIsNone(task._result_button(result, BOSSES[1]))
                back = task._result_button(result, BOSSES[2])
                self.assertIsNotNone(back)
                self.assertAlmostEqual(back.center()[0] * 1920 / width, 1281, delta=4)
                defeat = read("defeat")
                self.assertTrue(task._failed(defeat))
                self.assertFalse(task._failed(result))
                task.next_frame = Mock(side_effect=[defeat, board])
                task._ui_page_appear_in_frame = lambda page, f: page == page_main and f is board
                task._leave()
                task.click.assert_called_once()
                exit_button = task.click.call_args.args[0]
                self.assertAlmostEqual(exit_button.center()[0] * 1920 / width, 738, delta=8)
                task.click.reset_mock()


class WeeklyFlowTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.claims = self.root / "daily" / "weekly_claims.json"
        self.enterContext(patch.object(weekly, "WEEKLY_CLAIMS_FILE", self.claims))
        self.now = 0
        self.actions = []
        task = self.task = make_task()
        task.active_time = lambda: self.now
        task.is_loading_screen = lambda f: f == "loading"
        task.click = task.send_key = lambda button: self.actions.append((self.now, button))
        task._game_auto_combat_enabled = lambda f: {"fight": False, "reward": False, "auto": True}.get(f)
        task._result_button = lambda f, boss: "return" if f == "result" else None
        task._resources = lambda f: {
            "board": Resources(2, 90),
            "low": Resources(2, 39),
            "empty": Resources(0, 100),
            "paid": Resources(1, 50),
        }.get(f)
        task._label = lambda f, bounds, key: {
            "commission": {"title": "weekly"} if bounds != HEADER else {},
            "other_boss": {"title": True, "boss_1": "card"} if bounds[0] == 31 else {"title": True, "solo": "solo"},
            "board": {"title": True, "boss_1": True, "solo": "solo"},
            "low": {"title": True},
            "empty": {"title": True},
            "paid": {"title": True},
            "wrong": {"solo": True, "boss_2": True},
            "team": {"solo": True, "boss_1": True, "start": True},
        }.get(f, {}).get(key)
        task._ui_page_appear_in_frame = lambda p, f: (p, f) in ((page_main, "main"), (page_commission, "commission"))
        task._boxes = Mock(return_value=[])
        task._read_power = Mock(return_value=90)
        task._cost_matches = Mock(return_value=True)
        task.find_button = Mock(return_value="start")
        task.ocr = lambda frame, box: [Box(0, 0, 1, 1, name="打开宝箱" if frame == "reward" else "")]
        task._claim = lambda f, boss, before: {
            "chest": (Resources(2, 90), "claim"),
            "changed": (Resources(2, 50), "claim"),
        }.get(f)

    def frames(self, *timed_frames):
        def stream():
            for self.now, frame in timed_frames:
                yield frame
            self.fail("目标已达仍取帧")

        self.task.next_frame = Mock(side_effect=stream())

    def daily(self):
        task = self.task
        daily = DailyTask(task.executor, task._app)
        task.executor.onetime_tasks = [daily, task]
        daily.config = {
            **daily.default_config,
            "家园每日": False,
            "孵化奇波": False,
            "自动周本": True,
            "委托每日": True,
            "等待制作出售": False,
            "生成汇总文件": False,
        }
        daily.log_info = Mock()
        daily.ensure_main = Mock()
        daily.screenshot = Mock()
        daily.commission_daily.run = Mock()
        return daily

    def test_daily_preserves_claimed_position_in_the_standalone_queue(self):
        task = self.task
        task.config = Config("weekly", task.default_config, folder=str(self.root))
        daily = self.daily()
        task._enter = Mock(side_effect=[Resources(2, 90), None])
        task._fight_commission = Mock(return_value=True)
        self.frames((1, "reward"), (3, "result"), (6, "paid"), (8, "main"))
        daily.run()
        saved = Config("weekly", task.default_config, folder=str(self.root))
        self.assertEqual(WeeklyQueue.load(saved[QUEUE_KEY]), WeeklyQueue(cursor=1))
        self.assertFalse(self.claims.exists())
        self.assertEqual(daily.daily_runner.final_summary["per_round"][0]["success"], ["自动周本", "委托每日"])

    def test_exhausted_week_skips_only_daily_weekly_step_and_manual_start_still_enters(self):
        self.frames((1, "empty"), (2, "empty"), (3, "main"))
        self.daily().run()
        self.assertTrue(self.claims.exists())

        daily = self.daily()
        self.frames()
        daily.run()
        self.task.next_frame.assert_not_called()
        daily.ensure_main.assert_called_once_with(time_out=90)
        daily.commission_daily.run.assert_called_once_with()
        report = daily.daily_runner.final_summary["per_round"][0]
        self.assertIn("自动周本", report["skipped"])
        self.assertEqual(report["success"], ["委托每日"])
        self.assertTrue(daily.config["自动周本"])

        self.frames((4, "main"), (6, "empty"), (7, "empty"), (8, "main"))
        self.task.run()
        self.assertEqual(self.actions, [(4, "f4")])

    def test_daily_applies_last_claim_to_the_right_login_and_resumes_at_reset(self):
        reset = datetime(2027, 1, 3, 20, tzinfo=UTC)
        daily = self.daily()
        daily.config["多账户模式"] = True
        events = []

        def rounds(**kwargs):
            for index, account in enumerate(("a", "b")):
                with daily.use_account(AccountScope(account)):
                    yield index, 2

        daily.iter_multi_account_context = rounds
        daily.commission_daily.run = lambda: events.append(("daily", daily.current_account_id))
        with patch.object(weekly, "datetime") as clock:
            clock.now.side_effect = lambda zone: now.astimezone(zone)
            now = reset - timedelta(seconds=1)
            with self.task.use_account(AccountScope("a")):
                self.frames((1, "reward"), (3, "result"), (4, "empty"))
                self.task._settle(WeeklyQueue(), Resources(1, 50))
            self.task.run = lambda: events.append(("weekly", self.task.current_account_id))
            daily.run()
            self.assertEqual(events, [("daily", "a"), ("weekly", "b"), ("daily", "b")])
            first, second = daily.daily_runner.final_summary["per_round"]
            self.assertIn("自动周本", first["skipped"])
            self.assertIn("自动周本", second["success"])

            events.clear()
            now = reset
            daily.run()
            self.assertEqual(events, [("weekly", "a"), ("daily", "a"), ("weekly", "b"), ("daily", "b")])

    def test_daily_interrupted_last_claim_keeps_queue_progress_without_marking_exhausted(self):
        task = self.task
        task.config = Config("weekly", task.default_config, folder=str(self.root))
        daily = self.daily()
        task._enter = Mock(return_value=Resources(1, 50))
        task._fight_commission = Mock(return_value=True)
        self.frames((1, "reward"), (5, "auto"), (181, "unknown"))
        with self.assertRaises(TimeoutError):
            daily.run()
        saved = Config("weekly", task.default_config, folder=str(self.root))
        self.assertEqual(WeeklyQueue.load(saved[QUEUE_KEY]), WeeklyQueue(pending=1))
        self.assertFalse(self.claims.exists())

    def test_daily_updates_only_the_selected_accounts_queue(self):
        self.enterContext(
            patch.multiple(
                store,
                _STORE_PATH=str(self.root / "accounts.json"),
                _LEGACY_STORE_PATH=str(self.root / "old.json"),
                _CACHE_MTIME=store._UNSET,
                _CACHE_DATA=store._new_store(),
            )
        )
        queue = WeeklyQueue((2, 1))
        store.set_account_task_overrides("alice", "CommissionWeeklyTask", {QUEUE_KEY: queue.dump()})
        task = self.task
        daily = self.daily()
        daily.config["委托每日"] = False
        task._enter = Mock(side_effect=[Resources(2, 90), None])
        task._fight_commission = Mock(return_value=True)
        self.frames((1, "reward"), (3, "paid"), (4, "main"))
        with daily.use_account(AccountScope.load("alice")):
            daily.run()
        self.assertEqual([call.args[0].group for call in task._enter.call_args_list], [2, 1])
        self.assertEqual(AccountScope.load("alice").config_for(task)[QUEUE_KEY], queue.advance().dump())
        self.assertEqual(task.config[QUEUE_KEY], WeeklyQueue().dump())
        daily.commission_daily.run.assert_not_called()

    def test_entry_retries_only_on_confirmed_source_until_in_dungeon(self):
        self.frames(
            (1, "main"),
            (1.2, "main"),
            (3, "main"),
            (5, "main"),
            (7, None),
            (8, "unknown"),
            (9, "commission"),
            (11, "commission"),
            (13, "board"),
            (14, "board"),
            (16, "board"),
            (17, "board"),
            (19, "wrong"),
            (21, "team"),
            (22, "team"),
            (24, "team"),
            (25, "loading"),
            (27, "unknown"),
            (29, "fight"),
        )
        self.assertEqual(self.task._enter(BOSSES[1]), Resources(2, 90))
        self.assertEqual(
            self.actions,
            [
                (1, "f4"),
                (3, "f4"),
                (5, "f4"),
                (9, "weekly"),
                (11, "weekly"),
                (14, "solo"),
                (17, "solo"),
                (21, "start"),
                (24, "start"),
            ],
        )

    def test_card_selection_requires_the_right_detail_after_retries(self):
        resources = self.task._resources
        self.task._resources = lambda f: resources("board" if f == "other_boss" else f)
        self.frames(
            (1, "other_boss"),
            (2, "other_boss"),
            (4, "other_boss"),
            (5, "other_boss"),
            (7, "unknown"),
            (8, "board"),
            (9, "board"),
            (11, "team"),
            (12, "fight"),
        )
        self.assertEqual(self.task._enter(BOSSES[1]), Resources(2, 90))
        self.assertEqual(self.actions, [(2, "card"), (5, "card"), (9, "solo"), (11, "start")])

    def test_no_start_when_attempts_or_stamina_exhausted(self):
        for screen in ("low", "empty"):
            self.now = 0
            self.frames((1, "board"), (2, "unknown"), (4, screen), (4.5, screen), (6, "main"))
            self.task.run()
            self.assertEqual(self.actions, [])
            self.assertEqual(self.task.config, self.task.default_config)
            self.assertEqual(self.claims.exists(), screen == "empty")
        self.assertEqual(json.loads(self.claims.read_bytes()), {"cn:": weekly.weekly_reset_date()})

    def test_last_claim_records_its_week_even_if_the_result_spans_reset(self):
        reset = datetime(2027, 1, 3, 20, tzinfo=UTC)
        with patch.object(weekly, "datetime") as clock:
            clock.now.side_effect = lambda zone: now.astimezone(zone)
            now = reset - timedelta(seconds=1)
            before = Resources(1, 50)
            self.assertEqual(before.week, "2026-12-28")
            now = reset
            self.assertEqual(weekly.weekly_reset_date(), "2027-01-04")
            self.frames((1, "reward"), (3, "result"), (181, "unknown"))
            with self.assertRaises(TimeoutError):
                self.task._settle(WeeklyQueue(), before)
            self.assertEqual(json.loads(self.claims.read_bytes()), {"cn:": before.week})
            self.assertFalse(weekly.weekly_claims_exhausted(self.task))

    def test_last_claim_can_be_confirmed_on_the_board_without_a_result_screen(self):
        self.frames((1, "reward"), (3, "empty"))
        self.assertEqual(self.task._settle(WeeklyQueue(), Resources(1, 50)), WeeklyQueue(cursor=1))
        self.assertEqual(json.loads(self.claims.read_bytes()), {"cn:": weekly.weekly_reset_date()})

    def test_saved_claims_follow_server_and_account_until_monday_reset(self):
        reset = datetime(2027, 1, 3, 20, tzinfo=UTC)
        with patch.object(weekly, "datetime") as clock:
            clock.now.side_effect = lambda zone: now.astimezone(zone)
            now = reset - timedelta(days=5)
            with self.task.use_account(AccountScope("a")):
                self.frames((1, "empty"), (2, "empty"), (3, "main"))
                self.task.run()
            now = reset - timedelta(seconds=1)
            restarted = make_task()
            with restarted.use_account(AccountScope("b")):
                self.assertFalse(weekly.weekly_claims_exhausted(restarted))
                restarted._record_exhausted(weekly.weekly_reset_date())
            with restarted.use_account(AccountScope("a")):
                self.assertTrue(weekly.weekly_claims_exhausted(restarted))
                window = restarted.executor.device_manager.hwnd_window
                window.exe_full_path = "AzurPromiliaJP.exe"
                self.assertFalse(weekly.weekly_claims_exhausted(restarted))
                window.exe_full_path = "AzurPromilia.exe"
                now = reset
                self.assertFalse(weekly.weekly_claims_exhausted(restarted))

    def test_retry_claim_and_return_advance_exactly_once(self):
        self.frames(
            (1, "reward"),
            (1.1, "reward"),
            (3, "reward"),
            (5, "auto"),
            (7, "reward"),
            (8, "chest"),
            (9, "chest"),
            (11, "chest"),
            (13, "chest"),
            (14, "loading"),
            (16, "chest"),
            (18, "result"),
            (20, "result"),
            (21, "loading"),
            (22, "paid"),
        )
        self.assertEqual(self.task._settle(WeeklyQueue(), Resources(2, 90)), WeeklyQueue(cursor=1))
        self.assertEqual(
            self.actions,
            [(1, "f1"), (3, "f1"), (8, "claim"), (11, "claim"), (13, "claim"), (18, "return"), (20, "return")],
        )
        self.assertEqual(WeeklyQueue.load(self.task.config[QUEUE_KEY]), WeeklyQueue(cursor=1))

    def test_game_auto_claim_can_skip_the_chest_and_wrap_the_queue(self):
        self.frames((1, "reward"), (2, "loading"), (3, "result"), (6, "paid"))
        self.assertEqual(self.task._settle(WeeklyQueue(cursor=2), Resources(2, 90)), WeeklyQueue())
        self.assertEqual(self.actions, [(1, "f1"), (3, "return")])
        self.assertEqual(WeeklyQueue.load(self.task.config[QUEUE_KEY]), WeeklyQueue())

    def test_reward_is_saved_even_if_return_to_board_times_out(self):
        self.frames((1, "chest"), (3, "result"), (4, "chest"), (7, "board"), (181, "unknown"))
        with self.assertRaises(TimeoutError):
            self.task._settle(WeeklyQueue(), Resources(2, 90))
        self.assertEqual(self.actions, [(1, "claim"), (3, "return")])
        self.assertEqual(WeeklyQueue.load(self.task.config[QUEUE_KEY]), WeeklyQueue(cursor=1))

    def test_auto_claim_interrupted_after_toggle_needs_review(self):
        self.frames((1, "reward"), (5, "auto"), (181, "unknown"))
        with self.assertRaises(TimeoutError):
            self.task._settle(WeeklyQueue(), Resources(2, 90))
        self.assertEqual(WeeklyQueue.load(self.task.config[QUEUE_KEY]), WeeklyQueue(pending=2))
        self.task.run()
        self.assertEqual(self.actions, [(1, "f1")])

    def test_defeat_only_retries_exit_on_the_failure_page(self):
        self.task._failed = lambda f: f == "defeat"
        self.task._boxes = lambda f, bounds: [Box(0, 0, 1, 1, name="退出挑战")] if f == "defeat" else []
        self.task.click = lambda b: self.actions.append((self.now, b.name))
        auto = Mock()
        self.task.get_task_by_class = Mock(return_value=auto)
        self.frames(
            (1, "unknown"),
            (2, "defeat"),
            (3, "defeat"),
            (3.1, "defeat"),
            (5, "defeat"),
            (7, "defeat"),
            (8, "loading"),
            (10, "unknown"),
            (12, "board"),
            (14, "main"),
        )
        with patch("src.tasks.onetime.commission_weekly_task.Combat") as combat:
            self.assertFalse(self.task._fight_commission(failed=self.task._failed))
            combat.assert_called_once_with(self.task, auto_lock_by_default=True, flash_settings=auto._flash_settings)
        self.task._leave()
        self.assertEqual(self.actions, [(3, "退出挑战"), (5, "退出挑战"), (7, "退出挑战"), (12, "esc")])

    def test_ambiguous_payment_never_resubmits_or_replays_on_restart(self):
        for changed in ("unknown", "changed", "loading"):
            with self.subTest(changed=changed):
                self.now = 0
                self.actions.clear()
                self.frames((1, "chest"), (2, changed), (4, "chest"), (181, "unknown"))
                with self.assertRaises(TimeoutError):
                    self.task._settle(WeeklyQueue(), Resources(2, 90))
                self.assertEqual(WeeklyQueue.load(self.task.config[QUEUE_KEY]), WeeklyQueue(pending=2))
                self.task.run()
                self.assertEqual(self.actions, [(1, "claim")])

    def test_failed_boss_stops_run_and_is_first_on_restart(self):
        task = self.task
        task._enter = Mock(return_value=Resources(2, 90))
        task._fight_commission = Mock(side_effect=[True, False, False])
        task._leave = Mock()
        self.frames((1, "chest"), (3, "result"), (6, "paid"))
        task.run()
        self.assertEqual(WeeklyQueue.load(task.config[QUEUE_KEY]), WeeklyQueue(cursor=1))
        task.run()
        self.assertEqual([c.args[0].group for c in task._enter.call_args_list], [1, 2, 2])
        self.assertEqual(task._leave.call_count, 2)
        self.assertFalse(self.claims.exists())
