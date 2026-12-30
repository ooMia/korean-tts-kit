#!/usr/bin/env python3
"""켜져 있는 두 워커를 같은 참조 음성, 같은 글 30문장으로 비교한다. 모델과 GPU 는 워커 쪽에만 있다.

  1. synth   워커 하나에 평가 문장을 보내 <문장 번호>.wav 와 run.json(조건, 시간, 실패, GPU 메모리)을 남긴다
  2. report  두 폴더의 조건이 정말 같은지 확인하고 속도와 선명도를 나란히 보여 준다. 다르면 표를 만들지 않는다

사용 예 (GPU 메모리가 8GB 이면 한 번에 한 워커만 켠다):
  python scripts/compare_workers.py synth --out data/eval/a
  python scripts/compare_workers.py synth --out data/eval/b --port 9892 --token-file worker-data/<후보>/ui/standalone/token
  python scripts/compare_workers.py report --system a=data/eval/a --system b=data/eval/b

- 글은 평가 문장의 reading(숫자와 영어를 한글로 적은 읽기)이 있으면 그것을 보낸다. 워커 앞에 읽기 변환기가
  있든 없든 두 엔진이 같은 글을 읽게 하려는 것이다. 원문을 그대로 읽는 힘을 보려면 --text original 을 준다.
- 후보 워커는 참조 음성의 ID 를 알려 주므로 이 PC 의 참조와 같은지 대조한다. 기본 워커는 같은 data/eval 을 쓴다.
- 받아쓰기 오류율(CER)은 이어서 pipeline/scripts/eval_tts.py 로 잰다. 여기 숫자만으로 어느 쪽이 낫다고 정하지 않는다.
- 표준 라이브러리만 쓴다. 이 PC(127.0.0.1) 밖으로는 아무것도 보내지 않는다.

종료 코드: 0 정상, 1 합성 실패가 있거나 워커가 답하지 않음, 2 입력이나 조건 문제
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from statistics import median
from typing import Any

import registry  # noqa: F401 - 다른 폴더의 스크립트를 부를 수 있게 경로를 더한다
import eval_tts
import voice_metrics
from engines.base import EngineInputError
from engines.gpt_sovits.adapter import resolve_reference
from prepare_prompts import ensure_utf8_stdio, wav_info, write_atomic
from registry import ROOT, InputError

RUN_FILE = "run.json"
TOOL = "compare_workers"
WARM_UP = "안녕하세요. 만나서 반갑습니다."
SAME = {
    "reference_sha256": "참조 음성", "reference_text_sha256": "참조 음성의 대본",
    "texts_sha256": "읽은 글", "seed": "시드", "repeat": "반복 횟수",
}

# 목소리와 토큰이 시스템 프록시로 나가지 않게 한다.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class WorkerError(Exception):
    """워커가 거절했거나 답하지 않는다(종료 코드 1). fatal 이면 나머지 문장도 소용없다."""

    def __init__(self, message: str, fatal: bool = False) -> None:
        super().__init__(message)
        self.fatal = fatal


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --- 워커와 이야기하기 -------------------------------------------------------------------------


class Client:
    def __init__(self, port: int, token: str) -> None:
        self.base, self.token = f"http://127.0.0.1:{port}", token

    def call(self, path: str, payload: dict | None = None, timeout: float = 10) -> bytes:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        headers = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
        try:
            with _OPENER.open(urllib.request.Request(self.base + path, data=data, headers=headers), timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            body = exc.read()
            try:
                message = json.loads(body)["error"]["message"]
            except (ValueError, KeyError, TypeError):
                message = f"HTTP {exc.code}"
            if exc.code == 401:
                message = "토큰이 맞지 않는다. --token-file 이 이 워커의 토큰인지 확인한다"
            raise WorkerError(message, fatal=exc.code in (401, 403, 404)) from exc
        except OSError as exc:  # URLError 와 시간 초과를 포함한다
            raise WorkerError(f"워커가 답하지 않는다: {self.base} ({getattr(exc, 'reason', exc)})", fatal=not isinstance(exc, TimeoutError)) from exc

    def json(self, path: str) -> dict:
        try:
            return json.loads(self.call(path))
        except ValueError as exc:
            raise WorkerError(f"JSON 이 아닌 답이 왔다: {path}", fatal=True) from exc


def choose_engine(catalog: dict, wanted: str | None) -> dict:
    """시험음(mock)이 아닌 엔진 하나. 여럿이면 사람이 고른다."""
    engines = {item["engine_id"]: item for item in catalog.get("engines", [])}
    if wanted:
        if wanted not in engines:
            raise InputError(f"없는 엔진이다: {wanted}. 쓸 수 있는 엔진: {', '.join(engines) or '(없음)'}")
        return engines[wanted]
    real = [item for name, item in engines.items() if name != "mock"]
    if len(real) != 1:
        raise InputError(f"비교할 엔진을 --engine 으로 고른다: {', '.join(engines) or '(없음)'}")
    return real[0]


def wait_ready(client: Client, engine_id: str, limit: float) -> None:
    """모델을 올리는 동안 기다린다. 처음에는 몇 분 걸릴 수 있다."""
    deadline, shown = time.monotonic() + limit, None
    while True:
        item = client.json("/api/engines/health").get("engines", {}).get(engine_id, {})
        if item.get("ok"):
            return
        detail = str(item.get("detail") or "이유를 알려 주지 않았다")
        if time.monotonic() >= deadline:
            raise WorkerError(f"워커가 아직 합성할 수 없다: {detail}", fatal=True)
        if detail != shown:
            print(f"기다리는 중: {detail}", flush=True)
            shown = detail
        time.sleep(min(3.0, max(0.05, limit / 20)))


def build_options(engine: dict, reference_sha: str, seed: int) -> tuple[dict[str, Any], str]:
    """스키마가 받는 옵션만 채운다. (옵션, 참조를 어떻게 확인했는지)"""
    properties = engine.get("options_schema", {}).get("properties", {})
    options: dict[str, Any] = {"seed": seed} if "seed" in properties else {}
    if "reference" not in properties:
        return options, "worker-default"  # 기본 워커: 서버가 같은 data/eval 의 지금 참조를 읽는다
    wanted = f"ref-{reference_sha[:12]}"
    if wanted not in properties["reference"].get("enum", []):
        raise InputError("워커가 보는 참조 음성이 이 PC 의 data/eval 과 다르다. 방금 바꿨으면 1분 뒤에 다시 한다.")
    return {**options, "reference": wanted}, "matched-id"


class GpuMemory:
    """합성하는 동안 GPU 전체에서 쓰인 메모리의 최고치(MiB). 다른 프로그램이 쓴 것도 들어간다."""

    COMMAND = ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"]

    def __init__(self, every: float = 1.0) -> None:
        self.peak: int | None = None
        self.every = every
        self.done = threading.Event()
        self.thread = threading.Thread(target=self._watch, daemon=True)

    def _watch(self) -> None:
        while True:
            try:
                output = subprocess.run(self.COMMAND, capture_output=True, text=True, timeout=10).stdout
                self.peak = max(self.peak or 0, *map(int, output.split()))
            except (OSError, ValueError, TypeError, subprocess.SubprocessError):
                return  # nvidia-smi 가 없으면 재지 못한 것으로 남긴다
            if self.done.wait(self.every):
                return

    def __enter__(self) -> "GpuMemory":
        self.thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.done.set()
        self.thread.join(timeout=15)


# --- synth ---------------------------------------------------------------------------------


def prepare_folder(folder: Path, ids: list[str], overwrite: bool) -> None:
    """앞선 결과가 새 결과에 섞이지 않게 한다. 이 도구가 만들지 않은 폴더의 소리는 지우지 않는다."""
    if any(folder.glob("*.wav")):
        if not overwrite:
            raise InputError(f"이미 만든 소리가 있다(다시 만들려면 --overwrite): {folder}")
        if load_run(folder, missing_ok=True) is None:
            raise InputError(f"이 도구가 만든 폴더가 아니라 덮어쓰지 않는다: {folder}")
        for name in ids:
            (folder / f"{name}.wav").unlink(missing_ok=True)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / eval_tts.ASR_FILE).unlink(missing_ok=True)  # 남겨 두면 옛 소리의 점수가 새 점수로 보인다
    (folder / RUN_FILE).unlink(missing_ok=True)


def load_run(folder: Path, missing_ok: bool = False) -> dict | None:
    try:
        run = json.loads((folder / RUN_FILE).read_text(encoding="utf-8"))
        if run["tool"] == TOOL:
            return run
    except (OSError, ValueError, KeyError, TypeError):
        pass
    if missing_ok:
        return None
    raise InputError(f"이 도구의 synth 로 만든 폴더가 아니거나 끝나지 않았다: {folder}")


def percentile(values: list[float], share: float) -> float | None:
    ordered = sorted(values)
    return round(ordered[math.ceil(share * len(ordered)) - 1], 3) if ordered else None


def read_token(args: argparse.Namespace) -> str:
    if args.token_file is None and os.environ.get("TTS_GATEWAY_TOKEN"):
        return os.environ["TTS_GATEWAY_TOKEN"]
    path = args.token_file or args.data_dir / "gateway" / "token"
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise InputError(f"토큰 파일을 읽을 수 없다: {path}. 워커를 한 번 켜면 생긴다") from exc


def cmd_synth(args: argparse.Namespace) -> int:
    sentences = eval_tts.load_sentences(args.sentences)
    texts = {
        pid: (row.get("reading") if args.text == "reading" else None) or row["text"] for pid, row in sentences.items()
    }

    def reference() -> tuple[str, str]:
        try:
            audio, script = resolve_reference(args.data_dir / "eval", "ref")
        except EngineInputError as exc:
            raise InputError(str(exc)) from exc
        return digest(audio.read_bytes()), digest(script.encode("utf-8"))

    before = reference()
    client = Client(args.port, read_token(args))
    engine = choose_engine(client.json("/api/engines"), args.engine)
    wait_ready(client, engine["engine_id"], args.wait)
    engine = choose_engine(client.json("/api/engines"), engine["engine_id"])  # 켜지는 동안 바뀐 스키마를 다시 읽는다
    options, reference_check = build_options(engine, before[0], args.seed)
    model = (client.json("/api/engines/health").get("gateway") or {}).get("prod")
    prepare_folder(args.out, list(texts), args.overwrite)

    def speak(text: str) -> tuple[bytes, float]:
        started = time.monotonic()
        wav = client.call("/v1/synthesize", {"text": text, "engine": engine["engine_id"], "options": options}, args.timeout)
        return wav, time.monotonic() - started

    takes: dict[str, dict] = {}
    failures: dict[str, str] = {}
    with GpuMemory() as gpu:
        _, first = speak(WARM_UP)  # 첫 요청에는 준비 시간이 섞이므로 따로 적는다
        for number, (pid, text) in enumerate(texts.items(), 1):
            try:
                spoken = [speak(text) for _ in range(args.repeat)]
            except WorkerError as exc:
                if exc.fatal:
                    raise
                failures[pid] = str(exc)
                print(f"[{number}/{len(texts)}] {pid} 실패: {exc}", flush=True)
                continue
            (args.out / f"{pid}.wav").write_bytes(spoken[0][0])
            info = wav_info(args.out / f"{pid}.wav")
            takes[pid] = {"elapsed_sec": [round(elapsed, 3) for _, elapsed in spoken], "audio_sec": round(info[0], 3) if info else None}
            print(f"[{number}/{len(texts)}] {pid} {spoken[0][1]:.1f}초", flush=True)
    if reference() != before:
        raise InputError("합성하는 동안 참조 음성이 바뀌었다. 결과를 쓰지 않는다. --overwrite 로 다시 만든다.")

    elapsed = [value for take in takes.values() for value in take["elapsed_sec"]]
    factors = [median(take["elapsed_sec"]) / take["audio_sec"] for take in takes.values() if take["audio_sec"]]
    run = {
        "tool": TOOL,
        "conditions": {
            "reference_sha256": before[0], "reference_text_sha256": before[1],
            "texts_sha256": digest(json.dumps(texts, ensure_ascii=False, sort_keys=True).encode("utf-8")),
            "text": args.text, "seed": args.seed, "repeat": args.repeat,
        },
        "reference_check": reference_check,
        "engine_id": engine["engine_id"],
        "model": model,
        "options": options,
        "summary": {
            "ok": len(takes), "total": len(texts), "first_request_sec": round(first, 3),
            "p50_sec": percentile(elapsed, 0.5), "p95_sec": percentile(elapsed, 0.95),
            "rtf_median": round(median(factors), 3) if factors else None, "gpu_peak_mib": gpu.peak,
        },
        "takes": takes,
        "failures": failures,
    }
    write_atomic(args.out / RUN_FILE, json.dumps(run, ensure_ascii=False, indent=2) + "\n")
    print(f"{len(takes)}/{len(texts)}문장을 만들었다: {args.out}")
    if model:
        print(f"읽은 모델: {model}" + ("" if model == "base" else " (base 가 아니면 학습한 모델일 수 있다. 학습 없는 비교가 아니다)"))
    return 1 if failures else 0


# --- report --------------------------------------------------------------------------------


def cmd_report(args: argparse.Namespace) -> int:
    runs: dict[str, tuple[Path, dict]] = {}
    for item in args.system:
        name, _, folder = item.partition("=")
        runs[name] = (Path(folder or name), load_run(Path(folder or name)))
    if len(runs) < 2:
        raise InputError("--system 이름=폴더 를 둘 이상 준다")
    conditions = [run["conditions"] for _, run in runs.values()]
    if differs := [label for key, label in SAME.items() if len({row.get(key) for row in conditions}) > 1]:
        raise InputError(f"조건이 달라 비교하지 않는다: {', '.join(differs)}. 같은 조건으로 synth 를 다시 한다.")

    shared = sorted(set.intersection(*(set(run["takes"]) for _, run in runs.values())))
    rows: list[tuple[str, list[str]]] = []

    def row(label: str, values: list[Any], unit: str = "") -> None:
        rows.append((label, ["재지 못함" if value is None else f"{value}{unit}" for value in values]))

    summaries = [run["summary"] for _, run in runs.values()]
    row("만든 문장", [f"{item['ok']}/{item['total']}" for item in summaries])
    for key, label, unit in (
        ("first_request_sec", "첫 요청", "초"), ("p50_sec", "문장당 시간 p50", "초"), ("p95_sec", "문장당 시간 p95", "초"),
        ("rtf_median", "소리 1초를 만드는 시간(중앙값)", "초"), ("gpu_peak_mib", "GPU 전체 메모리 최고", "MiB"),
    ):
        row(label, [item[key] for item in summaries], unit)
    measured = [[voice_metrics.measure(folder / f"{pid}.wav") for pid in shared] for folder, _ in runs.values()]
    for key, label, unit in (("clarity_db", "선명도(클수록 덜 먹먹함)", "dB"), ("pitch_range_st", "억양 폭", "반음")):
        found = [[take[key] for take in takes if take[key] is not None] for takes in measured]
        row(label, [round(median(values), 2) if values else None for values in found], unit)

    print(f"조건 확인: 참조 음성, 대본, 읽은 글, 시드가 같다. 모두 만든 {len(shared)}문장으로 선명도와 억양 폭을 쟀다.\n")
    print("| 항목 | " + " | ".join(runs) + " |")
    print("| --- |" + " --- |" * len(runs))
    for label, values in rows:
        print(f"| {label} | " + " | ".join(values) + " |")
    print("\n숫자는 들을 것을 줄이는 데만 쓴다. 받아쓰기 오류율을 재고 직접 들은 뒤에 정한다.")
    return 0


def positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("1 이상이어야 한다")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)

    synth = commands.add_parser("synth", help="워커 하나로 평가 문장을 읽는다")
    synth.add_argument("--out", type=Path, required=True, help="소리와 run.json 을 둘 폴더")
    synth.add_argument("--port", type=int, default=9880, help="워커의 포트(기본 9880, 기본 워커)")
    synth.add_argument("--token-file", type=Path, help="그 워커의 토큰 파일(기본 data/gateway/token, TTS_GATEWAY_TOKEN 이 있으면 그 값)")
    synth.add_argument("--engine", help="엔진이 여럿일 때 고른다")
    synth.add_argument("--data-dir", type=Path, default=ROOT / "data")
    synth.add_argument("--sentences", type=Path, default=eval_tts.DEFAULT_SENTENCES, help="문장 TSV")
    synth.add_argument("--text", choices=("reading", "original"), default="reading", help="reading: 숫자·영어를 한글로 적은 글(기본), original: 원문")
    synth.add_argument("--seed", type=int, default=42)
    synth.add_argument("--repeat", type=positive, default=1, help="문장마다 재는 횟수. 소리는 첫 번째만 남긴다")
    synth.add_argument("--wait", type=float, default=600, help="모델이 올라올 때까지 기다리는 최대 초")
    synth.add_argument("--timeout", type=float, default=180, help="한 문장을 기다리는 최대 초")
    synth.add_argument("--overwrite", action="store_true", help="이 도구가 앞서 만든 소리를 다시 만든다")
    synth.set_defaults(run=cmd_synth)

    report = commands.add_parser("report", help="조건이 같은지 확인하고 표를 만든다")
    report.add_argument("--system", action="append", required=True, metavar="이름=폴더", help="비교할 순서대로 여러 번 쓴다")
    report.set_defaults(run=cmd_report)
    return parser


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    args = build_parser().parse_args(argv)
    try:
        return args.run(args)
    except (InputError, eval_tts.InputError) as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 2
    except WorkerError as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
