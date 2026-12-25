#!/usr/bin/env python3
"""학습과 합성에 쓸 GPT-SoVITS 모델 버전. scripts/ 의 다른 스크립트가 함께 쓰는 부분이고 혼자 실행하지는 않는다.

- 고를 수 있는 것은 CHOICES 다. 기본은 canary.json 의 engine.version(v2ProPlus)이다.
- 버전마다 사전학습 가중치, 학습기, 준비 단계가 다르다. 그 차이는 이 파일에만 적는다.
- v5turbo 는 GPT-SoVITS 코드와 가중치가 모두 V5 를 담고 있어야 쓸 수 있다. 여기서 내려받지는 않고, 없으면 무엇이
  없는지 알린다. V5 를 모르는 코드는 처음 보는 가중치의 버전을 파일 크기로 짐작해 잘못 읽으므로, 올리기 전에 멈춘다.
- 합성할 때의 버전은 GPT-SoVITS 가 가중치 파일을 보고 스스로 정한다. 그래서 두 버전의 모델을 함께 등록해 두고 바꿔 쓸 수 있다.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import NamedTuple

import registry
from registry import InputError, Project, Rejected

PRETRAINED = "GPT_SoVITS/pretrained_models"
V5_CODE = "GPT_SoVITS/module/models_v5.py"  # V5 가 들어온 커밋(3b95794, 2026-10-06)에서 생긴 파일


class Version(NamedTuple):
    name: str
    label: str
    base_id: str  # 사전학습 모델을 등록할 때의 이름
    sovits: str
    sovits_d: str | None  # LoRA 학습은 판별기를 쓰지 않는다
    s2_config: str
    trainer: str
    lora: bool
    speaker_vectors: bool  # 2-get-sv.py 를 돌리는지
    requires: tuple[str, ...]  # 가중치와 학습기 말고도 있어야 하는 파일
    note: str

    @property
    def gpt(self) -> str:
        return f"{PRETRAINED}/s1v3.ckpt"

    @property
    def pretrained(self) -> dict[str, str]:
        """학습을 시작하는 가중치."""
        return {"gpt": self.gpt, "sovits": self.sovits, **({"sovits_d": self.sovits_d} if self.sovits_d else {})}


def _pro(name: str, base_id: str, note: str) -> Version:
    return Version(
        name, name, base_id, f"{PRETRAINED}/v2Pro/s2G{name}.pth", f"{PRETRAINED}/v2Pro/s2D{name}.pth",
        f"GPT_SoVITS/configs/s2{name}.json", "GPT_SoVITS/s2_train.py", False, True, (), note,
    )


VERSIONS = {
    version.name: version
    for version in (
        _pro("v2ProPlus", "base", "지금까지 쓰던 모델. 32kHz로 합성한다."),
        _pro("v2Pro", "base-v2pro", "v2ProPlus 보다 작은 모델. 32kHz로 합성한다."),
        Version(
            "v5turbo", "V5 (v5turbo)", "base-v5turbo", f"{PRETRAINED}/gsv-v5-pretrained/s2Gv5turbo.pth", None,
            "GPT_SoVITS/configs/s2.json", "GPT_SoVITS/s2_train_v3_lora.py", True, False,
            (V5_CODE, f"{PRETRAINED}/gsv-v5-pretrained/vocoder.pth"),
            "학습하지 않고도 참조 음성을 더 닮는다고 제작자가 소개한 모델. 48kHz로 합성하고 LoRA로 학습한다.",
        ),
    )
}
CHOICES = ("v2ProPlus", "v5turbo")


def get(name: str) -> Version:
    if name not in VERSIONS:
        raise InputError(f"모르는 모델 버전이다: {name!r}. 쓸 수 있는 버전: {', '.join(VERSIONS)}")
    return VERSIONS[name]


def default(project: Project) -> str:
    return project.config["engine"]["version"]


def missing(project: Project, version: Version) -> list[str]:
    """이 버전으로 합성하는 데 없는 파일. 비어 있으면 설치된 것이다."""
    needed = (version.gpt, version.sovits, *version.requires)
    return [path for path in needed if not (project.sovits_root / path).is_file()]


def of(manifest: dict) -> str | None:
    """등록된 모델의 버전. 기록이 없으면 None. 이름이 base 인 모델은 이 기록이 생기기 전에도 언제나 v2ProPlus 였다."""
    recorded = manifest["config"].get("version")
    if isinstance(recorded, str):
        return recorded
    return "v2ProPlus" if manifest["model_id"] == "base" else None


def unreadable(project: Project, sovits: Path) -> str | None:
    """등록된 모델의 가중치를 지금의 GPT-SoVITS 가 제대로 읽지 못하면 그 까닭."""
    try:
        manifest = json.loads((sovits.parent / "manifest.json").read_text(encoding="utf-8"))
        version = VERSIONS.get(of(manifest) or "")
    except (OSError, ValueError, KeyError, AttributeError):
        return None  # 등록하기 전의 가중치다
    absent = [path for path in (version.requires if version else ()) if not (project.sovits_root / path).is_file()]
    if version and version.lora and not (project.sovits_root / version.sovits).is_file():
        absent.append(version.sovits)  # LoRA 가중치는 사전학습 가중치 위에 얹어 읽는다
    if absent:
        return f"{version.label} 모델인데 이 GPT-SoVITS 에는 {version.label} 에 필요한 파일이 없다: {', '.join(absent)}"
    return None


def register_base(project: Project, name: str) -> dict:
    """사전학습 모델을 학습 없이 staging 으로 등록한다. 서비스는 바뀌지 않고, 쓰려면 다른 후보처럼 평가를 거친다."""
    version = get(name)
    if absent := missing(project, version):
        raise InputError(f"{version.label} 이 설치되어 있지 않다. {project.sovits_root} 에 없는 파일: {', '.join(absent)}")
    if project.model(version.base_id).exists():
        raise Rejected(f"이미 등록했다: {version.base_id}")
    root = project.sovits_root
    return registry.register(
        project, version.base_id, root / version.gpt, root / version.sovits,
        config={"source": "GPT-SoVITS 사전학습 모델", "version": version.name},
    )


def report(project: Project) -> dict:
    """화면에 보여 줄 선택지."""
    chosen = default(project)
    names = CHOICES if chosen in CHOICES else (chosen, *CHOICES)
    known = {manifest["model_id"] for manifest in registry.manifests(project)}
    options = []
    for version in map(get, names):
        absent = missing(project, version)
        options.append({
            "id": version.name, "label": version.label, "note": version.note, "installed": not absent, "missing": absent,
            "base_model_id": version.base_id, "base_registered": version.base_id in known,
        })
    return {"default": chosen, "versions": options}
