#!/usr/bin/env python3
"""자동 평가가 끝까지 가지 못했을 때도 어디서 왜 멈췄는지와 할 일이 남는지 확인한다."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import types
import unittest
from unittest import mock

import attempts
import gate_check
import registry
from fakes import SCRIPTS, FakeWhisper, write
from fixtures import ReadyTest


class AttemptTests(ReadyTest):
    def setUp(self) -> None:
        super().setUp()
        registry.register(self.project, "cand", *self.weights("cand", 201), parent="base", dataset_version="dataset-v20260101")

    def check(self, **whisper) -> tuple[int, str]:
        if whisper:
            fake = types.SimpleNamespace(WhisperModel=type("Broken", (FakeWhisper,), whisper))
            with mock.patch.dict(sys.modules, faster_whisper=fake):
                return self.run_cli(gate_check, "cand")
        return self.run_cli(gate_check, "cand")

    def last(self) -> dict:
        return attempts.last(self.project, "cand")

    def test_a_judged_evaluation(self) -> None:
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertEqual((self.last()["state"], attempts.running(self.project)), ("judged", False))

    def test_a_failed_gate_is_a_judgement_not_an_unfinished_evaluation(self) -> None:
        registry.register(self.project, "quiet", *self.weights("quiet", 202, mode="silent"), parent="base", dataset_version="dataset-v20260101")
        self.assertEqual(self.run_cli(gate_check, "quiet")[0], 1)
        self.assertEqual(attempts.last(self.project, "quiet")["state"], "judged")

    def test_a_speech_model_that_cannot_be_downloaded(self) -> None:
        def broken(self, *_args, **_kwargs):
            raise RuntimeError("cannot reach huggingface.co\nlong trace")

        code, out = self.check(__init__=broken)
        self.assertEqual(code, 1, out)
        self.assertNotIn("Traceback", out)
        found = self.last()
        self.assertEqual((found["state"], found["phase"]), ("blocked", "transcribe"))
        self.assertIn("받아쓰기 모델", found["message"])
        self.assertIn("인터넷", found["action"])
        self.assertNotIn("long trace", found["message"])
        # 원인을 없애고 다시 하면 끝난다
        self.assertEqual(self.check()[0], 0)
        self.assertEqual((self.last()["state"], self.last()["message"]), ("judged", None))

    def test_an_unexpected_error_is_kept_in_a_file_and_shown_in_one_line(self) -> None:
        def broken(self, *_args, **_kwargs):
            raise MemoryError("boom")

        code, out = self.check(transcribe=broken)
        self.assertEqual(code, 1, out)
        self.assertNotIn("Traceback", out)
        self.assertEqual(self.last()["state"], "blocked")
        self.assertIn("MemoryError", self.last()["message"])
        self.assertIn("Traceback", (self.project.data / "evals" / "cand.error.log").read_text(encoding="utf-8"))

    def test_a_baseline_that_cannot_read(self) -> None:
        for path in self.project.weights("base"):
            write(path, json.dumps({"voice": 100, "mode": "silent"}))
        with mock.patch.object(registry, "verify_weights"):
            self.assertEqual(self.check()[0], 1)
        self.assertEqual(self.last()["state"], "blocked")
        self.assertIn("기준 모델", self.last()["message"])
        self.assertIn("참조 음성", self.last()["action"])
        self.assertNotIn("gate", registry.load_manifest(self.project, "cand")["eval_summary"])

    def test_changed_weights(self) -> None:
        write(self.project.weights("cand")[0], "바뀜")
        self.assertEqual(self.check()[0], 1)
        self.assertEqual(self.last()["state"], "blocked")
        self.assertIn("다시 학습", self.last()["action"])

    def test_a_process_that_is_killed_or_stopped(self) -> None:
        stub = write(self.tmp / "stub" / "faster_whisper.py", f"import sys, time; sys.path.insert(0, {str(SCRIPTS)!r})\n"
                     "from fakes import FakeWhisper\nclass WhisperModel(FakeWhisper):\n    def transcribe(self, *a, **k):\n        time.sleep(600)\n")
        for number, state in ((signal.SIGKILL, "interrupted"), (signal.SIGTERM, "stopped")):
            with self.subTest(state):
                process = subprocess.Popen(
                    [sys.executable, str(SCRIPTS / "gate_check.py"), "--root", str(self.project.root), "--config", str(self.tmp / "canary.json"), "cand"],
                    env={**os.environ, "PYTHONPATH": str(stub.parent)}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    deadline = time.monotonic() + 60
                    while not ((self.last() or {}).get("phase") == "transcribe" and self.last()["state"] == "running"):
                        self.assertLess(time.monotonic(), deadline)
                        time.sleep(0.05)
                    self.assertTrue(attempts.running(self.project))
                    self.assertEqual(self.last()["total"], 60)
                    process.send_signal(number)
                    process.wait(30)
                finally:
                    process.kill()
                self.assertEqual((self.last()["state"], self.last()["phase"]), (state, "transcribe"))
                self.assertFalse(attempts.running(self.project))

    def test_an_unreadable_record_is_no_record(self) -> None:
        self.assertIsNone(self.last())
        write(attempts.path_of(self.project, "cand"), "{")
        self.assertIsNone(self.last())


if __name__ == "__main__":
    unittest.main()
