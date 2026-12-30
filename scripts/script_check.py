#!/usr/bin/env python3
"""학습 녹음을 받아 적어 대본과 다르게 읽은 것을 찾는다. 사람이 확인할 목록만 만들고, 녹음을 빼거나 대본을 바꾸지 않는다(Issue #8).

사용 예:
  python scripts/script_check.py              아직 받아 적지 않은 녹음을 받아 적는다
  python scripts/script_check.py --dry-run    몇 개를 받아 적을지만 본다

- 받아쓰기는 자동 평가와 같은 모델로 CPU 에서 한다. 결과는 data/studio/script_heard.json 에 녹음의 체크섬으로 남아,
  다시 실행하면 새 녹음만 받아 적는다. 도중에 멈춰도 그때까지 한 것은 남는다.
- 받아쓰기도 틀린다. 그래서 다르다고 나온 녹음은 통합 화면(학습)에서 듣고 "대본대로 읽음" 으로 확인하거나,
  실제로 말한 대로 대본을 고치거나, 다시 녹음한다.

종료 코드: 0 됨, 2 입력 문제, 그 밖은 실패
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import registry
import eval_tts
from build_dataset_manifest import load_records
from eval_tts import letters, score
from prepare_prompts import is_rejected_take
from registry import InputError, Project

FLAG_PERCENT = 10.0  # 대본과 이보다 많이 다르면 확인할 목록에 넣는다. 받아쓰기도 한두 글자는 틀린다
# 원본 말뭉치의 오타. 받아쓰기가 대본과 같게 나와도 알린다: 문장 번호 → (오타, 알릴 말)
TYPOS = {"108_003_1945": ("이십 육 로", "대본에 “도”가 빠진 것으로 보입니다(이십 육 로 → 이십 육 도로).")}


def _load(path: Path) -> dict:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def heard_file(project: Project) -> Path:
    return project.data / "studio" / "script_heard.json"


def confirmed_file(project: Project) -> Path:
    return project.data / "studio" / "script_confirmed.json"


def recordings(project: Project) -> list[tuple[Path, dict]]:
    """학습에 반영한 녹음(소리 파일, 행). 읽지 못하는 목록은 건너뛴다."""
    found = []
    for manifest in sorted((project.data / "inbox").glob("*/recordings.jsonl")):
        try:
            rows = load_records(manifest)
        except (OSError, ValueError):
            continue
        for row in rows:
            name = Path(str(row.get("audio") or row.get("filename") or "")).name
            if name and row.get("text") and not is_rejected_take(row) and (manifest.parent / name).is_file():
                found.append((manifest.parent / name, row))
    return found


def digest(path: Path, row: dict) -> str:
    return str(row.get("sha256") or registry.sha256(path)).lower()


def read_numbers(text: str) -> str:
    """받아쓰기가 적은 26 을 대본처럼 이십육으로 바꾼다."""
    def read(found: re.Match) -> str:
        number, out = int(found.group().replace(",", "")), ""
        if not 0 < number < 10**12:
            return found.group()
        for unit in ("", "만", "억"):
            number, part = divmod(number, 10_000)
            said = "".join(
                ("" if n == "1" and place else "일이삼사오육칠팔구"[int(n) - 1]) + place
                for n, place in zip(f"{part:04d}", ("천", "백", "십", "")) if n != "0"
            )
            out = ("" if said == "일" and unit == "만" else said) + unit + out if said else out
        return out

    return re.sub(r"\d[\d,]*", read, text)


def review(project: Project) -> dict:
    """받아 적은 결과 요약. flagged 는 사람이 확인할 녹음이고, 많이 다른 것이 앞이다."""
    heard, confirmed = _load(heard_file(project)).get("heard") or {}, _load(confirmed_file(project))
    takes, checked, flagged = recordings(project), 0, []
    for path, row in takes:
        key = digest(path, row)
        said = heard.get(key)
        checked += said is not None
        text = str(row["text"])
        if not letters(text) or confirmed.get(key) == letters(text):
            continue
        percent = None
        if said is not None:
            wrong, total = min(score({"text": text}, said), score({"text": text}, read_numbers(said)))
            percent = round(100 * wrong / total, 1)
        typo, note = TYPOS.get(str(row.get("prompt_id")), ("", ""))
        note = note if typo and typo in text else ""
        if note or (percent is not None and percent > FLAG_PERCENT):
            flagged.append({
                "id": key[:12], "prompt_id": row.get("prompt_id"), "take": int(row.get("take") or 1), "text": text,
                "heard": said, "percent": percent, "note": note, "editable": path.parent.name == "studio",
            })
    flagged.sort(key=lambda item: (not item["note"], -(item["percent"] or 0)))
    return {"total": len(takes), "checked": checked, "flagged": flagged}


def check(project: Project, args: argparse.Namespace) -> None:
    takes = recordings(project)
    if not takes:
        raise InputError("받아 적을 학습 녹음이 없다. 학습 문장을 먼저 녹음한다.")
    model = project.config["gate"]["asr_model"]
    before = _load(heard_file(project))
    heard = dict(before.get("heard") or {}) if before.get("model") == model else {}
    waiting = [(path, row, key) for path, row in takes if (key := digest(path, row)) not in heard]
    if args.dry_run:
        print(f"받아 적을 녹음 {len(waiting)}개, 이미 한 녹음 {len(takes) - len(waiting)}개")
        return
    try:
        asr = eval_tts.load_asr(model, "cpu") if waiting else None
    except eval_tts.InputError as exc:
        raise InputError(f"{exc}. 처음 한 번은 인터넷에서 내려받는다. 인터넷 연결과 디스크 여유를 확인한 뒤 다시 한다.") from exc
    heard_file(project).parent.mkdir(parents=True, exist_ok=True)
    for number, (path, _row, key) in enumerate(waiting, 1):
        segments, _info = asr.transcribe(str(path), language="ko", beam_size=5, condition_on_previous_text=False)
        heard[key] = "".join(segment.text for segment in segments).strip()
        registry.write_json(heard_file(project), {"model": model, "heard": heard})
        print(f"[{number}/{len(waiting)}] {path.name}", flush=True)
    print(f"대본과 대조한 녹음 {len(takes)}개, 확인할 녹음 {len(review(project)['flagged'])}개")


def main(argv: list[str] | None = None) -> int:
    return registry.run(check, registry.make_parser(__doc__).parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
