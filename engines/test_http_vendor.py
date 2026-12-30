#!/usr/bin/env python3
"""HTTP 벤더 어댑터 · TTS_BACKEND 레지스트리 · 독립 UI 서버 테스트 (표준 라이브러리만).

검증 범위:
  - engines/http_vendor.py: TTS_VENDOR_* 환경 변수, 주소 검증(SSRF 기본 가드),
    GET /health · GET /capabilities(기본값 폴백) · POST /synthesize 중립 계약,
    Bearer 인증 헤더, 토큰 미노출(에러·헬스·capabilities·describe), 400/502 매핑,
    리다이렉트 미추적, 시간 초과·연결 실패·잘못된 WAV·무음
  - engines/registry.py: TTS_BACKEND=mock|http-vendor|gpt-sovits|all, 하위 호환 기본값 all,
    mock/http-vendor 에서 engines.gpt_sovits 미임포트(subprocess)
  - scripts/serve_standalone.py: UI(/) · /health · /api/engines · /v1/synthesize ·
    /api/engines/presets · 토큰 인증 · http-vendor 종단 간

실행:
  python3 -m unittest discover -s engines -p 'test_*.py' -v
  또는 python3 engines/test_http_vendor.py
"""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import math
import os
import socket
import subprocess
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
SCRIPTS = ROOT / "scripts"
for path in (ROOT, SCRIPTS):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from controller.app import make_server  # noqa: E402
from engines.base import EngineInputError, EngineUpstreamError, SynthesisRequest  # noqa: E402
from engines.http_vendor import HttpVendorEngine, validate_vendor_base_url  # noqa: E402
from engines.mock import MockEngine  # noqa: E402
from engines.registry import EngineRegistry, build_registry, normalize_backend  # noqa: E402
import serve_standalone  # noqa: E402

STANDALONE_HTML = ROOT / "studio" / "standalone.html"
SECRET_KEY = "sk-super-secret-abc123-XYZ"


# --- 도우미 ---------------------------------------------------------------------------------


def make_wav(seconds: float = 0.2, rate: int = 16000, frequency: float = 300.0, *,
             silent: bool = False, width: int = 2) -> bytes:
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
            "seconds": reader.getnframes() / reader.getframerate() if reader.getframerate() else 0.0,
            "samples": array("h", frames),
        }


def unused_base_url() -> str:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    return f"http://127.0.0.1:{port}"


class FakeVendor:
    """로컬 가짜 HTTP 벤더. 요청을 기록하고 설정에 따라 답한다."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.health: dict = {"status": 200, "body": {"ok": True, "detail": "fake vendor ready"}}
        self.capabilities: dict = {
            "status": 200,
            "body": {
                "display_name": "Fake Vendor TTS",
                "description": "테스트용 가짜 벤더",
                "styles": ["neutral", "bright"],
                "default_style": "neutral",
                "formats": ["wav"],
                "inline_style_tags": False,
                "max_text_length": 120,
                "options_schema": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "speed": {
                            "type": "number",
                            "minimum": 0.5,
                            "maximum": 2.0,
                            "default": 1.0,
                            "description": "말 속도",
                        }
                    },
                },
            },
        }
        self.synthesize: dict = {"status": 200, "body": make_wav(0.25), "content_type": "audio/wav"}
        self.delay = 0.0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                pass

            def _reply(self, config: dict) -> None:
                body = config.get("body", b"")
                if isinstance(body, (dict, list)):
                    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                    content_type = config.get("content_type", "application/json; charset=utf-8")
                elif isinstance(body, str):
                    data = body.encode("utf-8")
                    content_type = config.get("content_type", "text/plain; charset=utf-8")
                else:
                    data = bytes(body)
                    content_type = config.get("content_type", "application/octet-stream")
                self.send_response(config.get("status", 200))
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                for name, value in (config.get("headers") or {}).items():
                    self.send_header(name, value)
                self.end_headers()
                with contextlib.suppress(OSError):
                    self.wfile.write(data)

            def do_GET(self) -> None:  # noqa: N802
                outer.requests.append({"method": "GET", "path": self.path, "headers": dict(self.headers)})
                if self.path == "/health":
                    self._reply(outer.health)
                elif self.path == "/capabilities":
                    self._reply(outer.capabilities)
                else:
                    self._reply({"status": 404, "body": {"error": "not found"}})

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    parsed = json.loads(raw.decode("utf-8")) if raw else None
                except ValueError:
                    parsed = None
                outer.requests.append({
                    "method": "POST", "path": self.path, "headers": dict(self.headers), "body": parsed,
                })
                if self.path == "/synthesize":
                    if outer.delay:
                        time.sleep(outer.delay)
                    self._reply(outer.synthesize)
                else:
                    self._reply({"status": 404, "body": {"error": "not found"}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)

    def posts(self, path: str = "/synthesize") -> list[dict]:
        return [item for item in self.requests if item["method"] == "POST" and item["path"] == path]


class Client:
    """127.0.0.1 의 서버에 붙는 작은 HTTP 클라이언트."""

    def __init__(self, port: int, token: str | None = None) -> None:
        self.port = port
        self.token = token

    def request(self, method: str, path: str, body: bytes | None = None,
                headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        sent = dict(headers or {})
        if self.token is not None and "Authorization" not in sent:
            sent["Authorization"] = f"Bearer {self.token}"
        try:
            conn.request(method, path, body=body, headers=sent)
            response = conn.getresponse()
            data = response.read()
            return response.status, {k.lower(): v for k, v in response.getheaders()}, data
        finally:
            conn.close()

    def get(self, path: str, headers: dict[str, str] | None = None):
        return self.request("GET", path, headers=headers)

    def post_json(self, path: str, payload: dict | bytes, headers: dict[str, str] | None = None):
        body = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        merged = {"Content-Type": "application/json", **(headers or {})}
        return self.request("POST", path, body=body, headers=merged)

    def json(self, path: str, headers: dict[str, str] | None = None) -> dict:
        status, _, data = self.get(path, headers=headers)
        assert status == 200, f"GET {path} -> {status}: {data[:200]!r}"
        return json.loads(data.decode("utf-8"))


# --- 주소 검증 (SSRF 기본 가드) -------------------------------------------------------------


class VendorUrlValidationTests(unittest.TestCase):
    def test_accepts_http_https_and_strips_trailing_slash(self) -> None:
        self.assertEqual(validate_vendor_base_url("http://127.0.0.1:8081/"), "http://127.0.0.1:8081")
        self.assertEqual(validate_vendor_base_url("https://vendor.example/api/tts/"), "https://vendor.example/api/tts")
        self.assertEqual(validate_vendor_base_url("http://localhost:8081"), "http://localhost:8081")
        self.assertEqual(validate_vendor_base_url("https://[::1]:8443/"), "https://[::1]:8443")

    def test_rejects_non_http_malformed_userinfo_query_and_fragment(self) -> None:
        for bad in (
            "", "   ", "ftp://127.0.0.1:8081", "file:///etc/passwd", "javascript:alert(1)",
            "http://", "http:///no-host", "http://user:pass@127.0.0.1:8081",
            "http://127.0.0.1:8081/?token=1", "http://127.0.0.1:8081/#frag",
            "http://127.0.0.1:notaport", "http://127.0.0.1:8081 /space", "http://127.0.0.1:8081\t/x",
        ):
            with self.subTest(url=bad):
                with self.assertRaises(ValueError):
                    validate_vendor_base_url(bad)

    def test_blocks_metadata_link_local_multicast_and_unspecified(self) -> None:
        for bad in (
            "http://169.254.169.254/latest/meta-data",
            "http://metadata.google.internal/computeMetadata/v1",
            "http://metadata.goog/",
            "http://[fe80::1]:8081",
            "http://[::ffff:169.254.169.254]:80",
            "http://0.0.0.0:8081",
            "http://[::]:8081",
            "http://224.0.0.1:8081",
        ):
            with self.subTest(url=bad):
                with self.assertRaises(ValueError):
                    validate_vendor_base_url(bad)

    def test_from_env_reads_defaults_and_rejects_bad_settings(self) -> None:
        engine = HttpVendorEngine.from_env({"TTS_VENDOR_BASE_URL": "http://127.0.0.1:8081/"})
        self.assertEqual(engine.engine_id, "http-vendor")
        self.assertEqual(engine.base_url, "http://127.0.0.1:8081")
        self.assertEqual(engine.timeout_sec, 30.0)
        custom = HttpVendorEngine.from_env({
            "TTS_VENDOR_BASE_URL": "http://127.0.0.1:8081",
            "TTS_VENDOR_ID": "fish-speech_1",
            "TTS_VENDOR_TIMEOUT_SEC": "7.5",
            "TTS_VENDOR_API_KEY": " key ",
        })
        self.assertEqual(custom.engine_id, "fish-speech_1")
        self.assertEqual(custom.timeout_sec, 7.5)
        self.assertEqual(custom._api_key, "key")

        with self.assertRaises(ValueError) as missing:
            HttpVendorEngine.from_env({})
        self.assertIn("TTS_VENDOR_BASE_URL", str(missing.exception))
        with self.assertRaises(ValueError):
            HttpVendorEngine.from_env({"TTS_VENDOR_BASE_URL": "http://127.0.0.1:8081", "TTS_VENDOR_TIMEOUT_SEC": "abc"})
        with self.assertRaises(ValueError):
            HttpVendorEngine.from_env({"TTS_VENDOR_BASE_URL": "http://127.0.0.1:8081", "TTS_VENDOR_TIMEOUT_SEC": "0"})
        with self.assertRaises(ValueError):
            HttpVendorEngine.from_env({"TTS_VENDOR_BASE_URL": "http://127.0.0.1:8081", "TTS_VENDOR_ID": "bad id!"})


# --- 어댑터 ---------------------------------------------------------------------------------


class HttpVendorEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.vendor = FakeVendor()
        self.engine = HttpVendorEngine(self.vendor.base_url, timeout_sec=2.0, health_timeout_sec=1.0)
        self.addCleanup(self.vendor.close)

    def test_capabilities_and_options_schema_come_from_vendor(self) -> None:
        caps = self.engine.capabilities()
        self.assertEqual(caps["display_name"], "Fake Vendor TTS")
        self.assertEqual(caps["styles"], ["neutral", "bright"])
        self.assertEqual(caps["default_style"], "neutral")
        self.assertEqual(caps["max_text_length"], 120)
        self.assertEqual(caps["formats"], ["wav"])
        schema = self.engine.options_schema()
        self.assertEqual(schema["properties"]["speed"]["maximum"], 2.0)
        self.assertFalse(schema["additionalProperties"])
        # capabilities() 와 options_schema() 가 같은 /capabilities 응답을 캐시로 나눠 쓴다
        paths = [item["path"] for item in self.vendor.requests if item["method"] == "GET"]
        self.assertEqual(paths.count("/capabilities"), 1)
        describe = self.engine.describe()
        self.assertEqual(describe["engine_id"], "http-vendor")
        json.dumps(describe, ensure_ascii=False)

    def test_vendor_cannot_grant_itself_commercial_rights(self):
        self.vendor.capabilities["body"]["license"] = {"commercial_use": "allow"}
        item = self.engine.describe()
        self.assertNotIn("license", item["capabilities"])
        self.assertEqual(item["license"]["commercial_use"], "unknown")

    def test_capabilities_fall_back_safely_when_endpoint_missing(self) -> None:
        self.vendor.capabilities = {"status": 404, "body": {"error": "no capabilities"}}
        engine = HttpVendorEngine(self.vendor.base_url, timeout_sec=1.0)
        caps = engine.capabilities()
        self.assertEqual(caps["display_name"], "HTTP Vendor")
        self.assertEqual(caps["styles"], [])
        self.assertIsNone(caps["default_style"])
        self.assertEqual(caps["formats"], ["wav"])
        self.assertEqual(caps["max_text_length"], 500)
        schema = engine.options_schema()
        self.assertEqual(schema["type"], "object")
        self.assertEqual(schema["properties"], {})
        self.assertTrue(schema["additionalProperties"])
        # 자유 통과 스키마라 임의 option 도 그대로 받는다
        self.assertEqual(engine.validate_options({"any_vendor_option": 3}), {"any_vendor_option": 3})

    def test_capabilities_fall_back_when_json_or_schema_is_invalid(self) -> None:
        self.vendor.capabilities = {"status": 200, "body": "not json"}
        engine = HttpVendorEngine(self.vendor.base_url, timeout_sec=1.0)
        self.assertEqual(engine.capabilities()["styles"], [])
        self.assertTrue(engine.options_schema()["additionalProperties"])

        self.vendor.capabilities = {"status": 200, "body": {"options_schema": {"type": "string", "properties": []}}}
        engine2 = HttpVendorEngine(self.vendor.base_url, timeout_sec=1.0)
        self.assertEqual(engine2.options_schema()["type"], "object")
        self.assertTrue(engine2.options_schema()["additionalProperties"])

    def test_health_ok_bad_status_and_unreachable_never_raises(self) -> None:
        self.assertTrue(self.engine.health()["ok"])
        self.assertIn("fake vendor ready", self.engine.health()["detail"])

        self.vendor.health = {"status": 503, "body": {"ok": False}}
        engine = HttpVendorEngine(self.vendor.base_url, health_timeout_sec=1.0)
        bad = engine.health()
        self.assertFalse(bad["ok"])
        self.assertTrue(bad["reachable"])
        self.assertIn("503", bad["detail"])

        self.vendor.health = {"status": 200, "body": "plain ok", "content_type": "text/plain"}
        engine2 = HttpVendorEngine(self.vendor.base_url, health_timeout_sec=1.0)
        self.assertTrue(engine2.health()["ok"])

        dead = HttpVendorEngine(unused_base_url(), health_timeout_sec=0.5)
        unreachable = dead.health()
        self.assertFalse(unreachable["ok"])
        self.assertFalse(unreachable["reachable"])

    def test_synthesize_posts_neutral_contract_with_bearer_token(self) -> None:
        engine = HttpVendorEngine(self.vendor.base_url, api_key=SECRET_KEY, timeout_sec=2.0)
        wav = engine.synthesize(SynthesisRequest(text=" 안녕하세요 ", style="", options={"speed": 1.25}))
        self.assertEqual(wav, self.vendor.synthesize["body"])
        posts = self.vendor.posts()
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["body"], {"text": "안녕하세요", "style": "neutral", "options": {"speed": 1.25}})
        self.assertEqual(posts[0]["headers"].get("Authorization"), f"Bearer {SECRET_KEY}")
        self.assertEqual(read_wav(wav)["width"], 2)

    def test_the_vendor_gets_the_korean_reading(self) -> None:
        self.engine.synthesize(SynthesisRequest(text="새 GPU는 12만 8천 원", style="neutral"))
        self.assertEqual(self.vendor.posts()[0]["body"]["text"], "새 지피유는 십이만 팔천 원")

    def test_the_length_limit_counts_what_is_sent(self) -> None:
        text = "2026년 " * 20  # 보낸 글은 120자 안이지만 읽는 대로 풀면 넘는다
        self.assertLessEqual(len(text), 120)
        with self.assertRaises(EngineInputError) as caught:
            self.engine.synthesize(SynthesisRequest(text=text, style="neutral"))
        self.assertIn("한글로 풀면", str(caught.exception))
        self.assertEqual(self.vendor.posts(), [])

    def test_synthesize_without_api_key_sends_no_authorization_header(self) -> None:
        self.engine.synthesize(SynthesisRequest(text="안녕하세요", style="bright", options={}))
        post = self.vendor.posts()[-1]
        self.assertNotIn("Authorization", post["headers"])
        self.assertEqual(post["body"]["style"], "bright")
        self.assertEqual(post["body"]["options"], {"speed": 1.0})

    def test_style_and_input_validation_happen_before_network(self) -> None:
        with self.assertRaises(EngineInputError) as unknown_style:
            self.engine.synthesize(SynthesisRequest(text="안녕하세요", style="angry"))
        self.assertIn("neutral", str(unknown_style.exception))
        with self.assertRaises(EngineInputError):
            self.engine.synthesize(SynthesisRequest(text="   ", style="neutral"))
        with self.assertRaises(EngineInputError) as too_long:
            self.engine.synthesize(SynthesisRequest(text="가" * 121, style="neutral"))
        self.assertIn("120", str(too_long.exception))
        with self.assertRaises(EngineInputError) as unknown_option:
            self.engine.synthesize(SynthesisRequest(text="안녕하세요", style="neutral", options={"temperature": 1}))
        self.assertIn("temperature", str(unknown_option.exception))
        with self.assertRaises(EngineInputError):
            self.engine.synthesize(SynthesisRequest(text="안녕하세요", style="neutral", options={"speed": 9.0}))
        self.assertEqual(self.vendor.posts(), [])

    def test_vendor_400_maps_to_input_error_and_401_500_to_http_upstream(self) -> None:
        self.vendor.synthesize = {"status": 400, "body": {"error": "text rejected"}}
        with self.assertRaises(EngineInputError) as bad:
            self.engine.synthesize(SynthesisRequest(text="안녕하세요", style="neutral"))
        self.assertIn("400", str(bad.exception))
        self.assertIn("text rejected", str(bad.exception))

        for status in (401, 403, 404, 429, 500, 503):
            with self.subTest(status=status):
                self.vendor.synthesize = {"status": status, "body": {"error": f"fail {status}"}}
                with self.assertRaises(EngineUpstreamError) as upstream:
                    self.engine.synthesize(SynthesisRequest(text="안녕하세요", style="neutral"))
                self.assertEqual(upstream.exception.kind, "http")
                self.assertIn(str(status), str(upstream.exception))

    def test_timeout_and_unreachable_map_to_upstream_kinds(self) -> None:
        self.vendor.delay = 0.6
        engine = HttpVendorEngine(self.vendor.base_url, timeout_sec=0.15)
        started = time.monotonic()
        with self.assertRaises(EngineUpstreamError) as timeout:
            engine.synthesize(SynthesisRequest(text="안녕하세요", style="neutral"))
        self.assertEqual(timeout.exception.kind, "timeout")
        self.assertLess(time.monotonic() - started, 2.0)

        dead = HttpVendorEngine(unused_base_url(), timeout_sec=0.5)
        with self.assertRaises(EngineUpstreamError) as unavailable:
            dead.synthesize(SynthesisRequest(text="안녕하세요", style="neutral"))
        self.assertEqual(unavailable.exception.kind, "unavailable")

    def test_invalid_audio_empty_and_silence_are_audio_errors(self) -> None:
        for body in (b"not a wav file", b"", make_wav(0.2, silent=True)):
            with self.subTest(size=len(body)):
                self.vendor.synthesize = {"status": 200, "body": body, "content_type": "audio/wav"}
                with self.assertRaises(EngineUpstreamError) as audio:
                    self.engine.synthesize(SynthesisRequest(text="안녕하세요", style="neutral"))
                self.assertEqual(audio.exception.kind, "audio")

    def test_redirect_is_not_followed(self) -> None:
        self.vendor.synthesize = {
            "status": 302,
            "body": b"",
            "headers": {"Location": f"{self.vendor.base_url}/redirected"},
        }
        with self.assertRaises(EngineUpstreamError) as redirect:
            self.engine.synthesize(SynthesisRequest(text="안녕하세요", style="neutral"))
        self.assertEqual(redirect.exception.kind, "http")
        self.assertIn("302", str(redirect.exception))
        self.assertFalse(any(item["path"] == "/redirected" for item in self.vendor.requests))

    def test_api_key_never_leaks_in_errors_health_capabilities_or_describe(self) -> None:
        self.vendor.health = {"status": 200, "body": {"ok": False, "detail": f"bad key {SECRET_KEY}"}}
        self.vendor.capabilities = {
            "status": 200,
            "body": {
                "display_name": f"Vendor {SECRET_KEY}",
                "description": f"uses {SECRET_KEY}",
                "styles": [f"style-{SECRET_KEY}"[:32], "neutral"],
                "default_style": "neutral",
                "options_schema": {
                    "type": "object",
                    "additionalProperties": True,
                    "properties": {"speed": {"type": "number", "description": f"key {SECRET_KEY}"}},
                },
            },
        }
        self.vendor.synthesize = {"status": 401, "body": {"error": f"invalid token {SECRET_KEY}"}}
        engine = HttpVendorEngine(self.vendor.base_url, api_key=SECRET_KEY, timeout_sec=1.0)

        health = engine.health()
        caps = engine.capabilities()
        schema = engine.options_schema()
        describe = engine.describe()
        with self.assertRaises(EngineUpstreamError) as unauthorized:
            engine.synthesize(SynthesisRequest(text="안녕하세요", style="neutral"))
        self.vendor.synthesize = {"status": 500, "body": {"error": f"stack {SECRET_KEY}"}}
        with self.assertRaises(EngineUpstreamError) as server_error:
            engine.synthesize(SynthesisRequest(text="안녕하세요", style="neutral"))
        self.vendor.synthesize = {"status": 400, "body": {"error": f"bad text {SECRET_KEY}"}}
        with self.assertRaises(EngineInputError) as bad_input:
            engine.synthesize(SynthesisRequest(text="안녕하세요", style="neutral"))

        blobs = [
            json.dumps(health, ensure_ascii=False), json.dumps(caps, ensure_ascii=False),
            json.dumps(schema, ensure_ascii=False), json.dumps(describe, ensure_ascii=False),
            str(unauthorized.exception), str(server_error.exception), str(bad_input.exception), repr(engine),
        ]
        for blob in blobs:
            self.assertNotIn(SECRET_KEY, blob)
        self.assertIn("***", json.dumps(health, ensure_ascii=False))
        self.assertIn("***", json.dumps(caps, ensure_ascii=False))
        self.assertIn("***", str(server_error.exception))

    def test_controller_integration_maps_400_and_502(self) -> None:
        registry = EngineRegistry([HttpVendorEngine(self.vendor.base_url, timeout_sec=1.0)])
        server = make_server("127.0.0.1", 0, registry=registry)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(3)))
        client = Client(server.server_address[1])

        ok = client.post_json("/v1/synthesize", {"text": "안녕하세요", "style": "neutral", "options": {"speed": 1.0}})
        self.assertEqual(ok[0], 200)
        self.assertEqual(ok[1]["content-type"], "audio/wav")
        self.assertEqual(ok[1]["x-tts-engine"], "http-vendor")
        self.assertEqual(ok[2], self.vendor.synthesize["body"])

        bad_input = client.post_json("/v1/synthesize", {"text": "안녕하세요", "options": {"nope": 1}})
        self.assertEqual(bad_input[0], 400)
        self.assertEqual(json.loads(bad_input[2])["error"]["code"], "invalid_request")

        self.vendor.synthesize = {"status": 400, "body": {"error": "rejected"}}
        vendor_400 = client.post_json("/v1/synthesize", {"text": "안녕하세요"})
        self.assertEqual(vendor_400[0], 400)
        self.assertEqual(json.loads(vendor_400[2])["error"]["code"], "invalid_request")

        self.vendor.synthesize = {"status": 500, "body": {"error": "boom"}}
        vendor_500 = client.post_json("/v1/synthesize", {"text": "안녕하세요"})
        self.assertEqual(vendor_500[0], 502)
        self.assertEqual(json.loads(vendor_500[2])["error"]["code"], "engine_error")

        engines = client.json("/api/engines")
        self.assertEqual([item["engine_id"] for item in engines["engines"]], ["http-vendor"])
        health = client.json("/healthz")
        self.assertEqual(health["engines"]["http-vendor"]["ok"], True)


# --- TTS_BACKEND 레지스트리 -----------------------------------------------------------------


class RegistryBackendTests(unittest.TestCase):
    def env(self, **values: str):
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        for key in list(os.environ):
            if key.startswith("TTS_"):
                os.environ.pop(key)
        os.environ.update(values)
        return patcher

    def test_normalize_backend_defaults_aliases_and_invalid(self) -> None:
        self.env()
        self.assertEqual(normalize_backend(), "all")
        self.assertEqual(normalize_backend(""), "all")
        self.assertEqual(normalize_backend(" MOCK "), "mock")
        self.assertEqual(normalize_backend("http_vendor"), "http-vendor")
        self.assertEqual(normalize_backend("vendor"), "http-vendor")
        self.assertEqual(normalize_backend("GPT-SoVITS"), "gpt-sovits")
        self.assertEqual(normalize_backend("all"), "all")
        with self.assertRaises(ValueError) as invalid:
            normalize_backend("cosyvoice")
        self.assertIn("http-vendor", str(invalid.exception))

    def test_env_backend_selects_engines_and_default_stays_legacy(self) -> None:
        self.env(TTS_BACKEND="mock")
        self.assertEqual(build_registry().ids(), ["mock"])
        with self.assertRaises(ValueError):
            build_registry(include_mock=False)

        self.env(TTS_BACKEND="http-vendor", TTS_VENDOR_BASE_URL="http://127.0.0.1:8081", TTS_VENDOR_ID="my-vendor")
        registry = build_registry()
        self.assertEqual(registry.ids(), ["my-vendor"])
        self.assertIsInstance(registry.get("my-vendor"), HttpVendorEngine)

        self.env(TTS_BACKEND="http-vendor")
        with self.assertRaises(ValueError) as missing:
            build_registry()
        self.assertIn("TTS_VENDOR_BASE_URL", str(missing.exception))

        self.env()
        self.assertEqual(build_registry(refs_dir=ROOT / "data" / "definitely-missing-refs").ids(), ["mock", "gpt_sovits"])
        self.assertEqual(build_registry(backend="gpt-sovits", refs_dir=ROOT / "data" / "definitely-missing-refs").ids(), ["gpt_sovits"])
        self.assertEqual(
            build_registry(backend="all", include_mock=False, refs_dir=ROOT / "data" / "definitely-missing-refs").ids(),
            ["gpt_sovits"],
        )
        with self.assertRaises(ValueError):
            build_registry(backend="nope")


class NoGptSovitsImportTests(unittest.TestCase):
    """mock 과 http-vendor 는 GPT-SoVITS 코드를 아예 import 하지 않아야 한다(새 프로세스로 확인)."""

    def run_python(self, code: str, **env_values: str) -> subprocess.CompletedProcess:
        env = {key: value for key, value in os.environ.items() if not key.startswith("TTS_")}
        env.update({"PYTHONPATH": str(ROOT), "PYTHONIOENCODING": "utf-8"})
        env.update(env_values)
        return subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", env=env, timeout=60
        )

    CODE = (
        "import sys\n"
        "from engines.registry import build_registry\n"
        "reg = build_registry()\n"
        "leaked = sorted(m for m in sys.modules if m == 'engines.gpt_sovits' or m.startswith('engines.gpt_sovits.'))\n"
        "print('IDS=' + ','.join(reg.ids()))\n"
        "print('LEAKED=' + ','.join(leaked))\n"
    )

    def test_mock_and_http_vendor_never_import_gpt_sovits(self) -> None:
        cases = [
            ({"TTS_BACKEND": "mock"}, "mock"),
            ({
                "TTS_BACKEND": "http-vendor",
                "TTS_VENDOR_BASE_URL": "http://127.0.0.1:9",
                "TTS_VENDOR_ID": "vendor-x",
            }, "vendor-x"),
        ]
        for env_values, expected_ids in cases:
            with self.subTest(backend=env_values["TTS_BACKEND"]):
                proc = self.run_python(self.CODE, **env_values)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                lines = dict(line.split("=", 1) for line in proc.stdout.strip().splitlines())
                self.assertEqual(lines["IDS"], expected_ids)
                self.assertEqual(lines["LEAKED"], "")

    def test_serve_standalone_imports_only_configured_backend(self) -> None:
        code = (
            "import sys\n"
            "sys.path.insert(0, %r)\n"
            "import serve_standalone\n"
            "from engines.registry import build_registry\n"
            "mode = serve_standalone.standalone_backend()\n"
            "reg = build_registry(backend=mode)\n"
            "leaked = sorted(m for m in sys.modules if m == 'engines.gpt_sovits' or m.startswith('engines.gpt_sovits.'))\n"
            "print('MODE=' + mode)\n"
            "print('IDS=' + ','.join(reg.ids()))\n"
            "print('LEAKED=' + ','.join(leaked))\n"
        ) % str(SCRIPTS)
        for env_values, expected_mode, expected_ids in (
            ({}, "mock", "mock"),
            ({"TTS_BACKEND": "http-vendor", "TTS_VENDOR_BASE_URL": "http://127.0.0.1:9"}, "http-vendor", "http-vendor"),
        ):
            with self.subTest(mode=expected_mode):
                proc = self.run_python(code, **env_values)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                lines = dict(line.split("=", 1) for line in proc.stdout.strip().splitlines())
                self.assertEqual(lines["MODE"], expected_mode)
                self.assertEqual(lines["IDS"], expected_ids)
                self.assertEqual(lines["LEAKED"], "")

    def test_controller_make_server_with_mock_backend_never_imports_gpt_sovits(self) -> None:
        code = (
            "import sys\n"
            "from controller.app import make_server\n"
            "server = make_server('127.0.0.1', 0)\n"
            "server.server_close()\n"
            "leaked = sorted(m for m in sys.modules if m == 'engines.gpt_sovits' or m.startswith('engines.gpt_sovits.'))\n"
            "print('LEAKED=' + ','.join(leaked))\n"
        )
        proc = self.run_python(code, TTS_BACKEND="mock")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("LEAKED=\n", proc.stdout + "\n")


# --- 독립 UI 서버 ---------------------------------------------------------------------------


class StandaloneServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.vendor: FakeVendor | None = None

    def tearDown(self) -> None:
        if self.vendor is not None:
            self.vendor.close()
            self.vendor = None

    def start(self, registry: EngineRegistry | None = None, token: str | None = None) -> tuple[Client, int, Path]:
        temp = tempfile.TemporaryDirectory(prefix="standalone-ui-")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        server = serve_standalone.make_standalone_server(
            "127.0.0.1", 0, registry=registry or EngineRegistry([MockEngine()]), token=token, root=root
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(3)))
        port = server.server_address[1]
        return Client(port, token=token), port, root

    def test_commercial_controller_does_not_log_bff_token(self):
        output = io.StringIO()
        with mock.patch.dict(os.environ, TTS_COMMERCIAL_ONLY="true", TTS_CONTROLLER_TOKEN=SECRET_KEY), \
             mock.patch.object(serve_standalone, "make_standalone_server") as factory, \
             contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            factory.return_value.server_address = ("127.0.0.1", 9880)
            self.assertEqual(serve_standalone.main(["--backend", "mock"]), 0)
        self.assertNotIn(SECRET_KEY, output.getvalue())

    def test_load_or_create_token_persists_and_is_reused(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "data" / "standalone" / "token"
            first = serve_standalone.load_or_create_token(path)
            second = serve_standalone.load_or_create_token(path)
            self.assertGreaterEqual(len(first), 32)
            self.assertEqual(first, second)
            self.assertEqual(path.read_text(encoding="utf-8").strip(), first)
            if os.name == "posix":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_standalone_backend_defaults_and_restrictions(self) -> None:
        with mock.patch.dict(os.environ):
            os.environ.pop("TTS_BACKEND", None)
            self.assertEqual(serve_standalone.standalone_backend(), "mock")
            self.assertEqual(serve_standalone.standalone_backend("mock"), "mock")
            self.assertEqual(serve_standalone.standalone_backend("http-vendor"), "http-vendor")
            for bad in ("gpt-sovits", "all"):
                with self.assertRaises(ValueError):
                    serve_standalone.standalone_backend(bad)
            os.environ["TTS_BACKEND"] = "all"
            with self.assertRaises(ValueError):
                serve_standalone.standalone_backend()

    def test_make_standalone_server_refuses_non_loopback_without_token(self) -> None:
        with self.assertRaises(ValueError):
            serve_standalone.make_standalone_server("0.0.0.0", 0, registry=EngineRegistry([MockEngine()]), token=None)
        with tempfile.TemporaryDirectory() as folder:
            server = serve_standalone.make_standalone_server(
                "0.0.0.0", 0, registry=EngineRegistry([MockEngine()]), token="t" * 32, root=folder
            )
            try:
                self.assertEqual(server.server_address[0], "0.0.0.0")
            finally:
                server.server_close()

    def test_ui_health_engines_synthesize_and_presets(self) -> None:
        client, _, root = self.start()

        status, headers, page = client.get("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["content-type"])
        html = page.decode("utf-8")
        self.assertIn("engineConsole.mount({ embedded: true })", html)
        self.assertIn('id="synthBtn"', html)
        self.assertIn('id="optionsForm"', html)
        self.assertNotIn("https://", html)

        for static_path, kind in (
            ("/studio/engine-console.js", "javascript"),
            ("/studio/session.js", "javascript"),
            ("/studio/ui-state.js", "javascript"),
        ):
            st, hd, body = client.get(static_path)
            self.assertEqual(st, 200, static_path)
            self.assertIn(kind, hd["content-type"])
            self.assertGreater(len(body), 100)

        st, hd, _ = client.get("/favicon.ico")
        self.assertEqual(st, 200)

        for health_path in ("/health", "/healthz"):
            status, _, body = client.get(health_path)
            self.assertEqual(status, 200, health_path)
            payload = json.loads(body)
            self.assertEqual(payload["service"], "korean-tts-kit-standalone")
            self.assertEqual(payload["mode"], "standalone")
            self.assertEqual(payload["status"], "ok")
            self.assertTrue(payload["engines"]["mock"]["ok"])

        engines = client.json("/api/engines")
        self.assertEqual(engines["default_engine"], "mock")
        self.assertEqual([item["engine_id"] for item in engines["engines"]], ["mock"])
        self.assertIn("options_schema", engines["engines"][0])
        health = client.json("/api/engines/health")
        self.assertTrue(health["engines"]["mock"]["ok"])

        status, headers, wav = client.post_json("/v1/synthesize", {
            "text": "안녕하세요. 독립 서버 시험입니다.", "style": "bright", "engine": "mock",
            "options": {"duration_sec": 0.3, "frequency": 440},
        })
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "audio/wav")
        self.assertEqual(headers["x-tts-engine"], "mock")
        self.assertEqual(wav[:4], b"RIFF")
        info = read_wav(wav)
        self.assertEqual(info["width"], 2)
        self.assertAlmostEqual(info["seconds"], 0.3, places=2)

        bad = client.post_json("/v1/synthesize", {"text": "안녕하세요", "options": {"unknown": 1}})
        self.assertEqual(bad[0], 400)
        self.assertEqual(json.loads(bad[2])["error"]["code"], "invalid_request")

        self.assertEqual(client.json("/api/engines/presets"), {"presets": {}})
        saved = client.post_json("/api/engines/presets", {
            "engine_id": "mock", "options": {"frequency": 660, "duration_sec": 0.5},
        })
        self.assertEqual(saved[0], 200)
        body = json.loads(saved[2])
        self.assertEqual(body["engine_id"], "mock")
        self.assertEqual(body["options"]["frequency"], 660)
        self.assertEqual(body["options"]["tone"], "sine")  # 기본값이 채워진다
        presets = client.json("/api/engines/presets")["presets"]
        self.assertEqual(presets["mock"]["frequency"], 660)
        preset_file = root / "data" / "standalone" / "engine-presets.json"
        self.assertTrue(preset_file.is_file())
        self.assertEqual(json.loads(preset_file.read_text(encoding="utf-8"))["presets"]["mock"]["duration_sec"], 0.5)

        bad_preset = client.post_json("/api/engines/presets", {"engine_id": "mock", "options": {"unknown": 1}})
        self.assertEqual(bad_preset[0], 400)
        missing_engine = client.post_json("/api/engines/presets", {"engine_id": "missing", "options": {}})
        self.assertEqual(missing_engine[0], 404)
        unknown_field = client.post_json("/api/engines/presets", {"engine_id": "mock", "options": {}, "x": 1})
        self.assertEqual(unknown_field[0], 400)
        not_json = client.post_json("/api/engines/presets", b"not-json")
        self.assertEqual(not_json[0], 400)

        self.assertEqual(client.get("/nope")[0], 404)
        self.assertEqual(client.post_json("/api/engines", {})[0], 405)
        self.assertEqual(client.get("/v1/synthesize")[0], 405)

    def test_token_auth_when_configured(self) -> None:
        token = "standalone-token-1234567890"
        client, _, _ = self.start(token=token)
        self.assertEqual(client.get("/")[0], 200)
        self.assertEqual(client.get("/health")[0], 200)

        anonymous = Client(client.port)
        self.assertEqual(anonymous.get("/api/engines")[0], 401)
        self.assertEqual(anonymous.get("/api/engines/health")[0], 401)
        self.assertEqual(anonymous.get("/api/engines/presets")[0], 401)
        self.assertEqual(anonymous.post_json("/v1/synthesize", {"text": "안녕하세요"})[0], 401)
        self.assertEqual(anonymous.post_json("/api/engines/presets", {"engine_id": "mock", "options": {}})[0], 401)
        wrong = Client(client.port, token="wrong-token-1234567890")
        self.assertEqual(wrong.get("/api/engines")[0], 401)

        self.assertEqual(client.get("/api/engines")[0], 200)
        status, _, wav = client.post_json("/v1/synthesize", {"text": "안녕하세요", "options": {"duration_sec": 0.2}})
        self.assertEqual(status, 200)
        self.assertEqual(wav[:4], b"RIFF")
        self.assertEqual(client.post_json("/api/engines/presets", {"engine_id": "mock", "options": {}})[0], 200)

    def test_http_vendor_engine_end_to_end_through_standalone_server(self) -> None:
        self.vendor = FakeVendor()
        engine = HttpVendorEngine.from_env({
            "TTS_VENDOR_BASE_URL": self.vendor.base_url,
            "TTS_VENDOR_API_KEY": SECRET_KEY,
            "TTS_VENDOR_ID": "fake-vendor",
            "TTS_VENDOR_TIMEOUT_SEC": "2",
        })
        client, _, _ = self.start(registry=EngineRegistry([engine]))

        engines = client.json("/api/engines")
        self.assertEqual([item["engine_id"] for item in engines["engines"]], ["fake-vendor"])
        self.assertEqual(engines["engines"][0]["capabilities"]["styles"], ["neutral", "bright"])
        health = client.json("/health")
        self.assertTrue(health["engines"]["fake-vendor"]["ok"])

        status, headers, wav = client.post_json("/v1/synthesize", {
            "text": "안녕하세요", "style": "bright", "engine": "fake-vendor", "options": {"speed": 1.5},
        })
        self.assertEqual(status, 200)
        self.assertEqual(headers["x-tts-engine"], "fake-vendor")
        self.assertEqual(wav, self.vendor.synthesize["body"])
        post = self.vendor.posts()[-1]
        self.assertEqual(post["headers"].get("Authorization"), f"Bearer {SECRET_KEY}")
        self.assertEqual(post["body"], {"text": "안녕하세요", "style": "bright", "options": {"speed": 1.5}})

        self.vendor.synthesize = {"status": 500, "body": {"error": f"boom {SECRET_KEY}"}}
        failed = client.post_json("/v1/synthesize", {"text": "안녕하세요", "engine": "fake-vendor"})
        self.assertEqual(failed[0], 502)
        self.assertNotIn(SECRET_KEY, failed[2].decode("utf-8"))

        # 토큰이 응답·헬스 어디에도 평문으로 나오지 않는다
        for path in ("/api/engines", "/health"):
            _, _, body = client.get(path)
            self.assertNotIn(SECRET_KEY, body.decode("utf-8"))

    def test_cli_dry_run_and_no_gpt_sovits_import(self) -> None:
        env = {key: value for key, value in os.environ.items() if not key.startswith("TTS_")}
        env.update({"TTS_BACKEND": "mock", "PYTHONIOENCODING": "utf-8"})
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "serve_standalone.py"), "--dry-run"],
            capture_output=True, text=True, encoding="utf-8", env=env, timeout=60, cwd=str(ROOT),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["backend"], "mock")
        self.assertEqual(payload["engines"], ["mock"])
        self.assertEqual(payload["port"], 9880)

        no_token = subprocess.run(
            [sys.executable, str(SCRIPTS / "serve_standalone.py"), "--host", "0.0.0.0", "--port", "0", "--dry-run"],
            capture_output=True, text=True, encoding="utf-8", env=env, timeout=60, cwd=str(ROOT),
        )
        self.assertEqual(no_token.returncode, 0, no_token.stderr)

    def test_standalone_html_static_checks(self) -> None:
        self.assertTrue(STANDALONE_HTML.is_file())
        html = STANDALONE_HTML.read_text(encoding="utf-8")
        for forbidden in ("https://", "http://cdn", "cdn.", "unpkg", "jsdelivr", "googleapis", 'type="module"'):
            self.assertNotIn(forbidden, html, f"standalone.html 에 외부 의존이 있다: {forbidden}")
        for element_id in (
            "loadBtn", "connectionHint", "healthList", "gatewayHealth", "engineCard", "engineSelect",
            "styleSelect", "engineMeta", "optionsCard", "optionsForm", "savePresetBtn", "synthCard",
            "textInput", "synthBtn", "status", "audioPlayer", "requestPreview", "errorBox",
        ):
            self.assertIn(f'id="{element_id}"', html, f"standalone.html 에 빠진 요소: {element_id}")
        for generic in ("gpt_sovits", "mock", "api_v2", "temperature", "top_k", "ref_audio_path"):
            self.assertNotIn(generic, html, f"standalone.html 이 엔진 고유 정보를 안다: {generic}")
        self.assertIn('<script src="/studio/session.js"></script>', html)
        self.assertIn('<script src="/studio/engine-console.js"></script>', html)


if __name__ == "__main__":
    unittest.main()
