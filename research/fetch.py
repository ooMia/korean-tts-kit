#!/usr/bin/env python3
"""실험에 쓰는 외부 코드와 자료를 고정된 주소에서 받아 체크섬을 확인한다.

사용법: python research/fetch.py <묶음> [<묶음> ...]     묶음 이름은 sources.lock.tsv 의 group 열
받은 파일은 research/cache/<묶음>/ 에 두며 git 에 넣지 않는다. 이미 있고 체크섬이 같으면 다시 받지 않는다.
종료 코드: 0 성공, 1 받지 못했거나 체크섬이 다름, 2 묶음 이름이 틀림
"""
import csv, hashlib, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
CACHE = HERE / "cache"


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def fetch(row: dict) -> str | None:
    """한 파일을 받는다. 문제가 있으면 이유를 돌려준다."""
    out = CACHE / row["group"] / row["path"]
    if out.is_file() and digest(out) == row["sha256"]:
        return None
    out.parent.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": "Mozilla/5.0"}
    if row["group"] == "zeroth-part":  # 전체 압축 파일의 앞부분만 받는다
        headers["Range"] = f"bytes=0-{int(row['bytes']) - 1}"
    error = ""
    for wait in (0, 2, 5):
        time.sleep(wait)
        try:
            with urllib.request.urlopen(urllib.request.Request(row["url"], headers=headers), timeout=120) as r:
                out.write_bytes(r.read(int(row["bytes"]) + 1))
            if digest(out) == row["sha256"]:
                return None
            error = "체크섬이 다르다"
        except OSError as e:
            error = str(e)
    out.unlink(missing_ok=True)
    return f"{row['group']}/{row['path']}: {error}"


def main(groups: list[str]) -> int:
    with (HERE / "sources.lock.tsv").open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    known = {r["group"] for r in rows}
    if not groups or not set(groups) <= known:
        print("묶음:", ", ".join(sorted(known)), file=sys.stderr)
        return 2
    with ThreadPoolExecutor(8) as ex:
        errors = [e for e in ex.map(fetch, [r for r in rows if r["group"] in groups]) if e]
    print(f"FETCH: {'FAIL' if errors else 'OK'} {' '.join(groups)}", *errors, sep="\n- " if errors else "")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
