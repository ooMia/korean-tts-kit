#!/usr/bin/env python3
"""서드파티 TTS 엔진 래퍼가 지켜야 하는 공통 계약 (3계층 경계의 안쪽).

- 표준 라이브러리만 쓴다.
- 밖의 코드(controller, studio/engine-console.html)는 이 인터페이스와 JSON Schema만 본다.
  api_v2.py 같은 서드파티 프로토콜은 engines/gpt_sovits/adapter.py 안에만 둔다.
- 합성 요청은 엔진 중립이다: text + style + options.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any, Literal


class EngineError(Exception):
    """엔진 경계를 넘는 실패. kind: input | unavailable | timeout | http | audio | unsupported | paused."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


class EngineInputError(EngineError):
    """호출자 입력 문제(HTTP 400 으로 매핑)."""

    def __init__(self, message: str, details: list[str] | None = None) -> None:
        super().__init__("input", message)
        self.details = list(details) if details else [message]


class EngineReferenceError(EngineInputError):
    """참조 음성이 없거나 쓸 수 없다. 9880 통합 서버에서는 409 로 답한다."""


class EngineUpstreamError(EngineError):
    """서드파티 엔진 장애(HTTP 502 로 매핑)."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(kind, message)


@dataclass(frozen=True)
class SynthesisRequest:
    """엔진 중립 합성 요청. style 은 감정·스타일을 추상화한 중립 필드다."""

    text: str
    style: str = ""
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class EngineLicense:
    """Operator-reviewed deployment, including weights. Never trust vendor self-reporting."""

    commercial_use: Literal["allow", "disallow", "unknown"] = "unknown"
    credit_required: bool = False
    license_url: str | None = None

    def __post_init__(self) -> None:
        if self.commercial_use not in ("allow", "disallow", "unknown"):
            raise ValueError("invalid commercial_use")
        if not isinstance(self.credit_required, bool):
            raise TypeError("credit_required must be boolean")
        if self.license_url is not None and not isinstance(self.license_url, str):
            raise TypeError("license_url must be a string or None")


class TtsEngine(ABC):
    """서드파티 TTS 엔진 래퍼 하나가 구현하는 계약."""

    engine_id: str = ""
    license: EngineLicense = EngineLicense()

    @abstractmethod
    def capabilities(self) -> dict[str, Any]:
        """이 엔진이 무엇을 할 수 있는지: styles, formats, inline_style_tags, max_text_length 등."""

    @abstractmethod
    def options_schema(self) -> dict[str, Any]:
        """엔진 고유 옵션의 JSON Schema. UI 는 이 스키마만 보고 옵션 폼을 만든다."""

    def validate_options(self, options: dict[str, Any] | None) -> dict[str, Any]:
        """기본값을 채우고 스키마에 맞는지 검증한 옵션을 돌려준다. 아니면 EngineInputError."""
        # schema_validator 는 engines 를 모르는 순수 모듈이라 방향이 순환하지 않는다.
        from controller.schema_validator import ValidationError, validate

        try:
            return validate(self.options_schema(), {} if options is None else options)
        except ValidationError as exc:
            raise EngineInputError(str(exc), exc.errors) from exc

    @abstractmethod
    def health(self) -> dict[str, Any]:
        """지금 합성할 수 있는지. 밖으로 예외를 던지지 않는다."""

    @abstractmethod
    def synthesize(self, request: SynthesisRequest) -> bytes:
        """WAV(16-bit PCM) 바이트를 돌려준다. 실패는 EngineError 로 알린다."""

    def describe(self) -> dict[str, Any]:
        """GET /api/engines 에 내보내는 메타 JSON."""
        return {
            "engine_id": self.engine_id,
            "license": asdict(self.license),
            "capabilities": self.capabilities(),
            "options_schema": self.options_schema(),
        }
