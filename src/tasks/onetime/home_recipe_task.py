"""Discover recipes by visible card labels. No quantities, claims or production."""

from src.tasks.home_orders import locations, recipe_book, recipe_grid
from src.tasks.onetime.home_hub_task import HomeHubTask
from src.tasks.onetime.home_scan_task import BuildingList


class HomeRecipeTask(HomeHubTask):
    scan_count = 0

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "扫描配方"

    def run(self):
        self.scan_count = 0
        account = getattr(self, "current_account_id", "")
        items = locations.load(locations.location_path(account))
        catalog = {}
        ui = BuildingList(self)
        ui.ensure_list()
        for facility in recipe_grid.TABS:
            item = next((item for item in items if item["name"] == facility), None)
            if not item:
                continue
            self.preview_status = f"{self.tr('扫描配方')} · {facility}"
            ui.open_item(item)
            recipe_grid.discover(self, facility, catalog)
            self._leave_cached(ui)
            self.info_set(self.tr("已记录配方"), len(catalog))
        if not catalog:
            raise ValueError(self.tr("配方扫描未完成，请检查生产建筑列表"))
        ui.scroll(144)
        recipe_book.save(recipe_book.book_path(account), catalog)
        self.scan_count = len(catalog)
        self.preview_status = f"{self.tr('已记录配方')} · {len(catalog)}"
