"""Tests for the child-session cloud backend (``main_cloud.py --backend child``)."""

import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from cloud import child_launcher


class ConfigureTests(unittest.TestCase):
    def tearDown(self):
        child_launcher._runtime = None

    def test_configure_selects_the_child_session_path(self):
        from cloud.launcher import WindowChoiceApp
        from src import config as app_config

        self.enterContext(patch.object(WindowChoiceApp, "init_device_manager"))
        self.enterContext(patch.object(child_launcher, "Config", return_value={}))
        saved = dict(app_config.config)
        try:
            child_launcher.configure(Path("C:/tmp/child-profile"))
            windows = app_config.config["windows"]
            self.assertEqual(windows["capture_method"], ["ChildSession"])
            self.assertEqual(windows["exe"], ["msedge.exe"])
            self.assertEqual(windows["hwnd_class"], "Chrome_WidgetWin_1")
            self.assertEqual(app_config.config["child_session"], {"resolution": (1920, 1080)})
            self.assertEqual(app_config.config["config_folder"], "configs/cloud_child")
        finally:
            app_config.config.clear()  # ty: ignore[missing-attribute]
            app_config.config.update(saved)  # ty: ignore[invalid-argument-type]


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        config = patch.object(child_launcher, "Config", return_value={"exclusive_confirmed": True})
        config.start()
        self.addCleanup(config.stop)

    def test_refusal_never_contacts_agent(self):
        runtime = child_launcher.ChildCloudRuntime(Path("p"))
        runtime.confirmed["exclusive_confirmed"] = False
        with (
            patch.object(child_launcher, "og") as og,
            patch.object(child_launcher, "_confirm_exclusive", return_value=False),
        ):
            og.executor = None
            with self.assertRaises(child_launcher.StartCancelled):
                runtime.ensure_started()
            og.device_manager.child_session_client.assert_not_called()
            self.assertFalse(runtime.confirmed["exclusive_confirmed"])
            self.assertTrue(runtime.stop())

    def test_cancel_during_agent_wait(self):
        for reachable in (True, False):
            runtime = child_launcher.ChildCloudRuntime(Path("p"))
            cancel = threading.Event()
            with (
                patch.object(child_launcher, "og") as og,
                patch.object(child_launcher.communicate, "child_session_connect"),
            ):
                og.executor = None
                client = og.device_manager.child_session_client.return_value
                client.try_call.return_value = None

                def wait(timeout, exit_event, cancelled):
                    cancel.set()
                    self.assertTrue(cancelled())
                    return reachable

                client.wait_until_reachable.side_effect = wait
                with self.assertRaises(child_launcher.StartCancelled):
                    runtime.ensure_started(cancel.is_set)
                client.call.assert_not_called()
                client.try_call.assert_called_once_with("ping")
                self.assertIsNone(runtime.cloud)

    def test_cancel_inside_launch_lock_does_not_kill_or_launch(self):
        from cloud import child_session_cloud as backend

        client = MagicMock()
        cloud = backend.ChildSessionCloud(client, Path("p"), threading.Event())
        with (
            patch.object(backend, "edge_path", return_value="msedge.exe"),
            self.assertRaises(child_launcher.StartCancelled),
        ):
            cloud.connect(MagicMock(side_effect=child_launcher.StartCancelled))
        self.assertTrue(cloud.disconnect())
        client.call.assert_not_called()
        client.try_call.assert_called_once_with("ping")

    def test_agent_timeout_excludes_manual_password_entry(self):
        runtime = child_launcher.ChildCloudRuntime(Path("p"))
        client = MagicMock()
        clock = [0.0]
        durations = []

        def wait(timeout, exit_event, cancelled):
            durations.append(timeout)
            clock[0] += timeout
            if len(durations) == 1:
                runtime._agent_deadline_after_login = None
            elif len(durations) == 2:
                runtime.request_password(MagicMock())
            return len(durations) == 3

        client.wait_until_reachable.side_effect = wait
        with patch.object(child_launcher.time, "monotonic", side_effect=lambda: clock[0]):
            runtime._wait_for_agent(client, threading.Event(), None, lambda: None)
        self.assertEqual(durations, [child_launcher.AGENT_TIMEOUT] * 3)

    def test_incompatible_agent_never_changes_target_or_kills(self):
        from cloud import child_session_cloud as backend

        for report in (
            None,
            {},
            {"complete": False, "processes": []},
            {"complete": True},
            {"complete": True, "processes": []},
            {"complete": True, "processes": [], "checked_targets": ["msedge.exe"]},
            {"complete": True, "processes": "msedge.exe"},
        ):
            with self.subTest(report=report):
                client = MagicMock()
                client.call.return_value = report
                cloud = backend.ChildSessionCloud(client, Path("p"), threading.Event())
                with (
                    patch.object(backend, "edge_path", return_value="msedge.exe"),
                    self.assertRaisesRegex(RuntimeError, "核对进程"),
                ):
                    cloud.connect(lambda: None)
                client.call.assert_called_once_with(
                    "process_list", targets=backend.GAME_EXE_NAMES + backend.EDGE_EXE_NAMES
                )
                self.assertTrue(cloud.disconnect())

    def test_cancellation_during_target_configuration_never_kills_that_target(self):
        from cloud import child_session_cloud as backend

        for target in (backend.GAME_SPEC, backend.EDGE_SPEC):
            cloud = backend.ChildSessionCloud(MagicMock(), Path("p"), threading.Event())
            cancelled = threading.Event()

            def configure(spec):
                if spec == target:
                    cancelled.set()
                return True

            def check():
                if cancelled.is_set():
                    raise child_launcher.StartCancelled

            with (
                self.subTest(target=target),
                patch.object(backend, "edge_path", return_value="msedge.exe"),
                patch.object(backend, "block_child_session_game_autolaunch"),
                patch.object(cloud, "_process_count", return_value=0),
                patch.object(cloud, "_configure", side_effect=configure),
                patch.object(cloud, "_wait_processes_gone", return_value=True),
                patch.object(cloud, "_kill_game", return_value=backend.KillResult.NONE) as kill,
            ):
                with self.assertRaises(child_launcher.StartCancelled):
                    cloud.connect(check)
                self.assertTrue(cloud.disconnect())
                self.assertEqual(kill.call_count, 0 if target == backend.GAME_SPEC else 1)

    def test_connect_and_cleanup_exceptions_preserve_stop_retry(self):
        runtime = child_launcher.ChildCloudRuntime(Path("p"))
        with patch.object(child_launcher, "og") as og, patch.object(child_launcher, "ChildSessionCloud") as factory:
            og.executor = None
            cloud = factory.return_value
            cloud.connect.side_effect = RuntimeError("connection")
            cloud.disconnect.side_effect = [RuntimeError("cleanup"), True]
            with self.assertRaisesRegex(RuntimeError, "cleanup"):
                runtime.ensure_started()
            self.assertIs(runtime.cloud, cloud)
            self.assertTrue(runtime.stop())
            self.assertIsNone(runtime.cloud)

    def test_failed_edge_shutdown_keeps_exclusivity_until_retry(self):
        from cloud import child_session_cloud as backend

        cloud = backend.ChildSessionCloud(MagicMock(), Path("p"), threading.Event())
        with (
            patch.object(backend, "edge_path", return_value="msedge.exe"),
            patch.object(backend, "block_child_session_game_autolaunch") as block,
            patch.object(cloud, "_process_count", return_value=0),
            patch.object(cloud, "_close_local_game", return_value=True),
            patch.object(
                cloud,
                "_kill_game",
                side_effect=[backend.KillResult.FAILED, backend.KillResult.FAILED, backend.KillResult.NONE],
            ) as close,
            patch.object(cloud, "_wait_processes_gone", return_value=True),
            patch.object(cloud, "_configure", return_value=True),
            patch.object(cloud, "_launch_edge") as launch,
        ):
            with self.assertRaisesRegex(RuntimeError, "旧 Edge"):
                cloud.connect(MagicMock())
            launch.assert_not_called()
            self.assertEqual(cloud._state, backend.STATE_CLEANUP_PENDING)
            block.assert_called_once_with(True)
            self.assertTrue(cloud.disconnect())
            self.assertEqual(close.call_count, 3)
            self.assertEqual(cloud._state, backend.STATE_DISCONNECTED)
            block.assert_called_with(False)

    def test_stop_restores_target_and_releases_exclusivity(self):
        from cloud import child_session_cloud as backend

        runtime = child_launcher.ChildCloudRuntime(Path("p"))
        cloud = backend.ChildSessionCloud(MagicMock(), Path("p"), threading.Event())
        runtime.cloud = cloud
        cloud._state = backend.STATE_CONNECTED
        cloud._edge_owned = True
        interaction = MagicMock()
        cloud.interaction = interaction
        with (
            patch.object(backend, "block_child_session_game_autolaunch") as block,
            patch.object(cloud, "_close_edge", return_value=True) as close,
            patch.object(cloud, "_configure", return_value=True) as configure,
        ):
            self.assertTrue(runtime.stop())
            interaction.release_inputs.assert_called_once_with()
            close.assert_called_once_with(wait=True)
            configure.assert_called_once_with(backend.GAME_SPEC)
            block.assert_called_once_with(False)
            self.assertIsNone(runtime.cloud)

    def test_stale_mouse_up_is_ignored(self):
        from cloud.child_session_cloud import CloudChildSessionInteraction

        interaction = MagicMock()
        interaction._destroying = True
        self.assertFalse(CloudChildSessionInteraction.mouse_up(interaction))
        interaction._call_ok.assert_not_called()

    def test_scaled_corners_and_cursor_after_stop(self):
        from cloud.child_session_cloud import CloudChildSessionInteraction

        capture = MagicMock(src_size=(800, 600))
        interaction = CloudChildSessionInteraction(capture, MagicMock(), client=MagicMock())
        self.assertEqual(interaction._scale_point(1919, 1079), (799, 599))
        self.assertEqual(interaction._scale_point(-1, -1), (-1, -1))
        with patch.object(interaction, "_call_ok") as send:
            interaction.park_cursor()
            self.assertTrue(interaction.release_inputs())
            interaction.park_cursor()
            send.assert_called_once_with("park")

    def test_flash_tap_only_runs_on_an_available_live_interaction(self):
        from cloud.child_session_cloud import CloudChildSessionInteraction, GameChildSessionInteraction

        interaction = CloudChildSessionInteraction(MagicMock(), MagicMock(), client=MagicMock())
        cancelled = threading.Event().is_set
        args = ("mouse_right", "right", 0.08, 0.25)
        with patch.object(GameChildSessionInteraction, "tap_flash_control", return_value=True) as send:
            self.assertTrue(interaction.tap_flash_control(*args, cancelled=cancelled))
            with patch.object(interaction, "input_lock") as lock:
                lock.acquire.return_value = False
                self.assertFalse(interaction.tap_flash_control(*args, cancelled=cancelled))
                lock.acquire.assert_called_once_with(blocking=False)
            self.assertTrue(interaction.release_inputs())
            self.assertFalse(interaction.tap_flash_control(*args, cancelled=cancelled))
            send.assert_called_once_with(*args, cancelled=cancelled)

    def test_cancel_while_waiting_for_process_exit(self):
        from cloud import child_session_cloud as backend

        cloud = backend.ChildSessionCloud(MagicMock(), Path("p"), threading.Event())
        check = MagicMock(side_effect=[None, child_launcher.StartCancelled])
        with patch.object(cloud, "_process_count", return_value=1) as count, patch.object(backend.time, "sleep"):
            with self.assertRaises(child_launcher.StartCancelled):
                cloud._wait_processes_gone(backend.GAME_EXE_NAMES, 10, check)
            count.assert_called_once_with(backend.GAME_EXE_NAMES)

    def test_signed_out_cloud_retires_without_touching_next_session(self):
        from cloud import child_session_cloud as backend

        client = MagicMock()
        cloud = backend.ChildSessionCloud(client, Path("p"), threading.Event())
        cloud._state = backend.STATE_CONNECTED
        cloud._session_id = 7
        cloud._edge_owned = True
        old_input = cloud.interaction = MagicMock()
        client.call.return_value = {"exists": True, "session": 9}
        self.assertFalse(cloud.connected())
        client.reset_mock()
        with (
            patch.object(backend.win32ts, "WTSEnumerateSessions", return_value=[{"SessionId": 9}]),
            patch.object(backend, "block_child_session_game_autolaunch") as block,
        ):
            self.assertTrue(cloud.disconnect())
            block.assert_called_once_with(False)
        self.assertTrue(old_input._destroying)
        self.assertIsNone(cloud.interaction)
        self.assertFalse(cloud._edge_owned)
        client.call.assert_not_called()
        client.try_call.assert_not_called()

    def test_live_session_waits_for_its_own_agent_before_cleanup(self):
        from cloud import child_session_cloud as backend

        for sessions, error in (([{"SessionId": 7}], None), (None, OSError())):
            cloud = backend.ChildSessionCloud(MagicMock(), Path("p"), threading.Event())
            cloud._state = backend.STATE_CONNECTED
            cloud._session_id = 7
            cloud._edge_owned = True
            cloud.client.try_call.return_value = {"session": 9}
            with patch.object(backend.win32ts, "WTSEnumerateSessions", return_value=sessions, side_effect=error):
                self.assertFalse(cloud.disconnect())
                self.assertTrue(cloud._edge_owned)
                cloud.client.call.assert_not_called()

    def test_pending_stop_blocks_saved_input_until_its_agent_returns(self):
        from cloud import child_session_cloud as backend

        for unavailable in (None, {"session": 9}):
            with self.subTest(unavailable=unavailable):
                client = MagicMock()
                cloud = backend.ChildSessionCloud(client, Path("p"), threading.Event())
                cloud._state = backend.STATE_CONNECTED
                cloud._session_id = 7
                cloud._edge_owned = True
                interaction = backend.CloudChildSessionInteraction(MagicMock(), MagicMock(), client=client)
                cloud.interaction = interaction
                interaction._pressed_keys["w"] = ("w", 1)
                park_after_scroll = interaction.park_cursor
                client.try_call.return_value = unavailable
                with (
                    patch.object(backend.win32ts, "WTSEnumerateSessions", return_value=[{"SessionId": 7}]),
                    patch.object(backend, "block_child_session_game_autolaunch") as block,
                    patch.object(cloud, "_close_edge", return_value=True) as close,
                    patch.object(cloud, "_configure", return_value=True),
                ):
                    self.assertFalse(cloud.disconnect())
                    client.try_call.assert_called_once_with("ping")
                    close.assert_not_called()
                    block.assert_not_called()
                    client.try_call.return_value = {"ok": True, "session": 7}
                    park_after_scroll()
                    client.call.assert_not_called()
                    self.assertEqual(interaction._pressed_keys, {"w": ("w", 1)})
                    self.assertTrue(cloud.disconnect())
                    client.try_call.assert_any_call("key_up", key="w")
                    self.assertFalse(interaction._pressed_keys)
                    close.assert_called_once_with(wait=True)
                    block.assert_called_once_with(False)

    def test_edge_launch_does_not_request_game_login(self):
        from src.interaction.child_session import track_child_session_launch

        manager, callback = MagicMock(), MagicMock()
        client = manager.child_session_client()
        with track_child_session_launch(manager, callback):
            client.call("launch", path="C:/Edge/msedge.exe")
            callback.assert_not_called()
            client.call("launch", path="C:/game.exe")
            callback.assert_called_once()

    def tearDown(self):
        child_launcher._runtime = None

    def test_stop_without_cloud_succeeds(self):
        runtime = child_launcher.ChildCloudRuntime(Path("C:/tmp/p"))
        self.assertTrue(runtime.stop())
        self.assertFalse(runtime.started())

    def test_unreachable_agent_requests_the_child_session(self):
        runtime = child_launcher.ChildCloudRuntime(Path("C:/tmp/p"))
        client = MagicMock()
        client.try_call.return_value = None
        client.wait_until_reachable.return_value = False
        manager = MagicMock()
        manager.child_session_client.return_value = client
        with (
            patch.object(child_launcher, "og") as og,
            patch.object(child_launcher.communicate, "child_session_connect") as connect,
        ):
            og.device_manager = manager
            og.executor.exit_event = None
            with self.assertRaises(RuntimeError):
                runtime.ensure_started()
            connect.emit.assert_called_once_with()
            client.wait_until_reachable.assert_called_once()

    def test_started_cloud_is_installed_on_the_device_manager(self):
        runtime = child_launcher.ChildCloudRuntime(Path("C:/tmp/p"))
        client = MagicMock()
        client.try_call.return_value = {"ok": True}
        manager = MagicMock()
        manager.config = {"capture": "windows", "interaction": ""}
        manager.child_session_client.return_value = client
        cloud = MagicMock()
        cloud.connected.return_value = True
        cloud.capture = object()
        cloud.interaction = object()
        cloud.window = object()
        with (
            patch.object(child_launcher, "og") as og,
            patch.object(child_launcher, "ChildSessionCloud", return_value=cloud) as cloud_class,
        ):
            og.device_manager = manager
            og.executor.exit_event = None
            installed = runtime.ensure_started()
            cloud_class.assert_called_once()
            self.assertIs(installed, cloud)
            self.assertIs(manager.capture_method, cloud.capture)
            self.assertIs(manager.interaction, cloud.interaction)
            self.assertIs(manager.hwnd_window, cloud.window)
            self.assertEqual(manager.config["capture"], "ChildSession")
            self.assertEqual(manager.config["interaction"], "ChildSession")

    def test_stop_clears_the_cloud_when_cleanup_succeeds(self):
        runtime = child_launcher.ChildCloudRuntime(Path("C:/tmp/p"))
        cloud = MagicMock()
        cloud.disconnect.return_value = True
        runtime.cloud = cloud
        self.assertTrue(runtime.stop())
        cloud.disconnect.assert_called_once_with()
        self.assertIsNone(runtime.cloud)

    def test_stop_keeps_the_cloud_when_cleanup_fails(self):
        runtime = child_launcher.ChildCloudRuntime(Path("C:/tmp/p"))
        cloud = MagicMock()
        cloud.disconnect.return_value = False
        runtime.cloud = cloud
        self.assertFalse(runtime.stop())
        self.assertIs(runtime.cloud, cloud)


class PatchTests(unittest.TestCase):
    def test_find_host_never_reports_a_host_window(self):
        import ok.device.capture_methods.hwnd_window as window_tracker
        import ok.device.DeviceManager as manager

        saved = (
            manager.find_hwnd,
            window_tracker.find_hwnd,
            manager.DeviceManager._use_child_session_capture,
            manager.DeviceManager.stop_hwnd,
            manager.DeviceManager.close,
        )
        from ok.core.start_controller import StartController

        saved_start = StartController._start_child_session
        try:
            runtime = MagicMock()
            self.addCleanup(delattr, manager.DeviceManager, "_cloud_child_runtime")
            child_launcher._patch_device_manager(runtime)
            dm = MagicMock()
            host_window = dm.hwnd_window
            for _ in range(6):
                manager.DeviceManager._use_child_session_capture(dm)
                self.assertIs(dm._pc_hwnd_window, host_window)
                dm.hwnd_window = dm._pc_hwnd_window
                dm._pc_hwnd_window = None
            self.assertEqual(manager.find_hwnd("t", ["a"], 1920, 1080), (None, 0, None, 0, 0, 0, 0, []))
            self.assertEqual(window_tracker.find_hwnd("t", ["a"], 1920, 1080), (None, 0, None, 0, 0, 0, 0, []))
        finally:
            (
                manager.find_hwnd,
                window_tracker.find_hwnd,
                manager.DeviceManager._use_child_session_capture,
                manager.DeviceManager.stop_hwnd,
                manager.DeviceManager.close,
            ) = saved
            StartController._start_child_session = saved_start


class EntryTests(unittest.TestCase):
    def test_child_backend_configures_then_launches(self):
        with (
            patch("sys.argv", ["main_cloud.py", "--backend", "child"]),
            patch("main_cloud.os.chdir"),
            patch("main_cloud.ctypes.windll.user32.SetProcessDpiAwarenessContext"),
            patch("cloud.child_launcher.configure") as configure,
            patch("main.main") as app_main,
        ):
            from main_cloud import main

            main()
            configure.assert_called_once()
            app_main.assert_called_once_with()

    def test_child_entry_reaches_device_manager_patch(self):
        from ok import OK, og

        from cloud.launcher import WindowChoiceApp
        from main_cloud import main
        from src.config import config

        class DeviceManagerReady(Exception):
            pass

        def init(app, launch_config):
            app.config = launch_config
            app.device_manager = MagicMock()
            app.device_manager.config = {}
            app.do_init()

        with (
            patch("sys.argv", ["main_cloud.py", "--backend", "child"]),
            patch("main_cloud.os.chdir"),
            patch("main_cloud.ctypes.windll.user32.SetProcessDpiAwarenessContext"),
            patch("pyappify.is_package_install", return_value=False),
            patch("pyappify.pyappify_version", "test"),
            patch.dict(config),
            patch.object(og, "device_manager"),
            patch.object(OK, "__init__", init),
            patch.object(WindowChoiceApp, "init_device_manager"),
            patch.object(child_launcher, "Config", return_value={}),
            patch.object(child_launcher, "_runtime", None),
            patch.object(child_launcher, "_patch_device_manager", side_effect=DeviceManagerReady) as install,
        ):
            with self.assertRaises(DeviceManagerReady):
                main()
            self.assertIsInstance(child_launcher.runtime(), child_launcher.ChildCloudRuntime)
            install.assert_called_once_with(child_launcher.runtime())

    def test_child_rejects_browser_override(self):
        with (
            patch("sys.argv", ["main_cloud.py", "--backend", "child", "--browser", "chrome.exe"]),
            patch("sys.stderr"),
            self.assertRaises(SystemExit) as error,
        ):
            from main_cloud import main

            main()
        self.assertEqual(error.exception.code, 2)

    def test_check_is_rejected_for_the_child_backend(self):
        with (
            patch("sys.argv", ["main_cloud.py", "--backend", "child", "--check"]),
            patch("sys.stderr"),
            self.assertRaises(SystemExit) as error,
        ):
            from main_cloud import main

            main()
        self.assertEqual(error.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
