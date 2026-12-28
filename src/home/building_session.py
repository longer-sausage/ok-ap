"""Building management session shared by dispatch and read-only queue probes."""

from collections.abc import Callable, Collection
from dataclasses import dataclass

from ok.feature.Box import Box

from src.core.base_game_task import BaseGameTask
from src.data.home_buildings import HomeBuilding
from src.home.building_layout import BuildingLayout, LayoutChanged
from src.home.buildings import BuildingNavigator, PageUnreachable
from src.home.forge import ForgePanel
from src.home.production import ProductionPanel, find_claim_baskets


@dataclass(frozen=True, slots=True)
class BuildingObservation:
    """Instance numbers are zero-based within each building's index."""

    building: HomeBuilding
    number: int
    page: int
    card: Box
    free_slots: int
    baskets: int = 0


class BuildingSession:
    """Reuse list positions and a confirmed open panel until leave()."""

    def __init__(
        self,
        task: BaseGameTask,
        navigator: Callable[[BaseGameTask], BuildingNavigator] = BuildingNavigator,
        *,
        account: str | None = None,
    ):
        self.account = account
        self.task = task
        self._navigator = navigator
        self.nav: BuildingNavigator | None = None
        self.locations: dict[HomeBuilding, list[tuple[int, Box]]] = {}
        self.page = 0
        self.current: tuple[HomeBuilding, int] | None = None
        self._needs_close = False

    def _index(self, targets: set[HomeBuilding]) -> BuildingLayout | None:
        if self.nav is None:
            self.nav = self._navigator(self.task)
        else:
            self.close_panel()
            if self.page:
                self.nav.seek(self.page, 0)
                self.page = 0
        if self.account is None:
            result = self.nav.index_buildings(targets, exhaustive=True)
        else:
            result = self.nav.index_buildings(targets, exhaustive=True, record_layout=True)
        for building in targets:
            self.locations[building] = result.locations.get(building, [])
        self.page = result.page
        return result.layout

    def _revisit(self, layout: BuildingLayout, targets: Collection[HomeBuilding]):
        assert self.nav is not None
        observations = {b: [] for b in targets}
        self.locations = {b: [] for b in targets}
        self.close_panel()
        live = self.nav.layout_cards(layout)
        matches = [i for i in range(len(layout.pages)) if layout.match(i, live) is not None]
        if not matches:
            raise LayoutChanged
        if len(matches) == 1:
            self.page = matches[0]
        else:
            # Identical pages cannot establish the instance number without a known origin.
            self.nav.first_page()
            self.page = 0
            live = self.nav.layout_cards(layout)
        for page, cards in enumerate(layout.pages):
            if not any(b in observations and not overlap for b, _, _, overlap in cards):
                continue
            if page != self.page:
                self.close_panel()
                self.nav.seek(self.page, page)
                self.page = page
                live = self.nav.layout_cards(layout)
            verified = layout.match(page, live)
            if verified is None:
                raise LayoutChanged
            for building, card in verified:
                if building in observations:
                    rows = observations[building]
                    self.locations[building].append((page, card))
                    rows.append(self.probe(building, len(rows), page, card))
        return observations

    def open(self, building: HomeBuilding, number: int, target_page: int, card: Box) -> None:
        location = building, number
        if self.current == location:
            return
        if self.nav is None:
            self.nav = self._navigator(self.task)
            self.nav.ensure_list()
        self.close_panel()
        self.nav.seek(self.page, target_page)
        self.page = target_page
        # An interrupted open may already have entered the detail page.
        self._needs_close = True
        self.nav.open(building, card)
        self.current = location

    def probe(self, building: HomeBuilding, number: int, page: int, card: Box) -> BuildingObservation:
        """Read one queue and leave its panel open. On failure let the caller decide when to leave."""
        self.open(building, number, page, card)
        assert self.nav is not None
        try:
            if building == HomeBuilding.FORGE:
                _, free, baskets = ForgePanel(self.nav).read_queue()
            else:
                frame, free = ProductionPanel(self.nav, building).read_queue("free production slots")
                baskets = 0 if free else len(find_claim_baskets(self.task, frame))
            return BuildingObservation(building, number, page, card, free, baskets)
        except BaseException:
            self.current = None
            raise

    def probe_all(
        self, targets: Collection[HomeBuilding], *, keep_last_open: bool = False
    ) -> dict[HomeBuilding, list[BuildingObservation]]:
        """Resolve list positions and read every requested instance, preserving per-type order."""
        observations = {building: [] for building in targets}
        if not observations:
            return observations
        previous = None
        if self.account is not None:
            if self.nav is None:
                self.nav = self._navigator(self.task)
                self.nav.ensure_list()
            previous = BuildingLayout.load(self.account, self.nav.cloud)
            if previous and previous.fresh and observations.keys() <= previous.counts.keys():
                try:
                    rows_by_type = self._revisit(previous, observations)
                except (LayoutChanged, PageUnreachable):
                    self.task.log_info("Building layout changed, refreshing positions")
                else:
                    if not keep_last_open:
                        self.close_panel()
                    self.task.log_info(f"Reused building layout: {sum(map(len, rows_by_type.values()))} instances")
                    return rows_by_type
            self.close_panel()
            # The list may already have been open at a nonzero offset.
            self.nav.first_page()
            self.page = 0
        layout = self._index(set(observations))
        if previous and layout and previous.counts - layout.counts:
            # A missed card or premature boundary must not replace a known instance.
            candidate = layout
            layout = self._index(set(observations))
            if layout is None or layout.counts != candidate.counts or len(layout.pages) != len(candidate.pages):
                layout = None
        for building, rows in observations.items():
            for number, (page, card) in enumerate(self.locations[building]):
                rows.append(self.probe(building, number, page, card))
        if not keep_last_open:
            self.close_panel()
        if self.account is not None and layout is not None:
            try:
                layout.save(self.account)
            except OSError:
                self.task.log_warning("Could not save building layout")
        return observations

    def close_panel(self) -> None:
        try:
            if self._needs_close:
                assert self.nav is not None
                self.nav.close()
        finally:
            self.current = None
            self._needs_close = False

    def leave(self) -> None:
        try:
            self.close_panel()
            if self.nav is not None:
                self.nav.leave_to_home()
        finally:
            self.nav = None
            self.locations.clear()
            self.page = 0
