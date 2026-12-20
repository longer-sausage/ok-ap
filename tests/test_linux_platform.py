"""Linux 平台适配层与主体接入专项单测（见 docs/INTERFACE_LINUX.md §1–§5）。"""

from __future__ import annotations

import ast
import ctypes
import importlib
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from src.platform import IS_LINUX

if IS_LINUX:
    from evdev import ecodes


@unittest.skipUnless(IS_LINUX, "Linux-only test suite")
class TestLinuxPatchIntegration(unittest.TestCase):
    def test_install_linux_patch_and_six_ok_modules_without_global_pollution(self):
        from src.patches.linux_patch import install_linux_patch

        self.assertTrue(install_linux_patch())
        self.assertTrue(install_linux_patch())

        for module_name in (
            "ok.ui.qt.shell.run_bar",
            "ok.ui.qt.debug.diagnosis_page",
            "ok.ui.qt.debug.OverlayWidget",
            "ok.ui.qt.tasks.RecordScript",
            "ok.device.capture_methods.browser",
            "ok.device.capture_methods.windows_graphics",
        ):
            mod = importlib.import_module(module_name)
            self.assertIsNotNone(mod)

        self.assertFalse(hasattr(ctypes, "windll"))
        for forbidden in ("win32gui", "win32con", "win32api", "win32ui", "win32process", "win32crypt", "pywintypes"):
            self.assertNotIn(forbidden, sys.modules)

    def test_framework_attachment_points_and_device_manager_windows_config(self):
        import ok.core.start_controller as start_controller
        import ok.device.capture_methods as capture_methods
        import ok.device.DeviceManager as dm_module
        import ok.util.window as ok_window

        from src.patches.linux_patch import install_linux_patch
        from src.platform.linux_ok_backend import LinuxHwndWindow, LinuxWindowBackend, linux_update_capture_method

        install_linux_patch()
        self.assertIs(ok_window._native_backend(), LinuxWindowBackend)
        self.assertIs(capture_methods.HwndWindow, LinuxHwndWindow)
        self.assertIs(dm_module.HwndWindow, LinuxHwndWindow)
        self.assertIs(capture_methods.update_capture_method, linux_update_capture_method)
        self.assertIs(dm_module.update_capture_method, linux_update_capture_method)
        self.assertTrue(start_controller.is_admin())

        exit_event = threading.Event()
        with (
            patch.object(dm_module, "Config", side_effect=lambda _, defaults: defaults.copy()),
            patch.object(dm_module, "Handler"),
            patch.object(dm_module, "HwndWindow") as fake_hwnd_cls,
        ):
            app_cfg = {
                "windows": {"exe": ["AzurPromilia.exe"], "capture_method": ["X11Shm"]},
                "child_session": {"resolution": (1920, 1080)},
            }
            dm = dm_module.DeviceManager(app_cfg, exit_event=exit_event)
            assert dm.windows_capture_config is not None
            self.assertEqual(dm.windows_capture_config["exe"], ["AzurPromilia.exe"])
            self.assertIsNone(dm.child_session_config)
            self.assertFalse(dm.in_child_session)
            fake_hwnd_cls.assert_called_once()

    def test_run_bar_f11_hotkey_and_self_injection_filter(self):
        from ok.ui.qt.shell import run_bar

        from src.patches.linux_patch import install_linux_patch
        from src.platform import config as platform_config
        from src.platform.linux_evdev import get_key_monitor

        install_linux_patch()
        monitor = get_key_monitor()
        run_bar.RunBar._rebind_hotkey("F11")
        try:
            # Drain any leftover hotkey events
            while monitor.poll_hotkey(allowed_ids={run_bar.HOTKEY_ID}) is not None:
                pass

            # Self-injected virtual uinput device must be ignored
            monitor.feed_event(ecodes.KEY_F11, 1, device_name=f"{platform_config.UINPUT_NAME_PREFIX}keyboard")
            msg = run_bar.wintypes.MSG()
            self.assertEqual(run_bar.windll.user32.PeekMessageW(run_bar.byref(msg), None, 0, 0, 1), 0)

            # Physical keyboard event must trigger WM_HOTKEY for HOTKEY_ID
            monitor.feed_event(ecodes.KEY_F11, 1, device_name="physical-keyboard")
            monitor.feed_event(ecodes.KEY_F11, 0, device_name="physical-keyboard")
            self.assertEqual(run_bar.windll.user32.PeekMessageW(run_bar.byref(msg), None, 0, 0, 1), 1)
            self.assertEqual(msg.message, 0x0312)
            self.assertEqual(msg.wParam, run_bar.HOTKEY_ID)
        finally:
            run_bar.windll.user32.UnregisterHotKey(None, run_bar.HOTKEY_ID)

    def test_entrypoints_config_startup_patches_and_zero_top_level_win32_imports(self):
        import main
        import main_cloud
        import main_debug
        import src.config as app_config
        from src.interaction import child_session

        self.assertIsNotNone(main)
        self.assertIsNotNone(main_debug)
        self.assertIsNotNone(main_cloud)
        self.assertEqual(app_config.config["windows"]["capture_method"], ["X11Shm"])
        self.assertNotIn("child_session", app_config.config)

        # Run install_startup_patches() in a clean subprocess so global framework hooks
        # do not interfere with other unit tests that assert single-wrap patch behavior.
        repo_root = Path(__file__).resolve().parent.parent
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import ctypes, sys; "
                    "import main, main_debug, main_cloud, src.config; "
                    "from src.patches.startup_patches import install_startup_patches; "
                    "install_startup_patches(); "
                    "assert not hasattr(ctypes, 'windll'); "
                    "assert 'win32gui' not in sys.modules"
                ),
            ],
            cwd=str(repo_root),
            env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "PYTHONPATH": str(repo_root)},
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

        self.assertFalse(child_session.is_child_session_window(SimpleNamespace(is_child_session=True)))
        self.assertFalse(child_session.is_child_session_interaction(object()))
        self.assertFalse(child_session.device_uses_child_session(SimpleNamespace(uses_child_session=lambda: True)))
        self.assertFalse(child_session.recover_stale_logon_guard())

        win_mods = {
            "win32gui",
            "win32api",
            "win32con",
            "win32process",
            "win32crypt",
            "win32ui",
            "win32com",
            "win32service",
            "pywintypes",
            "winreg",
        }
        for path in [
            *repo_root.glob("main*.py"),
            *(repo_root / "src").rglob("*.py"),
            *(repo_root / "cloud").rglob("*.py"),
        ]:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in tree.body:
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(alias.name.split(".")[0], win_mods, f"{path}:{node.lineno}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(node.module.split(".")[0], win_mods, f"{path}:{node.lineno}")

    def test_linux_kill_exe_matches_cmdline_process(self):
        import ok.util.process as ok_process

        from src.patches.linux_patch import install_linux_patch

        install_linux_patch()
        with tempfile.TemporaryDirectory() as tmpdir:
            marker_script = Path(tmpdir) / "ok_ap_dummy_target.py"
            marker_script.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
            proc = subprocess.Popen([sys.executable, str(marker_script)])
            try:
                time.sleep(0.15)
                self.assertIsNone(proc.poll())
                ok_process.kill_exe(abs_path=str(marker_script))
                proc.wait(timeout=3.0)
                self.assertIsNotNone(proc.poll())
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=3.0)


@unittest.skipUnless(IS_LINUX, "Linux-only test suite")
class TestLinuxGameInteractionAndMouse(unittest.TestCase):
    def setUp(self):
        from src.interaction import game_interaction, mouse

        self.mouse = mouse
        self.gi_mod = game_interaction
        self.fg_hwnd = 1001
        self.cursor = (500, 400)
        self.x11 = MagicMock()
        self.x11.get_foreground_window.side_effect = lambda: self.fg_hwnd
        self.x11.is_window.side_effect = lambda wid: wid == 1001
        self.x11.activate_window.return_value = True
        self.x11.get_cursor_pos.side_effect = lambda: self.cursor
        self.x11.window_from_point.return_value = 1001
        self.x11.get_child_windows.return_value = []
        self.x11.get_client_rect.return_value = (0, 0, 1920, 1080)
        self.x11.client_to_screen.side_effect = lambda _wid, pt: (int(pt[0]), int(pt[1]))

        self.fake_input = MagicMock()

        def _move_abs(x, y, **_kw):
            self.cursor = (x, y)
            return True

        self.fake_input.mouse_move_abs.side_effect = _move_abs
        self.fake_input.mouse_move_rel.return_value = True
        self.fake_input.mouse_down.return_value = True
        self.fake_input.mouse_up.return_value = True
        self.fake_input.mouse_wheel.return_value = True
        self.fake_input.key_down.return_value = True
        self.fake_input.key_up.return_value = True

        self.enterContext(patch("src.platform.linux_x11.get_default_x11_backend", return_value=self.x11))
        self.enterContext(patch.object(mouse, "_linux_x11", return_value=self.x11))
        self.enterContext(patch.object(mouse, "_linux_input", return_value=self.fake_input))
        self.enterContext(patch.object(mouse.time, "sleep"))
        self.enterContext(patch.object(game_interaction, "_linux_x11", return_value=self.x11))
        self.enterContext(patch.object(game_interaction, "_linux_input", return_value=self.fake_input))
        self.enterContext(patch.object(game_interaction.time, "sleep"))

        self.window = SimpleNamespace(hwnd=1001, top_hwnd=0, visible_monitors=[])
        self.device = game_interaction.GameInteraction(Mock(), self.window)

    def test_unfocused_window_rejects_injection_and_allows_release(self):
        self.assertTrue(self.device.send_key_down("w", activate=False))
        self.fg_hwnd = 9999

        self.assertFalse(self.device.send_key_down("a", activate=False))
        with self.assertRaises(self.mouse.InputFocusError):
            self.mouse.require_foreground(1001, activate=False)
        self.assertFalse(self.mouse.active_and_send_mouse_delta(1001, 10, 0, activate=False))

        # Releasing previously held key still works after focus loss
        self.device.send_key_up("w")
        self.fake_input.key_down.assert_called_once_with("w")
        self.fake_input.key_up.assert_called_once_with("w")

    def test_mouse_click_right_click_middle_scroll_move_and_input_text(self):
        self.assertTrue(self.device.click(120, 240, down_time=0.0))
        self.assertTrue(self.device.right_click(130, 250))
        self.assertTrue(self.device.click(key="middle", down_time=0.0))
        self.device.move(300, 350)
        self.device.scroll(300, 350, -2)
        self.device.input_text("aB!")

        with self.assertRaises(ValueError):
            self.device.mouse_down(key="invalid")

        self.fake_input.mouse_wheel.assert_called_once_with(-2)
        down_keys = [c.args[0] for c in self.fake_input.key_down.call_args_list]
        self.assertIn("a", down_keys)
        self.assertIn("b", down_keys)
        self.assertIn("shift", down_keys)
        self.assertIn("1", down_keys)

    def test_focus_loss_during_input_text_and_mouse_delta_aborts(self):
        fg_seq = iter([1001, 1001, 9999])
        self.x11.get_foreground_window.side_effect = lambda: next(fg_seq)
        with self.assertRaises(self.mouse.InputFocusError):
            self.device.input_text("ab")
        self.assertEqual(self.fake_input.key_down.call_count, 1)

        fg_seq2 = iter([1001, 1001, 9999])
        self.x11.get_foreground_window.side_effect = lambda: next(fg_seq2)
        self.assertFalse(self.mouse.active_and_send_mouse_delta(1001, dx=10, dy=0, steps=2, delay=0))
        self.assertEqual(self.fake_input.mouse_move_rel.call_count, 1)


@unittest.skipUnless(IS_LINUX, "Linux-only test suite")
class TestLinuxTriggerTasks(unittest.TestCase):
    def test_trigger_tasks_subscribe_to_linux_key_monitor(self):
        from ok import ExitEvent

        from src.platform import config as platform_config
        from src.platform.linux_evdev import get_key_monitor
        from src.tasks.trigger.auto_combat_task import AutoCombatTask, _SkillKeyListener
        from src.tasks.trigger.auto_sprint_task import AutoSprintTask, _SprintInput
        from src.tasks.trigger.star_link_assist_task import StarLinkAssistTask, _StarLinkEInput

        exit_event = ExitEvent()
        self.addCleanup(exit_event.set)
        executor = SimpleNamespace(
            exit_event=exit_event,
            device_manager=SimpleNamespace(hwnd_window=SimpleNamespace(hwnd=4242)),
            paused=False,
            exclusive_owner=None,
            current_task=None,
            interaction=object(),
            _frame=None,
            scene=None,
            config_folder="/tmp",
            debug_mode=False,
            global_config=None,
            ocr_lib=None,
            feature_set=None,
            trigger_tasks=[],
            onetime_tasks=[],
        )
        app = SimpleNamespace(tr=lambda s: s, config={})
        monitor = get_key_monitor()

        combat_task = AutoCombatTask(executor, app)
        combat_task.config = dict(combat_task.default_config, **{"按 E/R 强制进入战斗": True})
        combat_listener = _SkillKeyListener(combat_task)
        combat_listener.start()
        self.addCleanup(combat_listener.stop)
        with patch("src.tasks.trigger.auto_combat_task.get_foreground_window", return_value=4242):
            monitor.feed_event(ecodes.KEY_E, 1, device_name=f"{platform_config.UINPUT_NAME_PREFIX}keyboard")
            self.assertFalse(combat_task._skill_key_pressed)
            monitor.feed_event(ecodes.KEY_E, 1, device_name="physical-kbd")
            self.assertTrue(combat_task._skill_key_pressed)

        sprint_task = AutoSprintTask(executor, app)
        sprint_task._enabled = True
        sprint_input = _SprintInput(sprint_task)
        sprint_input.start()
        self.addCleanup(sprint_input.stop)
        with patch("src.tasks.trigger.auto_sprint_task.get_foreground_window", return_value=4242):
            monitor.feed_event(ecodes.KEY_LEFTSHIFT, 1, device_name="physical-kbd")
            self.assertIn("shift", sprint_input._held_shifts)
            monitor.feed_event(ecodes.KEY_LEFTSHIFT, 0, device_name="physical-kbd")
            self.assertFalse(sprint_input._held_shifts)

        star_task = StarLinkAssistTask(executor, app)
        star_input = _StarLinkEInput(star_task)
        star_input.start()
        self.addCleanup(star_input.stop)
        star_input._star_link_detected_at = time.monotonic()
        monitor.feed_event(ecodes.KEY_E, 1, device_name="physical-kbd")
        self.assertIsNotNone(star_input._toggle_requested_at)


@unittest.skipUnless(IS_LINUX, "Linux-only test suite")
class TestLinuxWorkshopCryptoAndCloudBrowser(unittest.TestCase):
    def test_workshop_token_aes_gcm_roundtrip_and_tamper_rejection(self):
        from src.workshop.client import WorkshopClient

        with tempfile.TemporaryDirectory() as tmpdir:
            key_path = Path(tmpdir) / "secret.key"
            workshop_dir = Path(tmpdir) / "workshop"
            with patch.dict(os.environ, {"OK_AP_SECRET_KEY_PATH": str(key_path)}):
                client = WorkshopClient("https://workshop.example.com", directory=workshop_dir)
                client.save_login("linux-secret-token-xyz")
                self.assertEqual(client._token(), "linux-secret-token-xyz")
                self.assertEqual(stat.S_IMODE(key_path.stat().st_mode), 0o600)
                ciphertext = client.session.read_bytes()
                self.assertTrue(ciphertext.startswith(b"OKAP1"))

                # Wrong origin must be rejected
                other = WorkshopClient("https://evil.example.com", directory=workshop_dir)
                other.session.parent.mkdir(parents=True, exist_ok=True)
                other.session.write_bytes(ciphertext)
                with self.assertRaises(ValueError):
                    other._token()

                # Tampered ciphertext must be rejected
                corrupted = bytearray(ciphertext)
                corrupted[-1] ^= 0xAA
                client.session.write_bytes(bytes(corrupted))
                with self.assertRaises(ValueError):
                    client._token()

    def test_find_linux_browser_and_uinput_key_coverage(self):
        from cloud.browser import find_linux_browser
        from src.interaction.key_mapping import KEYS
        from src.platform.linux_uinput import KEY_TO_EVDEV, LinuxInputBackend

        self.assertIsNone(find_linux_browser("/nonexistent/ok-ap-browser-binary"))
        found = find_linux_browser()
        if Path("/usr/bin/microsoft-edge").exists():
            self.assertIsNotNone(found)
            assert found is not None
            self.assertTrue(found.is_file())

        for key_name in KEYS:
            self.assertIn(key_name, KEY_TO_EVDEV, f"Missing evdev mapping for {key_name}")

        with patch("src.platform.linux_uinput._can_access_uinput", return_value=False):
            backend = LinuxInputBackend(mode="auto")
            self.assertEqual(backend.backend_name, "xtest")
            backend.close()

    def test_platform_window_facade_and_evdev_key_state(self):
        from src.platform.linux_evdev import get_key_monitor
        from src.platform.window import (
            find_windows_by_pid,
            get_async_key_state,
            is_window,
            is_window_iconic,
            is_window_visible,
        )

        self.assertFalse(is_window(0))
        self.assertFalse(is_window_visible(0))
        self.assertFalse(is_window_iconic(0))
        self.assertEqual(find_windows_by_pid(0), [])

        monitor = get_key_monitor()
        monitor.feed_event(ecodes.KEY_SPACE, 1, device_name="physical-kbd")
        state1 = get_async_key_state(0x20)
        self.assertEqual(state1 & 0x8001, 0x8001)
        state2 = get_async_key_state(0x20)
        self.assertEqual(state2 & 0x8001, 0x8000)
        monitor.feed_event(ecodes.KEY_SPACE, 0, device_name="physical-kbd")
        self.assertEqual(get_async_key_state(0x20) & 0x8000, 0)

    def test_screenshot_sidecar_font_and_main_window_accent_without_windir(self):
        from ok import ExitEvent

        from src.patches.linux_patch import install_linux_patch
        from src.patches.screenshot_sidecar import find_box_font, find_linux_font_path

        install_linux_patch()

        env_without_windir = {k: v for k, v in os.environ.items() if k != "WINDIR"}
        with patch.dict(os.environ, env_without_windir, clear=True):
            self.assertNotIn("WINDIR", os.environ)
            self.assertEqual(find_linux_font_path(search_dirs=[]), "")

            # 1. screenshot_sidecar.find_box_font() works with Linux fonts and with empty fallback
            font_live = find_box_font()
            self.assertIsNotNone(font_live)
            with patch("src.patches.screenshot_sidecar.find_linux_font_path", return_value=""):
                font_fallback = find_box_font()
                self.assertIsNotNone(font_fallback)

            # 2. ok.core.screenshot.Screenshot initializes cleanly both with Linux font and empty fallback
            import ok.core.screenshot as ok_screenshot

            with tempfile.TemporaryDirectory() as tmpdir:
                fake_og = SimpleNamespace(ok=SimpleNamespace(config={"screenshots_folder": tmpdir}))
                fake_comm = SimpleNamespace(
                    draw_box=MagicMock(),
                    clear_box=MagicMock(),
                    screenshot=MagicMock(),
                )
                for mocked_font_path in (None, ""):
                    exit_event = ExitEvent()
                    with (
                        patch.object(ok_screenshot, "og", fake_og),
                        patch.object(ok_screenshot, "communicate", fake_comm),
                    ):
                        ctx = (
                            patch("src.patches.screenshot_sidecar.find_linux_font_path", return_value="")
                            if mocked_font_path == ""
                            else patch(
                                "src.patches.screenshot_sidecar.find_linux_font_path", wraps=find_linux_font_path
                            )
                        )
                        with ctx:
                            shot = ok_screenshot.Screenshot(exit_event, debug=False)
                        try:
                            self.assertIsNotNone(shot.pil_font)
                        finally:
                            shot.stop()
                            exit_event.set()
                            if getattr(shot, "thread", None) is not None:
                                shot.thread.join(timeout=2.0)

            # 3. MainWindow._system_accent / _get_dwm_accent_color skip Windows rotypes/dwmapi noise on Linux
            import ok.ui.qt.MainWindow as main_window_mod

            self.assertIsNone(main_window_mod.MainWindow._system_accent(SimpleNamespace()))  # ty: ignore[invalid-argument-type]  # test double
            self.assertIsNone(main_window_mod.MainWindow._get_dwm_accent_color())
            self.assertNotIn("WINDIR", os.environ)
            self.assertFalse(hasattr(ctypes, "windll"))


@unittest.skipUnless(IS_LINUX, "Linux-only test suite")
class TestLinuxWineBridgeBackend(unittest.TestCase):
    def test_helpers_vk_steps_and_env_detection(self):
        from src.platform.linux_wine_bridge import (
            detect_shim_env,
            detect_wine_binary,
            read_proc_environ,
            resolve_win32_vk,
            split_mouse_rel_steps,
        )

        self.assertEqual(read_proc_environ(0), {})
        env_self = read_proc_environ(os.getpid())
        self.assertIn("PATH", env_self)

        with tempfile.TemporaryDirectory() as tmpdir:
            fake_bin = Path(tmpdir) / "files" / "bin"
            fake_dll = Path(tmpdir) / "files" / "lib" / "wine"
            fake_bin.mkdir(parents=True)
            fake_dll.mkdir(parents=True)
            wine_exe = fake_bin / "wine"
            wine_exe.write_text("#!/bin/sh\n", encoding="utf-8")
            wine_exe.chmod(0o755)
            self.assertEqual(detect_wine_binary({"WINEDLLPATH": str(fake_dll)}), str(wine_exe))

            shim_env = detect_shim_env({"LD_PRELOAD": "/tmp/libwine_bg_shim.so"})
            self.assertEqual(shim_env["LD_PRELOAD"], "/tmp/libwine_bg_shim.so")
            self.assertIn("WINE_BG_SHIM_FLAG", shim_env)

        self.assertEqual(resolve_win32_vk("esc"), (27, False))
        self.assertEqual(resolve_win32_vk("s"), (ord("S"), False))
        self.assertEqual(resolve_win32_vk("up"), (38, True))
        self.assertEqual(resolve_win32_vk("rctrl"), (17, True))
        with self.assertRaises(ValueError):
            resolve_win32_vk("nonexistent_key_xyz")

        self.assertEqual(split_mouse_rel_steps(0, 0, requested_steps=1, max_step=8), 1)
        self.assertEqual(split_mouse_rel_steps(200, 0, requested_steps=5, max_step=8), 25)
        self.assertEqual(split_mouse_rel_steps(-16, 12, requested_steps=5, max_step=8), 5)

    def test_backend_rpc_actions_and_release_all(self):
        from src.platform.linux_wine_bridge import WineBridgeBackend

        fake_x11 = SimpleNamespace(
            get_window_title=lambda _wid: "AzurPromilia",
            get_window_bounds=lambda _wid: (0, 0, 3840, 2400, 3840, 2400, 1.0),
        )
        backend = WineBridgeBackend(x11=fake_x11)  # ty: ignore[invalid-argument-type]  # test double
        calls: list[dict] = []

        def fake_rpc(payload):
            calls.append(dict(payload))
            cmd = payload["cmd"]
            if cmd == "ping":
                return {"ok": True, "fg": "0x20122", "cursor": [100, 200]}
            if cmd == "list_windows":
                return {
                    "ok": True,
                    "windows": [
                        {
                            "hwnd": "0x20122",
                            "title": "AzurPromilia",
                            "class": "UnityWndClass",
                            "x": 10,
                            "y": 20,
                            "width": 3840,
                            "height": 2400,
                        }
                    ],
                }
            return {"ok": True}

        backend._hwnd_map[0x5A00003] = "0x20122"
        backend._client_origins[0x5A00003] = (10, 20)
        backend._is_connected = lambda: True  # type: ignore[method-assign]
        backend._rpc_locked = fake_rpc  # type: ignore[method-assign]

        self.assertTrue(backend.is_wine_foreground(0x5A00003))
        self.assertTrue(backend.focus_window(0x5A00003))
        self.assertEqual(backend.get_cursor_pos(), (100, 200))
        self.assertEqual(backend.client_to_screen(0x5A00003, 5, 6), (15, 26))
        self.assertTrue(backend.key_down("w"))
        self.assertTrue(backend.post_mouse_down(0x5A00003, 30, 40, "left"))
        self.assertTrue(backend.mouse_move_rel(200, 0, steps=5, delay_ms=8))
        self.assertTrue(backend.mouse_wheel(2))
        backend.release_all()

        cmds = [c["cmd"] for c in calls]
        self.assertIn("focus", cmds)
        self.assertIn("key_down", cmds)
        self.assertIn("post_mouse_down", cmds)
        self.assertIn("mouse_move_rel", cmds)
        self.assertIn("mouse_wheel", cmds)
        self.assertIn("key_up", cmds)
        self.assertIn("mouse_up", cmds)
        rel_call = next(c for c in calls if c["cmd"] == "mouse_move_rel")
        self.assertEqual(rel_call["steps"], 25)
        backend.close()

    def test_mouse_and_game_interaction_route_through_wine_bridge(self):
        from src.interaction import game_interaction, mouse

        bridge = MagicMock()
        bridge.is_wine_foreground.return_value = True
        bridge.get_cursor_pos.return_value = (150, 250)
        bridge.client_to_screen.side_effect = lambda _wid, x, y: (x, y)
        bridge.mouse_move_rel.return_value = True

        with (
            patch("src.platform.linux_wine_bridge.resolve_wine_bridge_for_window", return_value=bridge),
            patch.object(mouse.platform_window, "activate_window") as mock_activate,
            patch.object(mouse.platform_window, "get_foreground_window", return_value=999),
        ):
            self.assertTrue(mouse.ensure_foreground(42, activate=True))
            mock_activate.assert_not_called()
            bridge.is_wine_foreground.side_effect = [False, True]
            bridge.focus_window.return_value = True
            with (
                patch.object(mouse.platform_window, "is_window", return_value=True),
                patch.object(mouse.time, "sleep"),
            ):
                self.assertTrue(mouse.ensure_foreground(42, activate=True))
            bridge.focus_window.assert_called_once_with(42)
            mock_activate.assert_not_called()
            bridge.is_wine_foreground.side_effect = None
            bridge.is_wine_foreground.return_value = True
            mouse.require_pointer_target(42, (150, 250))
            with self.assertRaises(mouse.InputFocusError):
                mouse.require_pointer_target(42, (999, 999))
            self.assertTrue(mouse.active_and_send_mouse_delta(42, dx=160, dy=0, steps=5, delay=0.008))
            bridge.mouse_move_rel.assert_called_once_with(160, 0, steps=5, delay_ms=8)

        fake_x11 = SimpleNamespace(
            client_to_screen=lambda _wid, p: p,
            get_client_rect=lambda _wid: (0, 0, 1920, 1080),
            is_window=lambda _wid: True,
        )
        window = SimpleNamespace(hwnd=42, top_hwnd=None, visible_monitors=[])
        device = game_interaction.GameInteraction(MagicMock(), window)
        with (
            patch("src.platform.linux_wine_bridge.resolve_wine_bridge_for_window", return_value=bridge),
            patch.object(game_interaction, "_linux_x11", return_value=fake_x11),
            patch.object(game_interaction.time, "sleep"),
        ):
            device.send_key("esc", down_time=0.01)
            bridge.key_down.assert_called_with("esc")
            bridge.key_up.assert_called_with("esc")
            device.click(120, 80, key="left", down_time=0.01)
            bridge.mouse_move_abs.assert_any_call(120, 80)
            bridge.post_mouse_down.assert_called_once_with(42, 120, 80, "left")
            bridge.post_mouse_up.assert_called_once_with(42, 120, 80, "left")

        # Fallback to uinput when resolve_wine_bridge_for_window returns None
        fake_uinput = MagicMock()
        device_fb = game_interaction.GameInteraction(MagicMock(), window)
        device_fb._linux_input = fake_uinput
        with (
            patch("src.platform.linux_wine_bridge.resolve_wine_bridge_for_window", return_value=None),
            patch.object(mouse.platform_window, "get_foreground_window", return_value=42),
            patch.object(game_interaction, "_linux_x11", return_value=fake_x11),
            patch.object(game_interaction.time, "sleep"),
        ):
            device_fb.send_key("w", down_time=0.01)
            fake_uinput.key_down.assert_called_once_with("w")
            fake_uinput.key_up.assert_called_once_with("w")

    def test_resolve_respects_mode_override_and_non_wine(self):
        from src.platform.linux_wine_bridge import resolve_wine_bridge_for_window

        fake_x11 = SimpleNamespace(is_wine_window=lambda _wid: False)
        with patch.dict(os.environ, {"OK_AP_LINUX_INPUT": "uinput"}):
            self.assertIsNone(resolve_wine_bridge_for_window(42, x11=fake_x11))  # ty: ignore[invalid-argument-type]  # test double
        with patch.dict(os.environ, {"OK_AP_LINUX_INPUT": "auto"}):
            self.assertIsNone(resolve_wine_bridge_for_window(42, x11=fake_x11))  # ty: ignore[invalid-argument-type]  # test double
            self.assertIsNone(resolve_wine_bridge_for_window(0, x11=fake_x11))  # ty: ignore[invalid-argument-type]  # test double

    def test_client_rect_crop_caching_and_refresh(self):
        from src.platform.linux_wine_bridge import WineBridgeBackend

        state = {
            "x11_bounds": (636, 464, 2566, 1472, 2566, 1472, 1.0),
            "wine_win": {
                "hwnd": "0x50160",
                "title": "AzurPromilia",
                "class": "UnityWndClass",
                "x": 639,
                "y": 493,
                "width": 2560,
                "height": 1440,
            },
        }
        list_calls = 0

        fake_x11 = SimpleNamespace(
            get_window_title=lambda _wid: "AzurPromilia",
            get_window_bounds=lambda _wid: state["x11_bounds"],
        )
        backend = WineBridgeBackend(x11=fake_x11)  # ty: ignore[invalid-argument-type]  # test double

        def fake_rpc(payload):
            nonlocal list_calls
            if payload["cmd"] == "list_windows":
                list_calls += 1
                return {"ok": True, "windows": [dict(state["wine_win"])]}  # ty: ignore[no-matching-overload]  # dict test fixture
            return {"ok": True}

        backend._hwnd_map[0x5C00003] = "0x50160"
        backend._client_origins[0x5C00003] = (639, 493)
        backend._client_rects[0x5C00003] = (639, 493, 2560, 1440)
        backend._x11_bounds_snapshot[0x5C00003] = (636, 464, 2566, 1472)
        backend._is_connected = lambda: True  # type: ignore[method-assign]
        backend._rpc_locked = fake_rpc  # type: ignore[method-assign]

        # Exact crop with zero extra RPC when X11 bounds unchanged
        self.assertEqual(backend.get_client_crop(0x5C00003, (636, 464, 2566, 1472)), (3, 29, 2560, 1440))
        self.assertEqual(backend.get_client_rect(0x5C00003, x11_bounds=(636, 464, 2566, 1472)), (639, 493, 2560, 1440))
        self.assertEqual(list_calls, 0)

        # Window moved: auto-refreshes via list_windows and updates _client_origins
        state["x11_bounds"] = (100, 200, 2566, 1472, 2566, 1472, 1.0)
        state["wine_win"]["x"] = 103
        state["wine_win"]["y"] = 229
        self.assertEqual(backend.get_client_crop(0x5C00003, (100, 200, 2566, 1472)), (3, 29, 2560, 1440))
        self.assertEqual(list_calls, 1)
        self.assertEqual(backend.client_to_screen(0x5C00003, 10, 20), (113, 249))

        # Out-of-bounds crop rejected
        self.assertIsNone(backend.get_client_crop(0x5C00003, (100, 200, 1000, 1000)))
        backend.close()

    def test_ok_backend_wine_bounds_foreground_bring_to_front_and_capture_crop(self):
        from src.platform.linux_ok_backend import LinuxHwndWindow, LinuxWindowBackend, X11ShmCaptureMethod

        wid = 0x5C00003
        fake_x11 = MagicMock()
        fake_x11.get_window_bounds.return_value = (636, 464, 2566, 1472, 2566, 1472, 1.0)
        fake_x11.is_window_visible.return_value = True
        fake_x11.is_window.return_value = True
        fake_x11.get_foreground_window.return_value = 9999

        bridge = MagicMock()
        bridge.get_client_crop.return_value = (3, 29, 2560, 1440)
        bridge.is_wine_foreground.return_value = True
        bridge.focus_window.return_value = True

        with (
            patch("src.platform.linux_ok_backend.get_default_x11_backend", return_value=fake_x11),
            patch("src.platform.linux_ok_backend._resolve_wine_bridge", return_value=bridge),
        ):
            self.assertEqual(
                LinuxWindowBackend.get_window_bounds(wid),
                (639, 493, 2566, 1472, 2560, 1440, 1.0),
            )
            self.assertTrue(LinuxWindowBackend.is_foreground_window(wid))
            fake_x11.is_window_visible.return_value = False
            self.assertFalse(LinuxWindowBackend.is_foreground_window(wid))
            fake_x11.is_window_visible.return_value = True

            hw = object.__new__(LinuxHwndWindow)
            hw._x11 = fake_x11
            hw.hwnd = wid
            hw.top_hwnd = wid
            hw.hwnds = []
            hw.exists = True
            hw.width = 2560
            hw.height = 1440
            hw.client_width = 2560
            hw.client_height = 1440
            hw.real_x_offset = 0
            hw.real_y_offset = 0
            hw.real_width = 0
            hw.real_height = 0
            hw._wine_client_offset = (3, 29)
            hw.app_exit_event = MagicMock()

            self.assertTrue(hw.is_foreground())
            fake_x11.is_window_visible.return_value = False
            self.assertFalse(hw.is_foreground())
            fake_x11.is_window_visible.return_value = True

            # bring_to_front does not steal X11 focus when already wine-foreground
            self.assertTrue(hw.bring_to_front())
            fake_x11.activate_window.assert_not_called()

            # When not wine-foreground, calls bridge.focus_window before X11 fallback
            bridge.is_wine_foreground.side_effect = [False, True]
            with patch("src.platform.linux_ok_backend.time.sleep"):
                self.assertTrue(hw.bring_to_front())
            bridge.focus_window.assert_called_once_with(wid)
            fake_x11.activate_window.assert_not_called()

            # X11ShmCaptureMethod applies _wine_client_offset
            cap = X11ShmCaptureMethod(hw, x11=fake_x11)
            fake_frame = MagicMock()
            cap._grabber = MagicMock()
            cap._grabber.grab.return_value = fake_frame
            self.assertIs(cap.do_get_frame(), fake_frame)
            cap._grabber.grab.assert_called_once_with(wid, x=3, y=29, width=2560, height=1440)
