#!/usr/bin/env python3
"""GPT-SoVITS 사전 학습 모델 프로필 레지스트리와 어댑터 경계.

`v2ProPlus`(기본) · `v5-turbo` · `v5-dev` 의 버전·파일명·경로를 이 모듈 한 곳에만 둔다.
engine · retrain_job · promote · gate_check · serve · studio_workbench 는 여기서 읽는다.

공식 팩트 (GPT-SoVITS Wiki "GPT-SoVITS-features(Latest-Including-v5)", 2026-10-07;
RVC-Boss/GPT-SoVITS config.py · webui.py):
- v2ProPlus: VITS 아키텍처(32kHz). SoVITS v2Pro/s2Gv2ProPlus.pth(+ s2Dv2ProPlus.pth), GPT s1v3.ckpt.
  v2Pro/v2ProPlus 는 speaker verification(sv/pretrained_eres2netv2w24s4ep4.ckpt)를 쓰고 2-get-sv.py 를 돌린다.
- v5-turbo: diffusion(CFM) 아키텍처(48kHz). gsv-v5-pretrained/s2Gv5turbo.pth + vocoder.pth, GPT s1v3.ckpt 공용.
  dev 의 4스텝 no-CFG DMD 증류판 — 사용자가 고속 Zero-Shot 추론에 쓸 때 권장.
- v5-dev: 같은 diffusion·48kHz. gsv-v5-pretrained/s2Gv5dev.pth + vocoder.pth. 32스텝 CFG — 연구/벤치마크용.
- v5 는 Zero-Shot 전용이다. 업스트림 고정 커밋 e91506f 의 s2_train_v3_lora.py · s2_train_v3.py 에는
  v5 · v5turbo · v5dev · models_v5 · vocoder 참조가 0건이라 v5 파인튜닝 경로가 아예 없다.
  그래서 v5-turbo · v5-dev 는 supports_finetune=False(finetune_maturity="unsupported")이고,
  소수 데이터셋 파인튜닝은 v2ProPlus(GPT_SoVITS/s2_train.py + GPT_SoVITS/configs/s2v2ProPlus.json) 전용이다.
- v5 코드는 추론(TTS.py)에만 있고, TTS.py 는 참조 음성을 16kHz 로 바꿀 때 resampy 를 부른다(모델 버전 무관).
  Dockerfile 이 resampy==0.4.3 을 설치한다.

사전 학습 모델 폴더(root) 기본값은 <sovits_root>/GPT_SoVITS/pretrained_models 다.
Windows PC 에서 gpt_sovits_root 가 F:\\FDE\\GPT-SOVITS 라면 같은 폴더가
F:\\FDE\\GPT-SOVITS\\GPT_SOVITS\\PRETRAINED_MODELS (Windows 는 대소문자를 무시) 이다.
다른 곳에 두었으면 환경 변수 PRETRAINED_MODELS_ROOT 또는 canary.json 의 pretrained_models_root 로 바꾼다.
"""

from __future__ import annotations

import os
import shlex
import sys
from pathlib import Path
from typing import Any

_REPO = str(Path(__file__).resolve().parent.parent)
if _REPO not in sys.path:  # 혼자 실행할 때도 engines/ 를 찾는다
    sys.path.append(_REPO)

from engines.training_base import PREPARE_COMMAND  # noqa: E402

ENV_ROOT = "PRETRAINED_MODELS_ROOT"
DEFAULT_RELATIVE_ROOT = ("GPT_SoVITS", "pretrained_models")
DOC_ROOT_WINDOWS = r"F:\FDE\GPT-SOVITS\GPT_SOVITS\PRETRAINED_MODELS"
DOC_V5_DIR_WINDOWS = DOC_ROOT_WINDOWS + r"\gsv-v5-pretrained"
ZERO_SHOT_ONLY_NOTICE_KO = "Zero-Shot 전용 · 업스트림 파인튜닝 미지원"
ZERO_SHOT_ONLY_NOTES_KO = "Zero-Shot 전용 (업스트림 e91506f의 s2_train_v3_lora.py·s2_train_v3.py는 v5 파인튜닝 미지원)"
MODES = ("zero-shot", "finetune")
MODE_LABELS_KO = {"zero-shot": "Zero-Shot 추론", "finetune": "소수 데이터셋 파인튜닝"}

BERT_DIR = "chinese-roberta-wwm-ext-large"
HUBERT_DIR = "chinese-hubert-base"
SV_WEIGHTS = "sv/pretrained_eres2netv2w24s4ep4.ckpt"
DEFAULT_PROFILE_ID = "v2ProPlus"

# 순서가 UI 드롭다운 순서다(기본 → v5-turbo → v5-dev).
_PROFILES: dict[str, dict[str, Any]] = {
    "v2ProPlus": {
        "id": "v2ProPlus",
        "version": "v2ProPlus",
        "label": "v2ProPlus (기본)",
        "short_label": "v2ProPlus",
        "architecture": "vits",
        "pretrained_dir": "",
        "gpt_weights": "s1v3.ckpt",
        "sovits_weights": "v2Pro/s2Gv2ProPlus.pth",
        "sovits_discriminator": "v2Pro/s2Dv2ProPlus.pth",
        "vocoder_weights": None,
        "needs_sv": True,
        "supports_zero_shot": True,
        "supports_finetune": True,
        "finetune_maturity": "stable",
        "inference_steps": None,
        "inference_cfg_rate": None,
        "s2_config": "GPT_SoVITS/configs/s2v2ProPlus.json",
        "s2_trainer": "GPT_SoVITS/s2_train.py",
        "notes_ko": "기본값 · VITS(32kHz) 계열 · 현재 플로우 그대로 소수 데이터셋 파인튜닝(검증됨). GPT s1v3.ckpt 공용.",
        "experimental_notice_ko": None,
        "zero_shot_only_notice_ko": None,
    },
    "v5-turbo": {
        "id": "v5-turbo",
        "version": "v5turbo",
        "label": "v5-turbo (고속 Zero-Shot 권장)",
        "short_label": "v5-turbo",
        "architecture": "diffusion",
        "pretrained_dir": "gsv-v5-pretrained",
        "gpt_weights": "s1v3.ckpt",
        "sovits_weights": "gsv-v5-pretrained/s2Gv5turbo.pth",
        "sovits_discriminator": None,
        "vocoder_weights": "gsv-v5-pretrained/vocoder.pth",
        "needs_sv": False,
        "supports_zero_shot": True,
        "supports_finetune": False,
        "finetune_maturity": "unsupported",
        "inference_steps": 4,
        "inference_cfg_rate": 0.0,
        "s2_config": None,
        "s2_trainer": None,
        "notes_ko": "v5 diffusion(48kHz) · dev의 4스텝 no-CFG DMD 증류판 — 실사용 고속 Zero-Shot 권장. " + ZERO_SHOT_ONLY_NOTES_KO + ".",
        "experimental_notice_ko": None,
        "zero_shot_only_notice_ko": ZERO_SHOT_ONLY_NOTICE_KO,
    },
    "v5-dev": {
        "id": "v5-dev",
        "version": "v5dev",
        "label": "v5-dev (연구용)",
        "short_label": "v5-dev",
        "architecture": "diffusion",
        "pretrained_dir": "gsv-v5-pretrained",
        "gpt_weights": "s1v3.ckpt",
        "sovits_weights": "gsv-v5-pretrained/s2Gv5dev.pth",
        "sovits_discriminator": None,
        "vocoder_weights": "gsv-v5-pretrained/vocoder.pth",
        "needs_sv": False,
        "supports_zero_shot": True,
        "supports_finetune": False,
        "finetune_maturity": "unsupported",
        "inference_steps": 32,
        "inference_cfg_rate": 1.3,
        "s2_config": None,
        "s2_trainer": None,
        "notes_ko": "v5 diffusion(48kHz) · 32스텝 CFG — 연구/벤치마크용(일반 사용엔 느림). " + ZERO_SHOT_ONLY_NOTES_KO + ".",
        "experimental_notice_ko": None,
        "zero_shot_only_notice_ko": ZERO_SHOT_ONLY_NOTICE_KO,
    },
}
PROFILES = _PROFILES  # 읽기 전용으로 본다
# 사용자에게 보이는 이름과 설명. 기록(manifest, job.json)과 API 에는 앞의 id 를 그대로 쓴다. 입력은 둘 다 받는다.
_PUBLIC = {
    "v2ProPlus": ("standard", "기본. 내 목소리로 학습할 수 있다"),
    "v5-turbo": ("fast", "학습 없이 빠르게 합성한다"),
    "v5-dev": ("research", "학습 없이 합성한다. 느려서 비교와 연구에 쓴다"),
}
_ALIASES = {"v5turbo": "v5-turbo", "v5dev": "v5-dev", **{name: profile_id for profile_id, (name, _) in _PUBLIC.items()}}


class ProfileError(ValueError):
    """알 수 없거나 지원하지 않는 모델 프로필·모드."""


def default_profile_id() -> str:
    return DEFAULT_PROFILE_ID


def profile_ids() -> tuple[str, ...]:
    return tuple(_PROFILES)


def public_name(profile_id: str) -> str:
    """화면과 도움말에 쓰는 이름."""
    return _PUBLIC[profile_id][0]


def public_names() -> tuple[str, ...]:
    return tuple(name for name, _ in _PUBLIC.values())


def prepare_hint(profile_id: str) -> str:
    """이 프로필의 파일이 없을 때의 한 가지 조치. 기본 프로필만 이미지에 들어 있다."""
    if profile_id == DEFAULT_PROFILE_ID:
        return f"이 단계에 필요한 준비 명령: {PREPARE_COMMAND}"
    return "이 모델은 이미지에 들어 있지 않아 파일을 따로 넣어야 한다. 넣을 자리는 docs/docker.md 에 있다"


def resolve_profile_id(value: str | None = None) -> str:
    """프로필 id 를 정규화한다. 비었으면 기본(v2ProPlus), 모르는 값이면 ProfileError."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return DEFAULT_PROFILE_ID
    text = str(value).strip()
    if text in _PROFILES:
        return text
    lowered = text.lower()
    for profile_id in _PROFILES:
        if profile_id.lower() == lowered:
            return profile_id
    if lowered in _ALIASES:
        return _ALIASES[lowered]
    raise ProfileError(f"알 수 없는 모델 프로필이다: {value}. 쓸 수 있는 것: {', '.join(public_names())}")


def profile(profile_id: str | None = None) -> dict[str, Any]:
    return dict(_PROFILES[resolve_profile_id(profile_id)])


def finetune_unsupported_message(profile_id: str | None = None) -> str:
    """v5 처럼 Zero-Shot 전용인 프로필로 파인튜닝을 요청했을 때의 오류 문구."""
    item = profile(profile_id)
    return (
        f"{item['id']} 는 Zero-Shot 전용이라 소수 데이터셋 파인튜닝을 지원하지 않는다. "
        f"{ZERO_SHOT_ONLY_NOTES_KO}. 파인튜닝은 v2ProPlus 에서만 된다."
    )


def check_profile(profile_id: str | None = None) -> dict[str, Any]:
    """resolve + profile. ProfileError 를 그대로 올린다."""
    return profile(profile_id)


def list_profiles() -> list[dict[str, Any]]:
    return [dict(item) for item in _PROFILES.values()]


def models_root(project: Any = None, root: str | os.PathLike | None = None, environ: dict | None = None) -> Path:
    """사전 학습 모델 폴더(root)를 정한다.

    우선순위: 명시 root > 환경 변수 PRETRAINED_MODELS_ROOT > canary.json 의 pretrained_models_root
    > <sovits_root>/GPT_SoVITS/pretrained_models.
    """
    if root is not None:
        return Path(root)
    env = os.environ if environ is None else environ
    given = str(env.get(ENV_ROOT) or "").strip()
    if given:
        return Path(given)
    if project is not None:
        config = getattr(project, "config", {}) or {}
        configured = config.get("pretrained_models_root")
        if isinstance(configured, str) and configured.strip():
            path = Path(configured.strip())
            return path if path.is_absolute() else (Path(project.sovits_root) / path)
        return Path(project.sovits_root) / DEFAULT_RELATIVE_ROOT[0] / DEFAULT_RELATIVE_ROOT[1]
    return Path(*DEFAULT_RELATIVE_ROOT)


def resolved_paths(
    profile_id: str | None = None,
    *,
    project: Any = None,
    root: str | os.PathLike | None = None,
    environ: dict | None = None,
) -> dict[str, Path | None]:
    """프로필의 가중치·공용 자원 실제 경로. 없는 선택 항목은 None."""
    item = profile(profile_id)
    base = models_root(project=project, root=root, environ=environ)
    folder = base / item["pretrained_dir"] if item["pretrained_dir"] else base

    def inside(relative: str | None) -> Path | None:
        return base / relative if relative else None

    return {
        "root": base,
        "pretrained_dir": folder,
        "gpt": base / item["gpt_weights"],
        "sovits": base / item["sovits_weights"],
        "sovits_d": inside(item.get("sovits_discriminator")),
        "vocoder": inside(item.get("vocoder_weights")),
        "bert": base / BERT_DIR,
        "hubert": base / HUBERT_DIR,
        "sv": base / SV_WEIGHTS if item.get("needs_sv") else None,
    }


def check_command(target: str | os.PathLike) -> str:
    """로컬 가중치 폴더를 확인하는 명령 한 줄."""
    text = str(target)
    windows = os.name == "nt" or "\\" in text or (len(text) > 1 and text[1] == ":")
    if windows:
        return f'powershell -NoProfile -Command "Get-ChildItem -Force \'{text}\'"'
    return f'ls -la "{text}"'


def windows_check_command(profile_id: str | None = None) -> str:
    """Windows PC 기본 경로(F:\\FDE\\GPT-SOVITS\\GPT_SOVITS\\PRETRAINED_MODELS) 기준 확인 명령."""
    item = profile(profile_id)
    target = DOC_V5_DIR_WINDOWS if item["pretrained_dir"] == "gsv-v5-pretrained" else DOC_ROOT_WINDOWS
    return f'powershell -NoProfile -Command "Get-ChildItem -Force \'{target}\'"'


def inspect_profile(
    profile_id: str | None = None,
    *,
    project: Any = None,
    root: str | os.PathLike | None = None,
    environ: dict | None = None,
) -> dict[str, Any]:
    """로컬 가중치 파일 존재 여부와 누락 목록을 GPU 없이 진단한다."""
    item = profile(profile_id)
    supports_finetune = bool(item["supports_finetune"])
    paths = resolved_paths(item["id"], project=project, root=root, environ=environ)
    entries: list[tuple[str, Path | None, str | None, bool, bool, bool, str]] = []

    def add(role: str, path: Path | None, relative: str | None, kind: str, zero: bool, finetune: bool) -> None:
        entries.append((role, path, relative, kind == "dir", zero, finetune, kind))

    add("gpt", paths["gpt"], item["gpt_weights"], "file", True, supports_finetune)
    add("sovits", paths["sovits"], item["sovits_weights"], "file", True, supports_finetune)
    add("vocoder", paths["vocoder"], item.get("vocoder_weights"), "file", True, supports_finetune)
    add("sovits_discriminator", paths["sovits_d"], item.get("sovits_discriminator"), "file", False, supports_finetune)
    add("bert", paths["bert"], BERT_DIR, "dir", True, supports_finetune)
    add("hubert", paths["hubert"], HUBERT_DIR, "dir", True, supports_finetune)
    if paths["sv"] is not None:
        add("sv", paths["sv"], SV_WEIGHTS, "file", True, supports_finetune)

    files: list[dict[str, Any]] = []
    missing_zero_shot: list[str] = []
    missing_finetune: list[str] = []
    missing_paths: list[str] = []
    for role, path, relative, is_dir, zero, finetune, kind in entries:
        if path is None:
            continue
        exists = path.is_dir() if is_dir else path.is_file()
        files.append({
            "role": role,
            "kind": kind,
            "relative": relative,
            "path": str(path),
            "exists": bool(exists),
            "required_for_zero_shot": zero,
            "required_for_finetune": finetune,
        })
        if not exists:
            if zero:
                missing_zero_shot.append(str(relative))
            if finetune:
                missing_finetune.append(str(relative))
            missing_paths.append(str(path))

    folder = paths["pretrained_dir"]
    experimental = item["finetune_maturity"] == "experimental"
    zero_shot_ready = not missing_zero_shot
    finetune_ready = supports_finetune and not missing_finetune
    return {
        "id": item["id"],
        "version": item["version"],
        "label": item["label"],
        "short_label": item["short_label"],
        "architecture": item["architecture"],
        "pretrained_dir": item["pretrained_dir"],
        "resolved_dir": str(folder),
        "pretrained_models_root": str(paths["root"]),
        "env_var": ENV_ROOT,
        "doc_root_windows": DOC_ROOT_WINDOWS,
        "v5_doc_dir_windows": DOC_V5_DIR_WINDOWS,
        "gpt_weights": item["gpt_weights"],
        "sovits_weights": item["sovits_weights"],
        "vocoder_weights": item["vocoder_weights"],
        "needs_sv": item["needs_sv"],
        "supports_zero_shot": item["supports_zero_shot"],
        "supports_finetune": item["supports_finetune"],
        "finetune_maturity": item["finetune_maturity"],
        "inference_steps": item["inference_steps"],
        "inference_cfg_rate": item["inference_cfg_rate"],
        "s2_trainer": item["s2_trainer"],
        "notes_ko": item["notes_ko"],
        "experimental_finetune": experimental,
        "experimental_notice_ko": item["experimental_notice_ko"],
        "zero_shot_only": not supports_finetune,
        "zero_shot_only_notice_ko": item.get("zero_shot_only_notice_ko"),
        "files": files,
        "missing": missing_zero_shot if not supports_finetune else missing_finetune,
        "missing_zero_shot": missing_zero_shot,
        "missing_finetune": missing_finetune,
        "missing_paths": missing_paths,
        "zero_shot_ready": zero_shot_ready,
        "finetune_ready": finetune_ready,
        "ok": zero_shot_ready if not supports_finetune else finetune_ready,
        "check_target": str(folder),
        "check_command": check_command(folder),
        "check_command_windows": windows_check_command(item["id"]),
        "zero_shot_model_id": zero_shot_model_id(item["id"]),
    }


def zero_shot_model_id(profile_id: str | None = None) -> str:
    """Zero-Shot 으로 그대로 등록할 모델 이름. 기본 프로필은 기존 serve.py 의 base 와 같다."""
    item = profile(profile_id)
    return "base" if item["id"] == DEFAULT_PROFILE_ID else f"base-{item['version']}"


def identity(config: dict | None, dataset_version: str | None = None) -> tuple[str, str]:
    """매니페스트 config 에 기록된 (model_profile, mode). 옛 기록에는 기본값으로 채운다."""
    config = config if isinstance(config, dict) else {}
    try:
        profile_id = resolve_profile_id(config.get("model_profile"))
    except ProfileError:
        profile_id = DEFAULT_PROFILE_ID
    mode = config.get("mode")
    if mode not in MODES:
        mode = "finetune" if dataset_version else "zero-shot"
    return profile_id, mode


def command_plan(profile_id: str | None, mode: str, *, project: Any = None, root: str | os.PathLike | None = None) -> dict[str, Any]:
    """프로필·모드에 따른 실행 명령 계획(0-GPU, 오프라인)."""
    item = profile(profile_id)
    if mode not in MODES:
        raise ProfileError(f"모드는 {' 또는 '.join(MODES)} 여야 한다: {mode}")
    if mode == "zero-shot" and not item["supports_zero_shot"]:
        raise ProfileError(f"이 프로필은 Zero-Shot 을 지원하지 않는다: {item['id']}")
    if mode == "finetune" and not item["supports_finetune"]:
        raise ProfileError(finetune_unsupported_message(item["id"]))
    experimental = mode == "finetune" and item["finetune_maturity"] == "experimental"
    if mode == "zero-shot":
        model_id = zero_shot_model_id(item["id"])
        command = ["python", "scripts/promote.py", "register", model_id, "--model-profile", item["id"], "--mode", "zero-shot", "--prod"]
        summary = f"Zero-Shot 추론: {item['short_label']} 사전학습 가중치를 그대로 {model_id} 모델로 등록한다(학습 없음)."
    else:
        command = ["python", "scripts/retrain_job.py", "--model-profile", item["id"], "--pause-gateway"]
        summary = f"소수 데이터셋 파인튜닝: {item['short_label']} 사전학습 가중치에서 시작해 스냅샷으로 다시 학습한다."
        if experimental:
            summary += " (실험적 experimental — 공식 위키 미검증)"
    plan = {
        "profile_id": item["id"],
        "mode": mode,
        "mode_label_ko": MODE_LABELS_KO[mode],
        "experimental": experimental,
        "warning_ko": None,
        "command": command,
        "command_line": " ".join(shlex.quote(part) for part in command),
        "summary_ko": summary,
        "metadata": {"model_profile": item["id"], "mode": mode},
        "architecture": item["architecture"],
        "inference_steps": item["inference_steps"],
        "finetune_maturity": item["finetune_maturity"],
        "s2_trainer": item["s2_trainer"] if mode == "finetune" else None,
        "uses_lora": mode == "finetune" and "lora" in (item["s2_trainer"] or ""),
    }
    if project is not None or root is not None:
        plan["resolved_dir"] = str(resolved_paths(item["id"], project=project, root=root)["pretrained_dir"])
    return plan


def main(argv: list[str] | None = None) -> int:
    """GPU 없이 사전 학습 모델의 종류와, 필요한 파일이 있는지 본다.

    예: python scripts/pretrained_models.py --list
        python scripts/pretrained_models.py --check fast
    """
    import argparse
    import json

    parser = argparse.ArgumentParser(description=main.__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", metavar="PROFILE", help=f"이 모델의 파일이 모두 있는지 본다: {', '.join(public_names())}")
    parser.add_argument("--list", action="store_true", help="고를 수 있는 모델과 설명")
    parser.add_argument("--config", type=Path, help="canary.json (기본: 이 리포 scripts/canary.json)")
    parser.add_argument("--engine-root", dest="sovits_root", metavar="DIR", type=Path, help="합성 엔진이 설치된 폴더 (기본: 설정 파일을 따른다)")
    parser.add_argument("--sovits-root", type=Path, help=argparse.SUPPRESS)  # 옛 이름
    parser.add_argument("--root", type=Path, help="사전 학습 모델 폴더를 직접 지정한다")
    parser.add_argument("--verbose", action="store_true", help="내부 이름, 파일마다의 경로와 확인 명령까지 JSON 으로 본다")
    args = parser.parse_args(argv)
    if args.list or not args.check:
        for item in _PROFILES.values():
            name, description = _PUBLIC[item["id"]]
            print("\t".join([name, description, *([item["id"], item["version"], item["architecture"], item["finetune_maturity"]] if args.verbose else [])]))
        return 0
    config_path = args.config or Path(__file__).resolve().parent / "canary.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    repo_root = config_path.resolve().parent.parent
    sovits_root = (args.sovits_root or (repo_root / config.get("gpt_sovits_root", ".."))).resolve()
    project = type("ProfileProject", (), {"sovits_root": sovits_root, "config": config})()
    try:
        inspected = inspect_profile(args.check, project=project, root=args.root)
    except ProfileError as exc:
        print(str(exc))
        return 2
    if args.verbose:
        print(json.dumps(inspected, ensure_ascii=False, indent=2))
    elif inspected["ok"]:
        print(f"{public_name(inspected['id'])}: 필요한 파일이 모두 있다")
    else:
        print(f"{public_name(inspected['id'])}: 필요한 파일 {len(inspected['missing'])}개가 없다. {prepare_hint(inspected['id'])}")
    return 0 if inspected["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
