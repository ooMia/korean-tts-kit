#!/usr/bin/env python3
"""학습 전 점검(ready_check.py)과 GPU 환경 프로브. GPU·모델·네트워크·사람 목소리 없이 돈다."""

from __future__ import annotations

import collections
import contextlib
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import gpu_probes
import ready_check
import registry
import studio_api
from engines.gpt_sovits import training
from eval_tts import DEFAULT_SENTENCES, letters, load_sentences
from fakes import write
from fixtures import ProjectTest
from quality_gate_cli import analyze_wav

GOOD_SMI = "print('NVIDIA GeForce RTX 4060 Laptop GPU, 580.10, 8188, 300')"
GOOD_TORCH = """
class version: cuda = "12.8"
__version__ = "2.7.0"
class cuda:
    is_available = staticmethod(lambda: True)
class _Tensor:
    def sum(self): return self
    def item(self): return 4.0
def ones(*_a, **_k): return _Tensor()
"""
DiskUsage = collections.namedtuple("usage", "total used free")

# 자식 파이썬까지 모두 지켜본다. 네트워크 연결, 프로세스 실행, 쓰려고 연 파일을 적는다.
WATCHER = """
import os, sys
_log = open(os.environ["WATCH_LOG"], "a", encoding="utf-8")
def _watch(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "subprocess.Popen"):
        _log.write(f"{event}\\t{args[-1] if event != 'subprocess.Popen' else args[1]}\\n"); _log.flush()
    elif event == "open" and isinstance(args[0], str) and isinstance(args[1], str) and set(args[1]) & set("wax+"):
        _log.write(f"write\\t{os.path.abspath(args[0])}\\n"); _log.flush()
sys.addaudithook(_watch)
"""


def tree(folder: Path) -> dict[str, str]:
    """폴더 안 모든 파일의 이름과 내용 해시."""
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.rglob("*")) if p.is_file()}


def torch_file(path: Path) -> Path:
    """torch.save 가 만드는 것과 같은 zip 모양의 파일."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("archive/data.pkl", b"x" * 4000)
    return path


class MachineTest(ProjectTest):
    """학습할 수 있는 PC 를 흉내 낸 프로젝트. 테스트마다 한 군데씩 망가뜨린다."""

    def setUp(self) -> None:
        super().setUp()
        # 설정이 실제 기본값과 같은 폴더 모양이 되도록 가중치만 진짜 형식으로 바꾼다
        self.models = self.project.sovits_root / "GPT_SoVITS" / "pretrained_models"
        for name in ("s1v3.ckpt", "v2Pro/s2Gv2ProPlus.pth", "v2Pro/s2Dv2ProPlus.pth", "sv/pretrained_eres2netv2w24s4ep4.ckpt",
                     "chinese-roberta-wwm-ext-large/pytorch_model.bin", "chinese-hubert-base/pytorch_model.bin"):
            torch_file(self.models / name)
        self.packages = self.tmp / "packages"
        write(self.packages / "torch.py", GOOD_TORCH)
        write(self.packages / "faster_whisper.py", "")
        os.environ["PYTHONPATH"] = str(self.packages)
        os.environ.pop("PRETRAINED_MODELS_ROOT", None)
        path = mock.patch.object(sys, "path", [str(self.packages), *sys.path])
        path.start()
        self.addCleanup(path.stop)
        self.smi(GOOD_SMI)
        self.disk(500)
        registry.register(self.project, "base", self.models / "s1v3.ckpt", self.models / "v2Pro/s2Gv2ProPlus.pth")
        registry.change_state(self.project, "bootstrapped", lambda _state: {"prod": "base"})

    def smi(self, code: str) -> None:
        self._patch("smi", mock.patch.object(gpu_probes, "NVIDIA_SMI", [sys.executable, "-c", code]))

    def disk(self, free_gb: float) -> None:
        usage = DiskUsage(1 << 40, 0, int(free_gb * 1024**3))
        self._patch("disk", mock.patch.object(ready_check.shutil, "disk_usage", return_value=usage))

    def _patch(self, name: str, patch) -> None:
        patches = self.__dict__.setdefault("_patches", {})
        if name in patches:
            patches.pop(name).stop()
        patch.start()
        patches[name] = patch
        self.addCleanup(lambda: patches.pop(name).stop() if patches.get(name) is patch else None)

    def torch(self, source: str) -> None:
        shutil.rmtree(self.packages / "__pycache__", ignore_errors=True)
        write(self.packages / "torch.py", source)

    def gpu(self) -> dict[str, gpu_probes.Check]:
        return {check.id: check for check in gpu_probes.environment(self.project)}

    def skip_rehearsal(self) -> None:
        """드라이런은 따로 시험한다. 여기서는 순서와 문구만 본다."""
        done = gpu_probes.Check("rehearsal", "더미 음성 드라이런", "pass", "됨")
        self._patch("rehearsal", mock.patch.object(ready_check, "rehearse", return_value=(done, {})))

    def report(self, *args: str) -> tuple[int, dict]:
        code, out = self.run_cli(ready_check, "--json", *args)
        return code, json.loads(out)

    # --- 사용자가 넣은 데이터 ---

    def bring_voice(self, count: int = 12) -> None:
        ready_check.write_dummy_data(self.project, count=count)


class GpuEnvironmentTests(MachineTest):
    def test_a_measured_gpu_passes(self) -> None:
        checks = self.gpu()
        self.assertEqual({name: check.status for name, check in checks.items()}, {"gpu": "pass", "cuda": "pass", "vram": "pass"})
        self.assertIn("RTX 4060", checks["gpu"].detail)

    def test_no_gpu(self) -> None:
        for name, patch in {
            "nvidia-smi 가 없다": mock.patch.object(gpu_probes, "NVIDIA_SMI", ["no-such-nvidia-smi"]),
            "장치가 없다": mock.patch.object(gpu_probes, "NVIDIA_SMI", [sys.executable, "-c", "print('No devices were found')"]),
        }.items():
            with self.subTest(name), patch:
                checks = self.gpu()
                self.assertEqual((checks["gpu"].status, checks["gpu"].code), ("fail", "gpu_missing"))
                self.assertEqual({checks["cuda"].status, checks["vram"].status}, {"unknown"})

    def test_a_driver_that_does_not_answer_is_a_mismatch(self) -> None:
        self.smi("import sys; print('Failed to initialize NVML: Driver/library version mismatch'); sys.exit(18)")
        self.assertEqual((self.gpu()["gpu"].status, self.gpu()["gpu"].code), ("fail", "cuda_mismatch"))

    def test_a_gpu_that_torch_cannot_use_is_a_mismatch(self) -> None:
        for name, source in {
            "CPU 전용 torch": GOOD_TORCH.replace('"12.8"', "None").replace("lambda: True", "lambda: False"),
            "드라이버가 낮다": GOOD_TORCH.replace("lambda: True", "lambda: False"),
            "계산이 안 된다": GOOD_TORCH.replace("return _Tensor()", "raise RuntimeError('no kernel image is available')"),
        }.items():
            with self.subTest(name):
                self.torch(source)
                check = self.gpu()["cuda"]
                self.assertEqual((check.status, check.code), ("fail", "cuda_mismatch"), check)

    def test_what_was_not_measured_never_passes(self) -> None:
        for name, source in {
            "torch 가 없다": "raise ImportError('no torch')",
            "torch 가 죽는다": "import os; os._exit(9)",
            "이상한 답": "print('hello'); import os; os._exit(0)",
        }.items():
            with self.subTest(name):
                self.torch(source)
                self.assertEqual(self.gpu()["cuda"].status, "unknown")
        self.torch(GOOD_TORCH)
        self.smi("print('GPU, 580.10, [N/A], [N/A]')")
        self.assertEqual((self.gpu()["gpu"].status, self.gpu()["vram"].status), ("pass", "unknown"))
        self.smi("import sys; print('??'); sys.exit(1)")
        self.assertEqual(self.gpu()["gpu"].status, "unknown")
        self.smi("import time; time.sleep(30)")
        with mock.patch.object(gpu_probes, "PROBE_TIMEOUT_SEC", 0.5):
            self.assertEqual(self.gpu()["gpu"].status, "unknown")

    def test_a_small_gpu(self) -> None:
        self.smi("print('NVIDIA GeForce GTX 1650, 580.10, 4096, 100')")
        self.assertEqual((self.gpu()["vram"].status, self.gpu()["vram"].code), ("fail", "vram_low"))

    def test_memory_used_by_another_program(self) -> None:
        self.smi("print('RTX, 580.10, 8188, 3000')")
        self.assertEqual((self.gpu()["vram"].status, self.gpu()["vram"].code), ("fail", "gpu_busy"))

    def test_memory_held_by_the_gateway_is_left_unmeasured(self) -> None:
        """학습은 --pause-gateway 로 비우고 시작하므로 막지 않되, 쟀다고 하지도 않는다."""
        self.smi("print('RTX, 580.10, 8188, 3000')")
        gateway = registry.Lock(self.project, "gpu")
        self.assertTrue(gateway.acquire())
        self.addCleanup(gateway.release)
        self.assertEqual(self.gpu()["vram"].status, "note")


class ModelFileTests(MachineTest):
    def setUp(self) -> None:
        super().setUp()
        self.skip_rehearsal()

    def models_check(self) -> dict:
        return next(check for check in self.report("--verbose")[1]["checks"] if check["id"] == "models")

    def test_complete_files_pass(self) -> None:
        self.assertEqual(self.models_check()["status"], "pass")

    def test_a_missing_file(self) -> None:
        (self.models / "s1v3.ckpt").unlink()
        check = self.models_check()
        self.assertEqual((check["status"], check["code"]), ("fail", "model_missing"))
        self.assertIn("s1v3.ckpt", check["internal"])

    def test_an_interrupted_download(self) -> None:
        target = self.models / "v2Pro/s2Gv2ProPlus.pth"
        whole = target.read_bytes()
        for name, content in {"잘린 zip": whole[: len(whole) // 2], "빈 파일": b"", "LFS 포인터": b"version https://git-lfs.github.com/spec/v1\n",
                              "오류 페이지": b"<!DOCTYPE html><html>403</html>"}.items():
            with self.subTest(name):
                target.write_bytes(content)
                check = self.models_check()
                self.assertEqual((check["status"], check["code"]), ("fail", "model_incomplete"))
                self.assertIn("s2Gv2ProPlus.pth", check["internal"])

    def test_a_model_folder_without_weights(self) -> None:
        (self.models / "chinese-hubert-base/pytorch_model.bin").unlink()
        self.assertEqual(self.models_check()["code"], "model_missing")

    def test_a_format_that_cannot_be_judged_is_not_called_complete(self) -> None:
        (self.models / "s1v3.ckpt").write_bytes(b"\x80\x02" + b"x" * 100)
        self.assertEqual(self.models_check()["status"], "note")


class OneActionTests(MachineTest):
    """여러 가지가 함께 망가져도 먼저 고쳐야 하는 한 가지만 나온다."""

    def setUp(self) -> None:
        super().setUp()
        self.skip_rehearsal()

    def first(self) -> tuple[int, str, str]:
        """(종료 코드, 막은 원인, 화면)"""
        code, out = self.run_cli(ready_check)
        blocked = self.report()[1]["blocked"]
        return code, blocked and blocked["code"], out

    def test_every_failure_shows_one_action_in_the_order_to_fix_it(self) -> None:
        # given: 모두 망가뜨린다
        self.bring_voice()
        good = {path: path.read_bytes() for path in (
            self.project.sovits_root / "api_v2.py", self.models / "s1v3.ckpt", self.project.models / "serving.json",
            self.project.data / "eval" / "ref.wav", self.project.data / "inbox" / "dummy" / "recordings.jsonl")}
        for path in good:
            path.unlink()
        self.smi("print('No devices were found')")
        self.torch(GOOD_TORCH.replace("lambda: True", "lambda: False"))
        self.disk(1)
        (self.packages / "faster_whisper.py").unlink()
        sovits, model, serving, reference, manifest = good
        restore = lambda path: path.write_bytes(good[path])  # noqa: E731
        # when: 나온 것 하나만 고치고 다시 본다
        repairs = [
            ("gpu_missing", lambda: self.smi("print('GTX, 580.10, 4096, 100')")),
            ("cuda_mismatch", lambda: self.torch(GOOD_TORCH)),
            ("vram_low", lambda: self.smi(GOOD_SMI)),
            ("disk_low", lambda: self.disk(500)),
            ("engine_missing", lambda: restore(sovits)),
            ("model_missing", lambda: restore(model)),
            ("package_missing", lambda: write(self.packages / "faster_whisper.py", "")),
            ("base_missing", lambda: restore(serving)),
            ("ref_missing", lambda: restore(reference)),
            ("train_few", lambda: restore(manifest)),
        ]
        for expected, repair in repairs:
            with self.subTest(expected):
                code, found, out = self.first()
                # then
                self.assertEqual((code, found), (1, expected), out)
                self.assertEqual(out.count("할 일"), 1, out)
                self.assertEqual(len(out.strip().splitlines()), 2, out)
                repair()
        code, found, out = self.first()
        self.assertEqual((code, found), (0, None), out)

    def test_the_machine_readable_form_keeps_the_rest(self) -> None:
        self.smi("print('No devices were found')")
        self.disk(1)
        code, report = self.report()
        self.assertEqual((code, report["ready"], report["blocked"]["id"]), (1, False, "gpu"))
        self.assertIn("disk_low", [check["code"] for check in report["checks"]])

    def test_what_cannot_be_told_blocks_with_its_own_exit_code(self) -> None:
        self.torch("raise ImportError('no torch')")
        code, out = self.run_cli(ready_check)
        self.assertEqual(code, 3, out)
        self.assertIn("재지 못했다", out)
        self.assertEqual(out.count("할 일"), 1)

    def test_no_voice_yet_is_ready_and_says_what_comes_next(self) -> None:
        code, out = self.run_cli(ready_check)
        self.assertEqual(code, 0, out)
        self.assertIn("음성", out)
        self.assertEqual(self.report()[1]["checks"][-1]["code"], "data_none")


class VoiceDataTests(MachineTest):
    def setUp(self) -> None:
        super().setUp()
        self.skip_rehearsal()
        self.bring_voice()
        self.inbox = self.project.data / "inbox" / "dummy"

    def data(self) -> dict:
        return next(check for check in self.report()[1]["checks"] if check["id"] == "data")

    def test_good_data_passes_and_nothing_is_changed(self) -> None:
        before = tree(self.project.root)
        self.assertEqual(self.data()["status"], "pass", self.data())
        self.assertEqual(tree(self.project.root), before)

    def test_a_wrong_audio_format(self) -> None:
        for wav in self.inbox.glob("*.wav"):
            wav.write_bytes(b"ID3 this is an mp3")
        check = self.data()
        self.assertEqual((check["status"], check["code"]), ("fail", "data_format"))
        self.assertIn("ffmpeg", check["action"])

    def test_a_broken_manifest(self) -> None:
        write(self.inbox / "recordings.jsonl", "{not json}\n")
        self.assertEqual(self.data()["code"], "data_format")

    def test_too_few_recordings(self) -> None:
        lines = (self.inbox / "recordings.jsonl").read_text(encoding="utf-8").splitlines()
        write(self.inbox / "recordings.jsonl", "\n".join(lines[:4]) + "\n")
        check = self.data()
        self.assertEqual(check["code"], "train_few")
        self.assertIn("6개", check["action"])

    def test_a_muffled_reference(self) -> None:
        (self.project.data / "eval" / "ref.wav").write_bytes(ready_check.dummy_voice(1, muffled=True))
        self.assertEqual(self.data()["code"], "ref_quality")

    def test_a_reference_of_the_wrong_length(self) -> None:
        (self.project.data / "eval" / "ref.wav").write_bytes(ready_check.dummy_voice(1, seconds=1.0))
        self.assertEqual(self.data()["code"], "ref_missing")

    def test_missing_evaluation_readings(self) -> None:
        next((self.project.data / "eval" / "me").glob("*.wav")).unlink()
        check = self.data()
        self.assertEqual(check["code"], "eval_few")
        self.assertIn("1개", check["action"])


class DummyVoiceTests(unittest.TestCase):
    def analyze(self, wav: bytes) -> dict:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "a.wav"
            path.write_bytes(wav)
            return analyze_wav(path)

    def test_passes_all_eleven_items_without_a_warning(self) -> None:
        report = self.analyze(ready_check.dummy_voice(3))
        self.assertEqual({check["id"]: check["status"] for check in report["checks"]}, dict.fromkeys(ready_check.GATE_ITEMS, "pass"))
        self.assertEqual(len(ready_check.GATE_ITEMS), 11)

    def test_the_gate_still_catches_a_muffled_one(self) -> None:
        report = self.analyze(ready_check.dummy_voice(3, muffled=True))
        self.assertEqual({check["id"]: check["status"] for check in report["checks"]}["bandwidth"], "fail")

    def test_never_reads_an_evaluation_sentence(self) -> None:
        evaluated = {letters(sentence["text"]) for sentence in load_sentences(DEFAULT_SENTENCES).values()}
        self.assertFalse(evaluated & {letters(text) for text in ready_check.DUMMY_SENTENCES})
        self.assertEqual(len({letters(text) for text in ready_check.DUMMY_SENTENCES}), len(ready_check.DUMMY_SENTENCES))


class RehearsalTests(MachineTest):
    """진짜 명령을 자식 프로세스로 부르는 완주 시험."""

    def test_runs_once_from_the_recordings_to_just_before_training(self) -> None:
        # given: GPT-SoVITS 도 GPU 도 없는, 막 클론한 상태
        shutil.rmtree(self.project.sovits_root)
        shutil.rmtree(self.project.root)
        self.smi("print('No devices were found')")
        before = tree(self.tmp)
        # when
        code, out = self.run_cli(ready_check, "--rehearsal-only", "--json", "--verbose")
        # then
        report = json.loads(out)
        self.assertEqual(code, 0, out)
        run = report["rehearsal"]
        self.assertEqual([step["name"] for step in run["steps"]], ["gate-baseline", "gate-11", "intake", "retrain-dry-run"])
        self.assertEqual([step["exit_code"] for step in run["steps"]], [0] * 4)
        self.assertEqual((run["gate"]["items"], run["gate"]["fail"], run["gate"]["baseline_ready"]), (11, 0, True))
        self.assertGreaterEqual(run["gate"]["recordings"], 11)
        self.assertEqual(run["missing"], [])
        self.assertIn("s1_train.py", run["plan"])
        self.assertFalse(report["ready"], "GPU 를 보지 않고 준비됐다고 하면 안 된다")
        self.assertEqual(tree(self.tmp), before)

    def test_says_the_gpu_was_not_checked(self) -> None:
        code, out = self.run_cli(ready_check, "--rehearsal-only")
        self.assertEqual(code, 0, out)
        self.assertIn("GPU", out)
        self.assertIn("확인하지 않았다", out)

    def test_launches_overwrites_and_downloads_nothing(self) -> None:
        # given: 학습 코드가 한 줄이라도 실행되면 흔적이 남는 GPT-SoVITS 와, 이미 있는 사용자 데이터
        ran = self.tmp / "ran.txt"
        for script in self.project.sovits_root.rglob("*.py"):
            write(script, f"open({str(ran)!r}, 'a').write(__file__)")
        self.bring_voice()
        write(self.packages / "sitecustomize.py", WATCHER)
        log = write(self.tmp / "watch.log", "")
        os.environ["WATCH_LOG"] = str(log)
        os.environ["PRETRAINED_MODELS_ROOT"] = str(self.models)  # 사용자의 진짜 모델 폴더를 가리켜도 건드리지 않는다
        before = {name: tree(folder) for name, folder in (("kit", self.project.root), ("sovits", self.project.sovits_root))}
        # when
        code, out = self.run_cli(ready_check)
        # then
        self.assertEqual(code, 0, out)
        self.assertFalse(ran.exists())
        self.assertEqual({"kit": tree(self.project.root), "sovits": tree(self.project.sovits_root)}, before)
        events = [line.split("\t", 1) for line in log.read_text(encoding="utf-8").splitlines()]
        self.assertTrue(any(kind == "write" for kind, _ in events), "지켜보는 장치가 돌지 않았다")
        self.assertEqual([event for event in events if event[0] != "write"], [])
        outside = [name for kind, name in events if ready_check.SANDBOX_PREFIX not in name and name != os.devnull]
        self.assertEqual(outside, [])

    def test_leaves_nothing_in_the_temporary_folder(self) -> None:
        place = self.tmp / "temporary"
        place.mkdir()
        with mock.patch.object(tempfile, "tempdir", str(place)):
            ready_check.rehearse(self.project)
        self.assertEqual(list(place.iterdir()), [])

    def test_a_broken_setting_stops_the_rehearsal(self) -> None:
        self.project.config["retrain"]["checkpoint_every"] = 99
        write(self.tmp / "canary.json", json.dumps(self.project.config))
        code, report = self.report()
        self.assertEqual((code, report["blocked"]["code"]), (1, "rehearsal_failed"))
        self.assertIn("checkpoint_every", report["blocked"]["detail"])


class SharedRuleTests(MachineTest):
    def test_the_minimum_is_the_same_as_the_start_button(self) -> None:
        self.assertEqual(ready_check.MIN_TRAIN, studio_api.MIN_TRAIN)

    def test_lists_what_missing_reports(self) -> None:
        """학습 어댑터가 요구하는 목록을 따로 적지 않고 그대로 쓴다."""
        shutil.rmtree(self.project.sovits_root)
        job = training.Job(self.project, self.project.data, {"artifacts": []})
        message = "\n".join(problem.internal or "" for problem in job.problems())
        for path in job.needed():
            self.assertIn(str(path), message)


if __name__ == "__main__":
    unittest.main()
