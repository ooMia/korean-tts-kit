#!/usr/bin/env python3
"""사전 학습 모델 프로필 레지스트리(v2ProPlus · v5-turbo · v5-dev)의 테스트.

GPU·Docker·다운로드 없이 레지스트리, 하위 호환, 누락 파일 진단, Zero-Shot/파인튜닝 명령 계획,
v5 Zero-Shot 전용(finetune_maturity=unsupported) 플래그와 메타데이터 기록을 확인한다.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import engine
import pretrained_models
import promote
import registry
import retrain_job
from fakes import make_sovits_root, write
from fixtures import ReadyTest, make_snapshot


class RegistryTests(unittest.TestCase):
    def test_profiles_are_registered_with_required_fields_and_default(self) -> None:
        self.assertEqual(pretrained_models.default_profile_id(), "v2ProPlus")
        self.assertEqual(pretrained_models.profile_ids(), ("v2ProPlus", "v5-turbo", "v5-dev"))
        required = (
            "id", "label", "architecture", "pretrained_dir", "gpt_weights", "sovits_weights",
            "vocoder_weights", "supports_zero_shot", "supports_finetune", "finetune_maturity",
            "inference_steps", "notes_ko",
        )
        for profile in pretrained_models.list_profiles():
            with self.subTest(profile=profile["id"]):
                for key in required:
                    self.assertIn(key, profile)
                self.assertTrue(profile["supports_zero_shot"])
                if profile["id"] == "v2ProPlus":
                    self.assertTrue(profile["supports_finetune"])
                else:
                    self.assertFalse(profile["supports_finetune"])
                    self.assertEqual(profile["finetune_maturity"], "unsupported")
                    self.assertIsNone(profile["s2_trainer"])
                    self.assertIsNone(profile["s2_config"])
                self.assertIn(profile["architecture"], ("vits", "diffusion"))
                self.assertTrue(profile["notes_ko"])

        v2 = pretrained_models.profile("v2ProPlus")
        self.assertEqual((v2["architecture"], v2["finetune_maturity"], v2["inference_steps"]), ("vits", "stable", None))
        self.assertIsNone(v2["vocoder_weights"])
        self.assertEqual(v2["sovits_weights"], "v2Pro/s2Gv2ProPlus.pth")
        self.assertEqual(v2["gpt_weights"], "s1v3.ckpt")
        self.assertEqual(v2["s2_trainer"], "GPT_SoVITS/s2_train.py")
        self.assertIsNone(v2["zero_shot_only_notice_ko"])

        turbo = pretrained_models.profile("v5-turbo")
        self.assertEqual((turbo["architecture"], turbo["finetune_maturity"], turbo["inference_steps"]), ("diffusion", "unsupported", 4))
        self.assertEqual(turbo["version"], "v5turbo")
        self.assertEqual(turbo["sovits_weights"], "gsv-v5-pretrained/s2Gv5turbo.pth")
        self.assertEqual(turbo["vocoder_weights"], "gsv-v5-pretrained/vocoder.pth")
        self.assertIsNone(turbo["s2_trainer"])
        self.assertIsNone(turbo["experimental_notice_ko"])
        self.assertEqual(turbo["zero_shot_only_notice_ko"], "Zero-Shot 전용 · 업스트림 파인튜닝 미지원")
        self.assertIn(
            "Zero-Shot 전용 (업스트림 e91506f의 s2_train_v3_lora.py·s2_train_v3.py는 v5 파인튜닝 미지원)", turbo["notes_ko"]
        )

        dev = pretrained_models.profile("v5-dev")
        self.assertEqual((dev["version"], dev["inference_steps"], dev["finetune_maturity"]), ("v5dev", 32, "unsupported"))
        self.assertEqual(dev["sovits_weights"], "gsv-v5-pretrained/s2Gv5dev.pth")
        self.assertFalse(dev["supports_finetune"])

        # 별칭·대소문자·기본값
        self.assertEqual(pretrained_models.resolve_profile_id(None), "v2ProPlus")
        self.assertEqual(pretrained_models.resolve_profile_id(""), "v2ProPlus")
        self.assertEqual(pretrained_models.resolve_profile_id("v5turbo"), "v5-turbo")
        self.assertEqual(pretrained_models.resolve_profile_id("V5DEV"), "v5-dev")
        with self.assertRaises(pretrained_models.ProfileError):
            pretrained_models.resolve_profile_id("v9-nope")

    def test_models_root_override_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            sovits_root = base / "GPT-SoVITS"
            project = SimpleNamespace(sovits_root=sovits_root, config={"pretrained_models_root": str(base / "from-config")})
            # 1) 명시 root 가 가장 세다
            self.assertEqual(pretrained_models.models_root(project=project, root=base / "explicit", environ={}), base / "explicit")
            # 2) 환경 변수 PRETRAINED_MODELS_ROOT
            self.assertEqual(
                pretrained_models.models_root(project=project, environ={"PRETRAINED_MODELS_ROOT": str(base / "from-env")}),
                base / "from-env",
            )
            # 3) canary.json 의 pretrained_models_root (상대 경로는 sovits_root 기준)
            self.assertEqual(pretrained_models.models_root(project=project, environ={}), base / "from-config")
            relative = SimpleNamespace(sovits_root=sovits_root, config={"pretrained_models_root": "alt/pretrained"})
            self.assertEqual(pretrained_models.models_root(project=relative, environ={}), sovits_root / "alt" / "pretrained")
            # 4) 기본값: <sovits_root>/GPT_SoVITS/pretrained_models
            plain = SimpleNamespace(sovits_root=sovits_root, config={})
            self.assertEqual(pretrained_models.models_root(project=plain, environ={}), sovits_root / "GPT_SoVITS" / "pretrained_models")

    def test_inspect_profile_lists_missing_files_and_check_commands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inspected = pretrained_models.inspect_profile("v5-turbo", root=Path(tmp) / "PRETRAINED_MODELS", environ={})
        self.assertFalse(inspected["zero_shot_ready"])
        self.assertFalse(inspected["finetune_ready"])
        self.assertFalse(inspected["ok"])
        self.assertIn("gsv-v5-pretrained/s2Gv5turbo.pth", inspected["missing_zero_shot"])
        self.assertIn("gsv-v5-pretrained/vocoder.pth", inspected["missing_zero_shot"])
        self.assertIn("s1v3.ckpt", inspected["missing_zero_shot"])
        self.assertIn("chinese-hubert-base", inspected["missing_zero_shot"])
        # v5 는 Zero-Shot 전용이라 파인튜닝 쪽 누락 목록은 비고, finetune_ready 는 항상 False 다
        self.assertEqual(inspected["missing_finetune"], [])
        self.assertTrue(all(not item["required_for_finetune"] for item in inspected["files"]))
        self.assertFalse(inspected["finetune_ready"])
        self.assertIn("gsv-v5-pretrained", inspected["resolved_dir"])
        self.assertIn("gsv-v5-pretrained", inspected["check_command"])
        self.assertIn(r"F:\FDE\GPT-SOVITS\GPT_SOVITS\PRETRAINED_MODELS\gsv-v5-pretrained", inspected["check_command_windows"])
        self.assertFalse(inspected["experimental_finetune"])
        self.assertTrue(inspected["zero_shot_only"])
        self.assertEqual(inspected["zero_shot_only_notice_ko"], "Zero-Shot 전용 · 업스트림 파인튜닝 미지원")
        self.assertEqual(inspected["missing"], inspected["missing_zero_shot"])

    def test_inspect_profile_checks_present_weights_without_gpu(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sovits_root = Path(tmp) / "GPT-SoVITS"
            make_sovits_root(sovits_root)
            project = SimpleNamespace(sovits_root=sovits_root, config={})

            turbo = pretrained_models.inspect_profile("v5-turbo", project=project, environ={})
            self.assertTrue(turbo["zero_shot_ready"])
            self.assertFalse(turbo["finetune_ready"])  # Zero-Shot 전용
            self.assertTrue(turbo["ok"])  # ok 는 zero_shot_ready 기준
            self.assertEqual(turbo["missing_zero_shot"], [])
            # v5 는 speaker verification(sv) 없이도 된다
            self.assertNotIn("sv", [item["role"] for item in turbo["files"]])
            roles = {item["role"]: item for item in turbo["files"]}
            self.assertTrue(roles["sovits"]["exists"])
            self.assertEqual(Path(roles["vocoder"]["path"]).name, "vocoder.pth")
            self.assertEqual(Path(roles["gpt"]["path"]).name, "s1v3.ckpt")

            dev = pretrained_models.inspect_profile("v5-dev", project=project, environ={})
            self.assertTrue(dev["zero_shot_ready"])
            self.assertFalse(dev["finetune_ready"])

            # v2ProPlus 는 판별기(s2D)와 sv 가 추가로 필요하다
            v2 = pretrained_models.inspect_profile("v2ProPlus", project=project, environ={})
            self.assertTrue(v2["zero_shot_ready"])
            self.assertTrue(v2["finetune_ready"])
            self.assertIn("sv", [item["role"] for item in v2["files"]])
            self.assertIn("sovits_discriminator", [item["role"] for item in v2["files"]])
            (sovits_root / "GPT_SoVITS/pretrained_models/v2Pro/s2Dv2ProPlus.pth").unlink()
            v2_after = pretrained_models.inspect_profile("v2ProPlus", project=project, environ={})
            self.assertTrue(v2_after["zero_shot_ready"])  # Zero-Shot 추론에는 판별기가 필요 없다
            self.assertFalse(v2_after["finetune_ready"])
            self.assertEqual(v2_after["missing_finetune"], ["v2Pro/s2Dv2ProPlus.pth"])
            # v5 에서 vocoder 가 빠지면 Zero-Shot 도 막힌다(zero_shot_only 프로필이라 ok 도 False)
            (sovits_root / "GPT_SoVITS/pretrained_models/gsv-v5-pretrained/vocoder.pth").unlink()
            turbo_after = pretrained_models.inspect_profile("v5-turbo", project=project, environ={})
            self.assertFalse(turbo_after["zero_shot_ready"])
            self.assertFalse(turbo_after["ok"])
            self.assertIn("gsv-v5-pretrained/vocoder.pth", turbo_after["missing_zero_shot"])

    def test_command_plan_for_v2_and_v5_zero_shot_and_finetune_rejection(self) -> None:
        expected_zero = {"v2ProPlus": "base", "v5-turbo": "base-v5turbo", "v5-dev": "base-v5dev"}
        for profile_id in pretrained_models.profile_ids():
            with self.subTest(profile=profile_id):
                zero = pretrained_models.command_plan(profile_id, "zero-shot")
                self.assertEqual(zero["profile_id"], profile_id)
                self.assertEqual(zero["mode"], "zero-shot")
                self.assertFalse(zero["experimental"])
                self.assertIsNone(zero["warning_ko"])
                self.assertIsNone(zero["s2_trainer"])
                self.assertEqual(zero["metadata"], {"model_profile": profile_id, "mode": "zero-shot"})
                self.assertIn("promote.py", " ".join(zero["command"]))
                self.assertIn("register", zero["command"])
                self.assertIn(expected_zero[profile_id], zero["command"])
                self.assertIn("--model-profile", zero["command"])
                self.assertEqual(zero["command"][zero["command"].index("--mode") + 1], "zero-shot")
                self.assertIn("--prod", zero["command"])

                if profile_id != "v2ProPlus":
                    # v5 는 Zero-Shot 전용: 파인튜닝 명령 계획을 만들지 않고 거절한다
                    with self.assertRaises(pretrained_models.ProfileError) as caught:
                        pretrained_models.command_plan(profile_id, "finetune")
                    self.assertIn("Zero-Shot 전용", str(caught.exception))
                    self.assertIn("v2ProPlus", str(caught.exception))

        fine = pretrained_models.command_plan("v2ProPlus", "finetune")
        self.assertEqual(fine["mode"], "finetune")
        self.assertEqual(fine["metadata"], {"model_profile": "v2ProPlus", "mode": "finetune"})
        self.assertIn("retrain_job.py", " ".join(fine["command"]))
        self.assertIn("--model-profile", fine["command"])
        self.assertEqual(fine["command"][fine["command"].index("--model-profile") + 1], "v2ProPlus")
        self.assertFalse(fine["experimental"])
        self.assertIsNone(fine["warning_ko"])
        self.assertFalse(fine["uses_lora"])
        self.assertEqual(fine["s2_trainer"], "GPT_SoVITS/s2_train.py")
        with self.assertRaises(pretrained_models.ProfileError):
            pretrained_models.command_plan("v2ProPlus", "nope")


class ProfileCliTests(ReadyTest):
    """가짜 GPT-SoVITS 트리에서 v2/v5 명령 생성과 메타데이터 기록을 확인한다."""

    def setUp(self) -> None:
        super().setUp()
        self.snapshot = make_snapshot(self.project, 12)

    def test_dry_run_generates_v2_command_and_rejects_v5_finetune(self) -> None:
        # 기본(하위 호환): v2ProPlus
        code, out = self.run_cli(retrain_job, "--dry-run", "--verbose")
        self.assertEqual(code, 0, out)
        for word in ("1-get-text.py", "2-get-sv.py", "s2_train.py", "s1v3.ckpt", "v2ProPlus"):
            self.assertIn(word, out)
        self.assertNotIn("Zero-Shot 전용", out)

        # v5-turbo · v5-dev: Zero-Shot 전용 — 파인튜닝은 즉시 명확한 한국어 오류 + 종료 코드 2
        for profile in ("v5-turbo", "v5-dev"):
            with self.subTest(profile=profile):
                code, out = self.run_cli(retrain_job, "--dry-run", "--model-profile", profile, "--verbose")
                self.assertEqual(code, 2, out)
                self.assertIn("Zero-Shot 전용", out)
                self.assertIn("파인튜닝을 지원하지 않는다", out)
                self.assertIn("v2ProPlus", out)
                self.assertNotIn("1-get-text.py", out)
                self.assertNotIn("2-get-sv.py", out)
                self.assertNotIn("python -s", out)

    def test_v5_finetune_is_rejected_without_running_a_job(self) -> None:
        for profile in ("v5-turbo", "v5-dev"):
            with self.subTest(profile=profile):
                before = registry.manifests(self.project)
                code, out = self.run_cli(retrain_job, "--no-gate", "--model-profile", profile)
                self.assertEqual(code, 2, out)
                self.assertIn("Zero-Shot 전용", out)
                self.assertEqual(registry.manifests(self.project), before)
                runs = self.project.data / "runs"
                self.assertEqual(list(runs.glob("*")) if runs.exists() else [], [])

    def test_missing_weight_stops_with_path_guidance(self) -> None:
        (self.project.sovits_root / "GPT_SoVITS/pretrained_models/v2Pro/s2Dv2ProPlus.pth").unlink()
        code, out = self.run_cli(retrain_job, "--no-gate", "--verbose")
        self.assertEqual(code, 2, out)
        self.assertIn("s2Dv2ProPlus.pth", out)
        self.assertIn("pretrained_models", out)
        self.assertIn("확인", out)
        runs = self.project.data / "runs"
        self.assertEqual(list(runs.glob("*")) if runs.exists() else [], [])

    def test_zero_shot_register_from_profile_records_metadata_and_copies_v5_weights(self) -> None:
        code, out = self.run_cli(promote, "register", "base-v5turbo", "--model-profile", "v5-turbo", "--mode", "zero-shot")
        self.assertEqual(code, 0, out)
        manifest = registry.load_manifest(self.project, "base-v5turbo")
        config = manifest["config"]
        self.assertEqual((config["model_profile"], config["mode"], config["architecture"]), ("v5-turbo", "zero-shot", "diffusion"))
        self.assertEqual(json.loads(self.project.weights("base-v5turbo")[1].read_text(encoding="utf-8"))["voice"], 120)
        self.assertEqual(registry.events(self.project)[-1]["model_profile"], "v5-turbo")
        self.assertEqual(registry.events(self.project)[-1]["mode"], "zero-shot")

    def test_missing_profile_weight_register_refuses_with_guidance(self) -> None:
        (self.project.sovits_root / "GPT_SoVITS/pretrained_models/gsv-v5-pretrained/s2Gv5dev.pth").unlink()
        code, out = self.run_cli(promote, "register", "base-v5dev", "--model-profile", "v5-dev", "--mode", "zero-shot", "--verbose")
        self.assertEqual(code, 2, out)
        self.assertIn("s2Gv5dev.pth", out)
        self.assertIn(r"F:\FDE\GPT-SOVITS\GPT_SOVITS\PRETRAINED_MODELS\gsv-v5-pretrained", out)
        self.assertFalse(self.project.model("base-v5dev").exists())

    def test_explicit_weights_register_remains_backward_compatible_and_records_identity(self) -> None:
        gpt, sovits = self.weights("legacy", 130)
        code, out = self.run_cli(promote, "register", "legacy", "--gpt", gpt, "--sovits", sovits)
        self.assertEqual(code, 0, out)
        manifest = registry.load_manifest(self.project, "legacy")
        self.assertEqual(manifest["config"]["source"], [str(gpt), str(sovits)])
        # 명시 가중치는 기본 프로필·dataset_version 없음 → zero-shot 으로 additive 기록
        self.assertEqual((manifest["config"]["model_profile"], manifest["config"]["mode"]), ("v2ProPlus", "zero-shot"))

    def test_engine_reads_version_and_shared_paths_from_profile(self) -> None:
        port = self.project.config["engine"]["ports"][0]
        weights = self.weights("engine-check", 140)
        server = engine.Engine(self.project, port, model_profile="v5-turbo")
        self.addCleanup(server.stop)
        server.ensure(weights)
        self.assertEqual(server.profile_id, "v5-turbo")
        config = json.loads((self.project.data / "engine" / f"{port}.yaml").read_text(encoding="utf-8"))["custom"]
        self.assertEqual(config["version"], "v5turbo")
        root = self.project.sovits_root / "GPT_SoVITS/pretrained_models"
        self.assertEqual(Path(config["bert_base_path"]), root / "chinese-roberta-wwm-ext-large")
        self.assertEqual(Path(config["cnhuhbert_base_path"]), root / "chinese-hubert-base")
        # 기본 Engine 은 지금처럼 v2ProPlus 로 켜진다
        default = engine.Engine(self.project, self.project.config["engine"]["ports"][1])
        self.addCleanup(default.stop)
        self.assertEqual(default.profile_id, "v2ProPlus")


if __name__ == "__main__":
    unittest.main()
