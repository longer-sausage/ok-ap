import importlib
import unittest
from types import SimpleNamespace
from unittest.mock import patch


class TestConfig(unittest.TestCase):
    def test_config_registered_tasks_importable(self):
        from src.config import config

        for module_path, class_name in config["onetime_tasks"] + config["trigger_tasks"]:
            with self.subTest(task=class_name):
                module = importlib.import_module(module_path)
                task_class = getattr(module, class_name)
                self.assertTrue(callable(task_class))

    def test_task_page_groups(self):
        from ok import TriggerTask
        from ok.ui.qt.tasks import tasks_page

        from src.config import config
        from src.patches.task_group_order_patch import install_task_group_order_patch
        from src.tasks.daily.daily_feature import DailyFeature
        from src.tasks.onetime.daily_task import DailyTask

        executor = SimpleNamespace(scene=None, debug=True)
        app = SimpleNamespace(tr=str, locale="zh_CN", debug=True)
        for key in ("onetime_tasks", "trigger_tasks"):
            tasks = [getattr(importlib.import_module(module), name)(executor, app) for module, name in config[key]]
            setattr(executor, key, tasks)

        onetime, triggers = tasks_page.visible_tasks(executor)
        tasks = onetime + triggers
        self.enterContext(patch.object(tasks_page, "task_groups", tasks_page.task_groups))
        install_task_group_order_patch()
        self.assertEqual(list(tasks_page.task_groups(tasks)), ["日常", "刷本与活动", "其他"])
        test_tasks = [task for task in onetime if type(task).__module__.startswith("src.tasks.test.")]
        self.assertTrue(test_tasks)
        self.assertEqual(tasks_page.task_groups(triggers + test_tasks), {})

        def members(group):
            key = tasks_page.GROUP_PREFIX + group
            return {
                type(task).__name__
                for task in tasks
                if tasks_page.matches_filter(task, key, isinstance(task, TriggerTask))
            }

        daily = next(task for task in onetime if isinstance(task, DailyTask))
        subtasks = {item.task_class.__name__ for item in vars(daily).values() if isinstance(item, DailyFeature)}
        self.assertEqual(members("日常"), subtasks | {"DailyTask"})
        self.assertEqual(members("刷本与活动"), {"AbyssTask", "CrisisRaidScoreTask", "ChiyoTask"})
        self.assertEqual(members("其他"), {"ShinyTreasureTask", "KiboSkillTask", "PamiPostTask", "KiboHutLockTask"})

    def test_config_required_keys(self):
        from src.config import config

        for key in ("custom_tasks", "config_folder", "onetime_tasks", "trigger_tasks"):
            self.assertIn(key, config)
        from ok.core.ui_config import resolve_ui_config

        self.assertEqual(resolve_ui_config(config)["type"], "qt")
        self.assertIs(config["plugin"], True)

    def test_uid_overlay_registers_optional_framework_setting(self):
        from ok.util.GlobalConfig import create_basic_options

        from src.config import config

        options = create_basic_options(enable_blur=callable(config.get("blur_area")))
        self.assertIs(options.default_config["Enable Blur"], False)
        self.assertIn("Blur Algorithm", options.default_config)
        self.assertIn("Blur Interval", options.default_config)

    def test_uid_overlay_matches_existing_screenshot_mask(self):
        import numpy as np
        from ok.util.blur import get_blur_rects, make_blur_patches

        from src.config import config

        callback = config["blur_area"]
        for w, h, rect in [(1920, 1080, (163, 1057, 135, 23)), (3840, 2160, (326, 2113, 270, 47))]:
            with self.subTest(size=(w, h)):
                self.assertEqual(get_blur_rects(callback, w, h), [rect])
                frame = np.full((h, w, 3), 255, dtype=np.uint8)
                patches = make_blur_patches(frame, callback, "Blur")
                self.assertEqual(patches[0][:4], rect)
                self.assertTrue(np.all(frame == 255))
                x, y, rw, rh = rect
                expected = frame.copy()
                expected[y : y + rh, x : x + rw] = 0
                np.testing.assert_array_equal(config["screenshot_processor"](frame), expected)
        self.assertEqual(callback(0, 1080), [])
        self.assertEqual(callback(1920, 0), [])

    def test_windows_config_includes_cn_and_jp_executables(self):
        from src.config import config

        windows = config["windows"]
        self.assertIn("AzurPromilia.exe", windows["exe"])
        self.assertIn("AzurPromiliaJP.exe", windows["exe"])
        self.assertEqual(windows["hwnd_class"], "UnityWndClass")


if __name__ == "__main__":
    unittest.main()
