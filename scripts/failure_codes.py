#!/usr/bin/env python3
"""TTS 실패 → 회귀 상태 그래프의 순수 분류기·우선순위·루프 차단기 계산.

이 모듈은 I/O 가 없다. 파일을 읽거나 쓰지 않고, **`reasons` 한국어 문자열을 읽지 않는다.**
실패 코드는 `gate_check.py` / `engine.py` 가 조건을 판정하는 그 자리에서 만든 구조화 레코드
(`{"sentence": ..., "code": ..., "detail": {...}}`)로만 분류한다. 문자열 매핑은 오프라인
마이그레이션 도구 `gate_migrate.py` 한 곳에만 있다.

계약(설계 정본 `drafts/tts-failure-state-graph-spec.md` §3·§5·§8.2):
  failure_codes[] 객체는 정확히 8필드다 —
  {code, severity, scope, evidence, disambiguation_probe, target_node, fallback_node, route_params}
"""

from __future__ import annotations

import copy
import hashlib
import json
import re

SCHEMA_VERSION = 2

# --- 노드 -----------------------------------------------------------------------------------

N0_MIC = "N0_MIC"
N0_ENGINE = "N0_ENGINE"
N1_REF = "N1_REF"
N2_DATASET = "N2_DATASET"
N3_TRAIN = "N3_TRAIN"
N3_CKPT = "N3_CKPT"
N4_EVAL = "N4_EVAL"
N5_CANARY = "N5_CANARY"
PROD = "PROD"
HOLD_BLOCKED = "HOLD_BLOCKED"

NODES = (N0_MIC, N0_ENGINE, N1_REF, N2_DATASET, N3_TRAIN, N3_CKPT, N4_EVAL, N5_CANARY, PROD, HOLD_BLOCKED)
NODE_ORDER = {node: index for index, node in enumerate((N0_ENGINE, N0_MIC, N1_REF, N2_DATASET, N3_CKPT, N3_TRAIN, N4_EVAL, N5_CANARY))}
NODE_TAB = {
    N0_ENGINE: "engine", N0_MIC: "engine",
    N1_REF: "dataset", N2_DATASET: "dataset",
    N3_CKPT: "training", N3_TRAIN: "training",
    N4_EVAL: "eval", N5_CANARY: "eval",
}
NODE_LABEL = {
    N0_ENGINE: "① Engine Console (엔진·가중치)",
    N0_MIC: "① Engine Console / 간편 녹음기 (마이크·방)",
    N1_REF: "② Voice Spec & QC (참조 음성)",
    N2_DATASET: "② Voice Spec & Dataset QC (학습 데이터)",
    N3_CKPT: "③ Training (이전 체크포인트 되감기)",
    N3_TRAIN: "③ Training (재학습)",
    N4_EVAL: "④ Eval & Canary (자동 평가 재실행)",
    N5_CANARY: "④ Eval & Canary (카나리·청취 승인)",
    PROD: "서빙 (PROD)",
    HOLD_BLOCKED: "수동 진단 (HOLD_BLOCKED)",
}

SEVERITIES = ("blocker", "fail", "warn", "info")
SEVERITY_RANK = {name: index for index, name in enumerate(SEVERITIES)}

_OBJECT_KEYS = ("code", "severity", "scope", "evidence", "disambiguation_probe", "target_node", "fallback_node", "route_params")

# --- 프로브 비용 ------------------------------------------------------------------------------

_PROBE_P0 = {
    "probe_id": "P0_SAVED_WAV",
    "required": True,
    "cost": {"gpu": False, "est_sec": 1, "human": False},
    "question": "기준(base)의 같은 문장도 무음/비정상인가?",
}
_PROBE_P3 = {
    "probe_id": "P3_REF_QC",
    "required": True,
    "cost": {"gpu": False, "est_sec": 2, "human": False},
    "question": "현재 참조 음성의 QC 11항목이 불량인가?",
}
_PROBE_P5 = {
    "probe_id": "P5_TRANSCRIPT_AUDIT",
    "required": True,
    "cost": {"gpu": False, "est_sec": 60, "human": True},
    "question": "받아쓰기 오류가 대본·낭독 표기(reading)와 어긋나는가?",
}
_PROBE_P7 = {
    "probe_id": "P7_LATENCY_DECOMP",
    "required": True,
    "cost": {"gpu": False, "est_sec": 1, "human": False},
    "question": "콜드스타트(게이트웨이만 느림)인가, 일관 지연인가?",
}
_PROBE_P8 = {
    "probe_id": "P8_LISTENING_TAG",
    "required": False,
    "cost": {"gpu": False, "est_sec": 0, "human": True},
    "question": "사람 청취 태그가 원인을 가리키는가?",
}

# --- 코드별 라우팅 표 (§3.4) -----------------------------------------------------------------

# spec: severity, target, fallback, probe(위 프로브 + branches), next_action
def _probe(meta: dict, branches: list[dict]) -> dict:
    return {**copy.deepcopy(meta), "branches": copy.deepcopy(branches)}


_ROUTE_TABLE: dict[str, dict] = {
    "SILENT_OUTPUT": {
        "severity": "fail", "target": N3_CKPT, "fallback": N3_TRAIN, "next_action": "probe",
        "probe": _probe(_PROBE_P0, [
            {"when": "base_silent_or_missing", "target_node": N1_REF, "fallback_node": N0_ENGINE,
             "route_params": {"probe_id": "P1_BASE_REPRO", "next_action": "probe"}},
            {"when": "base_missing", "target_node": N0_ENGINE, "fallback_node": N1_REF,
             "route_params": {"probe_id": "P1_BASE_REPRO", "next_action": "probe"}},
            {"when": "base_normal", "target_node": N3_CKPT, "fallback_node": N3_TRAIN,
             "route_params": {"probe_id": "P2_CKPT_PREVIEW", "next_action": "probe"}},
        ]),
    },
    "CLIPPING": {
        "severity": "fail", "target": N3_CKPT, "fallback": N3_TRAIN, "next_action": "probe",
        "probe": _probe(_PROBE_P0, [
            {"when": "base_clipped_or_missing", "target_node": N1_REF, "fallback_node": N0_ENGINE,
             "route_params": {"probe_id": "P1_BASE_REPRO", "next_action": "probe"}},
            {"when": "base_normal", "target_node": N3_CKPT, "fallback_node": N3_TRAIN,
             "route_params": {"probe_id": "P2_CKPT_PREVIEW", "next_action": "probe"}},
        ]),
    },
    "CLARITY_DROP": {
        "severity": "fail", "target": N1_REF, "fallback": N2_DATASET, "next_action": "probe",
        "probe": _probe(_PROBE_P3, [
            {"when": "ref_quality_fail", "target_node": N1_REF, "fallback_node": N2_DATASET,
             "route_params": {"probe_id": "P4_BASE_NEWREF", "next_action": "probe"}},
            {"when": "ref_quality_ok", "target_node": N3_CKPT, "fallback_node": N3_TRAIN,
             "route_params": {"probe_id": "P4_BASE_NEWREF", "next_action": "probe"}},
        ]),
    },
    "BANDWIDTH_LOW": {
        "severity": "fail", "target": N1_REF, "fallback": N2_DATASET, "next_action": "probe",
        "probe": _probe(_PROBE_P3, [
            {"when": "ref_quality_fail", "target_node": N1_REF, "fallback_node": N2_DATASET,
             "route_params": {"probe_id": "P4_BASE_NEWREF", "next_action": "probe"}},
            {"when": "ref_quality_ok", "target_node": N2_DATASET, "fallback_node": N0_MIC,
             "route_params": {"probe_id": "P4_BASE_NEWREF", "next_action": "probe"}},
        ]),
    },
    "LOUDNESS_DRIFT": {
        "severity": "fail", "target": N1_REF, "fallback": N0_MIC, "next_action": "probe",
        "probe": _probe(_PROBE_P3, [
            {"when": "ref_quality_fail", "target_node": N1_REF, "fallback_node": N0_MIC,
             "route_params": {"probe_id": "P4_BASE_NEWREF", "next_action": "probe"}},
            {"when": "ref_quality_ok", "target_node": N2_DATASET, "fallback_node": N0_MIC,
             "route_params": {"probe_id": "P4_BASE_NEWREF", "next_action": "probe"}},
        ]),
    },
    "REF_STALE": {
        "severity": "fail", "target": N1_REF, "fallback": N4_EVAL, "probe": None, "next_action": "re_evaluate",
    },
    "CER_REGRESSION": {
        "severity": "fail", "target": N2_DATASET, "fallback": N3_TRAIN, "next_action": "probe",
        "probe": _probe(_PROBE_P5, [
            {"when": "transcript_bad", "target_node": N2_DATASET, "fallback_node": N0_MIC,
             "route_params": {"probe_id": "P5_TRANSCRIPT_AUDIT", "next_action": "probe"}},
            {"when": "transcript_ok", "target_node": N3_CKPT, "fallback_node": N3_TRAIN,
             "route_params": {"probe_id": "P5_TRANSCRIPT_AUDIT", "next_action": "probe"}},
        ]),
    },
    "TRANSCRIPT_MISMATCH": {
        "severity": "fail", "target": N2_DATASET, "fallback": N0_MIC, "next_action": "probe",
        "probe": _probe(_PROBE_P5, [
            {"when": "transcript_bad", "target_node": N2_DATASET, "fallback_node": N0_MIC,
             "route_params": {"probe_id": "P5_TRANSCRIPT_AUDIT", "next_action": "probe"}},
        ]),
    },
    "LATENCY_P95": {
        "severity": "fail", "target": N0_ENGINE, "fallback": N3_TRAIN, "next_action": "probe",
        "probe": _probe(_PROBE_P7, [
            {"when": "gateway_only", "target_node": N0_ENGINE, "fallback_node": N3_TRAIN,
             "route_params": {"probe_id": "P7_LATENCY_DECOMP", "next_action": "probe"}},
            {"when": "single_outlier", "target_node": N0_ENGINE, "fallback_node": N3_TRAIN,
             "route_params": {"probe_id": "P7_LATENCY_DECOMP", "next_action": "probe"}},
            {"when": "consistent_slow", "target_node": N0_ENGINE, "fallback_node": N3_TRAIN,
             "route_params": {"probe_id": "P7_LATENCY_DECOMP", "next_action": "probe"}},
        ]),
    },
    "RTF_HIGH": {
        "severity": "fail", "target": N0_ENGINE, "fallback": N3_TRAIN, "next_action": "probe",
        "probe": _probe(_PROBE_P7, [
            {"when": "consistent_slow", "target_node": N0_ENGINE, "fallback_node": N3_TRAIN,
             "route_params": {"probe_id": "P7_LATENCY_DECOMP", "next_action": "probe"}},
            {"when": "single_outlier", "target_node": N0_ENGINE, "fallback_node": N3_TRAIN,
             "route_params": {"probe_id": "P7_LATENCY_DECOMP", "next_action": "probe"}},
        ]),
    },
    "ENGINE_ERROR": {
        "severity": "blocker", "target": N0_ENGINE, "fallback": N1_REF, "probe": None, "next_action": "inspect",
    },
    "BASELINE_UNREADABLE": {
        "severity": "blocker", "target": N0_ENGINE, "fallback": N1_REF, "probe": None, "next_action": "inspect",
    },
    "WEIGHTS_CHANGED": {
        "severity": "blocker", "target": N3_TRAIN, "fallback": N0_ENGINE, "probe": None, "next_action": "retrain",
    },
    "PRECONDITION_NO_PROD": {
        "severity": "blocker", "target": N3_TRAIN, "fallback": N4_EVAL, "probe": None, "next_action": "fix",
    },
    "PRECONDITION_REF": {
        "severity": "blocker", "target": N1_REF, "fallback": N0_MIC, "probe": None, "next_action": "record",
    },
    "PRECONDITION_EVAL_RECORDING": {
        "severity": "blocker", "target": N2_DATASET, "fallback": N0_MIC, "probe": None, "next_action": "record",
    },
    "PRECONDITION_TOOL": {
        "severity": "blocker", "target": N0_ENGINE, "fallback": None, "probe": None, "next_action": "install",
    },
    "PRECONDITION_IS_PROD": {
        "severity": "blocker", "target": N4_EVAL, "fallback": None, "probe": None, "next_action": "select_other",
    },
    "PRECONDITION_NO_STAGING": {
        "severity": "blocker", "target": N3_TRAIN, "fallback": N4_EVAL, "probe": None, "next_action": "train",
    },
    "PRECONDITION_UNKNOWN_MODEL": {
        "severity": "blocker", "target": N3_TRAIN, "fallback": None, "probe": None, "next_action": "register",
    },
    "LISTENING_SETUP_FAILED": {
        "severity": "blocker", "target": N4_EVAL, "fallback": N2_DATASET, "probe": None, "next_action": "re_evaluate",
    },
    "GATE_RECORD_INCONSISTENT": {
        "severity": "blocker", "target": N4_EVAL, "fallback": N2_DATASET, "probe": None, "next_action": "re_evaluate",
    },
    "CANARY_STOPPED": {
        "severity": "fail", "target": N4_EVAL, "fallback": N0_ENGINE, "probe": None, "next_action": "re_evaluate",
    },
    "LISTENING_REJECT_SCORE": {
        "severity": "fail", "target": N3_CKPT, "fallback": N3_TRAIN, "next_action": "probe",
        "probe": _probe(_PROBE_P8, [
            {"when": "listening_tag_robotic", "target_node": N1_REF, "fallback_node": N3_TRAIN,
             "route_params": {"probe_id": "P3_REF_QC", "next_action": "probe"}},
            {"when": "listening_tag_flat_prosody", "target_node": N3_CKPT, "fallback_node": N1_REF,
             "route_params": {"probe_id": "P2_CKPT_PREVIEW", "next_action": "probe"}},
            {"when": "listening_tag_none", "target_node": N3_CKPT, "fallback_node": N3_TRAIN,
             "route_params": {"probe_id": "P2_CKPT_PREVIEW", "next_action": "probe"}},
        ]),
    },
    "LISTENING_REJECT_INCOMPLETE": {
        "severity": "fail", "target": N4_EVAL, "fallback": N2_DATASET, "probe": None, "next_action": "listen_again",
    },
    "LISTENING_REJECT_ROBOTIC": {
        "severity": "fail", "target": N1_REF, "fallback": N3_TRAIN, "next_action": "probe",
        "probe": _probe(_PROBE_P3, [
            {"when": "ref_quality_fail", "target_node": N1_REF, "fallback_node": N3_TRAIN,
             "route_params": {"probe_id": "P3_REF_QC", "next_action": "probe"}},
            {"when": "ref_quality_ok", "target_node": N3_CKPT, "fallback_node": N3_TRAIN,
             "route_params": {"probe_id": "P2_CKPT_PREVIEW", "next_action": "probe"}},
        ]),
    },
    "LISTENING_REJECT_FLAT_PROSODY": {
        "severity": "fail", "target": N3_CKPT, "fallback": N1_REF, "next_action": "probe",
        "probe": _probe({
            "probe_id": "P2_CKPT_PREVIEW", "required": False,
            "cost": {"gpu": True, "est_sec": 20, "human": True},
            "question": "이전 체크포인트 쌍이 실패 문장을 정상 합성하는가?",
        }, [
            {"when": "checkpoint_ok", "target_node": N3_CKPT, "fallback_node": N1_REF,
             "route_params": {"probe_id": "P2_CKPT_PREVIEW", "next_action": "probe"}},
            {"when": "all_checkpoints_bad", "target_node": N3_TRAIN, "fallback_node": N1_REF,
             "route_params": {"probe_id": "P2_CKPT_PREVIEW", "next_action": "probe"}},
        ]),
    },
    "LISTENING_REJECT_NOISY": {
        "severity": "fail", "target": N2_DATASET, "fallback": N0_MIC, "probe": None, "next_action": "record",
    },
    "LISTENING_REJECT_TURING": {
        "severity": "fail", "target": N3_TRAIN, "fallback": N1_REF, "probe": None, "next_action": "probe",
    },
    "LATENCY_OBSERVATION": {
        "severity": "info", "target": N0_ENGINE, "fallback": None, "next_action": "inspect",
        "probe": _probe(_PROBE_P7, []),
    },
    "UNCLASSIFIED": {
        "severity": "info", "target": N4_EVAL, "fallback": None, "probe": None, "next_action": "re_evaluate",
    },
}

CODES = tuple(_ROUTE_TABLE)
BLOCKER_CODES = frozenset(code for code, spec in _ROUTE_TABLE.items() if spec["severity"] == "blocker")
METRIC_CODES = {"cer": "CER_REGRESSION", "rtf": "RTF_HIGH", "p95": "LATENCY_P95"}

# --- HOLD_BLOCKED 수동 진단 체크리스트 (§5.4) -------------------------------------------------

_CHECKLISTS: dict[str, list[str]] = {
    "SILENT_OUTPUT": [
        "① base 같은 문장 실측 RMS(P0/P1 결과)를 확인한다",
        "② 참조 QC 11항목: python recorder/scripts/quality_gate_cli.py data/eval/ref.wav --baseline data/studio/voice_baseline.json",
        "③ 학습 job.json 의 단계별 seconds·peak_mib 를 확인한다",
        "④ 학습 데이터 개수·길이 분포(예: 12개)를 확인한다",
        "⑤ GPU 사용량·다른 프로세스를 확인한다",
        "⑥ data/gateway/requests.jsonl 의 실패·지연 패턴을 확인한다",
    ],
    "CLARITY_DROP": [
        "① ref·최근 학습 녹음 QC 원문을 확인한다",
        "② 마이크 설정(AEC/NS/AGC) 실제 적용값을 확인한다",
        "③ 마이크 거리·게인(15~20cm, 피크 −12~−6 dBFS)을 확인한다",
        "④ 새 ref 로 P4 결과를 확인한다",
    ],
    "BANDWIDTH_LOW": [
        "① ref·최근 학습 녹음 QC 원문(3.4kHz 이상 고역 비율)을 확인한다",
        "② 마이크 설정·샘플레이트를 확인한다",
        "③ 새 ref 로 P4 결과를 확인한다",
    ],
    "LOUDNESS_DRIFT": [
        "① ref·최근 학습 녹음 QC 원문(peak·active RMS·volume)을 확인한다",
        "② 마이크 거리·게인(15~20cm, 피크 −12~−6 dBFS)을 확인한다",
        "③ 마이크 설정(AEC/NS/AGC) 실제 적용값을 확인한다",
    ],
    "CER_REGRESSION": [
        "① 오류 상위 문장 목록과 heard/script 를 확인한다",
        "② reading 열 표기(숫자·영어)를 확인한다",
        "③ 같은 문장 사람 녹음도 ASR 이 틀리는지 확인한다",
    ],
    "TRANSCRIPT_MISMATCH": [
        "① 오류 상위 문장 목록과 heard/script 를 확인한다",
        "② reading 열 표기(숫자·영어)를 확인한다",
        "③ 같은 문장 사람 녹음도 ASR 이 틀리는지 확인한다",
    ],
    "LATENCY_P95": [
        "① 게이트 takes 분포를 확인한다",
        "② requests.jsonl 최댓값 항목(at, chars)을 확인한다",
        "③ GPU 점유·다른 프로세스를 확인한다",
        "④ 엔진 콘솔 미리듣기 시간을 확인한다",
        "⑤ p95 표본 수(n=13이면 최댓값)를 확인한다",
    ],
    "RTF_HIGH": [
        "① 게이트 takes 분포를 확인한다",
        "② requests.jsonl 최댓값 항목(at, chars)을 확인한다",
        "③ GPU 점유·다른 프로세스를 확인한다",
        "④ 엔진 콘솔 미리듣기 시간을 확인한다",
    ],
    "ENGINE_ERROR": [
        "① Engine Console /healthz 를 확인한다",
        "② data/engine/<port>.log 마지막 10줄을 확인한다",
        "③ 가중치 파일 해시(verify_weights)를 확인한다",
        "④ GPU 메모리·포트 점유를 확인한다",
        "⑤ 프로세스 상태를 확인한다",
    ],
    "REF_STALE": [
        "① gate.json.reference.sha256 과 data/eval/ref.current.json 을 비교한다",
        "② 참조를 바꿨다면 gate_check.py 로 자동 평가를 다시 돌린다",
    ],
    "LISTENING_REJECT_SCORE": [
        "① 태그별 문장 목록을 확인한다",
        "② MUSHRA 시스템별 점수를 확인한다",
        "③ 튜링 정확도·구분 불가 문장을 확인한다",
        "④ 기준(base)과 후보를 같은 음량으로 들었는지(RMS 음량 맞추기)를 확인한다",
    ],
}


def checklist_for(code: str) -> list[str]:
    """HOLD_BLOCKED 배너에 붙이는 수동 진단 체크리스트."""
    if code in _CHECKLISTS:
        return list(_CHECKLISTS[code])
    if code.startswith("LISTENING_REJECT_"):
        return list(_CHECKLISTS["LISTENING_REJECT_SCORE"])
    if code.startswith("PRECONDITION_"):
        return ["① 자동 평가 전제 조건(prod·참조·평가 녹음·도구·staging)을 확인한다", "② gate_check.py --dry-run 으로 빠진 것을 확인한다"]
    return ["① 최근 게이트 실행 로그와 gate.json 을 확인한다", "② 바뀐 증거(데이터·참조·가중치·설정)가 있는지 확인한다"]


# --- 우선순위 (§8.2) --------------------------------------------------------------------------

def precedence(code: str, scope_kind: str | None = None) -> int:
    """낮을수록 먼저 처방한다. 같은 순위는 sort_failure_codes 의 타이브레이크를 쓴다."""
    if code in BLOCKER_CODES or code.startswith("PRECONDITION_"):
        return 0
    if code == "REF_STALE":
        return 1
    if code in ("SILENT_OUTPUT", "CLIPPING"):
        return 2
    if code in ("TRANSCRIPT_MISMATCH", "CER_REGRESSION"):
        return 3
    if code in ("CLARITY_DROP", "BANDWIDTH_LOW", "LOUDNESS_DRIFT"):
        if scope_kind in ("model", "dataset", "sentence"):
            return 6
        return 4
    if code in ("RTF_HIGH", "LATENCY_P95"):
        return 5
    if code.startswith("LISTENING_REJECT_") or code == "CANARY_STOPPED":
        return 7
    return 8


def _probe_cost(code_obj: dict) -> tuple[int, int]:
    probe = code_obj.get("disambiguation_probe")
    if not isinstance(probe, dict):
        return (1, 0)
    cost = probe.get("cost") if isinstance(probe.get("cost"), dict) else {}
    return (1 if cost.get("gpu") else 0, int(cost.get("est_sec") or 0))


def sort_failure_codes(codes: list[dict]) -> list[dict]:
    """precedence → 프로브 비용(CPU 먼저, est_sec 작은 것) → 노드 정의 순서 → 코드 이름."""
    def key(item: dict):
        code = str(item.get("code") or "")
        scope = item.get("scope") if isinstance(item.get("scope"), dict) else {}
        severity = item.get("severity")
        rank = 8 if severity in ("warn", "info") else precedence(code, scope.get("kind"))
        gpu, est = _probe_cost(item)
        node = item.get("target_node")
        return (rank, gpu, est, NODE_ORDER.get(node, 99), code)

    return sorted(codes, key=key)


def apply_suppression(codes: list[dict], metrics_evaluated: dict | None = None) -> list[dict]:
    """억제 규칙 (§8.2).

    - 합성 실패(metrics_evaluated.cer/rtf/p95 false) → 해당 지표 코드 없음.
    - BASELINE_UNREADABLE → 후보 코드 없음(blocker 만 남긴다).
    - LISTENING_REJECT_INCOMPLETE → 모델 회귀 코드 없음(청취만 다시).
    - REF_STALE → 라우팅은 1만(다른 코드는 '재평가 필요' 보조로 남긴다).
    """
    found = [copy.deepcopy(item) for item in codes if isinstance(item, dict) and item.get("code")]
    if metrics_evaluated:
        for key, code in METRIC_CODES.items():
            if metrics_evaluated.get(key) is False:
                found = [item for item in found if item.get("code") != code]
    names = {item.get("code") for item in found}
    if "BASELINE_UNREADABLE" in names:
        found = [item for item in found if item.get("code") == "BASELINE_UNREADABLE"]
    if "LISTENING_REJECT_INCOMPLETE" in names:
        found = [item for item in found if item.get("code") == "LISTENING_REJECT_INCOMPLETE"]
    return sort_failure_codes(found)


def select_primary(codes: list[dict]) -> tuple[dict | None, list[dict]]:
    """(대표 코드, 보조 코드 목록). REF_STALE 이 있으면 라우팅은 1만 본다."""
    ordered = sort_failure_codes(codes)
    names = {item.get("code") for item in ordered}
    if "REF_STALE" in names:
        primary = next(item for item in ordered if item.get("code") == "REF_STALE")
        secondary = [item for item in ordered if item is not primary]
        return primary, secondary
    actionable = [item for item in ordered if item.get("severity") in ("blocker", "fail")]
    if not actionable:
        return None, ordered
    return actionable[0], actionable[1:] + [item for item in ordered if item.get("severity") in ("warn", "info")]


# --- failure_code 객체 만들기 -----------------------------------------------------------------

def default_route_params(
    code: str,
    *,
    model_id: str,
    gate_baseline: str | None = None,
    dataset_version: str | None = None,
    gate_folder: str | None = None,
    sentences: list[str] | None = None,
    probe_id: str | None = None,
    next_action: str | None = None,
) -> dict:
    params: dict = {"from": "eval", "model": model_id, "code": code}
    if gate_baseline:
        params["gate_baseline"] = gate_baseline
    if dataset_version:
        params["dataset_version"] = dataset_version
    if gate_folder:
        params["gate_folder"] = gate_folder
    if sentences:
        params["sentences"] = list(sentences)
    if probe_id:
        params["probe_id"] = probe_id
    if next_action:
        params["next_action"] = next_action
    return params


def _scope_kind(scope: dict | None) -> str | None:
    if isinstance(scope, dict) and isinstance(scope.get("kind"), str):
        return scope["kind"]
    return None


def _spec_for(code: str, scope_kind: str | None) -> dict:
    spec = copy.deepcopy(_ROUTE_TABLE.get(code) or _ROUTE_TABLE["UNCLASSIFIED"])
    if code in ("CLARITY_DROP", "BANDWIDTH_LOW", "LOUDNESS_DRIFT"):
        if scope_kind in ("model", "dataset"):
            spec["target"], spec["fallback"] = N3_CKPT, N3_TRAIN
        elif scope_kind in ("sentence", "reference") or scope_kind is None:
            spec["target"], spec["fallback"] = N1_REF, N2_DATASET if code != "LOUDNESS_DRIFT" else N0_MIC
    return spec


def branch_of(code: str, when: str, scope_kind: str | None = None) -> dict | None:
    probe = _spec_for(code, scope_kind).get("probe")
    if not isinstance(probe, dict):
        return None
    for branch in probe.get("branches", []):
        if branch.get("when") == when:
            return copy.deepcopy(branch)
    return None


def build_failure_code(
    code: str,
    *,
    model_id: str,
    severity: str | None = None,
    scope: dict | None = None,
    evidence: dict | None = None,
    gate_baseline: str | None = None,
    dataset_version: str | None = None,
    gate_folder: str | None = None,
    sentences: list[str] | None = None,
    probe_id: str | None = None,
    next_action: str | None = None,
    branch: dict | None = None,
    route_params: dict | None = None,
) -> dict:
    """8필드 고정 failure_code 객체를 만든다. branch 를 주면 그 분기의 target/fallback/params 를 쓴다."""
    scope = copy.deepcopy(scope) if isinstance(scope, dict) else {}
    scope.setdefault("kind", "gate")
    scope.setdefault("model_id", model_id)
    if sentences and "sentences" not in scope:
        scope["sentences"] = list(sentences)
    spec = _spec_for(code, _scope_kind(scope))
    probe = spec.get("probe")
    target = spec["target"]
    fallback = spec["fallback"]
    action = spec.get("next_action")
    params = default_route_params(
        code,
        model_id=model_id,
        gate_baseline=gate_baseline,
        dataset_version=dataset_version,
        gate_folder=gate_folder,
        sentences=sentences or (scope.get("sentences") if isinstance(scope.get("sentences"), list) else None),
        probe_id=probe_id or (probe.get("probe_id") if isinstance(probe, dict) else None),
        next_action=action,
    )
    if branch:
        target = branch.get("target_node", target)
        fallback = branch.get("fallback_node", fallback)
        for key, value in (branch.get("route_params") or {}).items():
            if key == "sentences" and not value:
                continue
            params[key] = copy.deepcopy(value)
    if route_params:
        params.update({key: copy.deepcopy(value) for key, value in route_params.items() if value is not None})
    result = {
        "code": code,
        "severity": severity or spec["severity"],
        "scope": scope,
        "evidence": copy.deepcopy(evidence) if isinstance(evidence, dict) else {},
        "disambiguation_probe": copy.deepcopy(probe) if isinstance(probe, dict) else None,
        "target_node": target,
        "fallback_node": fallback,
        "route_params": params,
    }
    return {key: result[key] for key in _OBJECT_KEYS}


def with_effective_branch(primary: dict, when: str | None) -> dict:
    """프로브 결과(when)에 맞는 분기로 target/fallback/route_params 를 바꾼 사본."""
    if not isinstance(primary, dict) or not when:
        return copy.deepcopy(primary)
    clone = copy.deepcopy(primary)
    branch = branch_of(clone["code"], when, _scope_kind(clone.get("scope")))
    if not branch:
        clone["effective_branch"] = None
        return clone
    clone["target_node"] = branch["target_node"]
    clone["fallback_node"] = branch["fallback_node"]
    params = clone.get("route_params") if isinstance(clone.get("route_params"), dict) else {}
    params.update(copy.deepcopy(branch.get("route_params") or {}))
    clone["route_params"] = params
    clone["effective_branch"] = when
    return clone


# --- 구조화 레코드 → failure_codes[] ----------------------------------------------------------

def _category_of(pid: str) -> str:
    found = re.match(r"[A-Za-z]+", str(pid))
    return found.group(0)[:1].lower() if found else "?"


_CATEGORY_ORDER = {"s": 0, "q": 1, "n": 2, "e": 3, "p": 4, "l": 5}


def _natural_key(pid: str) -> tuple:
    """평가 세트 순서(평서 s → 의문 q → 숫자 n → 영어 e → 발음 p → 긴문장 l, 번호 오름차순)."""
    found = re.match(r"([A-Za-z]+)(\d+)", str(pid))
    if found:
        return (_CATEGORY_ORDER.get(found.group(1)[0].lower(), 9), int(found.group(2)), str(pid))
    return (9, 10**9, str(pid))


def _ordered(ids: list[str], order: list[str] | None) -> list[str]:
    unique = list(dict.fromkeys(ids))
    if not order:
        return sorted(unique, key=_natural_key)
    position = {pid: index for index, pid in enumerate(order)}
    return sorted(unique, key=lambda pid: (position.get(pid, 10**6), _natural_key(pid)))


def classify_records(records: list[dict], context: dict) -> list[dict]:
    """구조화 레코드(문장·지표·참조·청취)에서 failure_codes[] 를 만든다.

    records 예:
      {"sentence": "s03", "code": "SILENT_OUTPUT", "detail": {"loudness_dbfs": -64.0, "threshold_dbfs": -50.0}}
      {"sentence": "q05", "code": "CLIPPING", "detail": {"run_samples": 80, "clip_run": 8, "source": "gate"}}
      {"code": "CER_REGRESSION", "detail": {"cer_baseline": ..., "difference": ...}}
      {"code": "REF_STALE", "detail": {"gate_ref": {...}, "current_ref": {...}, "changed_during_gate": true}}
    context:
      {"model_id", "gate_baseline", "dataset_version", "gate_folder", "metrics_evaluated", "sentence_order"}
    """
    model_id = str(context.get("model_id") or "")
    order = context.get("sentence_order") if isinstance(context.get("sentence_order"), list) else None
    common = {
        "model_id": model_id,
        "gate_baseline": context.get("gate_baseline"),
        "dataset_version": context.get("dataset_version"),
        "gate_folder": context.get("gate_folder"),
    }
    grouped: dict[str, list[dict]] = {}
    for record in records or []:
        if not isinstance(record, dict) or not record.get("code"):
            continue
        grouped.setdefault(str(record["code"]), []).append(record)

    built: list[dict] = []
    for code, items in grouped.items():
        sentence_items = [item for item in items if item.get("sentence")]
        plain_items = [item for item in items if not item.get("sentence")]
        if sentence_items:
            pids = _ordered([str(item["sentence"]) for item in sentence_items], order)
            details = {str(item["sentence"]): (item.get("detail") or {}) for item in sentence_items}
            if code == "SILENT_OUTPUT":
                loud = {}
                for pid, detail in details.items():
                    value = detail.get("loudness_dbfs")
                    if isinstance(value, (int, float)) and not isinstance(value, bool):
                        loud[pid] = round(float(value), 2)
                numbers = list(loud.values())
                threshold = next((d.get("threshold_dbfs") for d in details.values() if d.get("threshold_dbfs") is not None), None)
                categories: dict[str, int] = {}
                for pid in pids:
                    categories[_category_of(pid)] = categories.get(_category_of(pid), 0) + 1
                evidence = {
                    "count": len(pids),
                    "sentences": pids,
                    "loudness_dbfs": loud,
                    "threshold_dbfs": threshold,
                    "min_dbfs": min(numbers) if numbers else None,
                    "max_dbfs": max(numbers) if numbers else None,
                    "category_counts": categories,
                }
                scope = {"kind": "sentence", "sentences": pids, "model_id": model_id}
            elif code == "CLIPPING":
                runs = {pid: (d.get("run_samples") if d.get("run_samples") is not None else d.get("clipped")) for pid, d in details.items()}
                first = next(iter(details.values()))
                evidence = {
                    "sentences": pids,
                    "run_samples": runs,
                    "clip_run": first.get("clip_run", context.get("clip_run", 8)),
                    "source": first.get("source", "gate"),
                    "threshold": first.get("threshold", "abs >= 32767, 연속"),
                }
                scope = {"kind": "sentence", "sentences": pids, "model_id": model_id}
            else:
                kinds = sorted({str(d.get("engine_kind")) for d in details.values() if d.get("engine_kind")})
                evidence = {"sentences": pids, "details": details}
                if kinds:
                    evidence["engine_kind"] = kinds[0] if len(kinds) == 1 else kinds
                    first = next(iter(details.values()))
                    for key in ("timeout_sec", "http_status", "message_excerpt"):
                        if first.get(key) is not None:
                            evidence[key] = first[key]
                scope = {"kind": "engine" if code == "ENGINE_ERROR" else "sentence",
                         "sentences": pids, "model_id": model_id}
            built.append(build_failure_code(code, scope=scope, evidence=evidence, sentences=pids, **common))
        for item in plain_items:
            detail = copy.deepcopy(item.get("detail") or {})
            if code == "REF_STALE":
                scope = {"kind": "reference", "model_id": model_id,
                         "ref_sha256": (detail.get("current_ref") or {}).get("sha256")}
                built.append(build_failure_code(code, scope=scope, evidence=detail, **common))
            elif code.startswith("LISTENING_REJECT_"):
                scope = {"kind": "listening", "model_id": model_id}
                built.append(build_failure_code(code, scope=scope, evidence=detail, **common))
            elif code in ("CER_REGRESSION", "RTF_HIGH", "LATENCY_P95", "ENGINE_ERROR", "BASELINE_UNREADABLE",
                          "WEIGHTS_CHANGED", "GATE_RECORD_INCONSISTENT", "LISTENING_SETUP_FAILED", "CANARY_STOPPED"):
                scope = {"kind": "engine" if code in ("ENGINE_ERROR", "BASELINE_UNREADABLE") else "model",
                         "model_id": model_id}
                built.append(build_failure_code(code, scope=scope, evidence=detail, **common))
            else:
                scope = {"kind": "gate", "model_id": model_id}
                built.append(build_failure_code(code, scope=scope, evidence=detail, **common))
    return apply_suppression(built, context.get("metrics_evaluated"))


# --- 증거 토큰 (루프 차단기) ------------------------------------------------------------------

def evidence_token(
    *,
    dataset_version: str | None,
    ref_sha256: str | None,
    weights: dict | None,
    gate_config_sha: str | None,
    checkpoint_sha: str | None = None,
) -> str:
    """증거가 바뀌었는지 판정하는 해시 (§5.2).

    gate.at 은 **의도적으로 뺀다**. 같은 게이트를 다시 돌렸는데 결과가 그대로인 경우가
    루프 차단기가 잡아야 할 대표 상황인데, gate.at 을 넣으면 재실행마다 토큰이 바뀌어
    2회 연속을 셀 수 없다. 게이트 실행 회차는 `emission`(gate.at) 으로 따로 구분한다.
    """
    payload = {
        "dataset_version": dataset_version or "",
        "ref_sha256": ref_sha256 or "",
        "weights": weights or {},
        "gate_config_sha": gate_config_sha or "",
        "checkpoint_sha": checkpoint_sha or "",
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def next_loop_state(
    events: list[dict],
    *,
    model_id: str,
    code: str,
    target_node: str,
    evidence_token: str,
    emission: str,
    loop_limit: int = 2,
    distinct_limit: int = 3,
) -> dict:
    """`routing_log` 이벤트들로부터 다음 라우팅의 count/status 를 계산한다 (§5.3).

    - 같은 model 의 마지막 route 이벤트가 같은 emission(같은 게이트 실행·같은 처방)이면
      새 이벤트가 아니다(같은 화면을 다시 읽은 것) → count 를 늘리지 않는다.
    - emission 이 다르지만 evidence_token·code·target 이 같으면 count = prev+1 → 2회면 HOLD.
    - evidence_token 이 바뀌면 count = 1 (증거 변경).
    - 같은 증거에서 서로 다른 (code, target) 이 distinct_limit 개 이상이면 HOLD(우왕좌왕 방지).
    """
    route_events = [
        event for event in events or []
        if isinstance(event, dict) and event.get("event") == "route" and event.get("model_id") == model_id
    ]
    prev = route_events[-1] if route_events else None
    if (
        prev
        and prev.get("evidence_token") == evidence_token
        and prev.get("emission") == emission
        and prev.get("code") == code
        and prev.get("target_node") == target_node
    ):
        count = int(prev.get("count") or 1)
        status = prev.get("status") or ("hold_blocked" if count >= loop_limit else "routed")
        return {
            "count": count, "status": status, "new": False, "evidence_changed": False,
            "hold_triggered": status == "hold_blocked", "reason": "repeat" if status == "hold_blocked" else None,
            "distinct_keys": None,
        }
    evidence_changed = bool(prev) and prev.get("evidence_token") != evidence_token
    if prev is None or evidence_changed:
        count = 1
    elif (prev.get("code"), prev.get("target_node")) == (code, target_node):
        count = int(prev.get("count") or 1) + 1
    else:
        count = 1
    window = [event for event in route_events if event.get("evidence_token") == evidence_token]
    keys = {(event.get("code"), event.get("target_node")) for event in window}
    keys.add((code, target_node))
    repeat = count >= loop_limit
    oscillation = len(keys) >= distinct_limit
    status = "hold_blocked" if (repeat or oscillation) else "routed"
    return {
        "count": count,
        "status": status,
        "new": True,
        "evidence_changed": evidence_changed,
        "hold_triggered": status == "hold_blocked",
        "reason": "repeat" if repeat else ("oscillation" if oscillation else None),
        "distinct_keys": len(keys),
    }


def hold_message(count: int, reason: str | None) -> str:
    if reason == "oscillation":
        return f"같은 증거로 서로 다른 처방을 {count}개 보냈지만 바뀌지 않았다. 자동 회귀를 멈춘다."
    return f"같은 증거로 같은 처방을 {count}번 보냈지만 바뀌지 않았다. 자동 회귀를 멈춘다."


def node_tab(node: str | None) -> str | None:
    return NODE_TAB.get(node or "")


def node_label(node: str | None) -> str:
    return NODE_LABEL.get(node or "", node or "")
