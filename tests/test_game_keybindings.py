import unittest
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import pywintypes
from ok import og
from ok.ui.qt.settings.config_section import ConfigSection
from ok.util.config import Config
from pynput import mouse
from PySide6.QtWidgets import QApplication

from src.char.base_char import BaseChar, SkillCastResult
from src.interaction.game_bindings import ACTIONS, DEFAULTS, GAME_KEYS, binding
from src.interaction.game_interaction import GameInteraction


class TestGameKeybindings(unittest.TestCase):
    def setUp(self):
        self.values = DEFAULTS.copy()
        config = SimpleNamespace(get_config=lambda option: self.values)
        self.enterContext(patch.object(og, "global_config", config, create=True))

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
        interaction = GameInteraction.__new__(GameInteraction)
        interaction.try_activate = Mock()
        interaction._prepare_mouse_position = Mock(side_effect=[(111, False), (222, False), (333, False)])
        interaction._post_mouse = Mock()
        interaction._held_buttons = {}
        interaction.click(key="x2", down_time=0)
        interaction.mouse_down(key="x1")
        interaction.mouse_down(key="x2")
        interaction.mouse_up(key="x1")
        interaction.mouse_up(key="x2")
        down, up = 0x020B, 0x020C
        self.assertEqual(interaction._post_mouse.call_args_list, [
            call(down, 0x20040, 111), call(up, 0x20000, 111),
            call(down, 0x10020, 222), call(down, 0x20040, 333),
            call(up, 0x10000, 222), call(up, 0x20000, 333),
        ])

    def test_foreground_action_sends_one_button_only_over_the_game(self):
        interaction = GameInteraction.__new__(GameInteraction)
        interaction.hwnd_window = SimpleNamespace(hwnd=42)
        interaction.mouse = Mock(position=(100, 100))
        with (patch("src.interaction.game_interaction.active_and_send_mouse_delta"),
              patch("src.interaction.game_interaction.win32gui.GetForegroundWindow", return_value=42) as foreground,
              patch("src.interaction.game_interaction.win32gui.WindowFromPoint", return_value=42),
              patch("src.interaction.game_interaction.win32gui.GetClientRect", return_value=(0, 0, 800, 600)),
              patch("src.interaction.game_interaction.win32gui.ScreenToClient", return_value=(100, 100))):
            for physical, button in (("mouse_right", mouse.Button.right), ("mouse4", mouse.Button.x1),
                                     ("mouse5", mouse.Button.x2)):
                interaction.click(key=physical, down_time=0)
                interaction.mouse.press.assert_called_once_with(button)
                interaction.mouse.release.assert_called_once_with(button)
                interaction.mouse.reset_mock()
            foreground.return_value = 43
            with self.assertRaises(RuntimeError):
                interaction.click(key="mouse_right")
            interaction.mouse.press.assert_not_called()

    def test_rejected_button_up_retries_the_original_mouse_press(self):
        interaction = GameInteraction.__new__(GameInteraction)
        interaction.try_activate = Mock()
        interaction.cursor_position = (10, 20)
        interaction._prepare_mouse_position = Mock(return_value=(111, True))
        interaction._post_mouse = Mock(side_effect=[None, PermissionError("access denied"), None])
        interaction._held_buttons = {}
        with patch("src.interaction.game_interaction.win32api.SetCursorPos") as restore:
            interaction.mouse_down(x=30, y=40, key="left")
            with self.assertRaises(PermissionError):
                interaction.mouse_up(key="left")
            interaction.mouse_up(key="left")
            interaction.mouse_up(key="left")
            restore.assert_called_once_with((10, 20))
        self.assertEqual(interaction._post_mouse.call_args_list, [
            call(0x0201, 1, 111), call(0x0202, 0, 111), call(0x0202, 0, 111),
        ])
        self.assertFalse(interaction._held_buttons)

    def test_denied_window_click_fails_without_posting_an_unpaired_release(self):
        interaction = GameInteraction.__new__(GameInteraction)
        interaction.hwnd_window = SimpleNamespace(hwnd=42, top_hwnd=42)
        interaction._dynamic_target_hwnd = 0
        interaction.try_activate = Mock()
        interaction._prepare_mouse_position = Mock(return_value=(111, False))
        error = pywintypes.error(5, "PostMessage", "Access denied")
        with (
            patch("src.interaction.game_interaction.win32gui.PostMessage", side_effect=error) as post,
            self.assertRaisesRegex(PermissionError, "错误 5"),
        ):
            interaction.click(key="right", down_time=0)
        post.assert_called_once_with(42, 0x0204, 2, 111)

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
