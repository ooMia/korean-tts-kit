#!/usr/bin/env python3
"""실패 회귀 라우터 — gate.json(v2/레거시)을 읽어 0-GPU 프로브·루프 차단기·④ 탭 배너 정보를 만든다.

읽기 전용이 기본이고, 상태를 바꾸는 것은 `data/studio/routing_log.jsonl`(append-only)과
`data/studio/routing_hold.json`(모델별 차단 상태)뿐이다. `models/`·`serving.json`·`manifest.json` 은
건드리지 않는다. 여기서 자동 실행하는 것은 0-GPU 프로브(P0_SAVED_WAV · P3_REF_QC · P6_BASELINE_GUARD ·
P7_LATENCY_DECOMP)뿐이다(D1). 사람이 눌러 돌린 GPU 프로브(P1_BASE_REPRO · P2_CKPT_PREVIEW, `gpu_probes.py`)는
원장에 남은 결과만 읽어 분기에 반영한다. P4·P5 는 아직 없다.

분류·우선순위·루프 계산은 `failure_codes.py` 의 순수 함수가 맡는다 — 이 모듈은 파일 I/O 와 오케스트레이션만 한다.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import time
import urllib.parse
from pathlib import Path

import registry  # noqa: F401  (pipeline/recorder/eval-ui sys.path 를 먼저 잡는다)
import checkpoints
import compare_epochs
import engine
import failure_codes
import gate_check
import gate_migrate
from quality_gate_cli import BAND_FAIL_DB, analyze_wav
from registry import InputError, Project

ROUTING_LOG = ("studio", "routing_log.jsonl")
ROUTING_HOLD = ("studio", "routing_hold.json")
LOG_LIMIT = 500
P0_SILENT_BELOW_DBFS = -45.0
P0_NORMAL_AT_DBFS = -40.0
# quality_gate_cli 대역폭 검사의 고역(3.4kHz 이상) 비율 불량 기준(-42 dB)을 그대로 쓴다.
# 기준(base) WAV 의 고역 비율이 이 아래면 먹먹한 기준음(base_muffled)으로 분기한다.
P0_MUFFLED_BELOW_DB = BAND_FAIL_DB
# failure_codes 표의 P0 분기는 base_normal/silent/missing 만 있다 — base_muffled 는
# 재학습(N3_TRAIN) 대신 참조 교체(N1_REF, 안 되면 마이크·방 N0_MIC)로 보낸다.
_P0_MUFFLED_BRANCH = {
    "target_node": failure_codes.N1_REF,
    "fallback_node": failure_codes.N0_MIC,
    "route_params": {"probe_id": "P4_BASE_NEWREF", "next_action": "probe"},
}

# 사람이 1클릭으로 돌리는 GPU 프로브
P1_BASE_REPRO = "P1_BASE_REPRO"
P2_CKPT_PREVIEW = "P2_CKPT_PREVIEW"
# 기준(base)의 소리로 원인을 가르는 코드. 재학습하기 전에 P1 으로 기준을 직접 확인한다
_BASE_CHECKED_CODES = ("SILENT_OUTPUT", "CLIPPING")
_RETRAIN_BLOCKED = "프로브 결과를 확인한 뒤 활성화"

_NODE_LINK_LABEL = {
    failure_codes.N0_ENGINE: "① Engine Console 보기",
    failure_codes.N0_MIC: "① Engine Console / 녹음기 보기",
    failure_codes.N1_REF: "② 참조 음성 QC 보기",
    failure_codes.N2_DATASET: "② Dataset QC 보기",
    failure_codes.N3_CKPT: "③ 체크포인트 확인",
    failure_codes.N3_TRAIN: "③ Training 설정 보기",
    failure_codes.N4_EVAL: "④ 자동 평가 다시",
    failure_codes.N5_CANARY: "④ Eval & Canary 보기",
}


# --- 파일 I/O ---------------------------------------------------------------------------------

def _log_path(project: Project) -> Path:
    return project.data.joinpath(*ROUTING_LOG)


def _hold_path(project: Project) -> Path:
    return project.data.joinpath(*ROUTING_HOLD)


def read_routing_log(project: Project, limit: int = LOG_LIMIT) -> list[dict]:
    path = _log_path(project)
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[-limit:]
    except OSError:
        return []
    events = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            events.append(entry)
    return events


def append_routing_log(project: Project, event: dict) -> dict:
    """1줄 1이벤트 append-only. 줄 단위 os.write + fsync."""
    path = _log_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"at": registry.now(), **event}
    line = (json.dumps(entry, ensure_ascii=False, separators=(", ", ": ")) + "\n").encode("utf-8")
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        os.write(descriptor, line)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    return entry


def load_holds(project: Project) -> dict:
    path = _hold_path(project)
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def save_holds(project: Project, holds: dict) -> None:
    registry.write_json(_hold_path(project), holds)


# --- 게이트·참조 상태 -------------------------------------------------------------------------

def _gate_file_candidates(project: Project, model_id: str, record) -> list[Path]:
    found: list[Path] = []
    if isinstance(record, dict) and isinstance(record.get("folder"), str) and record["folder"]:
        found.append(project.root / record["folder"] / "gate.json")
    gates = project.data / "gates"
    if gates.is_dir():
        for folder in sorted(gates.glob(f"*-{model_id}"), reverse=True):
            found.append(folder / "gate.json")
    return found


def find_gate_file(project: Project, model_id: str, record) -> Path | None:
    gates_root = (project.data / "gates").resolve()
    for candidate in _gate_file_candidates(project, model_id, record):
        try:
            resolved = candidate.resolve()
            resolved.relative_to(gates_root)
        except (ValueError, OSError):
            continue
        if resolved.is_file():
            return resolved
    return None


def load_gate(project: Project, model_id: str, manifest: dict) -> tuple[dict | None, Path | None, str, dict | None]:
    """(gate, gate.json 경로, source_kind: v2|legacy_mapped|unclassified|none, 사이드카)."""
    summary = manifest.get("eval_summary") if isinstance(manifest.get("eval_summary"), dict) else {}
    record = summary.get("gate")
    gate = dict(record) if isinstance(record, dict) else None
    gate_path = find_gate_file(project, model_id, record)
    file_gate = None
    if gate_path is not None:
        try:
            loaded = json.loads(gate_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                file_gate = loaded
        except (OSError, ValueError):
            file_gate = None
    if file_gate is not None:
        gate = {**(gate or {}), **file_gate}
    if gate is None:
        return None, None, "none", None
    if isinstance(gate.get("failure_codes"), list):
        return gate, gate_path, "v2", None
    sidecar = gate_migrate.read_sidecar(gate_path, gate) if gate_path is not None else None
    if sidecar is not None:
        merged = dict(gate)
        merged["failure_codes"] = sidecar.get("failure_codes") or []
        if not isinstance(merged.get("sentence_failures"), dict):
            merged["sentence_failures"] = sidecar.get("sentence_failures") or {}
        if not isinstance(gate.get("metrics_evaluated"), dict):
            merged["metrics_evaluated"] = sidecar.get("metrics_evaluated") or {}
        merged["reference"] = sidecar.get("reference")
        return merged, gate_path, "legacy_mapped", sidecar
    return gate, gate_path, "unclassified", None


def failed_sentences(gate: dict) -> list[str]:
    """실패 코드가 가리키는 문장. 대표 코드의 문장이 앞에 온다."""
    codes = [item for item in gate.get("failure_codes") or [] if isinstance(item, dict)]
    primary, secondary = failure_codes.select_primary(codes)
    found = [pid for item in ([primary] if primary else []) + secondary for pid in (item.get("scope") or {}).get("sentences") or []]
    return list(dict.fromkeys(found))


def metrics_evaluated(gate: dict) -> dict:
    recorded = gate.get("metrics_evaluated")
    if isinstance(recorded, dict):
        return {key: bool(recorded.get(key)) for key in ("cer", "rtf", "p95", "clarity", "bandwidth", "loudness")}
    return {
        "cer": isinstance(gate.get("cer"), dict),
        "rtf": gate.get("rtf") is not None,
        "p95": gate.get("p95_sec") is not None,
        "clarity": False, "bandwidth": False, "loudness": False,
    }


def reference_state(project: Project, gate: dict) -> dict:
    recorded = gate.get("reference") if isinstance(gate.get("reference"), dict) else None
    recorded_sha = recorded.get("sha256") if recorded else None
    try:
        current = gate_check.reference_snapshot(project)
    except (InputError, OSError):
        current = None
    current_sha = current.get("sha256") if current else None
    if not isinstance(recorded_sha, str) or not recorded_sha:
        return {
            "recorded": False, "gate_sha256": None, "current_sha256": current_sha,
            "match": None, "stale": False, "status": "unknown", "gate_audio": None,
            "message": "참조 미기록(v1 게이트) — REF_STALE 판정 보류",
        }
    if current is None:
        return {
            "recorded": True, "gate_sha256": recorded_sha, "current_sha256": None,
            "match": False, "stale": True, "status": "stale", "gate_audio": recorded.get("audio"),
            "message": "지금 참조 음성을 읽을 수 없다 — 참조가 바뀌었는지 확인 필요",
        }
    same = current_sha == recorded_sha
    return {
        "recorded": True, "gate_sha256": recorded_sha, "current_sha256": current_sha,
        "match": same, "stale": not same, "status": "match" if same else "stale",
        "gate_audio": recorded.get("audio"),
        "message": "게이트가 쓴 참조 음성과 지금 참조가 같다." if same
        else f"참조 음성이 게이트 때와 다르다(게이트 {recorded_sha[:12]}, 지금 {current_sha[:12]}). 재평가 필요.",
    }


def baseline_guard(gate: dict, state: dict, requested: str | None) -> dict:
    gate_baseline = gate.get("baseline")
    prod = state.get("prod")
    requested_differs = bool(requested) and requested != gate_baseline
    baseline_is_prod = bool(gate_baseline) and gate_baseline == prod
    baseline_stale = bool(gate.get("passed")) and bool(gate_baseline) and bool(prod) and gate_baseline != prod
    message = None
    if baseline_stale:
        message = f"게이트 비교 대상({gate_baseline})이 지금 prod({prod})와 다릅니다. 합격이어도 무효 → 자동 평가를 다시 한다."
    elif requested_differs:
        message = (
            f"화면 회귀 기준({requested})이 게이트 기준({gate_baseline})과 다릅니다. "
            f"라우팅은 게이트 기준({gate_baseline})으로 판정했습니다."
        )
    return {
        "gate_baseline": gate_baseline,
        "requested_baseline": requested,
        "requested_differs": requested_differs,
        "prod": prod,
        "baseline_is_prod": baseline_is_prod,
        "baseline_stale": baseline_stale,
        "message": message,
    }


# --- 0-GPU 프로브 (§4.2, D1) -------------------------------------------------------------------

def _inputs_sha(*parts: object) -> str:
    text = "|".join(str(part) for part in parts)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def probe_p0_saved_wav(project: Project, gate_baseline: str, gate_folder: str | None, sentences: list[str]) -> dict:
    """저장된 기준(base) WAV 를 GPU 없이 측정한다.

    결과 4상태: base_normal / base_silent / base_muffled / base_missing.
    RMS 만 보던 것에 quality_gate_cli 의 선명도(고역 비율, high_ratio_db) 불량 기준을 더해
    기준음이 먹먹한 경우(base_muffled)를 가른다.
    """
    measured: dict[str, dict] = {}
    missing: list[str] = []
    unreadable: list[dict] = []
    folder = (project.root / gate_folder) if gate_folder else None
    for pid in sentences:
        path = (folder / gate_baseline / f"{pid}.wav") if folder is not None else None
        if path is None or not path.is_file():
            missing.append(pid)
            continue
        try:
            seconds, loudness, clipped = engine.measure(path.read_bytes())
            report = analyze_wav(path)
        except (engine.EngineError, OSError, ValueError) as exc:
            unreadable.append({"pid": pid, "error": str(exc)[:160]})
            continue
        high_ratio = report.get("high_ratio_db")
        measured[pid] = {
            "rms_dbfs": round(loudness, 2),
            "audio_sec": round(seconds, 3),
            "clipped": clipped,
            "high_ratio_db": round(high_ratio, 2) if isinstance(high_ratio, (int, float)) else None,
        }
    values = [item["rms_dbfs"] for item in measured.values()]
    ratios = [item["high_ratio_db"] for item in measured.values() if item["high_ratio_db"] is not None]
    if missing or unreadable:
        result = "base_missing"
    elif values and any(value < P0_SILENT_BELOW_DBFS for value in values):
        result = "base_silent"
    elif values and all(value >= P0_NORMAL_AT_DBFS for value in values):
        if ratios and any(ratio < P0_MUFFLED_BELOW_DB for ratio in ratios):
            result = "base_muffled"
        else:
            result = "base_normal"
    elif values:
        result = "base_silent"  # −45~−40 경계 구간은 정상으로 단정하지 않는다
    else:
        result = "base_missing"
    return {
        "id": "P0_SAVED_WAV",
        "result": result,
        "inputs_sha256": _inputs_sha("P0_SAVED_WAV", gate_folder or "", gate_baseline, ",".join(sentences)),
        "gate_baseline": gate_baseline,
        "sentences": list(sentences),
        "measured": measured,
        "missing": missing + [item["pid"] for item in unreadable],
        "unreadable": unreadable,
        "thresholds": {"silent_below_dbfs": P0_SILENT_BELOW_DBFS, "normal_at_dbfs": P0_NORMAL_AT_DBFS,
                       "muffled_below_db": P0_MUFFLED_BELOW_DB},
        "cost": {"gpu": False, "est_sec": 1, "human": False},
    }


def probe_p3_ref_qc(project: Project) -> dict:
    """현재 참조 음성에 11항목 QC 를 GPU 없이 돌린다."""
    base = {"id": "P3_REF_QC", "cost": {"gpu": False, "est_sec": 2, "human": False}}
    try:
        audio, _text = engine.reference(project)
    except (InputError, OSError) as exc:
        return {**base, "result": "unavailable", "error": str(exc)[:200], "inputs_sha256": _inputs_sha("P3_REF_QC", "missing")}
    baseline = None
    baseline_path = project.data / "studio" / "voice_baseline.json"
    try:
        loaded = json.loads(baseline_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            baseline = loaded
    except (OSError, ValueError):
        baseline = None
    try:
        report = analyze_wav(audio, baseline=baseline)
    except (OSError, ValueError) as exc:
        return {**base, "result": "unavailable", "error": str(exc)[:200],
                "inputs_sha256": _inputs_sha("P3_REF_QC", audio.name)}
    verdict = str(report.get("status") or report.get("verdict") or "pass")
    checks = report.get("checks") if isinstance(report.get("checks"), list) else []
    failed = [{"id": c.get("id"), "detail": c.get("detail"), "status": c.get("status")} for c in checks if c.get("status") == "fail"]
    return {
        **base,
        "result": "ref_quality_fail" if verdict == "fail" else "ref_quality_ok",
        "verdict": verdict,
        "reasons": [r for r in (report.get("reasons") or [])][:12],
        "failed_checks": failed[:12],
        "measured": {key: report.get(key) for key in ("clarity_db", "high_ratio_db", "active_rms_dbfs", "peak_dbfs", "rms_dbfs", "duration_sec")},
        "baseline": {
            "applied": bool(baseline),
            "samples": (baseline or {}).get("samples"),
            "ready": bool(baseline) and int((baseline or {}).get("samples") or 0) >= 10,
        },
        "audio": audio.name,
        "inputs_sha256": _inputs_sha("P3_REF_QC", audio.name, registry.sha256(audio)),
    }


def probe_p7_latency_decomp(project: Project, gate: dict) -> dict:
    """게이트 takes 분포와 게이트웨이 요청 통계를 나눠 본다(CPU 0초)."""
    takes = gate.get("takes") if isinstance(gate.get("takes"), dict) else {}
    rows = [
        {"pid": pid, "elapsed_sec": take.get("elapsed_sec"), "audio_sec": take.get("audio_sec")}
        for pid, take in takes.items() if isinstance(take, dict) and isinstance(take.get("elapsed_sec"), (int, float))
    ]
    elapsed = [float(row["elapsed_sec"]) for row in rows]
    limits = gate.get("limits") if isinstance(gate.get("limits"), dict) else project.config.get("gate", {})
    max_p95 = limits.get("max_p95_sec") if isinstance(limits.get("max_p95_sec"), (int, float)) else None
    max_rtf = limits.get("max_rtf") if isinstance(limits.get("max_rtf"), (int, float)) else None
    gate_p95 = gate.get("p95_sec") if isinstance(gate.get("p95_sec"), (int, float)) else None
    gate_rtf = gate.get("rtf") if isinstance(gate.get("rtf"), (int, float)) else None
    gateway = gate_check._gateway_stats(project) or {}
    gateway_p95 = max((item.get("p95_sec") for item in gateway.values() if isinstance(item.get("p95_sec"), (int, float))), default=None)
    measured: dict = {"n": len(elapsed), "gateway": gateway, "gate_p95_sec": gate_p95, "gate_rtf": gate_rtf,
                      "limit_p95_sec": max_p95, "limit_rtf": max_rtf}
    if elapsed:
        ordered = sorted(elapsed)
        median = ordered[len(ordered) // 2] if len(ordered) % 2 else (ordered[len(ordered) // 2 - 1] + ordered[len(ordered) // 2]) / 2
        index = math.ceil(0.95 * len(elapsed)) - 1
        measured.update({
            "median_sec": round(median, 3),
            "p95_sec": round(gate_check.p95(elapsed), 3),
            "max_sec": round(max(elapsed), 3),
            "p95_index": index,
            "p95_is_max": index >= len(elapsed) - 1,
            "slowest": sorted(rows, key=lambda row: (-float(row["elapsed_sec"]), row["pid"]))[:3],
        })
    if (
        gate_p95 is not None and max_p95 is not None and gate_p95 > max_p95
        and gate_rtf is not None and max_rtf is not None and gate_rtf > max_rtf
        and elapsed and measured.get("median_sec", 0) > max_p95
    ):
        result = "consistent_slow"
    elif (
        gateway_p95 is not None and max_p95 is not None and gateway_p95 > max_p95
        and (gate_p95 is None or gate_p95 <= max_p95)
    ):
        result = "gateway_only"
    elif (
        len(elapsed) >= 3 and measured.get("median_sec", 0) > 0
        and measured.get("max_sec", 0) > 2 * measured["median_sec"]
        and (gate_p95 is None or max_p95 is None or gate_p95 <= max_p95)
    ):
        result = "single_outlier"
    else:
        result = "ok"
    return {
        "id": "P7_LATENCY_DECOMP",
        "result": result,
        "measured": measured,
        "gateway_p95_sec": gateway_p95,
        "inputs_sha256": _inputs_sha("P7_LATENCY_DECOMP", gate.get("at"), len(elapsed), gateway_p95),
        "cost": {"gpu": False, "est_sec": 1, "human": False},
    }


# --- 링크·요약 ---------------------------------------------------------------------------------

def _tab_href(params: dict, tab: str, *, extra: dict | None = None) -> str:
    merged = dict(params)
    if extra:
        merged.update(extra)
    query: dict[str, str] = {"tab": tab, "from": "eval"}
    for key in ("model", "code", "gate_baseline", "dataset_version", "gate_folder", "probe_id", "next_action"):
        value = merged.get(key)
        if value:
            query[key] = str(value)
    sentences = merged.get("sentences")
    if isinstance(sentences, (list, tuple)) and sentences:
        query["sentences"] = ",".join(str(pid) for pid in sentences)
    if extra and extra.get("target"):
        query["target"] = str(extra["target"])
    return "/workbench/?" + urllib.parse.urlencode(query)


def _link(tab: str, node: str, label: str, params: dict, *, extra: dict | None = None) -> dict:
    return {"tab": tab, "node": node, "label": label, "href": _tab_href(params, tab, extra=extra)}


def build_links(model_id: str, primary: dict | None, effective_primary: dict | None, gate: dict,
                secondary: list[dict], probe: dict | None, dataset_version: str | None = None) -> list[dict]:
    base = {
        "model": model_id,
        "gate_baseline": gate.get("baseline"),
        "dataset_version": dataset_version or gate.get("dataset_version"),
        "gate_folder": gate.get("folder"),
    }
    links: list[dict] = []
    seen: set[tuple] = set()

    def add(tab: str, node: str, label: str, code: str, sentences: list[str], probe_id: str | None, extra: dict | None = None):
        key = (tab, code, node)
        if key in seen:
            return
        seen.add(key)
        params = {**base, "code": code, "sentences": sentences or [], "probe_id": probe_id or ""}
        if extra:
            params.update(extra)
        links.append(_link(tab, node, label, params, extra={"target": node} if node else None))

    if primary:
        params = primary.get("route_params") if isinstance(primary.get("route_params"), dict) else {}
        sentences = params.get("sentences") if isinstance(params.get("sentences"), list) else []
        code = primary.get("code", "")
        effective = effective_primary or primary
        node = effective.get("target_node")
        tab = failure_codes.node_tab(node)
        if tab == "eval":
            links.append({"tab": "eval", "node": node, "label": _NODE_LINK_LABEL.get(node, "④ Eval & Canary 보기"),
                          "href": f"/workbench/?tab=eval&model={urllib.parse.quote(model_id)}&from=eval&code={urllib.parse.quote(code)}"})
            seen.add(("eval", code, node))
        elif tab:
            label = _NODE_LINK_LABEL.get(node, f"{failure_codes.node_label(node)} 보기")
            if probe and probe.get("result") == "base_muffled" and node == failure_codes.N1_REF:
                label = "② 참조 음성 교체·QC 보기"
            add(tab, node, label, code, sentences,
                effective.get("route_params", {}).get("probe_id") or (probe or {}).get("id"))
        # 다른 노드의 보조 링크
        if code in ("SILENT_OUTPUT", "CLIPPING") and node in (failure_codes.N3_TRAIN, failure_codes.N3_CKPT):
            add("dataset", failure_codes.N2_DATASET, "② Dataset QC 보기 (데이터 원인 가설)", code, sentences, None)
        if probe and probe.get("id") == "P0_SAVED_WAV" and probe.get("result") == "base_normal":
            first = sentences[0] if sentences else "s03"
            add("engine", failure_codes.N0_ENGINE,
                f"① base로 {first} 재현 (GPU ~10초)", code, sentences, "P1_BASE_REPRO")
        if probe and probe.get("id") in ("P0_SAVED_WAV", P1_BASE_REPRO) and probe.get("result") == "base_muffled":
            add("engine", failure_codes.N0_MIC,
                "① Engine Console / 녹음기 보기 (마이크 거리·게인 확인)", code, sentences, None)
        if code == "REF_STALE":
            add("dataset", failure_codes.N1_REF, "② 참조 음성 QC 보기", code, sentences, "P3_REF_QC")
            links.append({"tab": "eval", "node": failure_codes.N4_EVAL, "label": "④ 자동 평가 다시",
                          "href": f"/workbench/?tab=eval&model={urllib.parse.quote(model_id)}&from=eval&code={urllib.parse.quote(code)}"})
    for item in secondary or []:
        code = item.get("code", "")
        params = item.get("route_params") if isinstance(item.get("route_params"), dict) else {}
        sentences = params.get("sentences") if isinstance(params.get("sentences"), list) else []
        node = item.get("target_node")
        tab = failure_codes.node_tab(node)
        if not tab or tab == "eval":
            continue
        add(tab, node, _NODE_LINK_LABEL.get(node, f"{failure_codes.node_label(node)} 보기"), code, sentences,
            (item.get("disambiguation_probe") or {}).get("probe_id"))
    return links


def _headline(model_id: str, primary: dict | None, effective: dict | None, gate: dict, probe: dict | None,
              guard: dict, reference: dict, metrics: dict, status: str, hold: dict | None) -> str:
    parts: list[str] = []
    code = primary.get("code") if primary else None
    sentences = list(primary.get("scope", {}).get("sentences") or []) if primary else []
    asked = "P1" if probe and probe.get("id") == P1_BASE_REPRO else "P0"
    takes = gate.get("takes") if isinstance(gate.get("takes"), dict) else {}
    total = len(takes) + len(sentences) if code else len(takes)
    if status == "hold_blocked" and hold:
        parts.append(f"HOLD_BLOCKED — {hold.get('message')}")
    if code == "SILENT_OUTPUT":
        evidence = primary.get("evidence") or {}
        loud = evidence.get("loudness_dbfs") or {}
        span = ""
        if evidence.get("min_dbfs") is not None and evidence.get("max_dbfs") is not None:
            span = f", {evidence['min_dbfs']:g}~{evidence['max_dbfs']:g} dBFS"
        parts.append(f"무음 {evidence.get('count', len(sentences))}/{total} ({', '.join(sentences)}{span})")
        if probe:
            base = gate.get("baseline")
            verdict = {
                "base_normal": "기준 같은 문장 정상 → 후보 특이적 무음",
                "base_silent": "기준도 무음 → 참조·엔진 확인",
                "base_muffled": "기준도 먹먹함(고역 부족) → 참조 교체(N1_REF)·마이크 확인(N0_MIC), 재학습 불필요",
                "base_missing": "기준 WAV 없음 → 기준 합성 기록 손상",
                "base_clipped": "기준도 클리핑 → 참조·엔진 확인",
            }.get(probe.get("result"), probe.get("result"))
            parts.append(f"{asked} 기준({base}) {probe.get('result')}: {verdict}")
        if effective and effective.get("checkpoint_branch") == "all_checkpoints_bad":
            parts.append("이전 체크포인트도 모두 불량 → ③ Training / ② Dataset 검토")
        elif effective and effective.get("target_node") == failure_codes.N3_TRAIN:
            parts.append("체크포인트 없음 → ③ Training / ② Dataset 검토")
    elif code == "CLIPPING":
        evidence = primary.get("evidence") or {}
        parts.append(f"클리핑 {len(sentences)}문장 ({', '.join(sentences)})")
        if probe:
            verdict = {
                "base_normal": "기준은 정상 → 후보 특이적 클리핑",
                "base_muffled": "기준도 먹먹함(고역 부족) → 참조 교체(N1_REF)·마이크 확인(N0_MIC)",
            }.get(probe.get("result"))
            parts.append(f"{asked} 기준 {probe.get('result')}" + (f": {verdict}" if verdict else ""))
    elif code == "REF_STALE":
        parts.append(reference.get("message") or "참조 음성이 게이트 때와 다르다. 재평가 필요.")
    elif code == "CER_REGRESSION":
        evidence = primary.get("evidence") or {}
        parts.append(f"CER {evidence.get('cer_baseline')}% → {evidence.get('cer_candidate')}% (차이 {evidence.get('difference')}%p)")
    elif code == "RTF_HIGH":
        evidence = primary.get("evidence") or {}
        parts.append(f"RTF {evidence.get('rtf')} (기준 {evidence.get('limit')} 이내)")
    elif code == "LATENCY_P95":
        evidence = primary.get("evidence") or {}
        parts.append(f"응답 시간 p95 {evidence.get('p95_sec')}초 (기준 {evidence.get('limit_sec')}초 이내)")
        if probe and probe.get("id") == "P7_LATENCY_DECOMP":
            parts.append(f"P7 {probe.get('result')}")
    elif code == "ENGINE_ERROR":
        evidence = primary.get("evidence") or {}
        parts.append(f"엔진 오류 {evidence.get('engine_kind', '')} ({len(sentences)}문장) — ① Engine Console 확인")
    elif code == "BASELINE_UNREADABLE":
        evidence = primary.get("evidence") or {}
        parts.append(f"기준 모델({evidence.get('baseline_model')})이 문장을 다 읽지 못했다 ({evidence.get('failures_count')}건)")
    elif code == "WEIGHTS_CHANGED":
        parts.append("등록한 가중치 파일이 바뀌었다 — 이 모델은 쓸 수 없다(③ Training 에서 다시 등록·학습)")
    elif code == "UNCLASSIFIED":
        parts.append("게이트가 레거시(v1)라 실패 코드가 없다 — 자동 평가를 다시 돌린다")
    elif code is None:
        if guard.get("baseline_stale"):
            parts.append(guard.get("message") or "게이트 비교 대상이 지금 prod와 다르다")
        elif gate.get("passed"):
            parts.append("자동 게이트 통과 — 카나리·청취 승인으로 진행할 수 있다")
        else:
            parts.append("자동 게이트 탈락 — failure_codes 없음")
    elif code.startswith("LISTENING_REJECT_"):
        parts.append(f"청취 승인 탈락 ({code})")
    else:
        parts.append(f"{code}")
    if guard.get("baseline_stale") and code:
        parts.append(guard.get("message") or "")
    if guard.get("requested_differs"):
        parts.append(guard.get("message") or "")
    not_evaluated = [label for key, label in (("cer", "CER"), ("rtf", "RTF"), ("p95", "p95")) if not metrics.get(key)]
    if primary and code not in ("REF_STALE",) and not_evaluated:
        parts.append(", ".join(not_evaluated) + "는 미측정")
    return " · ".join(part for part in parts if part)


# --- 라우팅 진입점 ----------------------------------------------------------------------------

def _checkpoints(project: Project, manifest: dict) -> dict:
    """이 모델을 학습한 실행이 남긴 체크포인트. available 은 체크섬이 맞는 쌍이 하나라도 있다는 뜻이다."""
    run_id = manifest["model_id"]  # 학습한 모델의 이름은 실행 이름과 같다
    reply: dict = {"available": False, "run_id": run_id, "pairs": [], "suggested": None}
    try:
        index = checkpoints.load(project, run_id)
    except checkpoints.Broken as exc:
        return {**reply, "error": str(exc)}
    if index is None:
        return reply
    registered = manifest.get("weights_sha256") or {}
    for pair in checkpoints.state(project, index):
        items = checkpoints.recorded(index, pair)
        reply["pairs"].append({
            "pair_id": pair["pair_id"], "progress": pair["progress"], "sha_ok": pair["sha_ok"],
            "is_final": all(items[kind]["sha256"] == registered.get(kind) for kind in items),
        })
    reply["available"] = any(pair["sha_ok"] for pair in reply["pairs"])
    reply["compared"] = (compare_epochs.load(project, run_id) or {}).get("suggested") or []
    return reply


def _manual_probes(events: list[dict], model_id: str, gate_folder: str | None, ref_sha256: str | None) -> tuple[dict | None, dict[str, dict]]:
    """사람이 돌린 프로브 가운데 이 게이트와 지금 참조 음성에 대한 것. (P1 결과, 쌍마다 P2 결과)

    엔진이 실패한 것(engine_error)은 원인을 가르지 못하므로, 결과가 나온 것이 있으면 그것을 앞세운다.
    """
    base: dict | None = None
    previews: dict[str, dict] = {}
    for event in events:
        probe = event.get("probe") if event.get("event") == "probe" and event.get("model_id") == model_id else None
        if not isinstance(probe, dict) or probe.get("gate_folder") != gate_folder or probe.get("ref_sha256") != ref_sha256:
            continue
        found = {**probe, "at": event.get("at")}
        failed = probe.get("result") == "engine_error"
        if probe.get("id") == P1_BASE_REPRO:
            if not failed or base is None or base["result"] == "engine_error":
                base = found
        elif probe.get("id") == P2_CKPT_PREVIEW and probe.get("pair_id"):
            before = previews.get(probe["pair_id"])
            if not failed or before is None or before["result"] == "engine_error":
                previews[probe["pair_id"]] = found
    return base, previews


def _weigh_previews(found: dict, previews: dict[str, dict]) -> str | None:
    """미리듣기 결과를 쌍에 적고, 되감을 쌍(suggested)과 분기를 정한다.

    마지막 쌍은 게이트에서 탈락한 바로 그 가중치라, 앞선 쌍이 있으면 그것들만 본다.
    """
    for pair in found["pairs"]:
        pair["preview"] = (previews.get(pair["pair_id"]) or {}).get("result")
    usable = [pair for pair in found["pairs"] if pair["sha_ok"]]
    earlier = [pair for pair in usable if not pair["is_final"]] or usable
    good = [pair for pair in earlier if pair["preview"] == "checkpoint_ok"]
    untried = [pair for pair in earlier if pair["preview"] != "checkpoint_bad"]
    left = good or untried
    compared = [pair for pair in left if pair["pair_id"] in found.get("compared", ())]
    best = (compared or left or [None])[-1]  # 에포크 비교에서 고른 것이 있으면 그 가운데, 없으면 모두에서 더 배운 쪽
    found["suggested"] = best and best["pair_id"]
    if good:
        return "checkpoint_ok"
    return "all_checkpoints_bad" if earlier and not untried else None


def _branch_token(code: str, probe: dict | None) -> str | None:
    if not probe:
        return None
    result = probe.get("result")
    if code == "SILENT_OUTPUT":
        return {"base_normal": "base_normal", "base_muffled": "base_muffled",
                "base_silent": "base_silent_or_missing", "base_missing": "base_missing",
                "base_clipped": "base_silent_or_missing"}.get(result)  # 기준도 정상이 아니다
    if code == "CLIPPING":
        if result == "base_muffled":
            return "base_muffled"
        return "base_normal" if result == "base_normal" else "base_clipped_or_missing"
    return result


def _apply_muffled_branch(effective_primary: dict, branch_token: str | None) -> None:
    """P0 base_muffled 분기 — failure_codes 표에 없는 분기라 라우터가 N1_REF 참조 교체로 잇는다."""
    if branch_token != "base_muffled":
        return
    effective_primary["target_node"] = _P0_MUFFLED_BRANCH["target_node"]
    effective_primary["fallback_node"] = _P0_MUFFLED_BRANCH["fallback_node"]
    params = dict(effective_primary.get("route_params") or {})
    params.update(_P0_MUFFLED_BRANCH["route_params"])
    effective_primary["route_params"] = params
    effective_primary["effective_branch"] = "base_muffled"


def routing_for_model(project: Project, model_id: str, *, requested_baseline: str | None = None,
                      append: bool = True, loop_limit: int | None = None) -> dict:
    """모델 하나의 회귀 라우팅. ④ 배너가 쓰는 구조 전체를 돌려준다."""
    manifest = registry.load_manifest(project, model_id)
    state = registry.load_state(project)
    routing_config = project.config.get("routing") if isinstance(project.config.get("routing"), dict) else {}
    if loop_limit is None:
        limit_value = routing_config.get("loop_limit", 2)
        loop_limit = int(limit_value) if isinstance(limit_value, int) and not isinstance(limit_value, bool) else 2
    auto_probe = str(routing_config.get("auto_probe") or "saved_only")

    gate, gate_path, source_kind, sidecar = load_gate(project, model_id, manifest)
    reply: dict = {
        "model_id": model_id,
        "status": "no_gate",
        "source": {"v2": "gate.json", "legacy_mapped": "gate.json + gate.classified.json", "unclassified": "gate.json v1",
                   "none": None}[source_kind],
        "source_kind": source_kind,
        "legacy_mapped": source_kind == "legacy_mapped",
        "gate_at": None, "gate_folder": None, "gate_baseline": None, "dataset_version": manifest.get("dataset_version"),
        "requested_baseline": requested_baseline,
        "baseline_guard": None, "reference": None, "metrics_evaluated": None, "metrics_not_evaluated": [],
        "sentences": [], "primary": None, "secondary": [], "probe": None, "probes": [],
        "effective": None, "links": [], "hold": None, "count": 0, "evidence_token": None, "headline": "",
        "checkpoints": _checkpoints(project, manifest), "manual_probe": None, "retrain": {"allowed": True, "reason": None},
    }
    if gate is None:
        reply["headline"] = "자동 게이트 결과가 아직 없다. ④ Eval & Canary 에서 자동 평가를 실행한다."
        reply["links"] = [{"tab": "eval", "node": failure_codes.N4_EVAL, "label": "④ 자동 평가 다시",
                           "href": f"/workbench/?tab=eval&model={urllib.parse.quote(model_id)}"}]
        return reply

    metrics = metrics_evaluated(gate)
    not_evaluated = [label for key, label in (("cer", "CER"), ("rtf", "RTF"), ("p95", "p95")) if not metrics.get(key)]
    reference = reference_state(project, gate)
    guard = baseline_guard(gate, state, requested_baseline)
    dataset_version = manifest.get("dataset_version") or gate.get("dataset_version")
    gate_folder = gate.get("folder")
    if not gate_folder and gate_path is not None:
        try:
            gate_folder = gate_path.parent.resolve().relative_to(project.root.resolve()).as_posix()
        except ValueError:
            gate_folder = gate_path.parent.as_posix()
    gate_config = project.config.get("gate") if isinstance(project.config.get("gate"), dict) else {}
    token = failure_codes.evidence_token(
        dataset_version=dataset_version,
        ref_sha256=reference.get("current_sha256") or reference.get("gate_sha256"),
        weights=manifest.get("weights_sha256") if isinstance(manifest.get("weights_sha256"), dict) else {},
        gate_config_sha=hashlib.sha256(json.dumps(gate_config, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest(),
        checkpoint_sha=None,
    )
    reply.update({
        "gate_at": gate.get("at"), "gate_folder": gate_folder, "gate_baseline": gate.get("baseline"),
        "dataset_version": dataset_version, "baseline_guard": guard, "reference": reference,
        "metrics_evaluated": metrics, "metrics_not_evaluated": not_evaluated,
        "evidence_token": token,
    })

    # --- failure_codes: 게이트가 기록한 코드(+ 라우터가 지금 참조를 다시 확인한 REF_STALE) ---
    if source_kind == "unclassified":
        primary = failure_codes.build_failure_code(
            "UNCLASSIFIED",
            model_id=model_id, gate_baseline=gate.get("baseline"), dataset_version=dataset_version,
            gate_folder=gate_folder,
            scope={"kind": "gate", "model_id": model_id},
            evidence={"gate_at": gate.get("at"), "metrics_evaluated": metrics, "legacy_reasons": len(gate.get("reasons") or [])},
        )
        reply.update({
            "status": "unclassified", "primary": primary, "secondary": [], "sentences": [],
            "links": [
                {"tab": "eval", "node": failure_codes.N4_EVAL, "label": "④ 자동 평가 다시",
                 "href": f"/workbench/?tab=eval&model={urllib.parse.quote(model_id)}"},
            ],
        })
        reply["headline"] = _headline(model_id, primary, primary, gate, None, guard, reference, metrics, "unclassified", None)
        return reply

    codes = [item for item in (gate.get("failure_codes") or []) if isinstance(item, dict)]
    manifest_summary = manifest.get("eval_summary") if isinstance(manifest.get("eval_summary"), dict) else {}
    manifest_gate = manifest_summary.get("gate") if isinstance(manifest_summary.get("gate"), dict) else None
    if source_kind == "v2" and gate.get("passed") and manifest_gate is None:
        # F7: gate.json 은 통과인데 manifest 에 기록이 없으면(청취 세트 준비 중 실패) 재평가가 필요하다
        codes.append(failure_codes.build_failure_code(
            "GATE_RECORD_INCONSISTENT",
            model_id=model_id, gate_baseline=gate.get("baseline"), dataset_version=dataset_version,
            gate_folder=gate_folder,
            scope={"kind": "gate", "model_id": model_id},
            evidence={"gate_passed": True, "gate_at": gate.get("at"), "manifest_gate": None},
        ))
    if reference.get("status") == "stale" and not any(item.get("code") == "REF_STALE" for item in codes):
        codes.append(failure_codes.build_failure_code(
            "REF_STALE",
            model_id=model_id, gate_baseline=gate.get("baseline"), dataset_version=dataset_version,
            gate_folder=gate_folder,
            scope={"kind": "reference", "model_id": model_id, "ref_sha256": reference.get("current_sha256")},
            evidence={"gate_ref": {"sha256": reference.get("gate_sha256"), "audio": reference.get("gate_audio")},
                      "current_ref": {"sha256": reference.get("current_sha256")},
                      "changed_during_gate": False},
        ))
    codes = failure_codes.apply_suppression(codes, metrics)

    primary, secondary = failure_codes.select_primary(codes)
    sentences = list(primary.get("scope", {}).get("sentences") or []) if primary else []

    # --- 0-GPU 프로브 (v2 + 자동 + 비용 0만) ---
    probe = None
    probes: list[dict] = []
    events = read_routing_log(project)
    can_auto_probe = append and auto_probe != "none" and source_kind == "v2" and primary is not None
    if can_auto_probe:
        probe_meta = primary.get("disambiguation_probe")
        cost = probe_meta.get("cost") if isinstance(probe_meta, dict) and isinstance(probe_meta.get("cost"), dict) else {}
        probe_id = probe_meta.get("probe_id") if isinstance(probe_meta, dict) else None
        auto = isinstance(probe_meta, dict) and not cost.get("gpu") and not cost.get("human")
        if probe_id == "P0_SAVED_WAV" and auto and sentences:
            candidate = probe_p0_saved_wav(project, gate.get("baseline"), gate_folder, sentences)
            probe = _cached_probe(project, events, candidate, model_id, append)
        elif probe_id == "P3_REF_QC" and auto:
            candidate = probe_p3_ref_qc(project)
            probe = _cached_probe(project, events, candidate, model_id, append)
        elif probe_id == "P7_LATENCY_DECOMP" and auto:
            candidate = probe_p7_latency_decomp(project, gate)
            probe = _cached_probe(project, events, candidate, model_id, append)
        if probe:
            probes.append(probe)
        # P3 은 0-GPU 자동 — P0 결과가 기준 정상이어도 참조 QC 를 보조로 확인한다(§7.1-4)
        if probe_id == "P0_SAVED_WAV" and auto:
            p3 = _cached_probe(project, events, probe_p3_ref_qc(project), model_id, append)
            probes.append(p3)
            if p3.get("result") == "ref_quality_fail" and not any(item.get("code") == "CLARITY_DROP" for item in codes):
                auxiliary = failure_codes.build_failure_code(
                    "CLARITY_DROP",
                    model_id=model_id, gate_baseline=gate.get("baseline"), dataset_version=dataset_version,
                    gate_folder=gate_folder,
                    scope={"kind": "reference", "model_id": model_id},
                    evidence={"source": "P3_REF_QC", "verdict": p3.get("verdict"), "failed_checks": p3.get("failed_checks"),
                              "reasons": (p3.get("reasons") or [])[:5], "measured": p3.get("measured")},
                )
                secondary = failure_codes.sort_failure_codes([*secondary, auxiliary])

    # --- 사람이 돌린 GPU 프로브: 방금 합성한 기준음(P1)이 저장된 기준음(P0)보다 앞선다 ---
    base_probe, previews = _manual_probes(events, model_id, gate_folder, reference.get("current_sha256"))
    probes += [item for item in (base_probe, *previews.values()) if item]
    code = primary.get("code") if primary else None
    confirmed = bool(base_probe) and base_probe["result"] != "engine_error"
    if confirmed and code in _BASE_CHECKED_CODES:
        probe = base_probe
    checkpoint_branch = _weigh_previews(reply["checkpoints"], previews)

    # --- 프로브 결과로 유효 분기 결정 ---
    branch_token = _branch_token(code, probe) if primary else None
    if primary and (primary.get("disambiguation_probe") or {}).get("probe_id") == P2_CKPT_PREVIEW:
        branch_token = checkpoint_branch
    effective_primary = failure_codes.with_effective_branch(primary, branch_token) if primary else None
    if effective_primary is not None:
        _apply_muffled_branch(effective_primary, branch_token)
    effective = None
    if effective_primary:
        target = effective_primary.get("target_node")
        fallback = effective_primary.get("fallback_node")
        note = None
        if target != failure_codes.N3_CKPT and branch_token != checkpoint_branch:
            checkpoint_branch = None  # 체크포인트를 묻지 않는 처방이다
        params = dict(effective_primary.get("route_params") or {})
        if target == failure_codes.N3_CKPT:
            # 되감을 체크포인트가 없거나 들어 본 것이 모두 나쁘면 fallback(N3_TRAIN)으로 내려간다
            if not reply["checkpoints"]["available"]:
                target = failure_codes.N3_TRAIN
                note = "쓸 수 있는 체크포인트 없음 → N3_TRAIN" if reply["checkpoints"].get("error") or reply["checkpoints"]["pairs"] \
                    else "체크포인트 없음 → N3_TRAIN"
            elif checkpoint_branch == "all_checkpoints_bad":
                target = failure_codes.N3_TRAIN
                note = "이전 체크포인트가 모두 불량 → N3_TRAIN"
            else:
                params.update(probe_id=P2_CKPT_PREVIEW, next_action="probe")
        effective_primary["target_node"] = target
        effective_primary["fallback_node"] = fallback
        effective_primary["effective_target_node"] = target
        effective_primary["effective_fallback_node"] = fallback
        if note:
            params["note"] = note
        effective_primary["route_params"] = params
        effective = {
            "target_node": target,
            "fallback_node": fallback,
            "branch": branch_token,
            "checkpoint_branch": checkpoint_branch,
            "probe_id": (probe or {}).get("id") or (primary.get("disambiguation_probe") or {}).get("probe_id"),
            "note": note,
            "route_params": params,
        }

    # 기준이 정상인지 직접 확인하지 않은 채 재학습(15분 이상)으로 넘어가지 않게, 먼저 P1(약 10초)을 권한다
    target = effective["target_node"] if effective else None
    if code in _BASE_CHECKED_CODES and sentences and gate_folder and not confirmed and branch_token != "base_muffled":
        reply["manual_probe"] = {
            "probe_id": P1_BASE_REPRO, "gate_folder": gate_folder, "sentences": sentences[:1],
            "last_error": base_probe.get("error") if base_probe else None,
        }
        if target == failure_codes.N3_TRAIN and checkpoint_branch != "all_checkpoints_bad":
            reply["retrain"] = {"allowed": False, "reason": _RETRAIN_BLOCKED}

    links = build_links(model_id, primary, effective_primary, gate, secondary, probe, dataset_version)
    if not reply["retrain"]["allowed"]:
        for link in links:
            if link["node"] == failure_codes.N3_TRAIN:
                link.update(disabled=True, disabled_reason=_RETRAIN_BLOCKED)

    # --- 루프 차단기 (routing_log.jsonl + routing_hold.json) ---
    holds = load_holds(project)
    hold = holds.get(model_id) if isinstance(holds.get(model_id), dict) else None
    if hold and hold.get("evidence_token") != token and append:
        append_routing_log(project, {"event": "evidence_changed", "model_id": model_id,
                                     "from": hold.get("evidence_token"), "to": token})
        holds.pop(model_id, None)
        save_holds(project, holds)
        hold = None
    count = 0
    status = "ok"
    if primary is not None:
        if hold and hold.get("evidence_token") == token:
            status = "hold_blocked"
            count = int(hold.get("count") or 1)
        else:
            emission = f"{gate.get('at')}|{source_kind}"
            plan = failure_codes.next_loop_state(
                events, model_id=model_id, code=primary.get("code"), target_node=primary.get("target_node"),
                evidence_token=token, emission=emission, loop_limit=loop_limit,
            )
            count = plan["count"]
            status = "routed"
            if plan["status"] == "hold_blocked":
                status = "hold_blocked"
            if append and plan["new"]:
                route_entry = {
                    "event": "route", "model_id": model_id, "code": primary.get("code"),
                    "target_node": primary.get("target_node"), "fallback_node": primary.get("fallback_node"),
                    "effective_target_node": effective.get("target_node") if effective else None,
                    "severity": primary.get("severity"), "evidence_token": token, "emission": emission,
                    "probe": ({"id": probe.get("id"), "result": probe.get("result"), "inputs_sha256": probe.get("inputs_sha256")}
                              if probe else None),
                    "source": source_kind, "count": count, "status": status,
                }
                append_routing_log(project, route_entry)
                events.append(route_entry)
                if status == "hold_blocked":
                    hold = {
                        "code": primary.get("code"), "target_node": primary.get("target_node"),
                        "count": count, "evidence_token": token, "since": registry.now(),
                        "message": failure_codes.hold_message(count, plan.get("reason")),
                        "checklist": failure_codes.checklist_for(primary.get("code")),
                        "reason": plan.get("reason"),
                    }
                    holds[model_id] = hold
                    save_holds(project, holds)
                    append_routing_log(project, {"event": "hold_set", "model_id": model_id, "code": primary.get("code"),
                                                 "target_node": primary.get("target_node"), "count": count,
                                                 "evidence_token": token, "reason": plan.get("reason")})
                elif plan.get("evidence_changed"):
                    append_routing_log(project, {"event": "evidence_changed", "model_id": model_id, "to": token})
    elif gate.get("passed") and guard.get("baseline_stale"):
        status = "baseline_stale"
    elif gate.get("passed"):
        status = "ok"

    if status == "hold_blocked":
        if not hold:
            hold = {
                "code": primary.get("code") if primary else None,
                "target_node": primary.get("target_node") if primary else None,
                "count": count, "evidence_token": token, "since": registry.now(),
                "message": failure_codes.hold_message(count, None),
                "checklist": failure_codes.checklist_for(primary.get("code")) if primary else [],
            }
        hold = {**hold, "active": True}
    else:
        hold = None

    reply.update({
        "status": status, "primary": primary, "secondary": secondary,
        "effective_primary": effective_primary, "effective": effective,
        "probe": probe, "probes": probes, "sentences": sentences, "links": links,
        "hold": hold, "count": count,
    })
    reply["headline"] = _headline(model_id, primary, effective, gate, probe, guard, reference, metrics, status, hold)
    return reply


def _cached_probe(project: Project, events: list[dict], probe: dict, model_id: str, append: bool) -> dict:
    """같은 입력 해시의 프로브가 원장에 있으면 다시 재지 않는다(캐시)."""
    inputs = probe.get("inputs_sha256")
    if inputs:
        for event in reversed(events):
            if event.get("event") != "probe":
                continue
            cached = event.get("probe") if isinstance(event.get("probe"), dict) else None
            if cached and cached.get("id") == probe.get("id") and cached.get("inputs_sha256") == inputs:
                return {**cached, "cached": True}
    if append:
        entry = append_routing_log(project, {"event": "probe", "model_id": model_id, "probe": probe})
        events.append(entry)
    return probe
