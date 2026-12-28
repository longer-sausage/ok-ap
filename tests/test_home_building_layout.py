import hashlib
import json
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import cv2
import numpy as np
from ok import Box, WaitFailedException, og
from ok.ui.qt.settings.settings_page import SettingsPage
from ok.util.GlobalConfig import GlobalConfig
from PySide6.QtWidgets import QApplication

from src.config import config
from src.data.home_buildings import HomeBuilding
from src.home.building_layout import BuildingLayout
from src.home.building_session import BuildingSession
from src.home.buildings import BuildingNavigator
from src.home.settings import HOME_SETTINGS_OPTION, REUSE_LAYOUT, reuse_building_layout
from src.interaction.cloud_game import CloudInteraction

MILL = HomeBuilding.MILL
KILN = HomeBuilding.ELEMENTAL_KILN
SHOP = HomeBuilding.WORKSHOP


class LayoutSettingsTests(TestCase):
    def test_visible_default_and_disable(self):
        app = QApplication.instance() or QApplication(["settings", "-platform", "offscreen"])
        with TemporaryDirectory() as tmp, chdir(tmp):
            settings = GlobalConfig(config["global_configs"])
            with (
                patch.object(og, "global_config", settings, create=True),
                patch.object(og, "executor", SimpleNamespace(global_config=settings), create=True),
                patch.object(og, "app", SimpleNamespace(tr=str), create=True),
            ):
                page = SettingsPage()
                self.addCleanup(page.deleteLater)
                self.addCleanup(page.close)
                section = next(s for s in page.sections if s.option.name == HOME_SETTINGS_OPTION.name)
                toggle = section.config_widget_by_key[REUSE_LAYOUT].switch_button
                self.assertTrue(toggle.isChecked())
                self.assertTrue(reuse_building_layout())
                toggle.click()
                app.processEvents()
                self.assertFalse(reuse_building_layout())


class LayoutTests(TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("src.home.building_layout.HOME_LAYOUT_DIR", self.directory))
        self.task = Mock()
        self.read = self.enterContext(patch("src.home.building_session.ProductionPanel")).return_value.read_queue
        self.read.return_value = (None, 2)
        self.pages = [[MILL, KILN], [SHOP], [KILN]]
        self.frame = np.zeros((1080, 1920, 3), np.uint8)
        self.offset = 0
        self.visit()

    def visit(self, account="a"):
        self.page = 0
        self.nav = BuildingNavigator(self.task)
        self.nav.ensure_list = Mock()
        self.nav.close = Mock()
        self.nav.leave_to_home = Mock()
        self.nav.list_frame = Mock(side_effect=lambda: self.frame)
        self.nav.cards = Mock(side_effect=self.cards)
        self.scrolls = self.nav.scroll = Mock(side_effect=self.scroll)
        self.scans = self.nav.index_buildings = Mock(wraps=self.nav.index_buildings)
        self.opens = self.nav.open = Mock()
        self.session = BuildingSession(self.task, lambda _: self.nav, account=account)

    def scroll(self, *, down):
        target = self.page + (1 if down else -1)
        if 0 <= target < len(self.pages):
            self.page = target
            return False
        return True

    def cards(self, building, frame):
        self.assertIs(frame, self.frame)
        return {
            (0, i): Box(240 + i * 347, 200 + self.offset, 124, 112)
            for i, b in enumerate(self.pages[self.page])
            if b == building
        }

    def prime(self):
        self.session.probe_all([MILL])
        self.session.leave()
        self.visit()
        return next(self.directory.glob("*.json"))

    def test_repository_grid_with_native_recognition_and_open(self):
        image = Path(__file__).resolve().parents[1] / "ok_templates/home_buildings_idle.png"
        frame = cv2.imdecode(np.fromfile(image, dtype=np.uint8), cv2.IMREAD_COLOR)
        assert frame is not None
        self.frame = frame
        self.pages = [[MILL]]
        self.nav.cards = BuildingNavigator.cards.__get__(self.nav)
        self.session.probe_all([MILL])
        self.session.leave()
        self.nav.open = BuildingNavigator.open.__get__(self.nav)
        self.nav.list_ready = Mock(side_effect=lambda frame: frame is self.frame)
        self.nav.on_building = Mock(side_effect=[False, False, False, True])
        self.task.loop_with_raid_notice.return_value = [
            (None, False),
            (self.frame, True),
            (self.frame, False),
            (self.frame, False),
        ]
        row = self.session.probe_all([MILL])[MILL][0]
        self.assertEqual(self.scans.call_count, 1)
        self.task.click_box.assert_called_once()
        clicked = self.task.click_box.call_args.args[0]
        self.assertIsNot(clicked, row.card)
        self.assertEqual(clicked.center(), row.card.center())

    def test_cloud_overlap_is_an_anchor_not_an_extra_instance(self):
        self.task.executor.interaction = Mock(spec=CloudInteraction)
        self.pages = [[MILL], [MILL, KILN]]
        self.nav.cards = Mock(
            side_effect=lambda b, f: {
                cell: Box(box.x, box.y - 34 * self.page, box.width, box.height)
                for cell, box in self.cards(b, f).items()
            }
        )
        with patch("src.home.buildings.building_scroll_distance", return_value=34):
            self.session.probe_all([MILL])
        self.session.leave()
        with patch("src.home.buildings.building_scroll_distance", return_value=34):
            rows = self.session.probe_all([MILL, KILN])
        self.assertEqual([o.page for o in rows[MILL]], [0])
        self.assertEqual([o.page for o in rows[KILN]], [1])
        self.scans.assert_called_once()
        self.assertIsNone(BuildingLayout.load("a", False))
        self.session.leave()
        with patch("src.home.buildings.building_scroll_distance", return_value=100):
            rows = self.session.probe_all([MILL])
        self.assertEqual(len(rows[MILL]), 2)
        self.assertEqual(self.scans.call_count, 2)

    def test_deleted_first_page_changes_absolute_numbers(self):
        self.pages = [[SHOP], [MILL], [KILN]]
        self.prime()
        self.pages.pop(0)
        rows = self.session.probe_all([MILL, KILN])
        self.assertEqual([rows[b][0].page for b in (MILL, KILN)], [0, 1])

    def test_peak_order_does_not_renumber_instances(self):
        self.pages = [[MILL, MILL]]
        cards = {(1, 0): Box(240, 507, 124, 112), (0, 0): Box(240, 200, 124, 112)}
        self.nav.cards = Mock(side_effect=lambda b, _: cards if b == MILL else {})
        for _ in range(2):
            rows = self.session.probe_all([MILL])[MILL]
            self.assertEqual([(o.number, o.card.y) for o in rows], [(0, 200), (1, 507)])
            self.session.leave()
            cards = dict(reversed(cards.items()))
        self.scans.assert_called_once()

    def test_full_scan_without_cache_uses_the_same_instance_numbers(self):
        self.visit(None)
        self.pages = [[MILL, MILL]]
        cards = {(1, 0): Box(240, 507, 124, 112), (0, 0): Box(240, 200, 124, 112)}
        self.nav.cards = Mock(return_value=cards)
        rows = self.session.probe_all([MILL])[MILL]
        self.assertEqual([(o.number, o.card.y) for o in rows], [(0, 200), (1, 507)])

    def test_limit_does_not_scroll_into_a_sixth_page_between_probes(self):
        self.pages = [[SHOP]] * 5 + [[MILL]]
        for _ in range(2):
            self.assertEqual(self.session.probe_all([KILN], keep_last_open=True)[KILN], [])
            self.assertEqual(self.page, 4)
        self.assertFalse(list(self.directory.glob("*.json")))

    def test_invalid_layout_fields_and_excessive_nesting(self):
        path = self.prime()
        _, payload = json.loads(path.read_bytes())
        for index, value in ((1, "x"), (2, None), (3, 1)):
            card = payload[3][0][0]
            saved = card[index]
            card[index] = value
            digest = hashlib.sha256(json.dumps(payload).encode()).hexdigest()
            path.write_bytes(json.dumps([digest, payload]).encode())
            self.assertIsNone(BuildingLayout.load("a", False))
            card[index] = saved
        path.write_bytes(b"[" * 2000 + b"]" * 2000)
        self.assertIsNone(BuildingLayout.load("a", False))

    def test_identical_pages_require_known_origin(self):
        self.pages = [[MILL], [MILL]]
        self.prime()
        self.page = 1
        rows = self.session.probe_all([MILL])[MILL]
        self.assertEqual([r.number for r in rows], [0, 1])
        self.scans.assert_not_called()
        self.assertEqual(self.scrolls.call_count, 3)

    def test_restart_first_page_and_disabled_cost(self):
        path = self.prime()
        original = path.read_bytes()
        self.read.return_value = (None, 4)
        self.offset = 75
        row = self.session.probe_all([MILL])[MILL][0]
        self.assertEqual((row.free_slots, row.card.y), (4, 275))
        self.scans.assert_not_called()
        self.scrolls.assert_called_once_with(down=False)
        self.opens.assert_called_once_with(MILL, row.card)
        self.visit(None)
        with patch.object(BuildingLayout, "load") as load:
            self.session.probe_all([MILL])
            load.assert_not_called()
        self.assertEqual(self.scrolls.call_count, 6)
        self.assertEqual(path.read_bytes(), original)

    def test_same_page_grouping_keeps_numbers_and_reuses_panel(self):
        self.prime()
        rows = self.session.probe_all([KILN, MILL], keep_last_open=True)
        self.assertEqual([(o.number, o.page) for o in rows[KILN]], [(0, 0), (1, 2)])
        self.assertEqual(self.scrolls.call_count, 3)
        self.assertEqual(self.session.current, (KILN, 1))
        self.assertEqual(self.opens.call_count, 3)
        self.session.leave()
        self.session.probe_all([MILL])
        self.scans.assert_not_called()

    def test_account_isolation_corruption_resolution_and_expiry(self):
        path = self.prime()
        self.visit("b")
        self.session.probe_all([MILL])
        self.scans.assert_called_once()
        self.assertEqual(len(list(self.directory.glob("*.json"))), 2)
        path.write_bytes(b"{}")
        self.visit()
        self.session.probe_all([MILL])
        self.scans.assert_called_once()
        self.visit()
        self.frame = self.frame[::2, ::2]
        self.session.probe_all([MILL])
        self.scans.assert_called_once()
        self.visit()
        with patch("src.home.building_layout.time.time", return_value=path.stat().st_mtime + 3601):
            self.session.probe_all([MILL])
        self.scans.assert_called_once()

    def test_changed_page_discards_partial_reads_and_updates_instances(self):
        self.prime()
        self.pages[2] = [KILN, KILN]
        rows = self.session.probe_all([KILN])[KILN]
        self.assertEqual([o.number for o in rows], [0, 1, 2])
        self.scans.assert_called_once()
        self.visit()
        self.pages[0].reverse()
        self.assertEqual(self.session.probe_all([MILL])[MILL][0].card.x, 587)
        self.scans.assert_called_once()
        self.visit()
        self.pages.pop()
        self.assertEqual(len(self.session.probe_all([KILN])[KILN]), 1)
        self.visit()
        self.assertEqual(len(self.session.probe_all([KILN])[KILN]), 1)
        self.scans.assert_not_called()

    def test_non_production_page_anchors(self):
        self.pages = [[MILL], [SHOP], [KILN], [HomeBuilding.HATCH_STATION]]
        self.prime()
        self.page = 3
        rows = self.session.probe_all([MILL])
        self.scans.assert_not_called()
        self.assertEqual(rows[MILL][0].page, 0)
        self.opens.assert_called_once()

    def test_unknown_target_and_scan_limit_do_not_replace_good_layout(self):
        path = self.prime()
        original = path.read_bytes()
        self.pages.extend([[SHOP], [HomeBuilding.FURNACE], [KILN]])
        rows = self.session.probe_all([HomeBuilding.FURNACE])
        self.assertEqual(len(rows[HomeBuilding.FURNACE]), 1)
        self.scans.assert_called_once()
        self.assertEqual(path.read_bytes(), original)

    def test_unverified_page_or_open_timeout_keeps_layout(self):
        path = self.prime()
        original = path.read_bytes()
        self.opens.side_effect = WaitFailedException
        with self.assertRaises(WaitFailedException):
            self.session.probe_all([MILL])
        self.scans.assert_not_called()
        self.visit()
        self.pages[0] = []
        self.assertEqual(self.session.probe_all([MILL])[MILL], [])
        self.assertEqual(path.read_bytes(), original)
