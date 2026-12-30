#!/usr/bin/env python3
"""voice_metrics.py 테스트. 실행: python scripts/test_voice_metrics.py"""

from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path

import gate_check  # noqa: F401  recorder/scripts 를 경로에 넣는다
import voice_metrics
from fakes import make_wav


def melody(rate: int, swing: float, seconds: float = 3.0, middle: float = 130.0, floor: float = 0.0) -> list[float]:
    """음높이가 middle 을 가운데로 ±swing 반음 오르내리는, 배음이 있는 소리."""
    phase, out = 0.0, []
    for i in range(int(rate * seconds)):
        phase += 2 * math.pi * middle * 2 ** (swing * math.sin(math.pi * i / rate) / 12) / rate
        out.append(floor + 0.2 * sum(math.sin(k * phase) / k for k in range(1, 6)))
    return out


def row(clarity: float | None) -> dict:
    return {"clarity_db": clarity, "high_ratio_db": -20.0, "active_rms_dbfs": -26.0, "pitch_range_st": 8.0}


class PitchTests(unittest.TestCase):
    def test_the_range_matches_a_known_melody_at_every_sample_rate(self) -> None:
        # 두 주기에 못 미치는 3초라 분포가 치우치므로 신호에서 직접 구한 10~90% 폭과 비교한다
        for rate in (16000, 32000, 44100, 48000):
            with self.subTest(rate=rate):
                steps = sorted(3 * math.sin(math.pi * i / 100) for i in range(300))
                expected = steps[269] - steps[30]
                self.assertAlmostEqual(voice_metrics.pitch_range(melody(rate, 3.0), rate), expected, delta=0.35)

    def test_low_and_high_voices_are_read_without_octave_errors(self) -> None:
        for middle in (90.0, 220.0, 300.0):
            with self.subTest(middle=middle):
                self.assertLess(voice_metrics.pitch_range(melody(16000, 0.0, middle=middle), 16000), 0.3)

    def test_sound_without_a_pitch_has_no_range(self) -> None:
        state, noise = 1, []
        for _ in range(32000):
            state = (state * 1103515245 + 12345) % 2 ** 31
            noise.append(state / 2 ** 30 - 1)
        self.assertIsNone(voice_metrics.pitch_range(noise, 16000))
        self.assertIsNone(voice_metrics.pitch_range([0.0] * 32000, 16000))
        self.assertIsNone(voice_metrics.pitch_range([], 16000))


class CompareTests(unittest.TestCase):
    def cause(self, baseline: float | None, candidate: float | None) -> str | None:
        rows = voice_metrics.compare({"a": row(-20.0)}, {"a": row(baseline)}, {"a": row(candidate)})
        return voice_metrics.reading(rows)["cause"]

    def test_the_hint_separates_the_reference_from_training(self) -> None:
        self.assertEqual(self.cause(-30.0, -31.0), "shared")
        self.assertEqual(self.cause(-20.5, -31.0), "candidate")
        self.assertIsNone(self.cause(-30.0, -21.0))
        self.assertIsNone(self.cause(None, -31.0))

    def test_only_sentences_measured_in_all_three_voices_are_compared(self) -> None:
        human = {"a": row(-20.0), "b": row(-10.0)}
        rows = voice_metrics.compare(human, {"a": row(-22.0), "b": row(None)}, {"a": row(-23.0), "b": row(-50.0)})
        clarity = rows[0]
        self.assertEqual((clarity["sentences"], clarity["human"], clarity["baseline_gap"], clarity["candidate_gap"]), (1, -20.0, -2.0, -3.0))

    def test_an_unreadable_file_is_unmeasured_not_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "a.wav"
            self.assertEqual(voice_metrics.measure(path), dict.fromkeys(voice_metrics.METRICS))
            path.write_bytes(b"not a wav")
            self.assertEqual(voice_metrics.measure(path), dict.fromkeys(voice_metrics.METRICS))
            path.write_bytes(make_wav("안녕하세요", seconds=2.0))
            self.assertIsNotNone(voice_metrics.measure(path)["active_rms_dbfs"])


if __name__ == "__main__":
    unittest.main()
