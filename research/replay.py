#!/usr/bin/env python3
"""연구 실험을 다시 실행하고, 기록해 둔 핵심 값이 그대로 나오는지 확인한다.

사용법 (리포 루트에서):
  python research/replay.py --list            실험 목록
  python research/replay.py                   인터넷 없이 되는 실험만(약 30초)
  python research/replay.py online            자료를 받아야 하는 실험까지(처음에는 약 2분 30초)
  python research/replay.py all               받아쓰기 모델을 돌리는 느린 실험까지(4코어 CPU 에서 약 8분)
  python research/replay.py E01 E07           골라서 실행
  --save                                      통과한 출력을 research/results/ 에 기록

필요한 패키지는 실험별 가상환경(.venvs/)에, 외부 자료는 research/cache/ 에 자동으로 준비한다. 둘 다 git 에 넣지 않는다.
출력은 research/out/<ID>.log 에 남는다. 종료 코드: 0 모두 통과, 1 실패 있음, 2 사용법 오류
"""
import os, re, shutil, subprocess, sys, tempfile, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
X, C = HERE / "experiments", HERE / "cache"
SENTENCES = ROOT / "pipeline/scripts/eval_sentences_ko.tsv"

# (ID, 단계, 제목, 가상환경, 받을 자료, 명령, 출력에 꼭 있어야 하는 값)
PY = "python"
EXPERIMENTS = [
    ("E01", "offline", "원본 PR 77 과 현재 스크립트의 입력 처리 비교", None, [], [PY, X / "e01_original_defects.py"],
     ["원본 exit=2 .*unrecognized arguments", "원본 exit=2 .*입력 파일이 없다", "원본 대본=common_voice_ko_1.mp3 source=zeroth-korean", "원본 exit=0 .*VERIFY: PASS prompts=3", "현재 exit=1 .*VERIFY: FAIL prompts=3", "현재 exit=0 .*samples=7 .*skipped_takes=1", "원본 Ran 21 tests in .* OK", "빌드\n원본 exit=2 .*text 필드 누락", "경로: 원본 상대 경로", "경로: 현재 절대 경로"]),
    ("E02", "offline", "녹음 파일이 git 에 잡히는지", None, [], [PY, X / "e02_voice_leak.py"], [r"원본: .*'data/recordings/read_p1_take01\.wav'", r"현재: .* -> \[\]"]),
    ("E03", "offline", "읽는 속도와 10초 초과 비율(저장된 값)", None, [], [PY, X / "e03_zeroth_speed.py"], ["녹음 1000 화자 12", "중앙값=5.03", "12-60자 n=870 10초 초과 16.1%", "12-45자 n=652 10초 초과 2.9%"]),
    ("E04", "offline", "길이 상한 60자와 45자의 차이", None, [], [PY, X / "e04_max_chars.py"], ["--max-chars 60: 50문장 중 10초 초과 7개", "--max-chars 45: 50문장 중 10초 초과 0개"]),
    ("E05", "offline", "Zeroth 문장에 없는 것", None, [], [PY, X / "e05_zeroth_text.py"], ["서로 다른 문장 3003", "문장부호가 있는 문장 0", r"\(87%\), '까'로 끝남 50", "selected=50 candidates=3003 filtered=1878 duplicates=0", "'다'로 끝남 39, 글자 1492, .*4[.]9분", "평가 문장 30개, 읽는 글자 667, 2[.]2분"]),
    ("E06", "offline", "사람 녹음의 받아쓰기 오류율(저장된 전사)", None, [], [PY, X / "e06_asr.py"], ["small beam 1: 녹음 90 빈 결과 0 숫자로 적은 것 35", r"그대로: CER 11\.0% \(95% 구간 8\.4~14\.[78]%\)", r"한글로 풀면: CER 8\.4%", "turbo beam 1: 녹음 45 빈 결과 2", r"전체 \| 45 \| 6\.9%", "빈 결과 0 숫자로 적은 것 10"]),
    ("E13", "offline", "README 명령을 bash 에서 순서대로 실행", None, [], [PY, X / "e13_readme_replay.py", "bash"], ["selected=50 candidates=347 filtered=220 duplicates=22", "명령 14개, 실패 0개", "data 파일: 0"]),
    ("E13P", "offline", "README 명령을 PowerShell 에서 순서대로 실행", None, [], [PY, X / "e13_readme_replay.py", "pwsh"], ["명령 14개, 실패 0개", "data 파일: 0"]),
    ("E16", "offline", "원본 README 첫 명령을 PowerShell 에서 실행", None, [], [PY, X / "e16_original_first_command.py", "pwsh"], ["PowerShell exit 1", "Missing expression after unary operator '--'"]),
    ("E14", "offline", "녹음기가 평가 문장을 읽는지", None, [], ["node", X / "e14_recorder_reads_eval.js"], [r"문장 30 오류 0 read_s01_take01\.wav"]),
    ("E17", "offline", "녹음기의 take 를 학습 목록까지 넘기기", None, [], [PY, X / "e17_recorder_to_list.py", "node"], ["take 13개, 녹음기가 불합격 1개, 사람이 뺀 것 1개, 섀도잉 1개", "VERIFY: PASS prompts=10 mapped=10 issues=0", "BUILD: OK samples=11 .*skipped_takes=2", "경로 11개, 다른 폴더에서도 열리는 것 11개"]),
    ("E03N", "online", "읽는 속도를 처음부터 다시 측정", None, [], [PY, X / "e03_zeroth_speed.py", "collect", HERE / "out/zeroth_clip_seconds.json"], ["길이가 같은 녹음 1000 / 1000", "중앙값=5.03"]),
    ("E05N", "online", "화자 수와 문장당 낭독자 수", "duck", [], [PY, X / "e05_zeroth_text.py", "readers"], [r"\(22263, 105, 3003\)", r"\(1, 7\.0, 7\.41, 19\)"]),
    ("E07", "online", "GPT-SoVITS 가 숫자·영어를 바꾸는 방식", "reading", ["gsv-space"], [PY, X / "e07_gsv_reading.py", C / "gsv-space", SENTENCES], ["이리만 팔천", "사[.]오도", "피와이티에이치오에느로", r"'숫자': \[5, 2, 2, 0\]", r"'평서': \[5, 0, 0, 0\]"]),
    ("E08", "online", "CosyVoice 가 숫자를 바꾸는 방식", "cosy", ["cosyvoice-space", "wetext-en"], [PY, X / "e08_cosy_reading.py", C / "cosyvoice-space/cosyvoice/utils/frontend_utils.py", SENTENCES, C / "wetext-en"], ["three시 fifteen분", "twelve만 eight천", "two thousand and twenty-six년", "five개와 달걀 ten개", r"four\.five도"]),
    ("E09", "online", "Colab 셀 문법", "nb", [], [PY, X / "e09_colab_cells.py"], ["원본: 셀 10개, 문법 오류 .*셀 6 .*셀 9 ", "현재: 셀 10개, 문법 오류 없음"]),
    ("E10", "online", "DataLoader 의 num_workers 와 prefetch", "torch", [], [PY, X / "e10_dataloader.py"], ["num_workers=0 prefetch=10: ValueError", "num_workers=1 prefetch=10: 정상"]),
    ("E11", "online", "Colab 셀 6·7·9·10 을 가짜 모델로 실행", None, ["cosyvoice-space"], [PY, X / "e11_colab_stub_run.py", C / "cosyvoice-space"], ["셀 7: 30 파일", "셀 6 exit 0", r"가중치 파일이 없을 때: exit 1 \| 학습을 불렀는가 False", r"있을 때: exit 0 \| 학습 호출 2 회", "뺀 인자 None -> 거부", "뺀 인자 --onnx_path -> 받아들임", "셀 10 원본: 복사 exit 1, 옮겨진 체크포인트 0개", "셀 10 현재: 복사 exit 0, 옮겨진 체크포인트 1개"]),
    ("E12", "online", "문서가 근거로 삼은 외부 코드 줄", None, ["gsv-space", "gptsovits-mirror", "cosyvoice-space", "cosyvoice-mirror"], [PY, X / "e12_source_facts.py", C], [r"(확인 \|[^\n]*\n){19}", r"읽는 곳: \[\]", "apache-2.0 .*hift.pt=있음 hifigan.pt=없음"]),
    ("E15", "online", "Zeroth 공식 압축 파일의 폴더 구조", None, ["zeroth-part"], [PY, X / "e15_zeroth_archive.py", C / "zeroth-part/part.tgz"], ["[.]flac 파일 [0-9]+개, 폴더 깊이 3", "전사문 7 개", "찾을 수 있는 전사문: 0"]),
    ("E18", "online", "모델 카드에 적힌 가중치 라이선스", None, ["licenses"], [PY, X / "e18_weight_licenses.py", C / "licenses"], [r"GPT-SoVITS \| mit", r"Qwen3-TTS-0\.6B-Base \| apache-2\.0", r"Fun-CosyVoice3-0\.5B \| apache-2\.0 \| 235번째 줄에 academic purposes only", r"F5-TTS \| cc-by-nc-4\.0", r"fish-speech-1\.5 \| cc-by-nc-sa-4\.0"]),
    ("E06R", "slow", "사람 녹음 45개를 처음부터 다시 받아쓰기", "asr", ["zeroth-part"], [PY, X / "e06_asr.py", "run", C], [r"전체 \| 45 \| [67]\.\d%", "녹음 45 빈 결과 0"]),
    ("E06P", "slow", "beam_size 와 빈 결과", "asr", ["zeroth-part"], [PY, X / "e06_asr.py", "params", C], ["118_003_0066 beam 1: ''", "118_003_0066 beam 5: '검찰은"]),
]


class NoTool(Exception):
    """이 PC 에 없는 프로그램이 필요한 실험은 실패가 아니라 건너뜀으로 센다."""


def find_python(version: str) -> str:
    if sys.version_info[:2] == tuple(map(int, version.split("."))):
        return sys.executable
    for cmd in ([f"python{version}"], ["py", f"-{version}"]):
        if shutil.which(cmd[0]):
            p = subprocess.run([*cmd, "-c", "import ensurepip, sys; print(sys.executable)"], capture_output=True, text=True)
            if p.returncode == 0:
                return p.stdout.strip()
    raise NoTool(f"Python {version}")


def venv_python(name: str | None) -> str:
    """실험용 가상환경의 python. 목록 첫 줄 '# python 3.11' 이 필요한 버전이다."""
    if name is None:
        return sys.executable
    req = HERE / f"requirements/{name}.txt"
    text = req.read_text(encoding="utf-8")
    home = ROOT / ".venvs" / name
    exe = home / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    stamp = home / "installed.txt"
    if not stamp.is_file() or stamp.read_text(encoding="utf-8") != text:
        python = find_python(text.split("\n", 1)[0].removeprefix("# python ").strip())
        subprocess.run([python, "-m", "venv", "--clear", str(home)], check=True)
        subprocess.run([str(exe), "-m", "pip", "install", "-q", "--disable-pip-version-check", "-r", str(req)], check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        stamp.write_text(text, encoding="utf-8")
    return str(exe)


def need_tool(cmd: list) -> None:
    tool = "node" if cmd[0] == "node" else {"bash": "bash", "node": "node", "pwsh": os.environ.get("PWSH", "pwsh")}.get(str(cmd[-1]))
    if tool and not shutil.which(tool):
        raise NoTool(tool)


def run(e: tuple, save: bool) -> tuple[str, str]:
    eid, _, title, env, groups, cmd, expect = e
    t0 = time.time()
    try:
        need_tool(cmd)
        exe = venv_python(env)
        if groups:
            subprocess.run([sys.executable, "-X", "utf8", str(HERE / "fetch.py"), *groups], check=True, capture_output=True, text=True, encoding="utf-8")
        p = subprocess.run([exe if cmd[0] == PY else cmd[0], *map(str, cmd[1:])], cwd=ROOT, env=dict(os.environ, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1"), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        out, code = p.stdout, p.returncode
    except NoTool as tool:
        return "SKIP", f"SKIP {eid} {title} — 이 PC 에 {tool} 이 없다"
    except subprocess.CalledProcessError as err:
        out, code = f"준비 실패: {err}\n{err.stdout or ''}{err.stderr or ''}", 1
    out = out.replace(str(ROOT), "<리포>").replace(ROOT.as_posix(), "<리포>")
    out = re.sub(re.escape(tempfile.gettempdir()) + r"[/\\]tmp\w+", "<임시>", out)
    (HERE / f"out/{eid}.log").write_text(out, encoding="utf-8")
    lost = [x for x in expect if not re.search(x, out)]
    ok = code == 0 and not lost
    if ok and save:
        (HERE / f"results/{eid}.log").write_text(out, encoding="utf-8")
    why = "" if ok else f" — exit {code}" + "".join(f"\n     없는 값: {x}" for x in lost) + f"\n     기록: research/out/{eid}.log"
    return "PASS" if ok else "FAIL", f"{'PASS' if ok else 'FAIL'} {eid} {title} ({time.time() - t0:.0f}초){why}"


def main(argv: list[str]) -> int:
    save, words = "--save" in argv, [a for a in argv if a != "--save"]
    if words == ["--list"]:
        for e in EXPERIMENTS:
            print(f"{e[0]:5} {e[1]:8} {e[2]}")
        return 0
    stages = {"offline": ["offline"], "online": ["offline", "online"], "all": ["offline", "online", "slow"]}
    if not words or words[0] in stages:
        chosen = [e for e in EXPERIMENTS if e[1] in stages[words[0] if words else "offline"]]
    else:
        chosen = [e for e in EXPERIMENTS if e[0] in words]
        if len(chosen) != len(set(words)):
            print(__doc__, file=sys.stderr)
            return 2
    # 새로 복제한 리포에는 두 폴더가 없다
    for folder in ("out", "results"):
        (HERE / folder).mkdir(exist_ok=True)
    # E13 두 개는 같은 포트를 쓰고 slow 는 CPU 를 모두 쓰므로 차례로 돌린다. 나머지는 함께 돌린다.
    alone = [e for e in chosen if e[0].startswith("E13") or e[1] == "slow"]
    # 같은 자료를 두 실험이 동시에 받지 않도록 먼저 한 번 받는다
    if groups := sorted({g for e in chosen for g in e[4]}):
        subprocess.run([sys.executable, "-X", "utf8", str(HERE / "fetch.py"), *groups])
    count = {"PASS": 0, "FAIL": 0, "SKIP": 0}
    with ThreadPoolExecutor(4) as ex:
        for status, line in ex.map(lambda e: run(e, save), [e for e in chosen if e not in alone]):
            count[status] += 1
            print(line, flush=True)
    for e in alone:
        status, line = run(e, save)
        count[status] += 1
        print(line, flush=True)
    print("REPLAY:", " ".join(f"{k}={v}" for k, v in count.items()))
    return 1 if count["FAIL"] else 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main(sys.argv[1:]))
