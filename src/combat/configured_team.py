from src.combat.combat import CombatTeamError
from src.combat.default_scheduler import DefaultScheduler
from src.combat.team_manager import TeamManager, team_manager
from src.image.team_portraits import SLOT_COUNT


class ConfiguredTeamManager(TeamManager):
    def __init__(self, factory, slots):
        super().__init__(store=team_manager.store, factory=factory)
        self.slots = slots

    def instantiate(self, combat, frame, count, previous):
        if count != len(self.slots):
            raise CombatTeamError(f"Configured team has {len(self.slots)} slots, game HUD shows {count}")
        return [
            self.factory.create(combat, index, name, 1.0, previous[index] if index < len(previous) else None)
            for index, name in enumerate(self.slots)
        ]


def configured_team(config, factory, scheduler_cls=DefaultScheduler):
    team_name = config.get("active_team", "")
    if not team_name:
        return None
    team = config["teams"][team_name]
    slots = team["slots"]
    if not isinstance(slots, list) or not 1 <= len(slots) <= SLOT_COUNT:
        raise ValueError("Configured team must list one to three slots in game order")
    for name in slots:
        if not isinstance(name, str) or factory.get_spec(name) is None:
            raise ValueError(f"Unknown character in team {team_name!r}: {name!r}")
    opener = team.get("opener")
    if opener is not None and (type(opener) is not int or not 1 <= opener <= len(slots)):
        raise ValueError("Team opener must be a one-based slot number")

    class TeamScheduler(scheduler_cls):
        def choose_opener(self, current):
            if opener is None:
                return super().choose_opener(current)
            return self.combat.chars[opener - 1]

    return ConfiguredTeamManager(factory, tuple(slots)), TeamScheduler
