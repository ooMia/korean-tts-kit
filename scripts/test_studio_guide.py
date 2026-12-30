#!/usr/bin/env python3
"""어떤 상황에서도 지금 상태와 다음에 할 일이 하나로 정해지는지, 그 버튼이 실제로 통하는 주소인지 확인한다."""

from __future__ import annotations

import json
import types
import unittest
from unittest import mock

import attempts
import gate_check
import promote
import registry
import studio_api
import studio_guide
from fakes import make_wav, write
from fixtures import ReadyTest, listening
from registry import Lock

RUN = "ft-20260101-000000"


class GuideTest(ReadyTest):
    def setUp(self) -> None:
        super().setUp()
        self.studio = studio_api.Studio(self.project)
        self.short = mock.patch.object(studio_api.Studio, "missing", return_value=[])
        self.short.start()
        self.addCleanup(self.short.stop)
        write(self.project.data / "prompts" / "prompts.jsonl", json.dumps({"prompt_id": "p1", "text": "하나", "license": "CC0-1.0"}) + "\n")

    def guide(self) -> dict:
        found = self.studio.status()["guide"]
        self.assertTrue(found["title"])
        self.assertEqual([step["id"] for step in found["steps"]], [step for step, _ in studio_guide.STEPS])
        self.assertEqual(sum(step["state"] == found["state"] for step in found["steps"] if step["id"] == found["step"]), 1)
        for item in filter(None, (found["action"], found["more"])):
            self.assertEqual(len({"href", "post"} & set(item)), 1)
        return found

    def assertGuide(self, step: str, state: str, title: str, post: str | None = None) -> dict:
        found = self.guide()
        self.assertEqual((found["step"], found["state"]), (step, state), found)
        self.assertIn(title, found["title"])
        if post:
            self.assertEqual(found["action"]["post"], post)
        return found

    def work(self, kind: str, code: int | None, *lines: str, stopped: bool = False) -> None:
        report = {"kind": kind, "running": code is None, "code": code, "stopped": stopped, "started_at": "2026-01-01T00:00:00Z", "lines": list(lines)}
        self.studio.work = types.SimpleNamespace(code=code, report=lambda: report)

    def job(self, status: str, **fields) -> None:
        write(self.project.data / "runs" / RUN / "job.json",
              json.dumps({"model_id": RUN, "status": status, "started_at": "2099-01-01T00:00:00Z", **fields}))

    def train(self, name: str = "cand", voice: int = 201, **behaviour) -> str:
        registry.register(self.project, name, *self.weights(name, voice, **behaviour), parent="base", dataset_version="dataset-v20260101")
        return name

    def attempt(self, state: str, phase: str = "transcribe", **fields) -> None:
        found = attempts.Attempt(self.project, "cand")
        found.save(state=state, phase=phase, **fields)


class BeforeTrainingTests(GuideTest):
    def test_what_to_record_first(self) -> None:
        with mock.patch.object(studio_api.Studio, "missing", return_value=["참조 음성 1개", "학습 문장 9개"]):
            found = self.assertGuide("record", "now", "학습 문장")
            self.assertEqual(found["action"]["href"], "/recorder/?set=train")
            self.assertIn("학습 문장 9개", found["detail"])
            (self.project.data / "eval" / "ref.wav").unlink()
            self.assertEqual(self.assertGuide("record", "now", "참조 음성")["action"]["href"], "/recorder/?set=ref")

    def test_a_dull_reference_is_replaced_before_training(self) -> None:
        # 시험용 참조는 고역이 없는 신호음이라 품질 기준에 걸린다
        found = self.assertGuide("record", "problem", "참조 음성을 바꿔야")
        self.assertEqual((found["action"]["href"], found["more"]["href"]), ("/recorder/?set=ref", "/recorder/?set=train"))
        self.assertIn("먹먹", found["detail"])

    def test_ready_to_train(self) -> None:
        (self.project.data / "eval" / "ref.wav").write_bytes(make_wav("참조 음성입니다", seconds=4.0, bright=True))
        self.assertGuide("train", "now", "학습을 시작할 수 있습니다", "/api/train")

    def test_a_training_in_progress(self) -> None:
        self.work("train", None)
        self.assertGuide("train", "now", "준비")
        self.job("running", now={"label": "말투 학습", "number": 6, "total": 6})
        found = self.assertGuide("train", "now", "말투 학습 (6/6 단계)")
        self.assertEqual((found["progress"], found["action"]), ({"done": 5, "total": 6}, None))
        # 명령으로 시작했거나 화면 서버가 다시 켜져서 작업을 기억하지 못해도 같다
        self.studio.work = None
        with Lock(self.project, "pause").hold(1, "busy"):
            self.assertGuide("train", "now", "말투 학습")

    def test_a_training_that_did_not_finish(self) -> None:
        self.job("running", now={"label": "음색 학습", "number": 5, "total": 6})
        self.assertGuide("train", "problem", "도중에 끊겼습니다", "/api/train")
        self.job("failed", error="음색 학습: 종료 코드 1. CUDA out of memory")
        self.assertIn("CUDA out of memory", self.assertGuide("train", "problem", "끝까지 가지 못했습니다", "/api/train")["detail"])
        self.work("train", 1, "검사 중", "읽을 수 없는 녹음이 있다")
        self.assertGuide("train", "problem", "끝내지 못했습니다", "/api/train")
        self.work("train", 143, stopped=True)
        self.assertGuide("train", "problem", "멈췄습니다", "/api/train")


class EvaluationTests(GuideTest):
    AGAIN = "/api/models/cand/evaluate"

    def setUp(self) -> None:
        super().setUp()
        self.train()

    def test_not_evaluated_yet(self) -> None:
        self.assertGuide("evaluate", "now", "자동 평가할 차례", self.AGAIN)

    def test_progress_of_each_phase(self) -> None:
        with attempts.recorded(self.project, "cand") as attempt:
            attempt.progress("speak", 10, 60)
            found = self.assertGuide("evaluate", "now", "읽게 하는 중")
            self.assertEqual(found["progress"], {"done": 10, "total": 60})
            attempt.progress("transcribe", 30, 60)
            self.assertIsNone(self.assertGuide("evaluate", "now", "받아쓰는 중")["action"])

    def test_every_way_an_evaluation_can_stop(self) -> None:
        self.attempt("running")  # 잠금이 없으므로 갑자기 끝난 것이다
        self.assertGuide("evaluate", "problem", "받아쓰기 단계에서 갑자기", self.AGAIN)
        self.attempt("stopped")
        self.assertGuide("evaluate", "problem", "멈췄습니다", self.AGAIN)
        self.attempt("blocked", message="받아쓰기 모델을 준비하지 못했다.", action="인터넷 연결을 확인한다.")
        found = self.assertGuide("evaluate", "problem", "끝내지 못했습니다", self.AGAIN)
        self.assertEqual(found["detail"], "받아쓰기 모델을 준비하지 못했다. 인터넷 연결을 확인한다.")
        # 학습에 이어서 한 평가가 실패해도 학습이 실패했다고 하지 않는다
        self.work("train", 1, "오류")
        self.assertGuide("evaluate", "problem", "자동 평가를 끝내지 못했습니다", self.AGAIN)

    def test_an_evaluation_that_never_started(self) -> None:
        self.work("evaluate", 3, "GPU 메모리 4000MiB 를 누가 쓰고 있다")
        self.assertIn("누가 쓰고 있다", self.assertGuide("evaluate", "problem", "시작하지 못했습니다", self.AGAIN)["detail"])

    def test_from_passing_to_serving(self) -> None:
        # 통과하면 듣고 승인
        code, out = self.run_cli(gate_check, "cand")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.assertGuide("listen", "now", "듣고 승인할 차례")["action"]["href"], "/eval/?model=cand")
        # 거절되면 이유가 화면을 옮겨도 남는다
        self.studio.project.config["approval"] = self.project.config["approval"]
        with self.assertRaises(studio_api.Problem) as caught:
            self.studio.approve("cand", json.dumps(listening(scores=(80, 20))).encode())
        self.assertEqual(self.assertGuide("listen", "problem", "승인되지 않았습니다")["detail"], str(caught.exception).replace("prod 보다", "지금 쓰는 모델보다"))
        # 승인되면 쓰기, 쓰면 끝
        self.studio.approve("cand", json.dumps(listening()).encode())
        self.assertGuide("use", "now", "쓸 수 있습니다", "/api/models/cand/promote")
        self.studio.promote("cand")
        self.assertGuide("use", "done", "쓰고 있습니다")

    def test_a_changed_reference_asks_for_another_evaluation(self) -> None:
        self.run_cli(gate_check, "cand")
        (self.project.data / "eval" / "ref.wav").write_bytes(make_wav("다른 참조 음성", seconds=5.0))
        self.assertIn("참조 음성이 바뀌", self.assertGuide("evaluate", "problem", "다시 해야", self.AGAIN)["detail"])
        with self.assertRaises(registry.Rejected):  # 안내가 승인 규칙과 같은 말을 한다
            promote.require(self.project, "cand", "base", "gate")

    def test_a_changed_service_asks_for_another_evaluation(self) -> None:
        self.run_cli(gate_check, "cand")
        registry.register(self.project, "other", *self.weights("other", 150))
        registry.change_state(self.project, "promoted", lambda state: {"prod": "other"})
        self.assertIn("지금 쓰는 모델이 다릅니다", self.assertGuide("evaluate", "problem", "다시 해야", self.AGAIN)["detail"])

    def test_a_later_attempt_that_stopped_comes_before_an_older_result(self) -> None:
        self.run_cli(gate_check, "cand")
        with mock.patch.object(registry, "now", return_value="2099-01-01T00:00:00Z"):
            self.attempt("blocked", message="막혔다", action="고친다")
        self.assertGuide("evaluate", "problem", "끝내지 못했습니다", self.AGAIN)


class RejectedTests(GuideTest):
    def test_a_rejected_model_points_to_the_reason_and_to_other_epochs(self) -> None:
        self.train(mode="silent")
        self.assertEqual(self.run_cli(gate_check, "cand")[0], 1)
        found = self.assertGuide("evaluate", "problem", "탈락")
        self.assertEqual(found["action"]["href"], "/workbench/?tab=eval&model=cand")
        self.assertEqual(found["more"]["post"], "/api/models/cand/evaluate")
        write(self.project.data / "runs" / "cand" / "checkpoints" / "index.json", "{}")
        self.assertEqual(self.guide()["more"]["href"], "/workbench/?tab=training&run=cand")


if __name__ == "__main__":
    unittest.main()
