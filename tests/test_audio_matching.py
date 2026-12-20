from __future__ import annotations

import io
import unittest
import wave
from threading import Event
from time import perf_counter

import numpy as np

from src.audio.listener import AudioListener
from src.audio.matching import SAMPLE_RATE, AudioPacket, AudioTemplate, StreamMatcher


def chirp(rate, frequency, sweep):
    t = np.arange(round(rate * 0.12)) / rate
    return (np.sin(2 * np.pi * (frequency * t + sweep * t * t)) * np.hanning(t.size) * 0.6).astype(np.float32)


def pcm(samples):
    return (samples * 32767).astype("<i2").tobytes()


def wav(samples, rate):
    output = io.BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setparams((1, 2, rate, 0, "NONE", ""))
        stream.writeframes(pcm(samples))
    output.seek(0)
    return output


class AudioMatchingTests(unittest.TestCase):
    def test_two_templates_share_stream_and_match_low_rate_reference_in_noise(self):
        low_rate = 16_000
        rising = AudioTemplate.from_wav("rise", wav(chirp(low_rate, 800, 5600), low_rate))
        falling = AudioTemplate.from_samples("fall", chirp(SAMPLE_RATE, 4100, -6800), SAMPLE_RATE)
        matcher = StreamMatcher((rising, falling))
        samples = np.concatenate(
            (
                np.zeros(2800),
                chirp(SAMPLE_RATE, 800, 5600) * 0.5,
                np.zeros(3400),
                chirp(SAMPLE_RATE, 4100, -6800),
                np.zeros(1300),
            )
        )
        samples += np.random.default_rng(20).normal(0, 0.022, samples.size)
        hits = []
        for offset in range(0, samples.size, 613):
            hits.extend(matcher.push(AudioPacket(pcm(samples[offset : offset + 613]), 30 + offset / SAMPLE_RATE)))
        self.assertEqual([hit.name for hit in hits], ["rise", "fall"])
        self.assertAlmostEqual(hits[0].started_at, 30 + 2800 / SAMPLE_RATE, delta=0.02)
        self.assertTrue(all(hit.score >= 0.85 for hit in hits))

    def test_discontinuity_does_not_join_two_halves(self):
        samples = chirp(SAMPLE_RATE, 800, 5600)
        matcher = StreamMatcher((AudioTemplate.from_samples("rise", samples, SAMPLE_RATE),))
        half = samples.size // 2
        self.assertEqual(matcher.push(AudioPacket(pcm(samples[:half]), 30)), [])
        self.assertEqual(matcher.push(AudioPacket(pcm(samples[half:]), 30 + half / SAMPLE_RATE, True)), [])

    def test_silence_and_unrelated_audio_do_not_trigger(self):
        samples = chirp(SAMPLE_RATE, 800, 5600)
        matcher = StreamMatcher((AudioTemplate.from_samples("rise", samples, SAMPLE_RATE),))
        self.assertEqual(matcher.push(AudioPacket(pcm(np.zeros(SAMPLE_RATE // 5)), 30)), [])
        other = chirp(SAMPLE_RATE, 3000, 2000)
        self.assertEqual(matcher.push(AudioPacket(pcm(other), 31)), [])

    def test_listener_consumes_fresh_events_and_rejects_samples_before_press(self):
        samples = chirp(SAMPLE_RATE, 800, 5600)
        template = AudioTemplate.from_samples("rise", samples, SAMPLE_RATE)
        available = Event()
        started_at = perf_counter() - samples.size / SAMPLE_RATE - 0.015

        def source(stopped, push):
            push(AudioPacket(pcm(samples), started_at))
            available.set()
            release.wait(1)

        release = Event()
        try:
            with AudioListener((template,), source) as listener:
                self.assertTrue(available.wait(1))
                self.assertTrue(listener.ready)
                self.assertGreater(listener.peak, 0)
                self.assertIsNotNone(listener.poll("rise", since=started_at - 0.01))
                self.assertIsNone(listener.poll("rise"))
            available.clear()
            with AudioListener((template,), source) as listener:
                self.assertTrue(available.wait(1))
                self.assertIsNone(listener.poll("rise", since=started_at + 0.01))
        finally:
            release.set()

    def test_rejects_silent_wav_and_duplicate_template_names(self):
        with self.assertRaises(ValueError):
            AudioTemplate.from_wav("silent", wav(np.zeros(3200), 16_000))
        template = AudioTemplate.from_samples("rise", chirp(SAMPLE_RATE, 800, 5600), SAMPLE_RATE)
        with self.assertRaises(ValueError):
            StreamMatcher((template, template))
