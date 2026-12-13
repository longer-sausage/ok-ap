import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

import cv2

from tests.test_flower_festival_image import _frame
from tools.replay_flower_festival import main, replay


class FlowerReplayTests(unittest.TestCase):
    def test_trial_result_uses_real_ocr_and_previous_step(self):
        frame = _frame(("trial_exit", 1467, 831), ("trial_retry", 1156, 831), ("trial_score_labels", 1234, 602))
        self.assertEqual(replay(frame, last="battle"), ("trial_result", 1585, 850))
        self.assertIsNone(replay(frame, last="visit"))

    def test_high_score_reads_current_preview_instead_of_confirming(self):
        frame = _frame(("insight", 644, 790), ("preview_three_gains", 1577, 210))
        self.assertEqual(replay(frame, high_score=True), ("preview_2", 1042, 919))

    def test_module_entry_resolves_shared_templates_from_project_root(self):
        path = Path(__file__).resolve().parents[1] / "ok_templates/screenshot_20261126_100552.png"
        output = StringIO()
        with redirect_stdout(output):
            main(["--last", "exam_start", str(path)])
        self.assertIn("('skip', 1825, 45)", output.getvalue())

    def test_multiple_files_and_direction(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "修行.png"
            path.write_bytes(cv2.imencode(".png", _frame(("insight", 644, 790)))[1].tobytes())
            output = StringIO()
            with redirect_stdout(output):
                main(["--direction", "勇气", str(path), str(path)])
            self.assertEqual(output.getvalue().splitlines(), [f"{path}\t('choose', 877, 919)"] * 2)

    def test_invalid_screenshot_reports_its_path(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "bad.png"
            path.write_bytes(b"not an image")
            error = StringIO()
            with redirect_stderr(error), self.assertRaises(SystemExit) as caught:
                main([str(path)])
            self.assertEqual(caught.exception.code, 2)
            self.assertIn(str(path), error.getvalue())
