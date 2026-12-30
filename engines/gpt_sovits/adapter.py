#!/usr/bin/env python3
"""GPT-SoVITS api_v2.py HTTP 래퍼 — 서드파티 지식 격리 경계.

- 이 파일 밖의 코드(controller, studio)는 api_v2.py 의 필드 이름을 모른다.
  api_v2.py 요청 본문(payload)을 만드는 곳은 이 파일의 `build_payload` 함수 하나뿐이다.
- style 은 중립 필드다. 이 어댑터가 style -> <refs_dir>/<style>.wav (+ <style>.txt) 로 매핑한다.
- api_v2.py 는 [반갑게] 같은 인라인 감정 태그를 지원하지 않는다(그대로 읽는다).
  감정·말투는 3–10초 참조 음성(ref_audio_path)과 그 대본(prompt_text)에서 전사되므로,
  입력 글의 대괄호 글자 태그를 거절하고 style 필드로 참조 음성을 고르게 한다.
- 참조 음성 폴더 형식: <refs_dir>/<style>.wav (3–10초 16-bit PCM WAV) + <style>.txt (UTF-8 대본)
  기본 폴더는 data/eval 이고, 그 안의 ref.wav·ref.txt 가 기본 style "ref" 다(N2 해소).

기존 scripts/engine.py 와의 관계:
  scripts/engine.py 는 api_v2.py 프로세스를 켜고 가중치를 바꾸고 GPU 를 잠그는 관리자다.
  이 어댑터는 이미 켜진 api_v2.py 에 HTTP 로만 붙는다.
  9880 통합 게이트웨이 안에서는 HTTP 대신 `GatewayGSVEngine(gateway_adapter.py)` 이 같은 계약
  (capabilities · options_schema · build_payload)을 그대로 쓴다.
"""

from __future__ import annotations

import http.client
import io
import json
import re
import socket
import urllib.error
import urllib.request
import wave
from array import array
from pathlib import Path
from typing import Any

from engines.base import EngineInputError, EngineLicense, EngineReferenceError, EngineUpstreamError, SynthesisRequest, TtsEngine
from engines.korean_reading import to_spoken

DEFAULT_API_BASE = "http://127.0.0.1:9880"
DEFAULT_REF_STYLE = "default"
# 쉬었다가 받는 첫 요청은 준비에만 20초 넘게 걸린 적이 있다(RTX 4060 Laptop, 2026-12-24).
DEFAULT_TIMEOUT_SEC = 60.0
STYLE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
# 참조 버전 파일명: <style>_<내용 sha256 12자리>.wav — style 목록에는 나오지 않는다.
HASHED_REF_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}_[0-9a-f]{12}$")
POINTER_SUFFIX = ".current.json"
# 대괄호로 감싼 '글자' 태그만 인라인 감정 태그로 본다. 숫자 인용 [1] 은 통과시킨다.
INLINE_TAG = re.compile(r"\[[^\W\d_][^\[\]]{0,31}\]")
MIN_REF_SEC = 3.0
MAX_REF_SEC = 10.0
MAX_TEXT_LENGTH = 300

# 목소리가 담긴 요청이 시스템 프록시로 나가지 않게 한다.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
REPO_ROOT = Path(__file__).resolve().parents[2]
# 참조 음성은 한 곳(data/eval/ref.wav + ref.txt)에서만 온다(scripts/engine.py 의 reference() 와 같은 자리).
DEFAULT_REFS_DIR = REPO_ROOT / "data" / "eval"


def _wav_info(path: Path) -> tuple[float, int, int] | None:
    """(길이 초, 채널 수, 샘플 폭 바이트). WAV 로 읽을 수 없으면 None."""
    try:
        with wave.open(str(path), "rb") as reader:
            rate = reader.getframerate()
            if rate <= 0:
                return None
            return reader.getnframes() / rate, reader.getnchannels(), reader.getsampwidth()
    except (wave.Error, OSError, EOFError, ValueError):
        return None


def pointer_file(refs_dir: Path, style: str) -> Path:
    """style 의 현재 참조를 가리키는 포인터 파일(<style>.current.json)."""
    return Path(refs_dir) / f"{style}{POINTER_SUFFIX}"


def read_pointer(refs_dir: Path, style: str) -> Path | None:
    """포인터가 가리키는 실제 참조 WAV 경로. 없거나 깨졌으면 None.

    GPT-SoVITS 는 참조 음성을 경로 문자열로 기억(캐시)하므로, 같은 ref.wav 를 덮어쓰면
    재시작 없이 새 참조가 반영되지 않는다. 그래서 새 참조는 내용 해시 파일명
    (ref_<sha12>.wav)으로 저장하고, 포인터가 지금 참조를 원자적으로 가리킨다.
    """
    if not style or not STYLE_NAME.match(style):
        return None
    try:
        data = json.loads(pointer_file(refs_dir, style).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    name = data.get("file") if isinstance(data, dict) else None
    if not isinstance(name, str) or not name or Path(name).name != name:
        return None
    if Path(name).suffix.lower() != ".wav" or not HASHED_REF_NAME.match(Path(name).stem):
        return None
    path = Path(refs_dir) / name
    return path if path.is_file() else None


def resolve_reference_path(wav_path: Path) -> Path:
    """설정의 참조 WAV 경로(ref.wav) 자리에 해시 참조 포인터가 있으면 그 경로로 바꿔 준다."""
    path = Path(wav_path)
    if path.suffix.lower() != ".wav":
        return path
    pointer = read_pointer(path.parent, path.stem)
    return pointer if pointer is not None else path


def resolve_reference(refs_dir: Path, style: str) -> tuple[Path, str]:
    """style 을 <refs_dir>/{style}.wav (또는 포인터가 가리키는 해시 파일) 와 대본으로 풀고 검증한다."""
    if not style:
        raise EngineReferenceError("스타일 이름이 비어 있다.")
    if not STYLE_NAME.match(style):
        raise EngineReferenceError(
            f"스타일 이름이 규칙에 맞지 않는다: '{style}'. 영문·숫자로 시작하고 영문·숫자·_·- 만 쓴다."
        )
    wav_path = read_pointer(refs_dir, style) or (refs_dir / f"{style}.wav")
    if not wav_path.is_file():
        available = ", ".join(list_styles(refs_dir)) or "(없음)"
        raise EngineReferenceError(f"참조 음성이 없다: {wav_path}. 쓸 수 있는 스타일: {available}")
    info = _wav_info(wav_path)
    if info is None:
        raise EngineReferenceError(f"참조 음성을 WAV 로 읽을 수 없다: {wav_path}")
    seconds, _channels, width = info
    if not MIN_REF_SEC <= seconds <= MAX_REF_SEC:
        raise EngineReferenceError(
            f"참조 음성은 3–10초 16-bit PCM WAV 여야 한다. 지금 {seconds:.1f}초: {wav_path.name}"
        )
    if width != 2:
        raise EngineReferenceError(f"참조 음성은 16-bit PCM WAV 여야 한다(지금 {width * 8}-bit): {wav_path.name}")
    txt_path = wav_path.with_suffix(".txt")
    if not txt_path.is_file():
        raise EngineReferenceError(f"참조 음성의 대본이 없다: {txt_path}")
    prompt_text = txt_path.read_text(encoding="utf-8-sig").strip()
    if not prompt_text:
        raise EngineReferenceError(f"참조 음성의 대본이 비어 있다: {txt_path}")
    return wav_path, prompt_text


def list_styles(refs_dir: Path) -> list[str]:
    """쓸 수 있는 style 목록. <style>.wav 와 <style>.txt 가 모두 있고 WAV 가 3–10초일 때만."""
    if not refs_dir.is_dir():
        return []
    styles: list[str] = []
    for wav_path in sorted(refs_dir.glob("*.wav")):
        if not STYLE_NAME.match(wav_path.stem) or HASHED_REF_NAME.match(wav_path.stem):
            continue
        try:
            resolve_reference(refs_dir, wav_path.stem)
        except EngineInputError:
            continue
        styles.append(wav_path.stem)
    return styles


def build_payload(
    text: str,
    ref: tuple[Path | str, str],
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """api_v2.py /tts 요청 본문. api_v2.py 필드 이름을 아는 유일한 곳이다.

    ref 는 (참조 WAV 경로, 그 대본). options 는 검증된 GPT-SoVITS 옵션 또는 합성 설정
    (scripts/engine.py 의 synthesis 구역)이다. 빠진 값은 스키마 기본값으로 채운다.
    text 는 여기서 읽는 대로 한글로 바꾼다. 참조 대본은 이미 녹음한 말이라 추측해서 바꾸지 않는다.
    """
    audio, prompt_text = ref
    settings = dict(options or {})
    return {
        "text": to_spoken(text),
        "text_lang": "ko",
        "ref_audio_path": str(Path(audio).resolve()),
        "prompt_text": prompt_text,
        "prompt_lang": "ko",
        "media_type": "wav",
        "streaming_mode": bool(settings.get("streaming_mode", False)),
        "temperature": settings.get("temperature", 1.0),
        "top_k": settings.get("top_k", 15),
        "top_p": settings.get("top_p", 1.0),
        "text_split_method": settings.get("text_split_method", "cut5"),
        "parallel_infer": bool(settings.get("parallel_infer", True)),
        "repetition_penalty": settings.get("repetition_penalty", 1.35),
        "speed_factor": settings.get("speed_factor", 1.0),
        "seed": settings.get("seed", 42),
    }


class GSVEngineBase(TtsEngine):
    """GPT-SoVITS 계열 어댑터가 공유하는 메타 계약(capabilities · options_schema · 입력 검사)."""

    engine_id = "gpt_sovits"
    # The pinned code requires redistribution notices. Loaded weights may vary.
    license = EngineLicense(
        commercial_use="unknown",
        credit_required=True,
        license_url="https://github.com/RVC-Boss/GPT-SoVITS/blob/e91506f1fba265e1841617c3042a1573206a7351/LICENSE",
    )

    def __init__(self, refs_dir: Path | str | None = None, *, default_style: str = DEFAULT_REF_STYLE) -> None:
        self.refs_dir = Path(refs_dir) if refs_dir is not None else DEFAULT_REFS_DIR
        self.default_style = default_style

    # --- 메타 ---------------------------------------------------------------------------

    def capabilities(self) -> dict[str, Any]:
        styles = list_styles(self.refs_dir)
        chosen_default = self.default_style if self.default_style in styles else (styles[0] if styles else None)
        return {
            "display_name": "GPT-SoVITS (api_v2.py)",
            "description": "3–10초 참조 음성으로 음색과 말투를 정한다. style 은 data/eval/<style>.wav 선택이다.",
            "styles": styles,
            "default_style": chosen_default,
            "formats": ["wav"],
            "inline_style_tags": False,
            "max_text_length": MAX_TEXT_LENGTH,
        }

    def options_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "temperature": {
                    "type": "number",
                    "minimum": 0.05,
                    "maximum": 2.0,
                    "default": 1.0,
                    "description": "샘플링 온도. 낮으면 안정적, 높으면 변화가 크다.",
                    "x-group": "샘플링",
                },
                "top_k": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "default": 15,
                    "description": "확률 상위 k 개 토큰만 고른다.",
                    "x-group": "샘플링",
                },
                "top_p": {
                    "type": "number",
                    "minimum": 0.0,
                    "maximum": 1.0,
                    "default": 1.0,
                    "description": "누적 확률 p 까지의 토큰만 고른다.",
                    "x-group": "샘플링",
                },
                "repetition_penalty": {
                    "type": "number",
                    "minimum": 0.0,
                    "maximum": 3.0,
                    "default": 1.35,
                    "description": "같은 토큰 반복을 억제하는 정도.",
                    "x-group": "샘플링",
                },
                "speed_factor": {
                    "type": "number",
                    "minimum": 0.25,
                    "maximum": 4.0,
                    "default": 1.0,
                    "description": "말 속도 배율.",
                    "x-group": "발화",
                },
                "text_split_method": {
                    "type": "string",
                    "enum": ["cut0", "cut1", "cut2", "cut3", "cut4", "cut5"],
                    "default": "cut5",
                    "description": "긴 글을 자르는 방법. cut5 는 문장 단위.",
                    "x-group": "분할·병렬",
                },
                "parallel_infer": {
                    "type": "boolean",
                    "default": True,
                    "description": "조각을 병렬로 추론한다.",
                    "x-group": "분할·병렬",
                },
                "streaming_mode": {
                    "type": "boolean",
                    "default": False,
                    "description": "스트리밍 응답. 이 컨트롤러는 WAV 한 번에 받으므로 기본 끔.",
                    "x-advanced": True,
                },
                "seed": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 2147483647,
                    "default": 42,
                    "description": "같은 결과를 다시 만들기 위한 시드.",
                    "x-advanced": True,
                },
            },
        }

    # --- 입력 검사 ----------------------------------------------------------------------

    def _prepare(self, request: SynthesisRequest) -> tuple[str, str, dict[str, Any]]:
        """(검사한 글, 고른 style, 검증·기본값 병합을 마친 options)."""
        text = request.text.strip() if isinstance(request.text, str) else ""
        if not text:
            raise EngineInputError("읽을 글이 없다.")
        if len(text) > MAX_TEXT_LENGTH:
            raise EngineInputError(
                f"글이 {len(text)}자다. GPT-SoVITS 어댑터는 {MAX_TEXT_LENGTH}자까지 받는다. 긴 글은 나눠 보낸다."
            )
        tag = INLINE_TAG.search(text)
        if tag:
            raise EngineInputError(
                f"인라인 감정·스타일 태그는 지원하지 않는다: {tag.group(0)!r}. "
                "GPT-SoVITS api_v2.py 는 대괄호 태그를 글자 그대로 읽는다. style 필드로 참조 음성을 고른다."
            )
        options = self.validate_options(request.options)
        style = (request.style or "").strip()
        if not style:
            style = self.capabilities()["default_style"] or ""
        if not style:
            raise EngineReferenceError(
                f"참조 음성이 없어 스타일을 고를 수 없다. {self.refs_dir} 에 <style>.wav 와 <style>.txt 를 둔다."
            )
        return text, style, options


class GPTSoVITSAdapter(GSVEngineBase):
    """api_v2.py /tts 에 붙는 엔진 어댑터. 한 번에 한 요청만 보낸다(호출 쪽에서 직렬화)."""

    def __init__(
        self,
        api_base: str = DEFAULT_API_BASE,
        refs_dir: Path | str | None = None,
        *,
        default_style: str = DEFAULT_REF_STYLE,
        timeout_sec: float = DEFAULT_TIMEOUT_SEC,
        health_timeout_sec: float = 1.5,
    ) -> None:
        base = (api_base or "").strip().rstrip("/")
        if not base.startswith(("http://", "https://")):
            raise ValueError("api_base 는 http:// 또는 https:// 로 시작해야 한다.")
        super().__init__(refs_dir, default_style=default_style)
        self.api_base = base
        self.timeout_sec = float(timeout_sec)
        self.health_timeout_sec = float(health_timeout_sec)

    def health(self) -> dict[str, Any]:
        styles = list_styles(self.refs_dir)
        reachable, detail = self._probe()
        if reachable and not styles:
            detail = f"api_v2.py 는 응답하지만 참조 음성 쌍(*.wav + *.txt, 3–10초)이 없다: {self.refs_dir}"
        return {
            "ok": reachable and bool(styles),
            "engine_id": self.engine_id,
            "detail": detail,
            "reachable": reachable,
            "styles": styles,
        }

    # --- 합성 ---------------------------------------------------------------------------

    def synthesize(self, request: SynthesisRequest) -> bytes:
        text, style, options = self._prepare(request)
        ref = resolve_reference(self.refs_dir, style)
        wav = self._post_tts(build_payload(text, ref, options))
        _check_wav_audio(wav)
        return wav

    # --- HTTP ---------------------------------------------------------------------------

    def _post_tts(self, payload: dict[str, Any]) -> bytes:
        request = urllib.request.Request(
            f"{self.api_base}/tts",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with _OPENER.open(request, timeout=self.timeout_sec) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:300].decode("utf-8", errors="replace")
            raise EngineUpstreamError("http", f"GPT-SoVITS 가 거절했다({exc.code}): {detail}") from exc
        except (TimeoutError, urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, (TimeoutError, socket.timeout)):
                raise EngineUpstreamError(
                    "timeout", f"GPT-SoVITS 가 {self.timeout_sec:.0f}초 안에 답하지 않았다"
                ) from exc
            raise EngineUpstreamError("unavailable", f"GPT-SoVITS 에 연결하지 못했다: {reason}") from exc

    def _probe(self) -> tuple[bool, str]:
        request = urllib.request.Request(f"{self.api_base}/", method="GET")
        try:
            with _OPENER.open(request, timeout=self.health_timeout_sec) as response:
                response.read(0)
                return True, f"reachable (HTTP {getattr(response, 'status', 200)})"
        except urllib.error.HTTPError as exc:
            # api_v2.py 의 루트는 404 일 수 있지만 서버는 살아 있다.
            return True, f"reachable (HTTP {exc.code})"
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            reason = getattr(exc, "reason", exc)
            return False, f"unreachable: {type(exc).__name__}: {reason}"


def _check_wav_audio(wav: bytes) -> None:
    if not wav:
        raise EngineUpstreamError("audio", "GPT-SoVITS 가 빈 응답을 보냈다.")
    try:
        with wave.open(io.BytesIO(wav), "rb") as reader:
            if reader.getsampwidth() != 2:
                raise wave.Error("16-bit PCM 이 아니다")
            frames = reader.readframes(reader.getnframes())
    except (wave.Error, EOFError, ValueError) as exc:
        raise EngineUpstreamError("audio", f"WAV 로 읽을 수 없는 응답({len(wav)}바이트): {exc}") from exc
    if not frames:
        raise EngineUpstreamError("audio", "소리가 비어 있다.")
    samples = array("h", frames)
    if not any(samples):
        raise EngineUpstreamError(
            "audio", "무음만 돌아왔다(api_v2.py 는 합성에 실패해도 1초 무음을 200 으로 보낸다)."
        )
