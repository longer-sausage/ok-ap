"""Export and load the JSON audio fingerprints used by the combat documentation."""

from __future__ import annotations

import argparse
import base64
import json
import re
import zlib
from functools import lru_cache
from math import ceil, floor, isfinite
from pathlib import Path
from typing import TYPE_CHECKING
from wave import Error as WaveError

import numpy as np

from src.audio.matching import _BINS, _HOP, _MAX_SECONDS, _MIN_SECONDS, _WINDOW, SAMPLE_RATE, AudioTemplate

if TYPE_CHECKING:
    from src.audio.listener import AudioListener
    from src.combat.combat import Combat


_AUDIO_DIR = Path(__file__).with_name("audio")
_NAME = re.compile(r"[a-z][a-z0-9_]{0,79}")
_MAX_JSON_BYTES = 128 * 1024
_FLOAT32_LE = np.dtype("<f4")
_BYTES_PER_VALUE = _FLOAT32_LE.itemsize
_MIN_ROWS = ceil((_MIN_SECONDS * SAMPLE_RATE - _WINDOW) / _HOP) + 1
_MAX_ROWS = floor((_MAX_SECONDS * SAMPLE_RATE - _WINDOW) / _HOP) + 1
_MATCHER_FIELDS = {
    "version": 1,
    "match_sample_rate": SAMPLE_RATE,
    "window_samples": _WINDOW,
    "hop_samples": _HOP,
    "bins": [_BINS.start, _BINS.stop],
}
_LAYOUT = {
    "dtype": "float32",
    "byte_order": "little",
    "order": "C",
    "shuffle": "byte_shuffle",
    "compression": "zlib",
    "encoding": "base64",
}


def export_fingerprint(wav: Path, output: Path, *, threshold: float, cooldown: float) -> None:
    """Export directly from a short PCM16 WAV."""
    if output.suffix != ".json" or _NAME.fullmatch(output.stem) is None:
        raise ValueError("Expected a JSON filename such as example_cue.json")
    template = AudioTemplate.from_wav(output.stem, wav, threshold=threshold, cooldown=cooldown)
    spectrum = np.asarray(template.spectrum, dtype=_FLOAT32_LE, order="C")
    # Group each byte position into its own plane before compression.
    planes = spectrum.view(np.uint8).reshape(-1, _BYTES_PER_VALUE).T
    packed = zlib.compress(planes.tobytes(order="C"), level=9)
    document = {
        **_MATCHER_FIELDS,
        "name": template.name,
        "threshold": template.threshold,
        "cooldown": template.cooldown,
        "spectrum": {
            **_LAYOUT,
            "shape": list(spectrum.shape),
            "data": base64.b64encode(packed).decode("ascii"),
        },
    }
    text = json.dumps(document, separators=(",", ":"), allow_nan=False) + "\n"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text, encoding="utf-8")


def _read_document(path: Path) -> dict:
    with path.open("rb") as stream:
        data = stream.read(_MAX_JSON_BYTES + 1)
    if len(data) > _MAX_JSON_BYTES:
        raise ValueError("Audio fingerprint JSON is too large")
    try:
        document = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise ValueError("Invalid audio fingerprint JSON") from exc
    if not isinstance(document, dict):
        raise ValueError("Expected an audio fingerprint object")
    return document


def _decode_spectrum(spec: dict) -> np.ndarray:
    if any(spec.get(key) != value for key, value in _LAYOUT.items()):
        raise ValueError("Unsupported audio fingerprint spectrum layout")
    shape = spec.get("shape")
    if not isinstance(shape, list) or len(shape) != 2 or any(type(dimension) is not int for dimension in shape):
        raise ValueError("Invalid audio fingerprint spectrum shape")
    rows, columns = shape
    if columns != _BINS.stop - _BINS.start or not _MIN_ROWS <= rows <= _MAX_ROWS:
        raise ValueError("Audio fingerprint spectrum shape is out of range")

    expected_size = rows * columns * _BYTES_PER_VALUE
    encoded = spec.get("data")
    if not isinstance(encoded, str):
        raise ValueError("Missing Base64 audio fingerprint spectrum")
    try:
        packed = base64.b64decode(encoded, validate=True)
        decompressor = zlib.decompressobj()
        shuffled = decompressor.decompress(packed, expected_size + 1)
    except (ValueError, zlib.error) as exc:
        raise ValueError("Invalid compressed audio fingerprint spectrum") from exc
    if (
        len(shuffled) != expected_size
        or not decompressor.eof
        or decompressor.unused_data
        or decompressor.unconsumed_tail
    ):
        raise ValueError("Unexpected decompressed audio fingerprint size or trailing data")

    planes = np.frombuffer(shuffled, dtype=np.uint8).reshape(_BYTES_PER_VALUE, -1)
    spectrum = np.frombuffer(planes.T.tobytes(order="C"), dtype=_FLOAT32_LE).reshape(rows, columns)
    spectrum = spectrum.astype(np.float32, copy=False)
    if not np.isfinite(spectrum).all() or np.any(spectrum < 0) or not np.isclose(np.linalg.norm(spectrum), 1.0):
        raise ValueError("Invalid audio fingerprint spectrum values")
    spectrum.setflags(write=False)
    return spectrum


def _finite_number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Expected a numeric audio fingerprint setting")
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError("Audio fingerprint setting is out of range") from exc
    if not isfinite(number):
        raise ValueError("Expected a finite audio fingerprint setting")
    return number


@lru_cache(maxsize=16)
def load_audio_template(name: str) -> AudioTemplate:
    """Restore a fingerprint from the audio directory beside this module."""
    if _NAME.fullmatch(name) is None:
        raise ValueError("Invalid audio fingerprint name")
    document = _read_document(_AUDIO_DIR / f"{name}.json")
    for key, expected in _MATCHER_FIELDS.items():
        value = document.get(key)
        if type(value) is not type(expected) or value != expected:
            raise ValueError(f"Incompatible audio fingerprint field: {key}")
    if any(type(value) is not int for value in document["bins"]):
        raise ValueError("Invalid audio fingerprint bin indices")
    if document.get("name") != name:
        raise ValueError("Audio fingerprint name does not match its file")
    threshold = _finite_number(document.get("threshold"))
    cooldown = _finite_number(document.get("cooldown"))
    if not 0 < threshold <= 1 or cooldown < 0:
        raise ValueError("Invalid audio fingerprint threshold or cooldown")
    spec = document.get("spectrum")
    if not isinstance(spec, dict):
        raise ValueError("Missing audio fingerprint spectrum")
    return AudioTemplate(name, _decode_spectrum(spec), threshold, cooldown)


def listen_for_cues(combat: Combat, *names: str) -> AudioListener | None:
    """Register the requested templates once at the start of a fight."""
    if not combat.audio_enabled:
        return None
    try:
        templates = tuple(load_audio_template(name) for name in names)
    except (OSError, ValueError) as exc:
        combat.task.log_info(f"无法加载音效模板，使用定时流程。{exc}")
        return None
    return combat.listen_audio(*templates)


def main() -> None:
    parser = argparse.ArgumentParser(description="Export an OK-AP combat cue from PCM16 WAV to JSON.")
    parser.add_argument("wav", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--threshold", type=float, default=0.85)
    parser.add_argument("--cooldown", type=float, default=0.25)
    args = parser.parse_args()
    try:
        export_fingerprint(args.wav, args.output, threshold=args.threshold, cooldown=args.cooldown)
    except (EOFError, OSError, ValueError, WaveError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
