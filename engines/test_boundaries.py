#!/usr/bin/env python3
"""3계층 경계 테스트 (표준 라이브러리만).

검증 범위:
  - controller/schema_validator.py: JSON Schema 부분집합 기본값 병합·검증
  - engines/base.py: TtsEngine 계약
  - engines/mock.py: MockEngine WAV 생성과 옵션 스키마(boolean/enum/number/string)
  - engines/gpt_sovits/adapter.py: style -> refs/{style}.wav 매핑, 참조 음성 3–10초 검증,
    인라인 감정 태그·미지원 옵션 차단, api_v2.py payload 변환(가짜 HTTP 서버)
  - engines/registry.py: 등록·조회·메타 목록
  - controller/app.py: /healthz · /api/engines · /v1/synthesize 통합, 오류 400/404/502,
    선택적 Bearer 인증, CORS(로컬만), 경로 순회 거부
  - studio/engine-console.html: 외부 CDN 없음, 엔진 코드·api_v2 필드를 모름(정적 검사)

실행:
  python3 -m unittest discover -s engines -p 'test_*.py' -v
  또는 python3 engines/test_boundaries.py
"""

from __future__ import annotations

import ast
import contextlib
import http.client
import io
import json
import math
import os
import sys
import tempfile
import threading
import time
import unittest
import wave
from array import array
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from controller import schema_validator  # noqa: E402
from controller.app import build_parser, make_server  # noqa: E402
from engines import registry as engine_registry  # noqa: E402
from engines.base import (  # noqa: E402
    EngineError,
    EngineInputError,
    EngineLicense,
    EngineReferenceError,
    EngineUpstreamError,
    SynthesisRequest,
    TtsEngine,
)
from engines.gpt_sovits import adapter as gsv  # noqa: E402
from engines.gpt_sovits.gateway_adapter import GatewayGSVEngine  # noqa: E402
from engines.http_vendor import HttpVendorEngine  # noqa: E402
from engines.mock import MockEngine  # noqa: E402
from engines.registry import EngineNotFound, EngineRegistry, build_registry  # noqa: E402

STUDIO_HTML = ROOT / "studio" / "engine-console.html"
STANDALONE_HTML = ROOT / "studio" / "standalone.html"
ENGINE_CONSOLE_JS = ROOT / "studio" / "engine-console.js"
WORKBENCH_HTML = ROOT / "studio" / "workbench.html"
WORKBENCH_JS = ROOT / "studio" / "workbench.js"
UI_STATE_JS = ROOT / "studio" / "ui-state.js"
CONTROLLER_APP = ROOT / "controller" / "app.py"


# --- 도우미 ---------------------------------------------------------------------------------


def make_wav(
    seconds: float,
    *,
    rate: int = 16000,
    frequency: float = 300.0,
    silent: bool = False,
    width: int = 2,
) -> bytes:
    frames = max(1, int(round(rate * seconds)))
    if width != 2 or silent:
        data = b"\x00" * (width * frames)
    else:
        samples = array(
            "h", (int(round(12000 * math.sin(2 * math.pi * frequency * i / rate))) for i in range(frames))
        )
        data = samples.tobytes()
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(width)
        out.setframerate(rate)
        out.writeframes(data)
    return buffer.getvalue()


def read_wav(data: bytes) -> dict:
    with wave.open(io.BytesIO(data), "rb") as reader:
        frames = reader.readframes(reader.getnframes())
        return {
            "rate": reader.getframerate(),
            "channels": reader.getnchannels(),
            "width": reader.getsampwidth(),
            "frames": reader.getnframes(),
            "seconds": reader.getnframes() / reader.getframerate(),
            "samples": array("h", frames),
        }


def write_ref(
    refs: Path,
    style: str,
    seconds: float = 4.0,
    prompt: str = "참조 음성입니다",
    *,
    wav: bytes | None = None,
    txt: bool = True,
) -> None:
    (refs / f"{style}.wav").write_bytes(wav if wav is not None else make_wav(seconds))
    if txt:
        (refs / f"{style}.txt").write_text(prompt + "\n", encoding="utf-8")


class FakeApiV2:
    """GPT-SoVITS api_v2.py 자리에서 /tts 요청을 받아 적고 정해진 방식으로 답한다."""

    def __init__(self, behaviour: str = "ok") -> None:
        self.behaviour = behaviour
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                pass

            def do_GET(self) -> None:  # noqa: N802 - api_v2.py 루트는 404
                with contextlib.suppress(OSError):
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length)
                try:
                    body = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    body = None
                outer.requests.append({"path": self.path, "json": body})
                behaviour = outer.behaviour
                if behaviour == "timeout":
                    time.sleep(0.8)
                    return
                if behaviour == "error":
                    self._reply(400, b'{"message": "ref_audio_path is required"}', "application/json")
                elif behaviour == "empty":
                    self._reply(200, b"", "audio/wav")
                elif behaviour == "garbage":
                    self._reply(200, b"not a wav file", "audio/wav")
                elif behaviour == "silent":
                    self._reply(200, make_wav(1.0, silent=True), "audio/wav")
                else:
                    self._reply(200, make_wav(0.6, frequency=440), "audio/wav")

            def _reply(self, status: int, data: bytes, content_type: str) -> None:
                with contextlib.suppress(OSError):  # 시간 초과 뒤 닫힌 소켓
                    self.send_response(status)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(
            target=lambda: self.server.serve_forever(poll_interval=0.05), daemon=True
        )

    def start(self) -> "FakeApiV2":
        self.thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    @property
    def url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}"


class Client:
    """테스트용 최소 HTTP 클라이언트."""

    def __init__(self, port: int) -> None:
        self.port = port

    def request(self, method: str, path: str, body=None, headers: dict | None = None) -> tuple[int, dict, bytes]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            request_headers = dict(headers or {})
            data = None
            if body is not None:
                if isinstance(body, (dict, list)):
                    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                    request_headers.setdefault("Content-Type", "application/json")
                elif isinstance(body, str):
                    data = body.encode("utf-8")
                else:
                    data = body
            connection.request(method, path, body=data, headers=request_headers)
            response = connection.getresponse()
            raw = response.read()
            headers_out = {key.lower(): value for key, value in response.getheaders()}
            return response.status, headers_out, raw
        finally:
            connection.close()


class RefsMixin:
    """임시 참조 음성 폴더를 만든다."""

    def make_refs(self, styles=("default", "bright")) -> Path:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        refs = Path(holder.name) / "refs"
        refs.mkdir()
        for style in styles:
            write_ref(refs, style)
        return refs


# --- JSON Schema 검증기 ----------------------------------------------------------------------


class SchemaValidatorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "rate": {"type": "number", "minimum": 0.0, "maximum": 2.0, "default": 1.0, "description": "속도"},
                "count": {"type": "integer", "minimum": 1, "maximum": 10, "default": 3},
                "mode": {"type": "string", "enum": ["a", "b"], "default": "a"},
                "toggle": {"type": "boolean", "default": False},
                "name": {"type": "string", "default": ""},
                "nested": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {"flag": {"type": "boolean", "default": True}},
                },
            },
        }

    def test_merges_defaults_without_mutating_the_input(self) -> None:
        given = {"rate": 1.5}
        result = schema_validator.validate(self.schema, given)
        self.assertEqual(result["rate"], 1.5)
        self.assertEqual(result["count"], 3)
        self.assertEqual(result["mode"], "a")
        self.assertIs(result["toggle"], False)
        self.assertEqual(result["name"], "")
        self.assertEqual(given, {"rate": 1.5})  # 원본 불변

    def test_accepts_inclusive_bounds_and_enum_members(self) -> None:
        result = schema_validator.validate(self.schema, {"rate": 0.0, "count": 10, "mode": "b"})
        self.assertEqual((result["rate"], result["count"], result["mode"]), (0.0, 10, "b"))
        result = schema_validator.validate(self.schema, {"rate": 2.0, "count": 1})
        self.assertEqual((result["rate"], result["count"]), (2.0, 1))

    def test_rejects_wrong_types(self) -> None:
        cases = [
            ({"rate": "fast"}, "숫자여야"),
            ({"rate": True}, "숫자여야"),
            ({"count": 1.5}, "정수여야"),
            ({"count": True}, "정수여야"),
            ({"toggle": 1}, "참/거짓여야"),
            ({"name": 5}, "문자열여야"),
        ]
        for given, expected in cases:
            with self.subTest(given=given), self.assertRaises(schema_validator.ValidationError) as caught:
                schema_validator.validate(self.schema, given)
            self.assertTrue(any(expected in message for message in caught.exception.errors), caught.exception.errors)

    def test_rejects_out_of_range_and_unknown_enum(self) -> None:
        for given, expected in [
            ({"rate": -0.1}, "0.0 이상"),
            ({"rate": 2.1}, "2.0 이하"),
            ({"count": 0}, "1 이상"),
            ({"count": 11}, "10 이하"),
            ({"mode": "c"}, "허용된 값이 아니다"),
            ({"mode": 1}, "허용된 값이 아니다"),
        ]:
            with self.subTest(given=given), self.assertRaises(schema_validator.ValidationError) as caught:
                schema_validator.validate(self.schema, given)
            self.assertTrue(any(expected in message for message in caught.exception.errors), caught.exception.errors)

    def test_rejects_unknown_option_when_additional_properties_is_false(self) -> None:
        with self.assertRaises(schema_validator.ValidationError) as caught:
            schema_validator.validate(self.schema, {"emotion": "happy"})
        self.assertIn("지원하지 않는 옵션", str(caught.exception))
        self.assertIn("'emotion'", str(caught.exception))

    def test_required_option_missing_is_an_error(self) -> None:
        schema = {
            "type": "object",
            "required": ["text"],
            "properties": {"text": {"type": "string"}},
        }
        with self.assertRaises(schema_validator.ValidationError) as caught:
            schema_validator.validate(schema, {})
        self.assertIn("필수 옵션이 빠졌다", str(caught.exception))
        self.assertIn("'text'", str(caught.exception))

    def test_collects_all_errors_at_once(self) -> None:
        with self.assertRaises(schema_validator.ValidationError) as caught:
            schema_validator.validate(self.schema, {"rate": 9, "mode": "z", "extra": True, "count": "x"})
        self.assertGreaterEqual(len(caught.exception.errors), 4)
        joined = str(caught.exception)
        for needle in ("rate", "mode", "extra", "count"):
            self.assertIn(needle, joined)

    def test_nested_objects_get_defaults_and_validation(self) -> None:
        self.assertEqual(schema_validator.validate(self.schema, {"nested": {}})["nested"], {"flag": True})
        with self.assertRaises(schema_validator.ValidationError):
            schema_validator.validate(self.schema, {"nested": {"nope": 1}})

    def test_root_must_be_an_object(self) -> None:
        for value in ([], "x", 1, None):
            with self.subTest(value=value), self.assertRaises(schema_validator.ValidationError) as caught:
                schema_validator.validate(self.schema, value)
            self.assertIn("JSON 객체여야", str(caught.exception))

    def test_annotation_keywords_are_ignored_by_validation(self) -> None:
        schema = {
            "type": "object",
            "properties": {
                "temperature": {
                    "type": "number",
                    "default": 1.0,
                    "description": "설명",
                    "x-group": "샘플링",
                    "x-advanced": True,
                }
            },
        }
        self.assertEqual(schema_validator.validate(schema, {}), {"temperature": 1.0})

    def test_bool_and_int_are_not_interchangeable_in_enum(self) -> None:
        schema = {"type": "integer", "enum": [1, 2]}
        with self.assertRaises(schema_validator.ValidationError):
            schema_validator.validate(schema, True)
        self.assertEqual(schema_validator.validate(schema, 1), 1)


# --- TtsEngine 계약과 MockEngine -------------------------------------------------------------


class EngineContractTests(unittest.TestCase):
    def test_abstract_contract_cannot_be_instantiated(self) -> None:
        with self.assertRaises(TypeError):
            TtsEngine()  # type: ignore[abstract]

    def test_mock_engine_implements_the_contract(self) -> None:
        engine = MockEngine()
        self.assertIsInstance(engine, TtsEngine)
        self.assertEqual(engine.engine_id, "mock")
        capabilities = engine.capabilities()
        for key in ("display_name", "description", "styles", "default_style", "formats", "inline_style_tags"):
            self.assertIn(key, capabilities)
        self.assertEqual(capabilities["formats"], ["wav"])
        self.assertIs(capabilities["inline_style_tags"], False)

        schema = engine.options_schema()
        self.assertEqual(schema["type"], "object")
        self.assertIs(schema["additionalProperties"], False)
        types = {prop.get("type") for prop in schema["properties"].values()}
        self.assertTrue({"boolean", "string", "number"} <= types)
        self.assertTrue(any("enum" in prop for prop in schema["properties"].values()))
        self.assertTrue(any(prop.get("x-advanced") for prop in schema["properties"].values()))
        self.assertTrue(any(prop.get("x-group") for prop in schema["properties"].values()))

        described = engine.describe()
        self.assertEqual(set(described), {"engine_id", "license", "capabilities", "options_schema"})
        json.dumps(described)  # JSON 직렬화 가능해야 한다

    def test_license_schema_rejects_invalid_metadata(self):
        with self.assertRaises(ValueError):
            EngineLicense("allowed")
        with self.assertRaises(TypeError):
            EngineLicense(credit_required="false")
        with self.assertRaises(TypeError):
            EngineLicense(license_url=123)

    def test_mock_validate_options_merges_defaults_and_blocks_unknown(self) -> None:
        engine = MockEngine()
        options = engine.validate_options({"tone": "silence"})
        self.assertEqual(options["tone"], "silence")
        self.assertEqual(options["frequency"], 440.0)
        self.assertIs(options["repeat"], False)
        for bad in ({"emotion": "happy"}, {"frequency": 9999}, {"tone": "square"}):
            with self.subTest(bad=bad), self.assertRaises(EngineInputError):
                engine.validate_options(bad)

    def test_mock_engine_generates_a_valid_wav(self) -> None:
        engine = MockEngine()
        wav = engine.synthesize(SynthesisRequest(text="안녕하세요", style="default", options={"duration_sec": 0.5}))
        self.assertEqual(wav[:4], b"RIFF")
        info = read_wav(wav)
        self.assertEqual((info["rate"], info["channels"], info["width"]), (24000, 1, 2))
        self.assertAlmostEqual(info["seconds"], 0.5, places=3)
        self.assertTrue(any(info["samples"]))

    def test_mock_silence_option_makes_zero_samples(self) -> None:
        engine = MockEngine()
        wav = engine.synthesize(
            SynthesisRequest(text="무음", style="default", options={"tone": "silence", "duration_sec": 0.3})
        )
        self.assertFalse(any(read_wav(wav)["samples"]))

        zero_gain = engine.synthesize(
            SynthesisRequest(text="무음", style="default", options={"gain": 0.0, "duration_sec": 0.3})
        )
        self.assertFalse(any(read_wav(zero_gain)["samples"]))

    def test_mock_style_and_options_change_the_wave(self) -> None:
        engine = MockEngine()
        base = engine.synthesize(SynthesisRequest(text="안녕", style="default", options={"duration_sec": 0.3}))
        bright = engine.synthesize(SynthesisRequest(text="안녕", style="bright", options={"duration_sec": 0.3}))
        doubled = engine.synthesize(
            SynthesisRequest(text="안녕", style="default", options={"duration_sec": 0.3, "repeat": True})
        )
        self.assertNotEqual(base, bright)
        self.assertNotEqual(base, doubled)

    def test_mock_rejects_empty_text_and_unknown_style(self) -> None:
        engine = MockEngine()
        with self.assertRaises(EngineInputError):
            engine.synthesize(SynthesisRequest(text="   "))
        with self.assertRaises(EngineInputError) as caught:
            engine.synthesize(SynthesisRequest(text="안녕", style="angry"))
        self.assertIn("angry", str(caught.exception))

    def test_mock_health_is_ok_without_network(self) -> None:
        health = MockEngine().health()
        self.assertTrue(health["ok"])
        self.assertEqual(health["engine_id"], "mock")


# --- GPT-SoVITS 어댑터 ------------------------------------------------------------------------


class GPTSoVITSAdapterTests(RefsMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.refs = self.make_refs(("default", "bright"))
        self.api = FakeApiV2("ok").start()
        self.addCleanup(self.api.stop)
        self.engine = gsv.GPTSoVITSAdapter(self.api.url, self.refs, timeout_sec=2.0)

    def test_schema_defines_engine_options_and_ui_annotations(self) -> None:
        schema = self.engine.options_schema()
        properties = schema["properties"]
        for key in (
            "temperature", "top_k", "top_p", "text_split_method",
            "parallel_infer", "repetition_penalty", "streaming_mode", "seed", "speed_factor",
        ):
            self.assertIn(key, properties)
        self.assertEqual(properties["text_split_method"]["enum"][-1], "cut5")
        self.assertTrue(any(prop.get("x-group") for prop in properties.values()))
        self.assertTrue(any(prop.get("x-advanced") for prop in properties.values()))
        self.assertEqual(schema["additionalProperties"], False)

    def test_style_maps_to_refs_wav_and_prompt_and_options_map_to_payload(self) -> None:
        wav = self.engine.synthesize(SynthesisRequest(
            text="안녕하세요.",
            style="bright",
            options={
                "temperature": 0.7,
                "top_k": 5,
                "top_p": 0.9,
                "text_split_method": "cut2",
                "parallel_infer": False,
                "repetition_penalty": 1.1,
                "streaming_mode": False,
                "seed": 7,
                "speed_factor": 1.2,
            },
        ))
        self.assertEqual(wav[:4], b"RIFF")
        self.assertEqual(len(self.api.requests), 1)
        request = self.api.requests[0]
        self.assertEqual(request["path"], "/tts")
        payload = request["json"]
        self.assertEqual(payload["text"], "안녕하세요.")
        self.assertEqual(payload["text_lang"], "ko")
        self.assertEqual(payload["prompt_lang"], "ko")
        self.assertEqual(payload["media_type"], "wav")
        self.assertEqual(Path(payload["ref_audio_path"]), (self.refs / "bright.wav").resolve())
        self.assertEqual(payload["prompt_text"], "참조 음성입니다")
        self.assertEqual(payload["temperature"], 0.7)
        self.assertEqual(payload["top_k"], 5)
        self.assertEqual(payload["top_p"], 0.9)
        self.assertEqual(payload["text_split_method"], "cut2")
        self.assertIs(payload["parallel_infer"], False)
        self.assertEqual(payload["repetition_penalty"], 1.1)
        self.assertIs(payload["streaming_mode"], False)
        self.assertEqual(payload["seed"], 7)
        self.assertEqual(payload["speed_factor"], 1.2)

    def test_text_is_sent_as_it_is_read_and_the_reference_script_is_not_changed(self) -> None:
        # 참조 대본은 이미 녹음한 말을 적은 것이라 추측해서 바꾸지 않는다.
        write_ref(self.refs, "bright", prompt="사과 3개를 샀어요")
        self.engine.synthesize(SynthesisRequest(text="사과 5개는 12만 원", style="bright"))
        payload = self.api.requests[0]["json"]
        self.assertEqual(payload["text"], "사과 다섯 개는 십이만 원")
        self.assertEqual(payload["prompt_text"], "사과 3개를 샀어요")

    def test_default_style_defaults_are_used_when_style_and_options_are_omitted(self) -> None:
        self.engine.synthesize(SynthesisRequest(text="기본 스타일"))
        payload = self.api.requests[0]["json"]
        self.assertEqual(Path(payload["ref_audio_path"]), (self.refs / "default.wav").resolve())
        self.assertEqual(payload["temperature"], 1.0)
        self.assertEqual(payload["top_k"], 15)
        self.assertEqual(payload["top_p"], 1.0)
        self.assertEqual(payload["text_split_method"], "cut5")
        self.assertIs(payload["parallel_infer"], True)
        self.assertEqual(payload["repetition_penalty"], 1.35)
        self.assertIs(payload["streaming_mode"], False)
        self.assertEqual(payload["seed"], 42)
        self.assertEqual(payload["speed_factor"], 1.0)

    def test_unknown_style_lists_available_styles(self) -> None:
        with self.assertRaises(EngineInputError) as caught:
            self.engine.synthesize(SynthesisRequest(text="안녕", style="angry"))
        self.assertIn("bright", str(caught.exception))
        self.assertIn("default", str(caught.exception))

    def test_path_traversal_style_is_rejected(self) -> None:
        for style in ("../default", "a/b", "..", "default.wav", "한글"):
            with self.subTest(style=style), self.assertRaises(EngineInputError):
                self.engine.synthesize(SynthesisRequest(text="안녕", style=style))
        self.assertEqual(self.api.requests, [])

    def test_inline_emotion_tag_is_blocked_but_numeric_citation_passes(self) -> None:
        with self.assertRaises(EngineInputError) as caught:
            self.engine.synthesize(SynthesisRequest(text="[반갑게] 안녕하세요.", style="default"))
        self.assertIn("인라인 감정", str(caught.exception))
        self.assertEqual(self.api.requests, [])

        self.engine.synthesize(SynthesisRequest(text="각주 [1] 참고.", style="default"))
        self.assertEqual(self.api.requests[0]["json"]["text"], "각주 [1] 참고.")

    def test_unknown_option_is_blocked(self) -> None:
        with self.assertRaises(EngineInputError) as caught:
            self.engine.synthesize(SynthesisRequest(text="안녕", style="default", options={"emotion": "happy"}))
        self.assertIn("지원하지 않는 옵션", str(caught.exception))
        self.assertEqual(self.api.requests, [])

    def test_reference_audio_must_be_a_3_to_10_second_16bit_wav_with_prompt(self) -> None:
        cases = {
            "too_short": make_wav(2.9),
            "too_long": make_wav(10.1),
            "8bit": make_wav(4.0, width=1),
            "garbage": b"not a wav",
        }
        for style, data in cases.items():
            with self.subTest(style=style):
                write_ref(self.refs, style, wav=data)
                with self.assertRaises(EngineInputError):
                    self.engine.synthesize(SynthesisRequest(text="안녕", style=style))
        write_ref(self.refs, "no_prompt", txt=False)
        with self.assertRaises(EngineInputError):
            self.engine.synthesize(SynthesisRequest(text="안녕", style="no_prompt"))
        write_ref(self.refs, "empty_prompt", prompt="   ")
        with self.assertRaises(EngineInputError):
            self.engine.synthesize(SynthesisRequest(text="안녕", style="empty_prompt"))
        self.assertEqual(self.api.requests, [])

    def test_capabilities_list_only_complete_references(self) -> None:
        write_ref(self.refs, "incomplete", txt=False)
        write_ref(self.refs, "short", wav=make_wav(1.0))
        write_ref(self.refs, "3sec", seconds=3.0)
        write_ref(self.refs, "10sec", seconds=10.0)
        capabilities = self.engine.capabilities()
        self.assertEqual(capabilities["styles"], ["10sec", "3sec", "bright", "default"])
        self.assertEqual(capabilities["default_style"], "default")
        self.assertIs(capabilities["inline_style_tags"], False)
        self.assertEqual(capabilities["formats"], ["wav"])

    def test_empty_refs_dir_has_no_styles_and_reports_unavailable(self) -> None:
        empty = self.refs.parent / "empty-refs"
        empty.mkdir()
        engine = gsv.GPTSoVITSAdapter(self.api.url, empty)
        self.assertEqual(engine.capabilities()["styles"], [])
        self.assertIsNone(engine.capabilities()["default_style"])
        with self.assertRaises(EngineInputError):
            engine.synthesize(SynthesisRequest(text="안녕"))
        health = engine.health()
        self.assertFalse(health["ok"])
        self.assertTrue(health["reachable"])

    def test_text_too_long_is_rejected(self) -> None:
        with self.assertRaises(EngineInputError):
            self.engine.synthesize(SynthesisRequest(text="가" * (gsv.MAX_TEXT_LENGTH + 1), style="default"))

    def test_health_checks_api_and_refs(self) -> None:
        health = self.engine.health()
        self.assertTrue(health["ok"])
        self.assertTrue(health["reachable"])
        self.assertEqual(health["styles"], ["bright", "default"])

        unreachable = gsv.GPTSoVITSAdapter("http://127.0.0.1:1", self.refs, health_timeout_sec=0.3)
        self.assertFalse(unreachable.health()["ok"])

    def test_upstream_http_error_maps_to_http_kind(self) -> None:
        self.api.behaviour = "error"
        with self.assertRaises(EngineUpstreamError) as caught:
            self.engine.synthesize(SynthesisRequest(text="안녕", style="default"))
        self.assertEqual(caught.exception.kind, "http")
        self.assertIn("400", str(caught.exception))

    def test_upstream_timeout_maps_to_timeout_kind(self) -> None:
        self.api.behaviour = "timeout"
        engine = gsv.GPTSoVITSAdapter(self.api.url, self.refs, timeout_sec=0.15)
        with self.assertRaises(EngineUpstreamError) as caught:
            engine.synthesize(SynthesisRequest(text="안녕", style="default"))
        self.assertEqual(caught.exception.kind, "timeout")

    def test_upstream_unreachable_maps_to_unavailable_kind(self) -> None:
        engine = gsv.GPTSoVITSAdapter("http://127.0.0.1:1", self.refs, timeout_sec=0.5)
        with self.assertRaises(EngineUpstreamError) as caught:
            engine.synthesize(SynthesisRequest(text="안녕", style="default"))
        self.assertEqual(caught.exception.kind, "unavailable")

    def test_silent_empty_or_garbage_audio_is_an_audio_error(self) -> None:
        for behaviour in ("silent", "empty", "garbage"):
            with self.subTest(behaviour=behaviour):
                self.api.behaviour = behaviour
                with self.assertRaises(EngineUpstreamError) as caught:
                    self.engine.synthesize(SynthesisRequest(text="안녕", style="default"))
                self.assertEqual(caught.exception.kind, "audio")

    def test_api_base_validation_and_defaults(self) -> None:
        self.assertEqual(gsv.DEFAULT_API_BASE, "http://127.0.0.1:9880")
        self.assertTrue(gsv.DEFAULT_REFS_DIR.is_absolute())
        with self.assertRaises(ValueError):
            gsv.GPTSoVITSAdapter("ftp://127.0.0.1/tts", self.refs)


# --- 레지스트리 ------------------------------------------------------------------------------


class RegistryTests(unittest.TestCase):
    def test_register_get_find_ids_catalog_and_duplicates(self) -> None:
        registry = EngineRegistry([MockEngine()])
        self.assertEqual(registry.ids(), ["mock"])
        self.assertIsInstance(registry.get("mock"), MockEngine)
        self.assertIsNone(registry.find("missing"))
        self.assertEqual(registry.default_engine_id(), "mock")

        with self.assertRaises(ValueError):
            registry.register(MockEngine())
        with self.assertRaises(ValueError):
            registry.register(type("NoId", (MockEngine,), {"engine_id": ""})())
        with self.assertRaises(EngineNotFound):
            registry.get("missing")

        catalog = registry.catalog()
        self.assertEqual(len(catalog), 1)
        self.assertEqual(catalog[0]["engine_id"], "mock")
        self.assertIn("options_schema", catalog[0])
        json.dumps(catalog)

    def test_health_isolates_engine_exceptions(self) -> None:
        class Broken(MockEngine):
            engine_id = "broken"

            def health(self):
                raise RuntimeError("boom")

        registry = EngineRegistry([MockEngine(), Broken()])
        health = registry.health()
        self.assertTrue(health["mock"]["ok"])
        self.assertFalse(health["broken"]["ok"])
        self.assertIn("boom", health["broken"]["detail"])

    def test_build_registry_registers_mock_and_gpt_sovits(self) -> None:
        registry = engine_registry.build_registry(refs_dir=ROOT / "data" / "definitely-missing-refs")
        self.assertEqual(registry.ids(), ["mock", "gpt_sovits"])
        catalog = registry.catalog()
        by_id = {item["engine_id"]: item for item in catalog}
        self.assertEqual(by_id["gpt_sovits"]["capabilities"]["styles"], [])

    def test_build_registry_honors_tts_backend_env(self) -> None:
        """TTS_BACKEND=mock | http-vendor 는 GPT-SoVITS 없이 그 엔진만 올린다(기본은 예전과 같은 all)."""
        with mock.patch.dict(os.environ):
            for key in list(os.environ):
                if key.startswith("TTS_"):
                    os.environ.pop(key)
            os.environ["TTS_BACKEND"] = "mock"
            self.assertEqual(build_registry(refs_dir=ROOT / "data" / "definitely-missing-refs").ids(), ["mock"])

            os.environ["TTS_BACKEND"] = "http-vendor"
            os.environ["TTS_VENDOR_BASE_URL"] = "http://127.0.0.1:8081"
            os.environ["TTS_VENDOR_ID"] = "vendor-x"
            registry = build_registry()
            self.assertEqual(registry.ids(), ["vendor-x"])
            self.assertIsInstance(registry.get("vendor-x"), HttpVendorEngine)

            os.environ.pop("TTS_BACKEND")
            os.environ.pop("TTS_VENDOR_BASE_URL")
            os.environ.pop("TTS_VENDOR_ID")
            self.assertEqual(
                build_registry(refs_dir=ROOT / "data" / "definitely-missing-refs").ids(),
                ["mock", "gpt_sovits"],
            )
            with self.assertRaises(ValueError):
                build_registry(backend="not-a-backend")


class BoundaryImportIsolationTests(unittest.TestCase):
    """mock/http-vendor 경로가 GPT-SoVITS 모듈을 import 하지 않는다는 구조적 경계."""

    def _imports(self, path: Path, *, top_level_only: bool) -> list[str]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        nodes = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))] if top_level_only else list(ast.walk(tree))
        found: list[str] = []
        for node in nodes:
            if isinstance(node, ast.Import):
                found.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                found.append(node.module)
        return found

    def test_registry_imports_gpt_sovits_only_lazily_inside_branches(self) -> None:
        top = self._imports(ROOT / "engines" / "registry.py", top_level_only=True)
        self.assertFalse([name for name in top if name.startswith("engines.gpt_sovits")])
        self.assertIn("engines.mock", self._imports(ROOT / "engines" / "registry.py", top_level_only=False))

    def test_http_vendor_and_standalone_server_never_import_gpt_sovits(self) -> None:
        for path in (ROOT / "engines" / "http_vendor.py", ROOT / "scripts" / "serve_standalone.py"):
            names = self._imports(path, top_level_only=False)
            self.assertFalse(
                [name for name in names if name.startswith("engines.gpt_sovits")],
                f"{path.name} 이 GPT-SoVITS 모듈을 import 한다",
            )


class GPTSoVITSTimeoutSettingTests(unittest.TestCase):
    """합성 제한 시간: CLI > 환경 변수 > 어댑터 기본값(60초)."""

    ENV = "TTS_GPT_SOVITS_TIMEOUT_SEC"

    def resolve(self, argv: list[str], env: str | None) -> float:
        with mock.patch.dict(os.environ):
            os.environ.pop(self.ENV, None)
            if env is not None:
                os.environ[self.ENV] = env
            args = build_parser().parse_args(argv)
        registry = build_registry(timeout_sec=args.gpt_sovits_timeout)
        return registry.get("gpt_sovits").timeout_sec

    def test_default_is_sixty_seconds(self) -> None:
        self.assertEqual(self.resolve([], None), 60.0)
        self.assertEqual(self.resolve([], ""), 60.0)
        self.assertEqual(gsv.GPTSoVITSAdapter().timeout_sec, 60.0)

    def test_environment_overrides_default(self) -> None:
        self.assertEqual(self.resolve([], "90"), 90.0)

    def test_cli_overrides_environment(self) -> None:
        self.assertEqual(self.resolve(["--gpt-sovits-timeout", "12.5"], "90"), 12.5)
        self.assertEqual(self.resolve(["--gpt-sovits-timeout", "12.5"], "abc"), 12.5)

    def test_invalid_values_stop_startup_with_a_clear_message(self) -> None:
        for value in ("0", "-1", "abc", "nan", "inf"):
            for argv, env in (([f"--gpt-sovits-timeout={value}"], None), ([], value)):
                with self.subTest(value=value, source="cli" if argv else "env"):
                    stderr = io.StringIO()
                    with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as caught:
                        self.resolve(argv, env)
                    self.assertEqual(caught.exception.code, 2)
                    self.assertIn("0보다 큰 초", stderr.getvalue())
                    self.assertIn(self.ENV, stderr.getvalue())


# --- 컨트롤러 통합 ----------------------------------------------------------------------------


class ControllerTestBase(RefsMixin, unittest.TestCase):
    token: str | None = None

    def setUp(self) -> None:
        self.refs = self.make_refs(("default", "bright"))
        self.api = FakeApiV2("ok").start()
        self.addCleanup(self.api.stop)
        self.registry = EngineRegistry([
            MockEngine(),
            gsv.GPTSoVITSAdapter(self.api.url, self.refs, timeout_sec=1.0),
        ])
        self.server = make_server("127.0.0.1", 0, registry=self.registry, token=self.token, quiet=True)
        self.thread = threading.Thread(
            target=lambda: self.server.serve_forever(poll_interval=0.05), daemon=True
        )
        self.thread.start()
        self.addCleanup(self._stop_server)
        self.client = Client(self.server.server_address[1])

    def _stop_server(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def post_synthesize(self, payload: dict, **kwargs) -> tuple[int, dict, bytes]:
        return self.client.request("POST", "/v1/synthesize", payload, **kwargs)

    def json_of(self, raw: bytes) -> dict:
        return json.loads(raw.decode("utf-8"))


class ControllerBasicTests(ControllerTestBase):
    def test_healthz_includes_engine_status_without_auth(self) -> None:
        status, headers, raw = self.client.request("GET", "/healthz")
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers["content-type"])
        body = self.json_of(raw)
        self.assertTrue(body["ok"])
        self.assertEqual(body["status"], "ok")
        self.assertEqual(set(body["engines"]), {"mock", "gpt_sovits"})
        self.assertTrue(body["engines"]["mock"]["ok"])
        self.assertTrue(body["engines"]["gpt_sovits"]["ok"])

    def test_healthz_reports_degraded_when_an_engine_is_down(self) -> None:
        registry = EngineRegistry([gsv.GPTSoVITSAdapter("http://127.0.0.1:1", self.refs, health_timeout_sec=0.2)])
        server = make_server("127.0.0.1", 0, registry=registry, quiet=True)
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.05), daemon=True)
        thread.start()
        try:
            client = Client(server.server_address[1])
            status, _headers, raw = client.request("GET", "/healthz")
            body = self.json_of(raw)
            self.assertEqual(status, 200)
            self.assertEqual(body["status"], "degraded")
            self.assertFalse(body["engines"]["gpt_sovits"]["ok"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)

    def test_api_engines_returns_capabilities_and_schema_for_ui(self) -> None:
        status, headers, raw = self.client.request("GET", "/api/engines")
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers["content-type"])
        body = self.json_of(raw)
        self.assertEqual(body["default_engine"], "mock")
        engines = {item["engine_id"]: item for item in body["engines"]}
        self.assertEqual(set(engines), {"mock", "gpt_sovits"})
        for item in engines.values():
            self.assertIn("capabilities", item)
            self.assertIn("options_schema", item)
            self.assertEqual(item["options_schema"]["type"], "object")
        self.assertEqual(engines["gpt_sovits"]["capabilities"]["styles"], ["bright", "default"])
        self.assertEqual(engines["gpt_sovits"]["capabilities"]["default_style"], "default")

    def test_engine_license_is_present_and_conservative(self):
        status, _, body = self.client.request("GET", "/api/engines")
        self.assertEqual(status, 200)
        licenses = {e["engine_id"]: e["license"] for e in self.json_of(body)["engines"]}
        self.assertEqual(licenses["mock"], {"commercial_use": "unknown", "credit_required": False,
                                            "license_url": None})
        self.assertEqual(licenses["gpt_sovits"]["commercial_use"], "unknown")
        self.assertIs(licenses["gpt_sovits"]["credit_required"], True)
        self.assertTrue(licenses["gpt_sovits"]["license_url"].endswith("/LICENSE"))

    @mock.patch.dict(os.environ, TTS_COMMERCIAL_ONLY="true")
    def test_commercial_gate_before_any_vendor_request(self):
        vendor = HttpVendorEngine("http://127.0.0.1:1")
        self.registry.register(vendor)
        with mock.patch.object(vendor, "_request") as upstream:
            for engine in (None, "", "mock", "gpt_sovits", "http-vendor"):
                status, _, raw = self.post_synthesize({"text": "test", "engine": engine})
                self.assertEqual(status, 403)
                self.assertEqual(self.json_of(raw)["error"]["code"], "commercial_use_denied")
            upstream.assert_not_called()
        self.assertEqual(self.post_synthesize({"text": "test", "engine": "missing"})[0], 404)

    @mock.patch.dict(os.environ, TTS_COMMERCIAL_ONLY="TRUE")
    def test_only_reviewed_license_passes(self):
        engine = self.registry.get("mock")
        engine.license = EngineLicense("disallow")
        self.assertEqual(self.post_synthesize({"text": "test"})[0], 403)
        engine.license = EngineLicense("allow", True, "https://example.org/license")
        status, headers, raw = self.post_synthesize({"text": "test"})
        self.assertEqual((status, headers["x-tts-engine"], raw[:4]), (200, "mock", b"RIFF"))
        self.assertEqual(self.registry.catalog()[0]["license"]["commercial_use"], "allow")

    def test_avatar_control_fields_stay_outside_synthesis(self):
        for field in ("license", "emotionTag", "controlFrame"):
            status, _, raw = self.post_synthesize({"text": "test", field: "value"})
            self.assertEqual(status, 400)
            self.assertEqual(self.json_of(raw)["error"]["code"], "unknown_field")

    def test_synthesize_mock_returns_wav(self) -> None:
        status, headers, raw = self.post_synthesize({
            "text": "안녕하세요.", "style": "default", "engine": "mock",
            "options": {"duration_sec": 0.4, "frequency": 500},
        })
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "audio/wav")
        self.assertEqual(headers["x-tts-engine"], "mock")
        self.assertEqual(raw[:4], b"RIFF")
        info = read_wav(raw)
        self.assertAlmostEqual(info["seconds"], 0.4, places=3)

    def test_synthesize_uses_default_engine_when_omitted(self) -> None:
        status, headers, raw = self.post_synthesize({"text": "기본 엔진", "options": {"duration_sec": 0.2}})
        self.assertEqual(status, 200)
        self.assertEqual(headers["x-tts-engine"], "mock")
        self.assertEqual(len(self.api.requests), 0)

    def test_synthesize_gpt_sovits_maps_style_and_options_through_adapter(self) -> None:
        status, headers, raw = self.post_synthesize({
            "text": "스타일 시험입니다.",
            "style": "bright",
            "engine": "gpt_sovits",
            "options": {"temperature": 0.8, "top_k": 9},
        })
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "audio/wav")
        self.assertEqual(headers["x-tts-engine"], "gpt_sovits")
        self.assertEqual(raw[:4], b"RIFF")
        self.assertEqual(len(self.api.requests), 1)
        payload = self.api.requests[0]["json"]
        self.assertEqual(Path(payload["ref_audio_path"]), (self.refs / "bright.wav").resolve())
        self.assertEqual(payload["prompt_text"], "참조 음성입니다")
        self.assertEqual(payload["temperature"], 0.8)
        self.assertEqual(payload["top_k"], 9)
        self.assertEqual(payload["top_p"], 1.0)  # 기본값 병합

    def test_invalid_json_and_non_object_are_400(self) -> None:
        status, _headers, raw = self.client.request("POST", "/v1/synthesize", b"{not json")
        self.assertEqual(status, 400)
        self.assertEqual(self.json_of(raw)["error"]["code"], "invalid_json")
        status, _headers, raw = self.client.request("POST", "/v1/synthesize", ["not", "object"])
        self.assertEqual(status, 400)
        self.assertEqual(self.json_of(raw)["error"]["code"], "invalid_body")

    def test_missing_or_empty_text_is_400(self) -> None:
        for payload in ({}, {"text": ""}, {"text": "   "}, {"text": 3}, {"text": None}):
            with self.subTest(payload=payload):
                status, _headers, raw = self.post_synthesize(payload)
                self.assertEqual(status, 400)
                self.assertEqual(self.json_of(raw)["error"]["code"], "invalid_text")

    def test_inline_top_level_option_is_blocked(self) -> None:
        status, _headers, raw = self.post_synthesize({
            "text": "안녕", "engine": "mock", "temperature": 0.5,
        })
        self.assertEqual(status, 400)
        error = self.json_of(raw)["error"]
        self.assertEqual(error["code"], "unknown_field")
        self.assertIn("temperature", error["message"])
        self.assertIn("options", error["message"])

    def test_unknown_or_out_of_range_option_is_400_with_details(self) -> None:
        for engine, options in [
            ("mock", {"unknown": 1}),
            ("mock", {"frequency": 99999}),
            ("gpt_sovits", {"top_k": 999}),
            ("gpt_sovits", {"text_split_method": "cut9"}),
        ]:
            with self.subTest(engine=engine, options=options):
                status, _headers, raw = self.post_synthesize(
                    {"text": "안녕", "engine": engine, "options": options}
                )
                self.assertEqual(status, 400)
                error = self.json_of(raw)["error"]
                self.assertEqual(error["code"], "invalid_request")
                self.assertTrue(error.get("details"))
        self.assertEqual(self.api.requests, [])

    def test_inline_emotion_tag_is_400_for_gpt_sovits(self) -> None:
        status, _headers, raw = self.post_synthesize({
            "text": "[반갑게] 안녕하세요.", "style": "default", "engine": "gpt_sovits",
        })
        self.assertEqual(status, 400)
        error = self.json_of(raw)["error"]
        self.assertEqual(error["code"], "invalid_request")
        self.assertIn("인라인 감정", error["message"])
        self.assertEqual(self.api.requests, [])

    def test_unknown_engine_is_404(self) -> None:
        status, _headers, raw = self.post_synthesize({"text": "안녕", "engine": "nope"})
        self.assertEqual(status, 404)
        error = self.json_of(raw)["error"]
        self.assertEqual(error["code"], "engine_not_found")
        self.assertIn("mock", error["message"])
        self.assertIn("gpt_sovits", error["message"])

    def test_upstream_engine_failure_is_502(self) -> None:
        self.api.behaviour = "error"
        status, _headers, raw = self.post_synthesize({
            "text": "안녕", "style": "default", "engine": "gpt_sovits",
        })
        self.assertEqual(status, 502)
        error = self.json_of(raw)["error"]
        self.assertEqual(error["code"], "engine_error")
        self.assertIn("kind=http", error["details"])

        self.api.behaviour = "silent"
        status, _headers, raw = self.post_synthesize({
            "text": "안녕", "style": "default", "engine": "gpt_sovits",
        })
        self.assertEqual(status, 502)
        self.assertIn("kind=audio", self.json_of(raw)["error"]["details"])

    def test_unknown_paths_and_methods(self) -> None:
        self.assertEqual(self.client.request("GET", "/nope")[0], 404)
        self.assertEqual(self.client.request("GET", "/studio/index.html")[0], 404)
        self.assertEqual(self.client.request("GET", "/v1/synthesize")[0], 405)
        self.assertEqual(self.client.request("POST", "/api/engines", {})[0], 405)
        self.assertEqual(self.client.request("PUT", "/v1/synthesize", {})[0], 405)
        self.assertEqual(self.client.request("DELETE", "/api/engines")[0], 405)

    def test_path_traversal_is_400(self) -> None:
        for path in ("/../etc/passwd", "/%2e%2e/secret", "/a\\b"):
            with self.subTest(path=path):
                self.assertEqual(self.client.request("GET", path)[0], 400)

    def test_cors_echoes_only_local_origins(self) -> None:
        status, headers, _raw = self.client.request(
            "GET", "/api/engines", headers={"Origin": "http://127.0.0.1:8766"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("access-control-allow-origin"), "http://127.0.0.1:8766")
        self.assertNotEqual(headers.get("access-control-allow-origin"), "*")

        _status, headers, _raw = self.client.request(
            "GET", "/api/engines", headers={"Origin": "http://localhost:3000"}
        )
        self.assertEqual(headers.get("access-control-allow-origin"), "http://localhost:3000")

        _status, headers, _raw = self.client.request(
            "GET", "/api/engines", headers={"Origin": "https://evil.example"}
        )
        self.assertNotIn("access-control-allow-origin", headers)

        status, headers, raw = self.client.request(
            "OPTIONS",
            "/v1/synthesize",
            headers={"Origin": "http://127.0.0.1:8766", "Access-Control-Request-Method": "POST"},
        )
        self.assertEqual(status, 204)
        self.assertEqual(raw, b"")
        self.assertEqual(headers.get("access-control-allow-origin"), "http://127.0.0.1:8766")
        self.assertIn("Authorization", headers.get("access-control-allow-headers", ""))

    def test_common_security_headers(self) -> None:
        _status, headers, _raw = self.client.request("GET", "/healthz")
        self.assertEqual(headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(headers.get("cache-control"), "no-store")

    def test_make_server_refuses_non_loopback_without_token(self) -> None:
        with self.assertRaises(ValueError):
            make_server("0.0.0.0", 0, registry=EngineRegistry([MockEngine()]), token=None)
        with self.assertRaises(ValueError):
            make_server("0.0.0.0", 0, registry=EngineRegistry([MockEngine()]), token="   ")

    def test_boundaries_stay_isolated_from_api_v2_field_names(self) -> None:
        source = CONTROLLER_APP.read_text(encoding="utf-8")
        for field in ("ref_audio_path", "prompt_text", "text_split_method", "top_k", "repetition_penalty"):
            self.assertNotIn(field, source)


class ControllerAuthTests(ControllerTestBase):
    token = "test-token-1234567890"

    @mock.patch.dict(os.environ, TTS_COMMERCIAL_ONLY="true")
    def test_authentication_precedes_commercial_check(self):
        body = {"text": "test"}
        self.assertEqual(self.post_synthesize(body)[0], 401)
        self.assertEqual(self.post_synthesize(body, headers={"Authorization": f"Bearer {self.token}"})[0], 403)

    def test_healthz_is_open_but_api_requires_bearer(self) -> None:
        self.assertEqual(self.client.request("GET", "/healthz")[0], 200)

        status, _headers, raw = self.client.request("GET", "/api/engines")
        self.assertEqual(status, 401)
        self.assertEqual(self.json_of(raw)["error"]["code"], "unauthorized")

        status, headers, _raw = self.client.request("GET", "/api/engines", headers={"Authorization": "Bearer wrong"})
        self.assertEqual(status, 401)
        self.assertEqual(headers.get("www-authenticate"), "Bearer")

        auth = {"Authorization": f"Bearer {self.token}"}
        status, _headers, raw = self.client.request("GET", "/api/engines", headers=auth)
        self.assertEqual(status, 200)
        self.assertEqual(len(self.json_of(raw)["engines"]), 2)

        status, _headers, raw = self.post_synthesize({"text": "인증", "engine": "mock"}, headers=auth)
        self.assertEqual(status, 200)
        self.assertEqual(raw[:4], b"RIFF")

        status, _headers, _raw = self.post_synthesize({"text": "인증", "engine": "mock"}, headers={"Authorization": "Bearer wrong"})
        self.assertEqual(status, 401)


# --- 9880 게이트웨이 어댑터·payload 빌더 --------------------------------------------------------


class PayloadBuilderTests(unittest.TestCase):
    def test_build_payload_is_the_one_place_for_api_v2_fields(self) -> None:
        payload = gsv.build_payload("안녕", (Path("/tmp/ref.wav"), "참조"), {"top_k": 7, "speed_factor": 1.2})
        self.assertEqual(payload["text"], "안녕")
        self.assertEqual(payload["prompt_text"], "참조")
        self.assertEqual(Path(payload["ref_audio_path"]), Path("/tmp/ref.wav").resolve())
        self.assertEqual((payload["top_k"], payload["temperature"], payload["parallel_infer"]), (7, 1.0, True))
        self.assertEqual((payload["speed_factor"], payload["streaming_mode"], payload["seed"]), (1.2, False, 42))

    def test_runtime_scripts_do_not_know_api_v2_field_names(self) -> None:
        for path in (ROOT / "scripts" / "engine.py", ROOT / "scripts" / "tts_gateway.py", ROOT / "scripts" / "studio_api.py"):
            source = path.read_text(encoding="utf-8")
            for field in ("ref_audio_path", "prompt_text", "text_split_method", "top_p", "repetition_penalty"):
                self.assertNotIn(f'"{field}"', source, f"{path.name} 이 서드파티 필드 이름을 안다: {field}")
        # engine.py 는 페이로드 생성을 build_payload 에 맡긴다
        self.assertIn("build_payload", (ROOT / "scripts" / "engine.py").read_text(encoding="utf-8"))


def _gateway_wav(*_args: object) -> bytes:
    return make_wav(0.6, frequency=440)


class GatewayGSVEngineTests(RefsMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.refs = self.make_refs(("ref",))
        self.calls: list[tuple[str, str, dict]] = []
        self.status = {"status": "ok", "revision": 3, "prod": "base"}

        def synthesize(text: str, style: str, options: dict) -> bytes:
            self.calls.append((text, style, options))
            return _gateway_wav()

        self.engine = GatewayGSVEngine(synthesize, self.refs, status=lambda: self.status)

    def test_shares_capabilities_and_schema_with_the_http_adapter(self) -> None:
        http_adapter = gsv.GPTSoVITSAdapter("http://127.0.0.1:1", self.refs, default_style="ref")
        self.assertEqual(self.engine.engine_id, "gpt_sovits")
        self.assertEqual(self.engine.options_schema(), http_adapter.options_schema())
        self.assertEqual(self.engine.capabilities()["styles"], ["ref"])
        self.assertEqual(self.engine.capabilities()["default_style"], "ref")
        self.assertEqual(self.engine.describe()["engine_id"], "gpt_sovits")

    def test_synthesize_calls_gateway_with_validated_options(self) -> None:
        wav = self.engine.synthesize(SynthesisRequest(text="안녕하세요.", style="ref", options={"top_k": 5}))
        self.assertEqual(wav[:4], b"RIFF")
        self.assertEqual(len(self.calls), 1)
        text, style, options = self.calls[0]
        self.assertEqual((text, style, options["top_k"], options["top_p"]), ("안녕하세요.", "ref", 5, 1.0))

    def test_style_defaults_to_ref_and_bad_input_never_reaches_gateway(self) -> None:
        self.engine.synthesize(SynthesisRequest(text="안녕"))
        self.assertEqual(self.calls[0][1], "ref")
        self.calls.clear()
        for request in (
            SynthesisRequest(text="안녕", style="nope"),
            SynthesisRequest(text="안녕", style="ref", options={"unknown": 1}),
            SynthesisRequest(text="[반갑게] 안녕", style="ref"),
        ):
            with self.subTest(request=request), self.assertRaises(EngineInputError):
                self.engine.synthesize(request)
        self.assertEqual(self.calls, [])

    def test_missing_reference_is_a_reference_error(self) -> None:
        empty = self.refs.parent / "empty-gateway-refs"
        empty.mkdir()
        engine = GatewayGSVEngine(_gateway_wav, empty)
        with self.assertRaises(EngineReferenceError):
            engine.synthesize(SynthesisRequest(text="안녕"))
        self.assertFalse(engine.health()["ok"])

    def test_health_reflects_gateway_status(self) -> None:
        healthy = self.engine.health()
        self.assertTrue(healthy["ok"])
        self.assertTrue(healthy["reachable"])
        self.status = {"status": "paused", "revision": 4, "prod": "base"}
        paused = self.engine.health()
        self.assertFalse(paused["ok"])
        self.assertFalse(paused["reachable"])
        self.assertIn("쉬고", paused["detail"])
        self.status = {"status": "loading", "revision": 4, "prod": "base"}
        loading = self.engine.health()
        self.assertFalse(loading["ok"])
        self.assertTrue(loading["reachable"])

    def test_gateway_paused_and_gateway_errors_surface(self) -> None:
        def paused(*_args: object) -> bytes:
            raise EngineUpstreamError("paused", "쉬는 중")

        engine = GatewayGSVEngine(paused, self.refs, status=lambda: self.status)
        with self.assertRaises(EngineUpstreamError) as caught:
            engine.synthesize(SynthesisRequest(text="안녕", style="ref"))
        self.assertEqual(caught.exception.kind, "paused")

        with self.assertRaises(EngineUpstreamError) as caught:
            GatewayGSVEngine(lambda *_: b"not wav", self.refs).synthesize(SynthesisRequest(text="안녕"))
        self.assertEqual(caught.exception.kind, "audio")

    def test_build_registry_uses_the_gateway_adapter_when_a_synthesizer_is_given(self) -> None:
        registry = build_registry(
            refs_dir=self.refs, default_style="ref", gateway_synthesize=_gateway_wav, gateway_status=lambda: self.status
        )
        self.assertEqual(registry.ids(), ["mock", "gpt_sovits"])
        self.assertIsInstance(registry.get("gpt_sovits"), GatewayGSVEngine)
        self.assertEqual(registry.get("gpt_sovits").capabilities()["default_style"], "ref")
        self.assertEqual(registry.default_engine_id(), "mock")


# --- 동적 옵션 UI 정적 검사 ------------------------------------------------------------------


class StudioConsoleStaticTests(unittest.TestCase):
    def setUp(self) -> None:
        for path in (STUDIO_HTML, ENGINE_CONSOLE_JS, WORKBENCH_HTML, WORKBENCH_JS, UI_STATE_JS):
            self.assertTrue(path.is_file(), f"없는 파일: {path}")
        self.html = STUDIO_HTML.read_text(encoding="utf-8")
        self.js = ENGINE_CONSOLE_JS.read_text(encoding="utf-8")
        self.workbench = WORKBENCH_HTML.read_text(encoding="utf-8")
        self.workbench_js = WORKBENCH_JS.read_text(encoding="utf-8")
        self.ui_state = UI_STATE_JS.read_text(encoding="utf-8")

    def test_no_external_cdn_or_build_step(self) -> None:
        for name, source in (
            ("engine-console.html", self.html), ("engine-console.js", self.js),
            ("workbench.html", self.workbench), ("workbench.js", self.workbench_js), ("ui-state.js", self.ui_state),
        ):
            for forbidden in ("https://", "http://cdn", "cdn.", "unpkg", "jsdelivr", "googleapis", 'type="module"'):
                self.assertNotIn(forbidden, source, f"{name} 에 외부 의존이 있다: {forbidden}")
        self.assertNotIn('<script src="http', self.html)
        self.assertIn('<script src="engine-console.js"></script>', self.html)
        self.assertNotIn("<script src=", self.js)
        self.assertNotIn('<link rel="stylesheet" href="http', self.html)
        self.assertIn("http://127.0.0.1:8000", self.html)

    def test_renders_all_schema_control_kinds_and_advanced_collapse(self) -> None:
        for marker in (
            "boolean", "enum", "number", "integer", "string",
            "x-advanced", "x-group", "description", "details", "summary",
            "/api/engines", "/v1/synthesize", "Authorization", "Bearer",
        ):
            self.assertIn(marker, self.js, f"UI 에 필요한 표시가 없다: {marker}")
        for marker in ("/api/engines/health", "/api/engines/presets", "X-TTS-Engine", "/api/engines", "/v1/synthesize"):
            self.assertIn(marker, self.js, f"콘솔 JS 에 필요한 표시가 없다: {marker}")
        self.assertIn("healthList", self.html)
        for element_id in ("healthList", "engineSelect", "styleSelect", "optionsForm", "savePresetBtn", "synthBtn", "audioPlayer"):
            self.assertIn(f'id="{element_id}"', self.workbench, f"workbench.html 에 Engine Console 요소가 없다: {element_id}")

    def test_ui_does_not_know_engine_ids_or_api_v2_fields(self) -> None:
        # UI 는 GET /api/engines 가 준 메타만 보고 폼을 만든다.
        for name, source in (
            ("engine-console.html", self.html), ("engine-console.js", self.js),
            ("workbench.html", self.workbench), ("workbench.js", self.workbench_js), ("ui-state.js", self.ui_state),
        ):
            for engine_specific in (
                "gpt_sovits", "mock", "api_v2", "temperature", "top_k", "text_split_method", "ref_audio_path",
            ):
                self.assertNotIn(engine_specific, source, f"{name} 이 엔진 고유 정보를 알고 있다: {engine_specific}")

    def test_workbench_shell_has_tabs_and_ui_state_contract(self) -> None:
        for marker in ('role="tablist"', "aria-selected", 'role="tab"', "panel-engine", "panel-dataset",
                       "panel-training", "panel-eval", "간편 모드", "Phase 2", "serverChip"):
            self.assertIn(marker, self.workbench, f"workbench.html 에 빠졌다: {marker}")
        for marker in ("ArrowRight", "ArrowLeft", "uiState", "aria-selected", "/api/studio", "/healthz", "engineConsole.mount"):
            self.assertIn(marker, self.workbench_js, f"workbench.js 에 빠졌다: {marker}")
        for marker in ("korean-tts-kit-ui-v1", "korean-tts-kit-recorder-v1-", "query('tab')", "query('set')",
                       "query('model')", "rememberSentence", "localStorage"):
            self.assertIn(marker, self.ui_state, f"ui-state.js 에 빠졌다: {marker}")
        self.assertIn("uiState", self.ui_state)

    def test_standalone_console_is_generic_embedded_ui(self) -> None:
        """독립 UI(studio/standalone.html)도 엔진 ID·서드파티 필드를 모르고 같은 콘솔 스크립트를 쓴다."""
        self.assertTrue(STANDALONE_HTML.is_file(), f"없는 파일: {STANDALONE_HTML}")
        html = STANDALONE_HTML.read_text(encoding="utf-8")
        for forbidden in ("https://", "http://cdn", "cdn.", "unpkg", "jsdelivr", "googleapis", 'type="module"'):
            self.assertNotIn(forbidden, html, f"standalone.html 에 외부 의존이 있다: {forbidden}")
        for marker in (
            'engineConsole.mount({ embedded: true })', '<script src="/studio/session.js"></script>',
            '<script src="/studio/engine-console.js"></script>', 'id="synthBtn"', 'id="optionsForm"',
            'id="healthList"', 'id="engineSelect"', 'id="styleSelect"', 'id="audioPlayer"',
        ):
            self.assertIn(marker, html, f"standalone.html 에 빠졌다: {marker}")
        for engine_specific in (
            "gpt_sovits", "mock", "api_v2", "temperature", "top_k", "text_split_method", "ref_audio_path",
        ):
            self.assertNotIn(engine_specific, html, f"standalone.html 이 엔진 고유 정보를 안다: {engine_specific}")



if __name__ == "__main__":
    unittest.main()
