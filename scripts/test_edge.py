#!/usr/bin/env python3
"""edge.py 의 테스트. Cloudflare API 자리에 같은 주소 형식을 쓰는 가짜 서버를 둔다."""

from __future__ import annotations

import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

import edge
from fixtures import ProjectTest
from registry import NOTHING_SERVED

STATE = {**NOTHING_SERVED, "revision": 4, "prod": "base", "canary": "cand", "canary_weight": 10}


class FakeKv(BaseHTTPRequestHandler):
    """https://developers.cloudflare.com/api/ 의 Workers KV 읽기·쓰기."""

    def answer(self, status: int, body: bytes = b"{}") -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self.server.seen.append(("GET", self.path, self.headers["Authorization"]))
        stored = self.server.stored
        self.answer(404) if stored is None else self.answer(200, stored)

    def do_PUT(self) -> None:
        self.server.seen.append(("PUT", self.path, self.headers["Authorization"]))
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.server.status == 200:
            self.server.stored = body
        self.answer(self.server.status, b'{"success": false, "errors": [{"message": "nope"}]}')

    def log_message(self, *_args) -> None: ...


class EdgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.kv = HTTPServer(("127.0.0.1", 0), FakeKv)
        self.kv.seen, self.kv.stored, self.kv.status = [], None, 200
        threading.Thread(target=self.kv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(self.kv.server_close)
        self.addCleanup(self.kv.shutdown)
        self.environ({
            "TTS_PRIMARY_ORIGIN": "https://a.example",
            "TTS_CANARY_ORIGIN": "https://b.example",
            "CF_ACCOUNT_ID": "acc",
            "CF_KV_NAMESPACE_ID": "ns",
            "CF_API_TOKEN": "secret-token",
            "CF_API_BASE": f"http://127.0.0.1:{self.kv.server_port}",
        })

    def environ(self, values: dict[str, str]) -> None:
        patch = mock.patch.dict(os.environ, values)
        patch.start()
        self.addCleanup(patch.stop)

    def test_the_policy_is_what_the_router_reads(self) -> None:
        # when
        message = edge.push(STATE)
        # then
        self.assertEqual(json.loads(self.kv.stored), {
            "primary_origin": "https://a.example",
            "canary_origin": "https://b.example",
            "canary_weight": 10,
            "force_target": None,
            "failover_enabled": True,
            "sticky_enabled": True,
        })
        path = "/accounts/acc/storage/kv/namespaces/ns/values/policy"
        self.assertEqual(self.kv.seen, [("GET", path, "Bearer secret-token"), ("PUT", path, "Bearer secret-token")])
        self.assertIn("10%", message)

    def test_another_services_policy_is_never_overwritten(self) -> None:
        # given: 같은 네임스페이스를 다른 라우터가 쓰고 있다
        self.kv.stored = other = json.dumps({"primary_origin": "https://mcp.example", "canary_weight": 0}).encode()
        # when
        message = edge.push(STATE)
        # then
        self.assertEqual(self.kv.stored, other)
        self.assertIn("다른 서비스", message)

    def test_our_own_policy_is_replaced(self) -> None:
        edge.push(STATE)
        edge.push({**STATE, "canary_weight": 0})
        self.assertEqual(json.loads(self.kv.stored)["canary_weight"], 0)

    def test_without_settings_nothing_is_sent(self) -> None:
        self.environ({"CF_API_TOKEN": ""})
        self.assertIsNone(edge.push(STATE))
        self.assertEqual(self.kv.seen, [])

    def test_a_failure_is_reported_but_never_raised(self) -> None:
        # given
        self.kv.status = 403
        # when / then
        self.assertIn("403", edge.push(STATE))
        self.environ({"CF_API_BASE": "http://127.0.0.1:1"})
        message = edge.push(STATE)
        self.assertIn("올리지 못했다", message)
        self.assertNotIn("secret-token", message)


class IsolationTests(ProjectTest):
    @classmethod
    def setUpClass(cls) -> None:
        """서비스하는 PC 처럼 KV 설정이 모두 들어 있는 셸."""
        settings = {**dict.fromkeys(edge.NEEDED, "https://real.example"), "CF_API_BASE": "http://127.0.0.1:9"}
        patch = mock.patch.dict(os.environ, settings)
        patch.start()
        cls.addClassCleanup(patch.stop)

    def test_running_the_tests_next_to_the_service_leaves_its_policy_alone(self) -> None:
        self.assertIsNone(edge.push(STATE))


if __name__ == "__main__":
    unittest.main()
