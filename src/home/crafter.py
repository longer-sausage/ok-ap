"""Unified building-crafter protocol separating queue submission from inventory and scheduling."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from src.data.home_buildings import HomeBuilding
from src.data.home_recipes import FORGING_RECIPES_BY_ID
from src.home.buildings import BuildingNavigator
from src.home.forge import ForgePanel, ForgeRecipeLockedError, ForgeTargetingOccupiedError, planned_slot_targets
from src.home.planner import Batch, PlannedJob
from src.home.production import (
    QUEUE_CAPACITY,
    BatchUnconfirmed,
    InsufficientMaterials,
    ProductionPanel,
    RecipeNotFoundError,
)
from src.home.workshop import Workshop


class EnqueueStatus(Enum):
    ENQUEUED = "enqueued"
    QUEUE_FULL = "queue_full"
    INSUFFICIENT_MATERIALS = "insufficient_materials"
    RECIPE_LOCKED = "recipe_locked"
    RECIPE_NOT_FOUND = "recipe_not_found"
    TARGETING_SLOT_OCCUPIED = "targeting_slot_occupied"
    BATCH_UNCONFIRMED = "batch_unconfirmed"


@dataclass(frozen=True, slots=True)
class EnqueueResult:
    status: EnqueueStatus
    quantity: int = 0
    slot: int = 0
    eta_seconds: int = 0
    detail: str = ""


class BuildingCrafter(Protocol):
    building: HomeBuilding

    def idle(self) -> bool: ...

    def enqueue(
        self,
        job: PlannedJob,
        *,
        before_start: Callable[[int], None] | None = None,
    ) -> EnqueueResult: ...


class OrdinaryCrafter:
    """Adapter for standard production buildings (one batch per queue slot)."""

    def __init__(self, workshop: Workshop):
        self.workshop = workshop
        self.building = workshop.building

    def idle(self) -> bool:
        return self.workshop.idle()

    def particle_stock(self, recipe, required: int) -> int:
        return self.workshop.particle_stock(recipe, required)

    def enqueue(
        self,
        job: PlannedJob,
        *,
        before_start: Callable[[int], None] | None = None,
    ) -> EnqueueResult:
        batch = Batch(job.target, job.quantity, job.inputs)
        try:
            running = self.workshop.enqueue(
                batch,
                before_start=before_start,
                auto_substitute=job.direct_run,
            )
        except InsufficientMaterials as exc:
            return EnqueueResult(EnqueueStatus.INSUFFICIENT_MATERIALS, detail=str(exc))
        except RecipeNotFoundError as exc:
            return EnqueueResult(EnqueueStatus.RECIPE_NOT_FOUND, detail=str(exc))
        except BatchUnconfirmed as exc:
            return EnqueueResult(EnqueueStatus.BATCH_UNCONFIRMED, detail=str(exc))
        if running is None:
            return EnqueueResult(EnqueueStatus.QUEUE_FULL)
        count = running.batch.quantity
        return EnqueueResult(
            EnqueueStatus.ENQUEUED,
            quantity=count,
            slot=running.slot,
            eta_seconds=job.seconds_per_unit * count,
        )


class ForgeCrafter:
    """Adapter for HomeBuilding.FORGE (one piece per queue slot, no inventory policy)."""

    def __init__(self, panel: ForgePanel):
        self.panel = panel
        self.building = panel.building

    def idle(self) -> bool:
        return self.panel.idle()

    def enqueue(
        self,
        job: PlannedJob,
        *,
        before_start: Callable[[int], None] | None = None,
    ) -> EnqueueResult:
        recipe = FORGING_RECIPES_BY_ID[job.recipe_id]
        frame, free_slots, _baskets = self.panel.read_queue("forge queue")
        if free_slots <= 0:
            return EnqueueResult(EnqueueStatus.QUEUE_FULL)
        try:
            frame = self.panel.open_recipe(frame, recipe)
            planned_items = {k for k, _ in job.inputs}
            locked_slots = planned_slot_targets(recipe, planned_items)
            if planned_items:
                frame = self.panel.select_planned_materials(frame, recipe, planned_items)
            frame = self.panel.ensure_materials(frame, recipe, locked_slots=locked_slots)
            actual = self.panel.start_batch(
                frame,
                recipe,
                min(job.quantity, free_slots),
                free_slots,
                before_start=before_start,
                planned_slots=locked_slots,
            )
        except InsufficientMaterials as exc:
            return EnqueueResult(EnqueueStatus.INSUFFICIENT_MATERIALS, detail=str(exc))
        except ForgeRecipeLockedError as exc:
            return EnqueueResult(EnqueueStatus.RECIPE_LOCKED, detail=str(exc))
        except RecipeNotFoundError as exc:
            return EnqueueResult(EnqueueStatus.RECIPE_NOT_FOUND, detail=str(exc))
        except ForgeTargetingOccupiedError as exc:
            return EnqueueResult(EnqueueStatus.TARGETING_SLOT_OCCUPIED, detail=str(exc))
        except BatchUnconfirmed as exc:
            return EnqueueResult(EnqueueStatus.BATCH_UNCONFIRMED, detail=str(exc))
        self.panel.task.log_info(f"Queued {self.building.value}: {recipe.name} × {actual}")
        return EnqueueResult(
            EnqueueStatus.ENQUEUED,
            quantity=actual,
            slot=QUEUE_CAPACITY - free_slots,
            eta_seconds=recipe.seconds * actual,
        )


def crafter_for(nav: BuildingNavigator, building: HomeBuilding) -> BuildingCrafter:
    if building == HomeBuilding.FORGE:
        return ForgeCrafter(ForgePanel(nav))
    return OrdinaryCrafter(Workshop(ProductionPanel(nav, building)))
