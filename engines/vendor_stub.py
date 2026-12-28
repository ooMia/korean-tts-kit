"""Deterministic loopback HTTP vendor for offline contract tests."""
import argparse
import json
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from engines.base import EngineInputError, SynthesisRequest
from engines.mock import MockEngine, SAMPLE_RATE


class StubHandler(BaseHTTPRequestHandler):
    engine = MockEngine()

    def log_message(self, *args):
        pass  # Never log request paths or payloads.

    def reply(self, status, body):
        audio = isinstance(body, bytes)
        if not audio:
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "audio/wav" if audio else "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-TTS-Mode", "stub-only")
        if audio:
            self.send_header("X-Sample-Rate", str(SAMPLE_RATE))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            self.reply(200, {"ok": True, "detail": "stub-only"})
        elif self.path == "/capabilities":
            self.reply(200, dict(self.engine.capabilities(), display_name="Local vendor (stub-only)",
                                 options_schema=self.engine.options_schema()))
        else:
            self.reply(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/synthesize":
            return self.reply(404, {"error": "not found"})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 65536 or self.headers.get_content_type() != "application/json":
                raise ValueError
            request = json.loads(self.rfile.read(size))
            if not isinstance(request, dict) or not isinstance(request.get("style", ""), str):
                raise ValueError
            if not isinstance(request.get("options", {}), dict):
                raise ValueError
            audio = self.engine.synthesize(SynthesisRequest(**request))
        except (EngineInputError, TypeError, ValueError, OverflowError, RecursionError):
            return self.reply(400, {"error": "invalid synthesis request"})
        self.reply(200, audio)


@contextmanager
def local_vendor():
    with ThreadingHTTPServer(("127.0.0.1", 0), StubHandler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8081)
    with ThreadingHTTPServer(("127.0.0.1", parser.parse_args().port), StubHandler) as server:
        print(f"stub-only http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()
