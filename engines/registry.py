#!/usr/bin/env python3
"""엔진 등록·조회·목록. GET /api/engines 응답의 원천이다.

TTS_BACKEND 환경 변수로 어떤 엔진을 올릴지 고른다(기본값은 예전과 같은 all):
  mock        MockEngine 만 (engines/gpt_sovits/ 를 import 하지 않는다)
  http-vendor 범용 HTTP 벤더 어댑터만 (TTS_VENDOR_* 환경 변수, gpt_sovits import 없음)
  gpt-sovits  GPT-SoVITS 어댑터만
  all         MockEngine + GPT-SoVITS (환경 변수가 없을 때의 예전 동작 그대로)
  default     all 과 같다. 엔진 이름을 몰라도 쓸 수 있는 값이다

학습과 점검은 build_training_backend() 가 같은 TTS_BACKEND 로 고른다. 비었거나 default·all 이면 내부 기본 어댑터다.

mock/http-vendor 는 GPT-SoVITS 코드를 전혀 불러오지 않으므로 독립 실행에 쓸 수 있다.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable

from engines.base import TtsEngine

if TYPE_CHECKING:
    from engines.training_base import TrainingBackend

BACKENDS = ("mock", "http-vendor", "gpt-sovits", "all")
DEFAULT_BACKEND = "all"
PUBLIC_BACKENDS = ("default", "mock", "http-vendor")  # 안내에 적는 값. 나머지 이름도 받지만 사용자에게 권하지 않는다
_BACKEND_ALIASES = {
    "default": DEFAULT_BACKEND,
    "gptsovits": "gpt-sovits",
    "gpt": "gpt-sovits",
    "httpvendor": "http-vendor",
    "vendor": "http-vendor",
    "http": "http-vendor",
}


def normalize_backend(value: str | None = None) -> str:
    """TTS_BACKEND 값을 mock | http-vendor | gpt-sovits | all 로 정규화한다.

    value 가 None 이면 환경 변수 TTS_BACKEND 를 읽고, 비어 있으면 예전 기본값 all 을 돌려준다.
    모르는 값이면 ValueError.
    """
    raw = os.environ.get("TTS_BACKEND", "") if value is None else value
    normalized = (raw or "").strip().lower().replace("_", "-")
    if not normalized:
        return DEFAULT_BACKEND
    normalized = _BACKEND_ALIASES.get(normalized, normalized)
    if normalized not in BACKENDS:
        raise ValueError(f"TTS_BACKEND 값이 올바르지 않다: {raw!r}. 쓸 수 있는 값: {', '.join(PUBLIC_BACKENDS)}")
    return normalized


class EngineNotFound(KeyError):
    """등록되지 않은 engine_id."""


class EngineRegistry:
    """engine_id -> TtsEngine 매핑. 등록 순서를 유지한다."""

    def __init__(self, engines: Iterable[TtsEngine] = ()) -> None:
        self._engines: dict[str, TtsEngine] = {}
        for engine in engines:
            self.register(engine)

    def register(self, engine: TtsEngine) -> None:
        engine_id = getattr(engine, "engine_id", "")
        if not isinstance(engine_id, str) or not engine_id:
            raise ValueError("엔진에 비어 있지 않은 engine_id 가 있어야 한다.")
        if engine_id in self._engines:
            raise ValueError(f"이미 등록된 engine_id 다: {engine_id}")
        self._engines[engine_id] = engine

    def get(self, engine_id: str) -> TtsEngine:
        try:
            return self._engines[engine_id]
        except KeyError:
            raise EngineNotFound(engine_id) from None

    def find(self, engine_id: str) -> TtsEngine | None:
        return self._engines.get(engine_id)

    def ids(self) -> list[str]:
        return list(self._engines)

    def engines(self) -> list[TtsEngine]:
        return list(self._engines.values())

    def default_engine_id(self) -> str | None:
        return next(iter(self._engines), None)

    def catalog(self) -> list[dict[str, Any]]:
        """GET /api/engines 에 그대로 내보내는 JSON 직렬화 가능 메타 목록."""
        return [engine.describe() for engine in self._engines.values()]

    def health(self) -> dict[str, dict[str, Any]]:
        """어떤 엔진이 예외를 내도 /healthz 가 죽지 않게 감싼다."""
        result: dict[str, dict[str, Any]] = {}
        for engine_id, engine in self._engines.items():
            try:
                item = engine.health()
                if not isinstance(item, dict):
                    raise TypeError("health() 가 객체를 돌려주지 않았다")
            except Exception as exc:  # noqa: BLE001 - 상태 확인은 절대 서버를 죽이지 않는다
                item = {"ok": False, "engine_id": engine_id, "detail": f"{type(exc).__name__}: {exc}"}
            result[engine_id] = item
        return result


def build_registry(
    *,
    api_base: str | None = None,
    refs_dir: Path | str | None = None,
    timeout_sec: float | None = None,
    include_mock: bool = True,
    default_style: str | None = None,
    gateway_synthesize: Callable[[str, str, dict[str, Any]], bytes] | None = None,
    gateway_status: Callable[[], dict[str, Any]] | None = None,
    backend: str | None = None,
) -> EngineRegistry:
    """TTS_BACKEND(또는 backend 인자)에 따라 엔진 묶음을 만든다.

    - mock / http-vendor: 해당 엔진 하나만 올리고 engines/gpt_sovits/ 를 import 하지 않는다.
    - gpt-sovits: GPT-SoVITS 어댑터 하나만 올린다.
    - all(기본): MockEngine(+ include_mock) + GPT-SoVITS — 예전 동작 그대로.

    gateway_synthesize 가 있으면(9880 통합 서버) all/gpt-sovits 에서는 9880 게이트웨이 엔진 풀에
    직접 붙는 GatewayGSVEngine 을 쓴다(별도 HTTP·별도 포트 없음). 없으면 이미 켜진 api_v2.py 에
    HTTP 로 붙는 GPTSoVITSAdapter 를 쓴다. http-vendor 는 gateway 여부와 상관없이 HTTP 벤더 어댑터다.
    """
    mode = normalize_backend(backend)

    if mode == "mock":
        if not include_mock:
            raise ValueError("TTS_BACKEND=mock 과 include_mock=False 는 함께 쓸 수 없다.")
        from engines.mock import MockEngine

        return EngineRegistry([MockEngine()])

    if mode == "http-vendor":
        from engines.http_vendor import HttpVendorEngine

        return EngineRegistry([HttpVendorEngine.from_env()])

    # 아래부터는 GPT-SoVITS 코드를 부른다(gpt-sovits | all).
    from engines.mock import MockEngine

    engines: list[TtsEngine] = []
    if mode == "all" and include_mock:
        engines.append(MockEngine())
    if gateway_synthesize is not None:
        from engines.gpt_sovits.adapter import DEFAULT_REFS_DIR
        from engines.gpt_sovits.gateway_adapter import GATEWAY_DEFAULT_STYLE, GatewayGSVEngine

        gateway_options: dict[str, Any] = {
            "default_style": default_style or GATEWAY_DEFAULT_STYLE,
            "status": gateway_status,
        }
        if timeout_sec is not None:
            gateway_options["timeout_sec"] = timeout_sec
        engines.append(
            GatewayGSVEngine(gateway_synthesize, refs_dir or DEFAULT_REFS_DIR, **gateway_options)
        )
        return EngineRegistry(engines)

    from engines.gpt_sovits.adapter import DEFAULT_REFS_DIR, GPTSoVITSAdapter

    options: dict[str, Any] = {"refs_dir": refs_dir}
    if api_base:
        options["api_base"] = api_base
    if timeout_sec is not None:
        options["timeout_sec"] = timeout_sec
    if default_style:
        options["default_style"] = default_style
    engines.append(GPTSoVITSAdapter(**options))
    return EngineRegistry(engines)


def build_training_backend(backend: str | None = None) -> TrainingBackend:
    """TTS_BACKEND(또는 backend 인자)에 맞는 학습·점검 백엔드. 고른 어댑터만 import 한다.

    모르는 값이면 ValueError. 그 문구는 사용자에게 보이므로 내부 어댑터 이름을 적지 않는다.
    """
    mode = normalize_backend(backend)
    from engines.training_base import ExternalTrainingBackend, MockTrainingBackend

    if mode == "mock":
        return MockTrainingBackend()
    if mode == "http-vendor":
        return ExternalTrainingBackend()
    from engines.gpt_sovits.training import create

    return create()


def training_document(project: Any) -> dict[str, Any]:
    """모든 학습 백엔드의 옵션을 묶은 JSON Schema 하나."""
    from engines.training_options import training_document as combine

    backends = [build_training_backend(name) for name in ("default", "mock", "http-vendor")]
    return combine({backend.backend_id: backend.options_document(project) for backend in backends})
