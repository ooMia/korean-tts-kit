#!/usr/bin/env python3
"""gate_check.py 의 테스트. 가짜 엔진이 만든 소리에는 말한 글이 들어 있고, 가짜 전사기는 그 글을 돌려준다."""

from __future__ import annotations

import json
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import gate_check
import registry
from fakes import voice_of, write
from fixtures import ReadyTest
from registry import Lock


class GateTest(ReadyTest):
    def register(self, name: str = "cand", voice: int = 101, **behaviour) -> str:
        registry.register(self.project, name, *self.weights(name, voice, **behaviour), parent="base")
        return name

    def gate(self, name: str = "cand") -> dict:
        return registry.load_manifest(self.project, name)["eval_summary"].get("gate")

    def folder(self) -> Path:
        return max((self.project.data / "gates").iterdir())

    def limit(self, section: str, **values) -> None:
        self.project.config[section].update(values)
        write(self.tmp / "canary.json", json.dumps(self.project.config))


class PassingTests(GateTest):
    def test_a_model_as_good_as_prod_passes_but_is_not_served(self) -> None:
        # given
        self.register()
        before = registry.load_state(self.project)
        # when
        code, out = self.run_cli(gate_check, "cand")
        # then
        self.assertEqual(code, 0, out)
        gate = self.gate()
        self.assertEqual((gate["passed"], gate["baseline"], gate["reasons"]), (True, "base", []))
        self.assertEqual(gate["cer"], {"baseline": 0.0, "candidate": 0.0, "difference": 0.0, "interval": [0.0, 0.0]})
        self.assertEqual(registry.load_state(self.project), before)
        self.assertEqual(registry.load_manifest(self.project, "cand")["status"], "staging")

    def test_the_voices_are_compared_with_the_owners_recordings_without_deciding(self) -> None:
        # given: 새 모델만 본인 녹음보다 훨씬 작게 말한다
        self.register(level=0.1)
        # when
        code, out = self.run_cli(gate_check, "cand")
        # then: 값과 차이는 남지만 합격은 그대로다
        self.assertEqual(code, 0, out)
        gate = self.gate()
        loudness = next(row for row in gate["voice"]["rows"] if row["metric"] == "active_rms_dbfs")
        self.assertEqual(loudness["sentences"], 30)
        self.assertAlmostEqual(loudness["baseline_gap"], 0, delta=0.5)
        self.assertAlmostEqual(loudness["candidate_gap"], -20, delta=0.5)
        self.assertEqual(gate["measurements"]["candidate"]["active_rms_dbfs_median"], loudness["candidate"])
        self.assertTrue(gate["metrics_evaluated"]["loudness"])
        self.assertEqual((gate["passed"], gate["failure_codes"]), (True, []))

    def test_both_models_read_every_sentence_with_their_own_voice(self) -> None:
        self.register()
        self.run_cli(gate_check, "cand")
        for name, voice in (("base", 100), ("cand", 101)):
            wavs = list((self.folder() / name).glob("*.wav"))
            self.assertEqual((len(wavs), {voice_of(w.read_bytes()) for w in wavs}), (30, {voice}))

    def test_a_pass_prepares_the_listening_set(self) -> None:
        self.register()
        code, out = self.run_cli(gate_check, "cand")
        manifest = json.loads((self.folder() / "eval_manifest.json").read_text(encoding="utf-8"))
        self.assertEqual([s["id"] for s in manifest["systems"]], ["me", "base", "cand"])
        self.assertEqual((manifest["summary"]["complete_sentences"], manifest["missing"]), (30, {}))
        self.assertEqual(sorted(p.name for p in self.folder().iterdir()), ["base", "cand", "eval_manifest.json", "gate.json", "me"])
        self.assertIn(self.folder().relative_to(self.project.root).as_posix(), out)

    def test_the_newest_staging_model_is_the_default(self) -> None:
        self.register("older")
        self.register("a-newer")
        older = registry.load_manifest(self.project, "older")
        registry.write_json(self.project.models / "older/manifest.json", {**older, "created_at": "2026-01-01T00:00:00Z"})
        self.assertEqual(self.run_cli(gate_check)[0], 0)
        self.assertEqual((self.gate("older"), self.gate("a-newer")["passed"]), (None, True))


class FailingTests(GateTest):
    def fails(self, name: str, *words: str) -> str:
        """통과하지 못한 이유를 말하고, 청취 평가와 서비스로 이어지지 않는다."""
        before = registry.load_state(self.project)
        code, out = self.run_cli(gate_check, name)
        self.assertEqual(code, 1, out)
        self.assertIs(self.gate(name)["passed"], False)
        for word in words:
            self.assertIn(word, out)
            self.assertIn(word, "\n".join(self.gate(name)["reasons"]))
        self.assertFalse((self.folder() / "eval_manifest.json").exists())
        self.assertEqual(registry.load_state(self.project), before)
        return out

    def test_one_broken_answer_is_enough(self) -> None:
        for mode, word in (("error", "거절"), ("silent", "무음"), ("empty", "읽을 수 없다"), ("clipped", "클리핑")):
            with self.subTest(mode=mode):
                # given: 시험 삼아 한 번 말한 뒤 열 번째 문장에서만 실패한다
                name = self.register(f"cand-{mode}", mode=[*["ok"] * 10, mode, *["ok"] * 20])
                # when / then
                self.fails(name, "q05", word)

    def test_a_model_that_mispronounces_fails(self) -> None:
        self.register(mode="mumble")
        self.fails("cand", "CER")
        self.assertGreater(self.gate()["cer"]["difference"], 1.0)

    def test_a_slow_model_fails(self) -> None:
        self.register(speak_sec=0.03)
        self.limit("gate", max_rtf=0.001, max_p95_sec=0.02)
        self.fails("cand", "RTF", "p95")

    def test_a_model_that_stops_answering_ends_the_check_early(self) -> None:
        self.register(speak_sec=30)
        self.limit("gateway", canary_timeout_sec=0.5, sync_budget_sec=0.5)
        started = time.monotonic()
        self.fails("cand", "답하지 않았다")
        self.assertLess(time.monotonic() - started, 5)

    def test_weights_changed_after_registration_are_not_evaluated(self) -> None:
        self.register()
        path = self.project.weights("cand")[1]
        path.chmod(0o644)
        write(path, json.dumps({"voice": 101, "mode": "ok", "note": "바뀜"}))
        code, out = self.run_cli(gate_check, "cand")
        self.assertEqual(code, 1, out)
        self.assertIsNone(self.gate())


class LimitTests(GateTest):
    def test_cer_may_rise_only_up_to_the_configured_limit(self) -> None:
        self.register(mode="mumble")
        self.limit("gate", max_cer_increase=100.0)
        code, out = self.run_cli(gate_check, "cand")
        self.assertEqual(code, 0, out)

    def test_p95_is_the_value_that_95_percent_stay_within(self) -> None:
        self.assertEqual(gate_check.p95([float(n) for n in range(30, 0, -1)]), 29.0)
        self.assertEqual(gate_check.p95([3.0]), 3.0)


class ReadinessTests(GateTest):
    def refused(self, *args: str) -> str:
        code, out = self.run_cli(gate_check, *args)
        self.assertEqual(code, 2, out)
        self.assertFalse((self.project.data / "gates").exists())
        return out

    def test_every_missing_piece_is_named_at_once(self) -> None:
        # given
        self.register()
        next((self.project.data / "eval/me").glob("*_n02_*")).unlink()
        (self.project.data / "eval/ref.wav").unlink()
        # when
        with mock.patch.dict(sys.modules, faster_whisper=None):
            out = self.refused("cand")
        # then
        for word in ("n02", "ref.wav", "pip install faster-whisper"):
            self.assertIn(word, out)

    def test_there_must_be_a_prod_to_compare_with(self) -> None:
        self.register()
        (self.project.models / "serving.json").unlink()
        self.assertIn("promote.py", self.refused("cand"))

    def test_prod_itself_is_not_evaluated(self) -> None:
        self.refused("base")

    def test_an_unknown_model_is_refused(self) -> None:
        self.refused("nothing")

    def test_without_a_waiting_model_it_says_so(self) -> None:
        self.assertIn("staging", self.refused())

    def test_a_failing_prod_is_not_a_result_for_the_candidate(self) -> None:
        # given
        registry.register(self.project, "bad", *self.weights("bad", 90, mode="silent"))
        registry.change_state(self.project, "test", lambda state: {"prod": "bad"})
        self.register()
        # when
        code, out = self.run_cli(gate_check, "cand")
        # then
        self.assertEqual(code, 1, out)
        self.assertIn("bad", out)
        self.assertIsNone(self.gate())


class GpuTests(GateTest):
    def test_a_busy_gpu_is_left_alone(self) -> None:
        self.register()
        lock = Lock(self.project, "gpu")
        lock.acquire()
        self.addCleanup(lock.release)
        code, out = self.run_cli(gate_check, "cand")
        self.assertEqual(code, 3, out)
        self.assertIsNone(self.gate())

    def test_the_gpu_is_free_again_while_the_voices_are_transcribed(self) -> None:
        # given
        self.register()
        free = []

        class Watching(self.whisper):
            def __init__(whisper, *args, **kwargs) -> None:
                super().__init__(*args, **kwargs)
                lock = Lock(self.project, "gpu")
                free.append(lock.acquire())
                lock.release()

        # when
        with mock.patch.object(sys.modules["faster_whisper"], "WhisperModel", Watching):
            self.run_cli(gate_check, "cand")
        # then
        self.assertEqual(set(free), {True})


class DryRunTests(GateTest):
    def test_shows_the_plan_without_a_gpu(self) -> None:
        self.register()
        self.limit("gpu", query=["no-such-nvidia-smi"])
        code, out = self.run_cli(gate_check, "--dry-run", "cand")
        self.assertEqual(code, 0, out)
        for word in ("base", "cand", "30", "1.0"):
            self.assertIn(word, out)
        self.assertIsNone(self.gate())
        self.assertFalse((self.project.data / "gates").exists())

    def test_lists_what_is_missing_instead_of_stopping(self) -> None:
        self.register()
        with mock.patch.dict(sys.modules, faster_whisper=None):
            code, out = self.run_cli(gate_check, "--dry-run", "cand")
        self.assertEqual(code, 0, out)
        self.assertIn("faster-whisper", out)


if __name__ == "__main__":
    unittest.main()
