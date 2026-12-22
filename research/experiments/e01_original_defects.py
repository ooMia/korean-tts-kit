"""원본 PR 77 과 지금 스크립트에 같은 입력을 넣어 비교한다. 음성은 코드로 만든 신호다."""
import json, math, struct, subprocess, sys, tempfile, wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OLD, NEW = ROOT / "research/baseline/til-pr77-00fc20a/scripts", ROOT / "pipeline/scripts"
T = "오늘은 날씨가 맑아서 산책하기 좋겠어요"


def run(where, script, *args):
    p = subprocess.run([sys.executable, "-X", "utf8", str(where / script), *map(str, args)], cwd=W, capture_output=True, text=True, encoding="utf-8")
    return p.returncode, (p.stdout + p.stderr).strip().replace(str(W), "<작업>")


def both(title, script, *args, lines=1):
    print(f"## {title}")
    for name, where in (("원본", OLD), ("현재", NEW)):
        code, out = run(where, script, *args, *(("--out-dir", f"out_{name}_{len(title)}") if script == "prepare_prompts.py" and "--input" in args else ()))
        text = [x for x in out.splitlines() if not x.startswith(("usage", " "))]
        print(f"{name} exit={code} | " + " / ".join(text[-lines:] if code else text[:lines])[:260])


def wav(name, sec, rate=48000, amp=0.3):
    p = W / name
    p.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(p), "wb") as f:
        f.setnchannels(1); f.setsampwidth(2); f.setframerate(rate)
        f.writeframes(b"".join(struct.pack("<h", int(max(-1, min(1, amp * math.sin(2 * math.pi * 220 * i / rate))) * 32767)) for i in range(int(sec * rate))))


def jsonl(name, *rows):
    (W / name).parent.mkdir(parents=True, exist_ok=True)
    (W / name).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def rec(pid, audio, text=T, speaker="me", **kw):
    return {"prompt_id": pid, "audio": audio, "speaker": speaker, "text": text, "duration_sec": 5.0, "license": "CC-BY-4.0", **kw}


def build(title, name, lines=1):
    both(title, "build_dataset_manifest.py", "--input", name, "--gpt-sovits-list", "out.list", "--val-ratio", "0", "--overwrite", lines=lines)


with tempfile.TemporaryDirectory() as d:
    W = Path(d).resolve()
    p = subprocess.run([sys.executable, "-X", "utf8", str(OLD / "test_pipeline.py")], cwd=W, capture_output=True, text=True, encoding="utf-8")
    print("## 원본에 들어 있던 테스트\n원본 " + " ".join(p.stderr.split("-" * 70)[-1].split()))
    z = W / "zeroth/003"
    for spk, a, b in (("104", "인사를 결정하는 과정에서 지도부가 충분한 상의를 거치지 않았다", "그는 전화번호를 바꾸고 새로운 곳에서 다시 일을 시작했다"),
                      ("105", "오늘 아침에는 안개가 짙게 끼어 앞이 잘 보이지 않았다", "우리는 좁은 골목길을 따라 천천히 걸어 내려갔다")):
        (z / spk).mkdir(parents=True)
        (z / spk / f"{spk}_003.trans.txt").write_text(f"{spk}_003_0001 {a}\n{spk}_003_0002 {b}\n", encoding="utf-8")
    files = sorted(p.relative_to(W).as_posix() for p in z.rglob("*.txt"))
    both("bash 가 와일드카드를 파일 두 개로 펼쳤을 때", "prepare_prompts.py", "--input", *files)
    both("PowerShell 처럼 와일드카드를 글자 그대로 넘겼을 때", "prepare_prompts.py", "--input", "zeroth/*.trans.txt")
    both("압축을 푼 폴더를 넘겼을 때", "prepare_prompts.py", "--input", "zeroth")
    (W / "validated.tsv").write_text("client_id\tpath\tsentence_id\tsentence\nabc\tcommon_voice_ko_1.mp3\ts1\t저는 오늘 도서관에서 책을 두 권 빌렸어요.\ndef\tcommon_voice_ko_2.mp3\ts2\t내일 회의는 몇 시에 시작하나요?\n", encoding="utf-8")
    both("Common Voice TSV", "prepare_prompts.py", "--input", "validated.tsv")
    for name in ("원본", "현재"):
        p = W / f"out_{name}_{len('Common Voice TSV')}/prompts.jsonl"
        if p.is_file():
            r = json.loads(p.read_text(encoding="utf-8").splitlines()[0])
            print(f"   {name} 대본={r['text']} source={r['source']} license={r['license']}")

    wav("clips/utt_1.wav", 5); wav("clips/utt_2.wav", 0.4); wav("clips/utt_3.wav", 5, 8000); wav("clips/utt_4.wav", 5, 48000, 9)
    wav("clips/read/utt_5.wav", 5); wav("clips/shadow/utt_5.wav", 5)
    jsonl("a.jsonl", rec("p1", "clips/utt_1.wav", status="rejected", accepted=False), rec("p2", "clips/utt_4.wav", "다른 문장을 천천히 읽어 봅니다"))
    build("녹음기가 탈락시킨 take 가 섞였을 때", "a.jsonl")
    jsonl("b.jsonl", rec("p1", "clips/utt_1.wav"), rec("p1", "clips/utt_4.wav", speaker="zeroth_187"))
    build("두 사람이 같은 문장을 읽었을 때", "b.jsonl")
    jsonl("c.jsonl", rec("p1", "clips/nope.wav"))
    build("녹음 파일이 없을 때", "c.jsonl")
    jsonl("d.jsonl", rec("p1", "clips/read/utt_5.wav"), rec("p2", "clips/shadow/utt_5.wav", "다른 문장을 천천히 읽어 봅니다"))
    build("폴더만 다르고 파일 이름이 같을 때", "d.jsonl")
    jsonl("prompts.jsonl", *({"prompt_id": f"p{i}", "text": T, "license": "CC-BY-4.0"} for i in (2, 3, 4)))
    jsonl("f.jsonl", *(rec(f"p{i}", f"clips/utt_{i}.wav") for i in (2, 3, 4)))
    both("0.4초·8kHz 파일을 5초라고 적었을 때", "prepare_prompts.py", "--verify-manifest", "f.jsonl", "--prompts", "prompts.jsonl", "--check-files", lines=6)
    no_text = rec("p2", "clips/utt_1.wav")
    del no_text["text"]
    jsonl("h.jsonl", no_text)
    both("녹음 목록에 text 가 없을 때 검증", "prepare_prompts.py", "--verify-manifest", "h.jsonl", "--prompts", "prompts.jsonl", "--check-files")
    build("녹음 목록에 text 가 없을 때 빌드", "h.jsonl")
    jsonl("g.jsonl", rec("p1", "clips/utt_1.wav"))
    for name, where in (("원본", OLD), ("현재", NEW)):
        run(where, "build_dataset_manifest.py", "--input", "g.jsonl", "--gpt-sovits-list", "g.list", "--val-ratio", "0", "--overwrite")
        path = (W / "g.list").read_text(encoding="utf-8").split("|")[0]
        print(f"## 학습 목록의 음성 경로: {name} {'절대 경로' if Path(path).is_absolute() else '상대 경로'} {path.replace(str(W), '<작업>').replace(W.as_posix(), '<작업>')}")

    # 녹음기(recorder/) 형식: 다시 녹음한 take, 섀도잉, 폴더가 다른 곳에서 실행
    rows = [{"prompt_id": f"q{i}", "text": t, "license": "CC-BY-4.0"} for i, t in enumerate(("창밖으로 노을이 천천히 번졌습니다", "버스가 늦어서 한참을 기다렸어요", "새로 산 책을 하루 만에 다 읽었다", "점심으로 따뜻한 국수를 먹었습니다", "친구와 약속한 시간을 깜빡 잊었어요", "골목 끝 가게에 불이 켜져 있었다"))]
    jsonl("rec/prompts.jsonl", *rows)
    takes = []
    for i, r in enumerate(rows):
        plan = [("read", 1, 0.4, False), ("read", 2, 5, True)] if i == 0 else [("read", 1, 5, True)] + ([("shadow", 1, 5, True)] if i == 1 else [])
        for kind, n, sec, ok in plan:
            f = f"{kind}_{r['prompt_id']}_take{n:02d}.wav"
            wav("rec/" + f, sec, 24000)
            takes.append(rec(r["prompt_id"], f, r["text"], duration_sec=sec, status="accepted" if ok else "rejected", accepted=ok))
    jsonl("rec/recordings.jsonl", *takes)
    both("녹음기가 만든 take 8개 검증", "prepare_prompts.py", "--verify-manifest", "rec/recordings.jsonl", "--prompts", "rec/prompts.jsonl", "--check-files", lines=4)
    both("녹음기가 만든 take 8개 빌드", "build_dataset_manifest.py", "--input", "rec/recordings.jsonl", "--gpt-sovits-list", "r.list", "--val-ratio", "0.2", "--overwrite", "--split-dir", "split", lines=2)
