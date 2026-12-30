#!/usr/bin/env python3
"""compare_workers.py 테스트. 진짜 독립 서버(serve_standalone)와 진짜 HTTP 어댑터에 가짜 워커를 붙인다. GPU 는 쓰지 않는다.

실행: python3 -m unittest discover -s scripts -p test_compare_workers.py
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import math
import os
import tempfile
import threading
import unittest
import wave
from array import array
from pathlib import Path
from unittest import mock

import compare_workers as compare
import serve_standalone
from engines.base import EngineUpstreamError, SynthesisRequest, TtsEngine
from engines.http_vendor import HttpVendorEngine
from engines.mock import MockEngine
from engines.registry import EngineRegistry

ROOT = compare.ROOT
TOKEN = "compare-workers-test-token"


def tone(seconds: float, hz: float, rate: int = 24000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(array("h", (int(9000 * math.sin(2 * math.pi * hz * i / rate)) for i in range(int(seconds * rate)))).tobytes())
    return out.getvalue()


class DefaultWorker(TtsEngine):
    """기본 워커의 대역. 참조를 고르는 옵션이 없고 서버의 지금 참조를 쓴다."""

    engine_id = "default"

    def __init__(self) -> None:
        self.requests: list[SynthesisRequest] = []
        self.broken: set[str] = set()
        self.on_request = lambda: None

    def capabilities(self) -> dict:
        return {"display_name": "기본", "styles": ["ref"], "formats": ["wav"]}

    def options_schema(self) -> dict:
        return {"type": "object", "additionalProperties": False, "properties": {"seed": {"type": "integer", "default": 42}}}

    def health(self) -> dict:
        return {"ok": True, "engine_id": self.engine_id, "detail": "ok"}

    def synthesize(self, request: SynthesisRequest) -> bytes:
        self.requests.append(request)
        self.on_request()
        if request.text in self.broken:
            raise EngineUpstreamError("http", "엔진이 거절했다")
        return tone(0.5, 200)


class FakeSpeaker:
    def __init__(self, *_args) -> None:
        self.texts: list[str] = []

    def prepare(self, reference):
        return reference.id

    def speak(self, text, _voice, _seed, _limit):
        self.texts.append(text)
        return [math.sin(i / 20) * 0.5 for i in range(12000)], 24000

    def release(self) -> None:
        pass


class CompareTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.refs = self.root / "data" / "eval"
        self.refs.mkdir(parents=True)
        self.save_reference(tone(4, 220))
        self.token = self.root / "token"
        self.token.write_text(TOKEN + "\n", encoding="utf-8")
        self.sentences = self.root / "sentences.tsv"
        self.sentences.write_text("prompt_id\tcategory\ttext\treading\ns01\t평서\t안녕하세요.\t\nn01\t숫자\t3시예요.\t세 시예요.\n", encoding="utf-8")
        no_gpu = mock.patch.object(compare.GpuMemory, "COMMAND", ["no-such-nvidia-smi"])
        no_gpu.start()
        self.addCleanup(no_gpu.stop)
        no_token = mock.patch.dict(os.environ)
        no_token.start()
        self.addCleanup(no_token.stop)
        os.environ.pop("TTS_GATEWAY_TOKEN", None)

    def save_reference(self, wav: bytes) -> None:
        (self.refs / "ref.wav").write_bytes(wav)
        (self.refs / "ref.txt").write_text("참조 음성의 대본\n", encoding="utf-8")

    def serve(self, *engines: TtsEngine) -> int:
        server = serve_standalone.make_standalone_server("127.0.0.1", 0, registry=EngineRegistry(engines), token=TOKEN, root=self.root)
        return self.run_server(server)

    def run_server(self, server) -> int:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join()))
        return server.server_port

    def candidate(self):
        """engines/ 에서 참조 ID 를 스키마로 알려 주는 워커를 찾아 가짜 모델로 켠다."""
        path, = [path for path in (ROOT / "engines").glob("*/worker.py") if "TTS_WORKER_REFERENCE_DIR" in path.read_text(encoding="utf-8")]
        spec = importlib.util.spec_from_file_location("candidate_worker", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        worker = module.Worker(self.root, self.refs, weights={}, speaker=FakeSpeaker)
        with contextlib.redirect_stdout(io.StringIO()):
            worker.load()
        port = self.run_server(module.make_server("127.0.0.1", 0, worker))
        return worker, self.serve(HttpVendorEngine(f"http://127.0.0.1:{port}"))

    def run_cli(self, *args: object) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = compare.main([str(arg) for arg in args])
        return code, output.getvalue()

    def synth(self, port: int, name: str, *extra: object) -> tuple[int, str]:
        return self.run_cli("synth", "--out", self.root / name, "--port", port, "--token-file", self.token, "--data-dir", self.root / "data",
                            "--sentences", self.sentences, "--wait", 0.2, *extra)

    def run_file(self, name: str) -> dict:
        return json.loads((self.root / name / "run.json").read_text(encoding="utf-8"))

    def test_both_workers_get_the_same_text_reference_and_seed(self) -> None:
        default, (worker, port) = DefaultWorker(), self.candidate()
        code, output = self.synth(self.serve(MockEngine(), default), "a")
        self.assertEqual(code, 0, output)
        code, output = self.synth(port, "b")
        self.assertEqual(code, 0, output)
        spoken = [request.text for request in default.requests]
        self.assertEqual(spoken, [compare.WARM_UP, "안녕하세요.", "세 시예요."])
        self.assertEqual(worker.speaker.texts, spoken)
        a, b = self.run_file("a"), self.run_file("b")
        self.assertEqual(a["conditions"], b["conditions"])
        sha = hashlib.sha256((self.refs / "ref.wav").read_bytes()).hexdigest()
        self.assertEqual(b["options"], {"seed": 42, "reference": f"ref-{sha[:12]}"})
        self.assertEqual((a["reference_check"], b["reference_check"]), ("worker-default", "matched-id"))
        self.assertEqual({path.name for path in (self.root / "b").iterdir()}, {"s01.wav", "n01.wav", "run.json"})
        code, output = self.run_cli("report", "--system", f"a={self.root / 'a'}", "--system", f"b={self.root / 'b'}")
        self.assertEqual(code, 0, output)
        self.assertIn("| 만든 문장 | 2/2 | 2/2 |", output)
        self.assertIn("| GPU 전체 메모리 최고 | 재지 못함 | 재지 못함 |", output)
        self.assertIn("| 선명도", output)

    def test_the_report_refuses_different_conditions(self) -> None:
        port = self.serve(DefaultWorker())
        self.synth(port, "a")
        changes = {"읽은 글": ("--text", "original"), "시드": ("--seed", 7), "반복 횟수": ("--repeat", 2)}
        for label, extra in changes.items():
            with self.subTest(label):
                self.assertEqual(self.synth(port, "b", "--overwrite", *extra)[0], 0)
                code, output = self.run_cli("report", "--system", f"a={self.root / 'a'}", "--system", f"b={self.root / 'b'}")
                self.assertEqual(code, 2)
                self.assertIn(f"조건이 달라 비교하지 않는다: {label}.", output)
                self.assertNotIn("| 항목", output)
        self.save_reference(tone(4, 330))
        self.synth(port, "b", "--overwrite")
        self.assertIn("비교하지 않는다: 참조 음성.", self.run_cli("report", "--system", f"a={self.root / 'a'}", "--system", f"b={self.root / 'b'}")[1])

    def test_a_worker_with_another_reference_is_refused(self) -> None:
        _, port = self.candidate()
        elsewhere = self.root / "other"
        (elsewhere / "eval").mkdir(parents=True)
        (elsewhere / "eval" / "ref.wav").write_bytes(tone(4, 500))
        (elsewhere / "eval" / "ref.txt").write_text("다른 대본", encoding="utf-8")
        code, output = self.synth(port, "b", "--data-dir", elsewhere)
        self.assertEqual(code, 2)
        self.assertIn("워커가 보는 참조 음성", output)
        self.assertFalse((self.root / "b").exists())

    def test_a_reference_changed_in_the_middle_discards_the_result(self) -> None:
        worker = DefaultWorker()
        worker.on_request = lambda: self.save_reference(tone(4, 330))
        code, output = self.synth(self.serve(worker), "a")
        self.assertEqual(code, 2)
        self.assertIn("참조 음성이 바뀌었다", output)
        self.assertFalse((self.root / "a" / "run.json").exists())

    def test_one_failure_is_counted_and_the_rest_go_on(self) -> None:
        worker = DefaultWorker()
        worker.broken = {"안녕하세요."}
        code, output = self.synth(self.serve(worker), "a", "--repeat", 3)
        self.assertEqual(code, 1, output)
        run = self.run_file("a")
        self.assertEqual((run["summary"]["ok"], run["summary"]["total"], list(run["failures"])), (1, 2, ["s01"]))
        self.assertEqual(len(run["takes"]["n01"]["elapsed_sec"]), 3)

    def test_a_worker_that_is_not_ready_is_an_error_with_its_reason(self) -> None:
        worker, port = self.candidate()
        worker.speaker, worker.trouble = None, "모델 파일이 없다"
        code, output = self.synth(port, "b")
        self.assertEqual(code, 1)
        self.assertIn("모델 파일이 없다", output)
        self.assertIn("워커가 답하지 않는다", self.synth(1, "b")[1])

    def test_a_wrong_token_says_so(self) -> None:
        port = self.serve(DefaultWorker())
        self.token.write_text("wrong", encoding="utf-8")
        code, output = self.synth(port, "a")
        self.assertEqual(code, 1)
        self.assertIn("토큰이 맞지 않는다", output)

    def test_the_test_tone_is_never_compared_by_accident(self) -> None:
        code, output = self.synth(self.serve(MockEngine()), "a")
        self.assertEqual(code, 2)
        self.assertIn("--engine", output)

    def test_it_never_overwrites_recordings(self) -> None:
        port, mine = self.serve(DefaultWorker()), self.root / "a"
        mine.mkdir()
        (mine / "s01.wav").write_bytes(b"my voice")
        for extra in ((), ("--overwrite",)):
            with self.subTest(extra):
                self.assertEqual(self.synth(port, "a", *extra)[0], 2)
                self.assertEqual((mine / "s01.wav").read_bytes(), b"my voice")

    def test_a_second_run_leaves_no_old_result(self) -> None:
        worker = DefaultWorker()
        port = self.serve(worker)
        self.assertEqual(self.synth(port, "a")[0], 0)
        self.assertEqual(self.synth(port, "a")[0], 2)  # 물어보지 않고 덮어쓰지 않는다
        (self.root / "a" / "asr.jsonl").write_text("{}", encoding="utf-8")
        worker.broken = {"안녕하세요."}
        self.assertEqual(self.synth(port, "a", "--overwrite")[0], 1)
        self.assertEqual({path.name for path in (self.root / "a").iterdir()}, {"n01.wav", "run.json"})

    def test_the_peak_gpu_memory_is_kept(self) -> None:
        with mock.patch.object(compare.subprocess, "run") as run:
            run.side_effect = [mock.Mock(stdout=text) for text in ("900\n", "6100\n", "1200\n")] + [OSError()]
            with compare.GpuMemory(every=0.01) as gpu:
                gpu.thread.join(timeout=5)
        self.assertEqual(gpu.peak, 6100)


if __name__ == "__main__":
    unittest.main()
