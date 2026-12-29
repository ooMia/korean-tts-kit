#!/usr/bin/env python3
"""GPT-SoVITS 학습·점검 어댑터. 이 엔진의 학습 순서, 폴더 구조, 가중치 파일을 아는 곳이다.

engines/training_base.py 의 계약을 구현하고 engines/registry.py 의 build_training_backend() 가 골랐을 때만 불린다.
모델 등록, GPU 잠금, 시험 합성은 scripts/ 의 공용 모듈을 그대로 쓴다. 사전 학습 모델의 버전과 파일 이름은
scripts/pretrained_models.py 한 곳에 있다.

- 언제나 사전 학습 모델에서 시작해 스냅샷의 학습 쪽 녹음 전부로 학습한다.
- 소수 데이터셋 파인튜닝은 v2ProPlus 전용이다. v5 계열은 업스트림 고정 커밋에 파인튜닝 코드가 없다.
- 화면에 나가는 글에는 단계의 우리말 이름만 쓰고, 스크립트와 파일 이름은 debug() 로만 내보낸다.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import NamedTuple

_SCRIPTS = str(Path(__file__).resolve().parents[2] / "scripts")
if _SCRIPTS not in sys.path:  # scripts/ 밖에서 골랐을 때도 공용 모듈을 찾는다
    sys.path.append(_SCRIPTS)

import registry  # noqa: E402  다른 모듈의 스크립트를 찾는 길도 여기서 놓인다
import checkpoints  # noqa: E402
import engine  # noqa: E402
import pretrained_models  # noqa: E402
from engine import Engine, EngineError  # noqa: E402
from engines.gpt_sovits import style_loss  # noqa: E402
from engines.gpt_sovits.privacy import hide  # noqa: E402
from engines.run_contract import failure  # noqa: E402
from engines.training_options import OptionPreset, OptionSpec  # noqa: E402
from engines.training_base import (  # noqa: E402
    PREPARE_COMMAND, Check, Problem, TrainingBackend, TrainingPlan, TrainingRequest, disk_check,
)
from intake import SUMS  # noqa: E402
from prepare_prompts import wav_info  # noqa: E402
from registry import InputError, NotNow, Project, Rejected, sha256  # noqa: E402

TRIAL = "안녕하세요. 새로 배운 목소리로 읽는 첫 문장입니다."
SAMPLE_SEC = 5  # 학습하는 동안 GPU 메모리를 재는 간격
DISK_NEED_GB = 10  # 재 본 값이 아니라 넉넉히 잡은 값. 특징, 학습 중 저장본, 등록할 가중치가 들어간다
TRACKS = {"sovits": "음색 학습", "gpt": "말투 학습"}
EVERY_KEYS = {"sovits": "checkpoint_every", "gpt": "gpt_checkpoint_every"}
OPTIONS = {"sovits": "--checkpoint-every", "gpt": "--style-checkpoint-every"}
OUT_OF_MEMORY = re.compile(rb"out of memory|OutOfMemoryError", re.I)
IMAGE_ROOT = Path("/workspace/GPT-SoVITS")  # 이 리포의 이미지에서 엔진이 있는 자리


def trainable_profile(project: Project, model_profile: str | None, debug: Callable[[str], None]) -> str:
    """학습할 모델 프로필. 모르는 값이거나 학습할 수 없는 프로필이면 InputError."""
    settings = project.config.get("engine")
    configured = settings.get("model_profile") if isinstance(settings, dict) else None
    try:
        profile_id = pretrained_models.resolve_profile_id(model_profile if model_profile else configured)
    except pretrained_models.ProfileError as exc:
        raise InputError(str(exc)) from exc
    if not pretrained_models.profile(profile_id)["supports_finetune"]:
        debug(pretrained_models.finetune_unsupported_message(profile_id))
        able = ", ".join(pretrained_models.public_name(name) for name in pretrained_models.profile_ids()
                         if pretrained_models.profile(name)["supports_finetune"])
        raise InputError(f"{pretrained_models.public_name(profile_id)} 는 Zero-Shot 전용이라 소수 데이터셋 파인튜닝을 지원하지 않는다. 파인튜닝은 {able} 에서만 된다.")
    return profile_id


# --- 바꿀 수 있는 학습 옵션 --------------------------------------------------------------------
# 범위는 이미지가 쓰는 고정 커밋의 공식 학습 화면에서 가져왔다. 커밋을 올리면 줄 번호와 값을 다시 확인한다.
# 이 프로필(v2ProPlus)의 학습기가 읽지 않는 lora_rank·grad_ckpt 는 넣지 않았다. 공식 화면도 v3·v4 에서만 쓴다.

UPSTREAM = "RVC-Boss/GPT-SoVITS@e91506f1fba265e1841617c3042a1573206a7351:"
KIT = "korean-tts-kit:"


def option_specs(settings: dict) -> tuple[OptionSpec, ...]:
    """settings 는 canary.json 의 retrain 구역이다. 기본값은 여기서 온다."""
    settings = {"checkpoint_every": 0, **settings}
    settings.setdefault("gpt_checkpoint_every", settings["checkpoint_every"])
    default = KIT + "scripts/canary.json"
    return (
        OptionSpec(
            "sovits_epochs", "음색 학습 횟수", "integer", settings["sovits_epochs"], min=1, max=25, step=1,
            source_ref={"default": default, "min": UPSTREAM + "webui.py#L1720", "max": UPSTREAM + "webui.py#L126", "step": UPSTREAM + "webui.py#L1722"},
            help="녹음 전체를 몇 번 되풀이해 음색을 배울지 정합니다.",
        ),
        OptionSpec(
            "gpt_epochs", "말투 학습 횟수", "integer", settings["gpt_epochs"], min=2, max=50, step=1,
            source_ref={"default": default, "min": UPSTREAM + "webui.py#L1800", "max": UPSTREAM + "webui.py#L1801", "step": UPSTREAM + "webui.py#L1802"},
            help="녹음 전체를 몇 번 되풀이해 억양과 말투를 배울지 정합니다. 많으면 학습한 문장을 외울 수 있습니다.",
        ),
        OptionSpec(
            "batch_size", "배치 크기", "integer", settings["batch_size"], min=1, max=40, step=1, advanced=True,
            source_ref={"default": default, "min": UPSTREAM + "webui.py#L1792", "max": UPSTREAM + "webui.py#L1793", "step": UPSTREAM + "webui.py#L1794"},
            help="한 번에 묶어 학습하는 녹음 수입니다. 늘리면 GPU 메모리를 더 씁니다.",
            note="상한 40은 말투 학습의 공식 범위입니다. 음색 학습의 공식 상한은 GPU 메모리에 따라 달라져 이 PC에서 되는 값은 확인 안 함.",
        ),
        OptionSpec(
            "text_low_lr_rate", "글자 부분 학습 속도 비율", "number", settings["text_low_lr_rate"], min=0.2, max=0.6, step=0.05, advanced=True,
            source_ref={"default": default, "min": UPSTREAM + "webui.py#L1729", "max": UPSTREAM + "webui.py#L1730", "step": UPSTREAM + "webui.py#L1731"},
            help="음색 학습에서 글자를 다루는 부분을 나머지보다 얼마나 천천히 바꿀지 정합니다.",
        ),
        OptionSpec(
            "checkpoint_every", "음색 중간 저장 간격", "integer", settings["checkpoint_every"], min=0, max=25, step=1, advanced=True,
            source_ref={"default": default, "min": KIT + "docs/canary-mlops.md", "max": UPSTREAM + "webui.py#L127", "step": UPSTREAM + "webui.py#L1745"},
            help="음색 학습을 몇 번 할 때마다 중간 결과를 남길지 정합니다. 0이면 남기지 않습니다. 마지막 횟수가 간격의 배수가 아니면 그보다 앞선 결과가 등록됩니다.",
        ),
        OptionSpec(
            "gpt_checkpoint_every", "말투 중간 저장 간격", "integer", settings["gpt_checkpoint_every"], min=0, max=50, step=1, advanced=True,
            source_ref={"default": default, "min": KIT + "docs/canary-mlops.md", "max": UPSTREAM + "webui.py#L1810", "step": UPSTREAM + "webui.py#L1811"},
            help="말투 학습을 몇 번 할 때마다 중간 결과를 남길지 정합니다. 1이면 모두 남아 에포크를 비교할 수 있고, 0이면 남기지 않습니다. "
                 "마지막 횟수가 간격의 배수가 아니면 그보다 앞선 결과가 등록됩니다.",
        ),
    )


class TrainingFailed(Rejected):
    """원인이 정해진 학습 실패. code 는 engines/run_contract.py 의 FAILURES 가운데 하나다."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.failure_code = code


class Step(NamedTuple):
    label: str  # 사용자에게 보이는 이름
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
                 model_profile: str | None = None, debug: Callable[[str], None] = lambda _text: None,
                 style_checkpoint_every: int | None = None, options: dict | None = None, parent_run_id: str | None = None) -> None:
        self.project = project
        self.parent_run_id = parent_run_id
        self.stage = "학습 준비"  # 실패했을 때 어디였는지 남긴다
        self.debug = debug  # 내부 이름은 여기로만 내보낸다
        self.snapshot = snapshot
        self.settings = {"checkpoint_every": 0, **project.config["retrain"]}
        self.settings.setdefault("gpt_checkpoint_every", self.settings["checkpoint_every"])
        self.settings.update(options or {})
        if checkpoint_every is not None:  # 두 학습에 함께 적용한다. 말투 쪽은 아래에서 다시 정할 수 있다
            self.settings.update(checkpoint_every=checkpoint_every, gpt_checkpoint_every=checkpoint_every)
        if style_checkpoint_every is not None:
            self.settings["gpt_checkpoint_every"] = style_checkpoint_every
        self.every = {"sovits": self.settings["checkpoint_every"], "gpt": self.settings["gpt_checkpoint_every"]}
        self.keeps = any(self.every.values())
        self.epochs = {"sovits": self.settings["sovits_epochs"], "gpt": self.settings["gpt_epochs"]}
        self.half = project.config["engine"]["is_half"]
        self.profile_id = trainable_profile(project, model_profile, debug)
        self.profile = pretrained_models.profile(self.profile_id)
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
            Step("대본 읽기", f"{prepare}/1-get-text.py", (), lambda: self._collect("2-name2text.txt")),
            Step("음성 특징 뽑기", f"{prepare}/2-get-hubert-wav32k.py", (), lambda: self._require_files({"4-cnhubert": ".pt", "5-wav32k": ""})),
        ]
        if self.profile["needs_sv"]:
            steps.append(Step("목소리 특징 뽑기", f"{prepare}/2-get-sv.py", (), lambda: self._require_files({"7-sv_cn": ".pt"})))
        steps += [
            Step("발음 단위 뽑기", f"{prepare}/3-get-semantic.py", (), lambda: self._collect("6-name2semantic.tsv", "item_name\tsemantic_audio\n")),
            Step("음색 학습", self.profile["s2_trainer"], ("--config", str(self.folder / "s2.json")), lambda: self._trained("*.pth")),
            Step("말투 학습", "GPT_SoVITS/s1_train.py", ("--config_file", str(self.folder / "s1.yaml")), lambda: self._trained("*.ckpt")),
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
        """GPT-SoVITS 폴더에 있어야 하는 코드와 사전 학습 모델. 설치 점검(installation)도 이 목록을 읽는다."""
        feature_paths = [value for key, value in self.features.items() if key != "s2config_path"]
        needed = [*(step.script for step in self.steps()), *self.pretrained.values(), *feature_paths]
        return list(dict.fromkeys([*needed, self.profile["s2_config"], "GPT_SoVITS/configs/s1longer-v2.yaml", "api_v2.py"]))

    def problems(self) -> list[Problem]:
        """학습하기 전에 갖춰야 하는데 없는 것."""
        root, found = self.project.sovits_root, []
        for track, epochs in self.epochs.items():
            every = self.every[track]
            if not isinstance(every, int) or isinstance(every, bool) or every < 0:
                found.append(Problem(f"checkpoint_every({TRACKS[track]})는 0 이상의 정수여야 한다: {every!r}", f"{EVERY_KEYS[track]} {every!r}"))
            elif every > epochs:
                found.append(Problem(
                    f"checkpoint_every {every} 가 {TRACKS[track]} 횟수 {epochs} 보다 길어 가중치가 하나도 저장되지 않는다. "
                    f"{OPTIONS[track]} 를 {epochs} 이하로 준다", f"{track}_epochs {epochs}"))
        if not self.items:
            found.append(Problem(f"학습할 녹음이 없다. {self.snapshot.name} 의 녹음 {self.held_out}개가 모두 검증 쪽이다"))
        if absent := [path for path in self.needed() if not (root / path).exists()]:
            target = self.paths["pretrained_dir"]
            found.append(Problem(
                f"학습에 필요한 코드나 사전 학습 모델 {len(absent)}개가 없다. 이 단계에 필요한 준비 명령: {PREPARE_COMMAND}",
                f"{root} 에 없는 파일: {', '.join(absent)} (사전 학습 모델 경로: {target} / 확인: {pretrained_models.check_command(target)})",
            ))
        try:
            engine.reference(self.project)
        except InputError as exc:
            found.append(Problem(str(exc)))
        return found

    def unsaved_ends(self) -> list[Problem]:
        """학습기는 에포크가 간격의 배수일 때만 저장한다. 그래서 마지막 에포크가 남지 않는 쪽을 미리 알린다."""
        return [
            Problem(f"{TRACKS[track]} 횟수 {epochs} 는 checkpoint_every {self.every[track]} 의 배수가 아니다. "
                    f"마지막으로 저장되는 것은 {epochs - epochs % self.every[track]} 에포크이고, 그것을 등록한다.", f"{track}_epochs {epochs}")
            for track, epochs in self.epochs.items() if 0 < self.every[track] < epochs and epochs % self.every[track]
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
            save_every_epoch=self.every["sovits"] or self.settings["sovits_epochs"],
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
                "save_every_n_epoch": self.every["gpt"] or self.settings["gpt_epochs"],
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
        return self.environment_for(self.folder / "train.list", self.work)

    def environment_for(self, rows: Path, out: Path) -> dict[str, str]:
        """준비 스크립트와 학습기가 읽는 환경 변수. rows 의 녹음을 읽어 out 에 쓴다."""
        root = self.project.sovits_root
        paths = [root, *(root / p for p in ("GPT_SoVITS/BigVGAN", "tools", "tools/asr", "GPT_SoVITS", "tools/uvr5"))]
        return {
            **os.environ,
            **self.features,
            "PYTHONPATH": os.pathsep.join(map(str, paths)),
            "version": self.version,
            "is_half": str(self.half),
            "hz": "25hz",
            "inp_text": str(rows),
            "inp_wav_dir": "",
            "exp_name": self.id,
            "opt_dir": str(out),
            "i_part": "0",
            "all_parts": "1",
            "_CUDA_VISIBLE_DEVICES": "0",
        }

    # --- 실행 ---

    def plan(self) -> tuple[str, ...]:
        minutes = sum(wav_info(self.snapshot / item["path"])[0] for item in self.items) / 60
        self.debug(f"프로필 {self.profile['label']} [{self.profile_id}] · 아키텍처 {self.profile['architecture']} · 모드 {self.mode}")
        self.debug(f"설정 {self.version}, {json.dumps(self.settings)}")
        self.debug(f"시작점 {self.pretrained['gpt']}, {self.pretrained['sovits']}")
        for number, step in enumerate(self.steps(), 1):
            self.debug(f"{number}. python -s {step.script}")
        notices = self.unsaved_ends()
        for notice in notices:
            self.debug(notice.internal)
        chosen = f"사전 학습 모델 {pretrained_models.public_name(self.profile_id)}"
        counts = ", ".join(f"{TRACKS[track]} {epochs}회" for track, epochs in self.epochs.items())
        return (
            f"데이터  {self.snapshot.name}: 학습 {len(self.items)}개({minutes:.1f}분), 검증 {self.held_out}개는 쓰지 않는다",
            f"시작점  {chosen} · 소수 데이터셋 파인튜닝",
            f"설정    {counts}, 배치 {self.settings['batch_size']}, 중간 저장 {self._kept()}",
            *(f"주의    {notice.message}" for notice in notices),
            *(f"{number}. {step.label}" for number, step in enumerate(self.steps(), 1)),
            f"{len(self.steps()) + 1}. GPU 메모리가 비는지 보고, 새 가중치로 한 문장을 합성한 뒤 staging 으로 등록",
        )

    def _kept(self) -> str:
        kept = [f"{TRACKS[track]} {every} 에포크마다" for track, every in self.every.items() if every]
        return ", ".join(kept) or "안 함"

    def record(self, status: str, error: str | None = None) -> None:
        self.state.update(status=status, error=error)
        registry.write_json(self.folder / "job.json", self.state)

    def run(self) -> str:
        """학습하고 시험 합성까지 되면 등록한다. 등록한 모델 이름을 돌려준다."""
        self.state = {
            "model_id": self.id, "dataset_version": self.snapshot.name, "started_at": registry.now(), "steps": {},
            "checkpoint_every": self.every["sovits"], "style_checkpoint_every": self.every["gpt"], "checkpoints": None,
            "model_profile": self.profile_id, "mode": self.mode, "version": self.version,
            "finetune_maturity": self.profile["finetune_maturity"],
            "parent_run_id": self.parent_run_id, "failure_reason": None,
            "options_snapshot": {spec.name: self.settings[spec.name] for spec in option_specs(self.settings)},
        }
        self.record("running")
        for notice in self.unsaved_ends():
            print(f"주의: {notice.message}", flush=True)
        try:
            self.write_inputs()
            self._train()
            weights = self._trained("*.ckpt"), self._trained("*.pth")
            if self.keeps:
                self._keep_checkpoints(weights)
            self.stage = "시험 합성"
            self._try_out(weights)
            self.stage = "모델 등록"
            self._register(weights)
        except BaseException as exc:
            stopped = isinstance(exc, (KeyboardInterrupt, SystemExit))
            message = hide(self.project, str(exc)) or type(exc).__name__
            code = "stopped" if stopped else getattr(exc, "failure_code", "internal")
            self.state["failure_reason"] = failure(code, "학습이 끝나기 전에 멈췄습니다." if stopped else message, self.stage)
            self.record("failed", message)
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
        shown = log.relative_to(self.project.root).as_posix()
        with open(log, "wb") as output:
            steps = self.steps()
            for number, step in enumerate(steps, 1):
                name, before, self.stage = Path(step.script).stem, log.stat().st_size, step.label
                self.state["now"] = {"label": step.label, "number": number, "total": len(steps)}
                self.record("running")  # 화면이 지금 몇 번째 단계인지 읽는다
                print(f"{time.strftime('%H:%M:%S')} {step.label}", flush=True)
                self.debug(f"{name}: {step.script}")
                process = subprocess.Popen(
                    [sys.executable, "-s", step.script, *step.arguments],
                    cwd=self.project.sovits_root, env=self.environment(),
                    stdin=subprocess.DEVNULL, stdout=output, stderr=output, start_new_session=True,
                )
                try:
                    code = self._wait(process, name, deadline)
                except subprocess.TimeoutExpired:
                    raise TrainingFailed("timeout", f"{step.label}: {hours:g}시간 안에 끝나지 않아 멈췄다") from None
                finally:
                    engine.kill_tree(process)
                if code:
                    tail = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-3:]
                    raise TrainingFailed(self._cause(log, before, "step_failed"), f"{step.label}: 종료 코드 {code}. {hide(self.project, ' / '.join(tail))} (전체 기록: {shown})")
                try:
                    step.check()
                except Rejected as exc:
                    raise TrainingFailed(self._cause(log, before, "output_missing"), f"{step.label}: {exc} (전체 기록: {shown})") from None

    @staticmethod
    def _cause(log: Path, start: int, otherwise: str) -> str:
        """이 단계가 찍은 글에 메모리 부족이 있으면 그것이 원인이다."""
        with open(log, "rb") as file:
            file.seek(max(start, log.stat().st_size - 65536))
            return "out_of_memory" if OUT_OF_MEMORY.search(file.read()) else otherwise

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
                                     every=self.every["sovits"], style_every=self.every["gpt"], epochs=self.epochs)
            summary["pairs"] = len(index["pairs"])
            print(f"중간 체크포인트 {summary['pairs']}쌍을 남겼다: {summary['folder']}", flush=True)
        except OSError as exc:
            summary["error"] = hide(self.project, str(exc))
            print(f"경고: 중간 체크포인트를 남기지 못했다({summary['error']}). 학습한 모델은 그대로 등록한다.", flush=True)
        self.state["checkpoints"] = summary

    def _try_out(self, weights: tuple[Path, Path]) -> None:
        try:
            engine.wait_until_idle(self.project, self.project.config["gpu"]["release_timeout_sec"])
        except NotNow as exc:
            raise TrainingFailed("memory_not_released", f"학습이 끝났는데 메모리가 풀리지 않았다. {exc}") from None
        trial = Engine(self.project, self.project.config["engine"]["ports"][0], model_profile=self.profile_id)
        try:
            trial.ensure(weights)
            trial.speak(TRIAL, self.project.config["gateway"]["sync_budget_sec"])
        except EngineError as exc:
            raise TrainingFailed("trial_failed", f"새 가중치로 한 시험 합성이 실패했다: {hide(self.project, str(exc))}") from exc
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
            **({"registered_epochs": self.state["registered_epochs"]} if self.keeps else {}),
        }
        if self.profile["finetune_maturity"] == "experimental":
            config["finetune_maturity"] = "experimental"
        registry.register(self.project, self.id, *weights, parent=parent, dataset_version=self.snapshot.name, config=config)


# --- 설치 점검 ------------------------------------------------------------------------------


def weight_state(path: Path) -> str:
    """ok, missing, incomplete, unknown. 읽기만 한다. torch.save 파일은 zip 이라 잘리면 끝의 목차가 없다."""
    if path.is_dir():
        found = [path / name for name in ("pytorch_model.bin", "model.safetensors") if (path / name).is_file()]
        return weight_state(found[0]) if found and (path / "config.json").is_file() else "missing"
    if not path.is_file():
        return "missing"
    if zipfile.is_zipfile(path):
        return "ok"
    with open(path, "rb") as file:
        head = file.read(64)
    broken = not head or head.startswith((b"PK", b"version https://git-lfs", b"<"))
    return "incomplete" if broken else "unknown"  # 옛 torch 형식과 safetensors 는 읽어 보기 전에는 모른다


def _in_image(project: Project) -> bool:
    return project.sovits_root == IMAGE_ROOT


def _prepare(project: Project) -> str:
    """이미지에 들어 있어야 할 것이 없을 때의 한 가지 조치."""
    again = "" if _in_image(project) else ". 끝나면 컨테이너 안에서 다시 점검한다: docker compose exec tts python scripts/ready_check.py"
    return f"이 단계에 필요한 준비 명령: {PREPARE_COMMAND}{again}"


def installation(project: Project) -> list[Check]:
    """학습 코드와 사전 학습 모델. 목록은 학습이 요구하는 것 그대로다."""
    job = Job(project, project.data, {"artifacts": []})
    root = project.sovits_root
    weights = {value for key, value in (*job.pretrained.items(), *job.features.items()) if key != "s2config_path"}
    code = [name for name in job.needed() if name not in weights and not (root / name).is_file()]
    checks = [
        Check("engine", "학습 코드", "fail", f"학습에 필요한 코드 {len(code)}개가 없다", "engine_missing", _prepare(project),
              f"{root} 에 없는 파일: {', '.join(code)} ({project.config_path.name} 의 gpt_sovits_root)")
        if code else Check("engine", "학습 코드", "pass", "모두 있다", internal=str(root))
    ]
    states = {name: weight_state(root / name) for name in job.needed() if name in weights}
    for state, word in (("missing", "없다"), ("incomplete", "받다가 끊겼거나 깨졌다")):
        if bad := [name for name, found in states.items() if found == state]:
            return [*checks, Check("models", "사전 학습 모델", "fail", f"모델 {len(states)}개 가운데 {len(bad)}개가 {word}", f"model_{state}",
                                   _prepare(project), ", ".join(str(root / name) for name in bad))]
    unsure = [name for name, found in states.items() if found == "unknown"]
    if unsure:
        return [*checks, Check("models", "사전 학습 모델", "note", f"{len(states)}개 모두 있다. {len(unsure)}개는 온전한지 재지 못했다",
                               internal=", ".join(unsure))]
    return [*checks, Check("models", "사전 학습 모델", "pass", f"{len(states)}개 모두 있고 잘리지 않았다")]


def packages(project: Project) -> Check:
    if not hasattr(contextlib.ExitStack, "enter_context"):  # engine.gpu 가 쓴다
        return Check("packages", "파이썬 패키지", "fail", f"파이썬 {sys.version.split()[0]} 은 낮다(3.11 이상)", "package_missing",
                     _prepare(project) if _in_image(project) else "파이썬 3.11 이상으로 실행한다.")
    needed = {"faster_whisper": "faster-whisper"}
    speech = project.sovits_root / "GPT_SoVITS" / "TTS_infer_pack" / "TTS.py"
    if speech.is_file() and "resampy" in speech.read_text(encoding="utf-8", errors="replace"):
        needed["resampy"] = "resampy==0.4.3"  # 학습 끝의 시험 합성이 부른다(Dockerfile 과 같은 버전)
    if absent := [name for name in needed if importlib.util.find_spec(name) is None]:
        return Check("packages", "파이썬 패키지", "fail", f"없다: {', '.join(absent)}", "package_missing",
                     _prepare(project) if _in_image(project) else "python -m pip install " + " ".join(needed[name] for name in absent))
    return Check("packages", "파이썬 패키지", "pass", ", ".join(needed) + " 가 있다")


def base_model(project: Project) -> Check:
    if prod := registry.load_state(project)["prod"]:
        return Check("base", "비교할 기준 모델", "pass", prod)
    profile_id = trainable_profile(project, None, lambda _text: None)
    return Check("base", "비교할 기준 모델", "fail", "학습한 모델과 비교할 기준 모델이 아직 등록되지 않았다", "base_missing",
                 "서버를 한 번 켜면 등록된다: docker compose up -d" if _in_image(project) else
                 f"python scripts/promote.py register base --model-profile {pretrained_models.public_name(profile_id)} --prod")


# --- 계약 ----------------------------------------------------------------------------------


class GptSovitsTrainingBackend(TrainingBackend):
    backend_id = "gpt-sovits"
    private_env = (pretrained_models.ENV_ROOT,)

    def _job(self, request: TrainingRequest) -> Job:
        return Job(request.project, request.snapshot, request.bundle, request.checkpoint_every, request.model_profile, self.debug,
                   request.style_checkpoint_every, request.options, request.parent_run_id)

    def options_schema(self, project: Project) -> tuple[OptionSpec, ...]:
        return option_specs(project.config["retrain"])

    def option_presets(self, project: Project) -> tuple[OptionPreset, ...]:
        return (
            OptionPreset("default", "기본 설정", "이 PC의 설정 파일에 적힌 값입니다.", {}, KIT + "scripts/canary.json"),
            OptionPreset("keep-checkpoints", "음색 중간 저장 켜기", "음색 학습도 2회마다 남겨 두고 나중에 골라 들어 봅니다. 디스크를 더 씁니다.",
                         {"checkpoint_every": 2}, KIT + "docs/canary-mlops.md"),
        )

    def option_conflicts(self, values: dict) -> list[str]:
        """간격이 그 학습의 횟수보다 길면 학습기가 아무것도 저장하지 않는다."""
        labels = {spec.name: spec.label for spec in option_specs(values)}
        return [f"{labels[every]}: {labels[track + '_epochs']}({values[track + '_epochs']}) 이하여야 한다(지금 {values[every]})."
                for track, every in EVERY_KEYS.items() if values[every] > values[track + "_epochs"]]

    def check_env(self, project: Project) -> list[Check]:
        import gpu_probes  # 점검할 때만 필요하다

        return [*gpu_probes.environment(project), disk_check(project, DISK_NEED_GB), *installation(project), packages(project), base_model(project)]

    def problems(self, request: TrainingRequest) -> list[Problem]:
        return self._job(request).problems()

    def dry_run(self, request: TrainingRequest) -> TrainingPlan:
        job = self._job(request)
        return TrainingPlan(job.plan(), tuple(job.problems()))

    def train(self, request: TrainingRequest) -> str:
        return self._job(request).run()

    def style_losses(self, project: Project, model_profile: str | None, takes: dict[str, tuple[Path, str]], weights: dict[str, Path],
                     folder: Path) -> dict[str, dict]:
        job = Job(project, project.data, {"artifacts": []}, model_profile=model_profile, debug=self.debug)
        return style_loss.measure(project.sovits_root, job.environment_for(folder / "eval.list", folder), takes, weights, folder, self.debug)

    def check_profile(self, project: Project, model_profile: str | None) -> None:
        trainable_profile(project, model_profile, self.debug)

    def rehearsal_config(self, project: Project, folder: Path) -> dict:
        """필요한 이름의 빈 파일만 있는 엔진 폴더를 만들고, 그곳을 가리키는 설정을 돌려준다."""
        config = {**project.config, "gpt_sovits_root": str(folder / "engine"), "pretrained_models_root": ""}
        place = folder / "stand-in.json"
        registry.write_json(place, config)
        stand_in = Project(folder / "kit", place)
        kept = os.environ.pop(pretrained_models.ENV_ROOT, None)  # 진짜 모델 폴더를 가리키는 값을 잠시 뺀다
        try:
            needed = Job(stand_in, stand_in.data, {"artifacts": []}).needed()
        finally:
            if kept is not None:
                os.environ[pretrained_models.ENV_ROOT] = kept
        for name in needed:
            path = (stand_in.sovits_root / name).resolve()
            if not path.is_relative_to(folder.resolve()):  # 사용자의 진짜 폴더에는 절대 쓰지 않는다
                self.debug(f"임시 폴더 밖을 가리킨다: {name}")
                raise InputError("드라이런에 쓸 파일이 임시 폴더 밖을 가리킨다")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        return config


def create() -> TrainingBackend:
    return GptSovitsTrainingBackend()
