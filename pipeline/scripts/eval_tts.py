#!/usr/bin/env python3
"""여러 TTS 를 같은 문장으로 합성해 받아쓰기 오류율(CER)로 비교한다.

합성과 전사는 느리고 계산은 빠르므로 세 단계로 나누고 중간 결과를 파일로 남긴다.

  1. synth       켜 둔 GPT-SoVITS API(api_v2.py)에 평가 문장을 보내 <문장 번호>.wav 로 저장
  2. transcribe  폴더의 WAV 를 faster-whisper 로 받아 적어 asr.jsonl 로 저장
  3. report      대본과 받아 적은 글을 비교해 범주별 CER 표와 시스템 사이의 차이를 출력

사용 예 (data/eval/me 에는 같은 문장을 내가 직접 읽은 녹음을 둔다):
  python3 eval_tts.py synth --ref-audio ref.wav --ref-text "참조 음성에서 말한 문장" --out-dir data/eval/base
  python3 eval_tts.py transcribe --wav-dir data/eval/base
  python3 eval_tts.py report --system me=data/eval/me --system base=data/eval/base

- 평가 문장은 기본으로 옆의 eval_sentences_ko.tsv 를 쓴다. prompts.tsv 를 --sentences 로 주면
  학습용 녹음을 대본대로 읽었는지도 같은 방법으로 볼 수 있다.
- WAV 파일 이름에 문장 번호가 들어 있으면 된다(s01.wav, read_s01_take02.wav). 한 문장에 여러 개면
  이름순으로 마지막 것만 받아 적고 나머지 파일 이름을 끝에 알려 준다.
- transcribe 만 faster-whisper 가 필요하고 나머지는 표준 라이브러리로 동작한다.

종료 코드: 0 정상, 1 합성 서버가 거절했거나 꺼져 있음, 2 입력 문제
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from prepare_prompts import ensure_utf8_stdio, wav_info

sys.path.append(str(Path(__file__).resolve().parents[2]))
from engines.korean_reading import to_spoken  # noqa: E402

DEFAULT_SENTENCES = Path(__file__).resolve().with_name("eval_sentences_ko.tsv")
ASR_FILE = "asr.jsonl"

# 내 목소리가 담긴 요청이 시스템 프록시로 나가지 않게 한다.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class InputError(Exception):
    """사용자가 고칠 수 있는 입력 문제(종료 코드 2)."""


class AsrUnavailable(InputError):
    """받아쓰기 모델을 준비하지 못했다. 처음 쓸 때 인터넷에서 내려받으므로 연결 문제인 때가 많다."""


class ServerError(Exception):
    """합성 서버 문제(종료 코드 1)."""


def load_sentences(path: Path) -> dict[str, dict]:
    if not path.is_file():
        raise InputError(f"문장 파일이 없다: {path}")
    header, *lines = path.read_text(encoding="utf-8-sig").splitlines() or [""]
    columns = header.split("\t")
    if not {"prompt_id", "text"} <= set(columns):
        raise InputError(f"문장 파일에 prompt_id 와 text 열이 필요하다: {path}")
    rows = (dict(zip(columns, line.split("\t"))) for line in lines if line.strip())
    return {row["prompt_id"]: row for row in rows}


# --- synth ---------------------------------------------------------------------------------


def call_api(url: str, payload: dict | None = None) -> bytes:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with _OPENER.open(request, timeout=600) as res:
            return res.read()
    except urllib.error.HTTPError as exc:
        raise ServerError(f"서버가 거절했다({exc.code}): {exc.read().decode('utf-8', 'replace')}") from exc
    except urllib.error.URLError as exc:
        raise ServerError(f"서버에 연결할 수 없다. api_v2.py 를 먼저 켠다: {url} ({exc.reason})") from exc


def cmd_synth(args: argparse.Namespace) -> None:
    sentences = load_sentences(args.sentences)
    info = wav_info(args.ref_audio)
    if info is None or not 3 <= info[0] <= 10:
        length = "읽을 수 없다" if info is None else f"{info[0]:.1f}초다"
        raise InputError(f"참조 음성은 3–10초 PCM WAV 여야 하는데 {length}: {args.ref_audio}")
    if not args.overwrite and any(args.out_dir.glob("*.wav")):
        raise InputError(f"이미 만든 음성이 있다(다시 만들려면 --overwrite): {args.out_dir}")

    if args.sovits_weights:
        call_api(f"{args.api}/set_sovits_weights?" + urllib.parse.urlencode({"weights_path": args.sovits_weights}))
    if args.gpt_weights:
        call_api(f"{args.api}/set_gpt_weights?" + urllib.parse.urlencode({"weights_path": args.gpt_weights}))

    args.out_dir.mkdir(parents=True, exist_ok=True)
    # 남겨 두면 report 가 이전 음성의 점수를 새 음성의 점수로 보여 준다.
    (args.out_dir / ASR_FILE).unlink(missing_ok=True)
    # reading 열은 정답이므로 보내지 않는다. 보내면 변환기가 틀려도 평가가 알아채지 못한다.
    spoken = {pid: to_spoken(sentence["text"]) for pid, sentence in sentences.items()}
    # 무엇으로 만든 음성인지 나중에 알 수 있도록 설정을 함께 남긴다.
    run = {
        "sovits_weights": args.sovits_weights or "서버 기본값",
        "gpt_weights": args.gpt_weights or "서버 기본값",
        "ref_audio": str(args.ref_audio),
        "ref_text": args.ref_text,
        "seed": args.seed,
        "sentences": str(args.sentences),
        "read_as": {pid: said for pid, said in spoken.items() if said != sentences[pid]["text"]},
    }
    (args.out_dir / "run.json").write_text(json.dumps(run, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    for i, (pid, said) in enumerate(spoken.items(), 1):
        audio = call_api(
            f"{args.api}/tts",
            {
                "text": said,
                "text_lang": "ko",
                "ref_audio_path": args.ref_audio.resolve().as_posix(),
                "prompt_text": args.ref_text,
                "prompt_lang": "ko",
                "seed": args.seed,
                "media_type": "wav",
                "streaming_mode": False,
            },
        )
        (args.out_dir / f"{pid}.wav").write_bytes(audio)
        print(f"[{i}/{len(sentences)}] {pid}", flush=True)


# --- transcribe ----------------------------------------------------------------------------


def match_wavs(folder: Path, ids: list[str]) -> dict[str, list[Path]]:
    """문장 번호가 파일 이름에 '_' 로 구분된 토막으로 들어 있는 WAV 를 문장별로 이름순으로 모은다."""
    found: dict[str, list[Path]] = {}
    for wav in sorted(folder.glob("*.wav")):
        hits = [pid for pid in ids if f"_{pid}_" in f"_{wav.stem}_"]
        if hits:
            # q01 과 q01_2 가 함께 있으면 q01_2.wav 는 둘 다에 걸린다. 긴 번호가 맞다.
            found.setdefault(max(hits, key=len), []).append(wav)
    return found


def load_asr(name: str, device: str):
    """받아쓰기 모델. 여러 폴더를 받아 적을 때는 한 번만 올려 함께 쓴다."""
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise InputError("faster-whisper 가 필요하다: pip install faster-whisper") from exc
    try:
        return WhisperModel(name, device=device, compute_type="int8")
    except Exception as exc:  # 내려받기, 깨진 파일, 메모리 부족이 저마다 다른 예외로 온다
        reason = (str(exc).strip().splitlines() or [""])[0][:200]
        raise AsrUnavailable(f"받아쓰기 모델({name})을 준비하지 못했다: {type(exc).__name__}: {reason}") from exc


def cmd_transcribe(args: argparse.Namespace, model=None, progress=lambda done, total: None) -> None:
    takes = match_wavs(args.wav_dir, list(load_sentences(args.sentences)))
    if not takes:
        raise InputError(f"파일 이름에 문장 번호가 든 WAV 가 없다: {args.wav_dir}")
    model = model or load_asr(args.model, args.device)
    with (args.wav_dir / ASR_FILE).open("w", encoding="utf-8", newline="\n") as out:
        for i, (pid, wavs) in enumerate(takes.items(), 1):
            wav = wavs[-1]
            # beam_size=1 은 멀쩡한 사람 음성도 빈칸으로 돌려주는 일이 있었다.
            segments, _info = model.transcribe(str(wav), language="ko", beam_size=5, condition_on_previous_text=False)
            heard = "".join(segment.text for segment in segments).strip()
            out.write(json.dumps({"prompt_id": pid, "asr_text": heard}, ensure_ascii=False) + "\n")
            print(f"[{i}/{len(takes)}] {wav.name}: {heard}", flush=True)
            progress(i, len(takes))
    unused = [wav.name for wavs in takes.values() for wav in wavs[:-1]]
    if unused:
        print(f"주의: 같은 문장의 녹음이 여럿이라 받아 적지 않은 파일 {len(unused)}개: {', '.join(unused)}", file=sys.stderr)


# --- report --------------------------------------------------------------------------------


def letters(text: str) -> str:
    """띄어쓰기와 문장부호는 소리가 아니므로 글자와 숫자만 남긴다."""
    return re.sub(r"[^0-9a-z가-힣]", "", unicodedata.normalize("NFC", text).lower())


def edit_distance(a: str, b: str) -> int:
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        previous, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            previous, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, previous + (x != y))
    return row[-1]


def score(sentence: dict, heard: str) -> tuple[int, int]:
    """(틀린 글자 수, 대본 글자 수). '3시'와 '세 시'처럼 표기가 둘이면 더 잘 맞는 쪽을 쓴다."""
    scripts = [letters(t) for t in (sentence["text"], sentence.get("reading")) if t]
    return min(((edit_distance(s, letters(heard)), len(s)) for s in scripts), key=lambda e: e[0] / e[1])


def cer(errors: list[tuple[int, int]]) -> float:
    return 100 * sum(e for e, _ in errors) / sum(n for _, n in errors)


def difference(a: list[tuple[int, int]], b: list[tuple[int, int]], draws: int = 2000) -> tuple[float, float, float]:
    """b - a 와 95% 구간. 같은 문장끼리 묶어 다시 뽑는 부트스트랩을 쓴다."""
    rng = random.Random(0)
    samples = []
    for _ in range(draws):
        picked = [rng.randrange(len(a)) for _ in a]
        samples.append(cer([b[i] for i in picked]) - cer([a[i] for i in picked]))
    samples.sort()
    return cer(b) - cer(a), samples[int(draws * 0.025)], samples[int(draws * 0.975) - 1]


def load_heard(folder: Path) -> dict[str, str]:
    path = folder / ASR_FILE
    if not path.is_file():
        raise InputError(f"{path} 가 없다. transcribe 를 먼저 실행한다.")
    if any(wav.stat().st_mtime > path.stat().st_mtime for wav in folder.glob("*.wav")):
        print(f"주의: 받아 적은 뒤에 바뀐 음성이 있다. transcribe 를 다시 실행한다: {folder}", file=sys.stderr)
    rows = map(json.loads, path.read_text(encoding="utf-8").splitlines())
    return {row["prompt_id"]: row["asr_text"] for row in rows}


def cmd_report(args: argparse.Namespace) -> None:
    sentences = load_sentences(args.sentences)
    heard = {}
    for item in args.system:
        name, _, folder = item.partition("=")
        heard[name] = load_heard(Path(folder or name))

    shared = [pid for pid in sentences if all(pid in h for h in heard.values())]
    missing = [pid for pid in sentences if pid not in shared]
    if not shared:
        raise InputError("모든 시스템에 공통으로 있는 문장이 없다")
    if missing:
        print(f"주의: 일부 시스템에 결과가 없어 뺀 문장 {len(missing)}개: {', '.join(missing)}", file=sys.stderr)

    errors = {name: {pid: score(sentences[pid], h[pid]) for pid in shared} for name, h in heard.items()}
    groups: dict[str, list[str]] = {}
    for pid in shared:
        groups.setdefault(sentences[pid].get("category", ""), []).append(pid)
    groups.pop("", None)
    groups["전체"] = shared

    print("| CER | 문장 수 | " + " | ".join(errors) + " |")
    print("| --- | --- |" + " --- |" * len(errors))
    for label, ids in groups.items():
        print(f"| {label} | {len(ids)} | " + " | ".join(f"{cer([e[i] for i in ids]):.1f}%" for e in errors.values()) + " |")

    names = list(errors)
    if len(names) > 1:
        print()
    for before, after in zip(names, names[1:]):
        gap, low, high = difference(list(errors[before].values()), list(errors[after].values()))
        verdict = " -> 이 문장 수로는 구분되지 않는다" if low <= 0 <= high else ""
        print(f"{after} − {before}: {gap:+.1f}%p (95% 구간 {low:+.1f} ~ {high:+.1f}){verdict}")

    for name, h in heard.items():
        print(f"\n{name}")
        digits = [pid for pid in shared if re.search(r"\d", h[pid])]
        if digits:
            print(f"- 숫자로 적혀 읽는 법을 알 수 없으니 직접 들을 문장: {', '.join(digits)}")
        worst = sorted((pid for pid in shared if errors[name][pid][0]), key=lambda p: -errors[name][p][0] / errors[name][p][1])
        for pid in worst[: args.worst]:
            print(f"- {pid} {cer([errors[name][pid]]):.0f}%  대본: {sentences[pid]['text']}  들은 말: {h[pid] or '(빈칸)'}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)

    synth = commands.add_parser("synth", help="평가 문장을 합성한다")
    synth.add_argument("--ref-audio", type=Path, required=True, help="흉내 낼 목소리(3–10초 PCM WAV). 본인이나 동의한 사람의 것만 쓴다")
    synth.add_argument("--ref-text", required=True, help="참조 음성에서 실제로 말한 문장")
    synth.add_argument("--out-dir", type=Path, required=True)
    synth.add_argument("--api", default="http://127.0.0.1:9880", help="GPT-SoVITS api_v2.py 주소")
    synth.add_argument("--sovits-weights", help="SoVITS 가중치 경로(GPT-SoVITS 폴더 기준). 없으면 서버 기본값")
    synth.add_argument("--gpt-weights", help="GPT 가중치 경로(GPT-SoVITS 폴더 기준). 없으면 서버 기본값")
    synth.add_argument("--seed", type=int, default=42)
    synth.add_argument("--overwrite", action="store_true", help="이미 만든 음성을 다시 만든다")
    synth.set_defaults(run=cmd_synth)

    transcribe = commands.add_parser("transcribe", help="WAV 를 받아 적는다")
    transcribe.add_argument("--wav-dir", type=Path, required=True)
    transcribe.add_argument("--model", default="large-v3-turbo", help="faster-whisper 모델")
    transcribe.add_argument("--device", default="cpu", help="cpu 는 느리지만 합성 서버와 VRAM 을 다투지 않는다")
    transcribe.set_defaults(run=cmd_transcribe)

    report = commands.add_parser("report", help="범주별 CER 표를 출력한다")
    report.add_argument("--system", action="append", required=True, metavar="이름=폴더", help="비교할 순서대로 여러 번 쓴다")
    report.add_argument("--worst", type=int, default=5, help="직접 들어 볼 문장 수(기본 5)")
    report.set_defaults(run=cmd_report)

    for command in (synth, transcribe, report):
        command.add_argument("--sentences", type=Path, default=DEFAULT_SENTENCES, help="문장 TSV")
    return parser


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    args = build_parser().parse_args(argv)
    try:
        args.run(args)
    except InputError as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 2
    except ServerError as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
