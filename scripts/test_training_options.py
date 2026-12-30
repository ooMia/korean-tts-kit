#!/usr/bin/env python3
"""학습 옵션의 선언과 검사, 실행 기록의 공통 항목. 진짜 명령과 진짜 서버로 확인하고 학습기만 가짜다."""

from __future__ import annotations

import json
import re
import unittest
from unittest import mock

import registry
import retrain_job
from engines import run_contract, training_options
from engines.gpt_sovits import training
from engines.registry import build_training_backend
from engines.training_base import TrainingBackend
from engines.training_options import OptionsError, OptionSpec, validate
from fakes import make_sovits_root, write
from fixtures import ProjectTest, ReadyTest, make_snapshot
from test_studio_api import StudioTest

OTHER = (
    OptionSpec("speed", "속도", "number", 1.0, {"default": "x", "min": "x"}, min=0.5, note="상한은 확인 안 함"),
    OptionSpec("fast", "빠르게", "boolean", False, {"default": "x"}),
    OptionSpec("size", "크기", "choice", "s", {"default": "x", "choices": "x"}, choices=("s", "l")),
)


class DeclarationTests(ProjectTest):
    def test_a_limit_without_a_source_cannot_be_declared(self) -> None:
        for wrong in (
            {"max": 5, "source_ref": {"default": "x"}, "note": "확인 안 함"},  # 근거 없는 상한
            {"source_ref": {"default": "x"}},  # 확인하지 못했다는 말이 없다
            {"source_ref": {}, "note": "확인 안 함"},  # 기본값의 근거가 없다
        ):
            with self.subTest(wrong), self.assertRaises(ValueError):
                OptionSpec(**{"name": "a", "label": "가", "type": "integer", "default": 1, **wrong})

    def test_an_unknown_limit_is_sent_as_null_and_not_enforced(self) -> None:
        shown = OTHER[0].describe()
        self.assertIsNone(shown["max"])
        self.assertIn("확인 안 함", shown["note"])
        self.assertEqual(validate(OTHER, {"speed": 1e6})["speed"], 1e6)

    def test_the_engine_declares_the_published_ranges(self) -> None:
        specs = {spec.name: spec for spec in build_training_backend("default").options_schema(self.project)}
        ranges = {name: (spec.default, spec.min, spec.max, spec.step) for name, spec in specs.items()}
        self.assertEqual(ranges, {
            "sovits_epochs": (8, 1, 25, 1), "gpt_epochs": (15, 2, 50, 1), "batch_size": (1, 1, 40, 1),
            "text_low_lr_rate": (0.4, 0.2, 0.6, 0.05), "checkpoint_every": (0, 0, 25, 1), "gpt_checkpoint_every": (1, 0, 50, 1),
        })
        for name, spec in specs.items():
            for key, source in spec.source_ref.items():
                with self.subTest(name, key=key):
                    self.assertRegex(source, r"^(RVC-Boss/GPT-SoVITS@[0-9a-f]{40}:[\w./]+#L\d+|korean-tts-kit:[\w./-]+)$")
                    if source.startswith(training.KIT):
                        self.assertTrue((registry.ROOT / source.removeprefix(training.KIT)).is_file(), source)

    def test_the_source_is_pinned_to_the_commit_in_the_image(self) -> None:
        dockerfile = (registry.ROOT / "engines/gpt_sovits/Dockerfile").read_text(encoding="utf-8")
        self.assertIn(re.search(r"GSV_UPSTREAM_REF=(\w+)", dockerfile)[1], training.UPSTREAM)

    def test_the_defaults_follow_this_pcs_settings(self) -> None:
        self.project.config["retrain"]["gpt_epochs"] = 10
        backend = build_training_backend("default")
        self.assertEqual(backend.validate_options(self.project, {})["gpt_epochs"], 10)

    def test_every_preset_passes_its_own_schema(self) -> None:
        backend = build_training_backend("default")
        for preset in backend.option_presets(self.project):
            with self.subTest(preset.id):
                backend.validate_options(self.project, preset.options)


class ValidationTests(ProjectTest):
    def setUp(self) -> None:
        super().setUp()
        self.backend = build_training_backend("default")

    def refused(self, options: object, backend: TrainingBackend | None = None) -> list[str]:
        with self.assertRaises(OptionsError) as caught:
            (backend or self.backend).validate_options(self.project, options)
        return caught.exception.errors

    def test_missing_values_are_filled_in(self) -> None:
        self.assertEqual(self.backend.validate_options(self.project, {"gpt_epochs": 10}), {
            "sovits_epochs": 8, "gpt_epochs": 10, "batch_size": 1, "text_low_lr_rate": 0.4, "checkpoint_every": 0,
            "gpt_checkpoint_every": 1,
        })

    def test_both_ends_of_every_range(self) -> None:
        for spec in self.backend.options_schema(self.project):
            # 간격은 학습 횟수를 넘을 수 없으므로 횟수를 함께 늘려 끝값만 본다
            room = {"sovits_epochs": 25, "gpt_epochs": 50} if spec.name.endswith("checkpoint_every") else {}
            for value in (spec.min, spec.max):
                with self.subTest(spec.name, value=value):
                    self.assertEqual(self.backend.validate_options(self.project, {**room, spec.name: value})[spec.name], value)
            for value in (spec.min - spec.step, spec.max + spec.step):
                with self.subTest(spec.name, value=value):
                    errors = self.refused({**room, spec.name: value})
                    self.assertEqual(len(errors), 1, errors)
                    self.assertTrue(errors[0].startswith(f"{spec.label}: "), errors)

    def test_types_are_strict(self) -> None:
        for value in ("8", 8.0, True, None, [8], {"a": 1}, float("nan"), float("inf")):
            with self.subTest(value=value):
                self.assertIn("정수여야 한다", self.refused({"sovits_epochs": value})[0])
        for value in ("0.4", True, None, float("nan")):
            with self.subTest(value=value):
                self.assertIn("숫자여야 한다", self.refused({"text_low_lr_rate": value})[0])
        self.assertIn("너무 큰 수", self.refused({"text_low_lr_rate": 10**400})[0])
        for value in (None, [], "x", 1):
            with self.subTest(options=value):
                self.refused(value)

    def test_every_problem_is_told_at_once(self) -> None:
        self.assertEqual(len(self.refused({"sovits_epochs": 26, "gpt_epochs": 1, "nope": 1})), 3)

    def test_an_interval_longer_than_the_training(self) -> None:
        self.assertIn("음색 학습 횟수(8)", self.refused({"checkpoint_every": 9})[0])
        self.assertIn("말투 학습 횟수(15)", self.refused({"gpt_checkpoint_every": 16})[0])
        # 간격은 자기 학습의 횟수하고만 견준다
        values = self.backend.validate_options(self.project, {"checkpoint_every": 8, "gpt_epochs": 2, "gpt_checkpoint_every": 2})
        self.assertEqual((values["checkpoint_every"], values["gpt_checkpoint_every"]), (8, 2))

    def test_a_value_between_the_steps(self) -> None:
        for value in (0.25, 0.3, 0.35, 0.55):  # 이진 소수로는 0.05 의 배수가 아닌 것도 있다
            with self.subTest(value=value):
                self.assertEqual(self.backend.validate_options(self.project, {"text_low_lr_rate": value})["text_low_lr_rate"], value)
        self.assertIn("0.2부터 0.05 간격", self.refused({"text_low_lr_rate": 0.21})[0])

    def test_a_config_without_the_style_interval(self) -> None:
        del self.project.config["retrain"]["gpt_checkpoint_every"]
        self.project.config["retrain"]["checkpoint_every"] = 2
        self.assertEqual(self.backend.validate_options(self.project, {})["gpt_checkpoint_every"], 2)

    def test_an_engine_takes_only_its_own_options(self) -> None:
        class Other(type(build_training_backend("mock"))):
            def options_schema(self, project: object) -> tuple[OptionSpec, ...]:
                return OTHER

        other = Other()
        self.assertEqual(other.validate_options(self.project, {"fast": True, "size": "l"}), {"speed": 1.0, "fast": True, "size": "l"})
        self.assertIn("'gpt_epochs'", self.refused({"gpt_epochs": 10}, other)[0])
        self.assertIn("'speed'", self.refused({"speed": 1.0})[0])
        for bad in ({"fast": 1}, {"size": "m"}, {"speed": 0.4}):
            with self.subTest(bad):
                self.assertEqual(len(self.refused(bad, other)), 1)
        for name in ("mock", "http-vendor"):  # 선언한 옵션이 없으면 아무것도 받지 않는다
            backend = build_training_backend(name)
            self.assertEqual(backend.validate_options(self.project, {}), {})
            self.refused({"gpt_epochs": 10}, backend)


class CoreTests(unittest.TestCase):
    def test_every_state_has_the_same_fields(self) -> None:
        for job in ({}, {"status": "running"}, {"status": "failed", "error": "x"}, {"status": "registered"}, {"status": 3}):
            with self.subTest(job):
                self.assertEqual(tuple(run_contract.core("ft-1", job)), run_contract.CORE_FIELDS)

    def test_an_old_failure_is_not_guessed(self) -> None:
        reason = run_contract.core("ft-1", {"status": "failed", "error": "음색 학습: 종료 코드 1"})["failure_reason"]
        self.assertEqual((reason["code"], reason["message"], reason["stage"]), ("unclassified", "음색 학습: 종료 코드 1", None))

    def test_a_code_nobody_knows_cannot_be_recorded(self) -> None:
        with self.assertRaises(ValueError):
            run_contract.failure("nope", "", None)


class RunTests(ReadyTest):
    """retrain_job.py 를 실제 인자로 부른다."""

    def setUp(self) -> None:
        super().setUp()
        self.snapshot = make_snapshot(self.project, 12)

    def train(self, *args: str, **failures: str) -> tuple[int, str]:
        make_sovits_root(self.project.sovits_root, **failures)
        return self.run_cli(retrain_job, "--no-gate", *args)

    def job(self) -> dict:
        return json.loads(max((self.project.data / "runs").glob("*/job.json")).read_text(encoding="utf-8"))

    def test_the_options_reach_the_trainers_and_the_record(self) -> None:
        code, out = self.train("--options", '{"sovits_epochs": 3, "gpt_epochs": 5, "batch_size": 2, "text_low_lr_rate": 0.3}')
        self.assertEqual(code, 0, out)
        run = self.project.data / "runs" / self.job()["model_id"]
        s2 = json.loads((run / "s2.json").read_text(encoding="utf-8"))["train"]
        self.assertEqual((s2["epochs"], s2["batch_size"], s2["text_low_lr_rate"]), (3, 2, 0.3))
        s1 = (run / "s1.yaml").read_text(encoding="utf-8").splitlines()
        self.assertIn("  epochs: 5", s1)
        self.assertIn("  batch_size: 2", s1)
        core = run_contract.core(run.name, self.job())
        self.assertEqual((core["status"], core["failure_reason"], core["dataset_id"]), ("registered", None, self.snapshot.name))
        self.assertEqual(core["options_snapshot"], {
            "sovits_epochs": 3, "gpt_epochs": 5, "batch_size": 2, "text_low_lr_rate": 0.3, "checkpoint_every": 0,
            "gpt_checkpoint_every": 1,
        })
        # when: 그 실행의 조건에서 출발해 한 번 더
        code, out = self.train("--parent-run", run.name, "--options", '{"checkpoint_every": 2, "gpt_checkpoint_every": 5}')
        self.assertEqual((code, self.job()["parent_run_id"]), (0, run.name), out)
        self.assertEqual(self.job()["options_snapshot"]["gpt_epochs"], 15)
        self.assertEqual((self.job()["checkpoint_every"], self.job()["style_checkpoint_every"]), (2, 5))

    def test_wrong_input_starts_nothing(self) -> None:
        for args in (("--options", '{"gpt_epochs": 51}'), ("--options", '{"nope": 1}'), ("--options", "{"), ("--options", "[]"),
                     ("--options", "{}", "--checkpoint-every", "2"), ("--options", "{}", "--style-checkpoint-every", "2"),
                     ("--parent-run", "ft-none"), ("--parent-run", "../runs")):
            with self.subTest(args):
                self.assertEqual(self.train(*args)[0], 2)
        self.assertFalse((self.project.data / "runs").exists())

    def test_the_reason_and_the_stage_of_a_failure(self) -> None:
        cases = (
            ({"s2_train": "exit"}, "out_of_memory", "음색 학습"),  # 가짜 학습기는 CUDA out of memory 를 찍는다
            ({"s1_train": "exit"}, "out_of_memory", "말투 학습"),
            ({"1_get_text": "exit"}, "step_failed", "대본 읽기"),
            ({"3_get_semantic": "drop"}, "output_missing", "발음 단위 뽑기"),
            ({"s2_train": "unsaved"}, "output_missing", "음색 학습"),
            ({"s2_train": "silent"}, "trial_failed", "시험 합성"),
        )
        for failures, code, stage in cases:
            with self.subTest(failures):
                self.assertEqual(self.train(**failures)[0], 1)
                job = self.job()
                reason = run_contract.core("x", job)["failure_reason"]
                self.assertEqual((reason["code"], reason["stage"]), (code, stage), reason)
                self.assertEqual(reason["message"], job["error"])
                self.assertNotIn(str(self.tmp), json.dumps(job["failure_reason"], ensure_ascii=False))

    def test_a_run_that_was_stopped(self) -> None:
        make_sovits_root(self.project.sovits_root)
        with mock.patch.object(training.Job, "_wait", side_effect=SystemExit(143)), self.assertRaises(SystemExit):
            self.run_cli(retrain_job, "--no-gate")
        self.assertEqual((self.job()["failure_reason"]["code"], self.job()["failure_reason"]["stage"]), ("stopped", "대본 읽기"))


class ApiTests(StudioTest):
    def test_the_schema_is_all_the_page_needs(self) -> None:
        status, reply = self.api("GET", "/api/training/schema")
        self.assertEqual((status, reply["engine_id"], reply["trains"]), (200, "gpt-sovits", True))
        for item in reply["options_schema"]:
            self.assertLessEqual({"name", "label", "type", "default", "min", "max", "step", "choices", "advanced", "source_ref"}, set(item))
        with mock.patch.dict("os.environ", {"TTS_BACKEND": "mock"}):
            self.assertEqual(self.api("GET", "/api/training/schema")[1]["options_schema"], [])
            self.assertEqual(self.api("POST", "/api/train", {"options": {"gpt_epochs": 10}})[0], 422)

    def test_a_wrong_request_is_422_before_anything_else(self) -> None:
        for body in ({"options": {"gpt_epochs": 51}}, {"options": {"gpt_epochs": 1}}, {"options": {"gpt_epochs": "10"}}, {"options": {"nope": 1}},
                     {"options": []}, {"options": None}, {"parent_run_id": "ft-none"}, {"parent_run_id": "../x"}, {"parent_run_id": 3}, {"engine": "voxcpm2"},
                     {"mode": "zero-shot", "options": {}}):
            with self.subTest(body):
                status, reply = self.api("POST", "/api/train", body)
                self.assertEqual(status, 422, reply)
        status, reply = self.api("POST", "/api/train", {"options": {"gpt_epochs": 51, "sovits_epochs": 0}})
        self.assertEqual((reply["error"]["code"], len(reply["error"]["details"])), ("invalid_options", 2))
        # 옵션이 맞으면 그다음 조건(녹음)을 본다
        self.assertEqual(self.api("POST", "/api/train", {"engine": "gpt-sovits", "options": {"gpt_epochs": 10}})[0], 409)
        self.assertFalse(self.studio.running)

    def test_training_again_from_a_failed_run(self) -> None:
        for kind, count in (("ref", None), ("eval", None), ("train", 12)):
            self.record_all(kind, count)
        make_sovits_root(self.project.sovits_root, s2_train="exit")
        self.assertEqual(self.api("POST", "/api/train")[0], 200)
        self.finish()
        failed = self.api("GET", "/api/runs")[1]["runs"][0]
        self.assertEqual((failed["status"], failed["failure_reason"]["code"], failed["evaluation"]), ("failed", "out_of_memory", None))
        make_sovits_root(self.project.sovits_root)
        status, reply = self.api("POST", "/api/train", {"options": {"gpt_epochs": 10}, "parent_run_id": failed["run_id"]})
        self.assertEqual(status, 200, reply)
        self.finish()
        again = self.api("GET", "/api/runs")[1]["runs"][0]
        self.assertEqual((again["status"], again["parent_run_id"], again["options_snapshot"]["gpt_epochs"]), ("registered", failed["run_id"], 10))
        self.assertTrue(again["evaluation"]["passed"], again)
        self.assertEqual(again["dataset_id"], failed["dataset_id"])
        # 화면이 쓰는 상세와 배포 조건
        detail = self.api("GET", f"/api/runs/{again['run_id']}")[1]
        self.assertEqual({key: detail[key] for key in run_contract.CORE_FIELDS}, {key: again[key] for key in run_contract.CORE_FIELDS})
        gate = self.api("GET", f"/api/models/{again['run_id']}/gate")[1]
        self.assertFalse(gate["deploy_ready"])
        self.assertIn("청취 승인", gate["deploy_reasons"][0])
        self.assertIn("이미 운영", self.api("GET", "/api/models/base/gate")[1]["deploy_reasons"][0])

    def test_training_again_on_the_same_data(self) -> None:
        self.record_all("ref")
        self.record_all("eval")
        first = make_snapshot(self.project, 12)
        make_snapshot(self.project, 12, start=12)
        folder = self.project.data / "runs" / "ft-first"
        folder.mkdir(parents=True)
        registry.write_json(folder / "job.json", {"status": "failed", "error": "x", "dataset_version": first.name})
        parent = self.api("GET", "/api/runs")[1]["runs"][0]
        self.assertTrue(parent["dataset_ready"])
        for body in ({"dataset_id": first.name}, {"dataset_id": "../other", "parent_run_id": "ft-first"}, {"dataset_id": 3, "parent_run_id": "ft-first"},
                     {"dataset_id": first.name, "mode": "zero-shot"}):
            with self.subTest(body):
                self.assertEqual(self.api("POST", "/api/train", body)[0], 422)
        # when: 학습 문장을 더 녹음하지 않았어도, 새 스냅샷이 있어도 그 데이터로 한다
        make_sovits_root(self.project.sovits_root)
        body = {"dataset_id": first.name, "parent_run_id": "ft-first", "options": {"sovits_epochs": 5}}
        status, reply = self.api("POST", "/api/train", body)
        self.assertEqual(status, 200, reply)
        done = self.finish()
        self.assertEqual((done["work"]["code"], done["serving"]["prod"]), (0, "base"), done["work"]["lines"])
        again = self.api("GET", "/api/runs")[1]["runs"][0]
        self.assertEqual((again["dataset_id"], again["parent_run_id"], again["options_snapshot"]["sovits_epochs"]), (first.name, "ft-first", 5))
        # 스냅샷을 지웠으면 다른 데이터로 바꿔 돌리지 않고 멈춘다
        first.rename(first.with_name("gone"))
        self.assertEqual({run["run_id"]: run["dataset_ready"] for run in self.api("GET", "/api/runs")[1]["runs"]}["ft-first"], False)
        self.assertEqual(self.api("POST", "/api/train", body)[0], 409)

    def test_the_page_opens_only_on_this_pc(self) -> None:
        status, _, html = self.ask("GET", "/lab/", Host="localhost", Authorization="")
        self.assertEqual(status, 200)
        self.assertIn(b"/studio/lab.js", html)
        self.assertEqual(self.ask("GET", "/lab/", Host="tts.example.com")[0], 404)


if __name__ == "__main__":
    unittest.main()
