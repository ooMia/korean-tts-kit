#!/usr/bin/env python3
"""엔진 등록·조회·목록. GET /api/engines 응답의 원천이다."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Iterable

from engines.base import TtsEngine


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
) -> EngineRegistry:
    """기본 엔진 묶음: MockEngine + GPT-SoVITS.

    gateway_synthesize 가 있으면 9880 게이트웨이 엔진 풀에 직접 붙는 GatewayGSVEngine 을 쓴다
    (별도 HTTP·별도 포트 없음). 없으면 이미 켜진 api_v2.py 에 HTTP 로 붙는 GPTSoVITSAdapter 를 쓴다.
    """
    from engines.gpt_sovits.adapter import DEFAULT_REFS_DIR, GPTSoVITSAdapter
    from engines.mock import MockEngine

    engines: list[TtsEngine] = []
    if include_mock:
        engines.append(MockEngine())
    if gateway_synthesize is not None:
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
    options: dict[str, Any] = {"refs_dir": refs_dir}
    if api_base:
        options["api_base"] = api_base
    if timeout_sec is not None:
        options["timeout_sec"] = timeout_sec
    if default_style:
        options["default_style"] = default_style
    engines.append(GPTSoVITSAdapter(**options))
    return EngineRegistry(engines)
