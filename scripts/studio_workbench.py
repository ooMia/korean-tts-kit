#!/usr/bin/env python3
"""심화 워크벤치의 ② Voice Spec & Dataset QC · ③ Training & Experiments · ④ Eval & Canary 탭이 부르는 API.

studio_api.Studio.answer() 가 자기 라우트에 없는 /api/* 요청을 이 모듈로 넘긴다.
규칙 판정은 새로 만들지 않고 기존 원천(bundle_cli · intake · gate_check · promote · quality_gate_cli)을
그대로 부른다. 대부분 읽기 전용이고, 바꾸는 것(번들 가져오기 · 카나리)만 Studio.busy 를 함께 쓴다.

  GET  /api/voice-spec                        참조 음성 실측과 품질 게이트(11항목) 기준
  GET  /api/dataset                           데이터 스냅샷 목록 · 최신 스냅샷 · 작업용 번들 검증·게이트
  GET  /api/dataset/takes?kind=train|eval     문장별 take 이력과 품질 결과
  POST /api/dataset/validate                  번들(또는 최신 스냅샷 번들) 검증
  GET  /api/bundle                            data/studio/pipeline_bundle.json 상태·게이트·아티팩트
  POST /api/bundle/import-recordings          recordings.jsonl 본문 → 번들에 병합 (413/422/409)
  POST /api/bundle/import                     pipeline_bundle.json 본문 병합 (413/422/409)
  GET  /api/runs/config                       canary.json 학습 파라미터(읽기 전용, 경로·명령 제외)
  GET  /api/runs                              data/runs/*/job.json 실행 이력
  GET  /api/runs/<id>                         실행 하나의 job.json · job.log 꼬리(≤40줄)
  GET  /api/models/<id>/gate                  자동 게이트 결과(파일 기반, 게이트 전 gate: null) + 버튼 준비 상태
  GET  /api/models/<id>/regression?baseline=  기준 모델과의 회귀 지표 · 청취 승인 요약(미측정=null)
  GET  /api/models/<id>/routing?baseline=     실패 회귀 라우팅 — 권장 조치·0-GPU 프로브·루프 차단기·탭 링크
  POST /api/models/<id>/canary                카나리 비중 10 → 50 → 100

오류 계약: 404 없는 모델·실행·질의, 409 조건 미충족·충돌·손상, 422 형식 오류, 413 본문 초과.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
import wave
from pathlib import Path
from urllib.parse import parse_qs

import intake
import failure_router
import promote
import registry
import studio_api
from prepare_prompts import wav_info, write_atomic
from quality_gate_cli import (
    ACTIVE_RMS_FAIL_DB,
    ACTIVE_RMS_RECOMMEND_HIGH_DBFS,
    ACTIVE_RMS_RECOMMEND_LOW_DBFS,
    ACTIVE_RMS_WARN_DB,
    BAND_CUTOFF_HZ,
    BAND_FAIL_DB,
    BAND_WARN_DB,
    BASELINE_MIN_SAMPLES,
    CLARITY_FAIL_DB,
    CLARITY_WARN_DB,
    CLIP_ABS,
    DC_OFFSET_WARN,
    DEFAULT_MAX_SEC,
    DEFAULT_MIN_SEC,
    INTERNAL_SILENCE_WARN_MS,
    PAD_FAIL_MS,
    PAD_WARN_MS,
    PEAK_FAIL_DBFS,
    PEAK_WARN_DBFS,
    RMS_FAIL_DBFS,
    RMS_WARN_DBFS,
    SNR_FAIL_DB,
    SNR_WARN_DB,
    analyze_wav,
)
from registry import Stop

# studio/scripts/bundle_cli.py — 번들 검증·게이트·병합의 Python 쪽 유일한 원천
_BUNDLE_DIR = str(registry.ROOT / "studio" / "scripts")
if _BUNDLE_DIR not in sys.path:
    sys.path.append(_BUNDLE_DIR)
import bundle_cli  # noqa: E402

QUALITY_IDS = (
    "clipping", "volume", "duration", "padding", "snr",
    "peak", "clarity", "active_rms", "bandwidth", "dc_offset", "internal_silence",
)
LICENSES = ["Apache-2.0", "MIT", "CC-BY-4.0", "CC0-1.0"]
STUDIO_BUNDLE = ("studio", "pipeline_bundle.json")
CONFLICT_CODES = {"artifact_conflict", "prompt_conflict", "id_conflict"}
_QUALITY_CACHE: dict[tuple[str, int, int], dict] = {}


def _quality_term() -> dict:
    return {
        "clip_abs": CLIP_ABS,
        "rms_fail_dbfs": RMS_FAIL_DBFS,
        "rms_warn_dbfs": RMS_WARN_DBFS,
        "min_sec": DEFAULT_MIN_SEC,
        "max_sec": DEFAULT_MAX_SEC,
        "pad_fail_ms": PAD_FAIL_MS,
        "pad_warn_ms": PAD_WARN_MS,
        "snr_fail_db": SNR_FAIL_DB,
        "snr_warn_db": SNR_WARN_DB,
        "peak_warn_dbfs": PEAK_WARN_DBFS,
        "peak_fail_dbfs": PEAK_FAIL_DBFS,
        "clarity_warn_db": CLARITY_WARN_DB,
        "clarity_fail_db": CLARITY_FAIL_DB,
        "active_rms_warn_db": ACTIVE_RMS_WARN_DB,
        "active_rms_fail_db": ACTIVE_RMS_FAIL_DB,
        "active_rms_recommend_low_dbfs": ACTIVE_RMS_RECOMMEND_LOW_DBFS,
        "active_rms_recommend_high_dbfs": ACTIVE_RMS_RECOMMEND_HIGH_DBFS,
        "baseline_min_samples": BASELINE_MIN_SAMPLES,
        "band_cutoff_hz": BAND_CUTOFF_HZ,
        "band_warn_db": BAND_WARN_DB,
        "band_fail_db": BAND_FAIL_DB,
        "dc_offset_warn": DC_OFFSET_WARN,
        "internal_silence_warn_ms": INTERNAL_SILENCE_WARN_MS,
    }


def _query(query: str, name: str, default: str | None = None) -> str | None:
    found = parse_qs(query or "", keep_blank_values=True).get(name)
    return found[-1] if found else default


# --- 진입점 --------------------------------------------------------------------------------


def answer(studio, method: str, path: str, query: str, headers, read):
    """studio_workbench 라우트를 처리한다. 못 찾으면 405/404 Problem."""
    routes = (
        ("GET", r"/api/voice-spec", lambda: studio_api.Reply(voice_spec(studio))),
        ("GET", r"/api/dataset", lambda: studio_api.Reply(dataset(studio))),
        ("GET", r"/api/dataset/takes", lambda: studio_api.Reply(dataset_takes(studio, query))),
        ("POST", r"/api/dataset/validate", lambda: studio_api.Reply(dataset_validate(studio, read(studio_api.MAX_JSON)))),
        ("GET", r"/api/bundle", lambda: studio_api.Reply(bundle_status(studio))),
        ("POST", r"/api/bundle/import-recordings",
         lambda: studio_api.Reply(bundle_import_recordings(studio, query, read(studio_api.MAX_JSON)))),
        ("POST", r"/api/bundle/import", lambda: studio_api.Reply(bundle_import(studio, read(studio_api.MAX_JSON)))),
        ("GET", r"/api/runs/config", lambda: studio_api.Reply(runs_config(studio))),
        ("GET", r"/api/runs", lambda: studio_api.Reply(runs(studio))),
        ("GET", r"/api/runs/([\w.-]+)", lambda run: studio_api.Reply(run_detail(studio, run))),
        ("GET", r"/api/models/([\w.-]+)/gate", lambda model: studio_api.Reply(model_gate(studio, model))),
        ("GET", r"/api/models/([\w.-]+)/regression",
         lambda model: studio_api.Reply(model_regression(studio, model, query))),
        ("GET", r"/api/models/([\w.-]+)/routing",
         lambda model: studio_api.Reply(model_routing(studio, model, query))),
        ("POST", r"/api/models/([\w.-]+)/canary",
         lambda model: studio_api.Reply(model_canary(studio, model, read(studio_api.MAX_JSON)))),
    )
    found = [(verb, match, action) for verb, pattern, action in routes if (match := re.fullmatch(pattern, path))]
    for verb, match, action in found:
        if verb == method:
            try:
                return action(*match.groups())
            except Stop as exc:
                raise studio_api.Problem(409, str(exc)) from exc
            except studio_api.Problem:
                raise
    if found:
        raise studio_api.Problem(405, "이 주소에서는 할 수 없는 요청이다.")
    raise studio_api.Problem(404, "없는 주소다.")


# --- ② Voice Spec & Dataset QC ---------------------------------------------------------------


def voice_spec(studio) -> dict:
    """참조 음성 실측(파일 헤더)과 품질 게이트(11항목) 기준. 값은 quality_gate_cli 상수에서 읽는다."""
    project = studio.project
    ref_audio = studio.voice["ref_audio"]
    ref = {"exists": False, "duration_sec": None, "sample_rate": None, "channels": None, "bit_depth": None}
    if ref_audio.is_file():
        ref["exists"] = True
        try:
            with wave.open(str(ref_audio), "rb") as wf:
                rate = wf.getframerate()
                ref.update(
                    duration_sec=round(wf.getnframes() / rate, 3) if rate > 0 else None,
                    sample_rate=rate or None,
                    channels=wf.getnchannels(),
                    bit_depth=wf.getsampwidth() * 8,
                )
        except (wave.Error, OSError, EOFError):
            ref["readable"] = False
    return {
        "ref": ref,
        "ref_text": studio.voice["ref_text"].is_file(),
        "limits": {
            "min_sec": DEFAULT_MIN_SEC,
            "max_sec": DEFAULT_MAX_SEC,
            "channels": 1,
            "bit_depth": 16,
            "target_sr": [24000, 44100],
        },
        "quality_ids": list(QUALITY_IDS),
        "thresholds": _quality_term(),
        "licenses": list(LICENSES),
        "speaker": studio_api.SPEAKER,
    }


def _studio_bundle_path(project) -> Path:
    return project.data.joinpath(*STUDIO_BUNDLE)


def _empty_gates() -> dict:
    return bundle_cli.compute_stage_gates(None)


def _bundle_status(project, *, with_artifacts: bool = False) -> dict:
    path = _studio_bundle_path(project)
    if not path.is_file():
        reply = {
            "exists": False, "valid": False, "errors": [], "warnings": [],
            "gates": _empty_gates(), "artifacts_count": 0, "prompts_count": 0,
        }
        if with_artifacts:
            reply["artifacts"] = []
        return reply
    try:
        bundle = bundle_cli.load_bundle(path)
    except bundle_cli.InputError as exc:
        reply = {
            "exists": True, "valid": False,
            "errors": [{"code": "invalid_bundle", "message": str(exc)}], "warnings": [],
            "gates": _empty_gates(), "artifacts_count": 0, "prompts_count": 0,
        }
        if with_artifacts:
            reply["artifacts"] = []
        return reply
    validation = bundle_cli.validate_bundle(bundle)
    gates = bundle_cli.compute_stage_gates(bundle, validation)
    artifacts = bundle.get("artifacts") if isinstance(bundle.get("artifacts"), list) else []
    reply = {
        "exists": True,
        "valid": validation["valid"],
        "errors": validation["errors"],
        "warnings": validation["warnings"],
        "gates": gates,
        "artifacts_count": len(artifacts),
        "prompts_count": len(bundle.get("prompts")) if isinstance(bundle.get("prompts"), list) else 0,
    }
    if with_artifacts:
        reply["artifacts"] = [item for item in artifacts if isinstance(item, dict)]
    return reply


def _prompts_count(project) -> int:
    path = project.data / "prompts" / "prompts.jsonl"
    if not path.is_file():
        return 0
    try:
        return sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
    except OSError:
        return 0


def _snapshot_summary(folder: Path) -> dict:
    """verify_snapshot 으로 확인한 스냅샷 하나의 요약. 손상되면 Stop(→409)이 그대로 올라간다."""
    bundle = intake.verify_snapshot(folder)
    artifacts = [item for item in bundle.get("artifacts", []) if isinstance(item, dict)]
    usable = [item for item in artifacts if item.get("status") in bundle_cli.USABLE_STATUSES]
    report: dict = {}
    report_path = folder / "intake_report.json"
    if report_path.is_file():
        try:
            loaded = json.loads(report_path.read_text(encoding="utf-8"))
            report = loaded if isinstance(loaded, dict) else {}
        except (OSError, ValueError):
            report = {}
    removed = report.get("removed", 0)
    added = report.get("added", [])
    return {
        "name": folder.name,
        "created_at": bundle.get("created_at") or "",
        "train": sum(1 for item in usable if item.get("split") == "train"),
        "val": sum(1 for item in usable if item.get("split") == "val"),
        "added": len(added) if isinstance(added, list) else int(added or 0),
        "removed": removed if isinstance(removed, int) else len(removed or []),
        "held_count": len(report.get("held", [])) if isinstance(report.get("held"), list) else 0,
        "prompts_count": len(bundle.get("prompts", [])) if isinstance(bundle.get("prompts"), list) else 0,
        "previous": report.get("previous"),
    }


def dataset(studio) -> dict:
    project = studio.project
    folders = intake.snapshots(project)
    snapshots = [_snapshot_summary(folder) for folder in folders]
    latest = snapshots[-1]["name"] if snapshots else None
    return {
        "snapshots": snapshots,
        "latest": latest,
        "prompts_count": _prompts_count(project),
        "bundle": _bundle_status(project),
    }


def _quality_of_report(report: dict) -> dict:
    return {
        "verdict": report.get("status", "pass"),
        "verdict_label": report.get("verdict", report.get("status", "")),
        "checks": report.get("checks", []),
        "reasons": report.get("reasons", []),
    }


def _analyze_cached(path: Path) -> dict:
    """기존 행(quality_gate 가 없는 옛 기록)이나 평가 take 는 조회 시 계산하고 (경로, 크기, mtime) 로 캐시한다."""
    try:
        stat = path.stat()
    except OSError as exc:
        raise ValueError(f"파일이 없다: {path.name}") from exc
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    if key in _QUALITY_CACHE:
        return _QUALITY_CACHE[key]
    report = analyze_wav(path)
    _QUALITY_CACHE[key] = report
    if len(_QUALITY_CACHE) > 512:
        _QUALITY_CACHE.clear()
        _QUALITY_CACHE[key] = report
    return report


def _take_quality(studio, kind: str, item: dict) -> dict:
    """행에 저장된 quality_gate 우선, 없으면 파일에서 계산. 읽을 수 없으면 verdict 'unknown'."""
    stored = item.get("stored")
    if isinstance(stored, dict) and stored.get("verdict"):
        return {
            "verdict": stored.get("verdict"),
            "checks": stored.get("checks", []),
            "reasons": stored.get("reasons", []),
        }
    path: Path | None = item.get("path")
    if path is None:
        return {"verdict": "unknown", "checks": [], "reasons": []}
    try:
        return _quality_of_report(_analyze_cached(path))
    except ValueError as exc:
        return {"verdict": "unknown", "checks": [], "reasons": [{"id": "file", "label": "파일", "status": "fail", "detail": str(exc)}]}


def dataset_takes(studio, query: str) -> dict:
    kind = _query(query, "kind", "train")
    if kind not in ("train", "eval"):
        raise studio_api.Problem(404, "질의 kind 는 train 또는 eval 이어야 한다.", code="not_found")
    raw = studio._takes(kind)
    rows_by_key: dict[tuple[str, int], dict] = {}
    if kind == "train":
        for row in studio._rows():
            try:
                rows_by_key[(str(row.get("prompt_id")), int(row.get("take") or 1))] = {
                    "stored": row.get("quality_gate"), "path": studio.inbox / (row.get("filename") or ""),
                }
            except (TypeError, ValueError):
                continue
        for path, row in studio._imported_rows():
            try:
                rows_by_key.setdefault((str(row.get("prompt_id")), int(row.get("take") or 1)), {
                    "stored": row.get("quality_gate"), "path": path.parent / (row.get("filename") or row.get("audio") or ""),
                })
            except (TypeError, ValueError):
                continue
    out: dict[str, list[dict]] = {}
    for number, items in raw.items():
        listing = []
        for item in items:
            filename = item.get("filename") or ""
            if kind == "train":
                extra = rows_by_key.get((number, int(item["take"])), {})
                path = extra.get("path") or (studio.inbox / filename)
                entry = {"path": path, "stored": extra.get("stored")}
            else:
                path = studio.voice["human"] / filename
                entry = {"path": path, "stored": None}
            quality = _take_quality(studio, kind, entry)
            duration = item.get("duration_sec")
            created = item.get("created_at") or ""
            if path.is_file():
                if duration is None:
                    info = wav_info(path)
                    duration = round(info[0], 3) if info else None
                if not created:
                    try:
                        created = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(path.stat().st_mtime))
                    except OSError:
                        created = ""
            listing.append({
                "take": item["take"],
                "filename": filename,
                "accepted": bool(item.get("accepted")),
                "adopted": bool(item.get("accepted")),
                "created_at": created,
                "duration_sec": duration,
                "read_only": bool(item.get("read_only", False)),
                "source": item.get("source"),
                "quality": quality,
            })
        out[number] = listing
    return {"kind": kind, "takes": out, "quality_ids": list(QUALITY_IDS)}


def _parse_json_body(body: bytes, what: str = "본문"):
    text = body.decode("utf-8-sig", errors="strict") if body else ""
    if not text.strip():
        return None
    try:
        fields = json.loads(text)
    except ValueError as exc:
        raise studio_api.Problem(422, f"{what}이 JSON 이 아니다: {exc}") from exc
    return fields


def dataset_validate(studio, body: bytes) -> dict:
    """본문 {bundle: …} 또는 빈 본문(최신 스냅샷 번들). 검증 결과 자체는 200 valid:false 로 돌려준다."""
    project = studio.project
    fields = _parse_json_body(body)
    if fields is None or fields == {}:
        folders = intake.snapshots(project)
        if folders:
            bundle = intake.verify_snapshot(folders[-1])
            source = folders[-1].name
        else:
            bundle = None
            path = _studio_bundle_path(project)
            source = "data/studio/pipeline_bundle.json"
            if path.is_file():
                bundle = bundle_cli.load_bundle(path)
        if bundle is None:
            raise studio_api.Problem(409, "검증할 번들이 없다. 스냅샷을 만들거나 recordings.jsonl 을 가져온다.")
    else:
        if not isinstance(fields, dict):
            raise studio_api.Problem(422, "본문은 {\"bundle\": …} JSON 객체여야 한다.")
        if "bundle" in fields:
            bundle = fields["bundle"]
        elif "format" in fields or "artifacts" in fields:
            bundle = fields
            source = "request"
        else:
            raise studio_api.Problem(422, "본문은 {\"bundle\": …} 이어야 한다.")
        source = "request"
    validation = bundle_cli.validate_bundle(bundle)
    gates = bundle_cli.compute_stage_gates(bundle, validation)
    return {
        "valid": validation["valid"],
        "errors": validation["errors"],
        "warnings": validation["warnings"],
        "gates": gates,
        "source": source,
    }


def bundle_status(studio) -> dict:
    return _bundle_status(studio.project, with_artifacts=True)


def _load_rows(text: str) -> list[dict]:
    """recordings.jsonl 본문을 bundle_cli.load_recordings_jsonl 로 읽는다(같은 규칙·같은 오류 문구)."""
    handle, name = tempfile.mkstemp(suffix=".jsonl")
    path = Path(name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="") as file:
            file.write(text)
        return bundle_cli.load_recordings_jsonl(path)
    except bundle_cli.InputError as exc:
        # 오류 문구에 임시 파일 경로가 들어가지 않게 파일 이름만 남긴다
        raise studio_api.Problem(422, str(exc).replace(str(path), "recordings.jsonl")) from exc
    finally:
        path.unlink(missing_ok=True)


def _save_bundle(project, bundle: dict) -> dict:
    path = _studio_bundle_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, json.dumps(bundle, ensure_ascii=False, indent=2) + "\n")
    validation = bundle_cli.validate_bundle(bundle)
    return {
        "valid": validation["valid"],
        "errors": validation["errors"],
        "warnings": validation["warnings"],
        "gates": bundle_cli.compute_stage_gates(bundle, validation),
    }


def _conflict_or_422(result: dict):
    errors = result.get("errors", []) if isinstance(result, dict) else []
    details = [str(item.get("message", item)) for item in errors[:8] if isinstance(item, dict)]
    codes = {item.get("code") for item in errors if isinstance(item, dict)}
    if codes & CONFLICT_CODES:
        raise studio_api.Problem(409, "이미 있는 번들과 충돌한다: " + (details[0] if details else "같은 키의 내용이 다르다"), details=details)
    raise studio_api.Problem(422, "번들을 병합할 수 없다: " + (details[0] if details else "형식 오류"), details=details)


def bundle_import_recordings(studio, query: str, body: bytes) -> dict:
    """recordings.jsonl 본문(≤4MB)을 data/studio/pipeline_bundle.json 에 병합한다."""
    raw_ratio = _query(query, "split_ratio", "0.1")
    raw_seed = _query(query, "seed", "42")
    try:
        ratio = float(raw_ratio)
        seed = int(raw_seed)
    except (TypeError, ValueError) as exc:
        raise studio_api.Problem(422, "질의 split_ratio(0~1)와 seed(정수)가 올바르지 않다.") from exc
    if not 0.0 <= ratio < 1.0:
        raise studio_api.Problem(422, "split_ratio 는 0 이상 1 미만이어야 한다.")
    try:
        text = body.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise studio_api.Problem(422, f"recordings.jsonl 은 UTF-8 텍스트여야 한다: {exc}") from exc
    if not text.strip():
        raise studio_api.Problem(422, "본문이 비어 있다. recordings.jsonl 내용을 보낸다.")
    rows = _load_rows(text)
    project = studio.project
    with studio.busy:
        if studio.running:
            raise studio_api.Problem(409, "학습이나 평가가 돌고 있다. 끝난 뒤에 번들을 가져온다.")
        existing = _bundle_status(project, with_artifacts=True)
        target = _studio_bundle_path(project)
        base = bundle_cli.load_bundle(target) if target.is_file() else bundle_cli.new_bundle("studio")
        if not isinstance(base, dict):
            base = bundle_cli.new_bundle("studio")
        try:
            incoming = bundle_cli.import_recordings(
                bundle_cli.new_bundle("import"), rows, stage="1", media_dir=None,
                no_hash=False, split_ratio=ratio, seed=seed,
            )
        except bundle_cli.InputError as exc:
            raise studio_api.Problem(422, str(exc)) from exc
        except bundle_cli.ValidationError as exc:
            details = [str(item.get("message", item)) for item in exc.errors[:8]]
            raise studio_api.Problem(422, "recordings.jsonl 행이 번들 규칙에 맞지 않다: " + (details[0] if details else str(exc)), details=details) from exc
        result = bundle_cli.merge_bundles(base, incoming)
        if not result.get("ok"):
            _conflict_or_422(result)
        merged = result["bundle"]
        saved = _save_bundle(project, merged)
        before_prompts = len(base.get("prompts", [])) if isinstance(base.get("prompts"), list) else 0
        after_prompts = len(merged.get("prompts", [])) if isinstance(merged.get("prompts"), list) else 0
        return {
            "bundle": "data/studio/pipeline_bundle.json",
            "rows": len(rows),
            "added": result["added"],
            "skipped": result["skipped"],
            "prompts_added": max(0, after_prompts - before_prompts),
            "artifacts_count": len(merged.get("artifacts", [])),
            "split_ratio": ratio,
            "seed": seed,
            "valid": saved["valid"],
            "errors": saved["errors"],
            "warnings": saved["warnings"],
            "gates": saved["gates"],
            "previous": existing.get("exists") and existing.get("valid"),
        }


def bundle_import(studio, body: bytes) -> dict:
    """pipeline_bundle.json 본문을 data/studio/pipeline_bundle.json 에 병합한다."""
    fields = _parse_json_body(body, "번들")
    if fields is None:
        raise studio_api.Problem(422, "본문이 비어 있다. pipeline_bundle.json 내용을 보낸다.")
    if not isinstance(fields, dict):
        raise studio_api.Problem(422, "번들은 JSON 객체여야 한다.")
    project = studio.project
    with studio.busy:
        if studio.running:
            raise studio_api.Problem(409, "학습이나 평가가 돌고 있다. 끝난 뒤에 번들을 가져온다.")
        target = _studio_bundle_path(project)
        base = bundle_cli.load_bundle(target) if target.is_file() else bundle_cli.new_bundle("studio")
        if not isinstance(base, dict):
            base = bundle_cli.new_bundle("studio")
        result = bundle_cli.merge_bundles(base, fields)
        if not result.get("ok"):
            _conflict_or_422(result)
        merged = result["bundle"]
        saved = _save_bundle(project, merged)
        return {
            "bundle": "data/studio/pipeline_bundle.json",
            "added": result["added"],
            "skipped": result["skipped"],
            "artifacts_count": len(merged.get("artifacts", [])),
            "valid": saved["valid"],
            "errors": saved["errors"],
            "warnings": saved["warnings"],
            "gates": saved["gates"],
        }


# --- ③ Training & Experiments ----------------------------------------------------------------


def runs_config(studio) -> dict:
    """scripts/canary.json 의 학습·평가 파라미터를 읽기 전용으로 돌려준다. 로컬 경로·GPU 명령은 뺀다."""
    config = studio.project.config
    engine = config.get("engine", {}) if isinstance(config.get("engine"), dict) else {}
    gateway = config.get("gateway", {}) if isinstance(config.get("gateway"), dict) else {}
    return {
        "read_only": True,
        "retrain": dict(config.get("retrain", {})),
        "intake": dict(config.get("intake", {})),
        "gate": dict(config.get("gate", {})),
        "approval": dict(config.get("approval", {})),
        "engine": {key: engine.get(key) for key in ("version", "device", "is_half", "ports", "start_timeout_sec", "load_timeout_sec")},
        "gateway": {
            key: gateway.get(key)
            for key in ("port", "sync_budget_sec", "canary_timeout_sec", "sync_max_chars", "job_max_chars", "max_requests", "max_consecutive_failures")
        },
        "voice": {key: config.get("voice", {}).get(key) for key in ("ref_audio", "ref_text", "human")},
    }


def _run_steps(job: dict) -> list[dict]:
    steps = job.get("steps") if isinstance(job.get("steps"), dict) else {}
    listing = []
    for name, item in steps.items():
        if not isinstance(item, dict):
            continue
        listing.append({
            "name": str(name),
            "seconds": round(float(item.get("seconds") or 0), 2),
            "peak_mib": int(item.get("peak_mib") or 0),
        })
    return listing


def _run_summary(project, folder: Path) -> dict | None:
    try:
        job = json.loads((folder / "job.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(job, dict):
        return None
    steps = _run_steps(job)
    model_id = str(job.get("model_id") or folder.name)
    registered = job.get("status") == "registered" and Path(project.models / model_id / "manifest.json").is_file()
    return {
        "id": folder.name,
        "model_id": model_id,
        "dataset_version": job.get("dataset_version"),
        "status": job.get("status") or "unknown",
        "started_at": job.get("started_at") or "",
        "error": job.get("error"),
        "total_seconds": round(sum(step["seconds"] for step in steps), 2),
        "peak_mib": max((step["peak_mib"] for step in steps), default=0),
        "registered": bool(registered),
        "steps": steps,
        "has_log": (folder / "job.log").is_file(),
    }


def runs(studio) -> dict:
    project = studio.project
    root = project.data / "runs"
    found = []
    if root.is_dir():
        for folder in root.iterdir():
            if not folder.is_dir() or folder.name.startswith("."):
                continue
            summary = _run_summary(project, folder)
            if summary is not None:
                found.append(summary)
    found.sort(key=lambda item: (item["started_at"] or "", item["id"]), reverse=True)
    return {"runs": found}


def _tail(path: Path, lines: int) -> list[str]:
    if not path.is_file():
        return []
    try:
        size = path.stat().st_size
        with path.open("rb") as file:
            if size > 65536:
                file.seek(size - 65536)
                chunk = file.read()
                text = chunk.decode("utf-8", errors="replace")
                text = text.split("\n", 1)[-1] if "\n" in text else text
            else:
                text = file.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    return text.splitlines()[-lines:]


def run_detail(studio, run_id: str) -> dict:
    project = studio.project
    root = (project.data / "runs").resolve()
    folder = (root / run_id).resolve()
    try:
        folder.relative_to(root)
    except ValueError as exc:
        raise studio_api.Problem(404, f"없는 실행이다: {run_id}", code="not_found") from exc
    job_path = folder / "job.json"
    if not job_path.is_file():
        raise studio_api.Problem(404, f"없는 실행이다: {run_id}", code="not_found")
    try:
        job = json.loads(job_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise studio_api.Problem(409, f"실행 기록을 읽을 수 없다: {job_path.name} ({exc})") from exc
    summary = _run_summary(project, folder) or {}
    return {
        "job": job if isinstance(job, dict) else {},
        "summary": summary,
        "log_tail": _tail(folder / "job.log", studio_api.LOG_LINES),
        "log_lines": studio_api.LOG_LINES,
    }


# --- ④ Eval & Canary -------------------------------------------------------------------------


def _gate_brief(record) -> dict | None:
    if not isinstance(record, dict):
        return None
    return {key: record.get(key) for key in ("passed", "baseline", "at", "reasons", "cer", "rtf", "p95_sec", "folder")}


def _read_gate_file(project, record: dict) -> dict | None:
    """manifest 의 folder 아래 gate.json 을 읽는다. data/gates 밖을 가리키면 읽지 않는다."""
    folder = record.get("folder")
    if not isinstance(folder, str) or not folder:
        return None
    gates_root = (project.data / "gates").resolve()
    path = (project.root / folder / "gate.json").resolve()
    try:
        path.relative_to(gates_root)
    except ValueError:
        return None
    if not path.is_file():
        return None
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return loaded if isinstance(loaded, dict) else None


def _ready_state(project, model: str, state: dict) -> dict:
    """카나리·승격 버튼을 누를 수 있는지 promote.require 규칙 그대로 미리 판정한다(UI 는 결과만 표시)."""
    steps = promote.STEPS  # (0, 10, 50, 100)
    canary_reasons: list[str] = []
    next_weight = None
    if model == state["prod"]:
        canary_reasons.append(f"이미 prod 다: {model}")
    else:
        same = model == state["canary"]
        if not same and state["canary_weight"]:
            canary_reasons.append(f"다른 카나리가 나가 있다: {state['canary']}. 먼저 카나리를 내린다.")
        weight = state["canary_weight"] if same else 0
        current = steps.index(weight) if weight in steps else 0
        if current + 1 < len(steps):
            next_weight = steps[current + 1]
        else:
            canary_reasons.append("이미 카나리 비중이 100% 다.")
        if next_weight is not None:
            try:
                promote.require(project, model, state["prod"], "gate", *(["listening"] if next_weight == 100 else []))
            except Stop as exc:
                canary_reasons.append(str(exc))
    canary_ready = next_weight is not None and not canary_reasons

    promote_reasons: list[str] = []
    if not (state["canary"] == model and state["canary_weight"]):
        promote_reasons.append(f"트래픽을 받는 카나리가 아니다: {model}. 먼저 카나리 10%로 내보낸다.")
    else:
        try:
            promote.require(project, model, state["prod"], "gate", "listening")
        except Stop as exc:
            promote_reasons.append(str(exc))
    promote_ready = not promote_reasons
    return {
        "next_canary_weight": next_weight,
        "canary_ready": canary_ready,
        "canary_reasons": canary_reasons,
        "promote_ready": promote_ready,
        "promote_reasons": promote_reasons,
        "rollback_available": bool(state["canary"] or state["previous_prod"]),
    }


def model_gate(studio, model: str) -> dict:
    project = studio.project
    studio._model(model)  # 없거나 형식이 틀리면 404
    manifest = registry.load_manifest(project, model)
    state = registry.load_state(project)
    summary = manifest.get("eval_summary") if isinstance(manifest.get("eval_summary"), dict) else {}
    record = summary.get("gate")
    gate, source = None, None
    if isinstance(record, dict):
        gate = dict(record)
        source = "manifest"
        file_gate = _read_gate_file(project, record)
        if file_gate is not None:
            gate.update(file_gate)
            source = "gate.json"
    ready = _ready_state(project, model, state)
    return {
        "model_id": manifest.get("model_id", model),
        "status": manifest.get("status"),
        "dataset_version": manifest.get("dataset_version"),
        "parent_model_id": manifest.get("parent_model_id"),
        "created_at": manifest.get("created_at"),
        "eval_summary": {"gate": _gate_brief(record), "listening": summary.get("listening")},
        "gate": gate,
        "gate_source": source,
        "is_prod": model == state["prod"],
        "is_canary": model == state["canary"],
        "canary_weight": state["canary_weight"] if model == state["canary"] else 0,
        "serving_prod": state["prod"],
        **ready,
    }


def _regression_rows(project, gate: dict) -> list[dict]:
    limits = gate.get("limits") if isinstance(gate.get("limits"), dict) else project.config.get("gate", {})
    cer = gate.get("cer") if isinstance(gate.get("cer"), dict) else {}
    rows = []

    def number(value):
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None

    cer_limit = number(limits.get("max_cer_increase"))
    cer_delta = number(cer.get("difference"))
    cer_value_ok = cer_delta is not None and cer_limit is not None and cer.get("candidate") is not None
    rows.append({
        "metric": "CER", "unit": "%", "baseline": number(cer.get("baseline")), "candidate": number(cer.get("candidate")),
        "delta": cer_delta, "interval": cer.get("interval"), "limit": cer_limit,
        "limit_label": f"증가 +{cer_limit}%p 이내" if cer_limit is not None else None,
        "pass": (cer_delta <= cer_limit) if cer_value_ok else None,
        "status": ("pass" if cer_delta <= cer_limit else "fail") if cer_value_ok else "not_evaluated",
    })
    rtf, rtf_limit = number(gate.get("rtf")), number(limits.get("max_rtf"))
    rtf_ok = rtf is not None and rtf_limit is not None
    rows.append({
        "metric": "RTF", "unit": "", "baseline": None, "candidate": rtf, "delta": None, "limit": rtf_limit,
        "limit_label": f"{rtf_limit} 이내" if rtf_limit is not None else None,
        "pass": (rtf <= rtf_limit) if rtf_ok else None,
        "status": ("pass" if rtf <= rtf_limit else "fail") if rtf_ok else "not_evaluated",
    })
    p95_sec, p95_limit = number(gate.get("p95_sec")), number(limits.get("max_p95_sec"))
    p95_ok = p95_sec is not None and p95_limit is not None
    rows.append({
        "metric": "p95", "unit": "초", "baseline": None, "candidate": p95_sec, "delta": None, "limit": p95_limit,
        "limit_label": f"{p95_limit}초 이내" if p95_limit is not None else None,
        "pass": (p95_sec <= p95_limit) if p95_ok else None,
        "status": ("pass" if p95_sec <= p95_limit else "fail") if p95_ok else "not_evaluated",
    })
    return rows


def model_regression(studio, model: str, query: str) -> dict:
    project = studio.project
    studio._model(model)
    state = registry.load_state(project)
    asked = _query(query, "baseline")
    baseline = asked or state["prod"]
    manifest = registry.load_manifest(project, model)
    summary = manifest.get("eval_summary") if isinstance(manifest.get("eval_summary"), dict) else {}
    record = summary.get("gate")
    listening = summary.get("listening") if isinstance(summary.get("listening"), dict) else None
    reply = {
        "candidate": model,
        "baseline": baseline,
        "baseline_is_prod": bool(baseline) and baseline == state["prod"],
        "comparable": False,
        "reason": None,
        "rows": [],
        "gate": None,
        "failures": [],
        "listening": listening,
        "listening_comparable": bool(listening and baseline and listening.get("baseline") == baseline),
    }
    if not baseline:
        reply["reason"] = "비교할 기준 모델이 없다(지금 쓰는 prod 모델이 없다)."
        return reply
    studio._model(baseline)  # 없는 기준 모델은 404
    if not isinstance(record, dict):
        reply["reason"] = "자동 게이트 결과가 아직 없다. 먼저 자동 평가를 실행한다."
        return reply
    gate = dict(record)
    file_gate = _read_gate_file(project, record)
    if file_gate is not None:
        gate.update(file_gate)
    reply["gate"] = _gate_brief(record)
    reply["rows"] = _regression_rows(project, gate)
    reply["failures"] = list(gate.get("reasons") or [])
    evaluated = gate.get("metrics_evaluated") if isinstance(gate.get("metrics_evaluated"), dict) else None
    reply["metrics_evaluated"] = {
        "cer": bool(evaluated.get("cer")) if evaluated else gate.get("cer") is not None,
        "rtf": bool(evaluated.get("rtf")) if evaluated else gate.get("rtf") is not None,
        "p95": bool(evaluated.get("p95")) if evaluated else gate.get("p95_sec") is not None,
    }
    reply["not_evaluated"] = [row["metric"] for row in reply["rows"] if row["status"] == "not_evaluated"]
    gate_baseline = gate.get("baseline")
    reply["gate_baseline"] = gate_baseline
    reply["baseline_guard"] = {
        "gate_baseline": gate_baseline,
        "requested_baseline": baseline,
        "requested_differs": bool(gate_baseline) and gate_baseline != baseline,
        "message": (
            f"화면 회귀 기준({baseline})이 게이트 기준({gate_baseline})과 다릅니다. "
            f"라우팅은 게이트 기준({gate_baseline})으로 판정합니다."
        ) if gate_baseline and gate_baseline != baseline else None,
    }
    if record.get("baseline") != baseline:
        reply["reason"] = f"자동 게이트의 비교 대상은 {record.get('baseline')} 이고 요청한 기준은 {baseline} 이다. 기준이 바뀌면 자동 평가를 다시 한다."
    else:
        reply["comparable"] = True
    return reply


def model_routing(studio, model: str, query: str) -> dict:
    """실패 회귀 라우팅 (§9 Phase A): 권장 회귀 조치·0-GPU 프로브·루프 차단기·대상 탭 링크."""
    studio._model(model)  # 404
    requested = _query(query, "baseline")
    with studio.busy:
        return failure_router.routing_for_model(studio.project, model, requested_baseline=requested, append=True)


def model_canary(studio, model: str, body: bytes) -> dict:
    studio._model(model)  # 404
    fields = _parse_json_body(body)
    if not isinstance(fields, dict):
        raise studio_api.Problem(422, "본문은 {\"weight\": 10|50|100} JSON 객체여야 한다.")
    unknown = sorted(set(fields) - {"weight"})
    if unknown:
        raise studio_api.Problem(422, f"알 수 없는 요청 항목이다: {', '.join(unknown)}")
    weight = fields.get("weight")
    if isinstance(weight, bool) or not isinstance(weight, int) or weight not in promote.STEPS[1:]:
        raise studio_api.Problem(422, "weight 는 10, 50, 100 가운데 하나여야 한다.")
    with studio.busy:
        if studio.running:
            raise studio_api.Problem(409, "학습이나 평가가 돌고 있다. 끝난 뒤에 바꾼다.")
        message = studio._promote("canary", model, "--weight", str(weight))
    state = registry.load_state(studio.project)
    return {
        "message": message,
        "model_id": model,
        "weight": weight,
        "serving": {key: state[key] for key in ("prod", "previous_prod", "canary", "canary_weight", "force_target", "revision")},
    }
