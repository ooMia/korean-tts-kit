#!/usr/bin/env python3
"""지금 어디까지 왔고 다음에 무엇을 하면 되는지 한 가지로 정한다. studio_api.py 가 GET /api/studio 의 guide 로 내보낸다.

간편 모드와 심화 워크벤치가 같은 안내를 보여 주도록 판단을 서버 한 곳에 둔다. 파일과 잠금만 읽고 아무것도 바꾸지 않는다.

  steps    녹음 → 학습 → 자동 평가 → 듣고 승인 → 사용. state 는 done, now, problem, todo
  title    지금 상태 한 줄
  detail   이유와 덧붙일 말
  progress {done, total} 또는 null
  action   할 일 하나. {label, href} 이면 옮겨 가고, {label, post} 이면 그 주소로 POST 한다. 기다리면 되면 null
  more     도움이 되는 다른 길 하나(없으면 null)
"""

from __future__ import annotations

import json
from urllib.parse import quote

import attempts
import compare_epochs
import engine
import promote
import registry

STEPS = (("record", "녹음"), ("train", "학습"), ("evaluate", "자동 평가"), ("listen", "듣고 승인"), ("use", "사용"))
PROBE_WORK = {"zero-shot": "사전 학습 모델을 등록하는 중입니다", "compare": "에포크를 비교하는 중입니다",
              "scripts": "학습 녹음을 대본과 대조하는 중입니다"}


def _steps(at: str, state: str) -> list[dict]:
    ids = [step for step, _ in STEPS]
    where = ids.index(at)
    return [
        {"id": step, "label": label, "state": "done" if index < where else state if index == where else "todo"}
        for index, (step, label) in enumerate(STEPS)
    ]


def _guide(at: str, state: str, title: str, detail: str = "", *, action: dict | None = None, more: dict | None = None,
           progress: dict | None = None, model: str | None = None) -> dict:
    return {"step": at, "state": state, "steps": _steps(at, state), "title": title, "detail": detail,
            "progress": progress, "action": action, "more": more, "model": model}


def _workbench(tab: str, **query: str) -> str:
    return "/workbench/?tab=" + tab + "".join(f"&{key}={quote(value)}" for key, value in query.items())


def _model_post(model: str, what: str) -> str:
    return f"/api/models/{quote(model)}/{what}"


def _last_run(project) -> dict | None:
    """가장 나중에 시작한 학습의 job.json."""
    found = []
    for path in (project.data / "runs").glob("*/job.json"):
        try:
            job = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(job, dict) and isinstance(job.get("started_at"), str):
            found.append(job)
    return max(found, key=lambda job: (job["started_at"], str(job.get("model_id"))), default=None)


def _evaluating(attempt: dict) -> dict:
    model, done, total = attempt["model_id"], attempt["done"], attempt["total"]
    title = {
        "speak": "자동 평가: 평가 문장을 읽게 하는 중입니다", "transcribe": "자동 평가: 읽은 소리를 받아쓰는 중입니다",
    }.get(attempt["phase"], "자동 평가를 진행하는 중입니다")
    detail = {
        "speak": "지금 쓰는 모델과 새 모델이 같은 30문장씩 읽습니다. 이 동안 합성은 쉽니다.",
        "transcribe": "CPU 로 하므로 시간이 걸립니다. 합성은 이미 다시 쓸 수 있습니다. 처음에는 받아쓰기 모델도 내려받습니다.",
    }.get(attempt["phase"], "")
    return _guide("evaluate", "now", title, detail, progress={"done": done, "total": total} if total else None, model=model)


def _working(work: dict | None, run: dict | None, attempt: dict | None) -> dict:
    """돌고 있는 작업. 화면에서 시작했으면 work 가 있고, 명령으로 시작했으면 없다."""
    if attempt and attempt["state"] == "running":
        return _evaluating(attempt)
    if work and work["kind"] in PROBE_WORK:
        return _guide("evaluate" if work["kind"] == "compare" else "train", "now", PROBE_WORK[work["kind"]], _work_problem(work),
                      more={"label": "비교 보기", "href": "/workbench/?tab=training"} if work["kind"] == "compare" else None)
    if work and work["kind"] == "evaluate":
        return _guide("evaluate", "now", "자동 평가를 준비하는 중입니다", "GPU 가 비기를 기다립니다.")
    now = (run or {}).get("now") or {}
    if run and run.get("status") == "running" and now.get("label") and (not work or run["started_at"] >= work["started_at"]):
        return _guide(
            "train", "now", f"학습 중입니다: {now['label']} ({now['number']}/{now['total']} 단계)",
            "끝나면 자동 평가까지 이어서 합니다. 컨테이너를 끄지 마세요. 이 동안 합성은 쉽니다.",
            progress={"done": now["number"] - 1, "total": now["total"]}, model=run.get("model_id"),
        )
    return _guide("train", "now", "학습을 준비하는 중입니다", "녹음을 검사하고 학습할 데이터를 만듭니다.")


def _plain(text: str) -> str:
    """판정 이유에 적힌 용어를 간편 모드의 말로 바꾼다."""
    for term, word in (("CER 이", "받아쓰기 오류율이"), ("RTF 가", "합성 시간/소리 길이가"), ("p95 가", "p95(느린 쪽 5%)가"), ("prod 보다", "지금 쓰는 모델보다")):
        text = text.replace(term, word)
    return text


def _work_problem(work: dict | None) -> str:
    """작업이 남긴 마지막 말. 사용자에게 보일 이유가 다른 곳에 없을 때만 쓴다."""
    lines = [line for line in (work or {}).get("lines", []) if line.strip()]
    return lines[-1] if lines else ""


def _unfinished(model: str, attempt: dict | None, work: dict | None) -> dict:
    """판정이 없는 모델."""
    again = {"label": "자동 평가 다시", "post": _model_post(model, "evaluate")}
    if attempt is None:
        if work and work["kind"] == "evaluate" and work["code"] and not work["stopped"]:
            return _guide("evaluate", "problem", "자동 평가를 시작하지 못했습니다", _work_problem(work), action=again, model=model)
        return _guide("evaluate", "now", "학습한 모델을 자동 평가할 차례입니다", f"{model} 을 지금 쓰는 모델과 같은 문장으로 비교합니다.",
                      action={**again, "label": "자동 평가 시작"}, model=model)
    phase = attempts.PHASES[attempt["phase"]]
    if attempt["state"] == "interrupted":
        return _guide("evaluate", "problem", f"자동 평가가 {phase} 단계에서 갑자기 끝났습니다",
                      "컨테이너가 꺼졌거나 메모리가 모자랐을 수 있습니다. 학습한 모델은 그대로 있으니 평가만 다시 하면 됩니다.", action=again, model=model)
    if attempt["state"] == "stopped":
        return _guide("evaluate", "problem", "자동 평가를 멈췄습니다", "학습한 모델은 그대로 있습니다. 평가만 다시 하면 됩니다.", action=again, model=model)
    detail = " ".join(text for text in (attempt.get("message"), attempt.get("action")) if text)
    return _guide("evaluate", "problem", "자동 평가를 끝내지 못했습니다", detail, action=again, model=model)


def _candidate(project, model: dict, state: dict, work: dict | None) -> dict:
    """지금 쓰는 모델보다 나중에 학습한 모델 하나."""
    name, gate = model["id"], model["gate"]
    attempt = attempts.last(project, name)
    unfinished = attempt and attempt["state"] in ("blocked", "interrupted", "stopped")
    if not gate or (unfinished and attempt["started_at"] > (gate.get("at") or "")):
        return _unfinished(name, attempt if unfinished else None, work)
    again = {"label": "자동 평가 다시", "post": _model_post(name, "evaluate")}
    if model["recheck"]:
        return _guide("evaluate", "problem", "자동 평가를 다시 해야 합니다", model["recheck"], action=again, model=name)
    if not gate["passed"]:
        run = model.get("run")
        label = "에포크 비교 결과 보기" if run and compare_epochs.load(project, run) else "다른 에포크와 비교하기"
        compare = {"label": label, "href": _workbench("training", run=run)} if run else None
        return _guide("evaluate", "problem", "자동 평가에서 탈락했습니다", _plain(" / ".join((gate.get("reasons") or [])[:3])),
                      action={"label": "원인과 해결 방법 보기", "href": _workbench("eval", model=name)}, more=compare or again, model=name)
    if model["approved"]:
        return _guide("use", "now", "승인까지 끝났습니다. 이제 이 모델을 쓸 수 있습니다", name,
                      action={"label": "이 모델 쓰기", "post": _model_post(name, "promote")}, model=name)
    refused = model.get("listening_refused")
    return _guide(
        "listen", "problem" if refused else "now",
        "듣기 평가가 승인되지 않았습니다" if refused else "자동 평가를 통과했습니다. 이제 듣고 승인할 차례입니다",
        _plain(refused or "") or "사람 음성, 지금 모델, 새 모델을 30문장씩 두 가지 방법으로 비교해 듣습니다. 끝날 때까지 평가 창을 닫지 마세요.",
        action={"label": "다시 듣고 승인" if refused else "듣고 승인", "href": f"/eval/?model={quote(name)}"}, model=name,
    )


def build(project, status: dict) -> dict:
    work, run = status["work"], _last_run(project)
    models = {model["id"]: model for model in status["models"]}  # 나중에 만든 것이 앞이다
    prod = models.get(status["serving"]["prod"])
    evaluating = attempts.running(project)
    if (work and work["running"]) or evaluating or engine.pause_requested(project):
        found = [attempts.last(project, name, evaluating) for name in models] if evaluating else []
        return _working(work if work and work["running"] else None, run, next((item for item in found if item and item["state"] == "running"), None))

    since = prod["created_at"] if prod and prod["trained"] else ""
    waiting = next((m for m in status["models"] if m["trained"] and m["status"] in ("staging", "canary") and m["created_at"] >= since
                    and m["id"] != status["serving"]["prod"]), None)
    newest = waiting["created_at"] if waiting else since
    retry = {"label": "학습 다시 시작", "post": "/api/train"}
    if work and work["kind"] == "train" and work["code"] and not (waiting and waiting["created_at"] >= work["started_at"]):
        if work["stopped"]:
            return _guide("train", "problem", "학습을 멈췄습니다", "다시 시작하면 처음부터 학습합니다.", action=None if status["missing"] else retry)
        reason = run["error"] if run and run.get("error") and run["started_at"] >= work["started_at"] else _work_problem(work)
        return _guide("train", "problem", "학습을 끝내지 못했습니다", reason, action=None if status["missing"] else retry)
    if run and run["started_at"] > newest and run.get("status") in ("running", "failed"):
        gone = run["status"] == "running"
        return _guide("train", "problem", "학습이 도중에 끊겼습니다" if gone else "지난 학습이 끝까지 가지 못했습니다",
                      "컨테이너가 꺼졌을 수 있습니다. 녹음은 그대로 있습니다." if gone else run.get("error") or "", action=None if status["missing"] else retry)
    if waiting:
        return _candidate(project, waiting, status["serving"], work)
    if prod and prod["trained"]:
        return _guide("use", "done", "학습한 목소리를 쓰고 있습니다", "더 녹음하고 다시 학습하면 새 모델을 비교해 볼 수 있습니다.",
                      action={"label": "말하기로 가기", "href": "/#speak"}, model=prod["id"])
    if status["missing"]:
        kind = next(kind for kind in ("ref", "eval", "train") if status["recordings"][kind]["done"] < (
            status["minimum"] if kind == "train" else status["recordings"][kind]["total"]))
        name = {"ref": "참조 음성", "eval": "평가 문장", "train": "학습 문장"}[kind]
        return _guide("record", "now", f"먼저 {name}을 녹음하세요", "더 녹음할 것: " + ", ".join(status["missing"]),
                      action={"label": f"{name} 녹음하기", "href": f"/recorder/?set={kind}"})
    if status.get("reference_problem"):
        return _guide("record", "problem", "학습하기 전에 참조 음성을 바꿔야 합니다", status["reference_problem"],
                      action={"label": "참조 음성 다시 녹음하기", "href": "/recorder/?set=ref"},
                      more={"label": "학습 녹음에서 고르기", "href": "/recorder/?set=train"})
    return _guide("train", "now", "녹음이 준비됐습니다. 학습을 시작할 수 있습니다", "학습이 끝나면 자동 평가까지 이어서 합니다.",
                  action={"label": "학습 시작", "post": "/api/train"})


def recheck_reason(project, model: dict, prod: str | None) -> str | None:
    """이미 한 자동 평가가 지금은 맞지 않는 이유. promote.require 가 승인을 거절할 조건과 같다."""
    gate = model["eval_summary"].get("gate")
    if not gate or model["status"] not in ("staging", "canary"):
        return None
    if gate["baseline"] != prod:
        return f"평가할 때와 지금 쓰는 모델이 다릅니다(그때 {gate['baseline']}, 지금 {prod})."
    if gate["passed"] and promote.reference_stale_reason(project, model["model_id"], gate):
        return "평가한 뒤에 참조 음성이 바뀌었거나 읽을 수 없게 됐습니다."
    return None


def checkpoint_run(project, model: dict) -> str | None:
    """이 모델을 학습한 실행 가운데 중간 가중치를 남긴 것."""
    run = ((model.get("config") or {}).get("rewind") or {}).get("run_id") or model["model_id"]
    return run if (project.data / "runs" / run / "checkpoints" / "index.json").is_file() else None


def listening_path(project, model_id: str):
    return project.data / "evals" / f"{model_id}.listening.json"


def remember_refusal(project, model_id: str, gate_at: str, reason: str | None) -> None:
    """청취 결과가 승인되지 않은 이유. 화면을 옮겨도 다음 할 일이 보이게 남긴다. 승인되면 지운다."""
    path = listening_path(project, model_id)
    if reason is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    registry.write_json(path, {"gate_at": gate_at, "reason": reason, "at": registry.now()})


def refusal(project, model: dict) -> str | None:
    gate = model["eval_summary"].get("gate") or {}
    try:
        found = json.loads(listening_path(project, model["model_id"]).read_text(encoding="utf-8"))
        return found["reason"] if found["gate_at"] == gate.get("at") else None
    except (OSError, ValueError, KeyError, TypeError):
        return None
