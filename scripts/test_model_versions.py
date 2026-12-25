#!/usr/bin/env python3
"""모델 버전 고르기(model_versions.py)의 테스트. V5 는 진짜 가중치 대신 이름과 자리만 같은 가짜 파일로 흉내 낸다."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

import checkpoints
import model_versions
import promote
import registry
import retrain_job
import studio_api
from engine import Engine, EngineError
from fakes import S2_TEMPLATE, write
from fixtures import ReadyTest, make_snapshot

V5 = model_versions.get("v5turbo")

# s2_train_v3_lora.py 처럼 판별기 없이 배우고, 이름 끝에 LoRA 랭크를 붙여 저장한다
LORA_TRAINER = """import json, sys
from pathlib import Path
config = json.loads(Path(sys.argv[-1]).read_text(encoding="utf-8"))
train, folder = config["train"], Path(config["save_weight_dir"])
for epoch in range(1, train["epochs"] + 1):
    if epoch % train["save_every_epoch"] == 0:
        name = f"{config['name']}_e{epoch}_s{30 * epoch}_l{train['lora_rank']}.pth"
        (folder / name).write_text(json.dumps({"voice": 201, "epoch": epoch}), encoding="utf-8")
"""


def install_v5(root: Path) -> None:
    write(root / V5.trainer, LORA_TRAINER)
    write(root / V5.s2_config, json.dumps(S2_TEMPLATE))
    write(root / V5.sovits, json.dumps({"voice": 100, "version": "v5turbo"}))
    for path in V5.requires:
        write(root / path, "x")


class VersionTest(ReadyTest):
    overrides = {"intake": {"val_ratio": 0.3}, "gpu": {"query": [sys.executable, "-c", "print(1234)"]}}

    def install(self) -> None:
        install_v5(self.project.sovits_root)

    def names(self) -> list[str]:
        return [manifest["model_id"] for manifest in registry.manifests(self.project)]


class TrainingTests(VersionTest):
    def setUp(self) -> None:
        super().setUp()
        self.snapshot = make_snapshot(self.project, 12)

    def train(self, *args: str) -> tuple[int, str]:
        return self.run_cli(retrain_job, "--no-gate", *args)

    def run_folder(self) -> Path:
        return sorted((self.project.data / "runs").glob("*"))[-1]

    def test_v5_that_is_not_installed_stops_before_training(self) -> None:
        # given: V5 코드와 가중치가 없는 GPT-SoVITS (지금의 바탕 이미지)
        # when
        code, out = self.train("--model-version", "v5turbo")
        # then
        self.assertEqual(code, 2, out)
        for name in ("models_v5.py", "s2Gv5turbo.pth", "gsv-v5-pretrained/vocoder.pth"):
            self.assertIn(name, out)
        self.assertEqual(self.names(), ["base"])
        self.assertFalse((self.project.data / "runs").exists())

    def test_v5_is_trained_as_a_lora_without_speaker_vectors(self) -> None:
        self.install()
        before = registry.load_state(self.project)
        # when
        code, out = self.train("--model-version", "v5turbo")
        # then: webui.py 가 v5turbo 에 쓰는 학습기, 설정 파일, 값과 같다
        self.assertEqual(code, 0, out)
        run = self.run_folder()
        job = json.loads((run / "job.json").read_text(encoding="utf-8"))
        self.assertEqual(list(job["steps"]), ["1-get-text", "2-get-hubert-wav32k", "3-get-semantic", "s2_train_v3_lora", "s1_train"])
        s2 = json.loads((run / "s2.json").read_text(encoding="utf-8"))
        self.assertEqual((s2["version"], s2["model"]["version"]), ("v5turbo", "v5turbo"))
        self.assertEqual((s2["train"]["epochs"], s2["train"]["lora_rank"], s2["train"]["grad_ckpt"]), (2, 32, True))
        self.assertEqual((s2["train"]["pretrained_s2G"], s2["train"]["pretrained_s2D"]), (V5.sovits, ""))
        self.assertIn("  epochs: 15", (run / "s1.yaml").read_text(encoding="utf-8").splitlines())
        # 그리고 어느 버전인지 남기고, 서비스는 그대로다
        model = registry.manifests(self.project)[-1]
        self.assertEqual((job["version"], model_versions.of(model), model["config"]["retrain"]["lora_rank"]), ("v5turbo", "v5turbo", 32))
        self.assertEqual(set(model["config"]["pretrained_sha256"]), {"gpt", "sovits"})
        self.assertEqual(model["parent_model_id"], None)
        self.assertEqual(json.loads(self.project.weights(model["model_id"])[1].read_text(encoding="utf-8"))["epoch"], 2)
        self.assertEqual(registry.load_state(self.project), before)

    def test_the_default_training_does_not_change_when_v5_is_installed(self) -> None:
        self.install()
        code, out = self.train()
        self.assertEqual(code, 0, out)
        s2 = json.loads((self.run_folder() / "s2.json").read_text(encoding="utf-8"))
        model = registry.manifests(self.project)[-1]
        self.assertEqual((s2["version"], s2["train"]["epochs"]), ("v2ProPlus", 8))
        self.assertNotIn("lora_rank", s2["train"])
        self.assertEqual((model["parent_model_id"], model_versions.of(model)), ("base", "v2ProPlus"))

    def test_middle_checkpoints_of_a_lora_can_be_paired(self) -> None:
        # given: 이름 끝에 _l32 가 붙는 가중치
        self.install()
        # when
        code, out = self.train("--model-version", "v5turbo", "--checkpoint-every", "1")
        # then
        self.assertEqual(code, 0, out)
        run = self.run_folder().name
        index = checkpoints.load(self.project, run)
        self.assertEqual([(item["epoch"], item["step"]) for item in index["tracks"]["sovits"]], [(1, 30), (2, 60)])
        self.assertEqual([pair["pair_id"] for pair in index["pairs"]], ["p-s2e1_gpte8", "p-s2e2_gpte15"])

    def test_a_missing_lora_rank_is_reported_before_training(self) -> None:
        self.install()
        path = self.tmp / "canary.json"
        config = json.loads(path.read_text(encoding="utf-8"))
        del config["retrain_by_version"]
        write(path, json.dumps(config))
        code, out = self.train("--model-version", "v5turbo")
        self.assertEqual(code, 2, out)
        self.assertIn("lora_rank", out)

    def test_a_training_from_a_registered_v5_base_knows_its_parent(self) -> None:
        self.install()
        model_versions.register_base(self.project, "v5turbo")
        code, out = self.train("--model-version", "v5turbo")
        self.assertEqual(code, 0, out)
        self.assertEqual(registry.manifests(self.project)[-1]["parent_model_id"], "base-v5turbo")


class BaseTests(VersionTest):
    def test_the_v5_base_waits_in_staging(self) -> None:
        self.install()
        before = registry.load_state(self.project)
        code, out = self.run_cli(promote, "base", "v5turbo")
        self.assertEqual(code, 0, out)
        manifest = registry.load_manifest(self.project, "base-v5turbo")
        self.assertEqual((manifest["status"], manifest["dataset_version"], model_versions.of(manifest)), ("staging", None, "v5turbo"))
        self.assertEqual(manifest["weights_sha256"]["sovits"], registry.sha256(self.project.sovits_root / V5.sovits))
        self.assertEqual(registry.load_state(self.project), before)
        # 두 번 등록하지 않는다
        self.assertEqual(self.run_cli(promote, "base", "v5turbo")[0], 1)

    def test_a_dry_run_and_a_missing_install_register_nothing(self) -> None:
        code, out = self.run_cli(promote, "base", "v5turbo", "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn("s2Gv5turbo.pth", out)
        code, out = self.run_cli(promote, "base", "v5turbo")
        self.assertEqual(code, 2, out)
        self.assertEqual(self.names(), ["base"])

    def test_models_registered_before_versions_were_recorded_are_still_known(self) -> None:
        self.assertEqual(model_versions.of(registry.load_manifest(self.project, "base")), "v2ProPlus")
        registry.register(self.project, "by-hand", *self.weights("by-hand", 101))
        self.assertEqual(model_versions.of(registry.load_manifest(self.project, "by-hand")), None)

    def test_a_version_nobody_knows_is_an_input_error(self) -> None:
        with self.assertRaises(registry.InputError):
            model_versions.get("v9")


class EngineTests(VersionTest):
    def test_a_v5_model_is_not_loaded_into_a_gpt_sovits_without_v5(self) -> None:
        # given: V5 로 등록한 뒤 V5 를 모르는 GPT-SoVITS 로 돌아갔다. 그런 코드는 이 가중치의 버전을 잘못 짐작한다
        self.install()
        model_versions.register_base(self.project, "v5turbo")
        (self.project.sovits_root / model_versions.V5_CODE).unlink()
        engine = Engine(self.project, self.project.config["engine"]["ports"][0])
        self.addCleanup(engine.stop)
        # when / then
        with self.assertRaises(EngineError) as caught:
            engine.ensure(self.project.weights("base-v5turbo"))
        self.assertIn("models_v5.py", str(caught.exception))
        self.assertIsNone(engine.process)
        engine.ensure(self.project.weights("base"))  # v2 모델은 그대로 올라간다
        self.assertTrue(engine.has(self.project.weights("base")))

    def test_one_engine_can_switch_between_versions(self) -> None:
        self.install()
        model_versions.register_base(self.project, "v5turbo")
        engine = Engine(self.project, self.project.config["engine"]["ports"][0])
        self.addCleanup(engine.stop)
        for name in ("base", "base-v5turbo", "base"):
            engine.ensure(self.project.weights(name))
            self.assertTrue(engine.has(self.project.weights(name)))


class ApiTests(VersionTest):
    def setUp(self) -> None:
        super().setUp()
        self.studio = studio_api.Studio(self.project)

    def ask(self, method: str, path: str, body: object = None) -> dict:
        data = b"" if body is None else json.dumps(body).encode()
        return self.studio.answer(method, path, {}, lambda _limit: data).body

    def refused(self, method: str, path: str, body: object = None) -> tuple[int, str]:
        with self.assertRaises(studio_api.Problem) as caught:
            self.ask(method, path, body)
        return caught.exception.status, str(caught.exception)

    def test_the_screen_learns_what_can_be_chosen(self) -> None:
        listed = self.ask("GET", "/api/model-versions")
        self.assertEqual((listed["default"], [item["id"] for item in listed["versions"]]), ("v2ProPlus", ["v2ProPlus", "v5turbo"]))
        v2, v5 = listed["versions"]
        self.assertEqual((v2["installed"], v2["base_registered"], v5["installed"], v5["base_registered"]), (True, True, False, False))
        self.assertIn(V5.sovits, v5["missing"])
        self.install()
        self.assertEqual(self.ask("GET", "/api/model-versions")["versions"][1]["missing"], [])

    def test_registering_the_base_from_the_screen(self) -> None:
        self.assertEqual(self.refused("POST", "/api/model-versions/v5turbo/register")[0], 409)
        self.assertEqual(self.refused("POST", "/api/model-versions/v9/register")[0], 404)
        self.install()
        self.assertEqual(self.ask("POST", "/api/model-versions/v5turbo/register"), {"model_id": "base-v5turbo", "version": "v5turbo"})
        self.assertEqual(self.refused("POST", "/api/model-versions/v5turbo/register")[0], 409)
        with mock.patch.object(self.studio, "_sentences", return_value={}):  # 대본은 이 테스트와 상관없다
            versions = {model["id"]: model["version"] for model in self.ask("GET", "/api/studio")["models"]}
        self.assertEqual(versions, {"base": "v2ProPlus", "base-v5turbo": "v5turbo"})
        # 잠금을 쥔 채 끝나지 않는다: 다음 작업이 곧바로 시작된다
        self.assertTrue(self.studio.busy.acquire(timeout=1))
        self.studio.busy.release()

    def test_registering_waits_for_a_running_job(self) -> None:
        self.install()
        with mock.patch.object(studio_api.Studio, "running", new_callable=mock.PropertyMock, return_value=True):
            self.assertEqual(self.refused("POST", "/api/model-versions/v5turbo/register")[0], 409)
        self.assertEqual(self.names(), ["base"])

    def test_training_uses_the_chosen_version(self) -> None:
        with mock.patch.object(self.studio, "missing", return_value=[]), mock.patch.object(self.studio, "_start", return_value={}) as start:
            # 고르지 않았거나 기본을 고르면 지금까지와 같은 명령이다
            for body in (None, {}, {"model_version": "v2ProPlus"}):
                self.ask("POST", "/api/train", body)
                self.assertNotIn("--model-version", start.call_args.args[2])
            self.assertEqual(self.refused("POST", "/api/train", {"model_version": "v5turbo"})[0], 409)
            for body in ({"model_version": "v9"}, {"version": "v5turbo"}, ["v5turbo"], {"model_version": ["v5turbo"]}):
                self.assertEqual(self.refused("POST", "/api/train", body)[0], 422, body)
            self.install()
            self.ask("POST", "/api/train", {"model_version": "v5turbo"})
            self.assertEqual(start.call_args.args[2][-2:], ["--model-version", "v5turbo"])


class DefaultVersionTests(VersionTest):
    overrides = {**VersionTest.overrides, "engine": {"version": "v5turbo"}}

    def test_the_default_can_be_changed_in_the_settings(self) -> None:
        self.install()
        make_snapshot(self.project, 12)
        code, out = self.run_cli(retrain_job, "--no-gate")
        self.assertEqual(code, 0, out)
        self.assertEqual(model_versions.of(registry.manifests(self.project)[-1]), "v5turbo")


if __name__ == "__main__":
    unittest.main()
