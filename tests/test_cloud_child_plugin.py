import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from zipfile import ZipFile

from ok import og
from ok.core.script_packager import inspect_script_archive
from PySide6.QtWidgets import QApplication

from plugins.cloud_child import backend
from plugins.cloud_child.device import Bridge
from scripts.release.package_cloud_child import PAYLOAD, PLUGIN_DIR, build_archive


class CloudChildPluginTests(unittest.TestCase):
    def test_archive_is_portable_and_accepted_by_ok(self):
        expected = build_archive(PLUGIN_DIR)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name in PAYLOAD:
                (folder / name).write_bytes(
                    (PLUGIN_DIR / name).read_text(encoding="utf-8").replace("\n", "\r\n").encode()
                )
            (folder / "local-settings.json").write_text("{}", encoding="utf-8")
            archive = folder / "plugin.zip"
            archive.write_bytes(build_archive(folder))
            self.assertEqual(archive.read_bytes(), expected)
            manifest = inspect_script_archive(str(archive))
            self.assertEqual(manifest["file_name"], "cloud_child")
            self.assertEqual(manifest["version"], json.loads((PLUGIN_DIR / "manifest.json").read_bytes())["version"])
            with ZipFile(archive) as bundle:
                self.assertEqual(bundle.namelist(), [f"cloud_child/{name}" for name in PAYLOAD])

    def test_only_installed_edge_is_selected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.dict(os.environ, {"PROGRAMFILES": tmp, "PROGRAMFILES(X86)": tmp, "PATH": tmp}):
                (root / "msedge.exe").touch()
                self.assertIsNone(backend.edge_path())
                edge = root / "Microsoft" / "Edge" / "Application" / "msedge.exe"
                edge.parent.mkdir(parents=True)
                edge.touch()
                self.assertEqual(Path(backend.edge_path() or ""), edge)

    def test_window_requires_reported_edge_executable(self):
        client = Mock()
        cloud = backend.ChildSessionCloud(client, ".", threading.Event())
        for path, expected in [("", False), ("other-msedge.exe", False), (r"C:\test\MSEdge.exe", True)]:
            with self.subTest(path=path):
                client.call.return_value = {"exists": True, "full_path": path}
                self.assertEqual(cloud._window_is_edge(), expected)

    def test_cancelled_login_does_not_resolve_to_saved_credentials(self):
        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        tab = Mock(_disposed=False, _starting=False, _asking_password=False, _logged_in=False)
        tab.view.is_connected = False
        tab._ask_password.return_value = None
        bridge = object.__new__(Bridge)
        with patch.object(og, "main_window", SimpleNamespace(child_session_tab=tab)):
            self.assertFalse(bridge.confirm_windows_login())
            tab._ask_password.assert_called_once_with()
            self.assertFalse(tab._asking_password)
            tab._ask_password.reset_mock()
            tab.view.is_connected = tab._logged_in = True
            self.assertTrue(bridge.confirm_windows_login())
            tab._ask_password.assert_not_called()
