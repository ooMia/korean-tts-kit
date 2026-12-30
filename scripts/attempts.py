#!/usr/bin/env python3
"""자동 평가가 지금 어디까지 왔고 어떻게 끝났는지를 남긴다. scripts/ 의 다른 스크립트가 함께 쓰고 혼자 실행하지는 않는다.

data/evals/<model_id>.json   모델마다 마지막 시도 하나

판정(통과, 탈락)은 지금처럼 manifest.json 과 gate.json 에 있다. 여기에는 판정까지 가지 못한 이유도 남는다. 받아쓰기
모델을 내려받지 못했거나, 기준 모델이 문장을 읽지 못했거나, 메모리가 모자라 강제로 끝난 경우다. 이 기록이 없으면
화면은 평가하다 실패한 모델을 아직 평가하지 않은 모델과 구분하지 못한다.
"""

from __future__ import annotations

import contextlib
import json
import traceback
from collections.abc import Iterator
from pathlib import Path

import registry
from registry import Lock, Project, Rejected, Stop

LOCK = "evaluate"
PHASES = {"prepare": "준비", "speak": "소리 만들기", "transcribe": "받아쓰기", "judge": "판정"}


class Unfinished(Rejected):
    """평가를 끝내지 못했다. action 은 사용자가 할 일 한 가지다."""

    def __init__(self, message: str, action: str) -> None:
        super().__init__(f"{message} {action}")
        self.message, self.action = message, action


def path_of(project: Project, model_id: str) -> Path:
    project.model(model_id)  # 이름의 형식을 확인한다
    return project.data / "evals" / f"{model_id}.json"


class Attempt:
    def __init__(self, project: Project, model_id: str) -> None:
        self.path = path_of(project, model_id)
        self.judged = False  # 통과든 탈락이든 판정이 manifest 에 적혔는지
        self.state = {
            "model_id": model_id, "state": "running", "phase": "prepare", "done": 0, "total": 0,
            "started_at": registry.now(), "at": registry.now(), "message": None, "action": None,
        }

    def save(self, **changes: object) -> None:
        self.state.update(changes, at=registry.now())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        registry.write_json(self.path, self.state)

    def progress(self, phase: str, done: int = 0, total: int = 0) -> None:
        self.save(phase=phase, done=done, total=total)


@contextlib.contextmanager
def recorded(project: Project, model_id: str) -> Iterator[Attempt]:
    """이 안에서 일어난 일은 어떻게 끝나든 기록으로 남는다. 강제로 끝나면 잠금이 풀린 것으로 알 수 있다."""
    with Lock(project, LOCK).hold(5, "다른 자동 평가가 이미 진행 중이다. 끝난 뒤에 다시 한다."):
        attempt = Attempt(project, model_id)
        attempt.save()
        try:
            yield attempt
        except Stop as exc:
            if attempt.judged:
                attempt.save(state="judged")
            else:
                place = project.root.resolve()
                message = registry.hide_places(getattr(exc, "message", str(exc)), place, project.sovits_root)
                attempt.save(state="blocked", message=message, action=getattr(exc, "action", None))
            raise
        except Exception as exc:  # 예상하지 못한 오류. 자세한 기록은 파일에 두고 화면에는 한 줄만 보인다
            detail = attempt.path.with_suffix(".error.log")
            detail.write_text(traceback.format_exc(), encoding="utf-8")
            shown = detail.relative_to(project.root).as_posix()
            found = Unfinished(
                f"{PHASES[attempt.state['phase']]} 단계에서 예상하지 못한 오류가 났다({type(exc).__name__}). 자세한 기록: {shown}",
                "자동 평가를 다시 해 보고, 같은 오류가 나면 이 기록을 확인한다.",
            )
            attempt.save(state="blocked", message=found.message, action=found.action)
            raise found from exc
        except BaseException:
            attempt.save(state="stopped")
            raise
        attempt.save(state="judged")


def running(project: Project) -> bool:
    """어느 프로세스에서든 자동 평가가 돌고 있는지."""
    lock = Lock(project, LOCK)
    if lock.acquire():
        lock.release()
        return False
    return True


def last(project: Project, model_id: str, alive: bool | None = None) -> dict | None:
    """마지막 시도. 돌고 있다고 적혀 있는데 도는 프로세스가 없으면 state 가 interrupted 다."""
    try:
        found = json.loads(path_of(project, model_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(found, dict) or found.get("phase") not in PHASES:
        return None
    if found.get("state") == "running" and not (running(project) if alive is None else alive):
        found["state"] = "interrupted"
    return found
