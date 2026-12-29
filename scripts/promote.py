#!/usr/bin/env python3
"""모델을 카나리로 내보내고, 사람이 듣고 승인하면 prod 로 승격하고, 한 줄로 되돌린다.

사용 예:
  promote.py register base --model-profile standard --prod    처음 한 번. 사전 학습 모델을 그대로 쓴다
  promote.py register base-fast --model-profile fast          학습 없이 빠르게 합성하는 모델
  promote.py register mine --style-weights mine.ckpt --voice-weights mine.pth    따로 가진 가중치 한 쌍
  promote.py canary <model_id> --weight 10       트래픽의 10% 를 새 모델로 (10 → 50 → 100 순서로만 올린다)
  promote.py approve <model_id> --results eval_results.json    eval-ui 에서 듣고 내보낸 결과로 승인한다
  promote.py promote <model_id>                  승인된 카나리를 prod 로 바꾼다
  promote.py rollback                            카나리를 내린다. 카나리가 없으면 직전 prod 로 되돌린다
  promote.py force primary                       비중과 상관없이 모두 prod 로 (canary, none 도 된다)
  promote.py status                              무엇을 서비스하고 있고 요청이 얼마나 실패했는지

- 카나리는 지금의 prod 와 비교한 자동 평가(gate_check.py)를 통과해야 한다.
- 모든 트래픽을 새 모델로 보내는 일(비중 100, force canary, promote)은 사람의 승인도 있어야 한다.
- 바꾼 내용은 models/serving.json 에 적히고, 켜 둔 게이트웨이가 따라왔는지 확인해 걸린 시간을 보여 준다.

종료 코드: 0 됨, 1 조건을 통과하지 못했거나 게이트웨이가 따라오지 않음, 2 입력 문제
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

import edge
import gate_check
import pretrained_models
import registry
from eval_tts import DEFAULT_SENTENCES, load_sentences
from gate_check import p95
from registry import InputError, Project, Rejected, Stop

STEPS = (0, 10, 50, 100)
FOLLOW_SEC = 10  # 롤백은 이 시간 안에 끝나야 한다

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# --- 상태 바꾸기 ----------------------------------------------------------------------------


def change(project: Project, args: argparse.Namespace, event: str, update: Callable[[dict], dict], **note: object) -> None:
    if args.dry_run:
        state = registry.load_state(project)
        return print(f"바꾸면  {describe({**state, **update(state)})}")
    started = time.monotonic()
    state = registry.change_state(project, event, update, **note)
    print(describe(state))
    try:
        print(follow(project, state["revision"], started))
    finally:
        if message := edge.push(state):
            print(message)


def verify(project: Project, update: Callable[[dict], dict], *places: str) -> None:
    """바꾼 뒤에 쓸 모델의 파일을 확인한다. 오래 걸릴 수 있어 상태를 잠그기 전에 한다."""
    new = update(registry.load_state(project))
    for place in places:
        registry.verify_weights(project, new[place])


def describe(state: dict) -> str:
    canary = f"{state['canary']} {state['canary_weight']}%" if state["canary"] else "없음"
    parts = [f"prod {state['prod'] or '없음'}", f"카나리 {canary}", f"직전 prod {state['previous_prod'] or '없음'}"]
    if state["force_target"]:
        parts.append(f"강제 {state['force_target']}")
    return ", ".join(parts)


def follow(project: Project, revision: int, started: float) -> str:
    """게이트웨이가 바뀐 상태로 답할 준비가 됐는지 확인한다."""
    url = f"http://127.0.0.1:{project.config['gateway']['port']}/healthz"
    while True:
        try:
            with _OPENER.open(url, timeout=2) as response:
                health = json.load(response)
        except urllib.error.HTTPError as exc:
            health = json.load(exc)
        except OSError:
            return "게이트웨이가 꺼져 있다. 켜면 이 상태로 시작한다."
        if health["status"] == "paused":
            return "게이트웨이가 학습이나 평가 때문에 쉬고 있다. 끝나면 이 상태로 다시 시작한다."
        elapsed = time.monotonic() - started
        if health["status"] == "ok" and health["revision"] >= revision:
            return f"게이트웨이가 {elapsed:.2f}초 만에 따라왔다."
        if elapsed > FOLLOW_SEC:
            raise Rejected(f"상태는 바꿨지만 게이트웨이가 {FOLLOW_SEC}초 안에 따라오지 않았다. 게이트웨이의 출력을 확인한다.")
        time.sleep(0.1)


def reference_stale_reason(project: Project, model_id: str, result: dict) -> str | None:
    """게이트가 쓴 참조 음성(sha256)이 지금 참조와 같은지 본다. 다르거나 기록이 없으면 재평가가 필요하다.

    D3: 참조 sha 가 없는 기존(v1) 합격 게이트도 카나리 진입 전 자동 재평가를 요구한다.
    """
    command = f"gate_check.py {model_id}"
    recorded = result.get("reference") if isinstance(result.get("reference"), dict) else None
    recorded_sha = recorded.get("sha256") if recorded else None
    if not isinstance(recorded_sha, str) or len(recorded_sha) < 12:
        return f"자동 평가에 참조 기록이 없다: {model_id}. 참조가 바뀌었을 수 있어 재평가 필요. 먼저 {command}"
    try:
        current = gate_check.reference_snapshot(project)
    except InputError as exc:
        return (
            f"지금 참조 음성을 읽지 못해 게이트의 참조와 맞는지 확인할 수 없다: {model_id} ({exc}). "
            f"재평가 필요. 먼저 {command}"
        )
    if current.get("sha256") != recorded_sha:
        now_sha = str(current.get("sha256"))[:12]
        return (
            f"참조 음성이 게이트 때와 다르다: {model_id} (게이트 {recorded_sha[:12]}, 지금 {now_sha}). "
            f"재평가 필요. 먼저 {command}"
        )
    return None


def require(project: Project, model_id: str, prod: str | None, *steps: str) -> None:
    """지금의 prod 와 비교해 지나온 단계인지 확인한다."""
    names = {"gate": ("자동 평가", f"gate_check.py {model_id}"), "listening": ("청취 승인", f"promote.py approve {model_id}")}
    summary = registry.load_manifest(project, model_id)["eval_summary"]
    for step in steps:
        name, command = names[step]
        result = summary.get(step)
        if not result:
            raise Rejected(f"{name} 기록이 없다: {model_id}. 먼저 {command}")
        if not result["passed"]:
            raise Rejected(f"{name}에서 탈락했다: {model_id} ({', '.join(result.get('reasons', []))})")
        if result["baseline"] != prod:
            raise Rejected(f"{name}의 비교 대상이 지금의 prod 와 다르다: {model_id} (비교 {result['baseline']}, 지금 {prod}). 다시 {command}")
        if step == "gate":
            stale = reference_stale_reason(project, model_id, result)
            if stale:
                raise Rejected(stale)


# --- 명령 ----------------------------------------------------------------------------------


def _identity(project: Project, model_id: str) -> dict:
    """매니페스트에 적힌 프로필·모드를 승격 기록(events)에도 함께 남긴다."""
    try:
        manifest = registry.load_manifest(project, model_id)
    except Stop:
        return {}
    profile_id, mode = pretrained_models.identity(manifest.get("config"), manifest.get("dataset_version"))
    return {"model_profile": profile_id, "mode": mode}


def _register_settings(project: Project, args: argparse.Namespace) -> tuple[dict, Path, Path]:
    """(매니페스트 config, gpt 경로, sovits 경로). --model-profile 이면 사전 학습 가중치를 쓴다."""
    configured = (project.config.get("engine") or {}).get("model_profile") if isinstance(project.config.get("engine"), dict) else None
    try:
        profile_id = pretrained_models.resolve_profile_id(args.model_profile if args.model_profile else configured)
    except pretrained_models.ProfileError as exc:
        raise InputError(str(exc)) from exc
    profile = pretrained_models.profile(profile_id)
    mode = args.mode or ("finetune" if args.dataset_version else "zero-shot")
    if mode not in pretrained_models.MODES:
        raise InputError(f"모드는 {' 또는 '.join(pretrained_models.MODES)} 여야 한다: {mode}")
    if mode == "zero-shot" and not profile["supports_zero_shot"]:
        raise InputError(f"이 프로필은 Zero-Shot 을 지원하지 않는다: {pretrained_models.public_name(profile_id)}")
    if mode == "finetune" and not profile["supports_finetune"]:
        raise InputError(f"이 프로필은 파인튜닝을 지원하지 않는다: {pretrained_models.public_name(profile_id)}")
    if args.gpt or args.sovits:
        if not (args.gpt and args.sovits):
            raise InputError("--style-weights 와 --voice-weights 를 함께 주거나, 둘 다 생략하고 --model-profile 로 사전 학습 모델을 고른다.")
        gpt, sovits = Path(args.gpt), Path(args.sovits)
    else:
        if not args.model_profile:
            raise InputError("등록할 가중치가 필요하다. --style-weights 와 --voice-weights 를 주거나 --model-profile 로 사전 학습 모델을 골라라.")
        inspected = pretrained_models.inspect_profile(profile_id, project=project)
        missing = inspected["missing_zero_shot"] if mode == "zero-shot" else inspected["missing_finetune"]
        if missing:
            if args.verbose:
                windows = inspected["v5_doc_dir_windows"] if profile["pretrained_dir"] == "gsv-v5-pretrained" else inspected["doc_root_windows"]
                print(f"[내부] 없는 파일({profile_id}, {mode}): {', '.join(missing)}\n[내부] 경로: {inspected['resolved_dir']}\n"
                      f"[내부] 확인: {inspected['check_command']}\n[내부] Windows 기본 경로 예: {windows}")
            raise InputError(f"사전 학습 모델 {pretrained_models.public_name(profile_id)} 의 파일 {len(missing)}개가 없다. "
                             f"{pretrained_models.prepare_hint(profile_id)}")
        paths = pretrained_models.resolved_paths(profile_id, project=project)
        gpt, sovits = paths["gpt"], paths["sovits"]
    config: dict = {
        "source": [str(gpt), str(sovits)],
        "model_profile": profile_id,
        "mode": mode,
        "architecture": profile["architecture"],
    }
    if mode == "finetune" and profile["finetune_maturity"] == "experimental":
        config["finetune_maturity"] = "experimental"
    return config, gpt, sovits


def register(project: Project, args: argparse.Namespace) -> None:
    prod = registry.load_state(project)["prod"]
    if args.prod and prod:
        raise Rejected(f"prod 가 이미 있다({prod}). 다음 모델은 자동 평가와 카나리를 거친다.")
    config, gpt, sovits = _register_settings(project, args)
    if args.dry_run:
        return print(
            f"등록할 모델  {args.model_id} ({'prod' if args.prod else 'staging'})"
            f" · 프로필 {pretrained_models.public_name(config['model_profile'])} · 모드 {config['mode']}"
        )
    registry.register(
        project, args.model_id, gpt, sovits, parent=args.parent, dataset_version=args.dataset_version,
        config=config,
    )
    print(f"등록했다: {args.model_id}")
    if args.prod:
        change(project, args, "bootstrapped", lambda state: {"prod": args.model_id}, **_identity(project, args.model_id))


def canary(project: Project, args: argparse.Namespace) -> None:
    def update(state: dict) -> dict:
        if args.model_id == state["prod"]:
            raise Rejected(f"이미 prod 다: {args.model_id}")
        same = args.model_id == state["canary"]
        if not same and state["canary_weight"]:
            raise Rejected(f"다른 카나리가 나가 있다: {state['canary']}. 먼저 promote.py rollback 으로 내린다.")
        current = STEPS.index(state["canary_weight"]) if same else 0
        if STEPS.index(args.weight) > current + 1:
            raise Rejected(f"한 단계씩 올린다. 다음은 {STEPS[current + 1]}% 다.")
        require(project, args.model_id, state["prod"], "gate", *(["listening"] if args.weight == 100 else []))
        return {"canary": args.model_id, "canary_weight": args.weight}

    verify(project, update, "canary")
    change(project, args, "canary", update, **_identity(project, args.model_id))


def force(project: Project, args: argparse.Namespace) -> None:
    def update(state: dict) -> dict:
        if args.target == "canary":
            if not state["canary"]:
                raise Rejected("나가 있는 카나리가 없다.")
            require(project, state["canary"], state["prod"], "gate", "listening")
        return {"force_target": None if args.target == "none" else args.target}

    change(project, args, "forced", update)


def promote(project: Project, args: argparse.Namespace) -> None:
    def update(state: dict) -> dict:
        if state["canary"] != args.model_id or not state["canary_weight"]:
            raise Rejected(f"트래픽을 받는 카나리가 아니다: {args.model_id}. 먼저 promote.py canary {args.model_id} --weight 10")
        require(project, args.model_id, state["prod"], "gate", "listening")
        return {**registry.NOTHING_SERVED, "prod": args.model_id, "previous_prod": state["prod"]}

    verify(project, update, "prod", "previous_prod")  # 되돌아갈 모델도 멀쩡해야 한다
    change(project, args, "promoted", update, **_identity(project, args.model_id))


def rollback(project: Project, args: argparse.Namespace) -> None:
    def update(state: dict) -> dict:
        safe = {"canary": None, "canary_weight": 0, "force_target": None}
        if state["canary"]:
            return safe
        if not state["previous_prod"]:
            raise Rejected("되돌릴 것이 없다. 카나리도 직전 prod 도 없다.")
        return {**safe, "prod": state["previous_prod"], "previous_prod": None}

    before = registry.load_state(project)
    change(project, args, "rolled_back", update)
    if before["canary"] and before["previous_prod"]:
        print(f"카나리만 내렸다. prod 도 {before['previous_prod']} (직전 prod)로 되돌리려면 rollback 을 한 번 더 실행한다.")


# --- 사람의 승인 ----------------------------------------------------------------------------


def judge_listening(data: dict, candidate: str, baseline: str, limits: dict) -> dict:
    """eval-ui 결과의 요약. 승인할 수 없으면 Rejected.

    파일에 든 요약은 쓰지 않고 문장별 점수로 다시 센다. 필요한 소리를 모두 재생하고 열화 없이 채점한 평가 문장만 센다.
    """
    if data.get("tool") != "korean-tts-kit eval-ui" or data["demo"]:
        raise Rejected("eval-ui 에서 실제 음성을 듣고 내보낸 JSON 이 아니다.")
    known = load_sentences(DEFAULT_SENTENCES)
    needed = ("hidden_ref", "anchor_low", f"sys:{baseline}", f"sys:{candidate}")

    def counted(rows: list[dict], *keys: str) -> dict[str, dict]:
        usable = (r for r in rows if r["degradation"] == "none" and all(r["played"].get(key) for key in keys))
        return {row["sentence_id"]: row for row in usable if row["sentence_id"] in known}

    heard = [row["scores"] for row in counted(data["mushra"]["rows"], *needed).values()]
    reliable = [s for s in heard if s["hidden_ref"] >= limits["min_hidden_ref"] and s["anchor_low"] <= limits["max_anchor"]]
    guesses = [
        row["correct"] for row in counted(data["turing"]["rows"], "A", "B").values() if row["tts_system_id"] == candidate
    ]
    decided = [guess for guess in guesses if guess is not None]
    if len(heard) < limits["min_mushra"]:
        raise Rejected(f"MUSHRA 로 센 문장이 {len(heard)}개다(기준 {limits['min_mushra']}개). 사람 음성, 3.5 kHz 앵커, "
                       f"두 모델({baseline}, {candidate})을 모두 재생하고 열화 없이 채점한 문장만 센다. "
                       "마지막 문장은 '평가 완료'를 눌러야 저장된다.")
    if len(guesses) < limits["min_turing"]:
        raise Rejected(f"사람 음성과 비교한 튜링 문장이 {len(guesses)}개다(기준 {limits['min_turing']}개): {candidate}")
    if len(reliable) < limits["min_reliable_ratio"] * len(heard):
        raise Rejected(f"신뢰할 수 있게 채점한 문장이 {len(reliable)}/{len(heard)}개뿐이다. 사람 음성은 "
                       f"{limits['min_hidden_ref']}점 이상, 3.5 kHz 앵커는 {limits['max_anchor']}점 이하여야 한다.")
    before, after = (round(sum(s[key] for s in reliable) / len(reliable), 1) for key in needed[2:])
    if after < before - limits["max_mushra_drop"]:
        raise Rejected(f"평균 점수가 prod 보다 낮다: {candidate} {after}점, {baseline} {before}점")
    return {
        "passed": True,
        "baseline": baseline,
        "mushra": {"sentences": len(heard), "reliable": len(reliable), "baseline": before, "candidate": after},
        "turing": {
            "sentences": len(guesses),
            "undecided": len(guesses) - len(decided),
            "accuracy": round(100 * sum(decided) / len(decided), 1) if decided else None,
        },
    }


def approve(project: Project, args: argparse.Namespace) -> None:
    prod = registry.load_state(project)["prod"]
    require(project, args.model_id, prod, "gate")
    try:
        data = json.loads(args.results.read_text(encoding="utf-8"))
        result = judge_listening(data, args.model_id, prod, project.config["approval"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise InputError(f"청취 결과를 읽지 못했다: {args.results} ({type(exc).__name__}: {exc})") from exc
    mushra, turing = result["mushra"], result["turing"]
    print(f"MUSHRA {prod} {mushra['baseline']}점 → {args.model_id} {mushra['candidate']}점 (신뢰 {mushra['reliable']}/{mushra['sentences']}문장)")
    print(f"튜링   사람 음성을 맞힌 비율 {turing['accuracy']}% ({turing['sentences']}문장, 구분 불가 {turing['undecided']}). 50% 면 구분하지 못한 것이다")
    if args.dry_run:
        return
    result.update(at=registry.now(), results_sha256=registry.sha256(args.results))
    registry.record_evaluation(project, args.model_id, listening=result)
    registry.log_event(project, "approved", model_id=args.model_id, baseline=prod, **_identity(project, args.model_id))
    print(f"승인을 기록했다. 서비스는 그대로다. 다음: promote.py promote {args.model_id}")


# --- 보기 ----------------------------------------------------------------------------------


def summarize_requests(project: Project) -> dict[str, dict]:
    """data/gateway/requests.jsonl 집계: 모델별 요청 수·실패 수·p95(초).

    promote.py status 와 GET /api/serving 이 함께 쓴다."""
    seen: dict[str, list[dict]] = {}
    if project.request_log.exists():
        for line in project.request_log.read_text(encoding="utf-8").splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and isinstance(entry.get("model"), str):
                seen.setdefault(entry["model"], []).append(entry)
    summary: dict[str, dict] = {}
    for model, requests in seen.items():
        answered = [r["elapsed_sec"] for r in requests if r.get("ok")]
        summary[model] = {
            "count": len(requests),
            "failed": len(requests) - len(answered),
            "p95_sec": round(p95(answered), 3) if answered else None,
        }
    return summary


def status(project: Project, args: argparse.Namespace) -> None:
    print(describe(registry.load_state(project)))
    summary = summarize_requests(project)
    print("\n| 모델 | 상태 | 데이터 | 자동 평가 | 승인 | 요청 | 실패 | p95 |")
    print("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for model in registry.manifests(project):
        gate = model["eval_summary"].get("gate")
        requests = summary.get(model["model_id"], {"count": 0, "failed": 0, "p95_sec": None})
        cells = [
            model["model_id"],
            model["status"],
            model["dataset_version"] or "-",
            "-" if not gate else "통과" if gate["passed"] else "탈락",
            "있음" if model["eval_summary"].get("listening") else "-",
            str(requests["count"]),
            str(requests["failed"]),
            f"{requests['p95_sec']:.1f}초" if requests["p95_sec"] is not None else "-",
        ]
        print("| " + " | ".join(cells) + " |")
    print("\n최근 기록")
    for event in registry.events(project)[-5:]:
        print(event["at"], event["event"], event.get("model_id") or describe(event), event.get("reason", ""))


def main(argv: list[str] | None = None) -> int:
    parser = registry.make_parser(__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    def command(run: Callable[[Project, argparse.Namespace], None], help: str) -> argparse.ArgumentParser:
        added = commands.add_parser(run.__name__, help=help)
        added.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS, help="검사만 하고 바꾸지 않는다")
        added.set_defaults(run=run)
        return added

    add = command(register, "가중치를 레지스트리에 등록한다")
    add.add_argument("model_id")
    add.add_argument("--style-weights", dest="gpt", metavar="FILE", type=Path, help="말투 가중치 (.ckpt). --model-profile 로 사전 학습 모델을 고르면 생략한다")
    add.add_argument("--voice-weights", dest="sovits", metavar="FILE", type=Path, help="음색 가중치 (.pth). --style-weights 와 함께 주거나 둘 다 생략한다")
    for old in ("--gpt", "--sovits"):  # 옛 이름. 계속 받지만 도움말에는 적지 않는다
        add.add_argument(old, type=Path, help=argparse.SUPPRESS)
    add.add_argument("--verbose", action="store_true", help="문제를 찾을 때 쓴다. 없는 파일의 내부 이름과 경로까지 보인다")
    add.add_argument("--model-profile", metavar="PROFILE",
                     help=f"사전 학습 모델 프로필 ({', '.join(pretrained_models.public_names())}). 가중치를 생략하면 이 프로필의 가중치를 쓴다")
    add.add_argument("--mode", choices=pretrained_models.MODES,
                     help="추론 경로 기록 (기본: dataset-version 이 있으면 finetune, 없으면 zero-shot)")
    add.add_argument("--parent", metavar="MODEL_ID", help="이 가중치가 나온 모델 (매니페스트의 parent_model_id)")
    add.add_argument("--dataset-version", metavar="NAME", help="학습한 스냅샷 이름. 예: dataset-v20261223")
    add.add_argument("--prod", action="store_true", help="바로 prod 로 쓴다. prod 가 아직 없을 때만 된다")
    send = command(canary, "자동 평가를 통과한 모델을 카나리로 내보낸다")
    send.add_argument("model_id")
    send.add_argument("--weight", type=int, choices=STEPS, required=True, help="새 모델로 보낼 트래픽의 %%")
    command(force, "비중과 상관없이 한쪽으로 보낸다").add_argument("target", choices=("primary", "canary", "none"))
    accept = command(approve, "사람이 듣고 채점한 결과로 승인한다")
    accept.add_argument("model_id")
    accept.add_argument("--results", type=Path, required=True, help="eval-ui 가 내보낸 JSON")
    command(promote, "승인된 카나리를 prod 로 바꾼다").add_argument("model_id")
    command(rollback, "카나리를 내리거나 직전 prod 로 되돌린다")
    command(status, "지금 상태와 요청 통계를 본다")
    args = parser.parse_args(argv)
    return registry.run(args.run, args)


if __name__ == "__main__":
    sys.exit(main())
