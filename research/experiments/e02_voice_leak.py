"""문서대로 녹음을 저장했을 때 git add 가 음성 파일을 잡는지 본다."""
import shutil, subprocess, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FILES = ["data/recordings/read_p1_take01.wav", "data/recordings/recordings.jsonl", "raw/voice.wav", "dataset/train/speaker_01_0001.wav", "dataset/metadata.csv"]


def staged(ignores: dict[str, Path]) -> list[str]:
    with tempfile.TemporaryDirectory() as d:
        git = lambda *a: subprocess.run(["git", "-C", d, *a], check=True, capture_output=True, text=True).stdout
        git("init", "-q")
        for to, src in ignores.items():
            (Path(d) / to).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(src, Path(d) / to)
        for f in FILES:
            (Path(d) / f).parent.mkdir(parents=True, exist_ok=True)
            (Path(d) / f).write_bytes(b"RIFF")
        git("add", "-A")
        return [f for f in git("diff", "--cached", "--name-only").splitlines() if f in FILES]


old = ROOT / "research/baseline/til-pr77-00fc20a/.gitignore"
print("원본: .gitignore 가 플레이북 폴더에만 있음 ->", staged({"ai/playbooks/tts-vc-pipeline/.gitignore": old, "ai/playbooks/tts-vc-recorder/.gitignore": ROOT / "recorder/.gitignore"}))
print("현재: 리포 루트 .gitignore ->", staged({".gitignore": ROOT / ".gitignore"}))
