#!/usr/bin/env python3
"""레거시(v1) gate.json 을 오프라인에서 한 번 바꿔 `gate.classified.json` 사이드카로 남긴다.

이 파일이 **reasons 한국어 문자열을 읽는 유일한 곳**이다(§3.1 예외). 런타임 분류기는 문자열을 읽지 않는다.
원본 gate.json 은 건드리지 않는다. 결과는 같은 폴더의 `gate.classified.json`
(`{source:"legacy_mapped", gate_at, failure_codes:[8필드], sentence_failures, metrics_evaluated}`)에 쓴다.

사용 예:
  python scripts/gate_migrate.py data/gates/20261224-175057-ft-20261224-153402            미리 보기(dry-run)
  python scripts/gate_migrate.py data/gates/20261224-175057-ft-20261224-153402 --write    사이드카 쓰기
  python scripts/gate_migrate.py data/gates/<folder>/gate.json --write --silence-dbfs -50

종료 코드: 0 됨(또는 이미 v2), 1 사이드카를 쓰지 못함, 2 입력 문제
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

import failure_codes

SIDECAR_NAME = "gate.classified.json"

_SENTENCE = re.compile(r"^([a-z]+\d+): (.*)$")
_SILENT = re.compile(r"무음이 돌아왔다\((-?[\d.]+) dBFS\)")
_CLIP = re.compile(r"클리핑\(최대 진폭에 (\d+)샘플")
_CER = re.compile(r"CER 이 ([+-][\d.]+)%p 달라졌다\(기준 \+?([\d.]+)%p")
_RTF = re.compile(r"RTF 가 ([\d.]+) 이다\(기준 ([\d.]+)")
_P95 = re.compile(r"응답 시간 p95 가 ([\d.]+)초다\(기준 ([\d.]+)초")
_HTTP = re.compile(r"엔진이 거절했다\((\d+)\)")


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def locate(target: Path) -> Path:
    """폴더를 주면 그 안의 gate.json, 파일을 주면 그 파일."""
    path = Path(target)
    if path.is_dir():
        path = path / "gate.json"
    return path


def _map_reason(reason: str, *, silence_dbfs: float | None = None) -> dict:
    """v1 reasons 문자열 하나 → 구조화 레코드 {sentence, code, detail}."""
    text = str(reason).strip()
    pid = None
    found = _SENTENCE.match(text)
    if found:
        pid, text = found.group(1), found.group(2)
    if text.startswith("기준 모델이 문장을 다 읽지 못해"):
        return {"sentence": pid, "code": "BASELINE_UNREADABLE", "detail": {"baseline_model": None, "message_excerpt": text[:200]}}
    if match := _SILENT.search(text):
        return {
            "sentence": pid, "code": "SILENT_OUTPUT",
            "detail": {"loudness_dbfs": float(match.group(1)), "threshold_dbfs": silence_dbfs},
        }
    if match := _CLIP.search(text):
        return {
            "sentence": pid, "code": "CLIPPING",
            "detail": {"run_samples": int(match.group(1)), "clip_run": 8, "source": "gate",
                       "threshold": "abs >= 32767 연속"},
        }
    if match := _CER.search(text):
        return {"sentence": pid, "code": "CER_REGRESSION",
                "detail": {"difference": float(match.group(1)), "limit_pct_point": float(match.group(2))}}
    if match := _RTF.search(text):
        return {"sentence": pid, "code": "RTF_HIGH", "detail": {"rtf": float(match.group(1)), "limit": float(match.group(2))}}
    if match := _P95.search(text):
        return {"sentence": pid, "code": "LATENCY_P95",
                "detail": {"p95_sec": float(match.group(1)), "limit_sec": float(match.group(2))}}
    if match := _HTTP.search(text):
        return {"sentence": pid, "code": "ENGINE_ERROR",
                "detail": {"engine_kind": "http", "http_status": int(match.group(1)), "message_excerpt": text[:200]}}
    table = (
        ("기준 모델이 문장을 다 읽지 못해", "BASELINE_UNREADABLE", {"baseline_model": None}),
        ("등록한 파일과 다르다", "WEIGHTS_CHANGED", {"message_excerpt": text[:200]}),
        ("비교할 prod 모델이 없다", "PRECONDITION_NO_PROD", {"message_excerpt": text[:200]}),
        ("참조 음성과 그 대본이 필요하다", "PRECONDITION_REF", {"message_excerpt": text[:200]}),
        ("참조 음성은 3–10초", "PRECONDITION_REF", {"message_excerpt": text[:200]}),
        ("평가 문장을 직접 읽은 녹음이", "PRECONDITION_EVAL_RECORDING", {"message_excerpt": text[:200]}),
        ("받아쓰기 도구가 없다", "PRECONDITION_TOOL", {"message_excerpt": text[:200]}),
        ("지금 서비스하는 모델이다", "PRECONDITION_IS_PROD", {"message_excerpt": text[:200]}),
        ("평가를 기다리는 staging 모델이 없다", "PRECONDITION_NO_STAGING", {"message_excerpt": text[:200]}),
        ("등록되지 않은 모델이다", "PRECONDITION_UNKNOWN_MODEL", {"message_excerpt": text[:200]}),
        ("청취 평가 세트를 만들지 못했다", "LISTENING_SETUP_FAILED", {"message_excerpt": text[:200]}),
        ("엔진이 켜지지 않는다", "ENGINE_ERROR", {"engine_kind": "start_failed", "message_excerpt": text[:200]}),
        ("포트를 다른 프로그램이 쓰고 있다", "ENGINE_ERROR", {"engine_kind": "port_busy", "message_excerpt": text[:200]}),
        ("엔진이 연결하지 못했다", "ENGINE_ERROR", {"engine_kind": "network", "message_excerpt": text[:200]}),
        ("엔진에 연결하지 못했다", "ENGINE_ERROR", {"engine_kind": "network", "message_excerpt": text[:200]}),
        ("초 안에 답하지 않았다", "ENGINE_ERROR", {"engine_kind": "timeout", "message_excerpt": text[:200]}),
        ("WAV 로 읽을 수 없다", "ENGINE_ERROR", {"engine_kind": "audio_unreadable", "message_excerpt": text[:200]}),
        ("소리가 비어 있다", "ENGINE_ERROR", {"engine_kind": "audio_empty", "message_excerpt": text[:200]}),
        ("가중치 파일이 없다", "ENGINE_ERROR", {"engine_kind": "weights_missing", "message_excerpt": text[:200]}),
    )
    for needle, code, detail in table:
        if needle in text:
            return {"sentence": pid, "code": code, "detail": dict(detail)}
    return {"sentence": pid, "code": "UNCLASSIFIED", "detail": {"legacy_reason": text[:200]}}


def classify_legacy(gate: dict, *, model_id: str | None = None, gate_folder: str | None = None,
                    silence_dbfs: float | None = None) -> dict | None:
    """v1 gate dict → 사이드카 내용. 이미 v2(failure_codes 있음)면 None."""
    if isinstance(gate.get("failure_codes"), list):
        return None
    model = model_id or gate.get("model_id") or ""
    folder = gate_folder or gate.get("folder")
    records = [_map_reason(reason, silence_dbfs=silence_dbfs) for reason in (gate.get("reasons") or [])]
    metrics_evaluated = {
        "cer": isinstance(gate.get("cer"), dict),
        "rtf": gate.get("rtf") is not None,
        "p95": gate.get("p95_sec") is not None,
        "clarity": False,
        "bandwidth": False,
        "loudness": False,
    }
    context = {
        "model_id": model,
        "gate_baseline": gate.get("baseline"),
        "dataset_version": gate.get("dataset_version"),
        "gate_folder": folder,
        "metrics_evaluated": metrics_evaluated,
        "sentence_order": list((gate.get("takes") or {}).keys()) or None,
    }
    codes = failure_codes.classify_records(records, context)
    sentence_failures = {
        record["sentence"]: {"code": record["code"], "detail": record["detail"]}
        for record in records if record.get("sentence")
    }
    return {
        "source": "legacy_mapped",
        "mapped_at": _now(),
        "gate_at": gate.get("at"),
        "model_id": model,
        "schema_version": failure_codes.SCHEMA_VERSION,
        "reference": None,
        "reference_recorded": False,
        "metrics_evaluated": metrics_evaluated,
        "sentence_failures": sentence_failures,
        "failure_codes": codes,
    }


def read_sidecar(gate_path: Path, gate: dict) -> dict | None:
    """게이트 폴더의 gate.classified.json 을 읽는다. 원본 at 과 다르거나 깨졌으면 None."""
    sidecar = Path(gate_path).parent / SIDECAR_NAME
    if not sidecar.is_file():
        return None
    try:
        loaded = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(loaded, dict) or loaded.get("source") != "legacy_mapped":
        return None
    if loaded.get("gate_at") != gate.get("at"):
        return None
    if not isinstance(loaded.get("failure_codes"), list):
        return None
    return loaded


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("target", help="게이트 폴더 또는 gate.json 경로")
    parser.add_argument("--write", action="store_true", help="gate.classified.json 사이드카를 쓴다(기본은 미리 보기)")
    parser.add_argument("--model", default=None, help="모델 id (기본: gate.json 의 model_id 또는 폴더 이름)")
    parser.add_argument("--silence-dbfs", type=float, default=None, help="무음 임계 dBFS (기본: 기록하지 않음)")
    args = parser.parse_args(argv)

    path = locate(Path(args.target))
    if not path.is_file():
        print(f"gate.json 이 없다: {path}", file=sys.stderr)
        return 2
    try:
        gate = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"gate.json 을 읽지 못했다: {path} ({exc})", file=sys.stderr)
        return 2
    if not isinstance(gate, dict):
        print("gate.json 이 객체가 아니다", file=sys.stderr)
        return 2
    model = args.model or gate.get("model_id") or path.parent.name.split("-", 2)[-1]
    sidecar = classify_legacy(gate, model_id=model, gate_folder=gate.get("folder") or path.parent.as_posix(),
                              silence_dbfs=args.silence_dbfs)
    if sidecar is None:
        print("이미 v2(failure_codes)다. 바꿀 것이 없다.")
        return 0
    print(f"레거시 매핑: {path}")
    for item in sidecar["failure_codes"]:
        print(f"  - {item['code']} ({item['severity']}) → {item['target_node']} / {item['fallback_node']}"
              f" · sentences={item['scope'].get('sentences', [])}")
    print(f"  metrics_evaluated={sidecar['metrics_evaluated']}")
    if not args.write:
        print("미리 보기만 했다(--write 로 gate.classified.json 을 쓴다).")
        return 0
    out = path.parent / SIDECAR_NAME
    try:
        out.write_text(json.dumps(sidecar, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"사이드카를 쓰지 못했다: {out} ({exc})", file=sys.stderr)
        return 1
    print(f"썼다: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
