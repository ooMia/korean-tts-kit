#!/usr/bin/env python3
"""korean-tts-kit 선형 파이프라인 번들(pipeline_bundle.json) CLI.

선형 0 → 1 → 2 → 3 → 4 → 5 단계(선택 0-1 UVR5 · 0-2 ASR 포함)의 산출물을
관계형 메타데이터 한 파일로 묶고 검증한다. Python 3 표준 라이브러리만 쓴다.

부명령:
  init              빈 번들(pipeline_bundle.json)을 만든다.
  add               아티팩트 하나를 추가한다(role·parent_id·중복 검증, 로컬 파일 sha256).
  import-recordings recordings.jsonl(녹음기 산출물)을 읽어 role "me" 아티팩트로 가져온다.
                    --split-ratio 를 주면 group_id 단위로 train/val 을 결정적으로 나눈다.
  export-stage      특정 단계까지의 아티팩트만 담아 다른 PC(Machine B)로 넘길 번들을 만든다.
  merge             다른 PC에서 만든 번들(예: Machine A 의 단계 2 내보내기)을 합친다.
  validate          형식·role·부모 참조·중복·train/val 누수(group_id)를 검사한다.
  plan-commands     1A/1B/api_v2.py/eval_tts.py 의 안전한 드라이런 명령을 출력한다.
                    (명령을 실행하지 않는다. GPU 작업을 돌리지 않는다.)

사용 예:
  python3 studio/scripts/bundle_cli.py init --out pipeline_bundle.json
  python3 studio/scripts/bundle_cli.py import-recordings --bundle pipeline_bundle.json \\
    --recordings data/recordings/recordings.jsonl --media-dir data/recordings --split-ratio 0.1 --seed 42
  python3 studio/scripts/bundle_cli.py validate --bundle pipeline_bundle.json
  python3 studio/scripts/bundle_cli.py export-stage --bundle pipeline_bundle.json --stage 2 --out stage2_export.json
  python3 studio/scripts/bundle_cli.py merge --base machine_b.json --add stage2_export.json --out machine_b.json
  python3 studio/scripts/bundle_cli.py plan-commands --bundle machine_b.json --runtime docker

종료 코드:
  0  성공
  1  번들 검증 실패(허용 role 밖, 깨진 parent_id, 중복, train/val 누수 등) 또는 병합 충돌
  2  입력·사용법 오류(파일 없음, 덮어쓰기 거부, 잘못된 단계 id 등)
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import random
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

BUNDLE_FORMAT = "korean-tts-kit-pipeline-bundle"
BUNDLE_VERSION = 1
STAGES = ("0", "0-1", "0-2", "1", "2", "3", "4", "5")
ROLES = ("me", "base", "tuned", "anchor_3k5", "anchor_7k")
STATUSES = ("pending", "accepted", "rejected", "verified")
SPLITS = ("train", "val")
USABLE_STATUSES = ("accepted", "verified")
GATE_LABELS = {"ready": "준비됨", "unmet": "미충족", "skipped": "건너뜀", "done": "완료"}
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
DEFAULT_GROUP_PREFIX = "g-"


class InputError(Exception):
    """사용자가 고칠 수 있는 입력 문제(종료 코드 2)."""


class ValidationError(Exception):
    """번들 검증 실패(종료 코드 1)."""

    def __init__(self, errors: list[dict]):
        self.errors = errors
        super().__init__("; ".join(str(e.get("message", e)) for e in errors))


def ensure_utf8_stdio() -> None:
    """Windows 콘솔/파이프에서도 한글 출력이 깨지지 않게 UTF-8 로 재설정한다."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError, OSError):
            pass


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def make_artifact_id(prompt_id: str, take: int, role: str) -> str:
    return f"{role}:{prompt_id}:t{take}"


def default_group_id(prompt_id: str) -> str:
    return f"{DEFAULT_GROUP_PREFIX}{prompt_id}"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def new_bundle(label: str = "") -> dict:
    ts = now_iso()
    return {
        "format": BUNDLE_FORMAT,
        "version": BUNDLE_VERSION,
        "created_at": ts,
        "updated_at": ts,
        "label": label,
        "prompts": [],
        "stages": {s: {"skipped": False, "completed": False} for s in STAGES},
        "artifacts": [],
    }


def load_bundle(path: Path) -> dict:
    if not path.is_file():
        raise InputError(f"번들 파일이 없다: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError) as exc:
        raise InputError(f"번들 파일을 읽을 수 없다: {path} ({exc})") from exc
    except json.JSONDecodeError as exc:
        raise InputError(f"번들 JSON 이 잘못되었다: {path} ({exc})") from exc
    if not isinstance(data, dict):
        raise InputError(f"번들 파일은 JSON 객체여야 한다: {path}")
    return data


def save_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def validate_bundle(bundle) -> dict:
    """번들 형식·관계·분할 누수를 검사한다. {"valid", "errors", "warnings"} 를 돌려준다."""
    errors: list[dict] = []
    warnings: list[dict] = []

    def err(code: str, message: str, **extra) -> None:
        item = {"code": code, "message": message}
        item.update(extra)
        errors.append(item)

    def warn(code: str, message: str, **extra) -> None:
        item = {"code": code, "message": message}
        item.update(extra)
        warnings.append(item)

    if not isinstance(bundle, dict):
        err("invalid_bundle", "번들은 JSON 객체여야 합니다.")
        return {"valid": False, "errors": errors, "warnings": warnings}

    if bundle.get("format") != BUNDLE_FORMAT:
        err("invalid_format", f"format 이 {BUNDLE_FORMAT!r} 이어야 합니다: {bundle.get('format')!r}")
    version = bundle.get("version")
    if not (_is_int(version) and version == BUNDLE_VERSION):
        err("invalid_version", f"version 이 {BUNDLE_VERSION} 이어야 합니다: {version!r}")

    # --- prompts -----------------------------------------------------------
    prompt_ids: set[str] = set()
    prompts = bundle.get("prompts", [])
    if not isinstance(prompts, list):
        err("invalid_prompts", "prompts 는 배열이어야 합니다.")
        prompts = []
    for i, prompt in enumerate(prompts):
        if not isinstance(prompt, dict):
            err("invalid_prompt", f"prompts[{i}] 는 객체여야 합니다.", index=i)
            continue
        pid = prompt.get("prompt_id")
        if not isinstance(pid, str) or not pid.strip():
            err("invalid_prompt", f"prompts[{i}].prompt_id 가 비어 있습니다.", index=i)
            continue
        if pid in prompt_ids:
            err("duplicate_prompt", f"prompt_id 가 중복됩니다: {pid}", prompt_id=pid)
        prompt_ids.add(pid)
        for key in ("text", "license", "group_id", "note"):
            value = prompt.get(key)
            if value is not None and not isinstance(value, str):
                err("invalid_prompt", f"prompts[{i}].{key} 는 문자열이어야 합니다.", index=i)

    # --- stages ------------------------------------------------------------
    stages = bundle.get("stages", {})
    if stages is None:
        stages = {}
    if not isinstance(stages, dict):
        err("invalid_stages", "stages 는 객체여야 합니다.")
        stages = {}
    for key, state in stages.items():
        if key not in STAGES:
            err("invalid_stage", f"알 수 없는 단계 id 입니다: {key!r}", stage=key)
            continue
        if not isinstance(state, dict):
            err("invalid_stage_state", f"stages[{key}] 는 객체여야 합니다.", stage=key)
            continue
        for flag in ("skipped", "completed"):
            if flag in state and not isinstance(state[flag], bool):
                err("invalid_stage_state", f"stages[{key}].{flag} 는 true/false 여야 합니다.", stage=key)

    # --- artifacts ---------------------------------------------------------
    artifacts = bundle.get("artifacts", [])
    if not isinstance(artifacts, list):
        err("invalid_artifacts", "artifacts 는 배열이어야 합니다.")
        artifacts = []

    ids: dict[str, int] = {}
    keys: dict[tuple, int] = {}
    referenced_prompts: set[str] = set()

    for i, art in enumerate(artifacts):
        label = f"artifacts[{i}]"
        if not isinstance(art, dict):
            err("invalid_artifact", f"{label} 는 객체여야 합니다.", index=i)
            continue

        aid = art.get("id")
        if not isinstance(aid, str) or not aid.strip():
            err("missing_field", f"{label}.id 가 비어 있습니다.", index=i, field="id")
        elif any(ch.isspace() for ch in aid):
            err("invalid_id", f"{label}.id 에 공백이 있습니다: {aid!r}", index=i, id=aid)
        elif aid in ids:
            err("duplicate_id", f"아티팩트 id 가 중복됩니다: {aid}", index=i, id=aid)
        else:
            ids[aid] = i

        pid = art.get("prompt_id")
        if not isinstance(pid, str) or not pid.strip():
            err("missing_field", f"{label}.prompt_id 가 비어 있습니다.", index=i, field="prompt_id")
        else:
            referenced_prompts.add(pid)

        take = art.get("take")
        if not (_is_int(take) and take >= 1):
            err("invalid_take", f"{label}.take 는 1 이상의 정수여야 합니다: {take!r}", index=i)

        role = art.get("role")
        if role not in ROLES:
            err("invalid_role", f"{label}.role 이 허용 목록 밖입니다: {role!r} (허용: {', '.join(ROLES)})", index=i, role=role)

        speaker = art.get("speaker_id")
        if not isinstance(speaker, str) or not speaker.strip():
            err("missing_field", f"{label}.speaker_id 가 비어 있습니다.", index=i, field="speaker_id")

        group = art.get("group_id")
        if not isinstance(group, str) or not group.strip():
            err("missing_field", f"{label}.group_id 가 비어 있습니다.", index=i, field="group_id")

        source_stage = art.get("source_stage")
        if source_stage not in STAGES:
            err("invalid_source_stage", f"{label}.source_stage 가 허용 목록 밖입니다: {source_stage!r}", index=i, source_stage=source_stage)

        status = art.get("status")
        if status not in STATUSES:
            err("invalid_status", f"{label}.status 가 허용 목록 밖입니다: {status!r}", index=i, status=status)

        sha = art.get("sha256")
        if sha not in (None, ""):
            if not isinstance(sha, str) or not SHA256_RE.match(sha):
                err("invalid_sha256", f"{label}.sha256 는 64자리 소문자 hex 여야 합니다.", index=i)
        elif status in USABLE_STATUSES:
            warn("missing_sha256", f"{label} ({aid}) 에 sha256 이 없습니다(메타데이터 전용).", index=i, id=aid)

        split = art.get("split")
        if split not in (None, ""):
            if split not in SPLITS:
                err("invalid_split", f"{label}.split 은 train/val 이어야 합니다: {split!r}", index=i)

        parent = art.get("parent_id")
        if parent not in (None, "") and (not isinstance(parent, str) or not parent.strip()):
            err("invalid_parent", f"{label}.parent_id 형식이 잘못되었습니다.", index=i)

        for num_key in ("duration_sec", "sample_rate", "channels"):
            value = art.get(num_key)
            if value is not None and not _is_number(value):
                err("invalid_field", f"{label}.{num_key} 는 숫자여야 합니다.", index=i, field=num_key)
        for str_key in ("path", "text", "license", "purpose", "note"):
            value = art.get(str_key)
            if value is not None and not isinstance(value, str):
                err("invalid_field", f"{label}.{str_key} 는 문자열이어야 합니다.", index=i, field=str_key)

        if isinstance(pid, str) and pid.strip() and _is_int(take) and role in ROLES:
            key = (pid, take, role)
            if key in keys:
                err(
                    "duplicate_artifact",
                    f"(prompt_id, take, role) 이 중복됩니다: {pid} / take {take} / {role}",
                    index=i,
                    prompt_id=pid,
                    take=take,
                    role=role,
                )
            else:
                keys[key] = i

    # --- parent_id 참조와 순환 ---------------------------------------------
    for i, art in enumerate(artifacts):
        if not isinstance(art, dict):
            continue
        parent = art.get("parent_id")
        if parent in (None, "") or not isinstance(parent, str):
            continue
        aid = art.get("id")
        if parent == aid:
            err("self_parent", f"아티팩트 {aid} 의 parent_id 가 자기 자신입니다.", index=i, id=aid)
        elif parent not in ids:
            err("broken_parent", f"아티팩트 {aid} 의 parent_id 를 찾을 수 없습니다: {parent}", index=i, id=aid, parent_id=parent)

    id_to_art = {
        art.get("id"): art
        for art in artifacts
        if isinstance(art, dict) and isinstance(art.get("id"), str) and art.get("id")
    }
    for start in id_to_art:
        seen: list[str] = []
        cur = start
        while isinstance(cur, str) and cur:
            if cur in seen:
                cycle = " → ".join(seen + [cur])
                err("parent_cycle", f"parent_id 사슬에 순환이 있습니다: {cycle}", id=start)
                break
            seen.append(cur)
            art = id_to_art.get(cur)
            nxt = art.get("parent_id") if isinstance(art, dict) else None
            cur = nxt if isinstance(nxt, str) and nxt else None

    # --- train/val 누수 ----------------------------------------------------
    group_splits: dict[str, set[str]] = {}
    prompt_splits: dict[str, set[str]] = {}
    for art in artifacts:
        if not isinstance(art, dict) or art.get("status") == "rejected":
            continue
        split = art.get("split")
        if split not in SPLITS:
            continue
        gid = art.get("group_id")
        if isinstance(gid, str) and gid.strip():
            group_splits.setdefault(gid, set()).add(split)
        pid = art.get("prompt_id")
        if isinstance(pid, str) and pid.strip():
            prompt_splits.setdefault(pid, set()).add(split)

    for gid, splits in sorted(group_splits.items()):
        if "train" in splits and "val" in splits:
            err("group_leakage", f"group_id {gid!r} 가 train 과 val 에 모두 들어 있습니다.", group_id=gid)
    for pid, splits in sorted(prompt_splits.items()):
        if "train" in splits and "val" in splits:
            err("prompt_leakage", f"prompt_id {pid!r} 가 train 과 val 에 모두 들어 있습니다.", prompt_id=pid)

    # --- 경고 --------------------------------------------------------------
    if prompt_ids:
        for pid in sorted(referenced_prompts - prompt_ids):
            warn("unknown_prompt", f"아티팩트의 prompt_id {pid!r} 가 prompts 목록에 없습니다.", prompt_id=pid)

    return {"valid": not errors, "errors": errors, "warnings": warnings}


def validate_or_raise(bundle) -> dict:
    result = validate_bundle(bundle)
    if not result["valid"]:
        raise ValidationError(result["errors"])
    return result


def compute_stage_gates(bundle, validation: dict | None = None) -> dict:
    """선형 단계별 Entry Gate 를 계산한다: ready(준비됨) / unmet(미충족) / skipped(건너뜀) / done(완료)."""
    if not isinstance(bundle, dict):
        return {s: {"gate": "unmet", "label": GATE_LABELS["unmet"], "skipped": False, "done": False, "entry": False} for s in STAGES}
    val = validation if isinstance(validation, dict) and "valid" in validation else validate_bundle(bundle)
    prompts = bundle.get("prompts") if isinstance(bundle.get("prompts"), list) else []
    raw_arts = bundle.get("artifacts") if isinstance(bundle.get("artifacts"), list) else []
    arts = [a for a in raw_arts if isinstance(a, dict)]
    states = bundle.get("stages") if isinstance(bundle.get("stages"), dict) else {}

    def skipped(stage: str) -> bool:
        state = states.get(stage)
        return bool(state.get("skipped")) if isinstance(state, dict) else False

    def flagged(stage: str) -> bool:
        state = states.get(stage)
        return bool(state.get("completed")) if isinstance(state, dict) else False

    usable = [a for a in arts if a.get("status") in USABLE_STATUSES]

    def has_source(stage: str) -> bool:
        return any(a.get("source_stage") == stage for a in arts)

    done = {
        "0": len(prompts) > 0 or has_source("0"),
        "0-1": has_source("0-1"),
        "0-2": has_source("0-2"),
        "1": any(a.get("role") == "me" and a.get("source_stage") == "1" for a in usable),
        "2": bool(val.get("valid")) and any(a.get("role") == "me" and a.get("split") in SPLITS for a in usable),
        "3": has_source("3"),
        "4": any(a.get("role") in ("base", "tuned") and a.get("source_stage") == "4" for a in usable),
        "5": has_source("5"),
    }
    for stage in STAGES:
        done[stage] = bool(done[stage] or flagged(stage))

    def passed(stage: str) -> bool:
        return bool(done[stage] or skipped(stage))

    entry = {
        "0": True,
        "0-1": passed("0"),
        "0-2": passed("0"),
        "1": passed("0"),
        "2": passed("1"),
        "3": passed("2"),
        "4": passed("3"),
        "5": passed("4"),
    }
    gates: dict[str, dict] = {}
    for stage in STAGES:
        if skipped(stage):
            gate = "skipped"
        elif done[stage]:
            gate = "done"
        elif entry[stage]:
            gate = "ready"
        else:
            gate = "unmet"
        gates[stage] = {
            "gate": gate,
            "label": GATE_LABELS[gate],
            "skipped": skipped(stage),
            "done": done[stage],
            "entry": bool(entry[stage]),
        }
    return gates


def build_stage_export(bundle: dict, stage: str, now: str | None = None) -> dict:
    """단계 이하의 source_stage 를 가진 아티팩트만 담은 이동용 번들을 만든다."""
    if stage not in STAGES:
        raise InputError(f"알 수 없는 단계 id: {stage!r} (허용: {', '.join(STAGES)})")
    validate_or_raise(bundle)
    idx = STAGES.index(stage)
    arts = [
        copy.deepcopy(a)
        for a in bundle.get("artifacts", [])
        if isinstance(a, dict) and a.get("source_stage") in STAGES and STAGES.index(a["source_stage"]) <= idx
    ]
    out = copy.deepcopy(bundle)
    out["artifacts"] = arts
    out["prompts"] = copy.deepcopy(bundle.get("prompts", []))
    out["stages"] = copy.deepcopy(bundle.get("stages", {}))
    ts = now or now_iso()
    out["updated_at"] = ts
    out["export"] = {"stage": stage, "exported_at": ts, "source_updated_at": bundle.get("updated_at")}
    return out


def merge_bundles(base: dict, incoming: dict, now: str | None = None) -> dict:
    """incoming 번들을 base 에 합친다. 같은 키는 내용이 같으면 건너뛰고 다르면 충돌로 거부한다."""
    incoming_val = validate_bundle(incoming)
    if not incoming_val["valid"]:
        return {"ok": False, "errors": incoming_val["errors"], "warnings": [], "bundle": copy.deepcopy(base), "added": 0, "skipped": 0}

    errors: list[dict] = []
    merged = copy.deepcopy(base)
    if not isinstance(merged, dict):
        merged = new_bundle()
    merged.setdefault("prompts", [])
    merged.setdefault("artifacts", [])
    merged.setdefault("stages", {})
    if not isinstance(merged["prompts"], list):
        merged["prompts"] = []
    if not isinstance(merged["artifacts"], list):
        merged["artifacts"] = []
    if not isinstance(merged["stages"], dict):
        merged["stages"] = {}

    prompt_map = {p.get("prompt_id"): p for p in merged["prompts"] if isinstance(p, dict)}
    for prompt in incoming.get("prompts", []) or []:
        if not isinstance(prompt, dict):
            continue
        pid = prompt.get("prompt_id")
        if pid in prompt_map:
            if prompt_map[pid] != prompt:
                errors.append({"code": "prompt_conflict", "message": f"prompt_id {pid!r} 의 내용이 서로 다릅니다.", "prompt_id": pid})
        else:
            merged["prompts"].append(copy.deepcopy(prompt))
            prompt_map[pid] = prompt

    existing_by_key: dict[tuple, dict] = {}
    existing_by_id: dict[str, dict] = {}
    for art in merged["artifacts"]:
        if not isinstance(art, dict):
            continue
        if isinstance(art.get("id"), str) and art.get("id"):
            existing_by_id[art["id"]] = art
        if isinstance(art.get("prompt_id"), str) and _is_int(art.get("take")) and art.get("role") in ROLES:
            existing_by_key[(art["prompt_id"], art["take"], art["role"])] = art

    added = 0
    skipped = 0
    for art in incoming.get("artifacts", []) or []:
        if not isinstance(art, dict):
            errors.append({"code": "invalid_artifact", "message": "병합할 아티팩트가 객체가 아닙니다."})
            continue
        aid = art.get("id")
        key = (art.get("prompt_id"), art.get("take"), art.get("role"))
        if key in existing_by_key:
            if existing_by_key[key] == art:
                skipped += 1
            else:
                errors.append({
                    "code": "artifact_conflict",
                    "message": f"같은 (prompt_id, take, role) 아티팩트가 다른 내용입니다: {key}",
                    "prompt_id": art.get("prompt_id"),
                    "take": art.get("take"),
                    "role": art.get("role"),
                })
            continue
        if aid in existing_by_id:
            errors.append({"code": "id_conflict", "message": f"아티팩트 id {aid!r} 가 이미 다른 아티팩트에 쓰입니다.", "id": aid})
            continue
        merged["artifacts"].append(copy.deepcopy(art))
        existing_by_key[key] = art
        if isinstance(aid, str) and aid:
            existing_by_id[aid] = art
        added += 1

    incoming_stages = incoming.get("stages") or {}
    if isinstance(incoming_stages, dict):
        for stage, state in incoming_stages.items():
            if stage not in STAGES or not isinstance(state, dict):
                continue
            cur = merged["stages"].setdefault(stage, {"skipped": False, "completed": False})
            if not isinstance(cur, dict):
                cur = {"skipped": False, "completed": False}
                merged["stages"][stage] = cur
            cur["skipped"] = bool(cur.get("skipped")) or bool(state.get("skipped"))
            cur["completed"] = bool(cur.get("completed")) or bool(state.get("completed"))

    if errors:
        return {"ok": False, "errors": errors, "warnings": [], "bundle": merged, "added": added, "skipped": skipped}

    for stage in STAGES:
        merged["stages"].setdefault(stage, {"skipped": False, "completed": False})
    merged["updated_at"] = now or now_iso()
    val = validate_bundle(merged)
    if not val["valid"]:
        return {"ok": False, "errors": val["errors"], "warnings": val["warnings"], "bundle": merged, "added": added, "skipped": skipped}
    return {"ok": True, "errors": [], "warnings": val["warnings"], "bundle": merged, "added": added, "skipped": skipped}


def _resolve_media_path(raw_path: str | None, media_dir: Path | None) -> Path | None:
    if not raw_path:
        return None
    path = Path(raw_path.replace("\\", "/"))
    if not path.is_absolute() and media_dir is not None:
        path = Path(media_dir) / path
    return path


def _assign_group_splits(artifacts: list[dict], ratio: float, seed: int) -> None:
    """group_id 단위로 train/val 을 결정적으로 나눈다. 같은 group 의 모든 아티팩트가 같은 split 을 받는다."""
    groups: dict[str, list[dict]] = {}
    existing: dict[str, str] = {}
    for art in artifacts:
        if not isinstance(art, dict):
            continue
        gid = art.get("group_id")
        if not isinstance(gid, str) or not gid.strip():
            continue
        groups.setdefault(gid, []).append(art)
        split = art.get("split")
        if split in SPLITS and art.get("status") != "rejected" and gid not in existing:
            existing[gid] = split

    unassigned = sorted(gid for gid in groups if gid not in existing)
    if not unassigned:
        return
    rng = random.Random(seed)
    shuffled = list(unassigned)
    rng.shuffle(shuffled)
    val_count = 0
    if ratio > 0 and len(shuffled) > 0:
        val_count = int(round(len(shuffled) * ratio))
        if val_count == 0 and len(shuffled) > 1:
            val_count = 1
        if val_count >= len(shuffled) and len(shuffled) > 1:
            val_count = len(shuffled) - 1
    val_groups = set(shuffled[:val_count])
    for gid in unassigned:
        split = "val" if gid in val_groups else "train"
        for art in groups[gid]:
            art["split"] = split


def import_recordings(bundle: dict, rows: list[dict], *, stage: str = "1", media_dir: Path | None = None,
                      no_hash: bool = False, split_ratio: float = 0.0, seed: int = 42) -> dict:
    """recordings.jsonl 행들을 role "me" 아티팩트로 가져온다."""
    if stage not in STAGES:
        raise InputError(f"알 수 없는 단계 id: {stage!r}")
    candidate = copy.deepcopy(bundle)
    candidate.setdefault("prompts", [])
    candidate.setdefault("artifacts", [])
    candidate.setdefault("stages", {})
    prompt_map = {p.get("prompt_id"): p for p in candidate["prompts"] if isinstance(p, dict)}

    for lineno, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise InputError(f"recordings.jsonl {lineno}행이 JSON 객체가 아닙니다.")
        pid = row.get("prompt_id") or row.get("id") or row.get("utt_id")
        if not isinstance(pid, str) or not pid.strip():
            raise InputError(f"recordings.jsonl {lineno}행에 prompt_id 가 없습니다.")
        raw_take = row.get("take", 1)
        try:
            take = int(raw_take)
        except (TypeError, ValueError) as exc:
            raise InputError(f"recordings.jsonl {lineno}행의 take 가 정수가 아닙니다: {raw_take!r}") from exc
        if take < 1:
            take = 1

        raw_status = str(row.get("status") or "").strip()
        if raw_status in STATUSES:
            status = raw_status
        elif row.get("accepted") is True:
            status = "accepted"
        elif row.get("accepted") is False:
            status = "rejected"
        else:
            status = "pending"

        speaker = str(row.get("speaker") or row.get("speaker_id") or "speaker1")
        group = str(row.get("group_id") or default_group_id(pid))
        path_str = str(row.get("audio") or row.get("filename") or "")
        sha = row.get("sha256") if isinstance(row.get("sha256"), str) and SHA256_RE.match(row.get("sha256")) else None
        if not no_hash and path_str:
            resolved = _resolve_media_path(path_str, media_dir)
            if resolved is not None and resolved.is_file():
                sha = sha256_file(resolved)

        art = {
            "id": make_artifact_id(pid, take, "me"),
            "prompt_id": pid,
            "take": take,
            "role": "me",
            "speaker_id": speaker,
            "group_id": group,
            "source_stage": stage,
            "sha256": sha,
            "parent_id": row.get("parent_id") if isinstance(row.get("parent_id"), str) and row.get("parent_id") else None,
            "status": status,
            "split": row.get("split") if row.get("split") in SPLITS else None,
            "path": path_str or None,
        }
        for key, src_keys in (("text", ("text",)), ("purpose", ("purpose",)), ("license", ("license",))):
            value = next((row.get(k) for k in src_keys if row.get(k) is not None), None)
            if isinstance(value, str) and value:
                art[key] = value
        for key in ("duration_sec", "sample_rate", "channels"):
            value = row.get(key)
            if _is_number(value):
                art[key] = value

        candidate["artifacts"].append(art)
        if pid not in prompt_map:
            prompt = {"prompt_id": pid, "text": str(row.get("text") or ""), "group_id": group}
            if isinstance(row.get("license"), str) and row.get("license"):
                prompt["license"] = row["license"]
            candidate["prompts"].append(prompt)
            prompt_map[pid] = prompt

    if split_ratio and split_ratio > 0:
        _assign_group_splits(candidate["artifacts"], split_ratio, seed)

    candidate["updated_at"] = now_iso()
    validate_or_raise(candidate)
    return candidate


def load_recordings_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        raise InputError(f"recordings.jsonl 파일이 없다: {path}")
    rows: list[dict] = []
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise InputError(f"recordings.jsonl 을 읽을 수 없다: {path} ({exc})") from exc
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise InputError(f"recordings.jsonl {lineno}행 JSON 이 잘못되었다: {exc}") from exc
        if not isinstance(row, dict):
            raise InputError(f"recordings.jsonl {lineno}행이 JSON 객체가 아니다.")
        rows.append(row)
    if not rows:
        raise InputError(f"recordings.jsonl 에 행이 없다: {path}")
    return rows


def plan_commands(bundle: dict, *, runtime: str = "docker", container: str = "GPT-SoVITS-CU128",
                  gpt_dir: str = "GPT-SoVITS", list_path: str = "data/manifests/gpt_sovits.list",
                  api_port: int = 9880, batch_size: int = 1, is_half: bool = True) -> dict:
    """1A/1B/api_v2.py/eval_tts.py 드라이런 명령을 만든다. 아무것도 실행하지 않는다."""
    validation = validate_bundle(bundle)
    gates = compute_stage_gates(bundle, validation)
    runtime = "docker" if runtime == "docker" else "windows"
    half = "true" if is_half else "false"
    batch = max(1, int(batch_size))

    if runtime == "docker":
        webui_cmd = f"docker exec -it {container} python webui.py ko_KR"
        api_cmd = f"docker exec -it {container} python api_v2.py -a 0.0.0.0 -p {int(api_port)}"
        proj = "/workspace/GPT-SoVITS/korean-tts-kit"
        build_cmd = (
            f"docker exec -it {container} python {proj}/pipeline/scripts/build_dataset_manifest.py "
            f"--input {proj}/data/recordings/recordings.jsonl --gpt-sovits-list {proj}/{list_path} "
            f"--cosyvoice-jsonl {proj}/data/manifests/cosyvoice_all.jsonl "
            f"--split-dir {proj}/data/manifests/splits --val-ratio 0.1 --seed 42 "
            f"--report {proj}/data/manifests/build_report.json"
        )
        synth_cmd = (
            f"docker exec -it {container} python {proj}/pipeline/scripts/eval_tts.py synth "
            f"--ref-audio {proj}/data/eval/ref.wav --ref-text \"참조 음성에서 말한 문장\" "
            f"--out-dir {proj}/data/eval/base "
            f"--sovits-weights GPT_SoVITS/pretrained_models/v2Pro/s2Gv2ProPlus.pth "
            f"--gpt-weights GPT_SoVITS/pretrained_models/s1v3.ckpt"
        )
        transcribe_cmd = f"docker exec -it {container} python {proj}/pipeline/scripts/eval_tts.py transcribe --wav-dir {proj}/data/eval/base"
        report_cmd = (
            f"docker exec -it {container} python {proj}/pipeline/scripts/eval_tts.py report "
            f"--system me={proj}/data/eval/me --system base={proj}/data/eval/base"
        )
    else:
        webui_cmd = r"runtime\python.exe webui.py ko_KR"
        api_cmd = rf"runtime\python.exe api_v2.py -a 127.0.0.1 -p {int(api_port)}"
        build_cmd = (
            f"python pipeline/scripts/build_dataset_manifest.py --input data/recordings/recordings.jsonl "
            f"--gpt-sovits-list {list_path} --cosyvoice-jsonl data/manifests/cosyvoice_all.jsonl "
            f"--split-dir data/manifests/splits --val-ratio 0.1 --seed 42 --report data/manifests/build_report.json"
        )
        synth_cmd = (
            "python pipeline/scripts/eval_tts.py synth --ref-audio data/eval/ref.wav "
            "--ref-text \"참조 음성에서 말한 문장\" --out-dir data/eval/base "
            "--sovits-weights GPT_SoVITS/pretrained_models/v2Pro/s2Gv2ProPlus.pth "
            "--gpt-weights GPT_SoVITS/pretrained_models/s1v3.ckpt"
        )
        transcribe_cmd = "python pipeline/scripts/eval_tts.py transcribe --wav-dir data/eval/base"
        report_cmd = "python pipeline/scripts/eval_tts.py report --system me=data/eval/me --system base=data/eval/base"

    stage3 = {
        "stage": "3",
        "title": "포맷 · 학습 (1A/1B)",
        "params": {
            "runtime": runtime,
            "gpt_dir": gpt_dir,
            "container": container if runtime == "docker" else None,
            "list": list_path,
            "batch_size": batch,
            "is_half": bool(is_half),
            "method": "SoVITS LoRA(v3/v4) 또는 v2Pro/v2ProPlus",
        },
        "commands": [
            {
                "id": "2-pre",
                "title": "선행(CPU): 학습 목록 만들기",
                "lines": [build_cmd],
                "notes": [
                    "단계 2 매니페스트·분할 결과로 gpt_sovits.list(wav|speaker|ko|text)를 만든다.",
                    "이미 목록이 있으면 건너뛴다.",
                ],
            },
            {
                "id": "1A",
                "title": "1A 데이터 포맷팅 (WebUI)",
                "lines": [webui_cmd],
                "notes": [
                    "브라우저에서 http://127.0.0.1:9874 → 1-GPT-SoVITS-TTS → 1A 데이터 포맷팅",
                    f"목록: {list_path}",
                    "1A 종료 후 5-wav32k 파일 수가 목록 줄 수와 같은지 확인한다.",
                ],
            },
            {
                "id": "1B",
                "title": "1B 미세조정 (WebUI · 8GB 안전 기본값)",
                "lines": [webui_cmd],
                "notes": [
                    f"8GB 안전 기본값: batch_size={batch} (batch={batch}), is_half={half}",
                    "SoVITS LoRA(v3/v4) 또는 v2Pro/v2ProPlus — v3 LoRA 는 공식 최소 8GB, v2Pro 계열은 추론 VRAM 이 낮다.",
                    "OOM 이면 batch_size=1 을 유지하고 epochs·해상도를 낮춘다. DPO 는 1차에서 끈다.",
                ],
            },
        ],
    }
    stage4 = {
        "stage": "4",
        "title": "기준선 · 합성 (1C / api_v2.py)",
        "params": {"runtime": runtime, "api_port": int(api_port), "api_url": f"http://127.0.0.1:{int(api_port)}"},
        "commands": [
            {
                "id": "api_v2",
                "title": "API 서버 켜기 (다른 창에서 유지)",
                "lines": [api_cmd],
                "notes": [
                    "Docker 는 -a 0.0.0.0 이어야 Windows 쪽에서 http://127.0.0.1:9880 으로 붙는다.",
                    "Windows 통합 패키지는 -a 127.0.0.1 로 켠다.",
                ],
            },
            {
                "id": "1C",
                "title": "기준선 합성 (eval_tts.py synth)",
                "lines": [synth_cmd],
                "notes": [
                    "참조 음성은 3–10초 PCM WAV 하나. 본인이나 동의한 사람의 목소리만 쓴다.",
                    "Docker 는 스크립트와 서버가 같은 파일 시스템을 봐야 하므로 컨테이너 안에서 실행한다.",
                ],
            },
            {
                "id": "보고서",
                "title": "받아쓰기·비교표 (CPU)",
                "lines": [transcribe_cmd, report_cmd],
                "notes": ["transcribe 는 faster-whisper 가 필요하다. 기본 device=cpu 로 합성 서버 VRAM 과 다투지 않는다."],
            },
        ],
    }
    return {
        "dry_run": True,
        "note": "DRY-RUN: 어떤 GPU 작업도 실행하지 않았습니다. 명령을 복사해 직접 실행하세요.",
        "valid": validation["valid"],
        "errors": validation["errors"],
        "warnings": validation["warnings"],
        "stage_gates": gates,
        "stages": [stage3, stage4],
    }


def render_plan_text(plan: dict) -> str:
    lines = [
        "# " + plan.get("note", "DRY-RUN"),
        "# 번들 검증: " + ("OK" if plan.get("valid") else f"오류 {len(plan.get('errors', []))}건"),
    ]
    for message in plan.get("errors", []):
        lines.append(f"# 오류 [{message.get('code')}] {message.get('message')}")
    for stage in plan.get("stages", []):
        lines.append("")
        lines.append(f"## 단계 {stage['stage']} — {stage['title']}")
        params = stage.get("params", {})
        if "batch_size" in params:
            lines.append(f"# 설정: runtime={params.get('runtime')}, batch_size={params.get('batch_size')}, is_half={str(params.get('is_half')).lower()}")
        for cmd in stage.get("commands", []):
            lines.append("")
            lines.append(f"### {cmd['id']}. {cmd['title']}")
            for note in cmd.get("notes", []):
                lines.append(f"# {note}")
            lines.extend(cmd.get("lines", []))
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _write_output(path: Path, bundle: dict, overwrite: bool) -> None:
    if path.exists() and not overwrite:
        raise InputError(f"이미 파일이 있다(덮어쓰려면 --overwrite): {path}")
    save_json(path, bundle)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bundle_cli.py",
        description="korean-tts-kit 선형 파이프라인 번들(pipeline_bundle.json) CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="빈 번들을 만든다")
    p_init.add_argument("--out", type=Path, required=True)
    p_init.add_argument("--label", default="")
    p_init.add_argument("--skip", action="append", default=[], metavar="STAGE", help="처음부터 건너뛸 단계(예: 0-1)")
    p_init.add_argument("--overwrite", action="store_true")

    p_add = sub.add_parser("add", help="아티팩트 하나를 추가한다")
    p_add.add_argument("--bundle", type=Path, required=True)
    p_add.add_argument("--out", type=Path, help="결과를 쓸 파일(기본: --bundle 덮어쓰기)")
    p_add.add_argument("--id", dest="artifact_id", default="")
    p_add.add_argument("--prompt-id", required=True)
    p_add.add_argument("--take", type=int, required=True)
    p_add.add_argument("--role", required=True)
    p_add.add_argument("--speaker-id", default="speaker1")
    p_add.add_argument("--group-id", default="")
    p_add.add_argument("--source-stage", default="1")
    p_add.add_argument("--status", default="accepted")
    p_add.add_argument("--split", default="")
    p_add.add_argument("--parent-id", default="")
    p_add.add_argument("--path", dest="media_path", default="")
    p_add.add_argument("--media-dir", type=Path)
    p_add.add_argument("--sha256", default="")
    p_add.add_argument("--text", default="")
    p_add.add_argument("--license", default="")
    p_add.add_argument("--purpose", default="")
    p_add.add_argument("--duration-sec", type=float)
    p_add.add_argument("--no-hash", action="store_true")

    p_imp = sub.add_parser("import-recordings", help="recordings.jsonl 을 role me 아티팩트로 가져온다")
    p_imp.add_argument("--bundle", type=Path, required=True)
    p_imp.add_argument("--recordings", type=Path, required=True)
    p_imp.add_argument("--out", type=Path, help="결과를 쓸 파일(기본: --bundle 덮어쓰기)")
    p_imp.add_argument("--stage", default="1")
    p_imp.add_argument("--media-dir", type=Path)
    p_imp.add_argument("--no-hash", action="store_true")
    p_imp.add_argument("--split-ratio", type=float, default=0.0)
    p_imp.add_argument("--seed", type=int, default=42)

    p_exp = sub.add_parser("export-stage", help="단계까지의 번들을 내보낸다")
    p_exp.add_argument("--bundle", type=Path, required=True)
    p_exp.add_argument("--stage", required=True)
    p_exp.add_argument("--out", type=Path, required=True)
    p_exp.add_argument("--overwrite", action="store_true")

    p_merge = sub.add_parser("merge", help="다른 번들을 합친다")
    p_merge.add_argument("--base", type=Path, required=True)
    p_merge.add_argument("--add", dest="incoming", type=Path, required=True)
    p_merge.add_argument("--out", type=Path, help="결과를 쓸 파일(기본: --base 덮어쓰기)")
    p_merge.add_argument("--overwrite", action="store_true")

    p_val = sub.add_parser("validate", help="번들을 검증한다")
    p_val.add_argument("--bundle", type=Path, required=True)
    p_val.add_argument("--json", action="store_true")

    p_plan = sub.add_parser("plan-commands", help="1A/1B/api_v2.py 드라이런 명령을 출력한다")
    p_plan.add_argument("--bundle", type=Path, required=True)
    p_plan.add_argument("--runtime", choices=("docker", "windows"), default="docker")
    p_plan.add_argument("--container", default="GPT-SoVITS-CU128")
    p_plan.add_argument("--gpt-dir", default="GPT-SoVITS")
    p_plan.add_argument("--list", dest="list_path", default="data/manifests/gpt_sovits.list")
    p_plan.add_argument("--api-port", type=int, default=9880)
    p_plan.add_argument("--batch-size", type=int, default=1)
    p_plan.add_argument("--no-half", action="store_true", help="is_half=false 로 미리보기")
    p_plan.add_argument("--json", action="store_true")

    return parser


def cmd_init(args) -> int:
    for stage in args.skip:
        if stage not in STAGES:
            raise InputError(f"알 수 없는 단계 id: {stage!r}")
    bundle = new_bundle(label=args.label)
    for stage in args.skip:
        bundle["stages"][stage]["skipped"] = True
    _write_output(args.out, bundle, args.overwrite)
    print(f"빈 번들을 만들었다: {args.out}")
    return 0


def cmd_add(args) -> int:
    bundle = load_bundle(args.bundle)
    prompt_id = args.prompt_id
    take = args.take
    artifact_id = args.artifact_id or make_artifact_id(prompt_id, take, args.role)
    sha = args.sha256 or None
    if not sha and args.media_path and not args.no_hash:
        resolved = _resolve_media_path(args.media_path, args.media_dir)
        if resolved is not None and resolved.is_file():
            sha = sha256_file(resolved)

    art = {
        "id": artifact_id,
        "prompt_id": prompt_id,
        "take": take,
        "role": args.role,
        "speaker_id": args.speaker_id,
        "group_id": args.group_id or default_group_id(prompt_id),
        "source_stage": args.source_stage,
        "sha256": sha,
        "parent_id": args.parent_id or None,
        "status": args.status,
        "split": args.split or None,
    }
    if args.media_path:
        art["path"] = args.media_path
    if args.text:
        art["text"] = args.text
    if args.license:
        art["license"] = args.license
    if args.purpose:
        art["purpose"] = args.purpose
    if args.duration_sec is not None:
        art["duration_sec"] = args.duration_sec

    candidate = copy.deepcopy(bundle)
    candidate.setdefault("artifacts", []).append(art)
    candidate.setdefault("prompts", [])
    if args.text and not any(isinstance(p, dict) and p.get("prompt_id") == prompt_id for p in candidate["prompts"]):
        prompt = {"prompt_id": prompt_id, "text": args.text, "group_id": art["group_id"]}
        if args.license:
            prompt["license"] = args.license
        candidate["prompts"].append(prompt)
    candidate["updated_at"] = now_iso()
    validate_or_raise(candidate)
    out_path = args.out or args.bundle
    save_json(out_path, candidate)
    print(f"아티팩트 추가: {artifact_id} (sha256={'있음' if sha else '없음'}) → {out_path}")
    return 0


def cmd_import_recordings(args) -> int:
    bundle = load_bundle(args.bundle)
    rows = load_recordings_jsonl(args.recordings)
    if args.split_ratio < 0 or args.split_ratio > 1:
        raise InputError("--split-ratio 는 0..1 이어야 한다")
    candidate = import_recordings(
        bundle, rows, stage=args.stage, media_dir=args.media_dir, no_hash=args.no_hash,
        split_ratio=args.split_ratio, seed=args.seed,
    )
    out_path = args.out or args.bundle
    save_json(out_path, candidate)
    print(f"recordings.jsonl {len(rows)}행을 가져왔다: 아티팩트 {len(candidate['artifacts'])}개, 프롬프트 {len(candidate['prompts'])}개 → {out_path}")
    return 0


def cmd_export_stage(args) -> int:
    bundle = load_bundle(args.bundle)
    exported = build_stage_export(bundle, args.stage)
    _write_output(args.out, exported, args.overwrite)
    print(f"단계 {args.stage} 내보내기: 아티팩트 {len(exported['artifacts'])}개 → {args.out}")
    return 0


def cmd_merge(args) -> int:
    base = load_bundle(args.base)
    incoming = load_bundle(args.incoming)
    result = merge_bundles(base, incoming)
    if not result["ok"]:
        raise ValidationError(result["errors"])
    out_path = args.out or args.base
    if out_path.exists() and out_path == args.base and not args.overwrite:
        # 기본 in-place 병합은 --base 를 고치는 것이라 허용하되, --out 이 다른 파일이면 덮어쓰기 보호.
        pass
    if out_path != args.base and out_path.exists() and not args.overwrite:
        raise InputError(f"이미 파일이 있다(덮어쓰려면 --overwrite): {out_path}")
    save_json(out_path, result["bundle"])
    print(f"병합 완료: 추가 {result['added']}개, 동일 중복 {result['skipped']}개 → {out_path}")
    return 0


def cmd_validate(args) -> int:
    bundle = load_bundle(args.bundle)
    result = validate_bundle(bundle)
    gates = compute_stage_gates(bundle, result)
    if args.json:
        payload = {
            "valid": result["valid"],
            "errors": result["errors"],
            "warnings": result["warnings"],
            "gates": gates,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"번들 검증: {'OK' if result['valid'] else '실패'} ({args.bundle})")
        for message in result["errors"]:
            print(f"  [오류] {message.get('code')}: {message.get('message')}")
        for message in result["warnings"]:
            print(f"  [경고] {message.get('code')}: {message.get('message')}")
        print("단계별 Entry Gate:")
        for stage in STAGES:
            gate = gates[stage]
            print(f"  {stage:>3}  {gate['label']}")
    return 0 if result["valid"] else 1


def cmd_plan_commands(args) -> int:
    bundle = load_bundle(args.bundle)
    plan = plan_commands(
        bundle,
        runtime=args.runtime,
        container=args.container,
        gpt_dir=args.gpt_dir,
        list_path=args.list_path,
        api_port=args.api_port,
        batch_size=args.batch_size,
        is_half=not args.no_half,
    )
    if args.json:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
    else:
        print(render_plan_text(plan), end="")
    return 0 if plan["valid"] else 1


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2
    try:
        if args.command == "init":
            return cmd_init(args)
        if args.command == "add":
            return cmd_add(args)
        if args.command == "import-recordings":
            return cmd_import_recordings(args)
        if args.command == "export-stage":
            return cmd_export_stage(args)
        if args.command == "merge":
            return cmd_merge(args)
        if args.command == "validate":
            return cmd_validate(args)
        if args.command == "plan-commands":
            return cmd_plan_commands(args)
    except InputError as exc:
        print(f"입력 오류: {exc}", file=sys.stderr)
        return 2
    except ValidationError as exc:
        print("번들 검증 실패:", file=sys.stderr)
        for message in exc.errors:
            print(f"  [{message.get('code')}] {message.get('message')}", file=sys.stderr)
        return 1
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
