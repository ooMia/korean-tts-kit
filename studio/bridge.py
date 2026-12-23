#!/usr/bin/env python3
"""korean-tts-kit 선형 파이프라인 스튜디오용 경량 HTTP 브리지 (선택 기능).

Python 3 표준 라이브러리 `http.server` 만 쓴다. Gradio·Starlette·FastAPI 없음.
PR #5 통합 진입점이나 Docker 컨테이너에서 studio/index.html 이 선택적으로 부를 수 있다.
기본 바인딩은 127.0.0.1 이며, HTTP 요청 본문의 명령을 **절대 실행하지 않는다**.
모든 엔드포인트는 읽기 전용(번들 검증, 드라이런 명령 계획, 상태 확인)이다.

엔드포인트:
  GET  /health               {ok, mode, gsv_api, bundle ...}
  GET  /api/plan             번들 검증 + 단계 3·4 드라이런 명령
  POST /api/validate-bundle  본문의 pipeline_bundle.json 검증
  POST /api/gsv/status       api_v2.py 도달성 확인 (루프백 주소만, 짧은 타임아웃, 예외 없음)

보안 규칙:
  - 기본 바인딩 127.0.0.1. 다른 호스트는 --allow-remote 를 명시해야 한다.
  - 정적 파일을 제공하지 않는다. 허용된 경로 외에는 404, '..'·'%2e'·'\\' 경로는 400.
  - CORS 는 http://localhost / http://127.0.0.1 오리진만 그대로 되돌려 주며 `*` 를 쓰지 않는다.
  - /api/gsv/status 는 루프백(http://127.0.0.1, http://localhost) 주소만 확인한다(SSRF 방지).
  - subprocess·os.system·eval·exec 를 쓰지 않는다.

사용 예:
  python3 studio/bridge.py --port 8765 --bundle pipeline_bundle.json

종료 코드: 0 정상, 2 사용법·설정 오류
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

STUDIO_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = STUDIO_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import bundle_cli  # noqa: E402

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_GSV_API = "http://127.0.0.1:9880"
MAX_BODY_BYTES = 2 * 1024 * 1024  # 2 MiB
MAX_TIMEOUT_SEC = 5.0
MIN_TIMEOUT_SEC = 0.1
SERVICE_NAME = "korean-tts-kit-studio-bridge"
SERVICE_VERSION = 1
LOCAL_ORIGIN_RE = re.compile(r"^https?://(localhost|127\.0\.0\.1)(:\d{1,5})?$")
LOOPBACK_HOSTS = ("127.0.0.1", "localhost")
ROUTES_GET = ("/health", "/api/plan")
ROUTES_POST = ("/api/validate-bundle", "/api/gsv/status")
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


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


def is_loopback_url(url: str) -> bool:
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    if parts.scheme not in ("http", "https"):
        return False
    if parts.username or parts.password:
        return False
    host = (parts.hostname or "").lower()
    return host in LOOPBACK_HOSTS


def probe_gsv_api(api_url: str, timeout: float = 1.5) -> dict:
    """api_v2.py 주소에 짧게 접속해 본다. 어떤 예외도 밖으로 던지지 않는다."""
    result = {"reachable": False, "status": None, "error": None}
    try:
        if not is_loopback_url(api_url):
            result["error"] = "only_loopback_api_allowed"
            return result
        request = urllib.request.Request(api_url, method="GET")
        try:
            with _OPENER.open(request, timeout=timeout) as response:
                result["reachable"] = True
                result["status"] = int(getattr(response, "status", response.getcode()))
        except urllib.error.HTTPError as exc:
            # HTTP 응답 자체가 왔으면 서버는 살아 있다(401/404 등).
            result["reachable"] = True
            result["status"] = int(exc.code)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            reason = getattr(exc, "reason", None) or exc
            result["error"] = f"{type(exc).__name__}: {reason}"
    except Exception as exc:  # noqa: BLE001 - 절대 서버를 죽이지 않는다
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


class BridgeHandler(BaseHTTPRequestHandler):
    server_version = f"{SERVICE_NAME}/{SERVICE_VERSION}"
    sys_version = ""

    # --- 공통 -------------------------------------------------------------

    def version_string(self) -> str:  # BaseHTTPRequestHandler 가 Server 헤더를 만들 때 쓴다
        return f"{SERVICE_NAME}/{SERVICE_VERSION}"

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        if getattr(self.server, "config", {}).get("quiet", True):
            return
        super().log_message(fmt, *args)

    @property
    def config(self) -> dict:
        return self.server.config  # type: ignore[attr-defined]

    def _path_only(self) -> str | None:
        raw = self.path or ""
        path = raw.split("?", 1)[0]
        if ".." in path or "\\" in path:
            return None
        lowered = path.lower()
        if "%2e" in lowered or "%2f" in lowered or "%5c" in lowered or "\x00" in lowered:
            return None
        return path

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        origin = allowed_cors_origin(self.headers.get("Origin"))
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Vary", "Origin")
        self.end_headers()
        try:
            self.wfile.write(body)
        except BrokenPipeError:
            pass

    def _send_empty(self, status: int, extra_headers: dict | None = None) -> None:
        self.send_response(status)
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Vary", "Origin")
        origin = allowed_cors_origin(self.headers.get("Origin"))
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
        self.end_headers()

    def _read_json_body(self) -> tuple[dict | None, tuple[int, dict] | None]:
        length_header = self.headers.get("Content-Length")
        if length_header is None:
            return None, (411, {"ok": False, "error": "content_length_required"})
        try:
            length = int(length_header)
        except ValueError:
            return None, (400, {"ok": False, "error": "invalid_content_length"})
        if length < 0:
            return None, (400, {"ok": False, "error": "invalid_content_length"})
        if length > MAX_BODY_BYTES:
            # 클라이언트가 응답을 받기 전에 연결이 끊기지 않도록 한도까지만 비워 낸다.
            remaining = min(length, MAX_BODY_BYTES * 4)
            while remaining > 0:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
            return None, (413, {"ok": False, "error": "payload_too_large", "limit_bytes": MAX_BODY_BYTES})
        if length == 0:
            return {}, None
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None, (400, {"ok": False, "error": "invalid_json"})
        if not isinstance(data, dict):
            return None, (400, {"ok": False, "error": "json_object_required"})
        return data, None

    # --- GET --------------------------------------------------------------

    def do_GET(self) -> None:  # noqa: N802
        path = self._path_only()
        if path is None:
            self._send_json(400, {"ok": False, "error": "bad_path"})
            return
        if path == "/health":
            self._handle_health()
            return
        if path == "/api/plan":
            self._handle_plan()
            return
        if path in ROUTES_POST:
            self._send_json(405, {"ok": False, "error": "method_not_allowed"})
            return
        self._send_json(404, {"ok": False, "error": "not_found"})

    def _handle_health(self) -> None:
        cfg = self.config
        bundle_path: Path | None = cfg.get("bundle_path")
        self._send_json(200, {
            "ok": True,
            "service": SERVICE_NAME,
            "version": SERVICE_VERSION,
            "mode": cfg.get("mode", "dry-run"),
            "dry_run": True,
            "gsv_api": {
                "url": cfg.get("gsv_api", DEFAULT_GSV_API),
                "checked": False,
                "reachable": None,
            },
            "bundle": {
                "path": str(bundle_path) if bundle_path else None,
                "exists": bool(bundle_path and bundle_path.is_file()),
            },
        })

    def _handle_plan(self) -> None:
        cfg = self.config
        bundle_path: Path | None = cfg.get("bundle_path")
        if bundle_path is None or not bundle_path.is_file():
            self._send_json(404, {"ok": False, "error": "bundle_not_found", "path": str(bundle_path) if bundle_path else None})
            return
        try:
            bundle = json.loads(bundle_path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(400, {"ok": False, "error": "invalid_bundle_json"})
            return
        plan = bundle_cli.plan_commands(bundle)
        self._send_json(200, {
            "ok": True,
            "valid": plan["valid"],
            "errors": plan["errors"],
            "warnings": plan["warnings"],
            "dry_run": True,
            "stage_gates": plan["stage_gates"],
            "plan": plan,
        })

    # --- POST -------------------------------------------------------------

    def do_POST(self) -> None:  # noqa: N802
        path = self._path_only()
        if path is None:
            self._send_json(400, {"ok": False, "error": "bad_path"})
            return
        if path == "/api/validate-bundle":
            self._handle_validate_bundle()
            return
        if path == "/api/gsv/status":
            self._handle_gsv_status()
            return
        if path in ROUTES_GET:
            self._send_json(405, {"ok": False, "error": "method_not_allowed"})
            return
        self._send_json(404, {"ok": False, "error": "not_found"})

    def _handle_validate_bundle(self) -> None:
        body, error = self._read_json_body()
        if error is not None:
            self._send_json(*error)
            return
        assert body is not None
        bundle = body
        if "bundle" in body and "format" not in body and isinstance(body.get("bundle"), dict):
            bundle = body["bundle"]
        result = bundle_cli.validate_bundle(bundle)
        gates = bundle_cli.compute_stage_gates(bundle, result)
        self._send_json(200, {
            "ok": True,
            "valid": result["valid"],
            "errors": result["errors"],
            "warnings": result["warnings"],
            "gates": gates,
        })

    def _handle_gsv_status(self) -> None:
        body, error = self._read_json_body()
        if error is not None:
            self._send_json(*error)
            return
        assert body is not None
        api_url = body.get("api", self.config.get("gsv_api", DEFAULT_GSV_API))
        if not isinstance(api_url, str) or not api_url.strip():
            self._send_json(400, {"ok": False, "error": "invalid_api_url"})
            return
        api_url = api_url.strip()
        if not is_loopback_url(api_url):
            self._send_json(400, {"ok": False, "error": "only_loopback_api_allowed"})
            return
        raw_timeout = body.get("timeout", 1.5)
        if isinstance(raw_timeout, bool) or not isinstance(raw_timeout, (int, float)):
            self._send_json(400, {"ok": False, "error": "invalid_timeout"})
            return
        timeout = float(min(MAX_TIMEOUT_SEC, max(MIN_TIMEOUT_SEC, raw_timeout)))
        probe = probe_gsv_api(api_url, timeout=timeout)
        self._send_json(200, {
            "ok": True,
            "reachable": probe["reachable"],
            "status": probe["status"],
            "error": probe["error"],
            "url": api_url,
            "timeout": timeout,
        })

    # --- 그 외 메서드 ------------------------------------------------------

    def do_OPTIONS(self) -> None:  # noqa: N802
        headers = {
            "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type",
            "Access-Control-Max-Age": "600",
        }
        self._send_empty(204, headers)

    def _method_not_allowed(self) -> None:
        self._send_json(405, {"ok": False, "error": "method_not_allowed"})

    def do_PUT(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_DELETE(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_PATCH(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_HEAD(self) -> None:  # noqa: N802
        self._method_not_allowed()


def make_server(host: str = DEFAULT_HOST, port: int = 0, *, bundle_path: Path | str | None = None,
                gsv_api: str = DEFAULT_GSV_API, mode: str = "dry-run", quiet: bool = True,
                allow_remote: bool = False) -> ThreadingHTTPServer:
    """테스트/임베드용 서버 팩토리. port=0 이면 OS 가 빈 포트를 고른다."""
    if host not in LOOPBACK_HOSTS and not allow_remote:
        raise ValueError("비루프백 호스트 바인딩은 allow_remote=True 를 명시해야 합니다.")
    if mode not in ("dry-run", "live"):
        raise ValueError("mode 는 dry-run 또는 live 여야 합니다.")
    if not is_loopback_url(gsv_api):
        raise ValueError("gsv_api 는 루프백(127.0.0.1/localhost) HTTP 주소여야 합니다.")
    server = ThreadingHTTPServer((host, port), BridgeHandler)
    server.daemon_threads = True
    server.config = {  # type: ignore[attr-defined]
        "bundle_path": Path(bundle_path) if bundle_path is not None else None,
        "gsv_api": gsv_api,
        "mode": mode,
        "quiet": quiet,
    }
    return server


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bridge.py",
        description="korean-tts-kit 선형 파이프라인 스튜디오 경량 HTTP 브리지 (읽기 전용 · 명령 미실행)",
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"바인딩 호스트(기본 {DEFAULT_HOST})")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"포트(기본 {DEFAULT_PORT}, 0=빈 포트)")
    parser.add_argument("--bundle", type=Path, default=Path("pipeline_bundle.json"), help="검증·계획에 쓸 pipeline_bundle.json")
    parser.add_argument("--gsv-api", default=DEFAULT_GSV_API, help="api_v2.py 주소(루프백만)")
    parser.add_argument("--mode", choices=("dry-run", "live"), default="dry-run", help="표시용 모드(모든 엔드포인트는 읽기 전용)")
    parser.add_argument("--allow-remote", action="store_true", help="비루프백 호스트 바인딩 허용(권장하지 않음)")
    parser.add_argument("--quiet", action="store_true", help="요청 로그를 끈다")
    return parser


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2
    if args.host not in LOOPBACK_HOSTS and not args.allow_remote:
        print(f"입력 오류: 호스트 {args.host!r} 는 루프백이 아닙니다. --allow-remote 를 명시하세요.", file=sys.stderr)
        return 2
    if not is_loopback_url(args.gsv_api):
        print("입력 오류: --gsv-api 는 http://127.0.0.1 또는 http://localhost 주소여야 합니다.", file=sys.stderr)
        return 2
    if not (0 <= args.port <= 65535):
        print("입력 오류: --port 는 0..65535 여야 합니다.", file=sys.stderr)
        return 2
    try:
        server = make_server(
            args.host, args.port, bundle_path=args.bundle, gsv_api=args.gsv_api,
            mode=args.mode, quiet=args.quiet, allow_remote=args.allow_remote,
        )
    except OSError as exc:
        print(f"브리지를 열 수 없다: {exc}", file=sys.stderr)
        return 2
    host, port = server.server_address[:2]
    print(f"korean-tts-kit studio 브리지: http://{host}:{port} (mode={args.mode}, 읽기 전용)")
    print("  GET  /health · GET /api/plan · POST /api/validate-bundle · POST /api/gsv/status")
    print("Ctrl+C 로 끕니다.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n브리지를 끈다.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
