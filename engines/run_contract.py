#!/usr/bin/env python3
"""어느 엔진으로 학습했든 실행 기록이 반드시 내보내는 공통 항목(Core). 표준 라이브러리만 쓴다.

  run_id            실행 이름. data/runs/ 의 폴더 이름이다
  dataset_id        학습한 데이터 스냅샷
  status            running, failed, registered, unknown
  failure_reason    실패했을 때만 {code, message, stage, title, action}. 아니면 null
  parent_run_id     어느 실행의 조건에서 출발했는지. 없으면 null
  options_snapshot  실제로 쓴 학습 옵션 전부. 이 계약이 생기기 전의 기록이면 null

엔진마다 다른 것은 options_snapshot 의 내용뿐이고, 그 뜻은 어댑터의 options_schema 가 설명한다.
"""

from __future__ import annotations

from typing import Any

CORE_FIELDS = ("run_id", "dataset_id", "status", "failure_reason", "parent_run_id", "options_snapshot")
STATUSES = ("running", "failed", "registered")

# code: (제목, 다음에 할 일). 화면은 코드를 해석하지 않고 이 글을 그대로 보인다
FAILURES = {
    "out_of_memory": ("GPU 메모리 부족", "GPU를 쓰는 다른 작업을 끄고, 배치 크기가 1보다 크면 줄여서 다시 학습하세요."),
    "timeout": ("제한 시간 초과", "학습 횟수를 줄이거나, 설정의 제한 시간을 늘려서 다시 학습하세요."),
    "step_failed": ("학습 단계 오류", "실행 기록의 마지막 줄에서 원인을 확인하세요."),
    "output_missing": ("학습 결과 누락", "디스크 여유와 빠진 녹음을 확인한 뒤 다시 학습하세요."),
    "memory_not_released": ("GPU 메모리가 비지 않음", "GPU를 쓰는 다른 작업을 끈 뒤 다시 학습하세요."),
    "trial_failed": ("시험 합성 실패", "참조 음성을 확인하고 학습 조건을 비교해 보세요."),
    "stopped": ("중간에 멈춤", "직접 멈춘 것이라면 준비됐을 때 다시 학습하세요."),
    "internal": ("예상하지 못한 오류", "실행 기록에서 원인을 확인하세요."),
    "unclassified": ("원인이 분류되지 않은 실패", "이 화면이 생기기 전의 기록입니다. 아래 메시지와 실행 기록을 확인하세요."),
}


def failure(code: str, message: str, stage: str | None) -> dict[str, Any]:
    """job.json 에 적는 모양. 제목과 할 일은 읽을 때 붙인다."""
    if code not in FAILURES:
        raise ValueError(f"모르는 실패 코드다: {code}")
    return {"code": code, "message": message, "stage": stage}


def core(run_id: str, job: dict[str, Any]) -> dict[str, Any]:
    """job.json 을 공통 항목으로 바꾼다. 예전 기록과 깨진 값도 받는다. 모르는 것은 추측하지 않고 null 로 둔다."""
    status = job.get("status") if job.get("status") in STATUSES else "unknown"
    reason = None
    if status == "failed":
        found = job.get("failure_reason") if isinstance(job.get("failure_reason"), dict) else {}
        code = found.get("code") if found.get("code") in FAILURES else "unclassified"
        title, action = FAILURES[code]
        reason = {
            "code": code, "message": str(found.get("message") or job.get("error") or "이유가 기록되지 않았습니다."),
            "stage": found.get("stage"), "title": title, "action": action,
        }
    options = job.get("options_snapshot")
    return {
        "run_id": run_id, "dataset_id": job.get("dataset_version"), "status": status, "failure_reason": reason,
        "parent_run_id": job.get("parent_run_id"), "options_snapshot": options if isinstance(options, dict) else None,
    }
