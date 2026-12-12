"""Tests for the child-session cloud backend (``main_cloud.py --backend child``)."""

import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from cloud import child_launcher


class ConfigureTests(unittest.TestCase):
    def tearDown(self):
        child_launcher._runtime = None

    def test_configure_selects_the_child_session_path(self):
        from src import config as app_config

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
            child_launcher._patch_device_manager(runtime)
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
