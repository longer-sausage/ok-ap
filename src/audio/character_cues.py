"""Built-in combat cues. Load only the fingerprints a plan will actually poll."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from src.audio.matching import AudioTemplate

if TYPE_CHECKING:
    from src.audio.listener import AudioListener
    from src.audio.matching import AudioMatch

_AUDIO_DIR = Path(__file__).resolve().parents[2] / "assets" / "audio"


@dataclass(frozen=True, slots=True)
class AudioCue:
    """Alternative sounds for one action, timed from its first accepted input."""

    names: tuple[str, ...]
    delay: float = 0.0
    max_age: float = 0.25

    def poll(self, audio: AudioListener, *, since: float) -> AudioMatch | None:
        for name in self.names:
            hit = audio.poll(name, since=since + self.delay, max_age=self.max_age)
            if hit is not None:
                return hit
        return None


CHIYO_FINISHER = AudioCue(("chiyo_normal_finisher", "chiyo_normal_finisher_fire"))
CHIYO_CHARGE_2 = AudioCue(("chiyo_charge_2",))
LURUKA_FINISHER = AudioCue(("luruka_pre_finisher", "luruka_normal_finisher"), delay=1.25, max_age=0.20)
LURUKA_CHARGE_1 = AudioCue(("luruka_charge_1_fast", "luruka_charge_1"), delay=0.48, max_age=0.20)
LURUKA_CHARGE_2 = AudioCue(("luruka_charge_2",), delay=0.48, max_age=0.20)


@lru_cache(maxsize=32)
def _load(name: str) -> AudioTemplate:
    if not name.isidentifier():
        raise ValueError(f"Invalid built-in audio cue name: {name!r}")
    template = AudioTemplate.from_fingerprint(_AUDIO_DIR / f"{name}.json")
    if template.name != name:
        raise ValueError(f"Unexpected audio fingerprint name for {name}: {template.name}")
    return template


def cue_templates(*cues: AudioCue) -> tuple[AudioTemplate, ...]:
    """Return unique templates to register together with any plan-specific templates."""
    return tuple(_load(name) for name in dict.fromkeys(name for cue in cues for name in cue.names))
