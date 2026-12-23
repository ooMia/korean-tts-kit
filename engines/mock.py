#!/usr/bin/env python3
"""테스트·로컬 데모용 MockEngine.

- GPU 도 모델도 없이 3계층 경계와 동적 옵션 UI 를 끝까지 시험한다.
- 유효한 16-bit PCM WAV(사인파 또는 무음)를 만든다. 실제 음성은 아니다.
- options_schema 에 boolean·enum·number·string 옵션을 모두 넣어 UI 가 네 가지 입력을
  모두 그리는지 확인할 수 있게 한다.
"""

from __future__ import annotations

import io
import math
import wave
from array import array
from typing import Any

from engines.base import EngineInputError, SynthesisRequest, TtsEngine

SAMPLE_RATE = 24000
MAX_TEXT_LENGTH = 500
STYLES = ("default", "bright", "calm")
_STYLE_PITCH = {"default": 1.0, "bright": 1.25, "calm": 0.85}


class MockEngine(TtsEngine):
    engine_id = "mock"

    def capabilities(self) -> dict[str, Any]:
        return {
            "display_name": "Mock (사인파·무음)",
            "description": "GPU 없이 경계와 동적 옵션 UI 를 시험하는 엔진. 실제 음성을 만들지 않는다.",
            "styles": list(STYLES),
            "default_style": "default",
            "formats": ["wav"],
            "inline_style_tags": False,
            "max_text_length": MAX_TEXT_LENGTH,
        }

    def options_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "tone": {
                    "type": "string",
                    "enum": ["sine", "silence"],
                    "default": "sine",
                    "description": "출력 파형. silence 는 모든 샘플이 0 인 WAV 를 만든다.",
                    "x-group": "파형",
                },
                "frequency": {
                    "type": "number",
                    "minimum": 100.0,
                    "maximum": 2000.0,
                    "default": 440.0,
                    "description": "사인파 주파수(Hz).",
                    "x-group": "파형",
                },
                "duration_sec": {
                    "type": "number",
                    "minimum": 0.2,
                    "maximum": 5.0,
                    "default": 1.0,
                    "description": "출력 길이(초).",
                    "x-group": "파형",
                },
                "repeat": {
                    "type": "boolean",
                    "default": False,
                    "description": "켜면 주파수를 두 배로 올린다.",
                    "x-advanced": True,
                },
                "gain": {
                    "type": "number",
                    "minimum": 0.0,
                    "maximum": 1.0,
                    "default": 0.5,
                    "description": "진폭 비율(0이면 무음).",
                    "x-advanced": True,
                },
                "label": {
                    "type": "string",
                    "default": "",
                    "description": "비어 있지 않으면 글자 합만큼 주파수를 조금 옮긴다.",
                    "x-advanced": True,
                },
            },
        }

    def health(self) -> dict[str, Any]:
        return {"ok": True, "engine_id": self.engine_id, "detail": "always-ready"}

    def synthesize(self, request: SynthesisRequest) -> bytes:
        text = request.text.strip() if isinstance(request.text, str) else ""
        if not text:
            raise EngineInputError("읽을 글이 없다.")
        if len(text) > MAX_TEXT_LENGTH:
            raise EngineInputError(f"글이 {len(text)}자다. mock 엔진은 {MAX_TEXT_LENGTH}자까지 받는다.")
        options = self.validate_options(request.options)
        style = (request.style or "").strip() or "default"
        if style not in STYLES:
            raise EngineInputError(f"모르는 스타일이다: '{style}'. 쓸 수 있는 스타일: {', '.join(STYLES)}")

        frequency = float(options["frequency"]) * _STYLE_PITCH[style]
        if options["repeat"]:
            frequency *= 2.0
        if options["label"]:
            frequency *= 1.0 + (sum(map(ord, options["label"])) % 7) / 100.0
        silence = options["tone"] == "silence" or float(options["gain"]) <= 0.0
        return _make_wav(frequency, float(options["duration_sec"]), float(options["gain"]), silence)


def _make_wav(frequency: float, seconds: float, gain: float, silent: bool) -> bytes:
    frames = max(1, int(round(SAMPLE_RATE * seconds)))
    if silent:
        samples = array("h", [0]) * frames
    else:
        amplitude = 32767.0 * min(1.0, max(0.0, gain))
        step = 2.0 * math.pi * frequency / SAMPLE_RATE
        samples = array("h", (int(round(amplitude * math.sin(step * i))) for i in range(frames)))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes(samples.tobytes())
    return buffer.getvalue()
