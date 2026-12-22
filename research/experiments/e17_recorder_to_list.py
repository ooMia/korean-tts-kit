"""녹음기의 실제 함수로 만든 take 를 대본 고르기부터 학습 목록까지 고르지 않고 넘겨 본다.

소리는 합성 신호다. 첫 take 는 일부러 클리핑을 만들어 녹음기가 불합격으로 적게 하고, 한 take 는
사람이 잘못 읽었다고 보고 accepted 를 false 로 바꾼 상황을 흉내 낸다.
사용법: python e17_recorder_to_list.py node
"""
import subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
P = ROOT / "pipeline/scripts"
JS = r"""
const fs = require('fs'), path = require('path');
const [html, prompts, out] = process.argv.slice(1);
const src = fs.readFileSync(html, 'utf8');
const core = src.slice(src.indexOf('/* CORE_START */'), src.indexOf('/* CORE_END */'));
const f = new Function(core + '\n;return {parsePromptsText, buildStandardFilename, buildManifestRow, encodeMono16Wav, analyzePcmSamples};')();
const list = f.parsePromptsText(fs.readFileSync(prompts, 'utf8'), path.basename(prompts)).prompts;
const sr = 48000, rows = [];
const voice = (amp) => Float32Array.from({ length: sr * 5 }, (_, i) => i < sr * 0.3 || i > sr * 4.7 ? 0 : amp * Math.sin(i / 20));
function take(p, purpose, n, amp) {
  const samples = voice(amp), rep = f.analyzePcmSamples(samples, sr, {});
  const filename = f.buildStandardFilename(purpose, p.prompt_id, n);
  fs.writeFileSync(path.join(out, filename), Buffer.from(f.encodeMono16Wav(samples, sr)));
  rows.push(f.buildManifestRow({ createdAt: '2026-12-22T00:00:00.000Z', promptId: p.prompt_id, purpose, take: n, filename, text: p.text, speaker: 'me', language: 'ko', license: p.license, durationSec: 5, sampleRate: sr, channels: 1, accepted: rep.status !== 'fail', qualityGate: rep }));
  return rows[rows.length - 1];
}
take(list[0], 'read', 1, 1.0);
take(list[0], 'read', 2, 0.3);
take(list[0], 'shadow', 1, 0.3);
const misread = take(list[1], 'read', 1, 0.3);
take(list[1], 'read', 2, 0.3);
list.slice(2).forEach((p) => take(p, 'read', 1, 0.3));
const byRecorder = rows.filter((r) => r.status === 'rejected').length;
misread.accepted = false;
fs.writeFileSync(path.join(out, 'recordings.jsonl'), rows.map((r) => JSON.stringify(r)).join('\n') + '\n');
console.log(`take ${rows.length}개, 녹음기가 불합격 ${byRecorder}개, 사람이 뺀 것 1개, 섀도잉 ${rows.filter((r) => r.purpose === 'shadow').length}개`);
"""


def show(cmd: list) -> None:
    p = subprocess.run([str(c) for c in cmd], cwd=work, capture_output=True, text=True, encoding="utf-8")
    out = (p.stdout + p.stderr).strip().splitlines()
    print(f"exit {p.returncode} | {out[-1] if out else ''}")
    if p.returncode:
        print("\n".join(out))
        sys.exit(1)


with tempfile.TemporaryDirectory() as d:
    work = Path(d)
    rec = work / "data/recordings"
    rec.mkdir(parents=True)
    show([sys.executable, P / "prepare_prompts.py", "--input", ROOT / "research/data/test_data_01", "--out-dir", "data/prompts", "--target-count", 10, "--seed", 42])
    show(["node", "-e", JS, ROOT / "recorder/recorder/index.html", "data/prompts/prompts.jsonl", "data/recordings"])
    show([sys.executable, P / "prepare_prompts.py", "--verify-manifest", rec / "recordings.jsonl", "--prompts", "data/prompts/prompts.jsonl", "--check-files"])
    show([sys.executable, P / "build_dataset_manifest.py", "--input", rec / "recordings.jsonl", "--gpt-sovits-list", "out.list", "--cosyvoice-jsonl", "out.jsonl", "--split-dir", "splits", "--val-ratio", 0.1, "--seed", 42])
    paths = [Path(line.split("|")[0]) for line in (work / "out.list").read_text(encoding="utf-8").splitlines()]
    print(f"학습 목록의 경로 {len(paths)}개, 다른 폴더에서도 열리는 것 {sum(p.is_absolute() and p.is_file() for p in paths)}개")
