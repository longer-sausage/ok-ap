import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.tasks.home_orders import locations
from src.tasks.home_orders import recipe_book as book


class RecipeBookTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(locations, "USER_DATA", Path(folder)))
        self.path = book.book_path()
        self.catalog = {}
        self.key = book.recipe_key("磨坊", "金麦面粉")

    def add(self, page, *cards):
        return book.merge_page(self.catalog, "磨坊", "all", page, cards)

    def test_key_and_account_separation(self):
        self.assertEqual(self.key, "r_" + hashlib.sha256("磨坊\n金麦面粉".encode()).hexdigest()[:20])
        self.assertNotEqual(self.key, book.recipe_key("工作室", "金麦面粉"))
        self.assertNotEqual(self.path, locations.location_path())
        self.assertNotEqual(book.book_path("abc"), book.book_path("def"))
        self.assertEqual(book.load(self.path), {})

    def test_center_and_tie(self):
        card = ("金麦面粉", 460, 240)
        self.add(0, card, card)
        self.assertEqual(len(self.catalog), 1)
        self.add(1, ("金麦面粉", 575, 600))
        self.add(2, ("金麦面粉", 584, 560))
        self.add(3, ("金麦面粉", 584, 800))
        self.assertEqual(self.catalog[self.key]["page"], 1)
        self.assertEqual(self.catalog[self.key]["x"], 575)

    def test_reject_ambiguity_even_when_prior_page_would_win(self):
        self.add(0, ("金麦面粉", 600, 580))
        with self.assertRaises(ValueError):
            self.add(1, ("盐", 460, 250), ("金麦面粉", 625, 800), ("金麦面粉", 900, 800))
        self.assertEqual(list(self.catalog), [self.key])
        self.assertEqual(self.catalog[self.key]["y"], 580)

    def test_roundtrip_and_invalid_record_preserves_saved_copy(self):
        for tab, facility in (("all", "磨坊"), ("goods", "工作室"), ("default", "熔炉")):
            book.merge_page(self.catalog, facility, tab, 79, [("木雕·2（小）", 1219, 929)])
        book.save(self.path, self.catalog)
        self.assertEqual(len(self.catalog), 3)
        self.assertEqual(book.load(self.path), self.catalog)
        with self.assertRaises(ValueError):
            book.save(self.path, {"wrong-key": next(iter(self.catalog.values()))})
        self.assertEqual(book.load(self.path), self.catalog)

    def test_bounds_and_types(self):
        for page, x, y in [
            (False, 460, 240),
            (80, 460, 240),
            (-1, 460, 240),
            (0, 459, 240),
            (0, 1220, 240),
            (0, 460, 239),
            (0, 460, 930),
            (0, 460.0, 240),
        ]:
            with self.subTest(page=page, x=x, y=y), self.assertRaises(ValueError):
                self.add(page, ("盐", x, y))
        with self.assertRaises(ValueError):
            book.merge_page(self.catalog, "磨坊", "other", 0, [])
        for name in ("", "盐\n木炭", None):
            with self.assertRaises(ValueError):
                self.add(0, (name, 600, 580))
        self.assertFalse(self.catalog)

    def test_corrupt_file_is_not_a_missing_file(self):
        for data in [
            None,
            {},
            {"version": True, "size": [1920, 1080], "recipes": {}},
            {"version": 1, "size": [1920, 1080], "recipes": {"bad": {}}},
        ]:
            locations.write_json(self.path, data)
            with self.assertRaises(ValueError):
                book.load(self.path)
