"""Zeroth-Korean 학습 문장에 무엇이 없는지, 거기서 고른 대본 50개가 어떤지 센다.

stats    저장된 서로 다른 문장 3,003개로 계산한다(기본)
readers  Hugging Face parquet 에서 화자 수와 문장당 낭독자 수까지 다시 센다(duckdb, 약 1분)
"""
import csv, json, re, subprocess, sys, tempfile, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

if sys.argv[1:2] == ["readers"]:
    import duckdb
    files = json.load(urllib.request.urlopen("https://huggingface.co/api/datasets/kresnik/zeroth_korean/parquet/default/train", timeout=30))
    c = duckdb.connect()
    c.execute("INSTALL httpfs; LOAD httpfs;")
    c.execute("CREATE TABLE t AS SELECT speaker_id, trim(text) text FROM read_parquet(?)", [files])
    print("발화, 화자, 서로 다른 문장", c.execute("select count(*),count(distinct speaker_id),count(distinct text) from t").fetchone())
    print("문장당 낭독자 최소/중앙값/평균/최대", c.execute("select min(n),median(n),round(avg(n),2),max(n) from (select count(distinct speaker_id) n from t group by text)").fetchone())
    print("화자당 문장 최소/중앙값/최대", c.execute("select min(n),median(n),max(n) from (select count(distinct text) n from t group by speaker_id)").fetchone())
else:
    source = ROOT / "research/data/zeroth_unique_sentences.tsv"
    with source.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    u = [r["text"] for r in rows]
    print("서로 다른 문장", len(u))
    print("숫자·영어·문장부호가 있는 문장", sum(bool(re.search(r"[^\s가-힣]", t)) for t in u))
    print(f"'다'로 끝남 {sum(t.endswith('다') for t in u)} ({100 * sum(t.endswith('다') for t in u) / len(u):.0f}%), '까'로 끝남 {sum(t.endswith('까') for t in u)}")
    with tempfile.TemporaryDirectory() as d:
        # Zeroth 가 배포하는 모양(문장 ID 와 문장을 빈칸으로 나눈 .trans.txt)으로 바꿔 넣는다
        (Path(d) / "003/000").mkdir(parents=True)
        (Path(d) / "003/000/000_003.trans.txt").write_text("".join(f"{r['id']} {r['text']}\n" for r in rows), encoding="utf-8")
        p = subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "pipeline/scripts/prepare_prompts.py"), "--input", d, "--out-dir", d + "/out", "--target-count", "50", "--seed", "42"], capture_output=True, text=True, encoding="utf-8")
        print("전체 문장에서 대본 고르기:", p.stdout.splitlines()[0])
        picked = [json.loads(x)["text"] for x in (Path(d) / "out/prompts.jsonl").read_text(encoding="utf-8").splitlines()]
    size = lambda rows: sum(len(re.sub(r"\s", "", t)) for t in rows)
    print(f"고른 {len(picked)}개 중 '다'로 끝남 {sum(t.endswith('다') for t in picked)}, 글자 {size(picked)}, 초당 5.03자로 읽으면 {size(picked) / 5.03 / 60:.1f}분")
    with (ROOT / "pipeline/scripts/eval_sentences_ko.tsv").open(encoding="utf-8-sig", newline="") as f:
        rows = [re.sub(r"[^가-힣]", "", r["reading"] or r["text"]) for r in csv.DictReader(f, delimiter="\t")]
    print(f"평가 문장 {len(rows)}개, 읽는 글자 {size(rows)}, {size(rows) / 5.03 / 60:.1f}분")
