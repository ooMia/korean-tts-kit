#!/usr/bin/env python3
"""promote.py 의 테스트."""

from __future__ import annotations

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

import promote
import gate_check
import registry
from fakes import write
from fixtures import ReadyTest, listening

class PromoteTest(ReadyTest):
    def setUp(self) -> None:
        super().setUp()
        registry.register(self.project, "cand", *self.weights("cand", 101), parent="base")

    def run_ok(self, *args: str) -> str:
        code, out = self.run_cli(promote, *args)
        self.assertEqual(code, 0, out)
        return out

    def refused(self, *args: str, code: int = 1) -> str:
        """거절하고 아무것도 바꾸지 않는다."""
        before = registry.load_state(self.project), registry.manifests(self.project), registry.events(self.project)
        actual, out = self.run_cli(promote, *args)
        self.assertEqual(actual, code, out)
        self.assertEqual((registry.load_state(self.project), registry.manifests(self.project), registry.events(self.project)), before)
        return out

    def pass_gate(self, name: str = "cand", baseline: str = "base", reference: dict | None = None) -> None:
        ref = gate_check.reference_snapshot(self.project) if reference is None else reference
        registry.record_evaluation(self.project, name, gate={"passed": True, "baseline": baseline, "at": registry.now(), "reference": ref})

    def results(self, data: dict) -> str:
        return str(write(self.tmp / "eval_results.json", json.dumps(data)))

    def approve(self, name: str = "cand", baseline: str = "base") -> str:
        return self.run_ok("approve", name, "--results", self.results(listening(name, baseline)))

    def promoted(self, name: str = "cand", baseline: str = "base") -> None:
        """게이트부터 승격까지 정해진 순서로 지나온 모델."""
        self.pass_gate(name, baseline)
        self.run_ok("canary", name, "--weight", "10")
        self.approve(name, baseline)
        self.run_ok("promote", name)

    @property
    def state(self) -> dict:
        return registry.load_state(self.project)

    def status_of(self, name: str) -> str:
        return registry.load_manifest(self.project, name)["status"]


class RegisterTests(PromoteTest):
    def test_the_first_model_can_be_prod_right_away(self) -> None:
        (self.project.models / "serving.json").unlink()
        gpt, sovits = self.weights("first", 7)
        self.run_ok("register", "first", "--gpt", gpt, "--sovits", sovits, "--prod")
        self.assertEqual((self.state["prod"], self.status_of("first")), ("first", "prod"))

    def test_the_lineage_can_be_recorded(self) -> None:
        gpt, sovits = self.weights("next", 100)
        self.run_ok("register", "next", "--gpt", gpt, "--sovits", sovits, "--parent", "base", "--dataset-version", "dataset-v20260101")
        manifest = registry.load_manifest(self.project, "next")
        self.assertEqual((manifest["parent_model_id"], manifest["dataset_version"]), ("base", "dataset-v20260101"))
        self.assertEqual(manifest["config"]["source"], [str(gpt), str(sovits)])
        self.run_ok("register", "plain", "--gpt", gpt, "--sovits", sovits)
        manifest = registry.load_manifest(self.project, "plain")
        self.assertEqual((manifest["parent_model_id"], manifest["dataset_version"]), (None, None))

    def test_later_models_cannot_skip_the_canary(self) -> None:
        gpt, sovits = self.weights("next", 7)
        self.refused("register", "next", "--gpt", gpt, "--sovits", sovits, "--prod")
        self.run_ok("register", "next", "--gpt", gpt, "--sovits", sovits)
        self.assertEqual((self.state["prod"], self.status_of("next")), ("base", "staging"))


class CanaryTests(PromoteTest):
    def test_only_a_model_that_passed_against_the_current_prod_goes_out(self) -> None:
        self.assertIn("gate_check.py", self.refused("canary", "cand", "--weight", "10"))
        registry.record_evaluation(self.project, "cand", gate={"passed": False, "baseline": "base", "at": registry.now()})
        self.refused("canary", "cand", "--weight", "10")
        self.pass_gate(baseline="older")
        self.assertIn("older", self.refused("canary", "cand", "--weight", "10"))
        self.pass_gate()
        self.run_ok("canary", "cand", "--weight", "10")
        self.assertEqual((self.state["canary"], self.state["canary_weight"], self.state["prod"]), ("cand", 10, "base"))
        self.assertEqual(self.status_of("cand"), "canary")

    def test_traffic_rises_one_step_at_a_time(self) -> None:
        self.pass_gate()
        self.refused("canary", "cand", "--weight", "50")
        self.run_ok("canary", "cand", "--weight", "10")
        self.refused("canary", "cand", "--weight", "100")
        self.run_ok("canary", "cand", "--weight", "50")
        self.run_ok("canary", "cand", "--weight", "0")
        self.refused("canary", "cand", "--weight", "50")

    def test_all_traffic_needs_a_persons_approval(self) -> None:
        self.pass_gate()
        for weight in ("10", "50"):
            self.run_ok("canary", "cand", "--weight", weight)
        self.assertIn("approve", self.refused("canary", "cand", "--weight", "100"))
        self.approve()
        self.run_ok("canary", "cand", "--weight", "100")
        self.assertEqual((self.state["canary_weight"], self.state["prod"]), (100, "base"))

    def test_only_one_canary_at_a_time(self) -> None:
        # given
        registry.register(self.project, "other", *self.weights("other", 102))
        for name in ("cand", "other"):
            self.pass_gate(name)
        self.run_ok("canary", "cand", "--weight", "10")
        # when / then
        self.assertIn("rollback", self.refused("canary", "other", "--weight", "10"))
        self.run_ok("canary", "cand", "--weight", "0")
        self.run_ok("canary", "other", "--weight", "10")
        self.assertEqual((self.state["canary"], self.status_of("cand")), ("other", "archived"))

    def test_prod_is_not_a_canary_of_itself(self) -> None:
        self.pass_gate("base")
        self.refused("canary", "base", "--weight", "10")

    def test_changed_weights_are_not_sent_out(self) -> None:
        self.pass_gate()
        path = self.project.weights("cand")[0]
        path.chmod(0o644)
        write(path, "{}")
        self.assertIn("gpt.ckpt", self.refused("canary", "cand", "--weight", "10"))

    # --- D3: 참조 sha 가 없는(v1) 합격 게이트·다른 참조의 게이트는 카나리 전에 재평가 ---

    def test_a_legacy_gate_without_reference_must_be_re_evaluated(self) -> None:
        registry.record_evaluation(self.project, "cand", gate={"passed": True, "baseline": "base", "at": registry.now()})
        out = self.refused("canary", "cand", "--weight", "10")
        self.assertIn("재평가 필요", out)
        self.assertIn("참조 기록이 없다", out)
        self.assertIn("gate_check.py cand", out)
        self.assertEqual(self.state["canary"], None)

    def test_a_gate_made_with_another_reference_must_be_re_evaluated(self) -> None:
        self.pass_gate(reference={"audio": "data/eval/ref.wav", "sha256": "0" * 64, "text_sha256": "1" * 64})
        out = self.refused("canary", "cand", "--weight", "10")
        self.assertIn("재평가 필요", out)
        self.assertIn("참조 음성이 게이트 때와 다르다", out)
        self.assertEqual(self.state["canary"], None)

    def test_a_reference_recorded_gate_may_go_out(self) -> None:
        self.pass_gate()
        self.run_ok("canary", "cand", "--weight", "10")
        self.assertEqual(self.state["canary"], "cand")

    def test_a_reference_change_after_a_pass_blocks_all_traffic_and_promotion(self) -> None:
        self.pass_gate()
        self.run_ok("canary", "cand", "--weight", "10")
        self.approve()
        (self.project.data / "eval" / "ref.wav").write_bytes(
            (self.project.data / "eval" / "ref.wav").read_bytes()[:-2] + b"\x00\x00"
        )
        out = self.refused("promote", "cand")
        self.assertIn("재평가 필요", out)
        self.assertIn("참조 음성이 게이트 때와 다르다", out)
        self.assertEqual(self.state["prod"], "base")


class ForceTests(PromoteTest):
    def test_primary_can_be_forced_at_any_time(self) -> None:
        self.pass_gate()
        self.run_ok("canary", "cand", "--weight", "10")
        self.run_ok("force", "primary")
        self.assertEqual((self.state["force_target"], self.state["canary_weight"]), ("primary", 10))
        self.run_ok("force", "none")
        self.assertIsNone(self.state["force_target"])

    def test_forcing_the_canary_needs_approval_like_all_traffic(self) -> None:
        self.refused("force", "canary")
        self.pass_gate()
        self.run_ok("canary", "cand", "--weight", "10")
        self.assertIn("approve", self.refused("force", "canary"))
        self.approve()
        self.run_ok("force", "canary")
        self.assertEqual(self.state["force_target"], "canary")


class ApprovalTests(PromoteTest):
    def setUp(self) -> None:
        super().setUp()
        self.pass_gate()

    def summary(self) -> dict:
        return registry.load_manifest(self.project, "cand")["eval_summary"]["listening"]

    def test_what_a_person_heard_is_recorded(self) -> None:
        self.approve()
        found = self.summary()
        self.assertEqual((found["baseline"], found["mushra"]), ("base", {"sentences": 30, "reliable": 30, "baseline": 70.0, "candidate": 80.0}))
        self.assertEqual(found["turing"], {"sentences": 15, "undecided": 3, "accuracy": 66.7})
        self.assertEqual(found["results_sha256"], registry.sha256(self.tmp / "eval_results.json"))
        self.assertEqual(self.state["prod"], "base")

    def test_reasons_to_refuse(self) -> None:
        def change(**fields):
            return lambda data: data.update(fields)

        def rows(part: str, count: int, **fields):
            return lambda data: [row.update(fields) for row in data[part]["rows"][:count]]

        def scores(count: int, **points):
            return lambda data: [row["scores"].update(points) for row in data["mushra"]["rows"][:count]]

        def unplayed(key: str):
            return lambda data: data["mushra"]["rows"][0]["played"].update({key: False})

        cases = {
            "데모 자료": (change(demo=True), "eval-ui"),
            "다른 도구의 파일": (change(tool="x"), "eval-ui"),
            "마지막 문장을 저장하지 않음": (lambda data: data["mushra"]["rows"].pop(), "평가 완료"),
            "새 모델을 듣지 않은 문장": (unplayed("sys:cand"), "29"),
            "앵커를 듣지 않은 문장": (unplayed("anchor_low"), "29"),
            "열화를 건 채 들은 문장": (rows("mushra", 1, degradation="phone35"), "29"),
            "평가 문장이 아닌 문장": (rows("mushra", 1, sentence_id="d01"), "29"),
            "같은 문장을 두 번": (rows("mushra", 2, sentence_id="s01"), "29"),
            "사람 음성을 못 알아봄": (scores(7, hidden_ref=60), "신뢰"),
            "앵커를 높게 줌": (scores(7, anchor_low=40), "신뢰"),
            "prod 보다 나쁨": (scores(30, **{"sys:cand": 69}), "69.0"),
            "튜링 비교가 모자람": (rows("turing", 30, tts_system_id="base"), "튜링"),
        }
        for name, (spoil, word) in cases.items():
            with self.subTest(name):
                data = listening()
                spoil(data)
                self.assertIn(word, self.refused("approve", "cand", "--results", self.results(data)))

    def test_scores_from_unreliable_sentences_are_left_out(self) -> None:
        data = listening()
        for row in data["mushra"]["rows"][:6]:
            row["scores"].update({"hidden_ref": 50, "sys:cand": 0})
        self.run_ok("approve", "cand", "--results", self.results(data))
        self.assertEqual(self.summary()["mushra"], {"sentences": 30, "reliable": 24, "baseline": 70.0, "candidate": 80.0})

    def test_a_voice_people_can_still_tell_apart_may_be_approved(self) -> None:
        data = listening()
        for row in data["turing"]["rows"]:
            row["correct"] = True
        self.run_ok("approve", "cand", "--results", self.results(data))
        self.assertEqual(self.summary()["turing"]["accuracy"], 100.0)

    def test_results_for_other_models_do_not_count(self) -> None:
        self.refused("approve", "cand", "--results", self.results(listening("cand", "older")))
        self.refused("approve", "cand", "--results", self.results(listening("other")))

    def test_an_unreadable_file_is_an_input_error(self) -> None:
        self.refused("approve", "cand", "--results", str(self.tmp / "none.json"), code=2)
        self.refused("approve", "cand", "--results", str(write(self.tmp / "x.json", "not json")), code=2)
        broken = listening()
        del broken["mushra"]["rows"][0]["scores"]
        self.refused("approve", "cand", "--results", self.results(broken), code=2)

    def test_a_model_that_did_not_pass_the_gate_is_not_approved(self) -> None:
        self.pass_gate(baseline="older")
        self.refused("approve", "cand", "--results", self.results(listening()))


class PromotionTests(PromoteTest):
    def test_passing_the_gate_is_not_enough(self) -> None:
        self.pass_gate()
        self.assertIn("canary", self.refused("promote", "cand"))
        self.run_ok("canary", "cand", "--weight", "10")
        self.assertIn("approve", self.refused("promote", "cand"))

    def test_an_approved_canary_becomes_prod(self) -> None:
        self.promoted()
        self.assertEqual({**self.state, "revision": 0}, {**registry.NOTHING_SERVED, "prod": "cand", "previous_prod": "base"})
        self.assertEqual((self.status_of("cand"), self.status_of("base")), ("prod", "archived"))
        self.assertEqual(registry.events(self.project)[-1]["event"], "promoted")

    def test_a_canary_without_traffic_is_not_promoted(self) -> None:
        # given: 연속 실패로 비중이 0 이 된 카나리도 여기에 걸린다
        self.pass_gate()
        self.run_ok("canary", "cand", "--weight", "10")
        self.approve()
        self.run_ok("canary", "cand", "--weight", "0")
        # when / then
        self.refused("promote", "cand")

    def test_the_model_to_return_to_must_be_intact(self) -> None:
        self.pass_gate()
        self.run_ok("canary", "cand", "--weight", "10")
        self.approve()
        path = self.project.weights("base")[1]
        path.chmod(0o644)
        write(path, "{}")
        self.assertIn("base", self.refused("promote", "cand"))


    def test_checking_large_files_does_not_make_a_rollback_wait(self) -> None:
        # given
        check, free = registry.verify_weights, []

        def look_and_check(project: registry.Project, model_id: str) -> None:
            lock = registry.Lock(project, "state")
            free.append((model_id, lock.acquire()))
            lock.release()
            check(project, model_id)

        # when
        with mock.patch.object(registry, "verify_weights", look_and_check):
            self.promoted()
        # then
        self.assertEqual(free, [("cand", True), ("cand", True), ("base", True)])


class RollbackTests(PromoteTest):
    def test_a_canary_is_taken_down_and_prod_stays(self) -> None:
        self.pass_gate()
        self.run_ok("canary", "cand", "--weight", "10")
        self.run_ok("rollback")
        self.assertEqual({**self.state, "revision": 0}, {**registry.NOTHING_SERVED, "prod": "base"})
        self.assertEqual(self.status_of("cand"), "archived")

    def test_after_a_promotion_the_previous_prod_returns(self) -> None:
        self.promoted()
        self.run_ok("rollback")
        self.assertEqual({**self.state, "revision": 0}, {**registry.NOTHING_SERVED, "prod": "base"})
        self.assertEqual((self.status_of("base"), self.status_of("cand")), ("prod", "archived"))

    def test_a_second_rollback_goes_one_further(self) -> None:
        # given: base → cand 로 승격한 뒤 other 를 카나리로 내보냈다
        self.promoted()
        registry.register(self.project, "other", *self.weights("other", 102))
        self.pass_gate("other", "cand")
        self.run_ok("canary", "other", "--weight", "10")
        # when / then
        self.assertIn("한 번 더", self.run_ok("rollback"))
        self.assertEqual((self.state["prod"], self.state["previous_prod"]), ("cand", "base"))
        self.assertNotIn("한 번 더", self.run_ok("rollback"))
        self.assertEqual((self.state["prod"], self.state["previous_prod"]), ("base", None))
        self.refused("rollback")

    def test_a_forced_canary_is_released(self) -> None:
        self.pass_gate()
        self.run_ok("canary", "cand", "--weight", "10")
        self.approve()
        self.run_ok("force", "canary")
        self.run_ok("rollback")
        self.assertIsNone(self.state["force_target"])

    def test_a_model_that_was_taken_down_starts_again_from_ten_percent(self) -> None:
        self.promoted()
        self.run_ok("rollback")
        self.refused("promote", "cand")
        self.refused("canary", "cand", "--weight", "50")
        self.run_ok("canary", "cand", "--weight", "10")


class FollowTests(PromoteTest):
    """바꾼 상태를 게이트웨이가 따라왔는지 확인한다."""

    def serve(self, *answers: tuple[int, dict]) -> None:
        class Health(BaseHTTPRequestHandler):
            def do_GET(handler) -> None:
                status, body = answers[min(len(asked), len(answers) - 1)]
                asked.append(handler.path)
                handler.send_response(status)
                handler.end_headers()
                handler.wfile.write(json.dumps(body).encode())

            def log_message(handler, *_args) -> None: ...

        asked: list[str] = []
        server = HTTPServer(("127.0.0.1", self.project.config["gateway"]["port"]), Health)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def setUp(self) -> None:
        super().setUp()
        self.pass_gate()
        self.run_ok("canary", "cand", "--weight", "10")
        self.revision = self.state["revision"] + 1

    def test_a_stopped_gateway_is_mentioned(self) -> None:
        self.assertIn("꺼져", self.run_ok("rollback"))

    def test_the_time_until_the_gateway_follows_is_shown(self) -> None:
        old, new = {"status": "ok", "revision": self.revision - 1}, {"status": "ok", "revision": self.revision}
        self.serve((200, old), (200, old), (200, new))
        self.assertRegex(self.run_ok("rollback"), r"0\.\d\d초")

    def test_a_gateway_that_does_not_follow_is_an_alarm(self) -> None:
        self.serve((503, {"status": "loading", "revision": self.revision}))
        promote_wait, promote.FOLLOW_SEC = promote.FOLLOW_SEC, 0.5
        self.addCleanup(setattr, promote, "FOLLOW_SEC", promote_wait)
        code, out = self.run_cli(promote, "rollback")
        self.assertEqual(code, 1, out)
        self.assertEqual(self.state["canary"], None)

    def test_a_resting_gateway_follows_later(self) -> None:
        self.serve((503, {"status": "paused", "revision": self.revision}))
        self.assertIn("쉬고", self.run_ok("rollback"))


class DryRunTests(PromoteTest):
    def test_shows_the_change_without_making_it(self) -> None:
        self.pass_gate()
        self.run_ok("canary", "cand", "--weight", "10")
        before = self.state
        for args in (("--dry-run", "rollback"), ("rollback", "--dry-run"), ("canary", "cand", "--weight", "50", "--dry-run")):
            self.run_ok(*args)
        self.assertEqual(self.state, before)

    def test_the_conditions_are_checked_too(self) -> None:
        self.refused("--dry-run", "promote", "cand")

    def test_an_approval_can_be_tried(self) -> None:
        self.pass_gate()
        self.run_ok("approve", "cand", "--results", self.results(listening()), "--dry-run")
        self.assertNotIn("listening", registry.load_manifest(self.project, "cand")["eval_summary"])


class StatusTests(PromoteTest):
    def test_shows_what_is_served_and_how_it_is_doing(self) -> None:
        # given
        self.pass_gate()
        self.run_ok("canary", "cand", "--weight", "10")
        lines = [{"model": "base", "ok": True, "elapsed_sec": 1.5}] * 3 + [{"model": "cand", "ok": False, "elapsed_sec": 0.5}]
        write(self.project.request_log, "".join(json.dumps(line) + "\n" for line in lines))
        # when
        out = self.run_ok("status")
        # then
        cells = [[cell.strip() for cell in line.strip("| ").split("|")] for line in out.splitlines() if line.startswith("|")]
        rows = {row[0]: row for row in cells}
        self.assertEqual(rows["base"][1], "prod")
        self.assertEqual(rows["base"][-3:], ["3", "0", "1.5초"])
        self.assertEqual(rows["cand"][1], "canary")
        self.assertEqual(rows["cand"][-3:], ["1", "1", "-"])
        self.assertIn("10%", out)

    def test_works_before_anything_is_registered(self) -> None:
        (self.project.models / "serving.json").unlink()
        self.assertIn("prod", self.run_ok("status"))


if __name__ == "__main__":
    unittest.main()
