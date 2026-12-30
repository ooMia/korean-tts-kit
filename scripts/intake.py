#!/usr/bin/env python3
"""수집함의 녹음을 검사해, 통과한 것만 바뀌지 않는 데이터 스냅샷으로 올린다.

사용 예:
  python scripts/intake.py --dry-run     무엇이 통과하고 무엇이 남는지만 본다
  python scripts/intake.py               data/approved/dataset-vYYYYMMDD/ 를 만든다

- 수집함은 data/inbox/<아무 이름>/ 이다. 녹음기가 내보낸 recordings.jsonl 과 WAV 를 함께 둔다.
  외부에서 받은 의견도 같은 형식으로 넣는다. 소리가 없는 행은 수집함에 남는다.
- 통과 조건: 내 목소리, 허용한 라이선스, 녹음 품질 검사, 평가 문장이 아닐 것, 학습·검증 양쪽에 걸치지 않을 것
- 스냅샷은 지금까지 통과한 녹음 전부를 담고, 한 번 정한 학습·검증 구분은 바꾸지 않는다.
- 이미 올린 녹음을 빼려면 체크섬 앞 12자리(WAV 이름 끝에 있다)를 data/approved/dropped.txt 에 한 줄씩
  적고 다시 실행한다. 이전 스냅샷은 그대로 남는다.
- 수집함의 파일은 지우거나 옮기지 않는다.

종료 코드: 0 됨(새로 올릴 것이 없을 때도), 1 실패, 2 입력 문제, 3 지금은 할 때가 아님
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

import registry
from build_dataset_manifest import (
    first_field,
    license_rejection_reason,
    load_records,
    normalize_license,
    normalize_path,
    normalize_text,
    sanitize_id,
)
from eval_tts import DEFAULT_SENTENCES, letters, load_sentences
from prepare_prompts import is_rejected_take
from quality_gate_cli import analyze_wav
from registry import InputError, Project, Rejected, sha256

SUMS = "SHA256SUMS"
BUNDLE = "pipeline_bundle.json"


# --- 스냅샷 읽기 ---------------------------------------------------------------------------


def _numbered(project: Project) -> dict[tuple[str, int], Path]:
    """{(날짜, 그날의 몇 번째): 폴더}"""
    found = {}
    for path in (project.data / "approved").glob("dataset-v*"):
        if name := re.fullmatch(r"dataset-v(\d{8})(?:-(\d+))?", path.name):
            found[name[1], int(name[2] or 1)] = path
    return found


def snapshots(project: Project) -> list[Path]:
    """오래된 것부터."""
    return [path for _, path in sorted(_numbered(project).items())]


def verify_snapshot(folder: Path) -> dict:
    """모든 파일이 만들 때와 같은지 확인하고 번들을 돌려준다."""
    sums = folder / SUMS
    if not sums.is_file():
        raise InputError(f"데이터 스냅샷이 아니다({SUMS} 가 없다): {folder}. 녹음은 data/inbox/ 에 넣고 intake.py 로 올린다.")
    expected = {name: digest for digest, name in (line.split("  ", 1) for line in sums.read_text(encoding="utf-8").splitlines())}
    actual = {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file() and p != sums}
    changed = [name for name in sorted(expected.keys() | actual) if name not in actual or sha256(folder / name) != expected.get(name)]
    if changed:
        raise Rejected(f"스냅샷이 만들 때와 다르다: {folder.name} 의 {', '.join(changed)}")
    return json.loads((folder / BUNDLE).read_text(encoding="utf-8"))


def _keys(item: dict) -> dict[str, str]:
    """학습과 검증 양쪽에 있으면 안 되는 것들."""
    return {"묶음": item["group_id"], "대본 번호": item["prompt_id"], "문장": letters(item["text"])}


def leaks(bundle: dict) -> list[str]:
    """학습과 검증 양쪽에 들어 있는 묶음·대본 번호·문장."""
    sides: dict[tuple[str, str], set[str]] = {}
    for item in bundle["artifacts"]:
        for key in _keys(item).items():
            sides.setdefault(key, set()).add(item["split"])
    return [f"{name} {value!r}" for (name, value), splits in sides.items() if len(splits) > 1]


# --- 검사 ----------------------------------------------------------------------------------


def refusal(row: dict, wav: Path | None, speaker: str, evaluated: set[str]) -> str | None:
    """올리지 않을 이유. 없으면 None."""
    text = normalize_text(row.get("text") or "")
    if wav is None:
        return "음성이 없다. 글로 받은 의견은 새 대본을 만들 때 쓴다"
    if not wav.is_file():
        return f"파일이 없다: {wav.name}"
    if is_rejected_take(row):
        return "녹음할 때 불량으로 표시했다"
    if row.get("speaker") != speaker:
        return f"다른 화자다: {row.get('speaker')!r}"
    if not normalize_license(row.get("license") or ""):
        return license_rejection_reason(row.get("license") or "")
    if not letters(text):
        return "대본이 비어 있다"
    if "|" in text:
        return "대본에 쓸 수 없는 글자 '|' 가 있다"
    if letters(text) in evaluated:
        return "평가에 쓰는 문장이다. 학습하면 평가할 수 없다"
    try:
        report = analyze_wav(wav)
    except ValueError as exc:
        return str(exc)
    failed = [reason["detail"] for reason in report["reasons"] if reason["status"] == "fail"]
    return "; ".join(failed) or None


class Draft:
    """만들고 있는 스냅샷. 이전 스냅샷의 내용에서 시작한다."""

    def __init__(self, project: Project) -> None:
        self.settings = project.config["intake"]
        path = project.data / "approved" / "dropped.txt"
        lines = path.read_text(encoding="utf-8-sig").splitlines() if path.exists() else []
        self.dropped = tuple(line.strip().lower() for line in lines if line.strip() and not line.startswith("#"))
        if any(not re.fullmatch(r"[0-9a-f]{12,64}", prefix) for prefix in self.dropped):
            raise InputError(f"{path} 에는 체크섬의 앞 12자리 이상을 한 줄에 하나씩 적는다")
        self.previous = snapshots(project)[-1] if snapshots(project) else None
        before = verify_snapshot(self.previous) if self.previous else {"artifacts": [], "prompts": []}
        self.items = [item for item in before["artifacts"] if not self.is_dropped(item["sha256"])]
        self.removed = len(before["artifacts"]) - len(self.items)
        self.prompts = {prompt["prompt_id"]: prompt for prompt in before["prompts"]}
        self.sources: dict[str, Path] = {}
        self.rewritten = 0
        self.sides = {key: item["split"] for item in self.items for key in _keys(item).items()}

    def is_dropped(self, digest: str) -> bool:
        return digest.startswith(self.dropped) if self.dropped else False

    def has(self, digest: str) -> bool:
        return any(item["sha256"] == digest for item in self.items)

    def add(self, row: dict, wav: Path, digest: str) -> str | None:
        """녹음을 더한다. 학습과 검증 양쪽에 걸치면 더하지 않고 이유를 돌려준다."""
        text = normalize_text(row["text"])
        number = sanitize_id(row.get("prompt_id") or "", f"x{digest[:8]}")
        if number in self.prompts and self.prompts[number]["text"] != text:
            # 대본 파일을 새로 만들면 번호가 처음부터 다시 시작한다
            number += "-" + hashlib.sha256(text.encode()).hexdigest()[:6]
        used = {item["take"] for item in self.items if item["prompt_id"] == number}
        take = next(n for n in range(int(row.get("take") or 1), 10**6) if n not in used)
        item = {
            "id": f"me:{number}:t{take}",
            "prompt_id": number,
            "take": take,
            "role": "me",
            "speaker_id": row["speaker"],
            "group_id": str(row.get("group_id") or f"g-{number}"),
            "source_stage": "1",
            "sha256": digest,
            "parent_id": None,
            "status": "verified",
            "split": None,
            "path": f"wavs/{number}_{digest[:12]}.wav",
            "text": text,
            "license": normalize_license(row["license"]),
        }
        known = {self.sides[key] for key in _keys(item).items() if key in self.sides}
        if len(known) > 1:
            return "학습 쪽 녹음과 검증 쪽 녹음에 함께 걸린다(누수)"
        item["split"] = known.pop() if known else self.draw(item["group_id"])
        self.sides.update({key: item["split"] for key in _keys(item).items()})
        self.prompts.setdefault(
            number, {"prompt_id": number, "text": text, "license": item["license"], "group_id": item["group_id"]}
        )
        self.items.append(item)
        self.sources[digest] = wav
        return None

    def rewrite(self, digest: str, given: str) -> str | None:
        """이미 올린 녹음의 대본을 사람이 고친 대로 바꾼다. 학습·검증 구분은 그대로다."""
        item, text = next(item for item in self.items if item["sha256"] == digest), normalize_text(given)
        if item["text"] == text:
            return None
        if self.sides.get(("문장", letters(text)), item["split"]) != item["split"]:
            return "고친 대본이 학습과 검증 양쪽에 걸린다(누수)"
        if any(other["prompt_id"] == item["prompt_id"] for other in self.items if other is not item):
            # 같은 번호의 다른 녹음은 옛 대본을 읽었으므로 번호를 나눈다
            item["prompt_id"] += "-" + hashlib.sha256(text.encode()).hexdigest()[:6]
            item["id"] = f"me:{item['prompt_id']}:t{item['take']}"
        item["text"] = text
        self.sides.update({key: item["split"] for key in _keys({**item, "text": text}).items()})
        self.prompts[item["prompt_id"]] = {
            "prompt_id": item["prompt_id"], "text": text, "license": item["license"], "group_id": item["group_id"],
        }
        self.rewritten += 1
        return None

    def draw(self, group: str) -> str:
        """묶음 이름만으로 정하므로 언제 다시 해도 같다."""
        number = hashlib.sha256(f"{self.settings['seed']}:{group}".encode()).digest()
        return "val" if int.from_bytes(number[:4], "big") / 2**32 < self.settings["val_ratio"] else "train"


# --- 스냅샷 쓰기 ---------------------------------------------------------------------------


def _place(source: Path, target: Path, link: bool) -> None:
    if link:  # 이전 스냅샷의 파일은 바뀌지 않으므로 자리를 두 번 차지하지 않게 한다
        try:
            return os.link(source, target)
        except OSError:
            pass
    shutil.copyfile(source, target)


def seal(project: Project, draft: Draft, held: list[dict]) -> Path:
    """스냅샷 폴더를 만든다. 다 쓴 뒤에 이름을 바꾸므로 반쯤 쓴 스냅샷은 남지 않는다."""
    today = time.strftime("%Y%m%d")
    number = 1 + max((n for day, n in _numbered(project) if day == today), default=0)
    name = f"dataset-v{today}" + (f"-{number}" if number > 1 else "")
    folder = project.data / "approved" / name
    building = folder.with_name(f".{name}")
    shutil.rmtree(building, ignore_errors=True)
    (building / "wavs").mkdir(parents=True)

    for item in draft.items:
        source = draft.sources.get(item["sha256"])
        _place(source or draft.previous / item["path"], building / item["path"], link=source is None)
        if sha256(building / item["path"]) != item["sha256"]:
            raise Rejected(f"옮기는 동안 파일이 바뀌었다: {item['id']}")
    used = {item["prompt_id"] for item in draft.items}
    bundle = {
        "format": "korean-tts-kit-pipeline-bundle",
        "version": 1,
        "created_at": registry.now(),
        "updated_at": registry.now(),
        "label": name,
        "prompts": [prompt for number, prompt in draft.prompts.items() if number in used],
        "stages": {},
        "artifacts": draft.items,
    }
    if found := leaks(bundle):
        raise Rejected("학습과 검증에 함께 들어간 것이 있다: " + ", ".join(found))
    registry.write_json(building / BUNDLE, bundle)
    report = {
        "dataset_version": name,
        "previous": draft.previous.name if draft.previous else None,
        "added": [item["id"] for item in draft.items if item["sha256"] in draft.sources],
        "removed": draft.removed,
        "held": held,
    }
    registry.write_json(building / "intake_report.json", report)
    files = sorted(p for p in building.rglob("*") if p.is_file())
    sums = "".join(f"{sha256(p)}  {p.relative_to(building).as_posix()}\n" for p in files)
    (building / SUMS).write_text(sums, encoding="utf-8", newline="\n")
    registry.settle(building, folder, [*files, building / SUMS])
    return folder


def gather(project: Project) -> tuple[Draft, list[dict]]:
    """수집함을 검사해 올릴 것을 모은다. 아무것도 쓰지 않는다. (만들 스냅샷, 수집함에 남길 것과 이유)"""
    draft = Draft(project)
    evaluated = {letters(s[key]) for s in load_sentences(DEFAULT_SENTENCES).values() for key in ("text", "reading") if s.get(key)}
    held = []
    for manifest in sorted((project.data / "inbox").glob("*/recordings.jsonl")):
        try:
            rows = load_records(manifest)
        except ValueError as exc:
            raise InputError(f"{manifest.parent.name}/{exc}") from exc
        for row in rows:
            audio = first_field(row, ("audio", "filename"))
            wav = manifest.parent / Path(normalize_path(audio)).name if audio else None
            digest = sha256(wav) if wav and wav.is_file() else ""
            if draft.is_dropped(digest):
                continue
            if draft.has(digest):
                if row.get("text_edited_at") and (reason := draft.rewrite(digest, row["text"])):
                    held.append({"where": f"{manifest.parent.name}/{manifest.name}:{row['_line']}", "reason": reason})
                continue
            reason = refusal(row, wav, draft.settings["speaker"], evaluated) or draft.add(row, wav, digest)
            if reason:
                held.append({"where": f"{manifest.parent.name}/{manifest.name}:{row['_line']}", "reason": reason})
    return draft, held


def intake(project: Project, args: argparse.Namespace) -> None:
    draft, held = gather(project)
    for item in held:
        print(f"남김  {item['where']}  {item['reason']}")
    print(f"통과 {len(draft.sources)}개, 뺌 {draft.removed}개, 수집함에 남김 {len(held)}개")
    if draft.rewritten:
        print(f"대본 고침 {draft.rewritten}개")
    if not draft.items or not (draft.sources or draft.removed or draft.rewritten):
        print("새로 올릴 것이 없어 스냅샷을 만들지 않았다.")
    elif args.dry_run:
        print("--dry-run 이라 스냅샷을 만들지 않았다.")
    else:
        folder = seal(project, draft, held)
        val = sum(item["split"] == "val" for item in draft.items)
        print(f"스냅샷 {folder.name}: 학습 {len(draft.items) - val}개, 검증 {val}개 → {folder}")


def main(argv: list[str] | None = None) -> int:
    return registry.run(intake, registry.make_parser(__doc__).parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
