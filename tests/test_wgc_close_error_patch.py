"""Tests for WGC shutdown error downgrade patch."""

from __future__ import annotations

import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from ok.device.capture_methods.windows_graphics import WindowsGraphicsCaptureMethod

from src.patches import wgc_close_error_patch as patch_module


class WgcCloseErrorPatchTest(unittest.TestCase):
    def _install_with_original_close(self, original_close):
        with (
            patch.object(patch_module, "_PATCH_INSTALLED", False),
            patch.object(WindowsGraphicsCaptureMethod, "close", original_close),
        ):
            patch_module.install_wgc_close_error_patch()
            return WindowsGraphicsCaptureMethod.close

    def setUp(self):
        self.capture = SimpleNamespace(exit_event=Event())
        self.capture.exit_event.set()

    def test_running_restore_propagates_wrong_thread(self):
        self.capture.exit_event.clear()

        def raising_close(self):
            raise RuntimeError("[HRESULT 0x8001010E] RPC_E_WRONG_THREAD")

        with self.assertRaisesRegex(RuntimeError, "0x8001010E"):
            self._install_with_original_close(raising_close)(self.capture)

    def test_other_hresult_propagates_even_at_exit(self):
        def raising_close(self):
            raise RuntimeError("[HRESULT 0x80004005]")

        with self.assertRaisesRegex(RuntimeError, "0x80004005"):
            self._install_with_original_close(raising_close)(self.capture)

    def test_signed_wrong_thread_hresult_at_exit(self):
        def raising_close(self):
            error = OSError("COM failure")
            error.winerror = -2147417842
            raise error

        with patch.object(patch_module.logger, "warning") as warning:
            self._install_with_original_close(raising_close)(self.capture)
        warning.assert_called_once()

    def test_hresult_error_is_downgraded_to_warning(self):
        def raising_close(self):
            raise RuntimeError("[HRESULT 0x8001010E] RPC_E_WRONG_THREAD")

        wrapped = self._install_with_original_close(raising_close)
        with patch.object(patch_module.logger, "warning") as warning:
            wrapped(self.capture)
        warning.assert_called_once()
        self.assertIn("HRESULT", warning.call_args.args[0])

    def test_non_hresult_error_still_propagates(self):
        def raising_close(self):
            raise RuntimeError("unexpected failure")

        wrapped = self._install_with_original_close(raising_close)
        with self.assertRaises(RuntimeError):
            wrapped(self.capture)


if __name__ == "__main__":
    unittest.main()
