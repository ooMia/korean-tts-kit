#!/usr/bin/env python3
"""사용자가 보는 글에 내부 엔진의 이름과 경로가 나오지 않는지, 그리고 학습 백엔드 계약과 선택을 확인한다.

명령을 진짜 인자로 부르고 화면에 나온 글 전체를 본다. 폴더 배치는 컨테이너와 같다. 프로젝트 폴더가 엔진 폴더 안에
있어(<엔진 폴더>/voice) 경로 하나만 그대로 찍어도 엔진 이름이 드러난다.
"""

from __future__ import annotations

import ast
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import checkpoints
import compare_epochs
import engine
import gate_check
import intake
import pretrained_models
import promote
import ready_check
import registry
import retrain_job
import tts_gateway
from engines.registry import build_training_backend, normalize_backend
from engines.training_base import TrainingBackend, TrainingPlan, TrainingRequest, TrainingUnavailable
from fakes import FakeEngine, make_sovits_root, write
from fixtures import ReadyTest, make_snapshot
from test_ready_check import GOOD_SMI, GOOD_TORCH, MachineTest

# 엔진 이름, 그 폴더와 스크립트, 가중치 파일, 설정 이름, 옛 프로필 이름. 옛 이름도 입력으로는 계속 받는다.
INTERNAL = re.compile(
    r"sovits|tts_infer|api_v2|/workspace|pretrained_models(?!\.py)|s1_train|s2_train|get-text|get-hubert|get-sv|get-semantic"
    r"|s1v3|s2[gd]v|s1longer|eres2net|chinese-|gpt_epochs|--gpt\b|v2Pro|v5-?(?:turbo|dev)|\bgsv\b", re.I)
SCRIPTS = registry.SCRIPTS


class CleanOutput(unittest.TestCase):
    def assertClean(self, text: str) -> None:
        found = sorted({match.group(0) for match in INTERNAL.finditer(text)})
        self.assertEqual(found, [], f"사용자에게 내부 이름이 보인다: {found}\n{text}")

    def inside_the_engine_folder(self) -> None:
        """프로젝트 폴더를 컨테이너처럼 엔진 폴더 안으로 옮긴다."""
        home = self.project.sovits_root / "voice"
        if self.project.root.exists():
            shutil.move(self.project.root, home)
        self.project = registry.Project(home, self.tmp / "canary.json")
        self.assertRegex(str(self.project.root), INTERNAL)


class HelpTests(CleanOutput):
    def test_no_command_names_the_engine_in_its_help(self) -> None:
        """scripts/ 에서 직접 실행할 수 있는 것을 모두 찾아서 본다. 새 명령도 저절로 들어온다."""
        commands = [(path.name,) for path in sorted(SCRIPTS.glob("*.py"))
                    if not path.name.startswith(("test_", "fakes")) and "__main__" in path.read_text(encoding="utf-8")]
        self.assertGreaterEqual(len(commands), 13)
        commands += [("promote.py", name) for name in ("register", "canary", "force", "approve", "promote", "rollback", "status")]
        for command in commands:
            with self.subTest(command):
                done = subprocess.run([sys.executable, str(SCRIPTS / command[0]), *command[1:], "--help"],
                                      capture_output=True, text=True, encoding="utf-8")
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn("usage", done.stdout)
                self.assertClean(done.stdout + done.stderr)

    def test_a_wrong_argument(self) -> None:
        for name in ("ready_check.py", "retrain_job.py"):
            with self.subTest(name):
                done = subprocess.run([sys.executable, str(SCRIPTS / name), "--no-such"], capture_output=True, text=True, encoding="utf-8")
                self.assertEqual(done.returncode, 2)
                self.assertClean(done.stdout + done.stderr)

    def test_the_commands_users_copy_do_not_name_the_engine(self) -> None:
        text = (registry.ROOT / "README.md").read_text(encoding="utf-8")
        block = re.search(r'<a id="first-run"></a>.*?```nu\n(.*?)```', text, re.S)[1]
        self.assertEqual(len(block.strip().splitlines()), 3)
        self.assertClean(block)
        docker = (registry.ROOT / "docs" / "docker.md").read_text(encoding="utf-8")
        for line in re.findall(r"^\s*docker compose exec tts python scripts/.*$", docker, re.M):
            with self.subTest(line.strip()):
                self.assertClean(line)


class ReadyCheckOutputTests(MachineTest, CleanOutput):
    """점검의 모든 결과를 글과 JSON 으로 본다."""

    def setUp(self) -> None:
        super().setUp()
        self.inside_the_engine_folder()
        self.models = self.project.sovits_root / "GPT_SoVITS" / "pretrained_models"

    def both(self, code: str | None) -> str:
        """막은 원인이 code 인지 보고, 두 형식 모두 깨끗한지 확인한다."""
        _, shown = self.run_cli(ready_check)
        _, listed = self.run_cli(ready_check, "--json")
        blocked = json.loads(listed)["blocked"]
        self.assertEqual(blocked and blocked["code"], code, listed)
        self.assertClean(shown)
        self.assertClean(listed)
        return shown

    def test_every_machine_problem(self) -> None:
        self.skip_rehearsal()
        engine_code, weight = self.project.sovits_root / "api_v2.py", self.models / "v2Pro/s2Gv2ProPlus.pth"
        kept = {path: path.read_bytes() for path in (engine_code, weight)}
        speech = self.project.sovits_root / "GPT_SoVITS" / "TTS_infer_pack" / "TTS.py"
        cases = {
            "gpu_missing": (lambda: self.smi("print('No devices were found')"), lambda: self.smi(GOOD_SMI)),
            "undetermined": (lambda: self.torch("raise ImportError('no torch')"), lambda: self.torch(GOOD_TORCH)),
            "cuda_mismatch": (lambda: self.torch(GOOD_TORCH.replace("lambda: True", "lambda: False")), lambda: self.torch(GOOD_TORCH)),
            "vram_low": (lambda: self.smi("print('GTX, 580.10, 4096, 100')"), lambda: self.smi(GOOD_SMI)),
            "gpu_busy": (lambda: self.smi("print('RTX, 580.10, 8188, 3000')"), lambda: self.smi(GOOD_SMI)),
            "disk_low": (lambda: self.disk(1), lambda: self.disk(500)),
            "engine_missing": (engine_code.unlink, lambda: engine_code.write_bytes(kept[engine_code])),
            "model_missing": (weight.unlink, lambda: weight.write_bytes(kept[weight])),
            "model_incomplete": (lambda: weight.write_bytes(b""), lambda: weight.write_bytes(kept[weight])),
            "package_missing": (lambda: write(speech, "import resampy"), speech.unlink),
        }
        for code, (breaks, repairs) in cases.items():
            with self.subTest(code):
                breaks()
                self.both(code)
                repairs()

    def test_a_model_that_cannot_be_judged(self) -> None:
        self.skip_rehearsal()
        (self.models / "s1v3.ckpt").write_bytes(b"\x80\x02" + b"x" * 100)
        self.both(None)

    def test_the_base_model_can_be_registered_with_the_command_it_shows(self) -> None:
        self.skip_rehearsal()
        shutil.rmtree(self.project.models)
        shown = self.both("base_missing")
        command = re.search(r"python scripts/promote\.py (.+)$", shown, re.M)
        code, out = self.run_cli(promote, *command[1].split())
        self.assertEqual(code, 0, out)
        self.assertEqual(registry.load_state(self.project)["prod"], "base")

    def test_missing_things_are_answered_with_the_command_that_prepares_them(self) -> None:
        self.skip_rehearsal()
        (self.models / "s1v3.ckpt").unlink()
        self.assertIn(build_training_backend("default").prepare_command(), self.both("model_missing"))

    def test_every_voice_problem(self) -> None:
        self.skip_rehearsal()
        self.both(None)  # 아직 음성이 없다
        self.bring_voice()
        self.both(None)
        reference, manifest = self.project.data / "eval" / "ref.wav", self.project.data / "inbox" / "dummy" / "recordings.jsonl"
        reading = next((self.project.data / "eval" / "me").glob("*.wav"))
        rows = manifest.read_text(encoding="utf-8")
        cases = {
            "ref_missing": (reference, None),
            "ref_quality": (reference, ready_check.dummy_voice(1, muffled=True)),
            "eval_few": (reading, None),
            "data_format": (manifest, b"{not json}\n"),
            "train_few": (manifest, rows.replace("상자는", "상자|는").encode()),
        }
        for code, (path, content) in cases.items():
            with self.subTest(code):
                good = path.read_bytes()
                path.write_bytes(content) if content is not None else path.unlink()
                self.both(code)
                path.write_bytes(good)

    def test_the_whole_run_with_a_real_rehearsal(self) -> None:
        self.bring_voice()
        self.assertIn("준비됐다", self.both(None))

    def test_a_rehearsal_that_fails(self) -> None:
        self.project.config["retrain"]["checkpoint_every"] = 99
        write(self.tmp / "canary.json", json.dumps(self.project.config))
        self.both("rehearsal_failed")

    def test_only_verbose_names_the_adapter(self) -> None:
        self.skip_rehearsal()
        (self.models / "s1v3.ckpt").unlink()
        _, shown = self.run_cli(ready_check, "--verbose")
        self.assertIn("gpt-sovits", shown)
        self.assertIn("s1v3.ckpt", shown)
        report = json.loads(self.run_cli(ready_check, "--verbose", "--json")[1])
        self.assertEqual(report["adapter"], "gpt-sovits")
        self.assertNotIn("adapter", json.loads(self.run_cli(ready_check, "--json")[1]))


class RetrainOutputTests(ReadyTest, CleanOutput):
    overrides = {"gpu": {"query": [sys.executable, "-c", "print(1234)"]}}

    def setUp(self) -> None:
        super().setUp()
        self.inside_the_engine_folder()
        self.snapshot = make_snapshot(self.project, 12)

    def run_clean(self, expected: int, *args: str) -> str:
        code, out = self.run_cli(retrain_job, *args)
        self.assertEqual(code, expected, out)
        self.assertClean(out)
        return out

    def test_the_plan(self) -> None:
        out = self.run_clean(0, "--dry-run", "--checkpoint-every", "2")
        self.assertIn(self.snapshot.name, out)

    def test_a_finished_training_and_its_evaluation(self) -> None:
        self.assertIn("staging 으로 등록했다", self.run_clean(0, "--checkpoint-every", "2"))

    def test_the_epoch_comparison(self) -> None:
        self.run_clean(0)
        for args in (("--dry-run",), ("--epochs", "5,15", "--seeds", "1")):
            code, out = self.run_cli(compare_epochs, *args)
            self.assertEqual(code, 0, out)
            self.assertClean(out)

    def test_every_failure_while_training(self) -> None:
        cases = {
            "1_get_text": "exit", "2_get_hubert_wav32k": "drop", "2_get_sv": "drop", "3_get_semantic": "drop",
            "s2_train": "exit", "s1_train": "unsaved",
        }
        for script, failure in cases.items():
            with self.subTest(script):
                make_sovits_root(self.project.sovits_root, **{script: failure})
                self.run_clean(1, "--no-gate")
                error = json.loads(max((self.project.data / "runs").glob("*/job.json")).read_text(encoding="utf-8"))["error"]
                self.assertClean(error)  # 화면의 실행 이력에도 이 글이 나온다
                shutil.rmtree(self.project.data / "runs")

    def test_a_silent_model_and_a_time_limit(self) -> None:
        make_sovits_root(self.project.sovits_root, s1_train="silent", s2_train="silent")
        self.run_clean(1, "--no-gate")
        shutil.rmtree(self.project.data / "runs")
        make_sovits_root(self.project.sovits_root, s2_train="hang")
        self.project.config["retrain"]["timeout_hours"] = 2 / 3600
        write(self.tmp / "canary.json", json.dumps(self.project.config))
        self.run_clean(1, "--no-gate")

    def test_a_checkpoint_that_could_not_be_kept(self) -> None:
        full = OSError(28, "No space left on device", str(self.project.data / "runs" / "x.pth"))
        with mock.patch.object(checkpoints, "_copy", side_effect=full):
            self.assertIn("No space left on device", self.run_clean(0, "--no-gate", "--checkpoint-every", "2"))

    def test_what_the_trainer_itself_printed(self) -> None:
        """남의 프로그램이 찍은 오류는 고칠 수 없으므로 보여 주기 전에 이름과 경로를 뺀다. 원인은 남긴다."""
        root = self.project.sovits_root
        write(root / "GPT_SoVITS/s2_train.py", f"""import sys
print('  File "{root}/GPT_SoVITS/s2_train.py", line 12, in GPT_SoVITS.TTS_infer_pack')
print('loading {root}/GPT_SoVITS/pretrained_models/v2Pro/s2Gv2ProPlus.pth')
sys.exit('RuntimeError: CUDA out of memory in GPT-SoVITS')""")
        self.assertIn("CUDA out of memory", self.run_clean(1, "--no-gate"))

    def test_an_engine_that_does_not_start_for_the_trial(self) -> None:
        root = self.project.sovits_root
        write(root / "api_v2.py", f"raise SystemExit('ModuleNotFoundError: GPT_SoVITS.TTS_infer_pack in {root}/api_v2.py')")
        self.assertIn("ModuleNotFoundError", self.run_clean(1, "--no-gate"))

    def test_what_is_missing_before_training(self) -> None:
        backend = build_training_backend("default")
        shutil.rmtree(self.project.sovits_root / "GPT_SoVITS")
        for args in (("--no-gate",), ("--dry-run",)):
            with self.subTest(args):
                self.assertIn(backend.prepare_command(), self.run_clean(2 if args == ("--no-gate",) else 0, *args))

    def test_every_other_refusal(self) -> None:
        self.run_clean(2, "--no-gate", "--checkpoint-every", "9")
        self.run_clean(2, "--model-profile", "v5-turbo")
        self.run_clean(2, "--model-profile", "nope")
        lock = registry.Lock(self.project, "gpu")
        self.assertTrue(lock.acquire())
        self.run_clean(3, "--no-gate")
        lock.release()
        (self.project.data / "eval" / "ref.wav").unlink()
        self.assertIn("data/eval/ref.wav", self.run_clean(2, "--no-gate"))
        shutil.rmtree(self.project.models)
        self.run_clean(2)  # 비교할 기준 모델도 없다
        shutil.rmtree(self.project.data / "approved")
        self.run_clean(2)

    def test_only_verbose_names_the_adapter(self) -> None:
        _, out = self.run_cli(retrain_job, "--dry-run", "--verbose")
        self.assertIn("gpt-sovits", out)
        self.assertIn("s2_train.py", out)


class OtherCommandTests(ReadyTest, CleanOutput):
    """점검과 학습 말고도 사용자가 부르는 명령. 폴더 배치는 컨테이너와 같다."""

    def setUp(self) -> None:
        super().setUp()
        self.inside_the_engine_folder()
        os.environ["TTS_GATEWAY_TOKEN"] = "0123456789abcdef"

    def clean(self, module, expected: int, *args) -> str:
        code, out = self.run_cli(module, *args)
        self.assertEqual(code, expected, out)
        self.assertClean(out)
        return out

    def profile(self, expected: int, *args: str) -> str:
        """pretrained_models.py 는 --root 의 뜻이 달라 따로 부른다."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = pretrained_models.main(["--engine-root", str(self.project.sovits_root), "--config", str(self.tmp / "canary.json"), *args])
        self.assertEqual(code, expected, out.getvalue())
        return out.getvalue()

    def test_registering_a_model(self) -> None:
        for args, expected in {
            ("again",): 2,
            ("again", "--voice-weights", "x.pth"): 2,
            ("again", "--style-weights", "no.ckpt", "--voice-weights", "no.pth"): 2,
            ("again", "--model-profile", "nope"): 2,
            ("again", "--model-profile", "fast", "--mode", "finetune"): 2,
            ("again", "--model-profile", "fast", "--prod"): 1,
            ("base", "--model-profile", "standard"): 1,
            ("again", "--model-profile", "fast", "--dry-run"): 0,
            ("again", "--model-profile", "fast"): 0,
        }.items():
            with self.subTest(args):
                self.clean(promote, expected, "register", *args)
        self.clean(promote, 0, "status")
        self.clean(promote, 1, "canary", "again", "--weight", "10")
        self.clean(promote, 2, "canary", "no-such", "--weight", "10")

    def test_a_model_file_that_is_not_there(self) -> None:
        folder = self.project.sovits_root / "GPT_SoVITS/pretrained_models"
        (folder / "gsv-v5-pretrained/s2Gv5turbo.pth").unlink()
        self.assertIn("fast", self.clean(promote, 2, "register", "again", "--model-profile", "fast"))
        self.assertIn("s2Gv5turbo.pth", self.run_cli(promote, "register", "again", "--model-profile", "fast", "--verbose")[1])
        shown = self.profile(1, "--check", "fast")
        self.assertClean(shown)
        self.assertIn("1개", shown)
        self.assertIn("s2Gv5turbo.pth", self.profile(1, "--check", "fast", "--verbose"))
        (folder / "s1v3.ckpt").unlink()
        self.assertIn(build_training_backend("default").prepare_command(), self.clean(promote, 2, "register", "again", "--model-profile", "standard"))
        self.assertClean(self.profile(1, "--check", "standard"))

    def test_the_list_of_profiles(self) -> None:
        shown = self.profile(0, "--list")
        self.assertClean(shown)
        self.assertEqual([line.split()[0] for line in shown.splitlines()], ["standard", "fast", "research"])
        self.assertClean(self.profile(0, "--check", "standard"))
        self.assertClean(self.profile(2, "--check", "nope"))

    def test_the_old_names_still_work_and_are_recorded_the_same(self) -> None:
        for new, old in (("standard", "v2ProPlus"), ("fast", "v5-turbo"), ("research", "v5-dev")):
            with self.subTest(old):
                self.assertEqual(pretrained_models.resolve_profile_id(new), old)
                self.assertEqual(pretrained_models.resolve_profile_id(old), old)
                self.clean(promote, 0, "register", f"by-{new}", "--model-profile", new)
                self.clean(promote, 0, "register", f"by-old-{new}", "--model-profile", old)
                config = [registry.load_manifest(self.project, name)["config"] for name in (f"by-{new}", f"by-old-{new}")]
                self.assertEqual(config[0], config[1])
                self.assertEqual(config[0]["model_profile"], old)
        make_snapshot(self.project, 12)
        self.assertEqual(self.clean(retrain_job, 0, "--dry-run", "--model-profile", "v2ProPlus"),
                         self.clean(retrain_job, 0, "--dry-run", "--model-profile", "standard"))
        gpt, sovits = self.weights("mine", 130)
        self.clean(promote, 0, "register", "by-old-flags", "--gpt", gpt, "--sovits", sovits)
        self.clean(promote, 0, "register", "by-new-flags", "--style-weights", gpt, "--voice-weights", sovits)
        old, new = (registry.load_manifest(self.project, name) for name in ("by-old-flags", "by-new-flags"))
        self.assertEqual((old["config"], old["weights_sha256"]), (new["config"], new["weights_sha256"]))

    def test_the_evaluation_alone(self) -> None:
        self.clean(gate_check, 2)
        registry.register(self.project, "cand", *self.weights("cand", 105))
        self.clean(gate_check, 0, "--dry-run")
        self.clean(gate_check, 0, "cand")
        root = self.project.sovits_root
        write(root / "api_v2.py", f"raise SystemExit('ModuleNotFoundError: GPT_SoVITS.TTS_infer_pack in {root}/api_v2.py')")
        registry.register(self.project, "cand2", *self.weights("cand2", 105))
        self.assertIn("ModuleNotFoundError", self.clean(gate_check, 1, "cand2"))

    def test_what_the_engine_answers_when_it_refuses(self) -> None:
        gpt, sovits = self.weights("m", 100)
        server = FakeEngine(weights={"gpt": gpt, "sovits": sovits}).start()
        self.addCleanup(server.close)
        with self.assertRaises(engine.EngineError) as caught:
            engine.Engine(self.project, server.server_port)._call(f"/set_gpt_weights?weights_path={self.project.sovits_root}/no.ckpt", 5)
        self.assertIn("No such file", str(caught.exception))
        self.assertClean(str(caught.exception))

    def test_the_servers(self) -> None:
        self.clean(tts_gateway, 0, "--dry-run")
        os.environ["TTS_GATEWAY_TOKEN"] = "short"
        self.clean(tts_gateway, 2)
        os.environ["TTS_GATEWAY_TOKEN"] = "0123456789abcdef"
        shutil.rmtree(self.project.models)
        self.clean(tts_gateway, 2, "--dry-run")
        for value in ("default", "no-such-engine"):
            with self.subTest(value):
                done = subprocess.run([sys.executable, str(SCRIPTS / "serve_standalone.py"), "--dry-run"], capture_output=True,
                                      text=True, encoding="utf-8", env={**os.environ, "TTS_BACKEND": value})
                self.assertEqual(done.returncode, 2, done.stdout)
                self.assertClean(done.stdout + done.stderr)

    def test_a_setting_file_that_cannot_be_read(self) -> None:
        broken = write(self.project.root / "broken.json", "{")
        for module in (ready_check, retrain_job, intake, gate_check, tts_gateway):
            with self.subTest(module.__name__):
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    code = module.main(["--root", str(self.project.root), "--config", str(broken)])
                self.assertEqual(code, 2)
                self.assertClean(out.getvalue())

    def test_the_drill_record(self) -> None:
        self.assertClean((registry.ROOT / "docs" / "canary-drill.log").read_text(encoding="utf-8"))  # test_drill 이 실제 출력과 같은지 본다


class SelectionTests(ReadyTest, CleanOutput):
    def setUp(self) -> None:
        super().setUp()
        make_snapshot(self.project, 12)
        del sys.modules["faster_whisper"]  # 점검은 설치 여부만 보고, 없으면 드라이런이 대역을 놓는다

    def use(self, value: str) -> None:
        os.environ["TTS_BACKEND"] = value

    def test_the_default_needs_no_engine_name(self) -> None:
        for value in ("", "default", "all", "gpt-sovits"):
            with self.subTest(value):
                self.assertEqual(build_training_backend(value).backend_id, "gpt-sovits")
        self.assertEqual(normalize_backend("default"), normalize_backend(""))

    def test_the_mock_shows_the_flow_but_never_says_it_is_ready(self) -> None:
        self.use("mock")
        shutil.rmtree(self.project.sovits_root)  # 엔진도 GPU 도 없는 곳
        ready_check.write_dummy_data(self.project)
        code, out = self.run_cli(ready_check)
        self.assertEqual(code, 0, out)
        self.assertClean(out)
        self.assertNotIn("준비됐다", out)
        self.assertFalse(json.loads(self.run_cli(ready_check, "--json")[1])["ready"])
        code, out = self.run_cli(retrain_job, "--dry-run")
        self.assertEqual(code, 0, out)
        before = registry.manifests(self.project)
        code, out = self.run_cli(retrain_job, "--no-gate")
        self.assertEqual(code, 2, out)
        self.assertClean(out)
        self.assertEqual(registry.manifests(self.project), before)

    def test_an_external_service_cannot_train_here(self) -> None:
        self.use("http-vendor")
        for module, expected in ((ready_check, 1), (retrain_job, 2)):
            with self.subTest(module.__name__):
                code, out = self.run_cli(module)
                self.assertEqual(code, expected, out)
                self.assertIn("TTS_BACKEND", out)
                self.assertClean(out)

    def test_an_unknown_value_lists_only_neutral_choices(self) -> None:
        self.use("no-such-engine")
        for module in (ready_check, retrain_job):
            with self.subTest(module.__name__):
                code, out = self.run_cli(module)
                self.assertEqual(code, 2, out)
                self.assertIn("no-such-engine", out)
                self.assertClean(out)

    def test_choosing_another_backend_does_not_load_the_adapter(self) -> None:
        code = ("import sys; from engines.registry import build_training_backend as build; build({!r}); "
                "sys.exit(any(name.startswith('engines.gpt_sovits') for name in sys.modules))")
        for value, loaded in (("mock", 0), ("http-vendor", 0), ("default", 1)):
            with self.subTest(value):
                done = subprocess.run([sys.executable, "-c", code.format(value)], cwd=registry.ROOT, capture_output=True, text=True)
                self.assertEqual(done.returncode, loaded, done.stderr)


class ContractTests(ReadyTest):
    def test_the_commands_know_only_the_contract(self) -> None:
        """두 명령의 코드에는 어댑터와 엔진 전용 모듈을 가리키는 것이 없다."""
        for name in ("ready_check.py", "retrain_job.py"):
            source = (SCRIPTS / name).read_text(encoding="utf-8")
            imported = set()
            for node in ast.walk(ast.parse(source)):
                if isinstance(node, ast.Import):
                    imported |= {alias.name for alias in node.names}
                elif isinstance(node, ast.ImportFrom):
                    imported.add(node.module)
            with self.subTest(name):
                self.assertFalse({module for module in imported if "sovits" in module or module in ("pretrained_models", "checkpoints")})
                self.assertIsNone(INTERNAL.search(source), INTERNAL.search(source))

    def test_a_backend_written_elsewhere_works_with_both_commands(self) -> None:
        """새 엔진은 계약만 구현하면 된다. 두 명령을 고치지 않는다."""
        project, asked = self.project, []

        class Another(TrainingBackend):
            backend_id = "another"

            def check_env(self, project):
                asked.append("check_env")
                return []

            def problems(self, request):
                return []

            def dry_run(self, request):
                asked.append("dry_run")
                return TrainingPlan(("다른 엔진의 계획",), ())

            def train(self, request):
                asked.append(("train", request.snapshot.name))
                registry.register(request.project, "another-1", *request.project.weights("base"))
                return "another-1"

        snapshot = make_snapshot(project, 12)
        with mock.patch.object(ready_check, "build_training_backend", Another), \
                mock.patch.object(retrain_job, "build_training_backend", Another):
            done = ready_check.Check("rehearsal", "더미 음성 드라이런", "pass", "됨")
            with mock.patch.object(ready_check, "rehearse", return_value=(done, {})):
                self.run_cli(ready_check)
            self.assertIn("다른 엔진의 계획", self.run_cli(retrain_job, "--dry-run")[1])
            code, out = self.run_cli(retrain_job, "--no-gate")
        self.assertEqual(code, 0, out)
        self.assertEqual(asked, ["check_env", "dry_run", ("train", snapshot.name)])
        self.assertIn("another-1", [model["model_id"] for model in registry.manifests(project)])

    def test_the_refusals_are_part_of_the_contract(self) -> None:
        bundle = {"artifacts": [{"split": "train"}, {"split": "val"}]}
        request = TrainingRequest(self.project, Path("dataset-v20260101"), bundle)
        for value in ("mock", "http-vendor"):
            with self.subTest(value):
                backend = build_training_backend(value)
                self.assertFalse(backend.trains)
                self.assertTrue(backend.check_env(self.project))
                backend.dry_run(request)
                with self.assertRaises(TrainingUnavailable):
                    backend.train(request)

    def test_the_project_folder_can_come_from_the_environment(self) -> None:
        with mock.patch.dict(os.environ, {"TTS_KIT_ROOT": str(self.tmp)}):
            self.assertEqual(registry.make_parser("").parse_args([]).root, self.tmp)
            self.assertEqual(registry.make_parser("").parse_args(["--root", "x"]).root, Path("x"))
        os.environ.pop("TTS_KIT_ROOT", None)
        self.assertEqual(registry.make_parser("").parse_args([]).root, registry.ROOT)
        dockerfile = (registry.ROOT / "engines" / "gpt_sovits" / "Dockerfile").read_text(encoding="utf-8")
        served = re.search(r'"--root", "([^"]+)"', dockerfile)[1]
        self.assertIn(f"TTS_KIT_ROOT={served}", dockerfile)  # 서버와 명령이 같은 폴더를 본다


if __name__ == "__main__":
    unittest.main()
