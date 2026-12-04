import tomllib
from dataclasses import dataclass
from math import isfinite
from pathlib import Path

from src.char import BASE_CHAR_NAME, normalize_binding_name
from src.char.base_char import BaseChar, SwitchPriority
from src.char.tushan_xiaoyu import FanBondAction

CHARACTER_DIRECTORY = Path(__file__).resolve().parents[2] / "assets/combat/characters"
ROLE_FILE = CHARACTER_DIRECTORY.parent / "roles.toml"
ACTION_NAMES = ("skill", "skill_once", "attack", "hold_attack", "wait", "if_skill_ready", "fan_bond")
SKILLS = ("r", "e", "q")


@dataclass(frozen=True)
class Action:
    kind: str
    value: str | int | float
    settle: float | None
    then: tuple["Action", ...]
    otherwise: tuple["Action", ...]


@dataclass(frozen=True)
class CharacterPlan:
    name: str
    display_name: str
    role: str
    priority: SwitchPriority
    rotation: tuple[Action, ...]
    defer_opening: bool
    wait_for_allies: str


def _duration(value):
    return type(value) in (int, float) and isfinite(value) and value >= 0


def _read_rotation(entries):
    if not isinstance(entries, list):
        raise ValueError("rotation, then and otherwise must be arrays")
    return tuple(_read_action(entry) for entry in entries)


def _read_action(entry):
    if not isinstance(entry, dict):
        raise ValueError(f"Expected an action table: {entry!r}")
    operations = [kind for kind in ACTION_NAMES if kind in entry]
    if len(operations) != 1:
        raise ValueError(f"Expected one operation: {entry!r}")
    kind = operations[0]
    value = entry[kind]
    settle = entry.get("settle")
    allowed = {kind}
    if kind in ("skill", "skill_once", "if_skill_ready"):
        allowed.add("then")
    if kind == "if_skill_ready":
        allowed.add("otherwise")
    if kind in ("hold_attack", "skill_once"):
        allowed.add("settle")
    if entry.keys() - allowed:
        raise ValueError(f"Unsupported action options: {entry!r}")
    if kind in ("skill", "skill_once", "if_skill_ready"):
        valid = value in SKILLS
    elif kind == "attack":
        valid = type(value) is int and value > 0
    else:
        valid = _duration(value)
    if not valid or (settle is not None and not _duration(settle)):
        raise ValueError(f"Invalid action value: {entry!r}")
    return Action(kind, value, settle, _read_rotation(entry.get("then", [])),
                  _read_rotation(entry.get("otherwise", [])))


def _read_plan(name, data):
    if not name.isidentifier() or normalize_binding_name(name) == BASE_CHAR_NAME:
        raise ValueError(f"Invalid character ID: {name!r}")
    unknown = data.keys() - {"display_name", "role", "switch_priority", "rotation", "defer_opening", "wait_for_allies"}
    if unknown:
        raise ValueError(f"Unknown fields: {', '.join(sorted(unknown))}")
    display_name = data["display_name"]
    if not isinstance(display_name, str) or not display_name.strip():
        raise ValueError("display_name must be nonempty text")
    defer_opening = data.get("defer_opening", False)
    if type(defer_opening) is not bool:
        raise ValueError("defer_opening must be a boolean")
    wait_for_allies = data.get("wait_for_allies", "none")
    if wait_for_allies not in ("none", "all", "openers"):
        raise ValueError("wait_for_allies must be none, all or openers")
    rotation = _read_rotation(data["rotation"])
    if not rotation:
        raise ValueError("rotation must contain at least one action")
    return CharacterPlan(name, display_name, data.get("role", ""), SwitchPriority[data.get("switch_priority", "NORMAL")],
                         rotation, defer_opening, wait_for_allies)


def load_role_plans():
    with ROLE_FILE.open("rb") as file:
        plans = tomllib.load(file)
    return {role: _read_plan(role, {"display_name": role, "role": role, **data}) for role, data in plans.items()}


def load_character_plans(directory=CHARACTER_DIRECTORY):
    plans = {}
    with ROLE_FILE.open("rb") as file:
        roles = tomllib.load(file)
    for path in sorted(directory.glob("*.toml")):
        try:
            with path.open("rb") as file:
                data = tomllib.load(file)
            defaults = roles[data["role"]] if "role" in data else {}
            plan = _read_plan(path.stem, defaults | data)
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f"{path}: {error}") from error
        plans[plan.name] = plan
    return plans


class ConfiguredChar(BaseChar):
    def __init__(self, *args, plan: CharacterPlan, **kwargs):
        super().__init__(*args, **kwargs)
        self.plan = plan
        self.defer_opening = plan.defer_opening

    @property
    def name(self):
        return self.char_name

    def get_switch_priority(self, current_char=None):
        if self.plan.wait_for_allies != "none":
            predicate = self._is_opener if self.plan.wait_for_allies == "openers" else None
            if not self.combat.allies_acted_since(self, self.last_perform_end, predicate=predicate):
                return SwitchPriority.LOW
        return self.plan.priority

    @staticmethod
    def _is_opener(ally):
        return not ally.defer_opening

    def do_perform(self):
        self._perform(self.plan.rotation)

    def _perform(self, rotation):
        for action in rotation:
            kind, value = action.kind, action.value
            if kind == "if_skill_ready":
                branch = action.then if self.skill_ready(value) else action.otherwise
                if not self._perform(branch):
                    return False
            elif kind == "skill":
                if self.cast_skill(value) and not self._perform(action.then):
                    return False
            elif kind == "skill_once":
                settle = 0.35 if action.settle is None else action.settle
                if self.cast_skill_once(value, settle=settle) and not self._perform(action.then):
                    return False
            elif kind == "attack":
                if not self.normal_attack(value):
                    return False
            elif kind == "hold_attack":
                if not self.hold_attack(value, settle=action.settle or 0.0):
                    return False
            elif kind == "fan_bond":
                FanBondAction(self, value).run()
            elif not self.wait_action(value):
                return False
        return True
