"""런북 셀 6·7·9·10 을 가짜 모델·가짜 명령으로 실행한다(음성은 만들지 않는다). 셀이 bash 를 쓰므로 Linux·macOS·WSL2 에서 돌린다.

사용법: python e11_colab_stub_run.py <cosyvoice-space 캐시>
"""
import argparse, os, re, shlex, shutil, subprocess, sys, tempfile, types
from pathlib import Path
playbook = Path(__file__).resolve().parents[2] / "pipeline"; nb = playbook / "notebooks/colab_t4_quickstart.md"
official = Path(sys.argv[1]).resolve() / "cosyvoice/cli/cosyvoice.py"; trainer = Path(sys.argv[1]).resolve() / "cosyvoice/bin/train.py"
tmp = tempfile.TemporaryDirectory(); os.chdir(tmp.name); root = Path("content").resolve()
cells = re.findall(r"```(?:python|bash)\n(.*?)```", nb.read_text(encoding="utf-8"), re.S)
pick = lambda s: next(c for c in cells if s in c).replace("/content", str(root))
(root/"data").mkdir(parents=True); (root/"CosyVoice").mkdir()
(root/"data/eval_sentences_ko.tsv").write_bytes((playbook/"scripts/eval_sentences_ko.tsv").read_bytes())
# 셀 7: 공식 코드의 함수 서명을 그대로 가진 가짜 모델
src = official.read_text(encoding="utf-8"); sig = re.search(r"def inference_zero_shot(\(self,.*?\)):", src).group(1); calls, ns = [], {}
exec(f"def inference_zero_shot{sig}:\n    CALLS.append(dict(text=tts_text, prompt=prompt_text, wav=prompt_wav, front=text_frontend))\n    yield {{'tts_speech': 'A'}}\n    yield {{'tts_speech': 'B'}}\n", {"CALLS": calls}, ns)
Model = type("Model", (), {"sample_rate": 24000, "__init__": lambda self, **k: None, **ns})
mods = {n: types.ModuleType(n) for n in ("torch", "torchaudio", "cosyvoice", "cosyvoice.cli", "cosyvoice.cli.cosyvoice", "cosyvoice.utils", "cosyvoice.utils.common")}
mods["torch"].concat = lambda parts, dim: "".join(parts)
mods["torchaudio"].save = lambda p, s, sr: Path(p).write_text(f"{s}{sr}")
mods["cosyvoice.cli.cosyvoice"].AutoModel = Model; mods["cosyvoice.utils.common"].set_all_random_seed = lambda s: None
sys.modules.update(mods)
code = "\n".join(l for l in pick("[셀 7").splitlines() if not l.startswith("%")); exec(compile(code, "cell7", "exec"), {})
files = sorted(p.name for p in (root/"data/cosy").glob("*.wav"))
print("셀 7:", len(files), "파일", files[:2], "내용", (root/"data/cosy/s01.wav").read_text(), "| 첫 호출", {k: str(v).replace(str(root), "/content") for k, v in calls[0].items()})
# 셀 6·9: 가짜 python·torchrun 으로 인자만 받아 적는다
bin_ = Path("bin").resolve(); bin_.mkdir()
for n in ("python", "torchrun"):
    (bin_/n).write_text(f'#!/bin/bash\necho "{n} $*" >> "$LOG"\n'); (bin_/n).chmod(0o755)
(root/"CosyVoice/examples/libritts/cosyvoice3").mkdir(parents=True); pre = root/"CosyVoice/pretrained_models/Fun-CosyVoice3-0.5B"; pre.mkdir(parents=True)
for x in ("train", "dev"): (root/f"CosyVoice/data/{x}").mkdir(parents=True)
def bash(name, log):
    return subprocess.run(["bash"], input=pick(name).split("\n", 1)[1], text=True, capture_output=True, env=dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}", LOG=str(Path(log).resolve())))
r = bash("[셀 6", "six.log"); print("셀 6 exit", r.returncode, r.stderr.strip()[:200]); print(Path("six.log").read_text().replace(str(root), "/content"))
r = bash("[셀 9", "nine.log"); print("셀 9, 가중치 파일이 없을 때: exit", r.returncode, "| 학습을 불렀는가", Path("nine.log").exists())
for n in ("llm", "flow"): (pre/f"{n}.pt").touch()
r = bash("[셀 9", "nine.log"); print("셀 9, 있을 때: exit", r.returncode, "| 학습 호출", Path("nine.log").read_text().count("\n"), "회")
# 셀 10: Drive 에 받을 폴더가 아직 없을 때 원본과 지금 셀의 복사 명령
drive = root/"drive/MyDrive"; exp = root/"CosyVoice/examples/libritts/cosyvoice3/exp"; exp.mkdir(); (exp/"epoch_1.pt").touch()
old = (Path(__file__).resolve().parents[1]/"baseline/til-pr77-00fc20a/notebooks/colab_t4_quickstart.md").read_text(encoding="utf-8")
for name, text in (("원본", old), ("현재", nb.read_text(encoding="utf-8"))):
    shutil.rmtree(drive, ignore_errors=True); drive.mkdir(parents=True)
    cell = next(c for c in re.findall(r"```(?:python|bash)\n(.*?)```", text, re.S) if "[셀 10" in c).replace("/content", str(root))
    for line in cell.splitlines():
        if line.startswith("!"): r = subprocess.run(["bash", "-c", line[1:]], capture_output=True, text=True)
    print(f"셀 10 {name}: 복사 exit {r.returncode}, 옮겨진 체크포인트 {len(list(drive.rglob('*.pt')))}개")
# 셀 9 의 인자를 공식 train.py 의 인자 정의에 넣어 본다
src = trainer.read_text(encoding="utf-8"); ns = {"argparse": argparse, "deepspeed": types.SimpleNamespace(add_config_arguments=lambda p: p)}
exec(src[src.index("def get_args():"):src.index("@record")], ns)
a = shlex.split(Path("nine.log").read_text().splitlines()[0]); a = a[[i for i, x in enumerate(a) if x.endswith("train.py")][0] + 1:]
sys.stderr = open(os.devnull, "w")
for drop in (None, "--onnx_path"):
    b = list(a)
    if drop: i = b.index(drop); del b[i:i + 2]
    sys.argv = ["train.py"] + b
    try: ns["get_args"](); print("공식 Space 의 train.py, 뺀 인자", drop, "-> 받아들임")
    except SystemExit: print("공식 Space 의 train.py, 뺀 인자", drop, "-> 거부")
