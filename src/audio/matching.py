"""Streaming spectral template matching. Every packet and match stays in memory."""

from __future__ import annotations

import wave
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from typing import TYPE_CHECKING

import cv2
import numpy as np

if TYPE_CHECKING:
    from io import BytesIO

SAMPLE_RATE = 48_000
_WINDOW = 960  # 20 ms
_HOP = 480  # 10 ms
_BINS = slice(3, 121)  # 150 Hz to 6 kHz, including for 16 kHz templates.
_BIN_COUNT = _BINS.stop - _BINS.start
_HANN = np.hanning(_WINDOW).astype(np.float32)
_MIN_SECONDS = 0.06
_MAX_SECONDS = 1.5


def _spectra(frames: np.ndarray) -> np.ndarray:
    return np.abs(np.fft.rfft(frames * _HANN, axis=-1)[..., _BINS]).astype(np.float32)


@dataclass(frozen=True, slots=True)
class AudioTemplate:
    name: str
    spectrum: np.ndarray
    threshold: float
    cooldown: float

    @classmethod
    def from_fingerprint(cls, source: str | Path | BytesIO) -> AudioTemplate:
        """Load a magnitude spectrum saved for this version of the matcher."""
        data = np.load(source, allow_pickle=False)
        if isinstance(data, np.ndarray):
            raise ValueError("Expected an NPZ audio fingerprint")
        with data:
            if (
                int(data["version"].item()) != 1
                or int(data["match_sample_rate"].item()) != SAMPLE_RATE
                or int(data["window_samples"].item()) != _WINDOW
                or int(data["hop_samples"].item()) != _HOP
                or not np.array_equal(data["bins"], [_BINS.start, _BINS.stop])
            ):
                raise ValueError("Incompatible audio fingerprint format")
            name = str(data["name"].item())
            spectrum = np.asarray(data["spectrum"], dtype=np.float32)
            threshold = float(data["threshold"].item())
            cooldown = float(data["cooldown"].item())

        if not name or not 0 < threshold <= 1 or not isfinite(cooldown) or cooldown < 0:
            raise ValueError("Invalid audio fingerprint settings")
        if spectrum.ndim != 2 or spectrum.shape[1] != _BIN_COUNT:
            raise ValueError("Invalid audio fingerprint dimensions")
        duration = (_WINDOW + (len(spectrum) - 1) * _HOP) / SAMPLE_RATE
        if (
            not _MIN_SECONDS <= duration <= _MAX_SECONDS
            or not np.isfinite(spectrum).all()
            or np.any(spectrum < 0)
            or not np.isclose(np.linalg.norm(spectrum), 1.0)
        ):
            raise ValueError("Invalid audio fingerprint spectrum")
        spectrum.setflags(write=False)
        return cls(name, spectrum, threshold, cooldown)

    @classmethod
    def from_wav(
        cls,
        name: str,
        source: str | Path | BytesIO,
        *,
        threshold: float = 0.85,
        cooldown: float = 0.25,
    ) -> AudioTemplate:
        """Read a short PCM16 WAV from a path or an in-memory file."""
        with wave.open(str(source) if isinstance(source, Path) else source, "rb") as wav:
            rate = wav.getframerate()
            channels = wav.getnchannels()
            if wav.getsampwidth() != 2 or channels not in (1, 2) or not 16_000 <= rate <= 96_000:
                raise ValueError("Expected PCM16 WAV, mono or stereo, at 16 to 96 kHz")
            frames = wav.getnframes()
            if not _MIN_SECONDS <= frames / rate <= _MAX_SECONDS:
                raise ValueError("Audio templates must be 60 ms to 1.5 s")
            data = wav.readframes(frames)
        if len(data) != frames * channels * 2:
            raise ValueError("Incomplete WAV template")
        samples = np.frombuffer(data, dtype="<i2").reshape(-1, channels).mean(axis=1, dtype=np.float32) / 32768
        return cls.from_samples(name, samples, rate, threshold=threshold, cooldown=cooldown)

    @classmethod
    def from_samples(
        cls,
        name: str,
        samples: np.ndarray,
        rate: int,
        *,
        threshold: float = 0.85,
        cooldown: float = 0.25,
    ) -> AudioTemplate:
        """Build a template from mono float PCM in [-1, 1]."""
        if not name or not 0 < threshold <= 1 or not isfinite(cooldown) or cooldown < 0:
            raise ValueError("Expected a name, threshold in (0, 1] and finite nonnegative cooldown")
        samples = np.asarray(samples, dtype=np.float32)
        if not 16_000 <= rate <= 96_000 or samples.ndim != 1:
            raise ValueError("Expected mono audio at 16 to 96 kHz")
        if not _MIN_SECONDS <= samples.size / rate <= _MAX_SECONDS:
            raise ValueError("Audio templates must be 60 ms to 1.5 s")
        if not np.isfinite(samples).all() or np.max(np.abs(samples)) > 1:
            raise ValueError("Audio samples must be finite floats in [-1, 1]")
        if rate != SAMPLE_RATE:
            method = cv2.INTER_LINEAR if rate < SAMPLE_RATE else cv2.INTER_AREA
            size = round(samples.size * SAMPLE_RATE / rate)
            samples = cv2.resize(samples[None, :], (size, 1), interpolation=method)[0]
        frames = np.lib.stride_tricks.sliding_window_view(samples, _WINDOW)[::_HOP]
        spectrum = _spectra(frames)
        norm = float(np.linalg.norm(spectrum))
        if norm <= 1e-6:
            raise ValueError("Audio template has no signal in the matching band")
        spectrum /= norm
        spectrum.setflags(write=False)
        return cls(name, spectrum, threshold, cooldown)


@dataclass(frozen=True, slots=True)
class AudioPacket:
    pcm: bytes  # 48 kHz mono, little-endian PCM16.
    started_at: float  # perf_counter clock, shared by the two Windows sessions.
    discontinuity: bool = False


@dataclass(frozen=True, slots=True)
class AudioMatch:
    name: str
    score: float
    started_at: float
    ended_at: float


class StreamMatcher:
    """Compute one spectrum per hop and compare it against all registered templates."""

    def __init__(self, templates: tuple[AudioTemplate, ...]):
        if not templates or len({template.name for template in templates}) != len(templates):
            raise ValueError("Audio template names must be unique and at least one template is required")
        grouped: dict[int, list[AudioTemplate]] = {}
        for template in templates:
            grouped.setdefault(len(template.spectrum), []).append(template)
        self._groups = [
            (length, group, np.stack([template.spectrum.ravel() for template in group]))
            for length, group in grouped.items()
        ]
        self._capacity = max(grouped)
        self._history = np.empty((self._capacity * 2, _BIN_COUNT), dtype=np.float32)
        self._head = self._count = 0
        self._pending = np.empty(0, dtype=np.float32)
        self._next_at = self._packet_end = 0.0
        self._last_hit: dict[str, float] = {}

    def push(self, packet: AudioPacket) -> list[AudioMatch]:
        samples = np.frombuffer(packet.pcm, dtype="<i2").astype(np.float32) / 32768
        if not samples.size:
            return []
        if packet.discontinuity or not self._packet_end or abs(packet.started_at - self._packet_end) > 0.035:
            self._head = self._count = 0
            self._pending = self._pending[:0]
            self._next_at = packet.started_at
        self._packet_end = packet.started_at + samples.size / SAMPLE_RATE
        data = np.concatenate((self._pending, samples))
        if data.size < _WINDOW:
            self._pending = data
            return []

        rows = _spectra(np.lib.stride_tricks.sliding_window_view(data, _WINDOW)[::_HOP])
        hits = []
        for row in rows:
            head = self._head
            self._history[head] = self._history[head + self._capacity] = row
            self._head = (head + 1) % self._capacity
            self._count = min(self._count + 1, self._capacity)
            ended_at = self._next_at + _WINDOW / SAMPLE_RATE
            hits.extend(self._compare(ended_at))
            self._next_at += _HOP / SAMPLE_RATE
        self._pending = data[len(rows) * _HOP :].copy()
        return hits

    def _compare(self, ended_at: float) -> list[AudioMatch]:
        hits = []
        end = self._head + self._capacity
        for length, templates, spectra in self._groups:
            if self._count < length:
                continue
            window = self._history[end - length : end].ravel()
            norm = float(np.linalg.norm(window))
            if norm <= 1e-6:
                continue
            scores = np.einsum("ij,j->i", spectra, window) / norm
            started_at = ended_at - (_WINDOW + (length - 1) * _HOP) / SAMPLE_RATE
            for template, score in zip(templates, scores, strict=True):
                if (
                    score < template.threshold
                    or ended_at - self._last_hit.get(template.name, -np.inf) < template.cooldown
                ):
                    continue
                self._last_hit[template.name] = ended_at
                hits.append(AudioMatch(template.name, min(1.0, float(score)), started_at, ended_at))
        return hits
