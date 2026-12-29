#!/usr/bin/env python3
"""승격한 데이터 스냅샷으로 GPT-SoVITS 를 다시 학습해, 새 모델을 staging 으로 등록하고 자동 평가까지 한다.

사용 예 (GPT-SoVITS 가 설치된 곳에서 실행한다. Docker 라면 컨테이너 안이다):
  python scripts/retrain_job.py --dry-run                 무엇을 어떤 순서로 돌릴지만 본다
  python scripts/retrain_job.py                           가장 새 스냅샷으로 학습한다
  python scripts/retrain_job.py --if-due --pause-gateway  예약 실행용. 때가 됐을 때만, 서비스를 잠시 내리고 학습한다
  python scripts/retrain_job.py --bundle data/approved/dataset-v20261223/pipeline_bundle.json
  python scripts/retrain_job.py --checkpoint-every 2      2 에포크마다 중간 가중치도 남긴다(디스크를 더 쓴다)

- 언제나 사전학습 모델에서 시작해 스냅샷의 학습 쪽 녹음 전부로 학습한다. 지난 결과에 이어서 학습하지 않으므로
  나쁜 녹음을 스냅샷에서 빼면 그 영향도 함께 사라진다.
- 소수 데이터셋 파인튜닝은 v2ProPlus(기본) 전용이다. v5-turbo · v5-dev 는 Zero-Shot 전용이라
  --model-profile 로 고르면 종료 코드 2 와 함께 거절한다(업스트림 e91506f 에 v5 파인튜닝 코드가 없다).
- 서비스 중인 모델과 트래픽 설정은 바꾸지 않는다. 어디서 실패하든 등록하지 않고 끝나고, 과정은
  data/runs/<model_id>/ 에 남는다.
- 때가 된 것은 아직 학습하지 않은 스냅샷이 있고, 지난 학습(처음이면 첫 스냅샷) 뒤로 retrain.interval_days 일이
  지났거나 새 녹음이 retrain.min_new_items 개 이상일 때다. 한 번 시도한 스냅샷은 실패했어도 저절로 다시 돌리지 않는다.
- 중간 가중치는 기본으로 남기지 않는다(retrain.checkpoint_every 0). 켜면 data/runs/<model_id>/checkpoints/ 에 남고,
  등록하는 것은 그대로 마지막 에포크 한 쌍이다.

종료 코드: 0 됨, 1 학습이나 평가 실패, 2 입력 문제, 3 지금은 할 때가 아님(때가 안 됐거나 GPU 가 쓰이는 중)
"""

from __future__ import annotations

import argparse
import calendar
import contextlib
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import NamedTuple

import checkpoints
import engine
import gate_check
import pretrained_models
import registry
from engine import Engine, EngineError
from intake import BUNDLE, SUMS, leaks, snapshots, verify_snapshot
from prepare_prompts import wav_info
from registry import InputError, NotNow, Project, Rejected, sha256

TRIAL = "안녕하세요. 새로 배운 목소리로 읽는 첫 문장입니다."
SAMPLE_SEC = 5  # 학습하는 동안 GPU 메모리를 재는 간격


class Step(NamedTuple):
    script: str
    arguments: tuple[str, ...]
    check: Callable[[], object]


def set_yaml(text: str, train: dict, top: dict) -> str:
    """s1longer-v2.yaml 의 값을 바꾼다. JSON 값은 그대로 YAML 값이라 PyYAML 이 없어도 된다."""
    lines = text.splitlines()
    start = lines.index("train:") + 1
    end = next((i for i in range(start, len(lines)) if lines[i][:1].strip()), len(lines))
    kept = [line for line in lines[start:end] if line.split(":")[0].strip() not in train]
    added = [f"  {key}: {json.dumps(value)}" for key, value in train.items()]
    return "\n".join([*lines[:start], *kept, *added, *lines[end:], *(f"{k}: {json.dumps(v)}" for k, v in top.items())]) + "\n"


def commit_of(repository: Path) -> str | None:
    """체크아웃한 커밋. 컨테이너에는 git 명령이 없을 수 있어 파일을 직접 읽는다."""
    git = repository / ".git"
    try:
        head = (git / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref: "):
            return head
        name = head[len("ref: ") :]
        if (git / name).exists():
            return (git / name).read_text(encoding="utf-8").strip()
        packed = (line.split() for line in (git / "packed-refs").read_text(encoding="utf-8").splitlines())
        return next((entry[0] for entry in packed if entry[1:] == [name]), None)
    except OSError:
        return None


class Job:
    """학습 한 번. 작업 폴더와 이름이 매번 새것이라 앞선 학습의 체크포인트를 이어받지 않는다."""

    def __init__(self, project: Project, snapshot: Path, bundle: dict, checkpoint_every: int | None = None,
                 model_profile: str | None = None) -> None:
        self.project = project
        self.snapshot = snapshot
        self.settings = {"checkpoint_every": 0, **project.config["retrain"]}
        if checkpoint_every is not None:
            self.settings["checkpoint_every"] = checkpoint_every
        self.every = self.settings["checkpoint_every"]
        self.epochs = {"sovits": self.settings["sovits_epochs"], "gpt": self.settings["gpt_epochs"]}
        self.half = project.config["engine"]["is_half"]
        configured = (project.config.get("engine") or {}).get("model_profile") if isinstance(project.config.get("engine"), dict) else None
        try:
            self.profile_id = pretrained_models.resolve_profile_id(model_profile if model_profile is not None else configured)
        except pretrained_models.ProfileError as exc:
            raise InputError(str(exc)) from exc
        self.profile = pretrained_models.profile(self.profile_id)
        if not self.profile["supports_finetune"]:
            raise InputError(pretrained_models.finetune_unsupported_message(self.profile_id))
        self.mode = "finetune"
        self.version = self.profile["version"]
        self.paths = pretrained_models.resolved_paths(self.profile_id, project=project)
        self.lora_rank = int(self.settings.get("lora_rank", 32)) if "lora" in (self.profile["s2_trainer"] or "") else None
        self.items = [item for item in bundle["artifacts"] if item["split"] == "train"]
        self.held_out = len(bundle["artifacts"]) - len(self.items)
        self.names = [Path(item["path"]).name for item in self.items]
        stamp = time.strftime("ft-%Y%m%d-%H%M%S")
        taken = {path.name for path in (project.data / "runs").glob(f"{stamp}*")}
        self.id = next(name for name in (stamp, *(f"{stamp}-{n}" for n in range(2, 99))) if name not in taken)
        self.folder = project.data / "runs" / self.id
        self.work = self.folder / "work"  # 특징과 체크포인트. 등록하면 지운다
        self.pretrained = {
            "gpt": str(self.paths["gpt"]),
            "sovits": str(self.paths["sovits"]),
        }
        if self.paths["sovits_d"] is not None:
            self.pretrained["sovits_d"] = str(self.paths["sovits_d"])
        self.vocoder = str(self.paths["vocoder"]) if self.paths["vocoder"] is not None else None
        self.features = {
            "bert_pretrained_dir": str(self.paths["bert"]),
            "cnhubert_base_dir": str(self.paths["hubert"]),
            "pretrained_s2G": self.pretrained["sovits"],
            "s2config_path": self.profile["s2_config"],
        }
        if self.paths["sv"] is not None:
            self.features["sv_path"] = str(self.paths["sv"])
        if self.vocoder is not None:
            self.features["vocoder_path"] = self.vocoder

    # --- 순서 ---

    def steps(self) -> list[Step]:
        prepare = "GPT_SoVITS/prepare_datasets"
        steps = [
            Step(f"{prepare}/1-get-text.py", (), lambda: self._collect("2-name2text.txt")),
            Step(f"{prepare}/2-get-hubert-wav32k.py", (), lambda: self._require_files({"4-cnhubert": ".pt", "5-wav32k": ""})),
        ]
        if self.profile["needs_sv"]:
            steps.append(Step(f"{prepare}/2-get-sv.py", (), lambda: self._require_files({"7-sv_cn": ".pt"})))
        steps += [
            Step(f"{prepare}/3-get-semantic.py", (), lambda: self._collect("6-name2semantic.tsv", "item_name\tsemantic_audio\n")),
            Step(self.profile["s2_trainer"], ("--config", str(self.folder / "s2.json")), lambda: self._trained("*.pth")),
            Step("GPT_SoVITS/s1_train.py", ("--config_file", str(self.folder / "s1.yaml")), lambda: self._trained("*.ckpt")),
        ]
        return steps

    def _require(self, done: Iterable[str]) -> None:
        """준비 스크립트는 녹음 하나가 실패해도 메시지만 찍고 정상 종료하므로 결과를 직접 센다."""
        done = set(done)
        if skipped := [name for name in self.names if name not in done]:
            raise Rejected(f"처리하지 못한 녹음 {len(skipped)}개: {', '.join(skipped[:5])}. 고치거나 dropped.txt 로 뺀다.")

    def _require_files(self, folders: dict[str, str]) -> None:
        for folder, suffix in folders.items():
            self._require(name.removesuffix(suffix) for name in (p.name for p in (self.work / folder).glob("*")))

    def _collect(self, name: str, header: str = "") -> None:
        """나눠 쓴 결과(…-0)를 학습기가 읽는 이름으로 옮긴다."""
        stem, suffix = name.split(".")
        part = self.work / f"{stem}-0.{suffix}"
        text = part.read_text(encoding="utf-8").strip("\n") if part.exists() else ""
        self._require(line.split("\t")[0] for line in text.split("\n"))
        (self.work / name).write_text(f"{header}{text}\n", encoding="utf-8", newline="\n")

    def _trained(self, pattern: str) -> Path:
        """학습기는 저장에 실패해도 정상 종료하므로 파일을 확인한다."""
        found = list((self.work / "weights").glob(pattern))
        if not found:
            raise Rejected(f"가중치가 저장되지 않았다({pattern} 0개)")
        return checkpoints.last_of(found)

    # --- 설정 ---

    def needed(self) -> list[str]:
        """GPT-SoVITS 폴더에 있어야 하는 코드와 사전 학습 모델. ready_check.py 도 이 목록을 읽는다."""
        feature_paths = [value for key, value in self.features.items() if key != "s2config_path"]
        needed = [*(step.script for step in self.steps()), *self.pretrained.values(), *feature_paths]
        return list(dict.fromkeys([*needed, self.profile["s2_config"], "GPT_SoVITS/configs/s1longer-v2.yaml", "api_v2.py"]))

    def missing(self) -> list[str]:
        """학습하기 전에 갖춰야 하는데 없는 것."""
        root, found = self.project.sovits_root, []
        if not isinstance(self.every, int) or isinstance(self.every, bool) or self.every < 0:
            found.append(f"checkpoint_every 는 0 이상의 정수여야 한다: {self.every!r}")
        else:
            found += [
                f"checkpoint_every {self.every} 가 {track}_epochs {epochs} 보다 길어 학습기가 가중치를 하나도 저장하지 않는다"
                for track, epochs in self.epochs.items() if self.every > epochs
            ]
        if not self.items:
            found.append(f"학습할 녹음이 없다. {self.snapshot.name} 의 녹음 {self.held_out}개가 모두 검증 쪽이다")
        if absent := [path for path in self.needed() if not (root / path).exists()]:
            message = f"{root} 에 GPT-SoVITS 파일이 없다: {', '.join(absent)}"
            if any("pretrained" in part.lower() or "pretrained_models" in part.lower() or "gsv-" in part.lower() for part in absent):
                target = self.paths["pretrained_dir"]
                message += f" (사전 학습 모델 경로: {target} / 확인: {pretrained_models.check_command(target)})"
            found.append(message)
        try:
            engine.reference(self.project)
        except InputError as exc:
            found.append(str(exc))
        return found

    def unsaved_ends(self) -> list[str]:
        """학습기는 에포크가 간격의 배수일 때만 저장한다. 그래서 마지막 에포크가 남지 않는 쪽을 미리 알린다."""
        return [
            f"{track}_epochs {epochs} 는 checkpoint_every {self.every} 의 배수가 아니다. "
            f"학습기가 저장하는 마지막은 {epochs - epochs % self.every} 에포크이고, 그것을 등록한다."
            for track, epochs in self.epochs.items() if 0 < self.every < epochs and epochs % self.every
        ]

    def write_inputs(self) -> None:
        for folder in ("weights", f"logs_s2_{self.version}", "logs_s1"):
            (self.work / folder).mkdir(parents=True)
        rows = [f"{self.snapshot / item['path']}|{item['speaker_id']}|ko|{item['text']}\n" for item in self.items]
        (self.folder / "train.list").write_text("".join(rows), encoding="utf-8", newline="\n")

        # webui.py 의 open1Ba, open1Bb 가 만드는 설정과 같다
        batch = self.settings["batch_size"] if self.half else max(1, self.settings["batch_size"] // 2)
        weights = str(self.work / "weights")
        root = self.project.sovits_root
        s2 = json.loads((root / self.features["s2config_path"]).read_text(encoding="utf-8"))
        s2["train"].update(
            batch_size=batch,
            epochs=self.settings["sovits_epochs"],
            save_every_epoch=self.every or self.settings["sovits_epochs"],
            text_low_lr_rate=self.settings["text_low_lr_rate"],
            grad_ckpt=self.settings["grad_ckpt"],
            pretrained_s2G=self.pretrained["sovits"],
            pretrained_s2D=self.pretrained.get("sovits_d", ""),
            if_save_latest=True,
            if_save_every_weights=True,
            gpu_numbers="0",
            **({} if self.half else {"fp16_run": False}),
        )
        s2["model"]["version"] = self.version
        if self.lora_rank is not None:
            s2["train"]["lora_rank"] = self.lora_rank
        s2["data"]["exp_dir"] = str(self.work)
        s2.update(s2_ckpt_dir=str(self.work), save_weight_dir=weights, name=self.id, version=self.version)
        registry.write_json(self.folder / "s2.json", s2)

        s1 = set_yaml(
            (root / "GPT_SoVITS/configs/s1longer-v2.yaml").read_text(encoding="utf-8"),
            train={
                "batch_size": batch,
                "epochs": self.settings["gpt_epochs"],
                "save_every_n_epoch": self.every or self.settings["gpt_epochs"],
                "if_save_latest": True,
                "if_save_every_weights": True,
                "if_dpo": False,
                "half_weights_save_dir": weights,
                "exp_name": self.id,
                **({} if self.half else {"precision": "32"}),
            },
            top={
                "pretrained_s1": self.pretrained["gpt"],
                "train_semantic_path": str(self.work / "6-name2semantic.tsv"),
                "train_phoneme_path": str(self.work / "2-name2text.txt"),
                "output_dir": str(self.work / f"logs_s1_{self.version}"),
            },
        )
        (self.folder / "s1.yaml").write_text(s1, encoding="utf-8", newline="\n")

    def environment(self) -> dict[str, str]:
        root = self.project.sovits_root
        paths = [root, *(root / p for p in ("GPT_SoVITS/BigVGAN", "tools", "tools/asr", "GPT_SoVITS", "tools/uvr5"))]
        return {
            **os.environ,
            **self.features,
            "PYTHONPATH": os.pathsep.join(map(str, paths)),
            "version": self.version,
            "is_half": str(self.half),
            "hz": "25hz",
            "inp_text": str(self.folder / "train.list"),
            "inp_wav_dir": "",
            "exp_name": self.id,
            "opt_dir": str(self.work),
            "i_part": "0",
            "all_parts": "1",
            "_CUDA_VISIBLE_DEVICES": "0",
        }

    # --- 실행 ---

    def show(self) -> None:
        minutes = sum(wav_info(self.snapshot / item["path"])[0] for item in self.items) / 60
        print(f"데이터  {self.snapshot.name}: 학습 {len(self.items)}개({minutes:.1f}분), 검증 {self.held_out}개는 쓰지 않는다")
        print(f"프로필  {self.profile['label']} [{self.profile_id}] · 아키텍처 {self.profile['architecture']} · 모드 소수 데이터셋 파인튜닝(finetune)")
        print(f"설정    {self.version}, {json.dumps(self.settings)}")
        print(f"시작점  {self.pretrained['gpt']}, {self.pretrained['sovits']}")
        for notice in self.unsaved_ends():
            print(f"주의    {notice}")
        for number, step in enumerate(self.steps(), 1):
            print(f"{number}. python -s {step.script}")
        print(f"{len(self.steps()) + 1}. GPU 메모리가 비는지 보고, 새 가중치로 한 문장을 합성한 뒤 staging 으로 등록")

    def record(self, status: str, error: str | None = None) -> None:
        self.state.update(status=status, error=error)
        registry.write_json(self.folder / "job.json", self.state)

    def run(self) -> str:
        """학습하고 시험 합성까지 되면 등록한다. 등록한 모델 이름을 돌려준다."""
        self.state = {
            "model_id": self.id, "dataset_version": self.snapshot.name, "started_at": registry.now(), "steps": {},
            "checkpoint_every": self.every, "checkpoints": None,
            "model_profile": self.profile_id, "mode": self.mode, "version": self.version,
            "finetune_maturity": self.profile["finetune_maturity"],
        }
        self.record("running")
        for notice in self.unsaved_ends():
            print(f"주의: {notice}", flush=True)
        try:
            self.write_inputs()
            self._train()
            weights = self._trained("*.ckpt"), self._trained("*.pth")
            if self.every:
                self._keep_checkpoints(weights)
            self._try_out(weights)
            self._register(weights)
        except BaseException as exc:
            self.record("failed", str(exc) or type(exc).__name__)
            raise
        self.record("registered")
        used = self.state["steps"].values()
        print(f"학습에 {sum(step['seconds'] for step in used) / 60:.1f}분 걸렸다. GPU 메모리 최고 {max(step['peak_mib'] for step in used)}MiB", flush=True)
        shutil.rmtree(self.work)
        return self.id

    def _train(self) -> None:
        hours = self.settings["timeout_hours"]
        deadline = time.monotonic() + hours * 3600
        log = self.folder / "job.log"
        with open(log, "wb") as output:
            for step in self.steps():
                name = Path(step.script).stem
                print(f"{time.strftime('%H:%M:%S')} {name}", flush=True)
                process = subprocess.Popen(
                    [sys.executable, "-s", step.script, *step.arguments],
                    cwd=self.project.sovits_root, env=self.environment(),
                    stdin=subprocess.DEVNULL, stdout=output, stderr=output, start_new_session=True,
                )
                try:
                    code = self._wait(process, name, deadline)
                except subprocess.TimeoutExpired:
                    raise Rejected(f"{name}: {hours:g}시간 안에 끝나지 않아 멈췄다") from None
                finally:
                    engine.kill_tree(process)
                if code:
                    tail = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-3:]
                    raise Rejected(f"{name}: 종료 코드 {code}. {' / '.join(tail)} (전체 기록: {log})")
                try:
                    step.check()
                except Rejected as exc:
                    raise Rejected(f"{name}: {exc} (전체 기록: {log})") from None

    def _wait(self, process: subprocess.Popen, name: str, deadline: float) -> int:
        """끝나기를 기다리며 걸린 시간과 GPU 메모리의 최고값을 적어 둔다. 종료 코드를 돌려준다."""
        started, step = time.monotonic(), {"seconds": 0.0, "peak_mib": 0}
        self.state["steps"][name] = step
        try:
            while True:
                with contextlib.suppress(InputError):  # 한 번 재지 못했다고 학습을 멈추지 않는다
                    step["peak_mib"] = max(step["peak_mib"], engine.used_mib(self.project))
                try:
                    return process.wait(max(0.0, min(SAMPLE_SEC, deadline - time.monotonic())))
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= deadline:
                        raise
        finally:
            step["seconds"] = round(time.monotonic() - started, 2)

    def _keep_checkpoints(self, weights: tuple[Path, Path]) -> None:
        """중간 가중치를 work/ 밖으로 옮겨 둔다. 되감기용이라 실패해도 학습 결과의 등록은 막지 않는다."""
        folder = checkpoints.folder_of(self.project, self.id)
        summary: dict = {"folder": folder.relative_to(self.project.root).as_posix(), "pairs": 0}
        # 등록하는 가중치의 실제 에포크. 간격이 맞지 않으면 설정한 에포크보다 이르다
        self.state["registered_epochs"] = {kind: checkpoints.epoch_of(path)[0] for kind, path in zip(("gpt", "sovits"), weights)}
        try:
            index = checkpoints.save(self.project, self.id, self.work / "weights", dataset_version=self.snapshot.name,
                                     every=self.every, epochs=self.epochs)
            summary["pairs"] = len(index["pairs"])
            print(f"중간 체크포인트 {summary['pairs']}쌍을 남겼다: {summary['folder']}", flush=True)
        except OSError as exc:
            summary["error"] = str(exc)
            print(f"경고: 중간 체크포인트를 남기지 못했다({exc}). 학습한 모델은 그대로 등록한다.", flush=True)
        self.state["checkpoints"] = summary

    def _try_out(self, weights: tuple[Path, Path]) -> None:
        try:
            engine.wait_until_idle(self.project, self.project.config["gpu"]["release_timeout_sec"])
        except NotNow as exc:
            raise Rejected(f"학습이 끝났는데 메모리가 풀리지 않았다. {exc}") from None
        trial = Engine(self.project, self.project.config["engine"]["ports"][0], model_profile=self.profile_id)
        try:
            trial.ensure(weights)
            trial.speak(TRIAL, self.project.config["gateway"]["sync_budget_sec"])
        except EngineError as exc:
            raise Rejected(f"새 가중치로 한 시험 합성이 실패했다: {exc}") from exc
        finally:
            trial.stop()

    def _register(self, weights: tuple[Path, Path]) -> None:
        root = self.project.sovits_root
        hashes = {kind: sha256(root / path) for kind, path in self.pretrained.items()}
        if self.vocoder is not None:
            hashes["vocoder"] = sha256(root / self.vocoder)
        start = {"gpt": hashes["gpt"], "sovits": hashes["sovits"]}
        parent = next((m["model_id"] for m in registry.manifests(self.project) if m["weights_sha256"] == start), None)
        config = {
            "version": self.version,
            "is_half": self.half,
            "retrain": self.settings,
            "snapshot_sha256": sha256(self.snapshot / SUMS),
            "pretrained_sha256": hashes,
            "gpt_sovits_commit": commit_of(root),
            "model_profile": self.profile_id,
            "mode": self.mode,
            "architecture": self.profile["architecture"],
            **({"registered_epochs": self.state["registered_epochs"]} if self.every else {}),
        }
        if self.profile["finetune_maturity"] == "experimental":
            config["finetune_maturity"] = "experimental"
        registry.register(self.project, self.id, *weights, parent=parent, dataset_version=self.snapshot.name, config=config)


# --- 언제, 무엇으로 -------------------------------------------------------------------------


def _checksums(snapshot: Path) -> set[str]:
    try:
        bundle = json.loads((snapshot / BUNDLE).read_text(encoding="utf-8"))
    except OSError:
        return set()
    return {item["sha256"] for item in bundle["artifacts"]}


def require_due(project: Project, first: Path, newest: Path) -> None:
    runs = [json.loads(path.read_text(encoding="utf-8")) for path in (project.data / "runs").glob("*/job.json")]
    tried = [run for run in runs if run["dataset_version"] == newest.name]
    if tried:
        raise NotNow(f"이미 학습해 본 스냅샷이다: {newest.name}({tried[-1]['status']}). 다시 하려면 --bundle 로 직접 지정한다.")
    if runs:
        last = max(runs, key=lambda run: run["started_at"])
        event, at, trained = "지난 학습", last["started_at"], _checksums(newest.with_name(last["dataset_version"]))
    else:
        event, at, trained = "첫 스냅샷", json.loads((first / BUNDLE).read_text(encoding="utf-8"))["created_at"], set()
    days = (time.time() - calendar.timegm(time.strptime(at, "%Y-%m-%dT%H:%M:%SZ"))) / 86400
    new = len(_checksums(newest) - trained)
    settings = project.config["retrain"]
    if days < settings["interval_days"] and new < settings["min_new_items"]:
        raise NotNow(
            f"아직 때가 아니다. {event} 뒤 {days:.1f}일, 새 녹음 {new}개"
            f"(기준: {settings['interval_days']}일 또는 {settings['min_new_items']}개)"
        )


def choose(project: Project, args: argparse.Namespace) -> Path:
    if args.bundle:
        return args.bundle.resolve().parent
    found = snapshots(project)
    if not found:
        raise InputError("학습할 스냅샷이 없다. 먼저 scripts/intake.py 로 녹음을 올린다.")
    if args.if_due:
        require_due(project, found[0], found[-1])
    return found[-1]


def retrain(project: Project, args: argparse.Namespace) -> None:
    configured = (project.config.get("engine") or {}).get("model_profile") if isinstance(project.config.get("engine"), dict) else None
    try:
        profile_id = pretrained_models.resolve_profile_id(args.model_profile if args.model_profile else configured)
    except pretrained_models.ProfileError as exc:
        raise InputError(str(exc)) from exc
    if not pretrained_models.profile(profile_id)["supports_finetune"]:
        raise InputError(pretrained_models.finetune_unsupported_message(profile_id))
    snapshot = choose(project, args)
    bundle = verify_snapshot(snapshot)
    if found := leaks(bundle):
        raise Rejected("학습과 검증에 함께 들어간 것이 있다: " + ", ".join(found))
    job = Job(project, snapshot, bundle, args.checkpoint_every, model_profile=profile_id)
    problems = list(dict.fromkeys(job.missing() + ([] if args.no_gate else gate_check.missing(project))))
    if args.dry_run:
        job.show()
        if not args.no_gate:
            print(f"그다음  지금의 prod 와 비교하는 자동 평가. {gate_check.conditions(project)}")
        for problem in problems:
            print(f"아직 없는 것: {problem}")
        return
    if problems:
        raise InputError("\n".join(problems))
    with engine.gpu(project, pause=args.pause_gateway):
        model_id = job.run()
        print(f"staging 으로 등록했다: {model_id}. 서비스 중인 모델은 그대로다.", flush=True)
        if args.no_gate:
            return
        gate = gate_check.Gate(project, model_id)
        gate.synthesize()
    gate.judge()


def _interval(text: str) -> int:
    if not text.isdecimal():
        raise argparse.ArgumentTypeError(f"0 이상의 정수여야 한다: {text}")
    return int(text)


def main(argv: list[str] | None = None) -> int:
    parser = registry.make_parser(__doc__)
    which = parser.add_mutually_exclusive_group()
    which.add_argument("--bundle", type=Path, help="학습할 스냅샷의 pipeline_bundle.json (기본: 가장 새 스냅샷)")
    which.add_argument("--if-due", action="store_true", help="재학습할 때가 됐을 때만 한다. 아니면 종료 코드 3")
    parser.add_argument("--pause-gateway", action="store_true", help="게이트웨이가 GPU 를 쓰고 있으면 잠시 내리고 학습한다")
    parser.add_argument("--no-gate", action="store_true", help="등록까지만 하고 자동 평가는 나중에 한다")
    parser.add_argument("--checkpoint-every", type=_interval, metavar="N",
                        help="N 에포크마다 중간 가중치도 남긴다. 0 이면 남기지 않는다 (기본: canary.json 의 retrain.checkpoint_every)")
    parser.add_argument("--model-profile", metavar="PROFILE",
                        help=f"사전 학습 모델 프로필 ({', '.join(pretrained_models.profile_ids())}). 기본: canary.json 의 engine.model_profile")
    return registry.run(retrain, parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
