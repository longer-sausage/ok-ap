import unittest
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import pywintypes
import win32api
import win32con
import win32gui
from ok import og
from ok.ui.qt.settings.config_section import ConfigSection
from ok.util.config import Config
from PySide6.QtWidgets import QApplication

from src.char.base_char import BaseChar, SkillCastResult
from src.interaction import game_interaction
from src.interaction.game_bindings import ACTIONS, DEFAULTS, GAME_KEYS, binding
from src.interaction.game_interaction import GameInteraction


class TestGameKeybindings(unittest.TestCase):
    def setUp(self):
        self.values = DEFAULTS.copy()
        config = SimpleNamespace(get_config=lambda option: self.values)
        self.enterContext(patch.object(og, "global_config", config, create=True))

    def make_interaction(self):
        self.desktop = self.enterContext(patch.object(game_interaction.mouse, "Controller")).return_value
        self.desktop.position = (100, 100)
        self.enterContext(patch.object(game_interaction, "active_and_send_mouse_delta"))
        self.foreground = self.enterContext(patch.object(win32gui, "GetForegroundWindow", return_value=42))
        self.target = self.enterContext(patch.object(win32gui, "WindowFromPoint", return_value=42))
        self.enterContext(patch.object(win32gui, "IsChild", side_effect=lambda root, child: (root, child) == (42, 45)))
        self.enterContext(patch.object(win32gui, "GetClientRect", return_value=(0, 0, 800, 600)))
        self.enterContext(patch.object(win32gui, "ScreenToClient", side_effect=lambda hwnd, point: point))
        self.post = self.enterContext(patch.object(win32gui, "PostMessage"))
        window = SimpleNamespace(hwnd=42, top_hwnd=42, visible_monitors=[])
        capture = Mock(width=800, height=600)
        capture.get_abs_cords.side_effect = lambda x, y: (x, y)
        interaction = GameInteraction(capture, window)
        interaction.try_activate = Mock()
        return interaction

    def test_skill_slot_stays_with_action_when_q_and_r_swap(self):
        self.values.update({ACTIONS["r"]: "Q", ACTIONS["q"]: "R"})
        for slot, physical in (("r", "q"), ("q", "r"), ("e", "e")):
            with self.subTest(slot=slot):
                char = Mock()
                char.action_frames.side_effect = [(1,), (2,)]
                char.skill_ready.side_effect = [True, False]
                char.task.active_time.return_value = 0
                self.assertEqual(BaseChar.cast_skill_once(char, slot, settle=0), SkillCastResult.CONFIRMED)
                self.assertEqual(char.skill_ready.call_args_list, [call(slot, frame=1), call(slot, frame=2)])
                char.task.send_key.assert_called_once_with(physical)

    def test_right_dodge_and_independent_side_button_counter(self):
        self.values[ACTIONS["lshift"]] = "Mouse Right"
        for label, button in (("Mouse 4 (X1)", "mouse4"), ("Mouse 5 (X2)", "mouse5")):
            with self.subTest(button=button):
                self.values[ACTIONS["mouse_right"]] = label
                char = Mock()
                self.assertTrue(BaseChar.dodge(char))
                self.assertTrue(BaseChar.block(char))
                self.assertEqual(char.task.click.call_args_list, [call(key="mouse_right", down_time=.08),
                                                                 call(key=button, down_time=.08)])
                char.task.send_key.assert_not_called()

    def test_windows_side_button_click_and_overlapping_holds(self):
        interaction = self.make_interaction()
        pos = win32api.MAKELONG(400, 300)
        interaction.click(key="x2", down_time=0)
        interaction.mouse_down(key="x1")
        interaction.mouse_down(key="x2")
        interaction.mouse_up(key="x1")
        interaction.mouse_up(key="x2")
        down, up = 0x020B, 0x020C
        self.assertEqual(self.post.call_args_list, [
            call(42, down, 0x20040, pos), call(42, up, 0x20000, pos),
            call(42, down, 0x10020, pos), call(42, down, 0x20060, pos),
            call(42, up, 0x10040, pos), call(42, up, 0x20000, pos),
        ])

    def test_foreground_action_sends_one_button_only_over_the_game(self):
        interaction = self.make_interaction()
        pos = win32api.MAKELONG(100, 100)
        for key, down, up, flags, released in (
            ("mouse_right", 0x204, 0x205, 2, 0),
            ("mouse4", 0x20B, 0x20C, 0x10020, 0x10000),
            ("mouse5", 0x20B, 0x20C, 0x20040, 0x20000),
        ):
            with self.subTest(key=key):
                interaction.click(key=key, down_time=0)
                self.assertEqual(self.post.call_args_list, [call(42, down, flags, pos), call(42, up, released, pos)])
                self.post.reset_mock()
        self.foreground.return_value = 43
        with self.assertRaises(RuntimeError):
            interaction.click(key="mouse_right")
        self.post.assert_not_called()

    def test_tap_and_hold_release_to_original_child_after_focus_changes(self):
        # Only foreground selection and hit testing are simulated. Both HWND queues are real.
        def window(parent=0):
            style = win32con.WS_CHILD if parent else win32con.WS_POPUP
            hwnd = win32gui.CreateWindowEx(0, "STATIC", "", style, 19, 23, 160, 140, parent, 0, 0, None)
            self.addCleanup(win32gui.DestroyWindow, hwnd)
            return hwnd

        game, other = window(), window()
        client = window(game)
        pos = win32api.MAKELONG(7, 9)
        source = win32gui.ClientToScreen(client, (7, 9))
        info = SimpleNamespace(hwnd=game, top_hwnd=game, visible_monitors=[])
        interaction = GameInteraction(Mock(width=160, height=140), info)
        interaction.mouse = Mock()
        self.enterContext(patch.object(game_interaction, "active_and_send_mouse_delta"))
        foreground = self.enterContext(patch.object(win32gui, "GetForegroundWindow"))
        target = self.enterContext(patch.object(win32gui, "WindowFromPoint"))

        def switch_windows():
            target.return_value = foreground.return_value = info.hwnd = info.top_hwnd = other
            interaction.mouse.position = (520, 300)

        for tap in (True, False):
            with self.subTest(tap=tap):
                foreground.return_value = info.hwnd = info.top_hwnd = game
                target.return_value = client
                interaction.mouse.position = source
                if tap:
                    with patch.object(game_interaction.time, "sleep", side_effect=lambda _: switch_windows()):
                        interaction.click(key="mouse4", down_time=.08)
                else:
                    self.assertTrue(interaction.mouse_down(key="mouse4"))
                    switch_windows()
                    interaction.mouse_up(key="mouse4")
                messages = [win32gui.PeekMessage(client, 0x20B, 0x20C, win32con.PM_REMOVE) for _ in range(2)]
                self.assertEqual([msg[:4] for found, msg in messages if found], [
                    (client, 0x20B, 0x10020, pos), (client, 0x20C, 0x10000, pos),
                ])
                for hwnd in (client, game, other):
                    self.assertFalse(win32gui.PeekMessage(hwnd, 0x20B, 0x20C, win32con.PM_REMOVE)[0])
        interaction.mouse.press.assert_not_called()
        interaction.mouse.release.assert_not_called()

    def test_refused_centered_input_leaves_pointer_at_original_position(self):
        interaction = self.make_interaction()
        self.desktop.position = (17, 29)
        self.target.side_effect = lambda point: 42 if point == (400, 300) else 99
        for tap in (True, False):
            with self.subTest(tap=tap):
                self.foreground.side_effect = [42, 99]
                if tap:
                    with self.assertRaises(RuntimeError):
                        interaction.click(key="mouse_right")
                else:
                    self.assertFalse(interaction.mouse_down(key="mouse_right"))
                self.assertEqual(self.desktop.position, (17, 29))
                self.post.assert_not_called()

    def test_overlap_between_game_button_and_menu_click(self):
        interaction = self.make_interaction()
        interaction.mouse_down(key="left")
        interaction.click(key="mouse4", down_time=0)
        interaction.mouse_up(key="left")
        self.assertEqual([c.args[2] for c in self.post.call_args_list], [1, 0x10021, 0x10001, 0])

    def test_tap_cannot_release_a_button_still_held_by_another_action(self):
        interaction = self.make_interaction()
        interaction.mouse_down(key="x1")
        interaction.click(key="mouse4", down_time=0)
        self.assertEqual([c.args[1] for c in self.post.call_args_list], [0x20B])
        interaction.mouse_up(key="x1")
        self.assertEqual([c.args[1] for c in self.post.call_args_list], [0x20B, 0x20C])

    def test_next_tap_retries_a_rejected_release_before_its_new_down(self):
        interaction = self.make_interaction()
        self.post.side_effect = [None, pywintypes.error(5, "PostMessage", "Access denied"), None, None, None]
        with self.assertRaises(PermissionError):
            interaction.click(key="mouse5", down_time=0)
        interaction.click(key="mouse5", down_time=0)
        self.assertEqual([c.args[1] for c in self.post.call_args_list], [0x20B, 0x20C, 0x20C, 0x20B, 0x20C])

    def test_rejected_button_up_retries_the_original_mouse_press(self):
        interaction = self.make_interaction()
        pos = win32api.MAKELONG(30, 40)
        self.post.side_effect = [None, pywintypes.error(5, "PostMessage", "Access denied"), None]
        with patch.object(win32api, "GetCursorPos", return_value=(10, 20)), patch.object(win32api, "SetCursorPos") as move:
            interaction.mouse_down(x=30, y=40, key="left")
            with self.assertRaises(PermissionError):
                interaction.mouse_up(key="left")
            interaction.hwnd_window.top_hwnd = 99
            interaction.mouse_up(key="left")
            interaction.mouse_up(key="left")
            self.assertEqual(move.call_args_list, [call((30, 40)), call((10, 20))])
        self.assertEqual(self.post.call_args_list, [
            call(42, 0x0201, 1, pos), call(42, 0x0202, 0, pos), call(42, 0x0202, 0, pos),
        ])

    def test_denied_window_click_fails_without_posting_an_unpaired_release(self):
        interaction = self.make_interaction()
        self.post.side_effect = pywintypes.error(5, "PostMessage", "Access denied")
        with self.assertRaisesRegex(PermissionError, "错误 5"):
            interaction.click(key="right", down_time=0)
        self.post.assert_called_once_with(42, win32con.WM_RBUTTONDOWN, 2, win32api.MAKELONG(400, 300))

    def test_defaults_unknown_settings_and_fixed_menu_keys(self):
        for key, label in ACTIONS.items():
            self.assertEqual(binding(key), key)
            self.assertIn(DEFAULTS[label], GAME_KEYS.config_type[label]["options"])
        self.values[ACTIONS["w"]] = "unrecognized"
        self.assertEqual(binding("w"), "w")
        self.assertEqual(binding("esc"), "esc")

    def test_actual_settings_dropdown_persists_into_next_session(self):
        app = QApplication.instance() or QApplication(["test-bindings", "-platform", "offscreen"])
        with TemporaryDirectory() as folder:
            cfg = Config(GAME_KEYS.name, DEFAULTS, folder=folder)
            section = ConfigSection(cfg, GAME_KEYS)
            editor = section.form.config_widget_by_key[ACTIONS["lshift"]]
            editor.combo_box.setCurrentIndex(editor.options.index("Mouse Right"))
            self.values = Config(GAME_KEYS.name, DEFAULTS, folder=folder)
            self.assertEqual(binding("lshift"), "mouse_right")
            section.deleteLater()
            app.processEvents()
