"""用物理按键事件和可推进的时钟验证自动冲刺，不安装系统钩子。"""

import heapq
import json
import tempfile
import threading
import unittest
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

import win32api
import win32con
from ok import ExitEvent, Handler, og
from ok.ui.qt.tasks.config_editors import NumberEditor
from ok.ui.qt.tasks.config_form import ConfigForm
from ok.util.config import Config
from pynput.keyboard import Key, KeyCode
from PySide6.QtWidgets import QApplication

from src.gui.account_config_tab import InMemoryConfig
from src.interaction.game_interaction import GameInteraction
from src.tasks.trigger import auto_sprint_task as sprint

COUNT = sprint.CHAR_COUNT_CONFIG_KEY
LEFT, RIGHT = win32con.VK_LSHIFT, win32con.VK_RSHIFT
DOWN, UP = win32con.WM_KEYDOWN, win32con.WM_KEYUP
ONE, TWO, THREE = (KeyCode.from_vk(ord(digit)) for digit in "123")


class ManualHandler:
    def __init__(self):
        self.now = 0.0
        self.queue = []
        self.order = count()

    def post(self, callback, delay):
        heapq.heappush(self.queue, (self.now + delay, next(self.order), callback))

    def advance_to(self, target):
        while self.queue and self.queue[0][0] <= target:
            self.now, _, callback = heapq.heappop(self.queue)
            callback()
        self.now = target

    def stop(self):
        self.queue.clear()

    def join(self):
        pass


class TestAutoSprintTask(unittest.TestCase):
    def setUp(self):
        self.handler = ManualHandler()
        self.handler_factory = self.enterContext(patch.object(sprint, "Handler", return_value=self.handler))
        self.enterContext(patch.object(sprint, "monotonic", side_effect=lambda: self.handler.now))
        self.enterContext(patch.object(sprint, "KEY_DOWN_SECONDS", 0))
        self.enterContext(patch("ok.task.task.communicate"))
        self.listeners = self.enterContext(patch.object(sprint.keyboard, "Listener"))
        self.listeners.return_value.is_alive.return_value = True
        self.keys = self.enterContext(patch.object(sprint, "Controller")).return_value
        self.mouse_listeners = self.enterContext(patch.object(sprint.mouse, "Listener"))
        self.mouse_listeners.return_value.is_alive.return_value = True
        self.mouse = self.enterContext(patch.object(sprint.mouse, "Controller")).return_value
        self.mouse.position = (200, 100)
        self.foreground = self.enterContext(patch.object(sprint.win32gui, "GetForegroundWindow", return_value=42))
        self.target = self.enterContext(patch.object(sprint.win32gui, "WindowFromPoint", return_value=42))
        self.enterContext(patch.object(sprint.win32gui, "IsChild", return_value=False))
        self.enterContext(patch.object(sprint.win32gui, "GetClientRect", return_value=(0, 0, 800, 600)))
        self.enterContext(patch.object(sprint.win32gui, "ScreenToClient", side_effect=lambda _hwnd, point: point))
        self.posts = self.enterContext(patch.object(sprint.win32gui, "PostMessage"))
        self.executor = MagicMock(paused=False, exclusive_owner=None, exit_event=ExitEvent())
        window = SimpleNamespace(hwnd=42, top_hwnd=42, visible_monitors=[])
        self.executor.device_manager.hwnd_window = window
        self.executor.interaction = GameInteraction(MagicMock(width=800, height=600), window)
        self.app = SimpleNamespace(tr=str)
        self.task = sprint.AutoSprintTask(self.executor, self.app)
        self.task.config = dict(self.task.default_config)
        self.addCleanup(self.task.on_destroy)

    def key(self, msg, vk=LEFT, flags=0, scan=0):
        callback = self.listeners.call_args.kwargs["win32_event_filter"]
        return callback(msg, SimpleNamespace(vkCode=vk, flags=flags, scanCode=scan))

    def presses(self):
        return [args[0] for args, _ in self.keys.press.call_args_list]

    def mouse_event(self, msg, number=0, flags=0):
        callback = self.mouse_listeners.call_args.kwargs["win32_event_filter"]
        x, y = self.mouse.position
        return callback(msg, SimpleNamespace(flags=flags, mouseData=number << 16, pt=SimpleNamespace(x=x, y=y)))

    def test_mouse_sprint_follows_right_or_selected_side_button(self):
        layout = {"lshift": "mouse_right", "1": "z"}
        self.enterContext(patch.object(sprint, "binding", side_effect=lambda action: layout.get(action, action)))
        for physical, down, up, number in (
            ("mouse_right", win32con.WM_RBUTTONDOWN, win32con.WM_RBUTTONUP, 0),
            ("mouse4", 0x020B, 0x020C, 1), ("mouse5", 0x020B, 0x020C, 2),
        ):
            with self.subTest(physical=physical):
                layout["lshift"] = physical
                self.task.enable()
                self.mouse_event(down, number, flags=1)
                self.mouse_event(0x020B, 1 if number != 1 else 2)
                self.assertFalse(self.handler.queue)
                self.mouse_event(down, number)
                self.handler.advance_to(self.handler.now + .76)
                pos = win32api.MAKELONG(200, 100)
                flags = {0: 2, 1: 0x10020, 2: 0x20040}[number]
                self.assertEqual(self.posts.call_args_list, [
                    call(42, down, flags, pos), call(42, up, number << 16, pos),
                ])
                self.assertEqual(self.presses(), [KeyCode.from_vk(ord("Z"))])
                self.mouse_event(up, number)
                self.handler.advance_to(self.handler.now + 1)
                self.assertFalse(self.handler.queue)
                self.task.disable()
                self.keys.reset_mock()
                self.mouse.reset_mock()
                self.posts.reset_mock()
        self.listeners.assert_not_called()

    def test_extended_keys_keep_their_identity_for_takeover_and_party_switch(self):
        layout = {}
        self.enterContext(patch.object(sprint, "binding", side_effect=lambda action: layout.get(action, action)))
        for trigger, slot, expected_trigger, expected_slot in (
            ("rctrl", "up", Key.ctrl_r, Key.up),
            ("left", "delete", Key.left, Key.delete),
            ("right", "down", Key.right, Key.down),
        ):
            with self.subTest(trigger=trigger, slot=slot):
                layout.update({"lshift": trigger, "1": slot})
                self.task.enable()
                self.key(DOWN, sprint.VK[trigger], flags=win32con.LLKHF_EXTENDED)
                self.handler.advance_to(self.handler.now + .76)
                self.key(UP, sprint.VK[trigger], flags=win32con.LLKHF_EXTENDED)
                self.assertEqual(self.keys.mock_calls, [
                    call.release(expected_trigger), call.press(expected_slot), call.release(expected_slot),
                    call.press(expected_trigger), call.release(expected_trigger),
                ])
                self.task.disable()
                self.keys.reset_mock()

    def test_mouse_trigger_outside_client_or_leaving_before_takeover_passes_through(self):
        self.enterContext(patch.object(sprint, "binding", side_effect=lambda a: "mouse_right" if a == "lshift" else a))
        self.task.enable()
        for at_down, at_takeover in ((99, 42), (42, 99)):
            with self.subTest(at_down=at_down, at_takeover=at_takeover):
                self.target.return_value = at_down
                self.mouse_event(win32con.WM_RBUTTONDOWN)
                self.target.return_value = at_takeover
                self.handler.advance_to(self.handler.now + .8)
                self.mouse_event(win32con.WM_RBUTTONUP)
                self.mouse.press.assert_not_called()
                self.mouse.release.assert_not_called()
                self.keys.press.assert_not_called()
                self.mouse_listeners.return_value.suppress_event.assert_not_called()

    def test_rebound_mouse_slot_does_not_click_outside_game_client(self):
        self.enterContext(patch.object(sprint, "binding", side_effect=lambda a: "mouse5" if a == "1" else a))
        self.task.enable()
        self.key(DOWN)
        # The window under the pointer is still the game, but this point is on its title bar.
        self.mouse.position = (200, -5)
        self.handler.advance_to(.6)
        self.mouse.position = (200, 100)
        self.handler.advance_to(1.2)
        self.key(UP)
        self.mouse.press.assert_not_called()
        self.mouse.release.assert_not_called()
        self.posts.assert_not_called()
        self.assertFalse(self.handler.queue)

    def test_rebound_mouse_slot_releases_original_recipient_after_switch(self):
        self.enterContext(patch.object(sprint, "binding", side_effect=lambda a: "mouse5" if a == "1" else a))
        self.task.enable()
        self.key(DOWN)
        hold = self.task._input._hold

        def switch_foreground(_timeout):
            self.foreground.return_value = self.target.return_value = 99
            self.executor.interaction = None
            hold.released.set()

        with patch.object(hold.released, "wait", side_effect=switch_foreground):
            self.handler.advance_to(.51)
        pos = win32api.MAKELONG(200, 100)
        self.assertEqual(self.posts.call_args_list, [
            call(42, 0x20B, 0x20040, pos), call(42, 0x20C, 0x20000, pos),
        ])
        self.mouse.release.assert_not_called()
        self.assertFalse(self.handler.queue)

    def test_repeat_passed_after_focus_loss_keeps_its_release_during_rebind(self):
        layout = {"lshift": "f"}
        self.enterContext(patch.object(sprint, "binding", side_effect=lambda a: layout.get(a, a)))
        self.task.enable()
        self.key(DOWN, ord("F"))
        self.handler.advance_to(.51)
        self.foreground.return_value = 99
        self.key(DOWN, ord("F"))
        layout["lshift"] = "g"
        self.task.run()
        self.key(UP, ord("F"))
        self.listeners.return_value.suppress_event.assert_not_called()
        self.task.run()
        self.assertEqual(self.task._input.trigger, "g")

    def test_repeat_during_takeover_cannot_restore_stale_key_ownership(self):
        layout = {"lshift": "f"}
        self.enterContext(patch.object(sprint, "binding", side_effect=lambda a: layout.get(a, a)))
        self.task.enable()
        self.key(DOWN, ord("F"))

        def repeat_while_releasing(_key):
            self.foreground.return_value = 99
            self.key(DOWN, ord("F"))

        self.keys.release.side_effect = repeat_while_releasing
        self.handler.advance_to(.51)
        layout["lshift"] = "g"
        self.task.run()
        self.key(UP, ord("F"))
        self.listeners.return_value.suppress_event.assert_not_called()
        self.keys.press.assert_not_called()

    def test_rebind_keeps_old_mouse_hook_until_its_physical_release(self):
        layout = {"lshift": "mouse4"}
        self.enterContext(patch.object(sprint, "binding", side_effect=lambda a: layout.get(a, a)))
        self.task.enable()
        self.mouse_event(0x020B, 1)
        self.handler.advance_to(.51)
        self.mouse.release.assert_called_once_with(sprint.mouse.Button.x1)
        layout["lshift"] = "f"
        self.task.run()
        self.handler.advance_to(2)
        self.mouse_listeners.return_value.stop.assert_not_called()
        self.mouse.press.assert_not_called()
        self.mouse_event(0x020C, 1)
        self.mouse_listeners.return_value.suppress_event.assert_called_once()
        self.task.run()
        self.mouse_listeners.return_value.stop.assert_called_once()
        self.listeners.assert_called_once()
        self.key(DOWN, ord("F"))
        self.handler.advance_to(2.51)
        self.assertEqual(self.presses(), [ONE, ONE])
        self.key(UP, ord("F"))

    def test_rebind_before_takeover_leaves_short_press_paired(self):
        layout = {"lshift": "mouse_right"}
        self.enterContext(patch.object(sprint, "binding", side_effect=lambda a: layout.get(a, a)))
        self.task.enable()
        self.mouse_event(win32con.WM_RBUTTONDOWN)
        layout["lshift"] = "f"
        self.task.run()
        self.handler.advance_to(1)
        self.mouse_event(win32con.WM_RBUTTONUP)
        self.mouse.release.assert_not_called()
        self.keys.press.assert_not_called()
        self.mouse_listeners.return_value.suppress_event.assert_not_called()
        self.task.run()
        self.listeners.assert_called_once()

    def test_settings_show_party_size_and_intervals_with_bounds_and_default(self):
        self.assertEqual(self.task.default_config, {"_enabled": False, COUNT: 2, sprint.SPRINT_GAP: 150, sprint.SWITCH_GAP: 1000, sprint.SPRINT_AFTER_SWITCH_KEY: 250})
        self.assertFalse(self.task.needs_frame)
        app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])
        values = InMemoryConfig(self.task.default_config, self.task.default_config)
        with patch.object(og, "app", self.app):
            form = ConfigForm(
                self.task, values, self.task.default_config, self.task.config_description, self.task.config_type
            )
            self.assertEqual(
                list(form.config_widget_by_key),
                [COUNT, sprint.SPRINT_GAP, sprint.SWITCH_GAP, sprint.SPRINT_AFTER_SWITCH_KEY],
            )
            for key, default, saved in (
                (sprint.SPRINT_GAP, 150, 350),
                (sprint.SWITCH_GAP, 1000, 1300),
                (sprint.SPRINT_AFTER_SWITCH_KEY, 250, 500),
            ):
                timing_editor = form.config_widget_by_key[key]
                self.assertIsInstance(timing_editor, NumberEditor)
                self.assertEqual(timing_editor.spin_box.value(), default)
                timing_editor.spin_box.setValue(saved)
                self.assertEqual(values[key], saved)
            editor = form.config_widget_by_key[COUNT]
            self.assertIsInstance(editor, NumberEditor)
            self.assertEqual(editor.spin_box.value(), 2)
            editor.spin_box.setValue(0)
            self.assertEqual(values[COUNT], 1)
            editor.spin_box.setValue(4)
            self.assertEqual(values[COUNT], 3)
            form.deleteLater()
            app.processEvents()

    def test_configured_after_switch_delay_is_clamped(self):
        self.task.config[sprint.SPRINT_AFTER_SWITCH_KEY] = 500
        self.assertEqual(self.task.sprint_after_switch(), 0.5)
        self.task.config[sprint.SPRINT_AFTER_SWITCH_KEY] = 10
        self.assertEqual(self.task.sprint_after_switch(), 0.05)
        self.task.config[sprint.SPRINT_AFTER_SWITCH_KEY] = 9999
        self.assertEqual(self.task.sprint_after_switch(), 2.0)

    def test_saved_counts_and_enabled_flag_survive_upgrade(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(Config, "config_folder", folder), patch(
            "src.core.config_migration.get_relative_path", return_value=str(Path(folder) / "AutoSprintTask.json")
        ):
            path = Path(folder) / "AutoSprintTask.json"
            for saved, expected in ((1, 1), (2, 2), (3, 3), (4, 3), (0, 1), (True, 2), ("bad", 2)):
                with self.subTest(saved=saved):
                    path.write_text(
                        json.dumps({"_enabled": True, COUNT: saved, "Shift冲刺模式": False}), encoding="utf-8"
                    )
                    self.task.load_config()
                    self.assertEqual(self.task.char_count(), expected)
                    self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"_enabled": True, COUNT: expected, sprint.SPRINT_GAP: 150, sprint.SWITCH_GAP: 1000, sprint.SPRINT_AFTER_SWITCH_KEY: 250})

    def test_legacy_sprint_interval_preserved(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(Config, "config_folder", folder), patch(
            "src.core.config_migration.get_relative_path", return_value=str(Path(folder) / "AutoSprintTask.json")
        ):
            path = Path(folder) / "AutoSprintTask.json"
            path.write_text(json.dumps({"冲刺间隔 (ms)": 100, COUNT: 2}), encoding="utf-8")
            self.task.load_config()
            self.assertEqual(self.task.interval_ms(sprint.SPRINT_GAP), 100)
            self.assertEqual(self.task.interval_ms(sprint.SWITCH_GAP), 1000)

    def test_configured_intervals_drive_independent_deadlines(self):
        self.task.config.update({sprint.SPRINT_GAP: 350, sprint.SWITCH_GAP: 1300})
        self.task.enable()
        self.key(DOWN)
        self.handler.advance_to(0.75)
        self.assertEqual(self.presses(), [ONE, Key.shift_l])
        self.handler.advance_to(1.09)
        self.assertEqual(self.presses(), [ONE, Key.shift_l])
        self.handler.advance_to(1.11)
        self.assertEqual(self.presses(), [ONE, Key.shift_l, Key.shift_l])
        self.handler.advance_to(1.79)
        self.assertNotIn(TWO, self.presses())
        self.handler.advance_to(1.81)
        self.assertIn(TWO, self.presses())

    def test_short_press_other_keys_and_injected_events_pass_through(self):
        self.task.enable()
        for msg in (DOWN, UP):
            self.key(msg, ord("W"))
            self.key(msg, flags=win32con.LLKHF_INJECTED)
            self.key(msg, RIGHT, flags=win32con.LLKHF_LOWER_IL_INJECTED)
        self.assertFalse(self.handler.queue)
        self.key(DOWN)
        self.handler.advance_to(0.49)
        self.key(UP)
        self.handler.advance_to(1)
        self.assertFalse(self.keys.mock_calls)
        self.listeners.return_value.suppress_event.assert_not_called()

    def test_configured_three_slots_rotate_with_sprints_between_switches(self):
        self.task.config.update({COUNT: 3, sprint.SPRINT_GAP: 200, sprint.SWITCH_GAP: 700})
        self.task.enable()
        self.key(DOWN)
        self.handler.advance_to(0.49)
        self.keys.press.assert_not_called()
        self.handler.advance_to(0.5)
        self.assertEqual(self.keys.mock_calls, [call.release(Key.shift_l), call.press(ONE), call.release(ONE)])
        self.handler.advance_to(0.749)
        self.assertEqual(self.presses(), [ONE])
        self.handler.advance_to(2.61)
        shifts = [Key.shift_l] * 3
        self.assertEqual(self.presses(), [ONE, *shifts, TWO, *shifts, THREE, *shifts, ONE])

    def test_late_callback_sprints_before_switching_and_does_not_catch_up_in_a_burst(self):
        self.task.config.update({sprint.SPRINT_GAP: 200, sprint.SWITCH_GAP: 700})
        self.task.enable()
        self.key(DOWN)
        self.handler.advance_to(0.5)
        _, _, delayed_sprint = heapq.heappop(self.handler.queue)
        self.handler.now = 5
        delayed_sprint()
        self.handler.advance_to(5.19)
        self.assertEqual(self.presses(), [ONE, Key.shift_l])
        self.handler.advance_to(5.46)
        self.assertEqual(self.presses(), [ONE, Key.shift_l, Key.shift_l, Key.shift_l, TWO])

    def test_default_two_characters_and_live_count_change(self):
        self.task.enable()
        self.key(DOWN)
        self.handler.advance_to(2.51)
        self.assertEqual([key for key in self.presses() if key != Key.shift_l], [ONE, TWO, ONE])
        self.task.config[COUNT] = 1
        self.keys.reset_mock()
        self.handler.advance_to(3.5)
        self.assertTrue(self.presses())
        self.assertEqual(set(self.presses()), {Key.shift_l})

    def test_one_character_sprints_without_number_keys(self):
        self.task.config[COUNT] = 1
        self.task.enable()
        self.key(DOWN, RIGHT)
        self.handler.advance_to(1.01)
        self.assertEqual(self.presses(), [Key.shift_l] * 4)
        self.assertEqual(self.keys.mock_calls[0], call.release(Key.shift_r))
        self.key(UP, RIGHT)
        self.handler.advance_to(2)
        self.assertEqual(len(self.presses()), 4)

    def test_both_shift_keys_share_one_hold_and_only_physical_shift_is_suppressed(self):
        self.task.enable()
        self.key(win32con.WM_SYSKEYDOWN, win32con.VK_SHIFT, scan=0x36)
        self.key(DOWN, LEFT)
        self.key(DOWN, RIGHT)
        self.assertEqual(len(self.handler.queue), 1)
        self.handler.advance_to(0.5)
        self.assertCountEqual(self.keys.mock_calls[:2], [call.release(Key.shift_l), call.release(Key.shift_r)])
        suppress = self.listeners.return_value.suppress_event
        self.key(DOWN, ord("W"))
        self.key(UP, flags=win32con.LLKHF_INJECTED)
        suppress.assert_not_called()
        self.key(DOWN, RIGHT)
        self.key(win32con.WM_SYSKEYUP, RIGHT)
        self.assertEqual(suppress.call_count, 2)
        self.handler.advance_to(0.76)
        self.assertEqual(self.presses(), [ONE, Key.shift_l])
        self.key(UP, LEFT)
        self.assertEqual(suppress.call_count, 3)
        self.handler.advance_to(2)
        self.assertEqual(self.presses(), [ONE, Key.shift_l])

    def test_repress_starts_a_new_hold_even_with_an_old_callback_queued(self):
        self.task.enable()
        self.key(DOWN)
        self.handler.advance_to(0.3)
        self.key(UP)
        self.key(DOWN)
        self.handler.advance_to(0.79)
        self.keys.press.assert_not_called()
        self.handler.advance_to(0.81)
        self.assertEqual(self.presses(), [ONE])
        self.key(UP)
        self.key(DOWN)
        self.handler.advance_to(1.32)
        self.assertEqual(self.presses(), [ONE, ONE])

    def test_release_during_key_down_pairs_the_release_and_cancels_followup(self):
        self.task.enable()
        self.keys.press.side_effect = lambda _: self.key(UP)
        self.key(DOWN)
        self.handler.advance_to(2)
        self.assertEqual(self.keys.mock_calls, [call.release(Key.shift_l), call.press(ONE), call.release(ONE)])
        self.assertFalse(self.handler.queue)

    def test_physical_up_during_takeover_passes_before_synthetic_up_is_confirmed(self):
        self.task.enable()
        self.keys.release.side_effect = lambda _: self.key(UP)
        self.key(DOWN)
        self.handler.advance_to(1)
        self.listeners.return_value.suppress_event.assert_not_called()
        self.keys.press.assert_not_called()

    def test_second_shift_pressed_after_takeover_keeps_sprinting_until_both_are_up(self):
        self.task.enable()
        self.key(DOWN)
        self.handler.advance_to(0.5)
        self.key(DOWN, RIGHT)
        self.key(UP, LEFT)
        self.handler.advance_to(0.76)
        self.key(UP, RIGHT)
        self.handler.advance_to(2)
        self.assertEqual(self.listeners.return_value.suppress_event.call_count, 3)
        self.assertEqual(self.presses(), [ONE, Key.shift_l])

    def test_focus_loss_during_takeover_prevents_first_slot(self):
        self.task.enable()
        self.keys.release.side_effect = lambda _: setattr(self.foreground, "return_value", 99)
        self.key(DOWN)
        self.handler.advance_to(1)
        self.keys.press.assert_not_called()
        self.key(UP)
        self.listeners.return_value.suppress_event.assert_not_called()

    def test_press_started_outside_game_requires_a_fresh_press(self):
        self.task.enable()
        self.foreground.return_value = 99
        self.key(DOWN)
        self.foreground.return_value = 42
        self.key(DOWN)
        self.handler.advance_to(1)
        self.assertFalse(self.keys.mock_calls)
        self.key(UP)
        self.key(DOWN)
        self.handler.advance_to(1.5)
        self.assertEqual(self.presses(), [ONE])

    def test_guards_cancel_an_active_cycle_until_shift_is_released(self):
        self.task.enable()
        for obj, attr, blocked in (
            (self.foreground, "return_value", 99),
            (self.task, "_paused", True),
            (self.executor, "paused", True),
            (self.executor, "exclusive_owner", "another task"),
            (self.executor, "interaction", None),
            (self.executor.device_manager, "hwnd_window", None),
        ):
            with self.subTest(guard=attr):
                self.keys.reset_mock()
                self.key(DOWN)
                self.handler.advance_to(self.handler.now + 0.51)
                self.assertEqual(self.presses(), [ONE])
                original = getattr(obj, attr)
                try:
                    setattr(obj, attr, blocked)
                    self.handler.advance_to(self.handler.now + 1)
                finally:
                    setattr(obj, attr, original)
                self.key(DOWN)
                self.handler.advance_to(self.handler.now + 1)
                self.assertEqual(self.presses(), [ONE])
                self.key(UP)

    def test_input_failure_releases_the_key_and_allows_next_hold(self):
        self.task.enable()
        self.key(DOWN)
        self.keys.press.side_effect = OSError("input failed")
        with self.assertRaises(OSError):
            self.handler.advance_to(0.5)
        self.keys.release.assert_called_with(ONE)
        self.key(UP)
        self.keys.press.side_effect = None
        self.key(DOWN)
        self.handler.advance_to(1.26)
        self.assertEqual(self.presses(), [ONE, ONE, Key.shift_l])

    def test_restore_disable_restart_and_destroy(self):
        self.task.on_create()
        self.listeners.assert_not_called()
        self.task.config["_enabled"] = True
        self.task.on_create()
        self.task.enable()
        self.task.run()
        self.listeners.assert_called_once()
        self.handler_factory.assert_called_once()
        old_filter = self.listeners.call_args.kwargs["win32_event_filter"]
        self.key(DOWN)
        self.handler.advance_to(0.5)
        self.task.disable()
        self.handler.advance_to(1)
        self.assertFalse(self.task.config["_enabled"])
        self.assertEqual(self.presses(), [ONE])
        self.task.enable()
        old_filter(DOWN, SimpleNamespace(vkCode=LEFT, flags=0))
        self.assertFalse(self.handler.queue)
        self.key(DOWN)
        self.handler.advance_to(1.5)
        self.task.on_destroy()
        self.task.run()
        self.handler.advance_to(3)
        self.assertEqual(self.listeners.call_count, 2)
        self.assertEqual(self.listeners.return_value.stop.call_count, 2)
        self.assertEqual(self.presses(), [ONE, ONE])

    def test_dead_listener_cancels_input_and_is_replaced_on_next_framework_run(self):
        self.task.enable()
        self.key(DOWN)
        self.handler.advance_to(0.5)
        self.listeners.return_value.is_alive.return_value = False
        self.handler.advance_to(2)
        self.assertEqual(self.presses(), [ONE])
        self.task.run()
        self.assertEqual(self.listeners.call_count, 2)
        self.listeners.return_value.is_alive.return_value = True
        self.key(DOWN)
        self.handler.advance_to(2.5)
        self.assertEqual(self.presses(), [ONE, ONE])

    def test_reenable_after_listener_stop_failure(self):
        self.task.enable()
        self.key(DOWN)
        self.listeners.return_value.stop.side_effect = OSError("stop failed")
        with patch.object(sprint.logger, "exception") as log:
            self.task.disable()
        log.assert_called_once()
        self.assertFalse(self.handler.queue)
        self.listeners.return_value.stop.side_effect = None
        self.task.enable()
        self.key(DOWN)
        self.handler.advance_to(0.5)
        self.assertEqual(self.presses(), [ONE])

    def test_real_handler_finishes_in_flight_key_release_on_disable(self):
        pressed = threading.Event()
        self.keys.press.side_effect = lambda _: pressed.set()
        with (
            patch.object(sprint, "Handler", Handler),
            patch.object(sprint, "HOLD_SECONDS", 0),
            patch.object(sprint, "KEY_DOWN_SECONDS", 5),
        ):
            self.task.enable()
            self.key(DOWN)
            self.assertTrue(pressed.wait(2))
            self.task.disable()
        self.assertEqual(self.keys.mock_calls, [call.release(Key.shift_l), call.press(ONE), call.release(ONE)])

    def test_executor_exit_cancels_pending_sprint(self):
        self.task.enable()
        self.key(DOWN)
        self.handler.advance_to(0.5)
        self.executor.exit_event.set()
        self.handler.advance_to(2)
        self.assertEqual(self.presses(), [ONE])
        self.assertFalse(self.handler.queue)


if __name__ == "__main__":
    unittest.main()
