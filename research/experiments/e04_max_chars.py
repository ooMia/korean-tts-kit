"""원본의 기본 상한 60자와 45자로 고른 50문장이 실제로 10초를 넘는지, 사람이 읽은 길이로 확인한다."""
import json, subprocess, sys, tempfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sec = defaultdict(list)
first = {}
for a in json.loads((ROOT / "research/data/zeroth_clip_seconds.json").read_text(encoding="utf-8")):
    sec[a["text"]].append(a["sec"])
    first.setdefault(a["text"], a["id"])
print("길이를 아는 서로 다른 문장", len(first))
with tempfile.TemporaryDirectory() as d:
    src = Path(d) / "in.jsonl"
    src.write_text("".join(json.dumps({"id": i, "text": t, "license": "CC-BY-4.0"}, ensure_ascii=False) + "\n" for t, i in first.items()), encoding="utf-8")
    for m in (60, 45, 40):
        out = Path(d) / str(m)
        subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "research/baseline/til-pr77-00fc20a/scripts/prepare_prompts.py"), "--input", str(src), "--out-dir", str(out), "--target-count", "50", "--max-chars", str(m)], check=True, capture_output=True)
        s = [sum(v) / len(v) for v in (sec[json.loads(x)["text"]] for x in (out / "prompts.jsonl").read_text(encoding="utf-8").splitlines())]
        print(f"--max-chars {m}: {len(s)}문장 중 10초 초과 {sum(x > 10 for x in s)}개, 합계 {sum(s) / 60:.1f}분")
