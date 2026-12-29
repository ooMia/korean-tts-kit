"""Offline benchmark integration and input safety."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler, Request
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import benchmark_backends as bench
from engines.base import EngineInputError, SynthesisRequest
from engines.mock import MockEngine


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.bundle = self.base / "bundle"
        self.audio = self.bundle / "audio/ref-00001.wav"
        self.audio.parent.mkdir(parents=True)
        self.audio.write_bytes(MockEngine().synthesize(SynthesisRequest("test")))
        self.digest = hashlib.sha256(self.audio.read_bytes()).hexdigest()
        self.ref = dict(is_current_ref=True, kind="ref", rel_path="audio/ref-00001.wav", sha256=self.digest)
        self.write_manifest([self.ref])

    def write_manifest(self, items):
        index = json.dumps(items, sort_keys=True, separators=(",", ":")).encode()
        manifest = dict(schema_version=1, items=items, sha256=hashlib.sha256(index).hexdigest())
        (self.bundle / "voices_manifest.json").write_text(json.dumps(manifest))

    def test_default_sentences(self):
        self.assertEqual(len(bench.sentences(bench.DEFAULT_SENTENCES)), 30)

    def test_zip_matches_folder(self):
        archive = self.base / "ref.zip"
        with ZipFile(archive, "w") as z:
            for path in self.bundle.rglob("*"):
                z.write(path, path.relative_to(self.bundle))
        self.assertEqual(bench.reference_digest(archive), self.digest)
        self.assertEqual(bench.reference_digest(self.bundle), self.digest)

    def test_missing_or_ambiguous_reference(self):
        for items in ([], [self.ref, self.ref], [dict(self.ref, is_current_ref=False)]):
            self.write_manifest(items)
            with self.assertRaises(ValueError):
                bench.reference_digest(self.bundle)

    def test_hashes(self):
        self.audio.write_bytes(self.audio.read_bytes() + b"tampered")
        with self.assertRaises(ValueError):
            bench.reference_digest(self.bundle)
        self.write_manifest([dict(self.ref, sha256=hashlib.sha256(self.audio.read_bytes()).hexdigest())])
        manifest = self.bundle / "voices_manifest.json"
        manifest.write_text(manifest.read_text().replace('"sha256": "', '"sha256": "0', 1))
        with self.assertRaises(ValueError):
            bench.reference_digest(self.bundle)

    def test_truncated_wav_even_with_matching_hash(self):
        truncated = self.audio.read_bytes()[:-100]
        self.audio.write_bytes(truncated)
        self.write_manifest([dict(self.ref, sha256=hashlib.sha256(truncated).hexdigest())])
        with self.assertRaises(ValueError):
            bench.reference_digest(self.bundle)

    def test_no_gpt_import(self):
        subprocess.run([sys.executable, "-c",
                        "import sys, scripts.benchmark_backends; "
                        "assert not any(k.startswith('engines.gpt_sovits') for k in sys.modules)"],
                       cwd=ROOT, check=True)

    def test_traversal(self):
        self.write_manifest([dict(self.ref, rel_path="../ref.wav")])
        with self.assertRaises(ValueError):
            bench.reference_digest(self.bundle)

    def test_invalid_sentences(self):
        path = self.base / "bad.tsv"
        for body in ("", "a\t  ", "a\tone\na\ttwo", "../a\tb"):
            path.write_text("prompt_id\ttext\n" + body)
            with self.assertRaises(ValueError):
                bench.sentences(path)

    def test_http_contract_and_redaction(self):
        opener = build_opener(ProxyHandler({}))
        with bench.local_vendor() as url:
            req = Request(url + "/synthesize", b'{"text":"test"}', {"Content-Type": "application/json"})
            with opener.open(req) as res:
                self.assertEqual(res.headers["X-TTS-Mode"], "stub-only")
                self.assertEqual(res.read(), self.audio.read_bytes())
            req.data = b'{"style":"private-value","text":"test"}'
            with self.assertRaises(HTTPError) as error:
                opener.open(req)
            self.assertEqual(error.exception.code, 400)
            self.assertNotIn(b"private-value", error.exception.read())

    def test_nearest_rank_excludes_request_failure(self):
        engine = MockEngine()
        prompts = {str(i): "test" for i in range(21)}
        # One failed invocation consumes a start timestamp but no end timestamp.
        times = [0] + [t for ms in range(20, 0, -1) for t in (0, ms / 1000)]
        responses = [EngineInputError("invalid")] + [self.audio.read_bytes()] * 20
        quality = dict(status="pass", sample_rate=24000, duration_sec=1, checks=[])
        with patch.object(engine, "synthesize", side_effect=responses), \
             patch.object(bench, "perf_counter", side_effect=times), \
             patch.object(bench, "analyze_wav", return_value=quality):
            result = bench.measure(engine, prompts, self.digest, self.base / "test.wav")
        self.assertEqual((result["p50_ms"], result["p95_ms"]), (10, 19))
        self.assertEqual(result["success_rate"], 20 / 21)

    def test_request_failure_is_not_a_gate_failure(self):
        with patch.object(MockEngine, "synthesize", side_effect=EngineInputError("private")):
            result = bench.measure(MockEngine(), {"a": "test"}, self.digest, self.base / "x")
        self.assertEqual(result["success_rate"], 0)
        self.assertIsNone(result["p95_ms"])
        self.assertEqual(result["quality_gate"], {})
        self.assertNotIn("private", str(result))

    def test_reference_changes_tone(self):
        hashes = [bench.benchmark(["mock"], {"a": "test"}, key)["backends"]["mock"]["items"][0]["sha256"]
                  for key in (self.digest, "0" * 64)]
        self.assertNotEqual(*hashes)

    def test_local_only_cli(self):
        tsv = self.base / "sample.tsv"
        tsv.write_text("prompt_id\ttext\ns01\tprivate-value\n", encoding="utf-8")
        out = self.base / "report"
        cmd = [sys.executable, str(ROOT / "scripts/benchmark_backends.py"), "--dry-run",
               "--bundle", str(self.bundle), "--sentences", str(tsv), "--out-dir", str(out)]
        env = dict(os.environ, TTS_VENDOR_BASE_URL="https://invalid.invalid", TTS_BACKEND="gpt-sovits")
        subprocess.run(cmd, env=env, capture_output=True, check=True)
        report = json.loads((out / "benchmark.json").read_text())
        table = (out / "benchmark.md").read_text()
        self.assertIn("stub-only", table)
        self.assertEqual(report["mode"], "stub-only")
        self.assertEqual(report["matched_wavs"], 1)
        self.assertNotIn("private-value", table + str(report))
        self.assertNotIn(str(self.base), table + str(report))
        mock, http = [report["backends"][name] for name in ("mock", "http-vendor")]
        for result in (mock, http):
            self.assertEqual(result["success_rate"], 1)
            self.assertEqual(result["quality_gate"], {"fail": 1})
            self.assertEqual(result["p50_ms"], result["p95_ms"])
            self.assertEqual(result["items"][0]["sample_rate"], 24000)
            self.assertIn("duration", result["items"][0]["failed_checks"])
        self.assertEqual(mock["items"][0]["sha256"], http["items"][0]["sha256"])
        self.assertEqual(subprocess.run(cmd, capture_output=True).returncode, 2)

    def test_controller_metrics_cover_both_paths(self):
        report = bench.benchmark(["mock", "http-vendor"], {"a": "test", "b": "two"}, self.digest)
        self.assertEqual(report["budget_ms"], 500)
        self.assertEqual(report["matched_wavs"], 2)
        for result in report["backends"].values():
            for row in result["items"]:
                self.assertGreater(row["ttfb_ms"], 0)
                self.assertGreaterEqual(row["first_pcm_ms"], row["ttfb_ms"])
                self.assertGreater(row["cancel_ms"], 0)
            for name in ("ttfb", "first_pcm", "cancel"):
                samples = [item[name + "_ms"] for item in result["items"]]
                self.assertEqual(result[name + "_p50_ms"], min(samples))
                self.assertEqual(result[name + "_p95_ms"], max(samples))
        table = bench.markdown(report)
        for label in ("stub-only", "500 ms", "TTFB", "First PCM", "Cancel drain"):
            self.assertIn(label, table)

    def test_ttfb_is_observed_before_the_rest_of_the_wav(self):
        expected = self.audio.read_bytes()
        with patch.object(bench, "HTTPConnection") as connection:
            response = connection.return_value.getresponse.return_value.__enter__.return_value
            response.status = 200
            response.getheader.return_value = "mock"
            reads = []

            def read(n=None):
                reads.append(n)
                return stream.read(n)

            stream = bench.BytesIO(expected)
            response.read.side_effect = read
            with patch.object(bench, "perf_counter", side_effect=[0, .01, .02]) as clock:
                self.assertEqual(bench.audio_start(("localhost", 0), b"{}", "mock", expected), (10, 20))
            self.assertEqual(reads, [1, 43, 1, None])
            self.assertEqual(clock.call_count, 3)
            response.getheader.return_value = "different-engine"
            with self.assertRaises(RuntimeError):
                bench.audio_start(("localhost", 0), b"{}", "mock", expected)

    def test_cancel_discards_an_already_finished_request(self):
        completed = bench.Queue()
        completed.put((200, 1.0, 1.1))
        completed.put((200, 3.1, 3.25))
        with patch.object(bench, "HTTPConnection") as connection, patch.object(
            bench, "perf_counter", side_effect=[2.0, 3.0]
        ):
            self.assertEqual(bench.cancel_latency(("localhost", 0), b"{}", completed), 250)
            self.assertEqual(connection.return_value.sock.shutdown.call_count, 2)

    def test_budget_counts_per_metric(self):
        with patch.object(bench, "audio_start", return_value=(500, 501)), patch.object(
            bench, "cancel_latency", return_value=510
        ):
            result = bench.measure(MockEngine(), {"a": "test"}, self.digest, self.base / "x",
                                   probe=(None, None))
        self.assertEqual(result["ttfb_over_budget"], 0)
        self.assertEqual(result["first_pcm_over_budget"], 1)
        self.assertEqual(result["cancel_over_budget"], 1)

    def test_reject_real_backend(self):
        result = subprocess.run([sys.executable, str(ROOT / "scripts/benchmark_backends.py"),
                                 "--bundle", str(self.bundle), "--backends", "gpt-sovits"], capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"stub-only", result.stderr)
