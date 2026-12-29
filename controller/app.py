#!/usr/bin/env python3
"""3계층 경계의 바깥 — 극히 얇은 외부 HTTP 컨트롤러 (표준 라이브러리만).

  GET  /healthz        엔진 상태 포함. 인증 없이 본다
  GET  /api/engines    등록된 엔진의 license + capabilities + options_schema (UI 동적 폼의 유일한 입력)
  POST /v1/synthesize  {"text","style","engine","options"} -> audio/wav

인증: 환경변수 TTS_CONTROLLER_TOKEN 이 비어 있지 않을 때만 Authorization: Bearer 를 검사한다.
      토큰이 없으면 루프백 바인딩에서만 켤 수 있고 경고를 낸다.

오류 응답은 모두 {"error": {"code": "...", "message": "...", "details": [...]}} JSON 이다.
  400 잘못된 요청·옵션   401 토큰 불일치   404 모르는 엔진·경로
  405 메서드 불일치       413 본문이 너무 큼   502 엔진 장애

사용 예:
  TTS_CONTROLLER_TOKEN=... python3 -m controller.app --host 127.0.0.1 --port 8000 \\
      --gpt-sovits-url http://127.0.0.1:9880 --refs-dir data/refs

종료 코드: 0 정상, 2 사용법·설정 오류
"""

from __future__ import annotations

import argparse
import contextlib
import hmac
import io
import json
import math
import os
import re
import shutil
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from engines.base import EngineError, EngineInputError, EngineReferenceError, SynthesisRequest
from engines.registry import EngineRegistry, build_registry

ROOT = Path(__file__).resolve().parent.parent
SERVICE_NAME = "korean-tts-kit-controller"
SERVICE_VERSION = 1
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
MAX_BODY_BYTES = 512 * 1024
LOOPBACK_HOSTS = ("127.0.0.1", "localhost")
LOCAL_ORIGIN_RE = re.compile(r"^https?://(localhost|127\.0\.0\.1)(:\d{1,5})?$")
ALLOWED_REQUEST_KEYS = {"text", "style", "engine", "options"}


class RequestError(Exception):
    """HTTP 요청 처리 실패. 상태 코드와 JSON 오류 본문으로 바꾼다."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        details: list[str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = list(details) if details else []
        self.headers = dict(headers) if headers else {}


def ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError, OSError):
            pass


def allowed_cors_origin(origin: str | None) -> str | None:
    """localhost / 127.0.0.1 오리진만 그대로 돌려준다. `*` 는 절대 돌려주지 않는다."""
    if not isinstance(origin, str):
        return None
    origin = origin.strip()
    return origin if LOCAL_ORIGIN_RE.match(origin) else None


def commercial_only() -> bool:
    return os.getenv("TTS_COMMERCIAL_ONLY", "").strip().lower() in {"true", "1", "yes", "on"}


class Controller:
    """레지스트리와 선택적 토큰을 들고 있는 얇은 상태."""

    def __init__(
        self,
        registry: EngineRegistry,
        token: str | None = None,
        default_engine: str | None = None,
        gateway_status: Any = None,
    ) -> None:
        self.registry = registry
        self.token = (token or "").strip() or None
        self.default_engine = default_engine or registry.default_engine_id()
        # 9880 통합 서버에 임베드될 때 게이트웨이 상태({status, revision, prod})를 읽는 콜백.
        # 단독 컨트롤러(8000)에는 없다.
        self.gateway_status = gateway_status if callable(gateway_status) else None


# --- HTTP 껍데기 없는 핵심 ---------------------------------------------------------------------
# 9880 통합 서버(tts_gateway.py)는 같은 프로세스 안에서 아래 함수를 직접 부른다.
# 단독 컨트롤러(controller/app.py)는 ControllerHandler 가 이 함수들을 HTTP 로 감싼다.


def clean_path(path: str) -> str:
    """질의 문자열을 떼고 경로 순회를 막는다."""
    raw = path or ""
    cleaned = raw.split("?", 1)[0]
    if ".." in cleaned or "\\" in cleaned:
        raise RequestError(400, "bad_path", "허용하지 않는 경로다.")
    lowered = cleaned.lower()
    if "%2e" in lowered or "%2f" in lowered or "%5c" in lowered or "\x00" in cleaned:
        raise RequestError(400, "bad_path", "허용하지 않는 경로다.")
    return cleaned


def core_get(controller: Controller, path: str) -> tuple[int, dict[str, Any], dict[str, str]]:
    """GET 라우트의 HTTP 비의존 핵심. (상태, JSON 본문, 추가 헤더)를 돌려준다. 오류는 RequestError."""
    path = clean_path(path)
    if path == "/healthz":
        engines = controller.registry.health()
        all_ok = all(item.get("ok") for item in engines.values())
        return 200, {
            "ok": True,
            "service": SERVICE_NAME,
            "version": SERVICE_VERSION,
            "status": "ok" if all_ok else "degraded",
            "engines": engines,
        }, {}
    if path == "/api/engines":
        return 200, {
            "service": SERVICE_NAME,
            "version": SERVICE_VERSION,
            "default_engine": controller.default_engine,
            "engines": controller.registry.catalog(),
        }, {}
    if path == "/api/engines/health":
        engines = controller.registry.health()
        all_ok = all(item.get("ok") for item in engines.values())
        gateway = controller.gateway_status() if controller.gateway_status else None
        return 200, {
            "service": SERVICE_NAME,
            "version": SERVICE_VERSION,
            "status": "ok" if all_ok else "degraded",
            "engines": engines,
            "gateway": gateway,
        }, {}
    if path == "/v1/synthesize":
        raise RequestError(405, "method_not_allowed", "POST 로 보낸다.")
    raise RequestError(404, "not_found", "없는 주소다.")


def core_post(controller: Controller, path: str, body: bytes) -> tuple[int, bytes, str, dict[str, str]]:
    """POST 라우트의 HTTP 비의존 핵심. (상태, 본문 바이트, Content-Type, 추가 헤더)."""
    path = clean_path(path)
    if path == "/api/engines":
        raise RequestError(405, "method_not_allowed", "GET 으로 읽는다.")
    if path != "/v1/synthesize":
        raise RequestError(404, "not_found", "없는 주소다.")
    wav, engine_id = synthesize(controller, body)
    return 200, wav, "audio/wav", {"X-TTS-Engine": engine_id}


def synthesize(controller: Controller, body: bytes) -> tuple[bytes, str]:
    """POST /v1/synthesize 본문 -> (WAV, engine_id). 오류는 RequestError."""
    try:
        fields = json.loads(body.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RequestError(400, "invalid_json", f"본문이 JSON 이 아니다: {exc}") from exc
    if not isinstance(fields, dict):
        raise RequestError(400, "invalid_body", "본문은 JSON 객체여야 한다.")

    unknown = sorted(set(fields) - ALLOWED_REQUEST_KEYS)
    if unknown:
        raise RequestError(
            400,
            "unknown_field",
            f"알 수 없는 요청 항목이다: {', '.join(unknown)}. "
            "받는 항목은 text, style, engine, options 뿐이고 엔진 옵션은 options 안에 넣는다.",
        )

    text = fields.get("text")
    if not isinstance(text, str) or not text.strip():
        raise RequestError(
            400, "invalid_text", "읽을 글이 없다(text 는 비어 있지 않은 문자열이어야 한다)."
        )

    style = fields.get("style", "")
    if style is None:
        style = ""
    if not isinstance(style, str):
        raise RequestError(400, "invalid_style", "style 은 문자열이어야 한다.")

    options = fields.get("options", {})
    if options is None:
        options = {}
    if not isinstance(options, dict):
        raise RequestError(400, "invalid_options", "options 는 JSON 객체여야 한다.")

    engine_id = fields.get("engine")
    if engine_id is None or engine_id == "":
        engine_id = controller.default_engine
    if not isinstance(engine_id, str):
        raise RequestError(400, "invalid_engine", "engine 은 문자열이어야 한다.")

    engine = controller.registry.find(engine_id or "")
    if engine is None:
        available = ", ".join(controller.registry.ids()) or "(없음)"
        raise RequestError(
            404, "engine_not_found", f"등록되지 않은 엔진이다: '{engine_id}'. 등록된 엔진: {available}"
        )

    # Check before option validation, which can query an upstream vendor.
    if commercial_only() and engine.license.commercial_use != "allow":
        raise RequestError(403, "commercial_use_denied", "상업 이용이 승인되지 않은 엔진이다.")

    try:
        validated = engine.validate_options(options)
        wav = engine.synthesize(SynthesisRequest(text=text, style=style.strip(), options=validated))
    except EngineReferenceError as exc:
        raise RequestError(409, "reference_missing", str(exc), exc.details) from exc
    except EngineInputError as exc:
        raise RequestError(400, "invalid_request", str(exc), exc.details) from exc
    except EngineError as exc:
        if exc.kind == "paused":
            raise RequestError(503, "engine_paused", str(exc), headers={"Retry-After": "60"}) from exc
        raise RequestError(502, "engine_error", str(exc), [f"kind={exc.kind}"]) from exc

    if not isinstance(wav, (bytes, bytearray)) or not wav:
        raise RequestError(502, "engine_error", "엔진이 빈 소리를 돌려줬다.")
    return bytes(wav), engine.engine_id


class ControllerHandler(BaseHTTPRequestHandler):
    server_version = f"{SERVICE_NAME}/{SERVICE_VERSION}"
    sys_version = ""

    # --- 공통 ---------------------------------------------------------------------------

    def version_string(self) -> str:
        return f"{SERVICE_NAME}/{SERVICE_VERSION}"

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        if getattr(self.server, "quiet", True):
            return
        super().log_message(fmt, *args)

    @property
    def controller(self) -> Controller:
        return self.server.controller  # type: ignore[attr-defined]

    def _path(self) -> str:
        raw = self.path or ""
        path = raw.split("?", 1)[0]
        if ".." in path or "\\" in path:
            raise RequestError(400, "bad_path", "허용하지 않는 경로다.")
        lowered = path.lower()
        if "%2e" in lowered or "%2f" in lowered or "%5c" in lowered or "\x00" in path:
            raise RequestError(400, "bad_path", "허용하지 않는 경로다.")
        return path

    def _authorized(self) -> bool:
        token = self.controller.token
        if not token:
            return True
        given = self.headers.get("Authorization", "").encode("utf-8", errors="replace")
        return hmac.compare_digest(given, b"Bearer " + token.encode("utf-8"))

    def _require_auth(self) -> None:
        if not self._authorized():
            raise RequestError(
                401,
                "unauthorized",
                "Authorization: Bearer 토큰이 맞지 않는다.",
                headers={"WWW-Authenticate": "Bearer"},
            )

    def _cors_headers(self) -> dict[str, str]:
        origin = allowed_cors_origin(self.headers.get("Origin"))
        return {"Access-Control-Allow-Origin": origin} if origin else {}

    def _send(
        self,
        status: int,
        data: bytes,
        content_type: str,
        extra: dict[str, str] | None = None,
    ) -> None:
        headers = {
            "Content-Type": content_type,
            "Content-Length": str(len(data)),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Vary": "Origin",
            **self._cors_headers(),
            **(extra or {}),
        }
        with contextlib.suppress(OSError):  # 기다리다 끊은 손님
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            shutil.copyfileobj(io.BytesIO(data), self.wfile)

    def _send_json(self, status: int, payload: dict[str, Any], extra: dict[str, str] | None = None) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, data, "application/json; charset=utf-8", extra)

    def _send_audio(self, wav: bytes, engine_id: str) -> None:
        self._send(200, wav, "audio/wav", {"X-TTS-Engine": engine_id})

    def _send_error(self, exc: RequestError) -> None:
        error: dict[str, Any] = {"code": exc.code, "message": exc.message}
        if exc.details:
            error["details"] = exc.details
        self._send_json(exc.status, {"error": error}, exc.headers)

    def _run(self, action: Any) -> None:
        try:
            action()
        except RequestError as exc:
            self._send_error(exc)
        except Exception as exc:  # noqa: BLE001 - 서버가 요청 하나 때문에 죽지 않는다
            print(f"답하지 못했다: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            self._send_error(RequestError(500, "internal_error", "요청을 처리하지 못했다."))

    # --- GET ----------------------------------------------------------------------------

    def do_GET(self) -> None:  # noqa: N802
        self._run(self._get)

    def _get(self) -> None:
        path = self._path()
        if path not in ("/healthz", "/api/engines", "/api/engines/health", "/v1/synthesize"):
            raise RequestError(404, "not_found", "없는 주소다.")
        if path != "/healthz":
            self._require_auth()
        status, payload, extra = core_get(self.controller, path)
        self._send_json(status, payload, extra)

    # --- POST ---------------------------------------------------------------------------

    def do_POST(self) -> None:  # noqa: N802
        self._run(self._post)

    def _post(self) -> None:
        path = self._path()
        if path == "/api/engines":
            raise RequestError(405, "method_not_allowed", "GET 으로 읽는다.")
        if path != "/v1/synthesize":
            raise RequestError(404, "not_found", "없는 주소다.")
        self._require_auth()
        body = self._read_body()
        status, wav, content_type, extra = core_post(self.controller, path, body)
        self._send(status, wav, content_type, extra)

    def _read_body(self) -> bytes:
        header = self.headers.get("Content-Length")
        if header is None:
            raise RequestError(411, "content_length_required", "Content-Length 가 필요하다.")
        try:
            length = int(header)
        except ValueError as exc:
            raise RequestError(400, "invalid_content_length", "Content-Length 가 숫자가 아니다.") from exc
        if length < 0:
            raise RequestError(400, "invalid_content_length", "Content-Length 가 음수다.")
        if length > MAX_BODY_BYTES:
            raise RequestError(
                413, "payload_too_large", f"본문이 {MAX_BODY_BYTES // 1024}KB 를 넘는다."
            )
        return self.rfile.read(length) if length else b""

    # --- OPTIONS ------------------------------------------------------------------------

    def do_OPTIONS(self) -> None:  # noqa: N802
        headers = {
            "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type, Authorization",
            "Access-Control-Max-Age": "600",
        }
        origin = allowed_cors_origin(self.headers.get("Origin"))
        if origin:
            headers["Access-Control-Allow-Origin"] = origin
        with contextlib.suppress(OSError):
            self.send_response(204)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", "0")
            self.end_headers()

    # --- 그 외 메서드 --------------------------------------------------------------------

    def _method_not_allowed(self) -> None:
        self._send_error(RequestError(405, "method_not_allowed", "지원하지 않는 메서드다."))

    def do_PUT(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_DELETE(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_PATCH(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_HEAD(self) -> None:  # noqa: N802
        self._method_not_allowed()


def make_server(
    host: str = DEFAULT_HOST,
    port: int = 0,
    *,
    registry: EngineRegistry | None = None,
    token: str | None = None,
    default_engine: str | None = None,
    gateway_status: Any = None,
    quiet: bool = True,
) -> ThreadingHTTPServer:
    """테스트/임베드용 서버 팩토리. port=0 이면 OS 가 빈 포트를 고른다."""
    token = (token or "").strip() or None
    if host not in LOOPBACK_HOSTS and not token:
        raise ValueError("루프백이 아닌 주소에 바인딩하려면 TTS_CONTROLLER_TOKEN 이 필요하다.")
    engines = registry if registry is not None else build_registry(default_style="ref")
    server = ThreadingHTTPServer((host, port), ControllerHandler)
    server.daemon_threads = True  # type: ignore[attr-defined]
    server.controller = Controller(  # type: ignore[attr-defined]
        engines, token=token, default_engine=default_engine, gateway_status=gateway_status
    )
    server.quiet = quiet  # type: ignore[attr-defined]
    return server


def positive_seconds(value: str) -> float:
    try:
        seconds = float(value)
    except ValueError:
        seconds = math.nan
    if not (math.isfinite(seconds) and seconds > 0):
        raise argparse.ArgumentTypeError(
            f"0보다 큰 초여야 한다: {value!r} (옵션 또는 환경 변수 TTS_GPT_SOVITS_TIMEOUT_SEC)"
        )
    return seconds


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="controller/app.py",
        description="korean-tts-kit 3계층 경계 컨트롤러 (표준 라이브러리만)",
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"바인딩 주소(기본 {DEFAULT_HOST})")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"포트(기본 {DEFAULT_PORT}, 0=빈 포트)")
    parser.add_argument(
        "--gpt-sovits-url",
        default=os.environ.get("TTS_GPT_SOVITS_URL", "http://127.0.0.1:9880"),
        help="이미 켜진 GPT-SoVITS api_v2.py 주소",
    )
    parser.add_argument(
        "--gpt-sovits-timeout",
        type=positive_seconds,
        default=os.environ.get("TTS_GPT_SOVITS_TIMEOUT_SEC") or None,
        metavar="SEC",
        help="합성 한 번을 기다리는 최대 초(환경 변수 TTS_GPT_SOVITS_TIMEOUT_SEC, 기본 60)",
    )
    parser.add_argument(
        "--refs-dir",
        default=os.environ.get("TTS_REFS_DIR", str(ROOT / "data" / "eval")),
        help="참조 음성 폴더(<style>.wav + <style>.txt). 기본은 data/eval 이고 기본 style 은 ref 다",
    )
    parser.add_argument("--no-mock", action="store_true", help="MockEngine 을 등록하지 않는다")
    parser.add_argument("--quiet", action="store_true", help="요청 로그를 끈다")
    return parser


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2
    if not 0 <= args.port <= 65535:
        print("입력 오류: --port 는 0..65535 여야 한다.", file=sys.stderr)
        return 2

    token = os.environ.get("TTS_CONTROLLER_TOKEN", "").strip() or None
    if args.host not in LOOPBACK_HOSTS and not token:
        print(
            "입력 오류: 루프백이 아닌 주소에 바인딩하려면 TTS_CONTROLLER_TOKEN 을 설정해야 한다.",
            file=sys.stderr,
        )
        return 2
    if token is None:
        print(
            f"경고: TTS_CONTROLLER_TOKEN 이 설정되지 않아 인증 없이 {args.host} 에서만 받는다. "
            "외부에 열려면 16자 이상 토큰을 설정한다.",
            file=sys.stderr,
        )
    elif len(token) < 16:
        print("경고: TTS_CONTROLLER_TOKEN 이 16자 미만이다. 더 긴 토큰을 권한다.", file=sys.stderr)

    try:
        registry = build_registry(
            api_base=args.gpt_sovits_url,
            refs_dir=args.refs_dir,
            timeout_sec=args.gpt_sovits_timeout,
            include_mock=not args.no_mock,
            default_style="ref",
        )
        server = make_server(args.host, args.port, registry=registry, token=token, quiet=args.quiet)
    except (OSError, ValueError) as exc:
        print(f"컨트롤러를 열 수 없다: {exc}", file=sys.stderr)
        return 2

    host, port = server.server_address[:2]
    print(f"korean-tts-kit 컨트롤러: http://{host}:{port} (인증 {'필요' if token else '없음'})")
    print("  GET  /healthz · GET /api/engines · POST /v1/synthesize")
    print("Ctrl+C 로 끕니다.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n컨트롤러를 끈다.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
