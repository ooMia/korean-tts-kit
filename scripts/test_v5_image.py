#!/usr/bin/env python3
"""V5 이미지에 관한 테스트. 진짜 가중치는 받지 않는다. 이미지를 실제로 만드는 것은 여기서 확인하지 못한다."""

from __future__ import annotations

import contextlib
import hashlib
import io
import re
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import fetch_v5_weights
import pretrained_models
import registry
from engine import Engine, EngineError
from fakes import write
from fixtures import ReadyTest
from registry import ROOT


def weight(name: str) -> bytes:
    """torch.save 가 만드는 것처럼 ZIP 인 가짜 가중치."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr(f"{name}/data", name.encode() * 5000)
    return out.getvalue()


class FetchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.files = {name: weight(name) for name in fetch_v5_weights.WEIGHTS}
        self.asked: list[str] = []
        self.failures: list[object] = []  # 앞에서부터 하나씩 쓴다. 숫자면 그 상태로 거절하고, "cut" 이면 중간에 끊는다
        test = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                test.asked.append(self.path)
                failure = test.failures.pop(0) if test.failures else None
                body = test.files[self.path.rsplit("/", 1)[1]]
                self.send_response(failure if isinstance(failure, int) else 200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body[: len(body) // 2] if failure == "cut" else body)

            def log_message(self, *_args) -> None: ...

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "gsv-v5-pretrained"
        self.endpoint = f"http://127.0.0.1:{server.server_port}/"
        heads = {
            name: known and hashlib.md5(self.files[name][: fetch_v5_weights.HEAD]).hexdigest()
            for name, known in fetch_v5_weights.WEIGHTS.items()
        }
        for patch in (mock.patch.object(fetch_v5_weights, "WEIGHTS", heads), mock.patch("time.sleep")):
            patch.start()
            self.addCleanup(patch.stop)

    def fetch(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = fetch_v5_weights.main([str(self.folder), "--endpoint", self.endpoint, *args])
        return code, out.getvalue()

    def names(self) -> list[str]:
        return sorted(path.name for path in self.folder.iterdir())

    def test_all_files_are_fetched_once(self) -> None:
        code, out = self.fetch("--revision", "abc")
        self.assertEqual(code, 0, out)
        self.assertEqual({name: (self.folder / name).read_bytes() for name in self.files}, self.files)
        self.assertEqual(self.names(), sorted(self.files))
        self.assertEqual(self.asked[0], "/lj1995/GPT-SoVITS/resolve/abc/gsv-v5-pretrained/s2Gv5turbo.pth")
        self.assertIn(hashlib.sha256(self.files["vocoder.pth"]).hexdigest(), out)
        # 다시 부르면 받지 않는다
        self.asked.clear()
        self.assertEqual(self.fetch()[0], 0)
        self.assertEqual(self.asked, [])

    def test_a_broken_download_is_tried_again(self) -> None:
        self.failures = ["cut", 503]
        code, out = self.fetch()
        self.assertEqual(code, 0, out)
        self.assertEqual(len(self.asked), 5)
        self.assertEqual((self.folder / "s2Gv5turbo.pth").read_bytes(), self.files["s2Gv5turbo.pth"])

    def test_a_refusal_stops_at_once(self) -> None:
        self.failures = [404]
        code, out = self.fetch()
        self.assertEqual((code, len(self.asked), self.names()), (1, 1, []), out)

    def test_giving_up_leaves_nothing_behind(self) -> None:
        self.failures = ["cut"] * fetch_v5_weights.ATTEMPTS
        code, out = self.fetch()
        self.assertEqual((code, self.names()), (1, []), out)

    def test_other_files_are_refused(self) -> None:
        for name, body in (("s2Gv5turbo.pth", weight("v4")), ("vocoder.pth", b"<html>sign in</html>")):
            with self.subTest(name=name):
                good = self.files[name]
                self.files[name] = body
                code, out = self.fetch()
                self.assertEqual(code, 1, out)
                self.assertNotIn(name, self.names())
                self.files[name] = good


class ImageTests(unittest.TestCase):
    def test_the_image_holds_every_file_the_v5_profiles_need(self) -> None:
        needed = {pretrained_models.profile(name)[key] for name in ("v5-turbo", "v5-dev") for key in ("sovits_weights", "vocoder_weights")}
        self.assertEqual(needed, {f"{fetch_v5_weights.FOLDER}/{name}" for name in fetch_v5_weights.WEIGHTS})

    def test_v5_is_off_unless_the_extra_compose_file_is_used(self) -> None:
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("\nARG GPT_SOVITS_V5=0\n", dockerfile)
        self.assertEqual(re.findall(r"^FROM (.+)$", dockerfile, re.M)[-1], "gpt-sovits-${GPT_SOVITS_V5}")
        self.assertNotIn("GPT_SOVITS_V5", (ROOT / "compose.yaml").read_text(encoding="utf-8"))
        extra = (ROOT / "compose.v5.yaml").read_text(encoding="utf-8")
        self.assertIn('GPT_SOVITS_V5: "1"', extra)
        self.assertIn("image: korean-tts-kit:v5", extra)


class SwitchingTests(ReadyTest):
    def test_a_v5_model_stops_in_the_usual_image_and_v2_still_speaks(self) -> None:
        # given: V5 이미지에서 등록한 모델
        vocoder = pretrained_models.resolved_paths("v5-turbo", project=self.project)["vocoder"]
        write(vocoder, "x")
        registry.register(self.project, "base-v5turbo", *self.weights("v5", 105), config={"model_profile": "v5-turbo"})
        engine = Engine(self.project, self.project.config["engine"]["ports"][0])
        self.addCleanup(engine.stop)
        engine.ensure(self.project.weights("base-v5turbo"))
        # when: V5 가 없는 평소 이미지로 돌아간다
        engine.stop()
        vocoder.unlink()
        # then
        with self.assertRaises(EngineError) as caught:
            engine.ensure(self.project.weights("base-v5turbo"))
        self.assertIn("V5 이미지로 켜거나", str(caught.exception))
        self.assertIsNone(engine.process)
        engine.ensure(self.project.weights("base"))
        self.assertTrue(engine.has(self.project.weights("base")))


if __name__ == "__main__":
    unittest.main()
