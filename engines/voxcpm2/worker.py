#!/usr/bin/env python3
"""후보 엔진 워커의 뼈대. 코어(engines/http_vendor.py)가 부르는 HTTP 계약 세 가지에만 답한다.

  GET  /health        {"ok": false, "detail": 왜 아직 합성할 수 없는지}
  GET  /capabilities  화면이 그릴 정보와 옵션 스키마
  POST /synthesize    {"text", "style", "options"} → 501. 합성은 아직 연결하지 않았다

미검증이다. 소리를 흉내 내지 않는다. 연결할 때는 synthesize() 를 채우고 health() 가 ok 를 참으로 답하게 한다.
이 파일은 이미지에 혼자 들어가므로 저장소의 다른 모듈을 부르지 않는다. 지금은 표준 라이브러리만 쓴다.
"""

from __future__ import annotations

import argparse
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MAX_BODY = 512 * 1024
MODEL_MISSING = "모델 파일이 없다. 저절로 내려받지 않으므로 워커의 모델 폴더에 직접 넣는다"
NOT_CONNECTED = "이 후보는 아직 합성을 연결하지 않았다(미검증). 소리를 만들지 않는다"


def synthesize(text: str, style: str, options: dict) -> bytes:
    """16-bit PCM WAV 바이트를 돌려줘야 한다. 연결하는 법은 README.md 의 '합성 연결하기'에 있다."""
    raise NotImplementedError(NOT_CONNECTED)


def health(model_dir: Path) -> dict:
    ready = model_dir.is_dir() and any(model_dir.iterdir())
    return {"ok": False, "detail": NOT_CONNECTED if ready else MODEL_MISSING}


CAPABILITIES = {
    "display_name": "시험용 후보 (미검증)",
    "description": "아직 합성하지 않는다. 연결 상태만 확인한다.",
    "styles": [],
    "default_style": None,
    "formats": ["wav"],
    "inline_style_tags": False,
    "max_text_length": 500,
    "options_schema": {"type": "object", "additionalProperties": False, "properties": {}},
}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass  # 읽을 글이 로그에 남지 않게 한다

    def reply(self, status: int, body: dict | bytes) -> None:
        kind = "audio/wav" if isinstance(body, bytes) else "application/json; charset=utf-8"
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self.reply(200, health(self.server.model_dir))
        elif self.path == "/capabilities":
            self.reply(200, CAPABILITIES)
        else:
            self.reply(404, {"error": "없는 주소다"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/synthesize":
            return self.reply(404, {"error": "없는 주소다"})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= MAX_BODY:
                raise ValueError
            body = json.loads(self.rfile.read(size))
            text, style, options = body["text"], body.get("style", ""), body.get("options", {})
            if not (isinstance(text, str) and text.strip() and isinstance(style, str) and isinstance(options, dict)):
                raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError):
            return self.reply(400, {"error": "본문은 text, style, options 를 담은 JSON 이어야 한다"})
        try:
            self.reply(200, synthesize(text, style, options))
        except NotImplementedError as exc:
            self.reply(501, {"error": str(exc)})


def make_server(host: str, port: int, model_dir: Path) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    server.model_dir = model_dir
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="후보 엔진 워커(미검증, 합성하지 않음)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8081)
    args = parser.parse_args()
    folder = Path(os.environ.get("TTS_WORKER_MODEL_DIR") or "model")
    with make_server(args.host, args.port, folder) as running:
        print(f"후보 워커가 켜졌다(미검증): {health(folder)['detail']}", flush=True)
        try:
            running.serve_forever()
        except KeyboardInterrupt:
            pass
