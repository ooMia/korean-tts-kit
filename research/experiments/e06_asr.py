"""사람이 제대로 읽은 녹음도 받아쓰기로 재면 몇 % 틀리는지 본다.

score              저장된 전사 결과로 다시 계산한다(기본). 숫자를 한글로 풀면 얼마나 줄어드는지도 본다
run <캐시>         Zeroth 시험 녹음 45개를 eval_tts.py 로 다시 받아 적고 표를 만든다(약 5분, 모델 약 1.6GB)
params <캐시>      빈 결과가 나온 녹음에 beam_size 를 바꿔 본다
"""
import json, random, re, subprocess, sys, tarfile, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA, EVAL = ROOT / "research/data", ROOT / "pipeline/scripts/eval_tts.py"
mode = (sys.argv[1:] or ["score"])[0]


def report(folder):
    subprocess.run([sys.executable, "-X", "utf8", str(EVAL), "report", "--system", f"human={folder}", "--sentences", str(DATA / "asr_human_sentences.tsv")], check=True)
    rows = [json.loads(x) for x in (Path(folder) / "asr.jsonl").read_text(encoding="utf-8").splitlines()]
    print("녹음", len(rows), "빈 결과", sum(not r["asr_text"] for r in rows), "숫자로 적은 것", sum(bool(re.search(r"\d", r["asr_text"])) for r in rows))


def audio(cache, ids, to):
    """캐시의 압축 앞부분에서 필요한 FLAC 만 꺼낸다. 끝이 잘린 압축이라 마지막 오류는 정상이다."""
    want, got = set(ids), {}
    try:
        with tarfile.open(Path(cache) / "zeroth-part/part.tgz", "r|gz") as t:
            for m in t:
                name = Path(m.name)
                if name.suffix == ".flac" and name.stem in want:
                    got[name.stem] = to / name.name
                    got[name.stem].write_bytes(t.extractfile(m).read())
    except (EOFError, tarfile.ReadError):
        pass
    assert want == set(got), want - set(got)
    return got


def sino(n):
    """정수를 한자어 숫자로 읽는다. 날짜·금액 읽기에 맞고 '세 시' 같은 고유어 읽기는 다루지 않는다."""
    out = ""
    for unit, big in ((10**8, "억"), (10**4, "만"), (1, "")):
        q, n = divmod(n, unit)
        part = ""
        for v, name in ((1000, "천"), (100, "백"), (10, "십"), (1, "")):
            d, q = divmod(q, v)
            if d:
                part += ("" if d == 1 and v > 1 else "영일이삼사오육칠팔구"[d]) + name
        if part:
            out += ("" if part == "일" and big == "만" else part) + big
    return out or "영"


def spell(text):
    text = re.sub(r"(\d),(?=\d{3})", r"\1", text).replace("%", "퍼센트")
    return re.sub(r"\d+", lambda m: sino(int(m[0])), text)


def interval(pairs, draws=2000):
    """문장을 다시 뽑아 구한 전체 CER 의 95% 구간."""
    rng = random.Random(0)
    boots = sorted(cer([rng.choice(pairs) for _ in pairs]) for _ in range(draws))
    return f"{boots[draws // 40]:.1f}~{boots[draws - draws // 40 - 1]:.1f}%"


if mode == "score":
    sys.stdout.reconfigure(line_buffering=True)
    sys.path.insert(0, str(EVAL.parent))
    from eval_tts import cer, edit_distance, letters
    for name in ("small", "turbo"):
        rows = [json.loads(x) for x in (DATA / f"asr_human_{name}_beam1.jsonl").read_text(encoding="utf-8").splitlines()]
        print(f"{name} beam 1: 녹음 {len(rows)} 빈 결과 {sum(not r['asr_text'] for r in rows)} 숫자로 적은 것 {sum(bool(re.search(r'[0-9]', r['asr_text'])) for r in rows)}")
        for label, fix in (("받아 적은 그대로", str), ("숫자를 한글로 풀면", spell)):
            pairs = [(edit_distance(letters(r["ref"]), letters(fix(r["asr_text"]))), len(letters(r["ref"]))) for r in rows]
            worst = max(range(len(rows)), key=lambda i: pairs[i][0] / pairs[i][1])
            print(f"   {label}: CER {cer(pairs):.1f}% (95% 구간 {interval(pairs)}), 가장 나쁜 녹음 {rows[worst]['utt_id']} {pairs[worst][0] / pairs[worst][1]:.0%}")
    print("turbo beam 5:")
    report(DATA / "asr_human_turbo_beam5")
elif mode == "run":
    import soundfile as sf
    ids = [json.loads(x)["prompt_id"] for x in (DATA / "asr_human_turbo_beam5/asr.jsonl").read_text(encoding="utf-8").splitlines()]
    with tempfile.TemporaryDirectory() as d:
        human = Path(d) / "human"
        human.mkdir()
        for i, p in audio(sys.argv[2], ids, Path(d)).items():
            x, sr = sf.read(p)
            sf.write(human / f"{i}.wav", x, sr, subtype="PCM_16")
        subprocess.run([sys.executable, "-X", "utf8", str(EVAL), "transcribe", "--wav-dir", str(human), "--sentences", str(DATA / "asr_human_sentences.tsv")], check=True, stdout=subprocess.DEVNULL)
        report(human)
else:
    from faster_whisper import WhisperModel
    m = WhisperModel("large-v3-turbo", device="cpu", compute_type="int8")
    with tempfile.TemporaryDirectory() as d:
        for i, p in sorted(audio(sys.argv[2], ["118_003_0066", "147_003_0237", "105_003_0029"], Path(d)).items()):
            for name, kw in {"beam 1": dict(beam_size=1), "beam 5": dict(beam_size=5), "beam 5 + 무음 기준 끔": dict(beam_size=5, no_speech_threshold=None), "beam 5 + VAD": dict(beam_size=5, vad_filter=True)}.items():
                s, _ = m.transcribe(str(p), language="ko", condition_on_previous_text=False, **kw)
                print(f"{i} {name}: {''.join(x.text for x in s).strip()!r}", flush=True)
