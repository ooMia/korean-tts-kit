#!/usr/bin/env python3
"""failure_router.py 테스트 — 가짜 엔진의 gate_check 실행으로 만든 v2 gate.json 위에서 0-GPU 프로브·라우팅을 본다."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from unittest import mock

import checkpoints
import engine
import failure_codes
import failure_router
import gate_check
import registry
import quality_gate_cli
from eval_tts import DEFAULT_SENTENCES, load_sentences
from fakes import make_wav, write
from fixtures import ReadyTest
from generate_bad_examples import synth_lowpass_34k, synth_voice, write_mono16_wav

SILENT = {"s03", "s04", "q01", "q05", "e03", "e04", "l02", "l04"}


def write_voice_base(folder: Path, sentences: list[str], *, rate: int = 16000, duration: float = 1.0) -> None:
    """기준(base) WAV 를 넓은 대역의 정상 합성음으로 채운다 — P0 의 고역 비율 검사를 통과한다."""
    voice = synth_voice(rate, duration)
    for pid in sentences:
        write_mono16_wav(folder / "base" / f"{pid}.wav", voice, rate)


class RouterTest(ReadyTest):
    def register_cand(self, name: str = "cand", voice: int = 101, *, mode=None, dataset_version: str | None = "dataset-v20260101", **behaviour) -> str:
        if mode is None:
            mode = ["ok"] + ["silent" if pid in SILENT else "ok" for pid in load_sentences(DEFAULT_SENTENCES)]
        registry.register(self.project, name, *self.weights(name, voice, mode=mode, **behaviour), parent="base",
                          dataset_version=dataset_version)
        return name

    def run_silent_gate(self, name: str = "cand") -> tuple[Path, dict]:
        self.register_cand(name)
        code, out = self.run_cli(gate_check, name)
        self.assertEqual(code, 1, out)
        folder = max((self.project.data / "gates").iterdir())
        gate = json.loads((folder / "gate.json").read_text(encoding="utf-8"))
        return folder, gate

    def routing(self, name: str = "cand", **kwargs) -> dict:
        return failure_router.routing_for_model(self.project, name, **kwargs)


class GateV2Tests(RouterTest):
    def test_silent_gate_writes_v2_contract_with_reference_snapshot(self) -> None:
        folder, gate = self.run_silent_gate()
        self.assertEqual(gate["schema_version"], 2)
        self.assertEqual(gate["model_id"], "cand")
        self.assertIs(gate["passed"], False)
        self.assertEqual(gate["baseline"], "base")
        self.assertEqual(gate["dataset_version"], "dataset-v20260101")
        self.assertEqual(gate["reference"]["sha256"], registry.sha256(self.project.data / "eval" / "ref.wav"))
        self.assertEqual(gate["reference"]["audio"], "data/eval/ref.wav")
        self.assertRegex(gate["reference"]["text_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(len(gate["baseline_takes"]), 30)
        self.assertEqual(len(gate["takes"]), 22)
        self.assertEqual(gate["metrics_evaluated"], {"cer": False, "rtf": False, "p95": False, "clarity": False, "bandwidth": False, "loudness": False})
        for missing_key in ("cer", "rtf", "p95_sec"):
            self.assertNotIn(missing_key, gate)
        self.assertEqual(set(gate["sentence_failures"]), SILENT)
        self.assertTrue(all(item["code"] == "SILENT_OUTPUT" for item in gate["sentence_failures"].values()))
        self.assertEqual(len(gate["failure_codes"]), 1)
        item = gate["failure_codes"][0]
        self.assertEqual(item["code"], "SILENT_OUTPUT")
        self.assertEqual(item["severity"], "fail")
        self.assertEqual(item["scope"]["sentences"], [pid for pid in load_sentences(DEFAULT_SENTENCES) if pid in SILENT])
        self.assertEqual(item["evidence"]["count"], 8)
        self.assertEqual(item["evidence"]["threshold_dbfs"], self.project.config["synthesis"]["silence_dbfs"])
        self.assertEqual(item["evidence"]["category_counts"], {"s": 2, "q": 2, "e": 2, "l": 2})
        self.assertLess(item["evidence"]["max_dbfs"], -90)
        self.assertEqual(item["disambiguation_probe"]["probe_id"], "P0_SAVED_WAV")
        self.assertEqual((item["target_node"], item["fallback_node"]), ("N3_CKPT", "N3_TRAIN"))
        self.assertEqual(item["route_params"]["gate_baseline"], "base")
        self.assertEqual(item["route_params"]["gate_folder"], gate["folder"])
        # manifest 요약에도 같은 failure_codes 가 들어간다(같은 객체)
        summary = registry.load_manifest(self.project, "cand")["eval_summary"]["gate"]
        self.assertEqual(summary["failure_codes"], gate["failure_codes"])
        self.assertNotIn("takes", summary)

    def test_passing_gate_records_measured_metrics_and_reference(self) -> None:
        self.register_cand("good", 102, mode="ok")
        code, out = self.run_cli(gate_check, "good")
        self.assertEqual(code, 0, out)
        gate = json.loads((max((self.project.data / "gates").iterdir()) / "gate.json").read_text(encoding="utf-8"))
        self.assertTrue(gate["passed"])
        self.assertEqual(gate["failure_codes"], [])
        self.assertEqual(gate["metrics_evaluated"]["cer"], True)
        self.assertEqual(gate["metrics_evaluated"]["rtf"], True)
        self.assertEqual(gate["metrics_evaluated"]["p95"], True)
        self.assertIn("cer", gate)
        self.assertEqual(gate["reference"]["sha256"], registry.sha256(self.project.data / "eval" / "ref.wav"))
        routing = self.routing("good")
        self.assertEqual((routing["status"], routing["primary"]), ("ok", None))
        self.assertEqual(routing["metrics_not_evaluated"], [])

    def test_mispronouncing_model_emits_cer_regression_code(self) -> None:
        self.register_cand("mumble", 103, mode="mumble")
        code, out = self.run_cli(gate_check, "mumble")
        self.assertEqual(code, 1, out)
        gate = json.loads((max((self.project.data / "gates").iterdir()) / "gate.json").read_text(encoding="utf-8"))
        codes = [item["code"] for item in gate["failure_codes"]]
        self.assertEqual(codes[0], "CER_REGRESSION")
        item = gate["failure_codes"][0]
        self.assertGreater(item["evidence"]["difference"], 1.0)
        self.assertEqual(item["evidence"]["limit_pct_point"], self.project.config["gate"]["max_cer_increase"])
        self.assertTrue(item["evidence"]["worst_sentences"])
        self.assertEqual((item["target_node"], item["fallback_node"]), ("N2_DATASET", "N3_TRAIN"))

    def test_slow_model_emits_latency_and_rtf_codes(self) -> None:
        self.register_cand("slow", 104, mode="ok", speak_sec=0.02)
        self.project.config["gate"].update(max_rtf=0.0001, max_p95_sec=0.0001)
        # 설정 파일에 반영해 CLI 가 읽게 한다
        write(self.tmp / "canary.json", json.dumps(self.project.config))
        code, out = self.run_cli(gate_check, "slow")
        self.assertEqual(code, 1, out)
        gate = json.loads((max((self.project.data / "gates").iterdir()) / "gate.json").read_text(encoding="utf-8"))
        codes = [item["code"] for item in gate["failure_codes"]]
        self.assertIn("RTF_HIGH", codes)
        self.assertIn("LATENCY_P95", codes)
        latency = next(item for item in gate["failure_codes"] if item["code"] == "LATENCY_P95")
        self.assertEqual(latency["disambiguation_probe"]["probe_id"], "P7_LATENCY_DECOMP")
        self.assertEqual(latency["evidence"]["n"], 30)
        self.assertEqual(latency["evidence"]["p95_index"], 28)

    def test_changed_weights_write_a_blocker_gate_json(self) -> None:
        self.register_cand("tampered")
        path = self.project.weights("tampered")[0]
        path.chmod(0o644)
        write(path, json.dumps({"voice": 101, "mode": "ok", "note": "바뀜"}))
        code, out = self.run_cli(gate_check, "tampered")
        self.assertEqual(code, 1, out)
        folder = max((self.project.data / "gates").iterdir())
        gate = json.loads((folder / "gate.json").read_text(encoding="utf-8"))
        self.assertEqual(gate["schema_version"], 2)
        self.assertIs(gate["passed"], False)
        self.assertEqual([item["code"] for item in gate["failure_codes"]], ["WEIGHTS_CHANGED"])
        self.assertEqual(gate["failure_codes"][0]["severity"], "blocker")
        self.assertEqual((gate["failure_codes"][0]["target_node"], gate["failure_codes"][0]["fallback_node"]), ("N3_TRAIN", "N0_ENGINE"))
        # manifest 에는 기록하지 않는다(기존 계약 유지)
        self.assertIsNone(registry.load_manifest(self.project, "tampered")["eval_summary"].get("gate"))

    def test_unreadable_baseline_writes_baseline_unreadable_gate_json(self) -> None:
        registry.register(self.project, "bad", *self.weights("bad", 90, mode="silent"), parent=None)
        registry.change_state(self.project, "test", lambda state: {"prod": "bad"})
        self.register_cand("cand")
        code, out = self.run_cli(gate_check, "cand")
        self.assertEqual(code, 1, out)
        folder = max((self.project.data / "gates").iterdir())
        gate = json.loads((folder / "gate.json").read_text(encoding="utf-8"))
        self.assertEqual([item["code"] for item in gate["failure_codes"]], ["BASELINE_UNREADABLE"])
        self.assertEqual(gate["failure_codes"][0]["severity"], "blocker")
        self.assertEqual(gate["failure_codes"][0]["target_node"], "N0_ENGINE")
        self.assertEqual(gate["failure_codes"][0]["evidence"]["baseline_model"], "bad")
        self.assertIsNone(registry.load_manifest(self.project, "cand")["eval_summary"].get("gate"))

    def test_reference_changed_during_gate_emits_ref_stale(self) -> None:
        self.register_cand("cand")
        original = gate_check.reference_snapshot
        first = original(self.project)
        other = {**first, "sha256": "b" * 64}
        calls = {"count": 0}

        def snapshots(project):
            calls["count"] += 1
            return first if calls["count"] == 1 else other

        with mock.patch.object(gate_check, "reference_snapshot", side_effect=snapshots):
            code, out = self.run_cli(gate_check, "cand")
        self.assertEqual(code, 1, out)
        gate = json.loads((max((self.project.data / "gates").iterdir()) / "gate.json").read_text(encoding="utf-8"))
        names = [item["code"] for item in gate["failure_codes"]]
        self.assertEqual(names, ["REF_STALE", "SILENT_OUTPUT"])
        stale = gate["failure_codes"][0]
        self.assertIs(stale["evidence"]["changed_during_gate"], True)
        self.assertEqual(stale["evidence"]["gate_ref"]["sha256"], first["sha256"])
        self.assertEqual(stale["evidence"]["current_ref"]["sha256"], "b" * 64)
        self.assertEqual(gate["reference_end"]["sha256"], "b" * 64)


class ProbeTests(RouterTest):
    def test_p0_saved_wav_four_states_without_a_gpu(self) -> None:
        folder, gate = self.run_silent_gate()
        rel = gate["folder"]
        sentences = gate["failure_codes"][0]["scope"]["sentences"]
        # 가짜 엔진의 200Hz 기준음은 고역이 비어 있다 → base_muffled (대역폭 불량 기준 < -42 dB)
        muffled = failure_router.probe_p0_saved_wav(self.project, "base", rel, sentences)
        self.assertEqual(muffled["result"], "base_muffled")
        self.assertEqual(muffled["thresholds"]["muffled_below_db"], quality_gate_cli.BAND_FAIL_DB)
        muffled_ratios = [item["high_ratio_db"] for item in muffled["measured"].values()
                          if item["high_ratio_db"] is not None]
        self.assertTrue(muffled_ratios)
        self.assertTrue(all(ratio < quality_gate_cli.BAND_FAIL_DB for ratio in muffled_ratios))
        # 고역이 살아 있는 정상 합성음으로 바꾸면 base_normal
        write_voice_base(folder, sentences)
        normal = failure_router.probe_p0_saved_wav(self.project, "base", rel, sentences)
        self.assertEqual(normal["result"], "base_normal")
        self.assertEqual(set(normal["measured"]), set(sentences))
        self.assertTrue(all(item["rms_dbfs"] > -40 for item in normal["measured"].values()))
        self.assertTrue(all(item["high_ratio_db"] is not None and item["high_ratio_db"] > quality_gate_cli.BAND_FAIL_DB
                            for item in normal["measured"].values()))
        # 기준 WAV 하나가 무음이면 base_silent (경계 −45 dBFS)
        (folder / "base" / "s03.wav").write_bytes(make_wav("", 0, 1.0, level=0.0))
        quiet = failure_router.probe_p0_saved_wav(self.project, "base", rel, sentences)
        self.assertEqual(quiet["result"], "base_silent")
        # 파일이 없으면 base_missing
        (folder / "base" / "q01.wav").unlink()
        missing = failure_router.probe_p0_saved_wav(self.project, "base", rel, sentences)
        self.assertEqual(missing["result"], "base_missing")
        self.assertEqual(missing["missing"], ["q01"])

    def test_p3_ref_qc_finds_bandwidth_fail_and_passes_a_clean_reference(self) -> None:
        failed = failure_router.probe_p3_ref_qc(self.project)
        self.assertEqual(failed["result"], "ref_quality_fail")
        self.assertTrue(any(check["id"] == "bandwidth" for check in failed["failed_checks"]))
        self.assertEqual(failed["baseline"]["applied"], False)
        write_mono16_wav(self.project.data / "eval" / "ref.wav", synth_voice(48000, 5.0), 48000)
        passed = failure_router.probe_p3_ref_qc(self.project)
        self.assertEqual(passed["result"], "ref_quality_ok")
        self.assertEqual(passed["failed_checks"], [])

    def test_p7_latency_decomp_separates_gateway_cold_start_outlier_and_consistent_slow(self) -> None:
        gate = {"limits": {"max_p95_sec": 10.0, "max_rtf": 1.0}, "rtf": 0.4, "p95_sec": 2.0,
                "takes": {f"ok{index:02d}": {"elapsed_sec": 2.0, "audio_sec": 5.0} for index in range(30)}}
        ok = failure_router.probe_p7_latency_decomp(self.project, gate)
        self.assertEqual(ok["result"], "ok")

        # 게이트웨이 요청만 느리다(13건 p95 60.744초 → n=13 이면 최댓값)
        self.project.request_log.parent.mkdir(parents=True, exist_ok=True)
        rows = [{"at": f"2026-01-01T00:00:{index:02d}Z", "model": "base", "chars": 20, "ok": True,
                 "elapsed_sec": 60.744 if index == 12 else 0.5} for index in range(13)]
        self.project.request_log.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
        gateway = failure_router.probe_p7_latency_decomp(self.project, gate)
        self.assertEqual(gateway["result"], "gateway_only")
        self.assertEqual(gateway["measured"]["gateway"]["base"]["p95_sec"], 60.744)

        # 게이트 자체는 정상인데 한 문장만 이상치
        self.project.request_log.unlink(missing_ok=True)
        outlier_takes = {f"ok{index:02d}": {"elapsed_sec": 1.0, "audio_sec": 5.0} for index in range(19)}
        outlier_takes["ok19"] = {"elapsed_sec": 25.0, "audio_sec": 5.0}
        outlier = failure_router.probe_p7_latency_decomp(self.project, {"limits": {"max_p95_sec": 10.0, "max_rtf": 1.0}, "takes": outlier_takes})
        self.assertEqual(outlier["result"], "single_outlier")
        self.assertIs(outlier["measured"]["p95_is_max"], False)

        # 게이트 p95·RTF·절반 이상이 모두 느리다
        slow_takes = {f"ok{index:02d}": {"elapsed_sec": 11.0, "audio_sec": 5.0} for index in range(30)}
        slow = failure_router.probe_p7_latency_decomp(self.project, {"limits": {"max_p95_sec": 10.0, "max_rtf": 1.0},
                                                                     "rtf": 2.2, "p95_sec": 11.0, "takes": slow_takes})
        self.assertEqual(slow["result"], "consistent_slow")


class CheckpointRoutingTests(RouterTest):
    """N3_CKPT 는 되감을 체크포인트가 있을 때만, 재학습은 프로브 결과를 본 뒤에만."""

    FAILED = [pid for pid in load_sentences(DEFAULT_SENTENCES) if pid in SILENT]

    def setUp(self) -> None:
        super().setUp()
        self.gate_folder, gate = self.run_silent_gate()
        self.gate_name = gate["folder"]
        write_voice_base(self.gate_folder, self.FAILED)

    def keep(self, final: bool = True) -> dict:
        """cand 를 학습한 실행이 체크포인트를 남긴 상태. 마지막 쌍은 등록한 가중치와 같다."""
        weights = self.tmp / "trained"
        for epoch, gpt in ((2, 4), (4, 8)):
            write(weights / f"cand_e{epoch}_s{epoch}.pth", f"s{epoch}")
            write(weights / f"cand-e{gpt}.ckpt", f"g{gpt}")
        if final:
            for kind, name in (("gpt", "cand-e15.ckpt"), ("sovits", "cand_e8_s8.pth")):
                (weights / name).write_bytes(self.project.weights("cand")[kind == "sovits"].read_bytes())
        return checkpoints.save(self.project, "cand", weights, dataset_version="dataset-v20260101", every=2,
                                epochs={"sovits": 8, "gpt": 15})

    def log_probe(self, probe_id: str, result: str, **extra) -> None:
        failure_router.append_routing_log(self.project, {"event": "probe", "model_id": "cand", "probe": {
            "id": probe_id, "result": result, "inputs_sha256": f"{probe_id}{extra}{result}", "gate_folder": self.gate_name,
            "ref_sha256": registry.sha256(self.project.data / "eval" / "ref.wav"), "sentences": ["s03"], "measured": {}, **extra,
        }})

    def test_a_kept_checkpoint_is_tried_before_training_again(self) -> None:
        self.keep()
        routing = self.routing()
        self.assertEqual(routing["effective"]["target_node"], "N3_CKPT")
        self.assertEqual(routing["effective"]["route_params"]["probe_id"], "P2_CKPT_PREVIEW")
        self.assertEqual(routing["effective"]["route_params"]["next_action"], "probe")
        self.assertNotIn("note", routing["effective"]["route_params"])
        self.assertIsNone(routing["effective"]["note"])
        self.assertTrue(routing["checkpoints"]["available"])
        self.assertEqual([(pair["pair_id"], pair["sha_ok"], pair["is_final"]) for pair in routing["checkpoints"]["pairs"]],
                         [("p-s2e2_gpte4", True, False), ("p-s2e4_gpte8", True, False), ("p-s2e8_gpte4", True, False),
                          ("p-s2e8_gpte8", True, False), ("p-s2e8_gpte15", True, True)])
        self.assertEqual(routing["checkpoints"]["suggested"], "p-s2e8_gpte8")  # 탈락한 마지막 쌍의 바로 앞

    def test_without_a_usable_checkpoint_it_falls_back_to_training(self) -> None:
        routing = self.routing()
        self.assertEqual((routing["effective"]["target_node"], routing["checkpoints"]["available"]), ("N3_TRAIN", False))
        self.assertIn("체크포인트 없음", routing["effective"]["route_params"]["note"])
        # 목록이 깨졌거나 파일이 바뀌었으면 되감을 수 없다
        index = self.keep()
        folder = checkpoints.folder_of(self.project, "cand")
        for item in index["tracks"]["sovits"]:
            write(folder / item["file"], "바뀜")
        self.assertEqual(self.routing()["effective"]["target_node"], "N3_TRAIN")
        write(folder / "index.json", "{")
        routing = self.routing()
        self.assertEqual((routing["effective"]["target_node"], routing["checkpoints"]["pairs"]), ("N3_TRAIN", []))
        self.assertTrue(routing["checkpoints"]["error"])

    def test_training_again_waits_for_the_one_click_probe(self) -> None:
        routing = self.routing()
        self.assertEqual((routing["manual_probe"]["probe_id"], routing["manual_probe"]["sentences"]), ("P1_BASE_REPRO", [self.FAILED[0]]))
        self.assertFalse(routing["retrain"]["allowed"])
        training = next(link for link in routing["links"] if link["node"] == "N3_TRAIN")
        self.assertEqual((training["disabled"], training["disabled_reason"]), (True, "프로브 결과를 확인한 뒤 활성화"))
        # 엔진이 실패한 프로브는 결과가 아니다. 재학습으로 넘어가지 않고 다시 누를 수 있다
        self.log_probe("P1_BASE_REPRO", "engine_error", error="CUDA out of memory")
        routing = self.routing()
        self.assertFalse(routing["retrain"]["allowed"])
        self.assertEqual(routing["manual_probe"]["last_error"], "CUDA out of memory")
        self.assertEqual((routing["probe"]["id"], routing["effective"]["branch"]), ("P0_SAVED_WAV", "base_normal"))
        self.assertIn(("P1_BASE_REPRO", "engine_error"), [(item["id"], item["result"]) for item in routing["probes"]])
        # 기준이 정상이라고 확인하면 재학습이 열린다
        self.log_probe("P1_BASE_REPRO", "base_normal")
        routing = self.routing()
        self.assertEqual((routing["probe"]["id"], routing["effective"]["branch"]), ("P1_BASE_REPRO", "base_normal"))
        self.assertEqual((routing["manual_probe"], routing["retrain"]["allowed"]), (None, True))
        self.assertFalse(any(link.get("disabled") for link in routing["links"]))
        self.assertIn("P1 기준(base)", routing["headline"])

    def test_the_fresh_base_take_decides_the_branch(self) -> None:
        for result, branch, target in (("base_silent", "base_silent_or_missing", "N1_REF"), ("base_clipped", "base_silent_or_missing", "N1_REF"),
                                       ("base_muffled", "base_muffled", "N1_REF")):
            with self.subTest(result=result):
                self.log_probe("P1_BASE_REPRO", result)
                routing = self.routing()
                self.assertEqual((routing["effective"]["branch"], routing["effective"]["target_node"]), (branch, target))
                self.assertFalse(any(link["node"] == "N3_TRAIN" for link in routing["links"]))
        self.assertEqual(failure_router._branch_token("CLIPPING", {"result": "base_clipped"}), "base_clipped_or_missing")
        # 다른 게이트나 다른 참조 음성으로 한 프로브는 쓰지 않는다
        self.log_probe("P1_BASE_REPRO", "base_normal", gate_folder="data/gates/other")
        self.log_probe("P1_BASE_REPRO", "base_normal", ref_sha256="0" * 64)
        self.assertEqual(self.routing()["effective"]["branch"], "base_muffled")

    def test_the_epoch_chosen_by_the_comparison_is_suggested_first(self) -> None:
        self.keep()
        registry.write_json(self.project.data / "runs" / "cand" / "epoch_comparison.json", {"rows": [], "suggested": ["p-s2e8_gpte4"]})
        self.assertEqual(self.routing()["checkpoints"]["suggested"], "p-s2e8_gpte4")
        self.log_probe("P2_CKPT_PREVIEW", "checkpoint_bad", pair_id="p-s2e8_gpte4")
        self.assertEqual(self.routing()["checkpoints"]["suggested"], "p-s2e8_gpte8")

    def test_previewed_checkpoints_decide_between_rewinding_and_training(self) -> None:
        self.keep()
        for style in ("gpte4", "gpte8"):  # 음색을 고정한 쌍
            self.log_probe("P2_CKPT_PREVIEW", "checkpoint_bad", pair_id=f"p-s2e8_{style}")
        self.log_probe("P2_CKPT_PREVIEW", "checkpoint_bad", pair_id="p-s2e4_gpte8")
        routing = self.routing()
        self.assertEqual((routing["effective"]["target_node"], routing["checkpoints"]["suggested"]), ("N3_CKPT", "p-s2e2_gpte4"))
        self.assertIn("P2_CKPT_PREVIEW", [item["id"] for item in routing["probes"]])
        # 실패한 미리듣기는 나쁜 체크포인트라는 뜻이 아니다
        self.log_probe("P2_CKPT_PREVIEW", "engine_error", pair_id="p-s2e2_gpte4")
        self.assertEqual(self.routing()["effective"]["target_node"], "N3_CKPT")
        # 앞선 쌍이 모두 나쁘면 그때 재학습이고, 들어 본 것이 있으므로 막지 않는다
        self.log_probe("P2_CKPT_PREVIEW", "checkpoint_bad", pair_id="p-s2e2_gpte4")
        routing = self.routing()
        self.assertEqual((routing["effective"]["target_node"], routing["effective"]["checkpoint_branch"]), ("N3_TRAIN", "all_checkpoints_bad"))
        self.assertTrue(routing["retrain"]["allowed"])
        self.assertIn("불량", routing["effective"]["note"])
        # 하나라도 정상이면 그 쌍으로 되감는다
        self.log_probe("P2_CKPT_PREVIEW", "checkpoint_ok", pair_id="p-s2e2_gpte4")
        routing = self.routing()
        self.assertEqual((routing["effective"]["target_node"], routing["effective"]["checkpoint_branch"]), ("N3_CKPT", "checkpoint_ok"))
        self.assertEqual(routing["checkpoints"]["suggested"], "p-s2e2_gpte4")


class RoutingTests(RouterTest):
    def test_silent_routing_runs_p0_automatically_and_builds_links(self) -> None:
        folder, gate = self.run_silent_gate()
        write_voice_base(folder, gate["failure_codes"][0]["scope"]["sentences"])
        routing = self.routing("cand")
        self.assertEqual((routing["status"], routing["source_kind"]), ("routed", "v2"))
        self.assertEqual(routing["gate_baseline"], "base")
        self.assertEqual(routing["primary"]["code"], "SILENT_OUTPUT")
        self.assertEqual(routing["sentences"], gate["failure_codes"][0]["scope"]["sentences"])
        self.assertEqual(routing["probe"]["id"], "P0_SAVED_WAV")
        self.assertEqual(routing["probe"]["result"], "base_normal")
        self.assertEqual(routing["effective"]["target_node"], "N3_TRAIN")
        self.assertIn("체크포인트 없음", routing["effective"]["note"])
        self.assertEqual(routing["effective"]["fallback_node"], "N3_TRAIN")
        self.assertEqual(routing["metrics_not_evaluated"], ["CER", "RTF", "p95"])
        self.assertEqual({item["id"] for item in routing["probes"]}, {"P0_SAVED_WAV", "P3_REF_QC"})
        # P3 가 참조 대역폭 불량을 찾으면 보조 코드로 CLARITY_DROP 이 붙는다
        if routing["probes"][-1]["result"] == "ref_quality_fail":
            self.assertIn("CLARITY_DROP", [item["code"] for item in routing["secondary"]])
        self.assertIn("무음 8/30", routing["headline"])
        self.assertIn("미측정", routing["headline"])
        tabs = {link["tab"] for link in routing["links"]}
        self.assertEqual(tabs, {"training", "dataset", "engine"})
        training = next(link for link in routing["links"] if link["tab"] == "training")
        from urllib.parse import parse_qs, urlparse
        query = parse_qs(urlparse(training["href"]).query)
        self.assertEqual((query["tab"], query["from"], query["model"], query["code"]), (["training"], ["eval"], ["cand"], ["SILENT_OUTPUT"]))
        self.assertEqual(query["sentences"], [",".join(routing["sentences"])])
        self.assertEqual(query["gate_baseline"], ["base"])
        # 원장: probe 2개(P0·P3) + route 1개, count=1
        log = failure_router.read_routing_log(self.project)
        self.assertEqual(len([event for event in log if event["event"] == "route"]), 1)
        self.assertEqual(len([event for event in log if event["event"] == "probe"]), 2)
        route = next(event for event in log if event["event"] == "route")
        self.assertEqual((route["count"], route["status"], route["source"]), (1, "routed", "v2"))
        self.assertEqual(route["probe"]["result"], "base_normal")
        # 같은 게이트를 다시 읽으면 새 이벤트를 남기지 않는다(프로브 캐시 포함)
        again = self.routing("cand")
        self.assertEqual((again["status"], again["count"]), ("routed", 1))
        self.assertEqual(len(failure_router.read_routing_log(self.project)), len(log))
        self.assertTrue(again["probe"].get("cached"))

    def test_base_silent_branch_routes_to_reference(self) -> None:
        folder, gate = self.run_silent_gate()
        for pid in gate["failure_codes"][0]["scope"]["sentences"]:
            (folder / "base" / f"{pid}.wav").write_bytes(make_wav("", 0, 1.0, level=0.0))
        routing = self.routing("cand")
        self.assertEqual(routing["probe"]["result"], "base_silent")
        self.assertEqual(routing["effective"]["branch"], "base_silent_or_missing")
        self.assertEqual(routing["effective"]["target_node"], "N1_REF")
        self.assertEqual(routing["effective"]["fallback_node"], "N0_ENGINE")
        self.assertEqual(routing["links"][0]["tab"], "dataset")

    def test_base_muffled_branch_routes_to_reference_instead_of_retrain(self) -> None:
        folder, gate = self.run_silent_gate()
        sentences = gate["failure_codes"][0]["scope"]["sentences"]
        # 3.4kHz 저역통과로 고역이 비어 있는 먹먹한 기준음
        muffled = synth_lowpass_34k(16000, 1.0)
        for pid in sentences:
            write_mono16_wav(folder / "base" / f"{pid}.wav", muffled, 16000)
        routing = self.routing("cand")
        self.assertEqual(routing["probe"]["id"], "P0_SAVED_WAV")
        self.assertEqual(routing["probe"]["result"], "base_muffled")
        self.assertEqual(routing["effective"]["branch"], "base_muffled")
        # 재학습(N3_CKPT/N3_TRAIN)이 아니라 참조 교체(N1_REF), 안 되면 마이크·방(N0_MIC)
        self.assertEqual(routing["effective"]["target_node"], "N1_REF")
        self.assertEqual(routing["effective"]["fallback_node"], "N0_MIC")
        self.assertEqual(routing["effective"]["route_params"]["probe_id"], "P4_BASE_NEWREF")
        self.assertIn("base_muffled", routing["headline"])
        self.assertIn("먹먹", routing["headline"])
        self.assertEqual((routing["links"][0]["tab"], routing["links"][0]["node"]), ("dataset", "N1_REF"))
        self.assertIn("참조 음성 교체", routing["links"][0]["label"])
        self.assertTrue(any(link["tab"] == "engine" and link["node"] == "N0_MIC" for link in routing["links"]))
        self.assertFalse(any(link["tab"] == "training" for link in routing["links"]))
        route = next(event for event in failure_router.read_routing_log(self.project) if event["event"] == "route")
        self.assertEqual(route["effective_target_node"], "N1_REF")
        self.assertEqual(route["probe"]["result"], "base_muffled")
        # CLIPPING 게이트도 먹먹한 기준음이면 같은 참조 교체 분기로 간다
        self.assertEqual(failure_router._branch_token("CLIPPING", {"result": "base_muffled"}), "base_muffled")

    def test_requested_baseline_mismatch_keeps_gate_baseline(self) -> None:
        self.run_silent_gate()
        routing = self.routing("cand", requested_baseline="ft-other")
        self.assertTrue(routing["baseline_guard"]["requested_differs"])
        self.assertEqual(routing["baseline_guard"]["gate_baseline"], "base")
        self.assertIn("게이트 기준(base)", routing["baseline_guard"]["message"])
        self.assertIn("게이트 기준(base)", routing["headline"])
        self.assertEqual(routing["primary"]["route_params"]["gate_baseline"], "base")
        self.assertEqual(routing["effective"]["route_params"]["gate_baseline"], "base")

    def test_reference_change_after_gate_becomes_ref_stale_primary(self) -> None:
        self.run_silent_gate()
        self.routing("cand")
        write_mono16_wav(self.project.data / "eval" / "ref.wav", synth_voice(48000, 5.0), 48000)
        routing = self.routing("cand")
        self.assertEqual(routing["primary"]["code"], "REF_STALE")
        self.assertEqual(routing["effective"]["target_node"], "N1_REF")
        self.assertEqual(routing["effective"]["fallback_node"], "N4_EVAL")
        self.assertEqual(routing["reference"]["status"], "stale")
        self.assertIn("재평가 필요", routing["headline"])
        self.assertEqual(routing["secondary"][0]["code"], "SILENT_OUTPUT")

    def test_loop_breaker_counts_second_gate_run_with_same_evidence_and_resets_on_change(self) -> None:
        folder, gate = self.run_silent_gate()
        first = self.routing("cand")
        self.assertEqual((first["status"], first["count"]), ("routed", 1))
        token = first["evidence_token"]
        # 같은 증거로 게이트를 한 번 더 돌린 것과 같다(gate.at 만 새로움)
        gate["at"] = "2026-01-02T00:00:00Z"
        (folder / "gate.json").write_text(json.dumps(gate, ensure_ascii=False), encoding="utf-8")
        second = self.routing("cand")
        self.assertEqual(second["evidence_token"], token)  # gate.at 은 토큰을 바꾸지 않는다
        self.assertEqual((second["status"], second["count"]), ("hold_blocked", 2))
        self.assertTrue(second["hold"]["active"])
        self.assertEqual(second["hold"]["code"], "SILENT_OUTPUT")
        self.assertTrue(second["hold"]["checklist"])
        self.assertIn("HOLD_BLOCKED", second["headline"])
        holds = json.loads((self.project.data / "studio" / "routing_hold.json").read_text(encoding="utf-8"))
        self.assertEqual(holds["cand"]["count"], 2)
        # 같은 게이트를 또 읽어도 count 는 그대로다
        third = self.routing("cand")
        self.assertEqual((third["status"], third["count"]), ("hold_blocked", 2))
        # 증거(데이터 스냅샷)가 바뀌면 자동 해제·evidence_changed
        manifest_path = self.project.model("cand") / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["dataset_version"] = "dataset-v20260102"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        fourth = self.routing("cand")
        self.assertEqual((fourth["status"], fourth["count"]), ("routed", 1))
        self.assertIsNone(fourth["hold"])
        self.assertNotEqual(fourth["evidence_token"], token)
        events = failure_router.read_routing_log(self.project)
        self.assertTrue(any(event["event"] == "evidence_changed" and event["model_id"] == "cand" for event in events))
        self.assertFalse(json.loads((self.project.data / "studio" / "routing_hold.json").read_text(encoding="utf-8")))

    def test_unclassified_v1_gate_without_sidecar_is_reported_not_parsed(self) -> None:
        folder, gate = self.run_silent_gate()
        v1 = {key: value for key, value in gate.items() if key not in ("failure_codes", "schema_version")}
        v1["at"] = "2026-01-01T00:00:00Z"
        (folder / "gate.json").write_text(json.dumps(v1, ensure_ascii=False), encoding="utf-8")
        manifest_path = self.project.model("cand") / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["eval_summary"]["gate"] = {key: value for key, value in v1.items() if key != "takes"}
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        routing = self.routing("cand")
        self.assertEqual((routing["status"], routing["source_kind"]), ("unclassified", "unclassified"))
        self.assertEqual(routing["primary"]["code"], "UNCLASSIFIED")
        self.assertIsNone(routing["probe"])
        self.assertIn("자동 평가를 다시", routing["headline"])


if __name__ == "__main__":
    unittest.main()
