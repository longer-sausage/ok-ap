"""Manual one-time inventory. Never collect or produce during discovery."""

from ok.device.capture_methods.windows_graphics import WindowsGraphicsCaptureMethod
from ok.task.exceptions import CaptureBusyException

from src.core.base_game_task import BaseGameTask
from src.data.page import (
    page_active,
    page_big_month_card,
    page_commission,
    page_home,
    page_home_building,
    page_home_order,
    page_home_restaurant,
    page_mail,
    page_main,
    page_menu,
    page_shop,
)
from src.icons import Icons
from src.tasks.home_orders import locations
from src.tasks.home_orders.interface import is_workshop
from src.tasks.home_orders.recipe_grid import TABS

_ROUTE = (page_main, page_menu, page_home, page_home_building)
_BACK = {
    page_home_order: page_home,
    page_home_restaurant: page_home,
    page_mail: page_menu,
    page_shop: page_main,
    page_active: page_main,
    page_commission: page_main,
    page_big_month_card: page_main,
}


class BuildingList:
    def __init__(self, task):
        self.task = task
        self.list_view: locations.ListView | None = None

    def _page(self, frame):
        if frame is None or frame.shape[:2] != (1080, 1920):
            return None
        matches = [page for page in _ROUTE if self.task._ui_page_appear_in_frame(page, frame)]
        if len(matches) == 1:
            return matches[0]
        if not matches and is_workshop(frame) and self.text(frame, 97, 154, 218, 58) in TABS:
            return "workshop"
        if not matches:
            other = [page for page in _BACK if self.task._ui_page_appear_in_frame(page, frame)]
            if len(other) == 1:
                return other[0]
        return None

    def _check_capture(self):
        # Device refresh at task startup can temporarily detach the WGC frame pool.
        device = self.task.executor.device_manager
        method = device.capture_method
        if (
            not isinstance(method, WindowsGraphicsCaptureMethod)
            or device.uses_child_session()
            or method.hwnd_window is not device.hwnd_window
        ):
            raise RuntimeError(self.task.tr("请先连接国服 PC 游戏窗口，使用 WGC 和 1920×1080 分辨率。"))
        if not method.connected() and method.get_capture_hwnd():
            try:
                method.start_or_stop()
            except CaptureBusyException:
                self.task.sleep(0.2)

    def ensure_list(self):
        """Follow only the non-consuming main → menu → home → production edges."""
        previous = expected = None
        self.list_view = None
        self._check_capture()
        for frame in self.task.loop(24, raise_if_time_out=False):
            if frame is None:
                previous = None
                self._check_capture()
                continue
            page = self._page(frame)
            if page is None or page != previous or (expected is not None and page != expected):
                previous = page
                self.task.sleep(0.2)
                continue
            if page is page_home_building:
                return frame
            if page == "workshop":
                expected = page_home_building
                self.task.send_key("esc")
            else:
                expected = _BACK[page] if page in _BACK else _ROUTE[_ROUTE.index(page) + 1]
                self.task._ui_execute_action(page.links[expected])
            previous = None
            self.task.sleep(1.5)
        raise ValueError(self.task.tr("请打开生产建筑列表并重新扫描设施"))

    def open_item(self, item):
        """Retry once only when every frame still shows the list. Never click through a transition."""
        x, y = locations.locate(self, item)
        for attempt in range(2):
            self.check_list()
            self.task.click(x, y, after_sleep=1.5)
            still_list = True
            seen = False
            for frame in self.task.loop(6, raise_if_time_out=False):
                if frame is None or frame.shape[:2] != (1080, 1920):
                    still_list = False
                elif self.task._ui_page_appear_in_frame(page_home_building, frame):
                    self._verify_view(frame)
                    seen = True
                else:
                    still_list = False
                    if is_workshop(frame):
                        name, _ = self.task._workshop_names(frame)
                        if name == item["name"]:
                            return frame
                        if name:
                            break
                self.task.sleep(0.15)
            if not seen or not still_list or attempt:
                break
        self.list_view = None
        raise ValueError(self.task.tr("请打开生产建筑列表并重新扫描设施"))

    def _verify_view(self, frame):
        if self.list_view is not None:
            try:
                self.list_view.verify(frame)
            except ValueError:
                self.list_view = None
                raise

    def check_list(self):
        for frame in self.task.loop(5, raise_if_time_out=False):
            if (
                frame is not None
                and frame.shape[:2] == (1080, 1920)
                and self.task._ui_page_appear_in_frame(page_home_building, frame)
            ):
                self._verify_view(frame)
                return frame
            self.task.sleep(0.15)
        self.list_view = None
        raise ValueError("Expected PC production list")

    def scroll(self, count):
        self.check_list()
        self.list_view = None
        self.task.move(870, 500)
        self.task.sleep(0.22)
        self.task.scroll(870, 500, count, after_sleep=1.1)

    def text(self, frame, x, y, w, h):
        boxes = self.task.ocr(x / 1920, y / 1080, (x + w) / 1920, (y + h) / 1080, frame=frame, threshold=0.92)
        if len(boxes) == 1 and locations.valid_name(boxes[0].name):
            return boxes[0].name
        return ""

    def name_at(self, frame, x, y):
        return self.text(frame, x - 112, y - 95, 128, 41)

    def title(self):
        previous = ""
        for frame in self.task.loop(6, raise_if_time_out=False):
            name = ""
            if (
                frame is not None
                and frame.shape[:2] == (1080, 1920)
                and not self.task._ui_page_appear_in_frame(page_home_building, frame)
            ):
                name = self.text(frame, 97, 154, 218, 58) or self.text(frame, 97, 245, 218, 52)
            if name and name == previous:
                return name
            previous = name
            self.task.sleep(0.15)
        raise ValueError("Unstable facility title")

    def inspect_title(self, x, y):
        self.check_list()
        self.task.click(x, y, after_sleep=1.5)
        name = self.title()
        self.task.send_key("esc", after_sleep=1.5)
        return name


class HomeScanTask(BaseGameTask):
    ensure_main_on_start = False
    scan_count = 0

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "扫描设施"
        self.description = "自动前往家园。调整设施后请重新扫描，解锁新配方后请扫描配方。"
        self.icon = Icons.Task

    def run(self):
        self.scan_count = 0
        try:
            ui = BuildingList(self)
            ui.ensure_list()
            items = locations.scan(ui)
            locations.save(locations.location_path(getattr(self, "current_account_id", "")), items)
        except (ValueError, OSError) as exc:
            raise RuntimeError(self.tr("请打开生产建筑列表并重新扫描设施")) from exc
        self.scan_count = len(items)
        self.info_set(self.tr("已记录设施"), self.scan_count)
