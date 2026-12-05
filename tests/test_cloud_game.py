import ctypes
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import win32api
import win32gui

from cloud.route import RunRouteTask
from cloud.session import PROJECT, Session
from src.interaction.cloud_game import CloudCapture, CloudInteraction, key_fields
from src.route.navigation import RouteNavigationMixin, RoutePathBlocked
from src.route.store import RoutePose


class CloudTests(unittest.TestCase):
    def test_takeoff_requires_the_ground_prompt_and_confirms_altitude_controls(self):
        task = Mock()
        task.lang.cloud_route.matchers_for_all_locales.side_effect = lambda key: [key]
        task.next_frame.return_value = "ground"
        task.loop.return_value = ["transition", "air"]
        task.ocr.side_effect = lambda *_, frame, match: (
            (frame == "ground" and match == ["takeoff"]) or (frame == "air" and match == ["altitude"])
        )
        RunRouteTask._ensure_airborne(task)
        self.assertEqual([call.args for call in task.send_key.call_args_list], [("space",), ("space",)])
        task.send_key.reset_mock()
        task.next_frame.return_value = "air"
        RunRouteTask._ensure_airborne(task)
        task.send_key.assert_not_called()

    def test_cloud_recovery_rejoins_the_blocked_fix_before_resuming(self):
        task = object.__new__(RunRouteTask)
        task.logger = Mock()
        task._can_drive = lambda: True
        task._resting_position = Mock(return_value=(4., 0.))
        task._nudge_to_fix = Mock(return_value=True)
        task._join_ground_path = Mock()
        poses = [RoutePose((x, 0.), True) for x in (0., 5., 10.)]
        keys, locator, flight = Mock(), Mock(), Mock()
        stalled = RoutePathBlocked("blocked", next_index=1)
        with patch.object(RouteNavigationMixin, "_follow_line", side_effect=[stalled, False]) as native:
            self.assertFalse(task._follow_line(locator, poses, keys, flight, stop_at_end=True))
        keys.set.assert_called_once_with()
        task._nudge_to_fix.assert_called_once_with(locator, poses[1], flight)
        task._join_ground_path.assert_not_called()
        self.assertEqual(native.call_args.args[1], poses[1:])
        task._nudge_to_fix.return_value = False
        with patch.object(RouteNavigationMixin, "_follow_line", side_effect=stalled) as native:
            with self.assertRaises(RoutePathBlocked):
                task._follow_line(locator, poses, keys, flight, stop_at_end=True)
            native.assert_called_once()

    def test_hover_nudge_checks_stop_position_and_releases_each_pulse(self):
        task, locator = Mock(), Mock()
        locator.area.projection.rotation_deg = 0
        task._resting_position.side_effect = [(0., 0.), (4.5, 0.), (3.2, 0.)]
        target = RoutePose((3., 0.), True)
        with patch("cloud.route.minimap_heading", return_value=90):
            self.assertTrue(RunRouteTask._nudge_to_fix(task, locator, target, True))
        self.assertEqual([call.args[0] for call in task._pulse.call_args_list], [("w",), ("s",)])
        self.assertEqual(task._resting_position.call_count, 3)
        task.reset_mock()
        task._resting_position.side_effect = None
        task._resting_position.return_value = (0., 0.)
        task._can_drive.return_value = False
        self.assertFalse(RunRouteTask._nudge_to_fix(task, locator, target, True))
        task._pulse.assert_not_called()

    def test_combat_click_keeps_the_view_after_turning(self):
        events = []

        def dispatch(op, **fields):
            events.append((fields["type"], fields["x"], fields["y"]))
            return True

        capture = SimpleNamespace(session=SimpleNamespace(call=dispatch), connected=lambda: True)
        interaction = CloudInteraction(capture, None)
        interaction.move(1350, 510)
        interaction.click(key="middle", down_time=0)
        interaction.mouse_down()
        interaction.mouse_up()
        self.assertEqual(events, [(kind, 1350, 510) for kind in (
            "mouseMoved", "mousePressed", "mouseReleased", "mousePressed", "mouseReleased",
        )])
        events.clear()
        interaction.click(800, 700, down_time=0)
        self.assertEqual(events, [(kind, 800, 700) for kind in ("mouseMoved", "mousePressed", "mouseReleased")])

    def test_camera_wrap_rearms_held_movement(self):
        events = []

        def dispatch(op, **fields):
            events.append((op, fields))
            return True

        capture = SimpleNamespace(session=SimpleNamespace(call=dispatch), connected=lambda: True)
        interaction = CloudInteraction(capture, None)
        interaction.position = (1890, 540)
        with patch("src.interaction.cloud_game.time.sleep"):
            interaction.send_key_down("w")
            interaction.delta(100, 0, 1, 0)
        self.assertEqual([(f["code"], f["type"]) for op, f in events if op == "key"], [
            ("KeyW", "keyDown"), ("KeyW", "keyUp"), ("AltLeft", "keyDown"),
            ("AltLeft", "keyUp"), ("KeyW", "keyDown"),
        ])
        self.assertEqual(interaction.position, (1060, 540))
        self.assertEqual(interaction.keys, {"KeyW": "w"})

    def test_background_route_keeps_stop_and_target_checks(self):
        executor = SimpleNamespace(interaction=SimpleNamespace(background_route_hwnd=101),
                                   current_job=None, exit_event=threading.Event(), paused=False)
        task = SimpleNamespace(executor=executor, hwnd=SimpleNamespace(hwnd=101), _control=None)
        with patch("win32gui.GetForegroundWindow", return_value=22):
            self.assertTrue(RouteNavigationMixin._can_drive(task))
            executor.paused = True
            self.assertFalse(RouteNavigationMixin._can_drive(task))
            executor.paused = False
            task.hwnd.hwnd = 102
            self.assertFalse(RouteNavigationMixin._can_drive(task))
            task.hwnd.hwnd = 101
            executor.exit_event.set()
            self.assertFalse(RouteNavigationMixin._can_drive(task))

    def test_keyboard_layout(self):
        self.assertEqual(key_fields("w"), ("w", "KeyW", 87))
        self.assertEqual(key_fields("2"), ("2", "Digit2", 50))
        self.assertEqual(key_fields("ESCAPE"), key_fields("esc"))
        self.assertEqual(key_fields("rshift")[1], "ShiftRight")
        self.assertEqual(key_fields("F10")[2], 121)

    @unittest.skipUnless(os.environ.get("OK_AP_CLOUD_TEST") == "1", "requires an interactive Windows desktop")
    def test_embedded_window(self):
        set_dpi = ctypes.windll.user32.SetThreadDpiAwarenessContext
        set_dpi.restype = ctypes.c_void_p
        previous_dpi = set_dpi(ctypes.c_void_p(-4))
        self.addCleanup(set_dpi, ctypes.c_void_p(previous_dpi))
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "publish"
            subprocess.run(["dotnet", "publish", str(PROJECT), "--artifacts-path", str(Path(tmp) / "build"),
                            "-c", "Release", "-p:CloudFixture=true", "-o", str(dest)], check=True)
            shutil.copyfile(Path(__file__).parent / "fixtures/cloud-game.html", dest / "fixture.html")
            session = Session(dest / "OkApCloudTest.exe", Path(tmp) / "browser", background=True)
            try:
                self.assertTrue(win32gui.IsIconic(session.hwnd))
                self.assertNotEqual(win32gui.GetForegroundWindow(), session.hwnd)
                self.assertTrue(win32gui.GetWindowLong(session.hwnd, -20) & 0x08000000)
                window = SimpleNamespace(hwnd=session.hwnd)
                capture = CloudCapture(window, threading.Event(), session)
                interaction = CloudInteraction(capture, window)
                deadline = time.monotonic() + 15
                while not session.call("status") and time.monotonic() < deadline:
                    time.sleep(0.1)
                self.assertTrue(session.call("status"))
                self.assertEqual(interaction.background_route_hwnd, session.hwnd)
                interaction.swipe(600, 400, 1350, 700, 150)
                interaction.scroll(600, 400, 1)
                interaction.send_key_down("alt")
                interaction.send_key("m")
                interaction.on_destroy()
                self.assertNotEqual(win32gui.GetForegroundWindow(), session.hwnd)
                # Alternate distant points. The user may move the desktop mouse during
                # every call, but these large remote moves must not drag it along.
                samples = []
                for x in (350, 1550) * 5:
                    before = win32api.GetCursorPos()
                    interaction.move(x, 800)
                    after = win32api.GetCursorPos()
                    samples.append((x, after[0] - before[0]))
                for x, dx in samples[1:]:
                    self.assertLess(dx * (1 if x == 1550 else -1), 600, samples)
                frame = capture.get_frame()
                self.assertEqual(frame.shape, (1080, 1920, 3))
                for x, channel in [(42, 2), (74, 1), (106, 0), (138, 2), (170, 1)]:
                    pixel = frame[42, x]
                    self.assertGreater(pixel[channel], 240)
                    self.assertLess(sum(int(v) for v in pixel) - int(pixel[channel]), 24)
                interaction.send_key("F9")
                deadline = time.monotonic() + 5
                while not session.call("status") and time.monotonic() < deadline:
                    time.sleep(0.05)
                capture.get_frame()  # Attach to the decoded track.
                interaction.send_key("F10")
                while time.monotonic() < deadline:
                    frame = capture.get_frame()
                    if frame is not None and frame[42, 210, 1] > 240:
                        break
                else:
                    self.fail("No fresh video frame after changing the test stream")
                self.assertTrue(session.call("capture_info")["direct"])
                time.sleep(0.8)
                self.assertIsNone(capture.get_frame(), "A stalled track must not feed the route an old frame")
                interaction.send_key("F11")
                self.assertIsNone(capture.get_frame())
                with self.assertRaisesRegex(RuntimeError, "未就绪"):
                    interaction.click(960, 540)
            finally:
                session.close()
