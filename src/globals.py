from PySide6.QtCore import QObject

from ok import og

from src.patches.startup_patches import install_startup_patches


class Globals(QObject):

    def __init__(self, exit_event):
        super().__init__()
        # ok-script creates my_app for the desktop launchers and the CLI.
        og.app.start_controller.STARTED_WINDOW_MIN_SIZE = og.app.config["supported_resolution"]["min_size"]
        install_startup_patches()

    def on_show_main_window(self, window):
        if not window.config.get("check_updates_on_startup", True):
            # The framework calls this check when the window first appears.
            window._startup_update_check = lambda: None

        runtime = og.ok
        if runtime._runtime_started or runtime.args.get("task"):
            return
        if not window.basic_global_config.get("Auto Start Game When App Starts"):
            return

        from src.tasks.onetime.daily_task import DailyTask

        daily_task = runtime.task_executor.get_task_by_class(DailyTask)
        if daily_task is None or not daily_task.config.get(DailyTask.AUTO_RUN_ON_START):
            return

        start_runtime = runtime.start_runtime
        controller = runtime.app.start_controller

        def start_runtime_with_daily():
            runtime.start_runtime = start_runtime
            start = controller.start

            def start_with_daily(task=daily_task, exit_after=False):
                return start(task, exit_after=exit_after)

            # Only the initial runtime startup uses this default task.
            controller.start = start_with_daily
            try:
                return start_runtime()
            finally:
                controller.start = start

        runtime.start_runtime = start_runtime_with_daily
