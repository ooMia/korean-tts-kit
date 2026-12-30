#!/usr/bin/env python3
"""retrain_job.py 의 테스트. 학습 스크립트 자리에는 같은 이름의 결과 파일만 남기는 가짜를 둔다."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import checkpoints
import gate_check
import intake
import registry
import retrain_job
from engines.gpt_sovits import training
from fakes import make_sovits_root, write
from fixtures import ReadyTest, make_project, make_snapshot
from registry import Lock


class RetrainTest(ReadyTest):
    overrides = {"intake": {"val_ratio": 0.3}, "gpu": {"query": [sys.executable, "-c", "print(1234)"]}}

    def setUp(self) -> None:
        super().setUp()
        self.snapshot = make_snapshot(self.project, 12)

    def train(self, *args: str, **failures: str) -> tuple[int, str]:
        make_sovits_root(self.project.sovits_root, **failures)
        return self.run_cli(retrain_job, "--no-gate", *args)

    def runs(self) -> list[Path]:
        return sorted((self.project.data / "runs").glob("*"))

    def record(self) -> dict:
        return json.loads((self.runs()[-1] / "job.json").read_text(encoding="utf-8"))

    def service(self) -> tuple:
        """재학습이 건드리면 안 되는 것."""
        return registry.load_state(self.project), registry.manifests(self.project)


class TrainingTests(RetrainTest):
    def test_a_finished_training_waits_in_staging(self) -> None:
        # given
        before = registry.load_state(self.project)
        # when
        code, out = self.train()
        # then
        self.assertEqual(code, 0, out)
        model = registry.manifests(self.project)[-1]
        self.assertEqual(model["status"], "staging")
        self.assertEqual((model["dataset_version"], model["parent_model_id"]), (self.snapshot.name, "base"))
        self.assertEqual([json.loads(p.read_text(encoding="utf-8"))["voice"] for p in self.project.weights(model["model_id"])], [201, 201])
        self.assertEqual(registry.load_state(self.project), before)
        self.assertEqual(self.record()["status"], "registered")
        self.assertIn(model["model_id"], out)

    def test_the_manifest_keeps_everything_needed_to_repeat_the_training(self) -> None:
        self.train()
        config = registry.manifests(self.project)[-1]["config"]
        self.assertEqual(config["retrain"], self.project.config["retrain"])
        self.assertEqual((config["version"], config["is_half"]), ("v2ProPlus", True))
        self.assertEqual(config["snapshot_sha256"], registry.sha256(self.snapshot / intake.SUMS))
        self.assertEqual(config["pretrained_sha256"]["gpt"], registry.sha256(self.project.weights("base")[0]))
        self.assertEqual(set(config["pretrained_sha256"]), {"gpt", "sovits", "sovits_d"})

    def test_only_the_training_side_is_used(self) -> None:
        self.train()
        lines = (self.runs()[-1] / "train.list").read_text(encoding="utf-8").splitlines()
        items = intake.verify_snapshot(self.snapshot)["artifacts"]
        train = [a for a in items if a["split"] == "train"]
        self.assertTrue(0 < len(train) < len(items))
        self.assertEqual(lines, [f"{self.snapshot / a['path']}|speaker1|ko|{a['text']}" for a in train])

    def test_the_trainers_get_this_projects_settings(self) -> None:
        self.train()
        run = self.runs()[-1]
        s2 = json.loads((run / "s2.json").read_text(encoding="utf-8"))
        s1 = (run / "s1.yaml").read_text(encoding="utf-8")
        self.assertEqual((s2["train"]["epochs"], s2["train"]["batch_size"], s2["train"]["seed"]), (8, 1, 1234))
        self.assertEqual(s2["model"]["version"], "v2ProPlus")
        for line in ("  epochs: 15", "  batch_size: 1", "  seed: 1234", "  precision: 16-mixed", "  max_sec: 54"):
            self.assertIn(line, s1.splitlines())
        self.assertNotIn("  epochs: 20", s1.splitlines())

    def test_time_and_gpu_memory_of_each_step_are_recorded(self) -> None:
        _, out = self.train()
        steps = self.record()["steps"]
        self.assertEqual(list(steps), ["1-get-text", "2-get-hubert-wav32k", "2-get-sv", "3-get-semantic", "s2_train", "s1_train"])
        for name, step in steps.items():
            with self.subTest(step=name):
                self.assertGreater(step["seconds"], 0)
                self.assertEqual(step["peak_mib"], 1234)
        self.assertIn("1234MiB", out)

    def test_a_gpu_that_cannot_be_read_for_a_moment_does_not_stop_the_training(self) -> None:
        # given: 학습하는 동안만 답하지 않는 nvidia-smi
        work = f"{self.project.data}/runs/*/"
        config = json.loads((self.tmp / "canary.json").read_text(encoding="utf-8"))
        config["gpu"]["query"] = [sys.executable, "-c", f"""import glob, sys
sys.exit(1) if glob.glob({work + "train.list"!r}) and not glob.glob({work + "work/weights/*.ckpt"!r}) else print(0)"""]
        write(self.tmp / "canary.json", json.dumps(config))
        # when
        code, out = self.train()
        # then
        self.assertEqual(code, 0, out)
        self.assertEqual(self.record()["steps"]["s2_train"]["peak_mib"], 0)

    def test_bulky_files_are_removed_after_registration(self) -> None:
        self.train()
        self.assertEqual(sorted(p.name for p in self.runs()[-1].iterdir()), ["checkpoints", "job.json", "job.log", "s1.yaml", "s2.json", "train.list"])
        self.assertEqual(self.train("--checkpoint-every", "0")[0], 0)
        self.assertNotIn("checkpoints", [p.name for p in self.runs()[-1].iterdir()])


class CheckpointTests(RetrainTest):
    """중간 체크포인트(retrain.checkpoint_every, gpt_checkpoint_every). 기본은 말투만 에포크마다 남긴다."""

    def folder(self) -> Path:
        return self.runs()[-1] / "checkpoints"

    def index(self) -> dict:
        return json.loads((self.folder() / "index.json").read_text(encoding="utf-8"))

    def job(self, **settings) -> training.Job:
        make_sovits_root(self.project.sovits_root)
        self.project.config["retrain"].update(settings)
        return training.Job(self.project, self.snapshot, intake.verify_snapshot(self.snapshot))

    def test_every_style_epoch_and_the_last_voice_are_kept_by_default(self) -> None:
        # when
        code, out = self.train()
        # then: 말투는 1~15 가 모두, 음색은 마지막만 남고, 어느 쪽도 마지막 에포크를 놓치지 않는다
        self.assertEqual(code, 0, out)
        run, index = self.runs()[-1], self.index()
        self.assertEqual([item["epoch"] for item in index["tracks"]["gpt"]], list(range(1, 16)))
        self.assertEqual([item["epoch"] for item in index["tracks"]["sovits"]], [8])
        s2 = json.loads((run / "s2.json").read_text(encoding="utf-8"))
        self.assertEqual(s2["train"]["save_every_epoch"], 8)
        self.assertIn("  save_every_n_epoch: 1", (run / "s1.yaml").read_text(encoding="utf-8").splitlines())
        self.assertNotIn("배수가 아니다", out)
        # then: 음색을 고정하고 말투만 바꾼 쌍이 에포크마다 하나씩 있다
        self.assertEqual(list(checkpoints.style_pairs(index)), list(range(1, 16)))
        self.assertEqual({pair["sovits"] for pair in index["pairs"]}, {index["tracks"]["sovits"][0]["file"]})
        # then: 등록한 모델은 아무것도 남기지 않을 때와 같은 마지막 쌍이다
        self.assertEqual(registry.manifests(self.project)[-1]["weights_sha256"], {
            "gpt": index["tracks"]["gpt"][-1]["sha256"], "sovits": index["tracks"]["sovits"][-1]["sha256"]})
        self.assertEqual(self.record()["registered_epochs"], {"gpt": 15, "sovits": 8})
        self.assertEqual((index["checkpoint_every"], index["style_checkpoint_every"]), (0, 1))

    def test_the_two_intervals_can_be_set_apart(self) -> None:
        code, out = self.train("--checkpoint-every", "2", "--style-checkpoint-every", "5")
        self.assertEqual(code, 0, out)
        self.assertEqual([item["epoch"] for item in self.index()["tracks"]["sovits"]], [2, 4, 6, 8])
        self.assertEqual([item["epoch"] for item in self.index()["tracks"]["gpt"]], [5, 10, 15])
        code, out = self.train("--style-checkpoint-every", "16")
        self.assertEqual(code, 2, out)
        self.assertIn("--style-checkpoint-every 를 15 이하로 준다", out)

    def test_a_config_written_before_the_style_interval_existed(self) -> None:
        config = json.loads((self.tmp / "canary.json").read_text(encoding="utf-8"))
        del config["retrain"]["gpt_checkpoint_every"]
        write(self.tmp / "canary.json", json.dumps(config))
        self.assertEqual(self.train()[0], 0)
        self.assertFalse(self.folder().exists())

    def test_an_index_written_before_the_style_pairs_existed(self) -> None:
        self.train("--checkpoint-every", "4")
        index = self.index()
        del index["style_checkpoint_every"]
        index["pairs"] = [pair for pair in index["pairs"] if pair["pair_id"] in ("p-s2e4_gpte8", "p-s2e8_gpte15")]
        write(self.folder() / "index.json", json.dumps(index))
        found = checkpoints.load(self.project, self.runs()[-1].name)
        self.assertEqual(len(found["pairs"]), 2)
        self.assertEqual(list(checkpoints.style_pairs(found)), [15])

    def test_the_step_in_progress_is_recorded(self) -> None:
        seen = []
        kept = training.Job.record
        with mock.patch.object(training.Job, "record", lambda job, status, error=None: (seen.append((status, dict(job.state.get("now") or {}))), kept(job, status, error))):
            self.train()
        now = [(item["number"], item["label"]) for status, item in seen if status == "running" and item]
        self.assertEqual((now[0], now[-1], len(now)), ((1, "대본 읽기"), (6, "말투 학습"), 6))

    def test_nothing_is_kept_when_it_is_turned_off(self) -> None:
        code, out = self.train("--checkpoint-every", "0")
        self.assertEqual(code, 0, out)
        self.assertFalse(self.folder().exists())
        self.assertEqual((self.record()["checkpoint_every"], self.record()["checkpoints"]), (0, None))
        s2 = json.loads((self.runs()[-1] / "s2.json").read_text(encoding="utf-8"))
        self.assertEqual(s2["train"]["save_every_epoch"], 8)
        self.assertIn("  save_every_n_epoch: 15", (self.runs()[-1] / "s1.yaml").read_text(encoding="utf-8").splitlines())

    def test_intermediate_weights_outlive_the_work_folder_and_only_the_last_pair_is_registered(self) -> None:
        # when
        code, out = self.train("--checkpoint-every", "2")
        # then: 학습기에 간격을 알려 줬다
        self.assertEqual(code, 0, out)
        run, index = self.runs()[-1], self.index()
        s2 = json.loads((run / "s2.json").read_text(encoding="utf-8"))
        self.assertEqual((s2["train"]["save_every_epoch"], s2["train"]["epochs"]), (2, 8))
        self.assertIn("  save_every_n_epoch: 2", (run / "s1.yaml").read_text(encoding="utf-8").splitlines())
        # then: 작업 폴더는 지워도 체크포인트와 목록은 남는다
        self.assertFalse((run / "work").exists())
        self.assertEqual((index["run_id"], index["dataset_version"], index["checkpoint_every"]), (run.name, self.snapshot.name, 2))
        self.assertEqual([item["epoch"] for item in index["tracks"]["sovits"]], [2, 4, 6, 8])
        self.assertEqual([item["epoch"] for item in index["tracks"]["gpt"]], [2, 4, 6, 8, 10, 12, 14, 15])
        self.assertEqual(index["tracks"]["sovits"][-1]["step"], 240)
        for item in [*index["tracks"]["sovits"], *index["tracks"]["gpt"]]:
            path = self.folder() / item["file"]
            self.assertEqual((item["sha256"], item["size_bytes"]), (registry.sha256(path), path.stat().st_size))
        self.assertEqual(len({item["sha256"] for item in index["tracks"]["sovits"]}), 4)
        # then: 진행률이 가장 가까운 것끼리 묶는다
        self.assertEqual([pair["pair_id"] for pair in index["pairs"]], [
            "p-s2e2_gpte4", "p-s2e4_gpte8", "p-s2e8_gpte2", "p-s2e8_gpte4", "p-s2e8_gpte6", "p-s2e8_gpte8", "p-s2e6_gpte12",
            "p-s2e8_gpte10", "p-s2e8_gpte12", "p-s2e8_gpte14", "p-s2e8_gpte15"])
        self.assertEqual(index["pairs"][-1]["progress"], 1.0)
        # then: 등록한 것은 마지막 쌍 하나뿐이다
        models = registry.manifests(self.project)
        self.assertEqual([model["model_id"] for model in models], ["base", run.name])
        self.assertEqual(models[-1]["weights_sha256"], {
            "gpt": index["tracks"]["gpt"][-1]["sha256"], "sovits": index["tracks"]["sovits"][-1]["sha256"],
        })
        self.assertEqual((self.record()["checkpoint_every"], self.record()["checkpoints"]["pairs"]), (2, 11))
        self.assertEqual(self.record()["checkpoints"]["folder"], f"data/runs/{run.name}/checkpoints")

    def test_the_setting_in_the_file_is_the_default(self) -> None:
        config = json.loads((self.tmp / "canary.json").read_text(encoding="utf-8"))
        config["retrain"]["checkpoint_every"] = 4
        write(self.tmp / "canary.json", json.dumps(config))
        self.assertEqual(self.train()[0], 0)
        self.assertEqual([item["epoch"] for item in self.index()["tracks"]["sovits"]], [4, 8])
        # 명령줄이 설정을 이긴다. 같은 초에 시작해도 앞 실행의 폴더가 있어야 이름이 겹치지 않으므로 지우지 않는다
        code, out = self.train("--checkpoint-every", "0")
        self.assertEqual(code, 0, out)
        self.assertEqual((len(self.runs()), self.folder().exists()), (2, False))

    def test_a_failed_copy_warns_but_does_not_stop_the_registration(self) -> None:
        with mock.patch.object(checkpoints, "_copy", side_effect=OSError("No space left on device")):
            code, out = self.train("--checkpoint-every", "2")
        self.assertEqual(code, 0, out)
        self.assertIn("No space left on device", out)
        self.assertEqual(len(registry.manifests(self.project)), 2)
        self.assertFalse(self.folder().exists())
        self.assertEqual((self.record()["status"], self.record()["checkpoints"]["pairs"]), ("registered", 0))

    def test_an_interval_that_would_save_nothing_is_refused_before_training(self) -> None:
        # 학습기는 에포크가 간격의 배수일 때만 저장하므로, 간격이 더 길면 몇 시간 뒤에 가중치가 하나도 없다
        code, out = self.train("--checkpoint-every", "9", "--verbose")
        self.assertEqual(code, 2, out)
        self.assertIn("sovits_epochs", out)
        self.assertEqual(self.runs(), [])
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.train("--checkpoint-every", "-1")

    def test_it_says_when_the_trainer_will_not_save_the_last_epoch(self) -> None:
        _, out = self.run_cli(retrain_job, "--dry-run", "--checkpoint-every", "2", "--verbose")
        self.assertIn("gpt_epochs 15", out)
        self.assertIn("14", out)
        self.assertNotIn("sovits_epochs 8", out)
        self.assertNotIn("gpt_epochs 15", self.run_cli(retrain_job, "--dry-run", "--verbose")[1])

    def test_the_weights_of_the_last_epoch_are_chosen(self) -> None:
        job = self.job()
        weights = job.work / "weights"
        with self.assertRaisesRegex(registry.Rejected, r"가중치가 저장되지 않았다\(\*\.pth 0개\)"):
            job._trained("*.pth")
        for name in ("x_e10_s300.pth", "x_e2_s900.pth", "x-e9.ckpt", "x-e15.ckpt"):
            write(weights / name, name)
        self.assertEqual(job._trained("*.pth").name, "x_e10_s300.pth")
        self.assertEqual(job._trained("*.ckpt").name, "x-e15.ckpt")
        newer = write(weights / "x_e10_s200.pth", "newer")
        os.utime(weights / "x_e10_s300.pth", (1, 1))
        self.assertEqual(job._trained("*.pth"), newer)


class FailureTests(RetrainTest):
    def test_every_failure_leaves_the_service_untouched(self) -> None:
        before = self.service()
        cases = {
            "1-get-text": {"1_get_text": "exit"},
            "2-get-hubert-wav32k": {"2_get_hubert_wav32k": "drop"},
            "2-get-sv": {"2_get_sv": "drop"},
            "3-get-semantic": {"3_get_semantic": "drop"},
            "s2_train": {"s2_train": "exit"},
            "s1_train": {"s1_train": "unsaved"},
            "시험 합성": {"s1_train": "silent", "s2_train": "silent"},
        }
        for step, failures in cases.items():
            with self.subTest(step=step):
                # when
                code, out = self.train("--verbose", **failures)
                # then
                self.assertEqual(code, 1, out)
                self.assertIn(step, out)
                self.assertEqual(self.service(), before)
                self.assertEqual(self.record()["status"], "failed")
                lock = Lock(self.project, "gpu")
                self.assertTrue(lock.acquire())
                lock.release()
                shutil.rmtree(self.project.data / "runs")

    def test_the_reason_the_trainer_gave_is_shown(self) -> None:
        _, out = self.train(s2_train="exit")
        self.assertIn("CUDA out of memory", out)

    def test_a_recording_the_trainer_skipped_is_named(self) -> None:
        _, out = self.train(**{"2_get_hubert_wav32k": "drop"})
        skipped = [a for a in intake.verify_snapshot(self.snapshot)["artifacts"] if a["split"] == "train"][-1]
        self.assertIn(Path(skipped["path"]).name, out)

    def test_a_snapshot_changed_by_hand_is_refused_before_training(self) -> None:
        bundle = self.snapshot / intake.BUNDLE
        bundle.chmod(0o644)
        write(bundle, bundle.read_text(encoding="utf-8").replace('"val"', '"train"', 1))
        code, out = self.train()
        self.assertEqual(code, 1, out)
        self.assertEqual(self.runs(), [])

    def test_a_missing_pretrained_file_stops_before_training(self) -> None:
        # s2_train.py 는 사전학습 파일이 없으면 알리지 않고 처음부터 학습한다
        make_sovits_root(self.project.sovits_root)
        (self.project.sovits_root / "GPT_SoVITS/pretrained_models/v2Pro/s2Dv2ProPlus.pth").unlink()
        code, out = self.run_cli(retrain_job, "--no-gate", "--verbose")
        self.assertEqual(code, 2, out)
        self.assertIn("s2Dv2ProPlus.pth", out)
        self.assertEqual(self.runs(), [])


class CommitTests(unittest.TestCase):
    def test_reads_the_checked_out_commit_without_git(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertIsNone(training.commit_of(root))
            write(root / ".git/HEAD", "ref: refs/heads/main\n")
            write(root / ".git/packed-refs", f"# pack-refs with: peeled\n{'a' * 40} refs/heads/main\n")
            self.assertEqual(training.commit_of(root), "a" * 40)
            write(root / ".git/refs/heads/main", f"{'b' * 40}\n")
            self.assertEqual(training.commit_of(root), "b" * 40)
            write(root / ".git/HEAD", f"{'c' * 40}\n")
            self.assertEqual(training.commit_of(root), "c" * 40)


class TimeLimitTests(RetrainTest):
    overrides = {"retrain": {"timeout_hours": 2 / 3600}}

    def test_a_training_that_hangs_is_ended(self) -> None:
        started = time.monotonic()
        code, out = self.train("--verbose", s2_train="hang")
        self.assertEqual(code, 1, out)
        self.assertIn("s2_train", out)
        self.assertLess(time.monotonic() - started, 10)


class EvaluationTests(RetrainTest):
    def train_and_evaluate(self, **failures: str) -> tuple[int, str]:
        make_sovits_root(self.project.sovits_root, **failures)
        return self.run_cli(retrain_job)

    def test_a_trained_model_is_evaluated_right_away(self) -> None:
        # given
        before = registry.load_state(self.project)
        # when
        code, out = self.train_and_evaluate()
        # then
        self.assertEqual(code, 0, out)
        model = registry.manifests(self.project)[-1]
        self.assertEqual((model["eval_summary"]["gate"]["passed"], model["status"]), (True, "staging"))
        self.assertTrue((self.project.root / model["eval_summary"]["gate"]["folder"] / "eval_manifest.json").exists())
        self.assertEqual(registry.load_state(self.project), before)

    def test_a_worse_model_is_kept_but_goes_no_further(self) -> None:
        before = registry.load_state(self.project)
        code, out = self.train_and_evaluate(s1_train="mumble", s2_train="mumble")
        self.assertEqual(code, 1, out)
        model = registry.manifests(self.project)[-1]
        self.assertEqual((model["eval_summary"]["gate"]["passed"], model["status"]), (False, "staging"))
        self.assertEqual(registry.load_state(self.project), before)

    def test_what_the_evaluation_needs_is_checked_before_hours_of_training(self) -> None:
        next((self.project.data / "eval/me").glob("*_n02_*")).unlink()
        code, out = self.train_and_evaluate()
        self.assertEqual(code, 2, out)
        self.assertIn("n02", out)
        self.assertEqual(self.runs(), [])

    def test_the_reference_voice_is_needed_even_without_the_evaluation(self) -> None:
        (self.project.data / "eval/ref.wav").unlink()
        code, out = self.train()
        self.assertEqual(code, 2, out)
        self.assertIn("ref.wav", out)
        self.assertEqual(self.runs(), [])


class OffloadTests(RetrainTest):
    """docs/canary-mlops.md 의 '학습만 다른 곳에서 하기' 순서 그대로."""

    def test_a_model_trained_on_another_machine_is_evaluated_here(self) -> None:
        # given: 스냅샷과 참조 음성만 가져간 다른 PC. 레지스트리는 비어 있다
        elsewhere = make_project(self.tmp / "elsewhere")
        carried = shutil.copytree(self.snapshot, elsewhere.data / "approved" / self.snapshot.name)
        (elsewhere.data / "eval").mkdir()
        for name in ("ref.wav", "ref.txt"):
            shutil.copy(self.project.data / "eval" / name, elsewhere.data / "eval")
        place = ["--root", str(elsewhere.root), "--config", str(self.tmp / "elsewhere/canary.json")]
        with contextlib.redirect_stdout(io.StringIO()):
            code = retrain_job.main([*place, "--bundle", str(carried / intake.BUNDLE), "--no-gate"])
        self.assertEqual(code, 0)
        model_id = registry.manifests(elsewhere)[0]["model_id"]
        # when: 모델과 학습 기록을 가져온다
        shutil.copytree(elsewhere.model(model_id), self.project.model(model_id))
        shutil.copytree(elsewhere.data / "runs" / model_id, self.project.data / "runs" / model_id)
        # then: 여기서 평가하고, 예약 실행은 같은 데이터를 다시 학습하지 않는다
        code, out = self.run_cli(gate_check)
        self.assertEqual(code, 0, out)
        self.assertTrue(registry.load_manifest(self.project, model_id)["eval_summary"]["gate"]["passed"])
        self.assertEqual(self.train("--if-due")[0], 3)


class InterruptionTests(RetrainTest):
    @unittest.skipUnless(os.name == "posix", "종료 신호는 컨테이너(Linux)에서만 쓴다")
    def test_a_stopped_job_does_not_leave_a_trainer_running(self) -> None:
        for number in (signal.SIGTERM, signal.SIGHUP):  # 종료 요청, 터미널을 닫음
            with self.subTest(signal=number.name):
                self.stop_with(number)

    def stop_with(self, number: signal.Signals) -> None:
        # given
        make_sovits_root(self.project.sovits_root, s2_train="hang")
        job = subprocess.Popen(
            [sys.executable, retrain_job.__file__, "--root", self.project.root, "--config", self.tmp / "canary.json", "--no-gate"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.addCleanup(job.wait)
        self.addCleanup(job.kill)
        note = self.project.sovits_root / "hanging.pid"
        note.unlink(missing_ok=True)
        deadline = time.monotonic() + 20
        while not (note.exists() and note.read_text(encoding="utf-8")) and time.monotonic() < deadline:
            time.sleep(0.05)
        # when
        job.send_signal(number)
        # then
        self.assertNotEqual(job.wait(10), 0)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(note.read_text(encoding="utf-8")), 0)
        self.assertEqual(self.record()["status"], "failed")


class GpuTests(RetrainTest):
    def test_a_busy_gpu_is_left_alone(self) -> None:
        lock = Lock(self.project, "gpu")
        lock.acquire()
        self.addCleanup(lock.release)
        code, out = self.train()
        self.assertEqual(code, 3, out)
        self.assertEqual(self.runs(), [])

    def test_memory_that_is_not_released_after_training_stops_the_job(self) -> None:
        # given: 학습이 끝난 뒤에도 메모리가 잡혀 있는 GPU
        used = "import pathlib, sys; print(6000 if list(pathlib.Path(sys.argv[1]).glob('runs/*/work/weights/*.ckpt')) else 0)"
        config = json.loads((self.tmp / "canary.json").read_text(encoding="utf-8"))
        config["gpu"]["query"] = [sys.executable, "-c", used, str(self.project.data)]
        write(self.tmp / "canary.json", json.dumps(config))
        # when
        code, out = self.train()
        # then
        self.assertEqual(code, 1, out)
        self.assertIn("6000", out)
        self.assertEqual(len(registry.manifests(self.project)), 1)


class DryRunTests(RetrainTest):
    def test_shows_the_plan_without_a_gpu_or_an_engine(self) -> None:
        # given
        shutil.rmtree(self.project.sovits_root)
        self.project.config["gpu"]["query"] = ["no-such-nvidia-smi"]
        write(self.tmp / "canary.json", json.dumps(self.project.config))
        # when
        code, out = self.run_cli(retrain_job, "--dry-run", "--verbose")
        # then
        self.assertEqual(code, 0, out)
        for word in (self.snapshot.name, "1-get-text.py", "3-get-semantic.py", "s2_train.py", "s1_train.py", "s1v3.ckpt", "CER"):
            self.assertIn(word, out)
        self.assertEqual(self.runs(), [])


class ChoiceTests(RetrainTest):
    def test_a_bundle_can_be_named(self) -> None:
        make_snapshot(self.project, 1, start=50)
        code, out = self.train("--bundle", self.snapshot / intake.BUNDLE)
        self.assertEqual(code, 0, out)
        self.assertEqual(registry.manifests(self.project)[-1]["dataset_version"], self.snapshot.name)

    def test_the_newest_snapshot_is_the_default(self) -> None:
        newest = make_snapshot(self.project, 1, start=50)
        self.train()
        self.assertEqual(registry.manifests(self.project)[-1]["dataset_version"], newest.name)

    def test_a_snapshot_with_nothing_to_train_on_is_refused(self) -> None:
        # given: 녹음이 모두 검증 쪽에 있다
        shutil.rmtree(self.project.data / "approved")
        with mock.patch.object(intake.Draft, "draw", return_value="val"):
            make_snapshot(self.project, 2)
        # when
        code, out = self.train()
        # then: 서비스를 멈추고 GPU 를 쓰기 전에 알린다
        self.assertEqual(code, 2, out)
        self.assertIn("학습할 녹음이 없다", out)
        self.assertEqual(self.runs(), [])

    def test_without_any_snapshot_it_says_what_to_do(self) -> None:
        shutil.rmtree(self.project.data / "approved")
        code, out = self.train()
        self.assertEqual(code, 2)
        self.assertIn("intake.py", out)


class DueTests(RetrainTest):
    overrides = {"retrain": {"min_new_items": 5, "interval_days": 7}}

    def age_last_run(self, days: float) -> None:
        path = self.runs()[-1] / "job.json"
        started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - days * 86400))
        write(path, json.dumps({**json.loads(path.read_text(encoding="utf-8")), "started_at": started}))

    def first_snapshot(self, count: int, at: str) -> None:
        shutil.rmtree(self.project.data / "approved")
        with mock.patch.object(registry, "now", return_value=at):
            make_snapshot(self.project, count)

    def test_the_first_training_starts_once_enough_is_recorded(self) -> None:
        # given / when / then: 오늘 올린 첫 녹음 3개로는 시작하지 않는다
        self.first_snapshot(3, registry.now())
        code, out = self.train("--if-due")
        self.assertEqual(code, 3, out)
        self.assertIn("새 녹음 3개", out)
        # when / then: 모두 5개
        make_snapshot(self.project, 2, start=50)
        self.assertEqual(self.train("--if-due")[0], 0)

    def test_the_first_training_does_not_wait_longer_than_a_week(self) -> None:
        self.first_snapshot(3, "2026-01-01T00:00:00Z")
        self.assertEqual(self.train("--if-due")[0], 0)

    def test_the_same_data_is_not_trained_twice_even_if_it_failed(self) -> None:
        self.assertEqual(self.train("--if-due", s2_train="exit")[0], 1)
        self.age_last_run(30)
        code, out = self.train("--if-due")
        self.assertEqual(code, 3, out)
        self.assertIn("--bundle", out)

    def test_new_data_waits_for_the_week_or_the_count(self) -> None:
        # given
        self.train()
        self.age_last_run(3)
        make_snapshot(self.project, 2, start=50)
        # when / then: 3일, 새 녹음 2개
        code, out = self.train("--if-due")
        self.assertEqual(code, 3, out)
        # when / then: 새 녹음이 모두 5개
        make_snapshot(self.project, 3, start=60)
        self.assertEqual(self.train("--if-due")[0], 0)

    def test_new_data_is_due_after_a_week(self) -> None:
        self.train()
        self.age_last_run(8)
        make_snapshot(self.project, 1, start=50)
        self.assertEqual(self.train("--if-due")[0], 0)


if __name__ == "__main__":
    unittest.main()
