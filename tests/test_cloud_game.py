import ctypes
import json
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import win32api
import win32gui

from cloud.route import RunRouteTask
from cloud.session import PROJECT, Session, build_host
from src.interaction.cloud_game import CloudCapture, CloudInteraction, key_fields
from src.route.navigation import RouteNavigationError, RouteNavigationMixin, RoutePathBlocked
from src.route.store import RoutePose


class CloudTests(unittest.TestCase):
    def test_host_cache_follows_source_content_across_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project, source = root / "OkApCloud.csproj", root / "Program.cs"
            project.write_bytes(b"project")
            source.write_bytes(b"first revision")

            def publish(cmd, check):
                dest = Path(cmd[-1])
                dest.mkdir()
                (dest / "OkApCloud.exe").write_bytes(source.read_bytes())

            with (patch("cloud.session.PROJECT", project), patch("cloud.session.HOST_CACHE", root / "cache"),
                  patch("cloud.session.subprocess.run", side_effect=publish) as builds):
                first = build_host()
                source.write_bytes(b"second revision")
                os.utime(source, (1, 1))
                second = build_host()
                self.assertNotEqual(first, second)
                self.assertEqual(second.read_bytes(), b"second revision")
                source.write_bytes(b"first revision")
                self.assertEqual(build_host(), first)
                self.assertEqual(builds.call_count, 2)

    def test_check_only_resumes_and_preserves_a_lost_reply(self):
        from cloud.launcher import check

        session = Mock()
        with patch("cloud.launcher.CloudCapture") as capture, patch("cloud.launcher.time.sleep"):
            capture.return_value.get_frame.side_effect = [None, TimeoutError("frame timeout")]
            with self.assertRaisesRegex(TimeoutError, "frame timeout"):
                check(session, 5, enter=True)
        self.assertEqual(session.call.call_args_list, [call("resume")])

    def test_timeout_closes_the_pipe_and_rejects_late_replies(self):
        session = object.__new__(Session)
        session.lock, session.replies = threading.RLock(), queue.Queue()
        session.process, session.reader = Mock(), Mock()
        stream = session.process.stdin
        stream.closed = False
        stream.close.side_effect = lambda: setattr(stream, "closed", True)
        with self.assertRaises(TimeoutError):
            session._reply(0)
        session.process.kill.assert_not_called()
        session.replies.put(b'{"value":true}')
        with self.assertRaises(ConnectionError):
            session.call("status")
        stream.write.assert_not_called()

    def test_takeoff_requires_the_ground_prompt_and_confirms_altitude_controls(self):
        task = Mock()
        task.lang.cloud_route.matchers_for_all_locales.side_effect = lambda key: [key]
        task.loop.side_effect = [["ground"], ["transition", "air"], ["air"]]
        task.ocr.side_effect = lambda *_, frame, match: (
            (frame == "ground" and match == ["takeoff"]) or (frame == "air" and match == ["altitude"])
        )
        RunRouteTask._ensure_airborne(task)
        self.assertEqual([call.args for call in task.send_key.call_args_list], [("space",), ("space",)])
        task.send_key.reset_mock()
        RunRouteTask._ensure_airborne(task)
        task.send_key.assert_not_called()
        task.loop.side_effect = [["unknown"], ["unknown"]]
        task.tr.side_effect = str
        with self.assertRaises(RouteNavigationError):
            RunRouteTask._ensure_airborne(task)
        task.send_key.assert_not_called()

    def test_mount_entries_confirm_takeoff_without_a_lift_waypoint(self):
        task = object.__new__(RunRouteTask)
        task._ensure_airborne = Mock()
        with patch.object(RouteNavigationMixin, "_set_mounted", return_value=True):
            self.assertTrue(task._set_mounted(False))
            task._ensure_airborne.assert_not_called()
            self.assertTrue(task._set_mounted(True))
        with patch.object(RouteNavigationMixin, "_take_off_near_point", return_value=True):
            self.assertTrue(task._take_off_near_point())
        self.assertEqual(task._ensure_airborne.call_count, 2)

    def test_airborne_confirmation_precedes_first_height_check_on_a_level_route(self):
        task = object.__new__(RunRouteTask)
        task._can_drive = lambda: True
        checks = Mock()
        task._ensure_airborne, task._settle_flight = checks.airborne, checks.height
        task._follow_line = Mock()
        start, end = RoutePose((0., 0.), True), RoutePose((5., 0.), True)
        task._resting_position = Mock(return_value=end.xz)
        with (patch.object(RunRouteTask, "executor", Mock()),
              patch.object(RouteNavigationMixin, "_set_mounted", return_value=True)):
            task.replay_segment(Mock(), 0, [start, end], locator=SimpleNamespace(position=start.xz))
        self.assertEqual([c[0] for c in checks.mock_calls], ["airborne", "height", "height"])

    def test_departure_requires_an_observed_camera_heading(self):
        task, locator = Mock(), Mock()
        locator.area.projection.rotation_deg = 0
        locator.locate.return_value = (0., 0.)
        for camera in (None, 90.):
            task.loop.return_value = ["frame"]
            with patch("src.route.navigation.minimap_heading", side_effect=[camera, 90.]):
                self.assertEqual(RouteNavigationMixin._face_departure(task, locator, direction=90.), camera is not None)

    def test_predicted_turn_waits_for_camera_without_turning_again(self):
        task, locator = Mock(), Mock()
        locator.area.projection.rotation_deg = 0
        locator.locate.return_value = (0., 0.)
        for headings, confirmed in [([0., 1., None, 10.], True), ([0., 1., None], False)]:
            task.loop.return_value = range(len(headings))
            with patch("src.route.navigation.minimap_heading", side_effect=headings):
                self.assertEqual(RouteNavigationMixin._face_departure(task, locator, direction=10.), confirmed)
            task._route_turn.assert_called_once_with(85, 0)
            task._route_turn.reset_mock()

    def test_departure_corrects_a_turn_that_settles_outside_tolerance(self):
        task, locator = Mock(), Mock()
        locator.area.projection.rotation_deg = 0
        locator.locate.return_value = (0., 0.)
        # The first prediction is within tolerance, but the camera stops 5° short.
        task.loop.return_value = [(0., 0.), (.12, 5.), (.28, 5.), (.32, 5.), (.45, 5.), (.61, 10.)]
        now = 0.
        turns = []

        def heading(frame, *, camera):
            nonlocal now
            now, angle = frame
            return angle

        task._route_turn.side_effect = lambda dx, dy: turns.append((now, dx)) or True
        with (patch("src.route.navigation.time.monotonic", side_effect=lambda: now),
              patch("src.route.navigation.minimap_heading", side_effect=heading)):
            self.assertTrue(RouteNavigationMixin._face_departure(task, locator, direction=10.))
        self.assertEqual(turns, [(0., 85), (.32, 42)])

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
        task._can_drive.return_value = True
        task._face_departure.return_value = False
        with patch("cloud.route.minimap_heading", return_value=None):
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

    def test_camera_wrap_rearms_only_the_remaining_key_duration(self):
        session = object.__new__(Session)
        session.lock, session.process = threading.RLock(), Mock()
        session.process.stdin.closed = False
        session.process.poll.return_value = None
        session._reply = Mock(return_value={"value": True})
        capture = SimpleNamespace(session=session, connected=lambda: True)
        interaction = CloudInteraction(capture, None)
        clock = [0.]

        def sleep(duration):
            clock[0] += duration

        with patch("time.monotonic", side_effect=lambda: clock[0]), patch("time.sleep", side_effect=sleep):
            interaction.send_key_down("w", max_hold=.2)
            interaction.send_key_down("d", max_hold=1.)
            interaction._recenter_camera()
            downs = [json.loads(c.args[0])["args"] for c in session.process.stdin.write.call_args_list]
            downs = [d for d in downs if d["type"] == "keyDown"]
            self.assertEqual([d["code"] for d in downs], ["KeyW", "KeyD", "AltLeft", "KeyD"])
            self.assertAlmostEqual(downs[-1]["maxHoldMs"], 550, delta=1)
            self.assertEqual(interaction.key_deadlines, {"KeyD": 1.})
            clock[0] = 1.
            session.process.stdin.write.reset_mock()
            self.assertFalse(interaction._press_key("d", 1.))
            session.process.stdin.write.assert_not_called()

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
            with patch("cloud.session.host_build_id", return_value="different checkout"), self.assertRaisesRegex(
                    RuntimeError, "源码版本不一致"):
                Session(dest / "OkApCloudTest.exe", Path(tmp) / "browser", background=True)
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
                self.assertIsNone(capture.get_frame(), "The initial canvas has no known presentation time")
                interaction.send_key("F7")
                frame = capture.get_frame()
                self.assertEqual(frame.shape, (1080, 1920, 3))
                for x, channel in [(42, 2), (74, 1), (106, 0), (138, 2), (170, 1)]:
                    pixel = frame[42, x]
                    self.assertGreater(pixel[channel], 240)
                    self.assertLess(sum(int(v) for v in pixel) - int(pixel[channel]), 24)
                time.sleep(.8)
                self.assertIsNone(capture.get_frame(), "Polling a frozen canvas must not renew its age")
                with self.assertRaisesRegex(RuntimeError, "未就绪"):
                    interaction.send_key("b")
                pixel = capture.get_frame()[42, 310]
                self.assertGreater(pixel[1], 240, "Changed focus must reject the key")
                self.assertLess(pixel[2], 24)
                with self.assertRaisesRegex(RuntimeError, "未就绪"):
                    interaction.input_text("云")
                time.sleep(.35)
                interaction.send_key_down("F4")
                with self.assertRaises(RuntimeError):
                    interaction.send_key_up("F4")
                self.assertIn("F4", interaction.keys)
                interaction.input_text("云")
                interaction.send_key_up("F4")
                capture.get_frame()
                interaction.send_key("F7")  # Establish a fresh sample after waiting for focus to return.
                self.assertLess(capture.get_frame()[42, 390, 2], 24)
                interaction.send_key_down("w", max_hold=.12)
                session.call("frame", delayMs=850)
                interaction.send_key_up("w")
                self.assertIsNone(capture.get_frame(), "An update across a long polling gap has unknown age")
                interaction.send_key("F7")
                pixel = capture.get_frame()[42, 270]
                self.assertGreater(pixel[1], 240, "Host must release W during the frame wait")
                self.assertLess(pixel[2], 24)
                interaction.send_key_down("v", max_hold=.08)
                time.sleep(.16)
                with self.assertRaises(RuntimeError):
                    interaction.send_key_up("v")
                self.assertIn("KeyV", interaction.keys)
                time.sleep(.35)
                interaction.send_key_up("v")
                self.assertNotIn("KeyV", interaction.keys)
                interaction.send_key("j")
                interaction.mouse_down(1350, 700)
                interaction.send_key("l")
                with self.assertRaises(RuntimeError):
                    interaction.mouse_up()
                self.assertIn("left", interaction.buttons)
                interaction.send_key("l")
                interaction.mouse_up()
                self.assertNotIn("left", interaction.buttons)
                interaction.send_key_down("x")
                interaction.mouse_down(1350, 700)
                interaction.send_key("F6")
                self.assertFalse(session.call("status"))
                interaction.mouse_up()
                interaction.send_key_up("x")
                time.sleep(.75)
                self.assertTrue(session.call("status"))
                capture.get_frame()
                interaction.send_key("F7")
                frame = capture.get_frame()
                for x in (430, 470, 510):
                    self.assertGreater(frame[42, x, 1], 240)
                    self.assertLess(frame[42, x, 2], 24)
                self.assertGreater(frame[42, 550, 1], 240, "The overlay must never receive the old mouse release")
                interaction.send_key_down("z")
                interaction.send_key_down("y")
                interaction.send_key("F8")
                deadline = time.monotonic() + 5
                while session.call("status") and time.monotonic() < deadline:
                    time.sleep(.03)
                self.assertFalse(session.call("status"))
                self.assertFalse(session.call("resume"), "The diagnostic must leave the Start button alone")
                while not session.call("resume"):
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.05)
                while not session.call("status"):
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.05)
                interaction.send_key_up("z")
                self.assertNotIn("KeyZ", interaction.keys)
                interaction.send_key("y")  # Same key held in the previous document.
                self.assertIsNone(capture.get_frame())
                interaction.send_key("F7")
                frame = capture.get_frame()
                self.assertLess(frame[42, 350, 2], 24, "A held key cannot release into the next document")
                self.assertGreater(frame[42, 350, 1], 240)
                for x in (590, 630):
                    self.assertGreater(frame[42, x, 1], 240)
                    self.assertLess(frame[42, x, 2], 24)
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
                reply = session._reply
                with (patch.object(session, "_reply", side_effect=lambda _: reply(.15)),
                      patch.object(session.process, "kill", wraps=session.process.kill) as kill):
                    with self.assertRaises(TimeoutError):
                        session.call("frame", delayMs=10000)
                    kill.assert_not_called()
                    self.assertEqual(session.process.returncode, 0)
            finally:
                session.close()
