#!/usr/bin/env python3
"""블라인드 튜링·MUSHRA 평가 세트(eval_manifest.json)를 만들고, ffmpeg 로 앵커 사본을 만든다.

eval-ui/index.html 이 읽을 평가 매니페스트를 만들고 다음을 검사한다.
  - 문장 번호(예: s01..s30)로 시스템 폴더(me, base, tuned …)의 WAV 를 짝지어 매칭한다.
    매칭 규칙은 pipeline/scripts/eval_tts.py 와 같다(파일 이름의 '_' 토막에 문장 번호가 있으면 맞다).
  - 빠진 문장 번호를 시스템별로 알려 준다.
  - 길이(12초 초과, ITU-R BS.1534-3 권장 상한)와 샘플레이트(불일치·너무 낮음)를 플래그로 표시한다.
  - --generate-anchors 를 주면 ffmpeg 로 3.5 kHz·7 kHz 저역통과 앵커 사본을 만든다.
    UI 의 실시간 앵커 필터와 같은 24차 Butterworth(biquad 12단) 필터를 쓴다.
    --normalize 로 loudnorm(-16 LUFS) 정규화 사본, --matched-degradation 으로
    모든 시스템에 같은 열화를 적용한 사본(3.5 kHz·7 kHz)을 함께 만들 수 있다.

사용 예:
  python3 eval-ui/scripts/prepare_eval_set.py \\
    --system me=data/eval/me --system base=data/eval/base --system tuned=data/eval/tuned \\
    --sentences pipeline/scripts/eval_sentences_ko.tsv \\
    --out data/eval/eval_manifest.json --generate-anchors

종료 코드:
  0  매니페스트 작성 완료(요청한 앵커·사본 생성 포함)
  1  ffmpeg 실행 실패(매니페스트는 기록하고 실패 목록을 남김)
  2  입력 문제(폴더 없음, 옵션 오류, 기존 매니페스트 덮어쓰기 거부 등)
  3  ffmpeg 가 없어 앵커·사본 생성을 건너뜀(매니페스트는 기록)
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import wave
from datetime import datetime, timezone
from pathlib import Path

MANIFEST_FORMAT = "korean-tts-kit-eval-manifest"
MANIFEST_VERSION = 1
DEFAULT_MAX_DURATION_SEC = 12.0
DEFAULT_MIN_SAMPLE_RATE = 16000
DEFAULT_SEED = 42
FILTER_STAGES = 12  # biquad 12단 = 24차 Butterworth (UI 와 같은 필터)
ANCHOR_SPECS = (("anchor_7k", 7000), ("anchor_3p5k", 3500))
MATCHED_SPECS = (("matched_3p5k", 3500), ("matched_7k", 7000))
SENTENCE_TOKEN_RE = re.compile(r"(?:^|[_\-\s])([sqnepl]\d{1,3})(?:$|[_\-\s])", re.IGNORECASE)


class InputError(Exception):
    """사용자가 고칠 수 있는 입력 문제(종료 코드 2)."""


def ensure_utf8_stdio() -> None:
    """Windows 콘솔/파이프에서도 한글 출력이 깨지지 않게 UTF-8 로 재설정한다."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError, OSError):
            pass


def find_ffmpeg() -> str | None:
    return shutil.which("ffmpeg")


def butterworth_qs(stages: int = FILTER_STAGES) -> list[float]:
    """2N차 Butterworth 를 biquad N단으로 만들 때의 Q 값(UI 의 butterworthQs 와 같다)."""
    n = max(1, int(stages))
    return [1.0 / (2.0 * math.cos((2 * k - 1) * math.pi / (4 * n))) for k in range(1, n + 1)]


def lowpass_filter_chain(cutoff_hz: int, stages: int = FILTER_STAGES) -> str:
    """ffmpeg -af 필터 문자열: lowpass(poles=2, width=Q) N단."""
    parts = [
        f"lowpass=f={int(cutoff_hz)}:poles=2:width={q:.6f}"
        for q in butterworth_qs(stages)
    ]
    return ",".join(parts)


def load_sentences_tsv(path: Path) -> list[dict]:
    """eval_sentences_ko.tsv 형식(prompt_id, text, 선택 category)을 읽는다."""
    if not path.is_file():
        raise InputError(f"문장 파일이 없다: {path}")
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    if not lines:
        raise InputError(f"문장 파일이 비어 있다: {path}")
    header = [c.strip() for c in lines[0].split("\t")]
    if "prompt_id" not in header or "text" not in header:
        raise InputError(f"문장 파일에 prompt_id 와 text 열이 필요하다: {path}")
    rows: list[dict] = []
    for lineno, line in enumerate(lines[1:], 2):
        if not line.strip():
            continue
        cols = line.split("\t")
        record = {header[i]: (cols[i].strip() if i < len(cols) else "") for i in range(len(header))}
        pid = record.get("prompt_id", "")
        text = record.get("text", "")
        if not pid:
            raise InputError(f"{path}:{lineno}: prompt_id 가 비어 있다")
        rows.append({"id": pid, "category": record.get("category", ""), "text": text})
    if not rows:
        raise InputError(f"문장 파일에 문장이 없다: {path}")
    return rows


def discover_sentence_ids(folders: list[Path]) -> list[str]:
    """--sentences 가 없을 때 파일 이름에서 문장 번호를 찾는다(예: s01, q03)."""
    ids: set[str] = set()
    for folder in folders:
        for wav in sorted(folder.glob("*.wav")):
            for m in SENTENCE_TOKEN_RE.finditer(wav.stem):
                ids.add(m.group(1))
    return sorted(ids)


def match_wavs(folder: Path, ids: list[str]) -> dict[str, list[Path]]:
    """문장 번호가 파일 이름에 '_' 로 구분된 토막으로 들어 있는 WAV 를 문장별로 이름순으로 모은다.
    pipeline/scripts/eval_tts.py 의 match_wavs 와 같은 규칙이다."""
    found: dict[str, list[Path]] = {}
    for wav in sorted(folder.glob("*.wav")):
        hits = [pid for pid in ids if f"_{pid}_" in f"_{wav.stem}_"]
        if hits:
            # q01 과 q01_2 가 함께 있으면 q01_2.wav 는 둘 다에 걸린다. 긴 번호가 맞다.
            found.setdefault(max(hits, key=len), []).append(wav)
    return found


def probe_wav(path: Path) -> tuple[float, int] | None:
    """PCM WAV 의 (길이 초, 샘플레이트). wave 로 못 읽으면 ffprobe 로 한 번 더 시도한다."""
    try:
        with wave.open(str(path), "rb") as wf:
            rate = wf.getframerate()
            return (wf.getnframes() / rate, rate) if rate > 0 else None
    except (OSError, wave.Error, EOFError):
        pass
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    try:
        proc = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=sample_rate,duration", "-of", "json", str(path)],
            capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    try:
        stream = json.loads(proc.stdout)["streams"][0]
        return (float(stream["duration"]), int(stream["sample_rate"]))
    except (KeyError, IndexError, ValueError, json.JSONDecodeError):
        return None


def parse_system_items(items: list[str]) -> list[tuple[str, Path]]:
    if not items:
        raise InputError("--system 을 하나 이상 지정하세요. 예) --system me=data/eval/me --system base=data/eval/base")
    systems: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for item in items:
        if "=" not in item:
            raise InputError(f"--system 형식이 잘못됐다( id=폴더 ): {item}")
        sid, raw_dir = item.split("=", 1)
        sid = sid.strip()
        raw_dir = raw_dir.strip()
        if not sid or not raw_dir:
            raise InputError(f"--system 형식이 잘못됐다( id=폴더 ): {item}")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", sid):
            raise InputError(f"시스템 id 는 영문/숫자/._- 만 쓴다: {sid}")
        if sid in seen:
            raise InputError(f"시스템 id 가 중복됐다: {sid}")
        seen.add(sid)
        folder = Path(raw_dir)
        if not folder.is_dir():
            raise InputError(f"시스템 폴더가 없다: {folder} (id={sid})")
        systems.append((sid, folder))
    return systems


def build_manifest(args: argparse.Namespace) -> tuple[dict, list[str], int]:
    """매니페스트 딕셔너리, 사람이 읽을 메시지 목록, 종료 코드를 돌려준다."""
    messages: list[str] = []
    systems = parse_system_items(args.system or [])
    max_duration = float(args.max_duration)
    min_sample_rate = int(args.min_sample_rate)

    if args.sentences:
        sentence_rows = load_sentences_tsv(Path(args.sentences))
        ids = [row["id"] for row in sentence_rows]
        meta_by_id = {row["id"]: row for row in sentence_rows}
    else:
        ids = discover_sentence_ids([folder for _sid, folder in systems])
        if not ids:
            raise InputError("폴더에서 문장 번호(s01 등)를 찾지 못했다. --sentences 로 문장 파일을 지정하라.")
        sentence_rows = [{"id": pid, "category": "", "text": ""} for pid in ids]
        meta_by_id = {row["id"]: row for row in sentence_rows}

    if not ids:
        raise InputError("평가할 문장 번호가 없다.")
    duplicate_ids = sorted({pid for pid in ids if ids.count(pid) > 1})
    if duplicate_ids:
        raise InputError(f"문장 번호가 중복됐다: {', '.join(duplicate_ids)}")

    manifest_systems: list[dict] = []
    flags: list[dict] = []
    missing: dict[str, list[str]] = {}
    sentences: list[dict] = []
    system_matches: dict[str, dict[str, list[Path]]] = {}
    sys_id_list = [sid for sid, _folder in systems]

    for sid, folder in systems:
        matches = match_wavs(folder, ids)
        system_matches[sid] = matches
        missing_ids = [pid for pid in ids if pid not in matches]
        if missing_ids:
            missing[sid] = missing_ids
        manifest_systems.append({
            "id": sid,
            "role": "reference" if sid == "me" else "tts",
            "label": "사람 음성 (참조, me)" if sid == "me" else sid,
            "dir": folder.as_posix(),
            "count": len(ids) - len(missing_ids),
            "missing": len(missing_ids),
            "filter_hz": None,
        })

    for pid in ids:
        meta = meta_by_id.get(pid, {"id": pid, "category": "", "text": ""})
        entry: dict = {
            "id": pid,
            "category": meta.get("category", ""),
            "text": meta.get("text", ""),
            "files": {},
            "durations_sec": {},
            "sample_rates": {},
        }
        rates: dict[str, int] = {}
        for sid, folder in systems:
            wavs = system_matches[sid].get(pid)
            if not wavs:
                continue
            wav = wavs[-1]  # eval_tts.py 와 같이 이름순 마지막 파일을 쓴다
            if len(wavs) > 1:
                flags.append({
                    "type": "multiple_takes",
                    "system": sid,
                    "sentence_id": pid,
                    "files": [w.name for w in wavs],
                    "used": wav.name,
                })
            entry["files"][sid] = (folder / wav.name).as_posix()
            info = probe_wav(wav)
            if info is None:
                flags.append({"type": "unreadable_wav", "system": sid, "sentence_id": pid, "file": wav.as_posix()})
                continue
            duration, rate = info
            entry["durations_sec"][sid] = round(duration, 3)
            entry["sample_rates"][sid] = rate
            rates[sid] = rate
            if duration > max_duration:
                flags.append({
                    "type": "duration_gt_max",
                    "system": sid,
                    "sentence_id": pid,
                    "duration_sec": round(duration, 3),
                    "limit_sec": max_duration,
                })
            if rate < min_sample_rate:
                flags.append({
                    "type": "low_sample_rate",
                    "system": sid,
                    "sentence_id": pid,
                    "sample_rate": rate,
                    "min_sample_rate": min_sample_rate,
                })
        if len(set(rates.values())) > 1:
            flags.append({"type": "sample_rate_mismatch", "sentence_id": pid, "sample_rates": rates})
        sentences.append(entry)

    complete = sum(1 for s in sentences if all(sid in s["files"] for sid in sys_id_list))
    missing_count = sum(len(v) for v in missing.values())
    max_dur_seen = max(
        (d for s in sentences for d in s["durations_sec"].values()), default=None
    )

    manifest: dict = {
        "format": MANIFEST_FORMAT,
        "version": MANIFEST_VERSION,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "seed": int(args.seed),
        "max_duration_sec": max_duration,
        "min_sample_rate": min_sample_rate,
        "systems": manifest_systems,
        "sentences": sentences,
        "missing": missing,
        "flags": flags,
        "anchors": {"requested": bool(args.generate_anchors), "generated": False},
        "generated": {},
        "summary": {
            "sentence_count": len(ids),
            "system_count": len(manifest_systems),
            "reference_system": "me" if "me" in sys_id_list else None,
            "complete_sentences": complete,
            "missing_count": missing_count,
            "flag_count": len(flags),
            "duration_gt_max_count": sum(1 for f in flags if f["type"] == "duration_gt_max"),
            "sample_rate_mismatch_count": sum(1 for f in flags if f["type"] == "sample_rate_mismatch"),
            "max_duration_sec": max_dur_seen,
        },
    }
    if "me" not in sys_id_list:
        messages.append("주의: 참조(사람) 시스템 'me' 가 없다. MUSHRA·튜링의 숨김 참조에는 me 폴더가 필요하다.")
        manifest["warnings"] = ["reference system 'me' is missing"]

    exit_code = 0
    if args.generate_anchors:
        exit_code, gen_messages = generate_outputs(manifest, args)
        messages.extend(gen_messages)

    return manifest, messages, exit_code


def run_ffmpeg(ffmpeg: str, args_list: list[str]) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", *args_list],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout or f"ffmpeg exit {proc.returncode}").strip()
    return True, ""


def generate_outputs(manifest: dict, args: argparse.Namespace) -> tuple[int, list[str]]:
    """앵커(3.5 kHz·7 kHz)·정규화·동일 열화 사본을 ffmpeg 로 만든다."""
    messages: list[str] = []
    out_path = Path(args.out)
    anchors_dir = Path(args.anchors_dir) if args.anchors_dir else (out_path.parent / "anchors")
    ffmpeg = find_ffmpeg()
    anchors_meta = manifest["anchors"]
    anchors_meta.update({
        "dir": anchors_dir.as_posix(),
        "low_cutoff_hz": 3500,
        "mid_cutoff_hz": 7000,
        "filter": f"{FILTER_STAGES} biquad Butterworth (24-pole)",
        "systems": [],
    })
    if not ffmpeg:
        msg = (
            "ffmpeg 가 PATH 에 없어 앵커·사본 생성을 건너뜁니다. 매니페스트는 그대로 기록했습니다. "
            "ffmpeg 를 설치한 뒤 --generate-anchors 로 다시 실행하면 3.5 kHz·7 kHz 앵커를 만들 수 있습니다. "
            "(평가 UI 는 파일 없이도 실시간 필터로 앵커를 만들 수 있습니다.)"
        )
        anchors_meta.update({"generated": False, "reason": "ffmpeg_not_found", "message": msg})
        messages.append(msg)
        return 3, messages

    made = 0
    skipped = 0
    failed: list[dict] = []
    anchor_system_ids = []
    anchor_by_sentence: dict[str, dict[str, str]] = {}

    # 1) 앵커(참조 me 를 저역통과): 7 kHz, 3.5 kHz
    for anchor_id, cutoff in ANCHOR_SPECS:
        target_dir = anchors_dir / anchor_id
        target_dir.mkdir(parents=True, exist_ok=True)
        count = 0
        for sentence in manifest["sentences"]:
            ref_path = sentence["files"].get("me")
            if not ref_path:
                continue
            src = Path(ref_path)
            dst = target_dir / f"{sentence['id']}.wav"
            anchor_by_sentence.setdefault(sentence["id"], {})[anchor_id] = dst.as_posix()
            if dst.exists() and not args.overwrite:
                skipped += 1
                count += 1
                continue
            ok, err = run_ffmpeg(ffmpeg, [
                "-y", "-i", str(src), "-af", lowpass_filter_chain(cutoff),
                "-c:a", "pcm_s16le", str(dst),
            ])
            if ok:
                made += 1
                count += 1
            else:
                failed.append({"kind": anchor_id, "sentence_id": sentence["id"], "error": err})
        if count:
            anchor_system_ids.append(anchor_id)
            manifest["systems"].append({
                "id": anchor_id,
                "role": "anchor",
                "label": f"{cutoff / 1000:g} kHz 앵커 (미리 만든 파일)",
                "dir": target_dir.as_posix(),
                "count": count,
                "missing": len(manifest["sentences"]) - count,
                "filter_hz": cutoff,
            })

    for sentence in manifest["sentences"]:
        for anchor_id, path in anchor_by_sentence.get(sentence["id"], {}).items():
            sentence["files"][anchor_id] = path
            sentence.setdefault("anchors", {})[anchor_id] = Path(path).name

    # 2) loudnorm 정규화 사본(요청 시)
    normalized_dir = None
    if args.normalize:
        normalized_dir = anchors_dir / "normalized"
        for sentence in manifest["sentences"]:
            for sid, path in list(sentence["files"].items()):
                if sid.startswith("anchor_"):
                    continue
                target_dir = normalized_dir / sid
                target_dir.mkdir(parents=True, exist_ok=True)
                dst = target_dir / f"{sentence['id']}.wav"
                if dst.exists() and not args.overwrite:
                    skipped += 1
                    continue
                ok, err = run_ffmpeg(ffmpeg, [
                    "-y", "-i", str(path),
                    "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
                    "-ar", str(sentence["sample_rates"].get(sid, 24000)),
                    "-c:a", "pcm_s16le", str(dst),
                ])
                if ok:
                    made += 1
                else:
                    failed.append({"kind": "normalized", "system": sid, "sentence_id": sentence["id"], "error": err})

    # 3) 동일 열화 사본(모든 시스템에 같은 저역통과, 요청 시)
    matched_dirs: dict[str, str] = {}
    if args.matched_degradation:
        for matched_id, cutoff in MATCHED_SPECS:
            root = anchors_dir / matched_id
            matched_dirs[matched_id] = root.as_posix()
            for sentence in manifest["sentences"]:
                for sid, path in list(sentence["files"].items()):
                    if sid.startswith("anchor_"):
                        continue
                    target_dir = root / sid
                    target_dir.mkdir(parents=True, exist_ok=True)
                    dst = target_dir / f"{sentence['id']}.wav"
                    if dst.exists() and not args.overwrite:
                        skipped += 1
                        continue
                    ok, err = run_ffmpeg(ffmpeg, [
                        "-y", "-i", str(path), "-af", lowpass_filter_chain(cutoff),
                        "-c:a", "pcm_s16le", str(dst),
                    ])
                    if ok:
                        made += 1
                    else:
                        failed.append({"kind": matched_id, "system": sid, "sentence_id": sentence["id"], "error": err})

    if not anchor_by_sentence and not failed:
        msg = "참조 시스템 me 의 WAV 가 없어 만들 앵커가 없습니다. 매니페스트는 그대로 기록했습니다."
        anchors_meta.update({"generated": False, "reason": "no_reference_files", "message": msg})
        messages.append(msg)
        return 0, messages

    anchors_meta.update({
        "generated": not failed,
        "partial": bool(failed),
        "systems": anchor_system_ids,
        "generated_files": made,
        "skipped_files": skipped,
        "failed": failed,
    })
    generated = manifest["generated"]
    if normalized_dir is not None:
        generated["normalized"] = {"dir": normalized_dir.as_posix(), "filter": "loudnorm I=-16:TP=-1.5:LRA=11"}
    if matched_dirs:
        generated["matched_degradation"] = {
            "dirs": matched_dirs,
            "cutoffs_hz": {mid: cutoff for mid, cutoff in MATCHED_SPECS},
        }
    manifest["summary"]["generated_files"] = made
    manifest["summary"]["generated_failed"] = len(failed)

    messages.append(
        f"ffmpeg 생성: {made}개 생성, {skipped}개 건너뜀(이미 있음), {len(failed)}개 실패 → {anchors_dir.as_posix()}"
    )
    if failed:
        messages.append("실패 예: " + "; ".join(f"{f.get('kind')}/{f.get('sentence_id')}: {f.get('error')}" for f in failed[:3]))
        return 1, messages
    return 0, messages


def write_manifest(manifest: dict, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def format_summary(manifest: dict, out_path: Path) -> list[str]:
    s = manifest["summary"]
    lines = [
        f"평가 매니페스트: {out_path.as_posix()}",
        f"  문장 {s['sentence_count']}개 · 시스템 {s['system_count']}개 "
        f"({', '.join(sy['id'] for sy in manifest['systems'] if sy['role'] != 'anchor')}) · "
        f"완전한 문장 {s['complete_sentences']}개",
    ]
    if manifest["missing"]:
        parts = [f"{sid} {len(ids)}개 ({', '.join(ids[:5])}{' …' if len(ids) > 5 else ''})" for sid, ids in manifest["missing"].items()]
        lines.append("  빠진 문장: " + " / ".join(parts))
    anchor_systems = [sy for sy in manifest["systems"] if sy["role"] == "anchor"]
    if anchor_systems:
        lines.append("  앵커 시스템: " + ", ".join(f"{sy['id']} {sy['count']}개" for sy in anchor_systems))
    if manifest["flags"]:
        lines.append(f"  플래그 {len(manifest['flags'])}개:")
        for f in manifest["flags"][:12]:
            t = f["type"]
            if t == "duration_gt_max":
                lines.append(f"    - [길이>12초] {f['system']} {f['sentence_id']} {f['duration_sec']}초 > {f['limit_sec']}초")
            elif t == "sample_rate_mismatch":
                lines.append(f"    - [샘플레이트 불일치] {f['sentence_id']}: " + ", ".join(f"{k}={v}" for k, v in f["sample_rates"].items()))
            elif t == "low_sample_rate":
                lines.append(f"    - [낮은 샘플레이트] {f['system']} {f['sentence_id']} {f['sample_rate']}Hz < {f['min_sample_rate']}Hz")
            elif t == "multiple_takes":
                lines.append(f"    - [여러 파일] {f['system']} {f['sentence_id']}: {', '.join(f['files'])} → {f['used']} 사용")
            elif t == "unreadable_wav":
                lines.append(f"    - [읽기 실패] {f['system']} {f['sentence_id']} {f['file']}")
            else:
                lines.append(f"    - [{t}] {json.dumps(f, ensure_ascii=False)}")
        if len(manifest["flags"]) > 12:
            lines.append(f"    … 외 {len(manifest['flags']) - 12}개(매니페스트 flags 참고)")
    anchors = manifest.get("anchors", {})
    if anchors.get("requested"):
        if anchors.get("generated"):
            lines.append(f"  앵커 생성 완료: {anchors.get('generated_files', 0)}개 ({anchors.get('dir')})")
        elif anchors.get("reason") == "ffmpeg_not_found":
            lines.append("  앵커 생성 건너뜀: ffmpeg 없음")
        elif anchors.get("reason") == "no_reference_files":
            lines.append("  앵커 생성 건너뜀: 참조 me WAV 없음")
        elif anchors.get("partial"):
            lines.append(f"  앵커 생성 일부 실패: {len(anchors.get('failed', []))}개")
    return lines


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="블라인드 튜링·MUSHRA 평가 세트 매니페스트(eval_manifest.json) 생성 및 앵커 사본 생성",
    )
    p.add_argument("--system", action="append", metavar="ID=DIR", help="시스템 폴더(반복): 예 --system me=data/eval/me --system base=data/eval/base")
    p.add_argument("--sentences", metavar="TSV", help="문장 목록 TSV(prompt_id, text, 선택 category). 기본: pipeline/scripts/eval_sentences_ko.tsv 형식")
    p.add_argument("--out", default="eval_manifest.json", metavar="JSON", help="출력 매니페스트 경로(기본 eval_manifest.json)")
    p.add_argument("--overwrite", action="store_true", help="기존 매니페스트·생성 파일을 덮어쓴다")
    p.add_argument("--seed", type=int, default=DEFAULT_SEED, help="무작위 순서 기본 시드(기본 42)")
    p.add_argument("--max-duration", type=float, default=DEFAULT_MAX_DURATION_SEC, help="길이 상한 초(기본 12.0, ITU-R BS.1534-3 권장)")
    p.add_argument("--min-sample-rate", type=int, default=DEFAULT_MIN_SAMPLE_RATE, help="최소 샘플레이트(기본 16000)")
    p.add_argument("--generate-anchors", action="store_true", help="ffmpeg 로 3.5 kHz·7 kHz 앵커(me 저역통과)를 만든다")
    p.add_argument("--anchors-dir", metavar="DIR", help="생성 파일 폴더(기본: 매니페스트 옆 anchors/)")
    p.add_argument("--normalize", action="store_true", help="--generate-anchors 와 함께: loudnorm(-16 LUFS) 정규화 사본 생성")
    p.add_argument("--matched-degradation", action="store_true", help="--generate-anchors 와 함께: 모든 시스템의 3.5 kHz·7 kHz 저역통과 사본 생성")
    return p


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    out_path = Path(args.out)
    if out_path.exists() and not args.overwrite:
        print(f"오류: 기존 매니페스트가 있다: {out_path} (덮어쓰려면 --overwrite)", file=sys.stderr)
        return 2
    if (args.normalize or args.matched_degradation) and not args.generate_anchors:
        print("오류: --normalize / --matched-degradation 는 --generate-anchors 와 함께 써야 한다.", file=sys.stderr)
        return 2
    try:
        manifest, messages, exit_code = build_manifest(args)
    except InputError as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 2
    write_manifest(manifest, out_path)
    for line in format_summary(manifest, out_path):
        print(line)
    for msg in messages:
        print(msg, file=sys.stderr if exit_code in (1, 3) else sys.stdout)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
