#!/usr/bin/env python3
"""범용 HTTP 벤더 어댑터 — GPT-SoVITS 말고도 어떤 외부 TTS 백엔드든 같은 경계로 붙인다.

표준 중립 계약(벤더 서버가 지키는 것):
  GET  {base}/health        -> 200 JSON {"ok": bool, "detail": "..."} (없으면 헬스 실패로 보인다)
  GET  {base}/capabilities  -> 200 JSON {display_name, description, styles, default_style,
                                          formats, inline_style_tags, max_text_length, options_schema}
                               (없거나 404 면 안전한 기본값으로 동작한다)
  POST {base}/synthesize    <- {"text", "style", "options"}
                            -> 200 16-bit PCM WAV 바이트 (audio/wav)

설정(환경 변수, 운영자만 바꾼다 — 요청 본문·질의로 주소를 바꾸지 않는다):
  TTS_VENDOR_BASE_URL   (필수) http:// 또는 https:// 로 시작하는 벤더 주소
  TTS_VENDOR_API_KEY    (선택) 있으면 Authorization: Bearer 로 보낸다. 로그·에러·응답에 평문을 쓰지 않는다
  TTS_VENDOR_ID         (선택) engine_id. 기본 http-vendor
  TTS_VENDOR_TIMEOUT_SEC(선택) 합성 한 번을 기다리는 최대 초. 기본 30

SSRF 기본 가드(문서: docs/standalone-ui.md):
  - http/https 스킴만 허용하고, 주소에 사용자·비밀번호(userinfo)·질의·조각을 넣지 않는다.
  - 클라우드 메타데이터 호스트와 링크 로컬·멀티캐스트·미지정 IP(169.254.0.0/16, fe80::/10,
    ::ffff:169.254.169.254, 0.0.0.0, :: 등)를 거절한다.
  - HTTP 리다이렉트를 따라가지 않는다(리다이렉트로 내부 주소를 여는 경로를 막는다).
  - 시스템 프록시를 쓰지 않는다(ProxyHandler({})).
  - 주소는 환경 변수로만 읽고, 실행 중 요청 입력으로 바꿀 수 없다.

표준 라이브러리만 쓴다. engines/gpt_sovits/ 를 import 하지 않는다.
"""

from __future__ import annotations

import copy
import http.client
import io
import ipaddress
import json
import os
import re
import socket
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
from array import array
from collections.abc import Mapping
from typing import Any

from engines.base import EngineInputError, EngineUpstreamError, SynthesisRequest, TtsEngine
from engines.korean_reading import to_spoken

DEFAULT_ENGINE_ID = "http-vendor"
ENGINE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
DEFAULT_TIMEOUT_SEC = 30.0
DEFAULT_HEALTH_TIMEOUT_SEC = 2.0
META_TIMEOUT_SEC = 5.0
CAP_TTL_SEC = 60.0
CAP_FAIL_TTL_SEC = 5.0
DEFAULT_MAX_TEXT_LENGTH = 500
MAX_META_BYTES = 256 * 1024
MAX_AUDIO_BYTES = 64 * 1024 * 1024
MAX_ERROR_EXCERPT = 200
MAX_STYLE_LENGTH = 64
BLOCKED_HOSTS = frozenset({"metadata.google.internal", "metadata.goog", "metadata"})

DEFAULT_CAPABILITIES: dict[str, Any] = {
    "display_name": "HTTP Vendor",
    "description": "GET /health · GET /capabilities · POST /synthesize 중립 계약을 말하는 외부 TTS 벤더.",
    "styles": [],
    "default_style": None,
    "formats": ["wav"],
    "inline_style_tags": False,
    "max_text_length": DEFAULT_MAX_TEXT_LENGTH,
}

DEFAULT_OPTIONS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": True,
    "properties": {},
    "description": "벤더가 capabilities.options_schema 를 주지 않으면 options 를 검증 없이 그대로 전달한다.",
}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """리다이렉트를 따라가지 않는다(SSRF 가드). 3xx 는 HTTPError 로 올라와 실패로 처리된다."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201
        return None


# 목소리가 담긴 요청이 시스템 프록시로 나가지 않게 하고, 리다이렉트도 따라가지 않는다.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _positive_seconds(value: Any, name: str) -> float:
    try:
        seconds = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} 는 0 보다 큰 숫자여야 한다: {value!r}") from exc
    if not (seconds > 0 and seconds != float("inf")):
        raise ValueError(f"{name} 는 0 보다 큰 유한한 숫자여야 한다: {value!r}")
    return seconds


def validate_vendor_base_url(raw: Any) -> str:
    """벤더 주소를 검사하고 정규화한다(끝 슬래시 제거). 부적절하면 ValueError."""
    if not isinstance(raw, str):
        raise ValueError("TTS_VENDOR_BASE_URL 은 문자열이어야 한다.")
    value = raw.strip()
    if not value:
        raise ValueError("TTS_VENDOR_BASE_URL 이 비어 있다(예: http://127.0.0.1:8081).")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValueError("TTS_VENDOR_BASE_URL 에 공백·제어 문자를 쓸 수 없다.")
    parts = urllib.parse.urlsplit(value)
    if parts.scheme not in ("http", "https"):
        raise ValueError("TTS_VENDOR_BASE_URL 은 http:// 또는 https:// 로 시작해야 한다.")
    if not parts.hostname:
        raise ValueError("TTS_VENDOR_BASE_URL 에 호스트 이름이 없다.")
    if parts.username is not None or parts.password is not None:
        raise ValueError(
            "TTS_VENDOR_BASE_URL 주소에 사용자·비밀번호를 넣지 않는다. API 키는 TTS_VENDOR_API_KEY 로 넘긴다."
        )
    if parts.query or parts.fragment:
        raise ValueError("TTS_VENDOR_BASE_URL 에 ?질의나 #조각을 붙이지 않는다. 경로까지만 준다.")
    try:
        _ = parts.port  # 잘못된 포트면 ValueError
    except ValueError as exc:
        raise ValueError("TTS_VENDOR_BASE_URL 의 포트가 숫자가 아니다.") from exc
    host = parts.hostname.lower().rstrip(".")
    if host in BLOCKED_HOSTS:
        raise ValueError("클라우드 메타데이터 주소는 벤더로 쓸 수 없다(SSRF 가드).")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None:
        candidates = [address]
        mapped = getattr(address, "ipv4_mapped", None)
        if mapped is not None:
            candidates.append(mapped)
        for candidate in candidates:
            if candidate.is_link_local or candidate.is_multicast or candidate.is_unspecified:
                raise ValueError("링크 로컬·멀티캐스트·미지정 주소는 벤더로 쓸 수 없다(SSRF 가드).")
    path = parts.path.rstrip("/")
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def _normalize_options_schema(raw: Any) -> dict[str, Any] | None:
    """벤더가 준 options_schema 가 이 컨트롤러의 JSON Schema 부분집합으로 쓸 수 있는지 본다."""
    if not isinstance(raw, dict) or raw.get("type") != "object":
        return None
    properties = raw.get("properties", {})
    if not isinstance(properties, dict) or not all(isinstance(v, dict) for v in properties.values()):
        return None
    schema = copy.deepcopy(raw)
    schema.setdefault("properties", {})
    if "additionalProperties" not in schema:
        schema["additionalProperties"] = True
    return schema


def _check_wav_audio(wav: bytes) -> None:
    """16-bit PCM WAV 인지, 소리가 들어 있는지 확인한다. 아니면 EngineUpstreamError(kind=audio)."""
    if not wav:
        raise EngineUpstreamError("audio", "벤더가 빈 응답을 보냈다.")
    try:
        with wave.open(io.BytesIO(wav), "rb") as reader:
            if reader.getsampwidth() != 2:
                raise wave.Error("16-bit PCM 이 아니다")
            if reader.getframerate() <= 0:
                raise wave.Error("샘플레이트가 0 이하이다")
            frames = reader.readframes(reader.getnframes())
    except (wave.Error, EOFError, ValueError, struct.error) as exc:
        raise EngineUpstreamError("audio", f"벤더 응답을 16-bit PCM WAV 로 읽을 수 없다({len(wav)}바이트): {exc}") from exc
    if not frames:
        raise EngineUpstreamError("audio", "벤더가 돌려준 WAV 에 소리가 비어 있다.")
    if len(frames) % 2:
        raise EngineUpstreamError("audio", "벤더가 돌려준 WAV 의 샘플 바이트가 16-bit 로 맞지 않는다.")
    if not any(array("h", frames)):
        raise EngineUpstreamError("audio", "벤더가 무음만 돌려보냈다.")


class HttpVendorEngine(TtsEngine):
    """TTS_BACKEND=http-vendor 가 쓰는 범용 어댑터. 표준 중립 계약만 말한다."""

    def __init__(
        self,
        base_url: str,
        *,
        api_key: str = "",
        engine_id: str = DEFAULT_ENGINE_ID,
        timeout_sec: float = DEFAULT_TIMEOUT_SEC,
        health_timeout_sec: float = DEFAULT_HEALTH_TIMEOUT_SEC,
    ) -> None:
        self.base_url = validate_vendor_base_url(base_url)
        chosen_id = (engine_id or "").strip() if isinstance(engine_id, str) else ""
        if not ENGINE_ID_RE.match(chosen_id):
            raise ValueError(
                "TTS_VENDOR_ID 는 영문·숫자로 시작하고 영문·숫자·_·- 만 쓰는 1~32자여야 한다."
            )
        self.engine_id = chosen_id
        self._api_key = api_key.strip() if isinstance(api_key, str) else ""
        self.timeout_sec = _positive_seconds(timeout_sec, "timeout_sec")
        self.health_timeout_sec = _positive_seconds(health_timeout_sec, "health_timeout_sec")
        self._lock = threading.Lock()
        self._capabilities: dict[str, Any] | None = None
        self._options_schema: dict[str, Any] | None = None
        self._capabilities_expires = 0.0

    def __repr__(self) -> str:
        return f"HttpVendorEngine(engine_id={self.engine_id!r}, base_url={self.base_url!r})"

    # --- 설정 ---------------------------------------------------------------------------

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        **overrides: Any,
    ) -> "HttpVendorEngine":
        """환경 변수 TTS_VENDOR_* 에서 설정을 읽는다. 필수 값이 없거나 잘못되면 ValueError."""
        source: Mapping[str, str] = os.environ if env is None else env
        base_url = overrides.pop("base_url", None)
        if base_url is None:
            base_url = source.get("TTS_VENDOR_BASE_URL", "")
        base_url = (base_url or "").strip() if isinstance(base_url, str) else base_url
        if not base_url:
            raise ValueError(
                "TTS_BACKEND=http-vendor 에는 환경 변수 TTS_VENDOR_BASE_URL 이 필요하다"
                "(예: http://127.0.0.1:8081)."
            )
        api_key = overrides.pop("api_key", None)
        if api_key is None:
            api_key = source.get("TTS_VENDOR_API_KEY", "")
        engine_id = overrides.pop("engine_id", None)
        if engine_id is None:
            engine_id = (source.get("TTS_VENDOR_ID", "") or "").strip() or DEFAULT_ENGINE_ID
        timeout_sec = overrides.pop("timeout_sec", None)
        if timeout_sec is None:
            raw_timeout = (source.get("TTS_VENDOR_TIMEOUT_SEC", "") or "").strip()
            if raw_timeout:
                try:
                    timeout_sec = float(raw_timeout)
                except ValueError as exc:
                    raise ValueError("TTS_VENDOR_TIMEOUT_SEC 는 0 보다 큰 숫자여야 한다.") from exc
            else:
                timeout_sec = DEFAULT_TIMEOUT_SEC
        if overrides:
            raise TypeError(f"알 수 없는 설정: {', '.join(sorted(overrides))}")
        return cls(base_url, api_key=api_key or "", engine_id=engine_id, timeout_sec=timeout_sec)

    # --- 메타 ---------------------------------------------------------------------------

    def capabilities(self) -> dict[str, Any]:
        caps = self._load_capabilities()
        return {**caps, "styles": list(caps["styles"]), "formats": list(caps["formats"])}

    def options_schema(self) -> dict[str, Any]:
        self._load_capabilities()
        with self._lock:
            schema = self._options_schema or DEFAULT_OPTIONS_SCHEMA
        return copy.deepcopy(schema)

    def _load_capabilities(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            if self._capabilities is not None and now < self._capabilities_expires:
                return self._capabilities
        raw: Any = None
        fetched = False
        try:
            with self._request("GET", "/capabilities", timeout=min(self.timeout_sec, META_TIMEOUT_SEC)) as response:
                body = response.read(MAX_META_BYTES)
            try:
                raw = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                raw = None
            fetched = isinstance(raw, dict)
        except (urllib.error.HTTPError, TimeoutError, socket.timeout, urllib.error.URLError,
                OSError, http.client.HTTPException, ValueError):
            fetched = False
        caps, schema = self._normalize_capabilities(raw if isinstance(raw, dict) else None)
        caps = self._redact_value(caps)
        if schema is not None:
            schema = self._redact_value(schema)
        with self._lock:
            self._capabilities = caps
            self._options_schema = schema
            self._capabilities_expires = time.monotonic() + (CAP_TTL_SEC if fetched else CAP_FAIL_TTL_SEC)
            return self._capabilities

    @staticmethod
    def _normalize_capabilities(raw: dict[str, Any] | None) -> tuple[dict[str, Any], dict[str, Any] | None]:
        caps: dict[str, Any] = copy.deepcopy(DEFAULT_CAPABILITIES)
        schema: dict[str, Any] | None = None
        if not isinstance(raw, dict):
            return caps, schema
        for key in ("display_name", "description"):
            value = raw.get(key)
            if isinstance(value, str) and value.strip():
                caps[key] = value.strip()[:200]
        styles: list[str] = []
        given_styles = raw.get("styles")
        if isinstance(given_styles, list):
            for item in given_styles:
                if isinstance(item, str) and item.strip() and item.strip() not in styles:
                    styles.append(item.strip()[:MAX_STYLE_LENGTH])
                    if len(styles) >= 64:
                        break
        caps["styles"] = styles
        default_style = raw.get("default_style")
        if isinstance(default_style, str) and default_style.strip() in styles:
            caps["default_style"] = default_style.strip()
        elif styles:
            caps["default_style"] = styles[0]
        else:
            caps["default_style"] = None
        if isinstance(raw.get("inline_style_tags"), bool):
            caps["inline_style_tags"] = raw["inline_style_tags"]
        max_length = raw.get("max_text_length")
        if isinstance(max_length, int) and not isinstance(max_length, bool) and max_length > 0:
            caps["max_text_length"] = min(max_length, 10000)
        # 이 어댑터는 언제나 16-bit PCM WAV 를 돌려준다.
        caps["formats"] = ["wav"]
        schema = _normalize_options_schema(raw.get("options_schema"))
        return caps, schema

    def health(self) -> dict[str, Any]:
        """지금 합성할 수 있는지. 절대 예외를 던지지 않고 비밀값을 남기지 않는다."""
        try:
            with self._request("GET", "/health", timeout=self.health_timeout_sec) as response:
                status = int(getattr(response, "status", 200) or 200)
                body = response.read(8192)
        except urllib.error.HTTPError as exc:
            detail = self._redact(f"벤더 /health 가 HTTP {exc.code} 로 답했다")
            return {"ok": False, "engine_id": self.engine_id, "detail": detail, "reachable": True}
        except (TimeoutError, socket.timeout, urllib.error.URLError, OSError,
                http.client.HTTPException, ValueError) as exc:
            reason = getattr(exc, "reason", exc)
            detail = self._redact(f"unreachable: {type(exc).__name__}: {reason}")
            return {"ok": False, "engine_id": self.engine_id, "detail": detail, "reachable": False}
        ok = 200 <= status < 300
        detail = f"reachable (HTTP {status})"
        if body:
            try:
                data = json.loads(body.decode("utf-8", errors="replace"))
            except ValueError:
                data = None
            if isinstance(data, dict):
                if isinstance(data.get("ok"), bool):
                    ok = ok and data["ok"]
                for key in ("detail", "message"):
                    value = data.get(key)
                    if isinstance(value, str) and value.strip():
                        detail = value.strip()[:MAX_ERROR_EXCERPT]
                        break
        return {"ok": ok, "engine_id": self.engine_id, "detail": self._redact(detail), "reachable": True}

    # --- 합성 ---------------------------------------------------------------------------

    def synthesize(self, request: SynthesisRequest) -> bytes:
        text = request.text.strip() if isinstance(request.text, str) else ""
        if not text:
            raise EngineInputError("읽을 글이 없다.")
        caps = self.capabilities()
        limit = int(caps["max_text_length"])
        if len(text) > limit:
            raise EngineInputError(
                f"글이 {len(text)}자다. 이 벤더는 {limit}자까지 받는다. 긴 글은 나눠 보낸다."
            )
        spoken = to_spoken(text)
        if len(spoken) > limit:
            raise EngineInputError(
                f"숫자와 영어를 한글로 풀면 {len(spoken)}자다. 이 벤더는 {limit}자까지 받는다. 긴 글은 나눠 보낸다."
            )
        style = (request.style or "").strip() if isinstance(request.style, str) else ""
        if len(style) > MAX_STYLE_LENGTH:
            raise EngineInputError(f"스타일 이름이 너무 길다({len(style)}자). {MAX_STYLE_LENGTH}자 까지다.")
        styles = caps["styles"]
        if styles:
            if not style:
                style = caps["default_style"] or styles[0]
            if style not in styles:
                raise EngineInputError(
                    f"모르는 스타일이다: '{style}'. 쓸 수 있는 스타일: {', '.join(styles)}"
                )
        elif not style:
            style = caps["default_style"] or ""
        options = self.validate_options(request.options)
        payload = {"text": spoken, "style": style, "options": options}
        wav = self._post_synthesize(payload)
        _check_wav_audio(wav)
        return wav

    # --- HTTP ---------------------------------------------------------------------------

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if extra:
            headers.update(extra)
        if self._api_key:
            headers["Authorization"] = "Bearer " + self._api_key
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        timeout: float,
    ) -> Any:
        data = (
            json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        )
        extra = {"Content-Type": "application/json", "Accept": "audio/wav, application/json"} if data is not None else None
        request = urllib.request.Request(
            self.base_url + path, data=data, headers=self._headers(extra), method=method
        )
        return _OPENER.open(request, timeout=timeout)

    def _redact(self, text: str) -> str:
        if not self._api_key or not isinstance(text, str):
            return text
        return text.replace(self._api_key, "***")

    def _redact_value(self, value: Any) -> Any:
        if not self._api_key:
            return value
        if isinstance(value, str):
            return self._redact(value)
        if isinstance(value, list):
            return [self._redact_value(item) for item in value]
        if isinstance(value, dict):
            return {
                (self._redact(key) if isinstance(key, str) else key): self._redact_value(item)
                for key, item in value.items()
            }
        return value

    def _excerpt(self, exc: urllib.error.HTTPError) -> str:
        try:
            raw = exc.read(1024)
        except (OSError, http.client.HTTPException, ValueError):
            raw = b""
        text = raw.decode("utf-8", errors="replace").strip()
        text = " ".join(text.split())
        return self._redact(text)[:MAX_ERROR_EXCERPT]

    def _post_synthesize(self, payload: dict[str, Any]) -> bytes:
        try:
            with self._request("POST", "/synthesize", payload=payload, timeout=self.timeout_sec) as response:
                wav = response.read(MAX_AUDIO_BYTES + 1)
        except urllib.error.HTTPError as exc:
            excerpt = self._excerpt(exc)
            if exc.code in (400, 413, 422):
                message = f"벤더가 요청을 거절했다(HTTP {exc.code})"
                raise EngineInputError(f"{message}: {excerpt}" if excerpt else message) from exc
            if exc.code in (401, 403):
                raise EngineUpstreamError(
                    "http", f"벤더가 인증을 거절했다(HTTP {exc.code}). TTS_VENDOR_API_KEY 설정을 확인한다."
                ) from exc
            message = f"벤더가 실패로 답했다(HTTP {exc.code})"
            raise EngineUpstreamError("http", f"{message}: {excerpt}" if excerpt else message) from exc
        except (TimeoutError, socket.timeout) as exc:
            raise EngineUpstreamError(
                "timeout", f"벤더가 {self.timeout_sec:g}초 안에 답하지 않았다"
            ) from exc
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, (TimeoutError, socket.timeout)):
                raise EngineUpstreamError(
                    "timeout", f"벤더가 {self.timeout_sec:g}초 안에 답하지 않았다"
                ) from exc
            raise EngineUpstreamError(
                "unavailable", self._redact(f"벤더에 연결하지 못했다: {reason}")
            ) from exc
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise EngineUpstreamError(
                "unavailable", self._redact(f"벤더에 연결하지 못했다: {type(exc).__name__}: {exc}")
            ) from exc
        if len(wav) > MAX_AUDIO_BYTES:
            raise EngineUpstreamError(
                "audio", f"벤더 응답이 {MAX_AUDIO_BYTES // (1024 * 1024)}MB 를 넘는다."
            )
        return wav
