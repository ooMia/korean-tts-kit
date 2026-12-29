#!/usr/bin/env python3
"""컨테이너가 켜질 때 실행한다. 처음이면 필요한 것을 갖추고, 통합 화면과 합성 API 를 한 포트에 연다.

  1. data/prompts/ 에 학습용 대본 50문장을 고른다(research/data/ 의 Zeroth-Korean 문장, CC-BY-4.0).
  2. 이미지에 든 사전학습 모델을 base 로 등록하고 첫 서비스 모델로 정한다.
  3. TTS_GATEWAY_TOKEN 이 없으면 토큰을 만들어 data/gateway/token 에 두고 다음에도 쓴다.
  4. tts_gateway.py --studio 를 켠다.

이미 있는 것은 바꾸지 않는다. 종료 코드는 tts_gateway.py 와 같다.
"""

from __future__ import annotations

import argparse
import os
import secrets
import sys

import pretrained_models
import registry  # pipeline/ 의 스크립트를 찾을 수 있게 하므로 먼저 부른다
import prepare_prompts
import tts_gateway
from controller.app import commercial_only
from registry import ROOT, InputError, Project, Rejected

SENTENCES = ROOT / "research" / "data" / "zeroth_unique_sentences.tsv"


def ensure_base(project: Project) -> None:
    """사전학습 모델 base 를 한 번만 등록한다(멱등).

    base 등록 뒤 change_state 전에 끊겨도 다음 기동이 이어서 prod 에 붙일 수 있도록,
    폴더가 이미 있으면 다시 등록하지 않는다(L1).
    """
    base = project.model("base")
    if base.exists():
        return
    print("사전학습 모델을 등록한다. 처음 한 번만 한다.", flush=True)
    configured = (project.config.get("engine") or {}).get("model_profile") if isinstance(project.config.get("engine"), dict) else None
    try:
        profile_id = pretrained_models.resolve_profile_id(configured)
    except pretrained_models.ProfileError as exc:
        raise InputError(str(exc)) from exc
    profile = pretrained_models.profile(profile_id)
    paths = pretrained_models.resolved_paths(profile_id, project=project)
    weights = (paths["gpt"], paths["sovits"])
    try:
        registry.register(project, "base", *weights, config={
            "source": "GPT-SoVITS 사전학습 모델",
            "model_profile": profile_id,
            "mode": "zero-shot",
            "architecture": profile["architecture"],
        })
    except Rejected:
        if not base.exists():  # 동시에 다른 기동이 먼저 등록한 경우가 아니면 실패다
            raise


def prepare(project: Project) -> None:
    folder = project.data / "prompts"
    if not (folder / "prompts.jsonl").is_file():
        arguments = ["--input", str(SENTENCES), "--license", "CC-BY-4.0", "--source", "zeroth-korean", "--out-dir", str(folder), "--overwrite"]
        if prepare_prompts.main(arguments):
            raise InputError(f"학습용 대본을 만들지 못했다: {folder}")
    if registry.load_state(project)["prod"]:
        return
    ensure_base(project)
    registry.change_state(project, "bootstrapped", lambda state: {"prod": state["prod"] or "base"})


def token(project: Project) -> str:
    if given := os.environ.get("TTS_GATEWAY_TOKEN", ""):
        return given
    path = project.data / "gateway" / "token"
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
            file.write(secrets.token_urlsafe(32))
    return path.read_text(encoding="utf-8").strip()


def start(project: Project, args: argparse.Namespace) -> None:
    prepare(project)
    os.environ["TTS_GATEWAY_TOKEN"] = token(project)
    port = project.config["gateway"]["port"]
    if not commercial_only():
        print(f"\n브라우저에서 연다:  http://localhost:{port}/#token={os.environ['TTS_GATEWAY_TOKEN']}\n", flush=True)
    args.studio = True
    tts_gateway.serve(project, args)


def main(argv: list[str] | None = None) -> int:
    parser = registry.make_parser(__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="기다릴 주소 (기본 127.0.0.1, 컨테이너 안에서는 0.0.0.0)")
    return registry.run(start, parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
