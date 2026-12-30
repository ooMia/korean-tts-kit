#!/usr/bin/env python3
"""승격한 데이터 스냅샷으로 모델을 다시 학습해, 새 모델을 staging 으로 등록하고 자동 평가까지 한다.

사용 예 (학습 준비가 된 곳에서 실행한다. Docker 라면 컨테이너 안이다):
  python scripts/retrain_job.py --dry-run                 무엇을 어떤 순서로 돌릴지만 본다
  python scripts/retrain_job.py                           가장 새 스냅샷으로 학습한다
  python scripts/retrain_job.py --if-due --pause-gateway  예약 실행용. 때가 됐을 때만, 서비스를 잠시 내리고 학습한다
  python scripts/retrain_job.py --bundle data/approved/dataset-v20261223/pipeline_bundle.json
  python scripts/retrain_job.py --checkpoint-every 2      2 에포크마다 중간 가중치도 남긴다(디스크를 더 쓴다)

- 언제나 사전학습 모델에서 시작해 스냅샷의 학습 쪽 녹음 전부로 학습한다. 지난 결과에 이어서 학습하지 않으므로
  나쁜 녹음을 스냅샷에서 빼면 그 영향도 함께 사라진다.
- 어떤 모델로 학습할지는 고르지 않아도 된다. 학습할 수 없는 프로필을 --model-profile 로 고르면 종료 코드 2 로 거절한다.
- 서비스 중인 모델과 트래픽 설정은 바꾸지 않는다. 어디서 실패하든 등록하지 않고 끝나고, 과정은
  data/runs/<model_id>/ 에 남는다.
- 때가 된 것은 아직 학습하지 않은 스냅샷이 있고, 지난 학습(처음이면 첫 스냅샷) 뒤로 retrain.interval_days 일이
  지났거나 새 녹음이 retrain.min_new_items 개 이상일 때다. 한 번 시도한 스냅샷은 실패했어도 저절로 다시 돌리지 않는다.
- 말투 학습의 가중치는 에포크마다 남긴다. 음색 학습은 마지막만 남긴다. data/runs/<model_id>/checkpoints/ 에 있고,
  등록하는 것은 그대로 마지막 에포크 한 쌍이다.

환경 변수 TTS_BACKEND 로 학습 백엔드를 고른다(비우거나 default 면 기본값, mock 은 흐름만 보는 시험용).
종료 코드: 0 됨, 1 학습이나 평가 실패, 2 입력 문제, 3 지금은 할 때가 아님(때가 안 됐거나 GPU 가 쓰이는 중)
"""

from __future__ import annotations

import argparse
import calendar
import contextlib
import json
import sys
import time
from pathlib import Path

import engine
import gate_check
import registry
from engines.registry import build_training_backend
from engines.training_options import OptionsError
from engines.training_base import Problem, TrainingBackend, TrainingRequest, TrainingUnavailable
from intake import BUNDLE, leaks, snapshots, verify_snapshot
from registry import InputError, NotNow, Project, Rejected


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


def _tell(problems: list[Problem], backend: TrainingBackend) -> list[str]:
    for problem in problems:
        if problem.internal:
            backend.debug(problem.internal)
    return list(dict.fromkeys(problem.message for problem in problems))


def _options(project: Project, text: str | None, backend: TrainingBackend, intervals: bool = False) -> dict | None:
    """--options 를 이 백엔드의 선언으로 검사한다. 화면이 이미 검사했어도 다시 한다."""
    if text is None:
        return None
    if intervals:  # 같은 값을 두 곳에서 받으면 어느 쪽을 썼는지 알기 어렵다
        raise InputError("--options 와 저장 간격 옵션(--checkpoint-every, --style-checkpoint-every)은 함께 쓸 수 없다. 간격도 --options 에 적는다.")
    try:
        return backend.validate_options(project, json.loads(text))
    except OptionsError as exc:
        raise InputError("\n".join(exc.errors)) from exc
    except ValueError as exc:
        raise InputError(f"--options 를 JSON 으로 읽을 수 없다: {exc}") from exc


def _retrain(project: Project, args: argparse.Namespace, backend: TrainingBackend) -> None:
    backend.check_profile(project, args.model_profile)
    options = _options(project, args.options, backend, (args.checkpoint_every, args.style_checkpoint_every) != (None, None))
    if args.parent_run and not registry.run_exists(project, args.parent_run):
        raise InputError(f"없는 실행이다: {args.parent_run}")
    snapshot = choose(project, args)
    bundle = verify_snapshot(snapshot)
    if found := leaks(bundle):
        raise Rejected("학습과 검증에 함께 들어간 것이 있다: " + ", ".join(found))
    request = TrainingRequest(project, snapshot, bundle, args.checkpoint_every, args.model_profile, args.style_checkpoint_every,
                              options, args.parent_run)
    gate_problems = [] if args.no_gate else [Problem(message) for message in gate_check.missing(project)]
    if args.dry_run:
        plan = backend.dry_run(request)
        for line in plan.lines:
            print(line)
        if not args.no_gate:
            print(f"그다음  지금의 prod 와 비교하는 자동 평가. {gate_check.conditions(project)}")
        for message in _tell([*plan.problems, *gate_problems], backend):
            print(f"아직 없는 것: {backend.public(project, message)}")
        return
    if problems := _tell([*backend.problems(request), *gate_problems], backend):
        raise InputError("\n".join(problems))
    with contextlib.ExitStack() as evaluating:  # 평가 기록은 GPU 를 돌려준 뒤의 받아쓰기까지 이어진다
        with engine.gpu(project, pause=args.pause_gateway):
            model_id = backend.train(request)
            print(f"staging 으로 등록했다: {model_id}. 서비스 중인 모델은 그대로다.", flush=True)
            if args.no_gate:
                return
            gate = gate_check.Gate(project, model_id)
            evaluating.enter_context(gate.recording())
            gate.synthesize()
        gate.judge()


def retrain(project: Project, args: argparse.Namespace) -> None:
    try:
        backend = build_training_backend()
    except ValueError as exc:
        raise InputError(str(exc)) from exc
    if args.verbose:
        backend.debug = lambda text: print(f"[내부] {text}", flush=True)
        backend.debug(f"학습 어댑터: {backend.backend_id}")
    try:
        _retrain(project, args, backend)
    except TrainingUnavailable as exc:
        raise InputError(str(exc)) from exc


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
                        help="N 에포크마다 중간 가중치도 남긴다. 0 이면 남기지 않는다 (기본: 말투는 1 에포크마다, 음색은 마지막만)")
    parser.add_argument("--style-checkpoint-every", type=_interval, metavar="N",
                        help="말투 학습의 간격만 따로 정한다. --checkpoint-every 보다 앞선다")
    parser.add_argument("--model-profile", metavar="PROFILE", help="사전 학습 모델 프로필. 대개는 고를 필요가 없다. 모르는 값을 주면 쓸 수 있는 것을 알려 준다")
    parser.add_argument("--options", metavar="JSON", help="이번 학습에만 쓸 학습 옵션. 통합 화면이 쓴다. 범위를 벗어나거나 모르는 항목이면 종료 코드 2")
    parser.add_argument("--parent-run", metavar="RUN", help="어느 실행의 조건에서 출발했는지 기록에 남긴다")
    parser.add_argument("--verbose", action="store_true", help="문제를 찾을 때 쓴다. 선택된 학습 어댑터와 내부 단계·파일 이름까지 보인다")
    return registry.run(retrain, parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
