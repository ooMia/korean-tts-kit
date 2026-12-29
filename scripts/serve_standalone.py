#!/usr/bin/env python3
"""독립 UI 서버 — git clone 직후 GPU·GPT-SoVITS·가중치 없이 9880 에서 연다.

  python3 scripts/serve_standalone.py          # TTS_BACKEND 기본 mock, 127.0.0.1:9880
  TTS_BACKEND=http-vendor TTS_VENDOR_BASE_URL=http://127.0.0.1:8081 python3 scripts/serve_standalone.py

  GET  /                         독립 엔진 콘솔 UI (studio/standalone.html)
  GET  /health · /healthz        엔진 상태 (인증 없음)
  GET  /api/engines              license + capabilities + options_schema (UI 동적 폼의 유일한 입력)
  GET  /api/engines/health
  GET  /api/engines/presets      엔진 옵션 프리셋 (data/standalone/engine-presets.json)
  POST /api/engines/presets      {"engine_id", "options"}
  POST /v1/synthesize            {"text", "style", "engine", "options"} -> audio/wav

- TTS_BACKEND=mock | http-vendor 만 받는다. 두 경우 모두 engines/gpt_sovits/ 를 import 하지 않는다.
- 기존 통합 서버(scripts/serve.py · tts_gateway.py · compose.yaml)는 그대로 두고 건드리지 않는다.
- 인증: 환경 변수 TTS_CONTROLLER_TOKEN 이 있으면 API 에 Authorization: Bearer 를 요구한다.
  없으면 루프백(127.0.0.1 · localhost · ::1) 바인딩에서만 연다.
- 실행 환경·성공 확인 기준은 docs/standalone-ui.md 에 있다.

종료 코드: 0 정상, 2 사용법·설정 오류
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from controller import app as controller_app  # noqa: E402
from controller.app import Controller, RequestError  # noqa: E402
from engines.base import EngineInputError  # noqa: E402
from engines.registry import EngineRegistry, build_registry, normalize_backend  # noqa: E402

STANDALONE_BACKENDS = ("mock", "http-vendor")
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 9880
PRESETS_RELATIVE = Path("data") / "standalone" / "engine-presets.json"
TOKEN_RELATIVE = Path("data") / "standalone" / "token"
MAX_PRESET_BODY = 64 * 1024
SERVICE_NAME = "korean-tts-kit-standalone"
SERVICE_VERSION = 1

PAGES = {
    "/": ("studio/standalone.html", "text/html; charset=utf-8"),
    "/index.html": ("studio/standalone.html", "text/html; charset=utf-8"),
}
STATIC = {
    "/studio/engine-console.js": ("studio/engine-console.js", "text/javascript; charset=utf-8"),
    "/studio/session.js": ("studio/session.js", "text/javascript; charset=utf-8"),
    "/studio/ui-state.js": ("studio/ui-state.js", "text/javascript; charset=utf-8"),
}


def standalone_backend(value: str | None = None) -> str:
    """독립 서버가 받는 백엔드. TTS_BACKEND 가 비어 있으면 mock, 아니면 mock | http-vendor 만."""
    raw = os.environ.get("TTS_BACKEND", "") if value is None else value
    if not (raw or "").strip():
        return "mock"  # 독립 서버의 기본값은 mock (all 의 예전 기본과 다르다)
    mode = normalize_backend(raw)
    if mode not in STANDALONE_BACKENDS:
        allowed = ", ".join(STANDALONE_BACKENDS)
        raise ValueError(
            f"serve_standalone.py 는 TTS_BACKEND={allowed} 만 지원한다(지금 {raw!r}). "
            "녹음과 학습까지 하는 통합 서버는 scripts/serve.py 또는 docker compose 를 쓴다."
        )
    return mode


def load_or_create_token(path: Path) -> str:
    """컨테이너처럼 루프백 밖에 바인딩할 때 쓸 토큰을 파일에 만들어 둔다(멱등, 0600)."""
    target = Path(path)
    if target.is_file():
        saved = target.read_text(encoding="utf-8").strip()
        if saved:
            return saved
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
        file.write(secrets.token_urlsafe(32))
    return target.read_text(encoding="utf-8").strip()


def load_presets(path: Path) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    presets = data.get("presets") if isinstance(data, dict) else None
    if not isinstance(presets, dict):
        return {}
    return {
        key: value
        for key, value in presets.items()
        if isinstance(key, str) and key and isinstance(value, dict)
    }


def save_presets(path: Path, presets: dict[str, dict[str, Any]]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps({"presets": presets}, ensure_ascii=False, indent=2) + "\n"
    handle, temp_name = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(text)
        os.replace(temp_name, target)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise


class StandaloneHandler(controller_app.ControllerHandler):
    """컨트롤러의 인증·오류 매핑을 그대로 쓰고, 정적 UI 와 프리셋 라우트만 더한다."""

    server_version = f"{SERVICE_NAME}/{SERVICE_VERSION}"

    def version_string(self) -> str:
        return f"{SERVICE_NAME}/{SERVICE_VERSION}"

    # --- GET ---------------------------------------------------------------------------

    def do_GET(self) -> None:  # noqa: N802
        self._run(self._get_standalone)

    def _get_standalone(self) -> None:
        path = self._path()
        if path in PAGES:
            relative, kind = PAGES[path]
            self._send(200, (ROOT / relative).read_bytes(), kind, {"Cache-Control": "no-store"})
            return
        if path == "/favicon.ico":
            self._send(200, b"", "image/x-icon")
            return
        if path in STATIC:
            relative, kind = STATIC[path]
            self._send(200, (ROOT / relative).read_bytes(), kind, {"Cache-Control": "no-store"})
            return
        if path == "/health":
            path = "/healthz"  # /health 와 /healthz 를 같은 상태로 답한다
        if path == "/api/engines/presets":
            self._require_auth()
            with self.server.presets_lock:  # type: ignore[attr-defined]
                presets = load_presets(self.server.presets_file)  # type: ignore[attr-defined]
            self._send_json(200, {"presets": presets})
            return
        if path not in ("/healthz", "/api/engines", "/api/engines/health", "/v1/synthesize"):
            raise RequestError(404, "not_found", "없는 주소다.")
        if path != "/healthz":
            self._require_auth()
        status, payload, extra = controller_app.core_get(self.controller, path)
        if path == "/healthz":
            payload = {**payload, "service": SERVICE_NAME, "version": SERVICE_VERSION, "mode": "standalone"}
        self._send_json(status, payload, extra)

    # --- POST --------------------------------------------------------------------------

    def do_POST(self) -> None:  # noqa: N802
        self._run(self._post_standalone)

    def _post_standalone(self) -> None:
        path = self._path()
        if path == "/api/engines":
            raise RequestError(405, "method_not_allowed", "GET 으로 읽는다.")
        if path == "/api/engines/presets":
            self._require_auth()
            self._save_preset(self._read_limited_preset_body())
            return
        if path != "/v1/synthesize":
            raise RequestError(404, "not_found", "없는 주소다.")
        self._require_auth()
        body = self._read_body()
        status, wav, content_type, extra = controller_app.core_post(self.controller, path, body)
        self._send(status, wav, content_type, extra)

    def _read_limited_preset_body(self) -> bytes:
        body = self._read_body()  # Content-Length 411/413(512KB) 검사를 그대로 쓴다
        if len(body) > MAX_PRESET_BODY:
            raise RequestError(
                413, "payload_too_large", f"프리셋 본문이 {MAX_PRESET_BODY // 1024}KB 를 넘는다."
            )
        return body

    def _save_preset(self, body: bytes) -> None:
        try:
            fields = json.loads(body.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise RequestError(400, "invalid_json", "본문이 JSON 이 아니다.") from exc
        if not isinstance(fields, dict):
            raise RequestError(400, "invalid_body", "본문은 JSON 객체여야 한다.")
        unknown = sorted(set(fields) - {"engine_id", "options"})
        if unknown:
            raise RequestError(
                400, "unknown_field", f"알 수 없는 요청 항목이다: {', '.join(unknown)}. engine_id, options 만 받는다."
            )
        engine_id = fields.get("engine_id")
        if not isinstance(engine_id, str) or not engine_id.strip():
            raise RequestError(400, "invalid_engine", "engine_id 는 비어 있지 않은 문자열이어야 한다.")
        engine = self.controller.registry.find(engine_id.strip())
        if engine is None:
            available = ", ".join(self.controller.registry.ids()) or "(없음)"
            raise RequestError(
                404, "engine_not_found", f"등록되지 않은 엔진이다: '{engine_id}'. 등록된 엔진: {available}"
            )
        options = fields.get("options", {})
        if not isinstance(options, dict):
            raise RequestError(400, "invalid_options", "options 는 JSON 객체여야 한다.")
        try:
            validated = engine.validate_options(options)
        except EngineInputError as exc:
            raise RequestError(400, "invalid_request", str(exc), exc.details) from exc
        server = self.server
        with server.presets_lock:  # type: ignore[attr-defined]
            presets = load_presets(server.presets_file)  # type: ignore[attr-defined]
            presets[engine.engine_id] = validated
            try:
                save_presets(server.presets_file, presets)  # type: ignore[attr-defined]
            except OSError as exc:
                raise RequestError(500, "preset_write_failed", f"프리셋을 저장하지 못했다: {exc}") from exc
        self._send_json(200, {"engine_id": engine.engine_id, "options": validated})


def make_standalone_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    *,
    registry: EngineRegistry | None = None,
    token: str | None = None,
    root: Path | str = ROOT,
    quiet: bool = True,
) -> ThreadingHTTPServer:
    """테스트·CLI 공용 팩토리. port=0 이면 OS 가 빈 포트를 고른다."""
    token_value = (token or "").strip() or None
    if host not in LOOPBACK_HOSTS and not token_value:
        raise ValueError("루프백이 아닌 주소에 바인딩하려면 TTS_CONTROLLER_TOKEN 이 필요하다.")
    if registry is None:
        registry = build_registry(backend=standalone_backend())
    server = ThreadingHTTPServer((host, port), StandaloneHandler)
    server.daemon_threads = True  # type: ignore[attr-defined]
    server.controller = Controller(registry, token=token_value)  # type: ignore[attr-defined]
    server.presets_file = Path(root) / PRESETS_RELATIVE  # type: ignore[attr-defined]
    server.presets_lock = threading.Lock()  # type: ignore[attr-defined]
    server.quiet = quiet  # type: ignore[attr-defined]
    return server


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scripts/serve_standalone.py",
        description="korean-tts-kit 독립 UI 서버 (GPU 와 학습 모델 없이 MockEngine 또는 HTTP 벤더로 9880)",
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"바인딩 주소(기본 {DEFAULT_HOST}, 컨테이너 안에서는 0.0.0.0)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"포트(기본 {DEFAULT_PORT}, 0=빈 포트)")
    parser.add_argument("--root", type=Path, default=ROOT, help="data/ 가 있는 폴더(기본: 이 리포)")
    parser.add_argument(
        "--backend",
        choices=STANDALONE_BACKENDS,
        default=None,
        help="TTS_BACKEND 덮어쓰기 (기본: 환경 변수 TTS_BACKEND, 비어 있으면 mock)",
    )
    parser.add_argument("--dry-run", action="store_true", help="설정만 확인하고 서버를 열지 않는다")
    parser.add_argument("--quiet", action="store_true", help="요청 로그를 끈다")
    return parser


def main(argv: list[str] | None = None) -> int:
    controller_app.ensure_utf8_stdio()
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2
    if not 0 <= args.port <= 65535:
        print("입력 오류: --port 는 0..65535 여야 한다.", file=sys.stderr)
        return 2

    token = os.environ.get("TTS_CONTROLLER_TOKEN", "").strip() or None
    try:
        mode = standalone_backend(args.backend)
        registry = build_registry(backend=mode)
        if args.dry_run:
            print(json.dumps({
                "service": SERVICE_NAME,
                "backend": mode,
                "engines": registry.ids(),
                "host": args.host,
                "port": args.port,
            }, ensure_ascii=False))
            return 0
        if token is None and args.host not in LOOPBACK_HOSTS:
            # 컨테이너(0.0.0.0)에서는 serve.py 처럼 토큰을 만들어 둔다. 출력에 나온 주소로 연다.
            token = load_or_create_token(args.root / TOKEN_RELATIVE)
            print(
                f"안내: TTS_CONTROLLER_TOKEN 이 없어 토큰을 만들어 썼다: {args.root / TOKEN_RELATIVE}",
                file=sys.stderr,
            )
        if token is None:
            print(
                f"안내: TTS_CONTROLLER_TOKEN 이 없어 인증 없이 {args.host} 에서만 받는다. "
                "다른 주소로 열거나 토큰을 걸려면 16자 이상 토큰을 설정한다.",
                file=sys.stderr,
            )
        elif len(token) < 16:
            print("경고: TTS_CONTROLLER_TOKEN 이 16자 미만이다. 더 긴 토큰을 권한다.", file=sys.stderr)
        server = make_standalone_server(
            args.host, args.port, registry=registry, token=token, root=args.root, quiet=args.quiet
        )
    except (OSError, ValueError) as exc:
        print(f"독립 서버를 열 수 없다: {exc}", file=sys.stderr)
        return 2

    host, port = server.server_address[:2]
    shown = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    print(f"korean-tts-kit 독립 UI: http://{shown}:{port}  (백엔드 {mode}, 엔진 {', '.join(registry.ids())})", flush=True)
    if token and not controller_app.commercial_only():
        print(f"  토큰 포함 주소: http://{shown}:{port}/#token={token}", flush=True)
    print("  GET /health · GET /api/engines · POST /v1/synthesize", flush=True)
    print("Ctrl+C 로 끕니다.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n독립 서버를 끈다.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
