#!/usr/bin/env python3
"""합성음이 본인 녹음만큼 선명하고 억양이 살아 있는지 잰다. gate_check.py 가 자동 평가 때 부른다(Issue #8).

같은 평가 문장을 읽은 본인 녹음, 지금 모델, 새 모델을 문장마다 짝지어 비교한다. 표준 라이브러리만 쓴다.
  clarity_db        선명도. 2~5kHz 에너지 − 100~500Hz 에너지. 작을수록 먹먹하다
  high_ratio_db     3.4kHz 위의 비율. 작을수록 고역이 비었다
  active_rms_dbfs   말소리 음량
  pitch_range_st    억양 폭. 말할 때 음높이의 10~90% 구간(반음). 작을수록 평평하다

앞의 셋은 녹음 품질 검사(quality_gate_cli.py)와 같은 계산이다.
숫자는 보여 주기만 하고 합격 여부에 쓰지 않는다. 억양이 자연스러운지는 재지 못하므로 사람이 듣고 정한다.
"""

from __future__ import annotations

import math
from operator import mul
from pathlib import Path
from statistics import median

from quality_gate_cli import CLARITY_WARN_DB, analyze_samples, read_wav

METRICS = ("clarity_db", "high_ratio_db", "active_rms_dbfs", "pitch_range_st")

PITCH_RATE = 4000  # 음높이만 볼 때 줄여 쓰는 샘플레이트
PITCH_MIN_HZ, PITCH_MAX_HZ = 70, 400
PITCH_FRAME_SEC, PITCH_HOP_SEC = 0.05, 0.02
PITCH_QUIET_DB = 20.0  # 가장 큰 구간보다 이만큼 작으면 말소리로 치지 않는다
PITCH_CLEAR = 0.6      # 자기상관이 이보다 낮으면 울리는 소리로 치지 않는다
PITCH_MIN_FRAMES = 15
PITCH_OCTAVE_ST = 9.0  # 중앙값에서 이만큼 벗어나면 옥타브를 잘못 읽은 것으로 보고 뺀다


def _pitch(frame: list[float], rate: float) -> float | None:
    """울리는 소리의 음높이(Hz). 뚜렷하지 않으면 None."""
    shortest, longest = int(rate / PITCH_MAX_HZ), math.ceil(rate / PITCH_MIN_HZ)
    size = len(frame) - longest - 1
    head = frame[:size]
    energy = sum(map(mul, head, head))
    if energy <= 0:
        return None
    moving = sum(value * value for value in frame[shortest - 1:shortest - 1 + size])
    scores = []
    for lag in range(shortest - 1, longest + 2):
        scores.append(sum(map(mul, head, frame[lag:lag + size])) / math.sqrt(energy * moving) if moving > 0 else 0.0)
        if lag + size < len(frame):
            moving = max(0.0, moving + frame[lag + size] ** 2 - frame[lag] ** 2)
    best = max(scores[1:-1])
    if best < PITCH_CLEAR:
        return None
    # 두 배 주기도 비슷하게 높으므로, 거의 같은 봉우리 가운데 가장 짧은 주기를 고른다
    at = next(
        (i for i in range(1, len(scores) - 1) if scores[i] >= 0.9 * best and scores[i - 1] <= scores[i] >= scores[i + 1]), None,
    )
    if at is None:
        return None
    before, here, after = scores[at - 1:at + 2]
    bend = before - 2 * here + after
    return rate / (at + shortest - 1 + (0.5 * (before - after) / bend if bend else 0.0))


def pitch_range(samples: list[float], sample_rate: int) -> float | None:
    """음높이 분포의 10~90% 구간 폭(반음). 울리는 소리가 모자라면 None."""
    step = max(1, round(sample_rate / PITCH_RATE))
    rate = sample_rate / step
    low = [sum(samples[i:i + step]) / step for i in range(0, len(samples) - step + 1, step)]
    size, hop = round(PITCH_FRAME_SEC * rate), round(PITCH_HOP_SEC * rate)
    frames = [low[i:i + size] for i in range(0, len(low) - size + 1, hop)]
    powers = [sum(map(mul, frame, frame)) for frame in frames]
    if not powers or max(powers) <= 0:
        return None
    quiet = max(powers) * 10 ** (-PITCH_QUIET_DB / 10)
    found = [pitch for frame, power in zip(frames, powers) if power > quiet and (pitch := _pitch(frame, rate))]
    if len(found) < PITCH_MIN_FRAMES:
        return None
    middle = median(found)
    steps = sorted(value for pitch in found if abs(value := 12 * math.log2(pitch / middle)) <= PITCH_OCTAVE_ST)
    if len(steps) < PITCH_MIN_FRAMES:
        return None
    return round(steps[int(0.9 * (len(steps) - 1))] - steps[int(0.1 * (len(steps) - 1))], 2)


def measure(path: Path) -> dict:
    """WAV 하나의 네 값. 잴 수 없는 값은 None 이다."""
    try:
        samples, rate, _ = read_wav(path)
        report = analyze_samples(samples, rate)
    except (OSError, ValueError):
        return dict.fromkeys(METRICS)
    return {**{key: report[key] for key in METRICS[:3]}, "pitch_range_st": pitch_range(samples, rate)}


def compare(human: dict[str, dict], baseline: dict[str, dict], candidate: dict[str, dict]) -> list[dict]:
    """값마다 세 목소리의 중앙값과, 같은 문장끼리 뺀 차이(모델 − 본인)의 중앙값. 셋 다 잰 문장만 쓴다."""
    rows = []
    for metric in METRICS:
        voices = [
            {pid: row[metric] for pid, row in takes.items() if row.get(metric) is not None} for takes in (human, baseline, candidate)
        ]
        shared = sorted(set.intersection(*map(set, voices)))
        middle = [round(median(voice[pid] for pid in shared), 2) if shared else None for voice in voices]
        gaps = [round(median(voice[pid] - voices[0][pid] for pid in shared), 2) if shared else None for voice in voices[1:]]
        rows.append({
            "metric": metric, "sentences": len(shared), "human": middle[0], "baseline": middle[1], "candidate": middle[2],
            "baseline_gap": gaps[0], "candidate_gap": gaps[1],
        })
    return rows


def reading(rows: list[dict]) -> dict:
    """선명도 차이로 먼저 볼 곳을 알려 준다. cause 는 shared, candidate, null."""
    row = next(row for row in rows if row["metric"] == "clarity_db")
    before, after = row["baseline_gap"], row["candidate_gap"]
    if before is None or after is None:
        return {"cause": None, "text": "잴 수 있는 문장이 없어 선명도를 비교하지 못했습니다."}
    if after >= -CLARITY_WARN_DB:
        return {"cause": None, "text": f"새 모델의 선명도가 본인 녹음과 {CLARITY_WARN_DB:g}dB 안쪽으로 비슷합니다."}
    if before < -CLARITY_WARN_DB:
        return {"cause": "shared", "text": "두 모델이 모두 본인 녹음보다 먹먹합니다. 함께 쓰는 참조 음성부터 확인하세요."}
    return {"cause": "candidate", "text": "새 모델만 본인 녹음보다 먹먹합니다. 학습 녹음과 학습 횟수를 확인하세요."}
