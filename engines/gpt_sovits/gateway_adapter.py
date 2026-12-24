#!/usr/bin/env python3
"""9880 통합 게이트웨이의 엔진 풀에 직접 붙는 GPT-SoVITS 어댑터.

- HTTP 로 api_v2.py 를 부르지 않는다. api_v2.py 기본 포트(9880)가 게이트웨이 포트와 겹치던
  문제(N3)를 없애기 위해, 합성은 게이트웨이가 준 callable(text, style, options) -> wav 로 한다.
  게이트웨이가 Engine.ensure(weights) · GPU 잠금 · pause 규칙을 그대로 적용한다.
- capabilities · options_schema 는 GPTSoVITSAdapter 와 같은 것을 쓴다(GSVEngineBase 공유).
  UI 가 보는 JSON Schema 는 하나다.
- 참조 음성은 data/eval 이고 기본 style 은 "ref" 다(N2 해소: scripts/engine.py 의 reference() 와 같은 자리).
- 게이트웨이가 paused(학습·평가 중)면 health 가 ok:false 이고, 합성은 게이트웨이가 503(paused)으로 바꾼다.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from engines.base import SynthesisRequest
from engines.gpt_sovits.adapter import (
    DEFAULT_TIMEOUT_SEC,
    GSVEngineBase,
    _check_wav_audio,
    list_styles,
    resolve_reference,
)

GATEWAY_DEFAULT_STYLE = "ref"
StatusProbe = Callable[[], dict[str, Any]]
SynthesizeFn = Callable[[str, str, dict[str, Any]], bytes]


class GatewayGSVEngine(GSVEngineBase):
    """게이트웨이 엔진 풀에서 합성하는 GPT-SoVITS 어댑터 (engine_id = gpt_sovits 그대로)."""

    engine_id = "gpt_sovits"

    def __init__(
        self,
        synthesize: SynthesizeFn,
        refs_dir: Path | str,
        *,
        default_style: str = GATEWAY_DEFAULT_STYLE,
        status: StatusProbe | None = None,
        timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    ) -> None:
        if not callable(synthesize):
            raise TypeError("synthesize 는 callable(text, style, options) -> bytes 여야 한다.")
        super().__init__(refs_dir, default_style=default_style)
        self._gateway_synthesize = synthesize
        self._gateway_status = status
        self.timeout_sec = float(timeout_sec)

    # --- 메타 ---------------------------------------------------------------------------

    def health(self) -> dict[str, Any]:
        styles = list_styles(self.refs_dir)
        info = self._status()
        gateway = str(info.get("status") or "ok")
        reachable = gateway in ("ok", "loading")
        if gateway == "paused":
            detail = "게이트웨이가 학습·평가 때문에 합성을 쉬고 있다."
        elif gateway == "loading":
            detail = "게이트웨이가 모델을 올리는 중이다."
        elif not styles:
            detail = f"참조 음성 쌍(*.wav + *.txt, 3–10초)이 없다: {self.refs_dir}"
        else:
            detail = f"gateway ok (revision {info.get('revision', 0)}, prod {info.get('prod') or '없음'})"
        return {
            "ok": gateway == "ok" and bool(styles),
            "engine_id": self.engine_id,
            "detail": detail,
            "reachable": reachable,
            "styles": styles,
        }

    def _status(self) -> dict[str, Any]:
        if self._gateway_status is None:
            return {"status": "ok"}
        try:
            info = self._gateway_status()
        except Exception as exc:  # noqa: BLE001 - 상태 확인은 서버를 죽이지 않는다
            return {"status": "unavailable", "detail": f"{type(exc).__name__}: {exc}"}
        return info if isinstance(info, dict) else {"status": "ok"}

    # --- 합성 ---------------------------------------------------------------------------

    def synthesize(self, request: SynthesisRequest) -> bytes:
        text, style, options = self._prepare(request)
        resolve_reference(self.refs_dir, style)  # 참조 음성 검증(없으면 EngineReferenceError → 409)
        wav = self._gateway_synthesize(text, style, options)
        _check_wav_audio(wav)
        return wav
