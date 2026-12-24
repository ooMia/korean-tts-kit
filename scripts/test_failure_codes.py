#!/usr/bin/env python3
"""failure_codes.py · gate_migrate.py 의 순수 단위 테스트 — 8필드 계약·우선순위·억제·루프 차단기·레거시 매핑."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import failure_codes as fc
import gate_migrate

FIELDS = ["code", "severity", "scope", "evidence", "disambiguation_probe", "target_node", "fallback_node", "route_params"]
SILENT = ["s03", "s04", "q01", "q05", "e03", "e04", "l02", "l04"]
LOUDNESS = [-64, -64, -65, -66, -67, -66, -62, -64]


def silent_records() -> list[dict]:
    return [
        {"sentence": pid, "code": "SILENT_OUTPUT", "detail": {"loudness_dbfs": value, "threshold_dbfs": -50.0}}
        for pid, value in zip(SILENT, LOUDNESS)
    ]


def silent_context(**changes) -> dict:
    context = {
        "model_id": "ft-20261224-153402",
        "gate_baseline": "base",
        "dataset_version": "dataset-v20261224",
        "gate_folder": "data/gates/20261224-175057-ft-20261224-153402",
        "metrics_evaluated": {"cer": False, "rtf": False, "p95": False, "clarity": False, "bandwidth": False, "loudness": False},
        "sentence_order": list(eval_order()),
    }
    context.update(changes)
    return context


def eval_order() -> list[str]:
    return ["s01", "s02", "s03", "s04", "s05", "q01", "q02", "q03", "q04", "q05",
            "n01", "n02", "n03", "n04", "n05", "e01", "e02", "e03", "e04", "e05",
            "p01", "p02", "p03", "p04", "p05", "l01", "l02", "l03", "l04", "l05"]


class ContractTests(unittest.TestCase):
    def test_a_failure_code_has_exactly_the_eight_contract_fields(self) -> None:
        code = fc.build_failure_code("SILENT_OUTPUT", model_id="cand", gate_baseline="base",
                                     dataset_version="dataset-v1", gate_folder="data/gates/x",
                                     scope={"kind": "sentence", "sentences": ["s03"]},
                                     evidence={"count": 1})
        self.assertEqual(list(code), FIELDS)
        self.assertEqual((code["code"], code["severity"]), ("SILENT_OUTPUT", "fail"))
        self.assertEqual((code["target_node"], code["fallback_node"]), (fc.N3_CKPT, fc.N3_TRAIN))
        probe = code["disambiguation_probe"]
        self.assertEqual((probe["probe_id"], probe["required"]), ("P0_SAVED_WAV", True))
        self.assertEqual(probe["cost"], {"gpu": False, "est_sec": 1, "human": False})
        self.assertIn("question", probe)
        whens = [branch["when"] for branch in probe["branches"]]
        self.assertIn("base_normal", whens)
        self.assertIn("base_silent_or_missing", whens)
        normal = next(branch for branch in probe["branches"] if branch["when"] == "base_normal")
        self.assertEqual((normal["target_node"], normal["fallback_node"], normal["route_params"]["probe_id"]),
                         (fc.N3_CKPT, fc.N3_TRAIN, "P2_CKPT_PREVIEW"))
        params = code["route_params"]
        self.assertEqual(params["from"], "eval")
        self.assertEqual((params["model"], params["code"]), ("cand", "SILENT_OUTPUT"))
        self.assertEqual((params["gate_baseline"], params["dataset_version"]), ("base", "dataset-v1"))
        self.assertEqual(params["gate_folder"], "data/gates/x")
        self.assertEqual(params["sentences"], ["s03"])
        self.assertEqual(params["next_action"], "probe")

    def test_every_catalog_code_builds_eight_fields(self) -> None:
        for name in fc.CODES:
            with self.subTest(code=name):
                built = fc.build_failure_code(name, model_id="cand", gate_baseline="base")
                self.assertEqual(list(built), FIELDS)
                self.assertIn(built["severity"], fc.SEVERITIES)
                self.assertIn(built["target_node"], fc.NODES)

    def test_every_probe_branch_uses_enum_tokens_and_known_nodes(self) -> None:
        for name in fc.CODES:
            probe = fc.build_failure_code(name, model_id="cand")["disambiguation_probe"]
            if not probe:
                continue
            for branch in probe["branches"]:
                with self.subTest(code=name, branch=branch.get("when")):
                    self.assertRegex(branch["when"], r"^[a-z][a-z0-9_]*$")
                    self.assertIn(branch["target_node"], fc.NODES)
                    self.assertTrue(branch["fallback_node"] is None or branch["fallback_node"] in fc.NODES)


class ClassifyTests(unittest.TestCase):
    def test_eight_silent_sentences_collapse_into_one_failure_code(self) -> None:
        codes = fc.classify_records(silent_records(), silent_context())
        self.assertEqual([item["code"] for item in codes], ["SILENT_OUTPUT"])
        item = codes[0]
        self.assertEqual(list(item), FIELDS)
        self.assertEqual(item["scope"], {"kind": "sentence", "sentences": SILENT, "model_id": "ft-20261224-153402"})
        evidence = item["evidence"]
        self.assertEqual(evidence["count"], 8)
        self.assertEqual(evidence["sentences"], SILENT)
        self.assertEqual(evidence["loudness_dbfs"], dict(zip(SILENT, LOUDNESS)))
        self.assertEqual((evidence["threshold_dbfs"], evidence["min_dbfs"], evidence["max_dbfs"]), (-50.0, -67, -62))
        self.assertEqual(evidence["category_counts"], {"s": 2, "q": 2, "e": 2, "l": 2})
        self.assertEqual(item["route_params"]["sentences"], SILENT)
        # 합성 실패라 지표 코드는 없다
        self.assertNotIn("CER_REGRESSION", [c["code"] for c in codes])
        self.assertNotIn("RTF_HIGH", [c["code"] for c in codes])
        self.assertNotIn("LATENCY_P95", [c["code"] for c in codes])

    def test_clipping_keeps_run_samples_and_source(self) -> None:
        records = [
            {"sentence": "q05", "code": "CLIPPING", "detail": {"run_samples": 80, "clip_run": 8, "source": "gate"}},
        ]
        codes = fc.classify_records(records, silent_context())
        self.assertEqual(codes[0]["code"], "CLIPPING")
        self.assertEqual(codes[0]["evidence"]["run_samples"], {"q05": 80})
        self.assertEqual((codes[0]["evidence"]["clip_run"], codes[0]["evidence"]["source"]), (8, "gate"))
        self.assertEqual(codes[0]["disambiguation_probe"]["probe_id"], "P0_SAVED_WAV")

    def test_engine_errors_group_by_kind_with_evidence(self) -> None:
        records = [
            {"sentence": "s01", "code": "ENGINE_ERROR",
             "detail": {"engine_kind": "http", "http_status": 400, "message_excerpt": "엔진이 거절했다"}},
            {"sentence": "s02", "code": "ENGINE_ERROR",
             "detail": {"engine_kind": "http", "http_status": 400, "message_excerpt": "엔진이 거절했다"}},
        ]
        codes = fc.classify_records(records, silent_context())
        self.assertEqual(codes[0]["code"], "ENGINE_ERROR")
        self.assertEqual(codes[0]["severity"], "blocker")
        self.assertEqual(codes[0]["evidence"]["sentences"], ["s01", "s02"])
        self.assertEqual(codes[0]["evidence"]["engine_kind"], "http")
        self.assertEqual(codes[0]["evidence"]["http_status"], 400)
        self.assertEqual((codes[0]["target_node"], codes[0]["fallback_node"]), (fc.N0_ENGINE, fc.N1_REF))

    def test_metric_codes_only_appear_when_the_metrics_were_evaluated(self) -> None:
        records = [
            {"sentence": None, "code": "CER_REGRESSION", "detail": {"difference": 2.5, "limit_pct_point": 1.0}},
            {"sentence": None, "code": "RTF_HIGH", "detail": {"rtf": 1.4, "limit": 1.0}},
            {"sentence": None, "code": "LATENCY_P95", "detail": {"p95_sec": 12.0, "limit_sec": 10.0}},
        ]
        not_measured = fc.classify_records(records, silent_context())
        self.assertEqual(not_measured, [])
        measured = fc.classify_records(records, silent_context(
            metrics_evaluated={"cer": True, "rtf": True, "p95": True, "clarity": False, "bandwidth": False, "loudness": False}))
        self.assertEqual([item["code"] for item in measured], ["CER_REGRESSION", "LATENCY_P95", "RTF_HIGH"])
        self.assertEqual(measured[0]["severity"], "fail")

    def test_ref_stale_suppresses_routing_to_itself(self) -> None:
        records = silent_records() + [
            {"sentence": None, "code": "REF_STALE",
             "detail": {"gate_ref": {"sha256": "a" * 64}, "current_ref": {"sha256": "b" * 64}, "changed_during_gate": True}},
        ]
        codes = fc.classify_records(records, silent_context())
        self.assertEqual([item["code"] for item in codes], ["REF_STALE", "SILENT_OUTPUT"])
        primary, secondary = fc.select_primary(codes)
        self.assertEqual(primary["code"], "REF_STALE")
        self.assertEqual(primary["target_node"], fc.N1_REF)
        self.assertEqual(primary["fallback_node"], fc.N4_EVAL)
        self.assertIsNone(primary["disambiguation_probe"])
        self.assertEqual([item["code"] for item in secondary], ["SILENT_OUTPUT"])
        self.assertTrue(primary["evidence"]["changed_during_gate"])

    def test_baseline_unreadable_leaves_no_candidate_codes(self) -> None:
        records = silent_records() + [
            {"sentence": None, "code": "BASELINE_UNREADABLE",
             "detail": {"baseline_model": "base", "failures_count": 1, "first_failures": []}},
        ]
        codes = fc.classify_records(records, silent_context())
        self.assertEqual([item["code"] for item in codes], ["BASELINE_UNREADABLE"])
        self.assertEqual(codes[0]["severity"], "blocker")

    def test_incomplete_listening_is_not_a_model_regression(self) -> None:
        records = [
            {"sentence": None, "code": "LISTENING_REJECT_INCOMPLETE", "detail": {"missing": {"mushra": 10}}},
            {"sentence": None, "code": "LISTENING_REJECT_SCORE", "detail": {"mushra": {"drop": -2}}},
        ]
        codes = fc.classify_records(records, silent_context())
        self.assertEqual([item["code"] for item in codes], ["LISTENING_REJECT_INCOMPLETE"])


class PrecedenceTests(unittest.TestCase):
    def test_precedence_ranks_follow_the_spec_table(self) -> None:
        self.assertEqual(fc.precedence("BASELINE_UNREADABLE"), 0)
        self.assertEqual(fc.precedence("ENGINE_ERROR"), 0)
        self.assertEqual(fc.precedence("WEIGHTS_CHANGED"), 0)
        self.assertEqual(fc.precedence("PRECONDITION_REF"), 0)
        self.assertEqual(fc.precedence("GATE_RECORD_INCONSISTENT"), 0)
        self.assertEqual(fc.precedence("REF_STALE"), 1)
        self.assertEqual(fc.precedence("SILENT_OUTPUT"), 2)
        self.assertEqual(fc.precedence("CLIPPING"), 2)
        self.assertEqual(fc.precedence("TRANSCRIPT_MISMATCH"), 3)
        self.assertEqual(fc.precedence("CER_REGRESSION"), 3)
        self.assertEqual(fc.precedence("CLARITY_DROP", "reference"), 4)
        self.assertEqual(fc.precedence("LATENCY_P95"), 5)
        self.assertEqual(fc.precedence("RTF_HIGH"), 5)
        self.assertEqual(fc.precedence("CLARITY_DROP", "model"), 6)
        self.assertEqual(fc.precedence("LOUDNESS_DRIFT", "dataset"), 6)
        self.assertEqual(fc.precedence("LISTENING_REJECT_ROBOTIC"), 7)
        self.assertEqual(fc.precedence("CANARY_STOPPED"), 7)
        self.assertEqual(fc.precedence("LATENCY_OBSERVATION"), 8)

    def test_sort_orders_by_precedence_then_cost_node_and_name(self) -> None:
        built = [
            fc.build_failure_code("LISTENING_REJECT_SCORE", model_id="cand"),
            fc.build_failure_code("CLARITY_DROP", model_id="cand", scope={"kind": "model"}),
            fc.build_failure_code("LATENCY_P95", model_id="cand"),
            fc.build_failure_code("CLARITY_DROP", model_id="cand", scope={"kind": "reference"}),
            fc.build_failure_code("BANDWIDTH_LOW", model_id="cand", scope={"kind": "reference"}),
            fc.build_failure_code("CER_REGRESSION", model_id="cand"),
            fc.build_failure_code("SILENT_OUTPUT", model_id="cand", sentences=["s03"]),
            fc.build_failure_code("REF_STALE", model_id="cand"),
            fc.build_failure_code("BASELINE_UNREADABLE", model_id="cand"),
            fc.build_failure_code("LATENCY_OBSERVATION", model_id="cand"),
        ]
        ordered = [item["code"] for item in fc.sort_failure_codes(built)]
        self.assertEqual(ordered, [
            "BASELINE_UNREADABLE", "REF_STALE", "SILENT_OUTPUT", "CER_REGRESSION",
            "BANDWIDTH_LOW", "CLARITY_DROP", "LATENCY_P95", "CLARITY_DROP", "LISTENING_REJECT_SCORE",
            "LATENCY_OBSERVATION",
        ])

    def test_select_primary_prefers_actionable_codes_over_warnings(self) -> None:
        warn = fc.build_failure_code("CLARITY_DROP", model_id="cand", severity="warn",
                                     scope={"kind": "reference"}, evidence={"delta_db": -3})
        fail = fc.build_failure_code("SILENT_OUTPUT", model_id="cand", sentences=["s03"])
        primary, secondary = fc.select_primary([warn, fail])
        self.assertEqual(primary["code"], "SILENT_OUTPUT")
        self.assertEqual([item["code"] for item in secondary], ["CLARITY_DROP"])

    def test_effective_branch_rewrites_target_and_route_params(self) -> None:
        primary = fc.build_failure_code("SILENT_OUTPUT", model_id="cand", gate_baseline="base",
                                        dataset_version="dataset-v1", sentences=SILENT)
        normal = fc.with_effective_branch(primary, "base_normal")
        self.assertEqual((normal["target_node"], normal["fallback_node"]), (fc.N3_CKPT, fc.N3_TRAIN))
        self.assertEqual(normal["route_params"]["probe_id"], "P2_CKPT_PREVIEW")
        self.assertEqual(normal["effective_branch"], "base_normal")
        silent = fc.with_effective_branch(primary, "base_silent_or_missing")
        self.assertEqual((silent["target_node"], silent["fallback_node"]), (fc.N1_REF, fc.N0_ENGINE))
        self.assertEqual(silent["route_params"]["probe_id"], "P1_BASE_REPRO")
        self.assertEqual(silent["route_params"]["sentences"], SILENT)


class EvidenceTokenTests(unittest.TestCase):
    def token(self, **changes):
        values = {
            "dataset_version": "dataset-v1", "ref_sha256": "a" * 64,
            "weights": {"gpt": "g" * 64, "sovits": "s" * 64}, "gate_config_sha": "c" * 64,
        }
        values.update(changes)
        return fc.evidence_token(**values)

    def test_the_same_evidence_gives_the_same_token(self) -> None:
        self.assertEqual(self.token(), self.token())

    def test_each_evidence_field_changes_the_token(self) -> None:
        base = self.token()
        self.assertNotEqual(base, self.token(dataset_version="dataset-v2"))
        self.assertNotEqual(base, self.token(ref_sha256="b" * 64))
        self.assertNotEqual(base, self.token(weights={"gpt": "x" * 64, "sovits": "s" * 64}))
        self.assertNotEqual(base, self.token(gate_config_sha="d" * 64))
        self.assertNotEqual(base, self.token(checkpoint_sha="e" * 64))


class LoopBreakerTests(unittest.TestCase):
    def route(self, emission: str, token: str = "T1", code: str = "SILENT_OUTPUT", target: str = "N3_CKPT",
              count: int = 1, status: str = "routed") -> dict:
        return {"event": "route", "model_id": "cand", "code": code, "target_node": target,
                "evidence_token": token, "emission": emission, "count": count, "status": status}

    def test_same_emission_is_not_counted_twice(self) -> None:
        plan = fc.next_loop_state([], model_id="cand", code="SILENT_OUTPUT", target_node="N3_CKPT",
                                  evidence_token="T1", emission="gate-A")
        self.assertEqual((plan["count"], plan["status"], plan["new"]), (1, "routed", True))
        again = fc.next_loop_state([self.route("gate-A")], model_id="cand", code="SILENT_OUTPUT",
                                   target_node="N3_CKPT", evidence_token="T1", emission="gate-A")
        self.assertEqual((again["count"], again["status"], again["new"]), (1, "routed", False))

    def test_two_consecutive_same_evidence_and_prescription_trigger_hold(self) -> None:
        events = [self.route("gate-A")]
        second = fc.next_loop_state(events, model_id="cand", code="SILENT_OUTPUT", target_node="N3_CKPT",
                                    evidence_token="T1", emission="gate-B")
        self.assertEqual((second["count"], second["status"], second["hold_triggered"]), (2, "hold_blocked", True))
        self.assertEqual(second["reason"], "repeat")
        third = fc.next_loop_state([self.route("gate-A"), self.route("gate-B", count=2, status="hold_blocked")],
                                   model_id="cand", code="SILENT_OUTPUT", target_node="N3_CKPT",
                                   evidence_token="T1", emission="gate-C")
        self.assertEqual((third["count"], third["status"]), (3, "hold_blocked"))

    def test_changed_evidence_resets_the_count(self) -> None:
        events = [self.route("gate-A")]
        reset = fc.next_loop_state(events, model_id="cand", code="SILENT_OUTPUT", target_node="N3_CKPT",
                                   evidence_token="T2", emission="gate-B")
        self.assertEqual((reset["count"], reset["status"], reset["evidence_changed"]), (1, "routed", True))

    def test_three_different_prescriptions_on_same_evidence_trigger_oscillation_hold(self) -> None:
        events = [
            self.route("gate-A", code="SILENT_OUTPUT", target="N3_CKPT"),
            self.route("gate-A", code="CLIPPING", target="N3_CKPT"),
        ]
        plan = fc.next_loop_state(events, model_id="cand", code="CER_REGRESSION", target_node="N2_DATASET",
                                  evidence_token="T1", emission="gate-A")
        self.assertEqual((plan["count"], plan["status"], plan["reason"]), (1, "hold_blocked", "oscillation"))

    def test_other_model_events_are_ignored(self) -> None:
        events = [{**self.route("gate-A"), "model_id": "other"}]
        plan = fc.next_loop_state(events, model_id="cand", code="SILENT_OUTPUT", target_node="N3_CKPT",
                                  evidence_token="T1", emission="gate-A")
        self.assertEqual((plan["count"], plan["status"], plan["new"]), (1, "routed", True))

    def test_hold_message_and_checklist_name_the_code(self) -> None:
        self.assertIn("2번", fc.hold_message(2, "repeat"))
        self.assertIn("같은 증거로", fc.hold_message(3, "oscillation"))
        self.assertTrue(any("quality_gate_cli" in line for line in fc.checklist_for("SILENT_OUTPUT")))
        self.assertTrue(fc.checklist_for("LISTENING_REJECT_ROBOTIC"))


class GateMigrateTests(unittest.TestCase):
    REASONS = [
        "s03: 무음이 돌아왔다(-64 dBFS)", "s04: 무음이 돌아왔다(-64 dBFS)", "q01: 무음이 돌아왔다(-65 dBFS)",
        "q05: 무음이 돌아왔다(-66 dBFS)", "e03: 무음이 돌아왔다(-67 dBFS)", "e04: 무음이 돌아왔다(-66 dBFS)",
        "l02: 무음이 돌아왔다(-62 dBFS)", "l04: 무음이 돌아왔다(-64 dBFS)",
    ]

    def v1(self) -> dict:
        return {
            "passed": False, "baseline": "base", "at": "2026-12-24T17:53:18Z",
            "folder": "data/gates/20261224-175057-ft-20261224-153402",
            "limits": {"max_cer_increase": 1.0, "max_rtf": 1.0, "max_p95_sec": 10.0, "clip_run": 8},
            "reasons": list(self.REASONS),
            "takes": {f"ok{index:02d}": {"elapsed_sec": 1.0, "audio_sec": 2.0} for index in range(22)},
        }

    def test_legacy_v1_gate_maps_to_silent_output_without_metric_codes(self) -> None:
        sidecar = gate_migrate.classify_legacy(self.v1(), model_id="ft-20261224-153402", silence_dbfs=-50.0)
        self.assertEqual(sidecar["source"], "legacy_mapped")
        self.assertEqual(sidecar["gate_at"], "2026-12-24T17:53:18Z")
        self.assertIsNone(sidecar["reference"])
        self.assertFalse(sidecar["reference_recorded"])
        self.assertEqual(sidecar["metrics_evaluated"]["cer"], False)
        self.assertEqual(len(sidecar["sentence_failures"]), 8)
        codes = sidecar["failure_codes"]
        self.assertEqual([item["code"] for item in codes], ["SILENT_OUTPUT"])
        evidence = codes[0]["evidence"]
        self.assertEqual(evidence["count"], 8)
        self.assertEqual(evidence["sentences"], SILENT)
        self.assertEqual((evidence["min_dbfs"], evidence["max_dbfs"], evidence["threshold_dbfs"]), (-67.0, -62.0, -50.0))
        self.assertEqual(evidence["category_counts"], {"s": 2, "q": 2, "e": 2, "l": 2})
        self.assertEqual(list(codes[0]), FIELDS)
        self.assertEqual(codes[0]["target_node"], "N3_CKPT")

    def test_v2_gate_needs_no_migration(self) -> None:
        gate = self.v1()
        gate["failure_codes"] = []
        self.assertIsNone(gate_migrate.classify_legacy(gate, model_id="cand"))

    def test_reason_templates_map_to_their_codes(self) -> None:
        cases = {
            "q05: 클리핑(최대 진폭에 80샘플 이어서 붙었다)": "CLIPPING",
            "CER 이 +2.5%p 달라졌다(기준 +1.0%p 이내)": "CER_REGRESSION",
            "RTF 가 1.2 이다(기준 1.0 이내)": "RTF_HIGH",
            "응답 시간 p95 가 12.0초다(기준 10.0초 이내)": "LATENCY_P95",
            "기준 모델이 문장을 다 읽지 못해 비교할 수 없다(base). s03: 무음이 돌아왔다(-64 dBFS)": "BASELINE_UNREADABLE",
            "등록한 파일과 다르다: gpt.ckpt. 이 모델은 쓸 수 없다.": "WEIGHTS_CHANGED",
            "비교할 prod 모델이 없다: promote.py register": "PRECONDITION_NO_PROD",
            "참조 음성과 그 대본이 필요하다. 없는 파일: ref.wav": "PRECONDITION_REF",
            "받아쓰기 도구가 없다: pip install faster-whisper": "PRECONDITION_TOOL",
            "지금 서비스하는 모델이다: base. 비교할 새 모델을 지정한다.": "PRECONDITION_IS_PROD",
            "평가를 기다리는 staging 모델이 없다. 먼저 retrain_job.py": "PRECONDITION_NO_STAGING",
            "등록되지 않은 모델이다: ghost": "PRECONDITION_UNKNOWN_MODEL",
            "청취 평가 세트를 만들지 못했다: boom": "LISTENING_SETUP_FAILED",
            "s03: 엔진이 거절했다(400): boom": "ENGINE_ERROR",
            "s03: 엔진이 30초 안에 답하지 않았다": "ENGINE_ERROR",
            "준비: 엔진이 켜지지 않는다 / log": "ENGINE_ERROR",
            "준비: 포트를 다른 프로그램이 쓰고 있다: 9880": "ENGINE_ERROR",
        }
        for reason, expected in cases.items():
            with self.subTest(reason=reason):
                mapped = gate_migrate._map_reason(reason)
                self.assertEqual(mapped["code"], expected)

    def test_cli_dry_run_then_write_sidecar_and_read_it_back(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary) / "20261224-175057-ft-20261224-153402"
            folder.mkdir()
            gate = self.v1()
            gate["folder"] = str(folder)
            gate_path = folder / "gate.json"
            gate_path.write_text(json.dumps(gate, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(gate_migrate.main([str(folder)]), 0)
            self.assertFalse((folder / "gate.classified.json").exists())
            self.assertEqual(gate_migrate.main([str(folder), "--write", "--model", "ft-20261224-153402"]), 0)
            self.assertTrue((folder / "gate.classified.json").is_file())
            # 원본 gate.json 은 그대로다
            self.assertEqual(json.loads(gate_path.read_text(encoding="utf-8"))["reasons"], self.REASONS)
            loaded = gate_migrate.read_sidecar(gate_path, gate)
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded["failure_codes"][0]["code"], "SILENT_OUTPUT")
            # 게이트 at 이 바뀌면 사이드카는 무효(재생성 대상)
            self.assertIsNone(gate_migrate.read_sidecar(gate_path, {**gate, "at": "2026-12-25T00:00:00Z"}))
            self.assertEqual(gate_migrate.main([str(Path(temporary) / "nothing")]), 2)


if __name__ == "__main__":
    unittest.main()
