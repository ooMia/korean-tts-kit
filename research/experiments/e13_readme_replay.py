"""pipeline/README.md 6절의 명령을 문서에서 뽑아 적힌 순서대로 실행한다. 합성 서버와 받아쓰기 모델은 가짜다.

사용법: python e13_readme_replay.py [bash|pwsh]
"""
import json, os, re, shutil, subprocess, sys, tempfile, threading, wave
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline/scripts"))
sys.dont_write_bytecode = True
from test_eval_tts import FakeGptSovits

shell = {"bash": ["bash", "-c"], "pwsh": [os.environ.get("PWSH", "pwsh"), "-NoProfile", "-Command"]}[(sys.argv[1:] or ["bash"])[0]]


def wav(path, sec):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000); w.writeframes(b"\0\0" * int(24000 * sec))


server = ThreadingHTTPServer(("127.0.0.1", 9880), FakeGptSovits)
threading.Thread(target=server.serve_forever, daemon=True).start()
with tempfile.TemporaryDirectory() as d:
    W = Path(d) / "kit"
    for part in ("pipeline", ".gitignore"):
        (shutil.copytree if (ROOT / part).is_dir() else shutil.copy)(ROOT / part, W / part) if W.mkdir(exist_ok=True) is None else None
    shutil.copytree(ROOT / "research/data/test_data_01", W / "data/zeroth/train_data_01")
    stub = Path(d) / "stub"
    stub.mkdir()
    (stub / "faster_whisper.py").write_text('import types\nclass WhisperModel:\n    def __init__(self, *a, **k): pass\n    def transcribe(self, path, **k): return [types.SimpleNamespace(text="오늘은 비가 와서 우산을 챙겨 나왔어요")], None\n', encoding="utf-8")
    if os.name != "nt":
        (stub / "python").symlink_to(sys.executable)
    env = dict(os.environ, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(stub), PATH=str(stub) + os.pathsep + os.environ["PATH"], NO_COLOR="1", POWERSHELL_TELEMETRY_OPTOUT="1", DOTNET_SYSTEM_GLOBALIZATION_INVARIANT="1")
    wav(W / "data/eval/ref.wav", 5)
    for line in (W / "pipeline/scripts/eval_sentences_ko.tsv").read_text(encoding="utf-8").splitlines()[1:]:
        wav(W / f"data/eval/me/read_{line.split(chr(9))[0]}_take01.wav", 3)
    md = (W / "pipeline/README.md").read_text(encoding="utf-8").split("## 6. 빠른 시작")[1]
    cmds = [x.strip() for b in re.findall(r"```powershell\n(.*?)```", md, re.S) for x in b.splitlines() if x.strip().startswith("python ") and "--version" not in x]
    bad = 0
    for c in cmds:
        if "--verify-manifest" in c:  # 사람이 하는 녹음을 대신한다
            rows = [json.loads(x) for x in (W / "data/prompts/prompts.jsonl").read_text(encoding="utf-8").splitlines()]
            for r in rows:
                wav(W / f"data/recordings/read_{r['prompt_id']}_take01.wav", 5)
            (W / "data/recordings/recordings.jsonl").write_text("".join(json.dumps(dict(prompt_id=r["prompt_id"], audio=f"read_{r['prompt_id']}_take01.wav", speaker="me", text=r["text"], license=r["license"]), ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        p = subprocess.run([*shell, c], cwd=W, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
        out = (p.stdout + p.stderr).strip().splitlines()
        bad += p.returncode != 0
        print(f"exit {p.returncode} | {c[7:70]:63} | {re.sub(chr(27) + r'.*?m', '', out[-1])[:75] if out else ''}")
    print(f"명령 {len(cmds)}개, 실패 {bad}개")
    git = lambda *a: subprocess.run(["git", "-C", str(W), *a], check=True, capture_output=True, text=True).stdout
    git("init", "-q"); git("add", "-A")
    print("git 에 잡히는 음성·data 파일:", sum(f.endswith(".wav") or f.startswith("data/") for f in git("diff", "--cached", "--name-only").splitlines()))
server.shutdown()
sys.exit(bool(bad))
