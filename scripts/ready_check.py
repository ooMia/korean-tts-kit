#!/usr/bin/env python3
"""음성만 넣으면 학습을 시작할 수 있는지 미리 본다. 막힌 것이 있으면 먼저 할 일 한 가지만 알려 준다.

사용 예 (GPT-SoVITS 가 설치된 곳에서 실행한다. Docker 라면 컨테이너 안이다):
  python scripts/ready_check.py                   GPU·디스크·모델 → 더미 음성 드라이런 → 넣어 둔 음성 순서로 본다
  python scripts/ready_check.py --json            모든 항목을 JSON 으로 본다
  python scripts/ready_check.py --rehearsal-only  GPU 없는 곳에서 드라이런만 끝까지 돌려 본다

드라이런은 임시 폴더에 합성한 더미 음성을 놓고 진짜 명령을 차례로 부른다.
  quality_gate_cli.py(녹음 품질 11항목) → intake.py(스냅샷) → retrain_job.py --dry-run(학습 직전에 멈춘다)
retrain_job.py 가 학습 뒤의 자동 평가(gate_check.py)에 필요한 것까지 함께 확인한다. 드라이런의 GPT-SoVITS 자리에는
빈 파일을, 기준 모델 자리에는 이름만 놓고 진짜는 따로 검사한다.

- 학습·합성을 시작하지 않고, 아무것도 내려받지 않으며, data/ 와 models/ 를 바꾸지 않는다. 클라우드도 부르지 않는다.
- 재지 못한 것은 통과로 세지 않는다. 막지 않는 것은 '미확인'으로 따로 적는다.

종료 코드: 0 됨, 1 막힌 것이 있음, 2 입력 문제, 3 재지 못한 것이 있어 판단할 수 없음
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
import wave
import zipfile
from array import array
from pathlib import Path

import engine
import gpu_probes
import intake
import pretrained_models
import registry
import retrain_job
from eval_tts import DEFAULT_SENTENCES, load_sentences, match_wavs
from gpu_probes import Check
from quality_gate_cli import analyze_wav
from registry import ROOT, SCRIPTS, InputError, Project

MIN_TRAIN = 10  # 화면의 학습 시작 단추와 같은 기준(studio_api.MIN_TRAIN)
DISK_NEED_GB = 10  # 재 본 값이 아니라 넉넉히 잡은 값. 특징, 학습 중 저장본, 등록할 가중치가 들어간다
STEP_TIMEOUT_SEC = 300
SANDBOX_PREFIX = "korean-tts-kit-ready-"
GATE_ITEMS = ("clipping", "volume", "duration", "padding", "snr", "peak", "clarity", "active_rms", "bandwidth", "dc_offset", "internal_silence")
DUMMY_SENTENCES = tuple(f"{color} 상자는 {place}에 두었습니다." for color in ("빨간", "파란", "노란", "하얀") for place in ("책상 위", "창문 옆", "현관 앞"))


# --- 더미 음성 -----------------------------------------------------------------------------


def dummy_voice(seed: int, seconds: float = 3.6, rate: int = 32000, muffled: bool = False) -> bytes:
    """사람 목소리가 아닌, 말소리 모양의 합성음(16-bit PCM WAV). 같은 seed 는 같은 소리다.

    배음에 모음 같은 포먼트를 주고 음절처럼 크기를 바꾼 뒤 약한 배경 잡음을 깐다. muffled 는 고역을 뺀다.
    """
    chance = random.Random(seed)
    total, edge, syllable = round(seconds * rate), round(0.25 * rate), round(0.22 * rate)
    ceiling = 2500 if muffled else 9000
    samples = [chance.gauss(0, 0.0004) for _ in range(total)]
    for start in range(edge, total - edge, syllable):
        length = min(syllable, total - edge - start)
        period = round(rate / chance.uniform(110, 150))
        formants = ((chance.uniform(400, 800), 1.0), (chance.uniform(1200, 2200), 0.5), (3300, 0.25), (5000, 0.12))
        cycle = [0.0] * period
        for harmonic in range(1, int(ceiling * period / rate) + 1):
            hertz = harmonic * rate / period
            size = sum(weight / (1 + ((hertz - center) / 180) ** 2) for center, weight in formants) + 0.004
            phase = chance.uniform(0, 2 * math.pi)
            for i in range(period):
                cycle[i] += size * math.sin(2 * math.pi * harmonic * i / period + phase)
        scale = 0.35 / max(map(abs, cycle))
        for i in range(length):
            samples[start + i] += scale * math.sin(math.pi * i / length) ** 0.5 * cycle[i % period]
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        pcm = array("h", (round(32767 * max(-1.0, min(1.0, sample))) for sample in samples))
        if sys.byteorder == "big":
            pcm.byteswap()
        wav.writeframes(pcm.tobytes())
    return out.getvalue()


def write_dummy_data(project: Project, count: int = len(DUMMY_SENTENCES)) -> Path:
    """녹음을 마친 것과 같은 모양의 폴더를 만든다: 참조 음성, 평가 문장 30개, 학습 녹음. 학습 녹음 폴더를 돌려준다."""
    inbox, voice = project.data / "inbox" / "dummy", project.config["voice"]
    reference, script, human = (project.root / voice[key] for key in ("ref_audio", "ref_text", "human"))
    for folder in (inbox, reference.parent, human):
        folder.mkdir(parents=True, exist_ok=True)
    reference.write_bytes(dummy_voice(1000))
    script.write_text("초록 상자는 계단 아래에 두었습니다.\n", encoding="utf-8")
    reading = dummy_voice(2000)
    for number in load_sentences(DEFAULT_SENTENCES):
        (human / f"read_{number}_take01.wav").write_bytes(reading)
    rows = []
    for index, text in enumerate(DUMMY_SENTENCES[:count], 1):
        name = f"read_p{index:04d}_take01.wav"
        (inbox / name).write_bytes(dummy_voice(index))
        rows.append({"prompt_id": f"p{index:04d}", "take": 1, "filename": name, "text": text,
                     "speaker": project.config["intake"]["speaker"], "license": "CC0-1.0"})
    (inbox / "recordings.jsonl").write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    return inbox


# --- 드라이런 ------------------------------------------------------------------------------


class RehearsalFailed(Exception):
    pass


def _sandbox(project: Project, folder: Path) -> Project:
    """설정은 그대로, 폴더만 임시 폴더인 프로젝트. GPT-SoVITS 자리에는 필요한 이름의 빈 파일만 있다."""
    config = {**project.config, "gpt_sovits_root": str(folder / "GPT-SoVITS"), "pretrained_models_root": ""}
    place = folder / "canary.json"
    place.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    sandbox = Project(folder / "kit", place)
    with _without_model_root():
        needed = retrain_job.Job(sandbox, sandbox.data, {"artifacts": []}).needed()
    for name in needed:
        path = (sandbox.sovits_root / name).resolve()
        if not path.is_relative_to(folder.resolve()):  # 사용자의 진짜 폴더에는 절대 쓰지 않는다
            raise RehearsalFailed(f"임시 폴더 밖을 가리킨다: {name}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    return sandbox


@contextlib.contextmanager
def _without_model_root():
    """진짜 모델 폴더를 가리키는 환경 변수를 잠시 뺀다."""
    kept = os.environ.pop(pretrained_models.ENV_ROOT, None)
    try:
        yield
    finally:
        if kept is not None:
            os.environ[pretrained_models.ENV_ROOT] = kept


def _child_environment(folder: Path) -> dict[str, str]:
    """자식 명령이 임시 폴더 안에만 쓰게 하는 환경."""
    stand_in, temporary = folder / "stand-in", folder / "tmp"
    for path in (stand_in, temporary):
        path.mkdir()
    if importlib.util.find_spec("faster_whisper") is None:  # 있는지는 packages 항목이 따로 본다
        (stand_in / "faster_whisper.py").touch()
    paths = [str(stand_in), *filter(None, [os.environ.get("PYTHONPATH")])]
    return {**os.environ, "PYTHONPATH": os.pathsep.join(paths), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1",
            **dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(temporary))}


def _rehearse(project: Project, folder: Path, run: dict) -> None:
    sandbox = _sandbox(project, folder)
    inbox = write_dummy_data(sandbox)
    shutil.copyfile(sandbox.root / project.config["voice"]["ref_audio"], inbox / "reference.wav")  # 참조도 같은 11항목으로 본다
    environment = _child_environment(folder)
    environment.pop(pretrained_models.ENV_ROOT, None)
    place = ["--root", str(sandbox.root), "--config", str(sandbox.config_path)]
    baseline = folder / "voice_baseline.json"

    def call(name: str, script: Path, *arguments: object) -> str:
        started = time.monotonic()
        done = subprocess.run([sys.executable, str(script), *map(str, arguments)], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env=environment, cwd=folder, stdin=subprocess.DEVNULL, timeout=STEP_TIMEOUT_SEC)
        run["steps"].append({"name": name, "script": script.relative_to(ROOT).as_posix(), "exit_code": done.returncode,
                             "seconds": round(time.monotonic() - started, 1)})
        if done.returncode:
            raise RehearsalFailed(f"{script.name} 종료 코드 {done.returncode}: {(done.stderr or done.stdout).strip()[-300:]}")
        return done.stdout

    # 1. 녹음 품질 11항목. 본인 기준이 있어야 선명도와 말소리 음량까지 비교하므로 기준을 만든 뒤 한 번 더 잰다
    gate = ROOT / "recorder" / "scripts" / "quality_gate_cli.py"
    call("gate-baseline", gate, inbox, "--format", "json", "--baseline-out", baseline)
    report = json.loads(call("gate-11", gate, inbox, "--format", "json", "--baseline", baseline))
    items = [{check["id"]: check for check in item["checks"]} for item in report["items"]]
    if any(tuple(item) != GATE_ITEMS for item in items):
        raise RehearsalFailed("녹음 품질 검사의 항목이 11개가 아니다")
    run["gate"] = {
        "items": len(GATE_ITEMS), "recordings": report["summary"]["total"], "warn": report["summary"]["warn"], "fail": report["summary"]["fail"],
        "baseline_ready": all(item["clarity"]["metrics"]["baseline_ready"] for item in items),
    }
    # 2. 스냅샷. 기준 모델은 이름만 적어 둔다. promote.py 는 실제 게이트웨이와 Cloudflare 에 알릴 수 있어 부르지 않는다
    registry.write_json(sandbox.models / "serving.json", {**registry.NOTHING_SERVED, "prod": "base"})
    call("intake", SCRIPTS / "intake.py", *place)
    # 3. 학습 직전까지
    run["plan"] = call("retrain-dry-run", SCRIPTS / "retrain_job.py", *place, "--dry-run")
    marker = "아직 없는 것: "
    run["missing"] = [line.removeprefix(marker) for line in run["plan"].splitlines() if line.startswith(marker)]
    if run["missing"]:
        raise RehearsalFailed(run["missing"][0])
    if (sandbox.data / "runs").exists():
        raise RehearsalFailed("--dry-run 인데 학습 폴더가 생겼다")


def rehearse(project: Project) -> tuple[Check, dict]:
    """더미 음성으로 녹음 품질 검사부터 학습 직전까지 한 번 돌린다. (결과, 단계 기록)"""
    label, run = "더미 음성 드라이런", {"steps": [], "gate": None, "plan": "", "missing": []}
    try:
        with tempfile.TemporaryDirectory(prefix=SANDBOX_PREFIX) as folder:
            _rehearse(project, Path(folder).resolve(), run)
    except (RehearsalFailed, registry.Stop, OSError, subprocess.SubprocessError, ValueError) as exc:
        return Check("rehearsal", label, "fail", f"학습 직전까지 가지 못했다: {exc}", "rehearsal_failed",
                     f"{project.config_path.name} 을 고친 적이 있으면 되돌리고 다시 실행한다."), run
    gate = run["gate"]
    return Check("rehearsal", label, "pass", f"녹음 {gate['recordings']}개 × 품질 {gate['items']}항목 불량 {gate['fail']}, 스냅샷, 학습 직전까지 완주"), run


# --- 이 PC 에 있어야 하는 것 -----------------------------------------------------------------


def _in_image(project: Project) -> bool:
    return project.sovits_root == Path("/workspace/GPT-SoVITS")


def _rebuild(project: Project, otherwise: str) -> str:
    """이미지에 들어 있어야 할 것이 없을 때의 한 가지 조치."""
    return "이미지를 다시 만든다: docker compose up --build -d" if _in_image(project) else otherwise


def disk(project: Project) -> Check:
    smallest = None
    for folder in (project.data, project.models):
        while not folder.exists():
            folder = folder.parent
        try:
            free = shutil.disk_usage(folder).free / 1024**3
        except OSError as exc:
            return Check("disk", "디스크", "unknown", f"디스크 여유를 재지 못했다: {exc}", "undetermined", f"{folder} 를 읽을 수 있게 한다.")
        smallest = min(filter(None, (smallest, (free, folder))))
    free, folder = smallest
    detail = f"{folder} 여유 {free:.1f}GB(기준 {DISK_NEED_GB}GB, 재 본 값이 아니라 여유 있게 잡은 값)"
    if free < DISK_NEED_GB:
        return Check("disk", "디스크", "fail", detail, "disk_low", f"{folder} 가 있는 드라이브를 {DISK_NEED_GB - free:.1f}GB 이상 비운다.")
    return Check("disk", "디스크", "pass", detail)


def weight_state(path: Path) -> str:
    """ok, missing, incomplete, unknown. 읽기만 한다. torch.save 파일은 zip 이라 잘리면 끝의 목차가 없다."""
    if path.is_dir():
        found = [path / name for name in ("pytorch_model.bin", "model.safetensors") if (path / name).is_file()]
        return weight_state(found[0]) if found and (path / "config.json").is_file() else "missing"
    if not path.is_file():
        return "missing"
    if zipfile.is_zipfile(path):
        return "ok"
    with open(path, "rb") as file:
        head = file.read(64)
    broken = not head or head.startswith((b"PK", b"version https://git-lfs", b"<"))
    return "incomplete" if broken else "unknown"  # 옛 torch 형식과 safetensors 는 읽어 보기 전에는 모른다


def installation(project: Project) -> list[Check]:
    """진짜 GPT-SoVITS 코드와 사전 학습 모델. 목록은 retrain_job.py 가 요구하는 것 그대로다."""
    job = retrain_job.Job(project, project.data, {"artifacts": []})
    root = project.sovits_root
    weights = {value for key, value in (*job.pretrained.items(), *job.features.items()) if key != "s2config_path"}
    code = [name for name in job.needed() if name not in weights and not (root / name).is_file()]
    checks = [
        Check("sovits", "GPT-SoVITS", "fail", f"{root} 에 파일 {len(code)}개가 없다: {', '.join(code[:3])}", "sovits_missing",
              _rebuild(project, f"{project.config_path.name} 의 gpt_sovits_root 를 GPT-SoVITS 가 설치된 폴더로 바꾼다."))
        if code else Check("sovits", "GPT-SoVITS", "pass", f"{root} 에 학습 코드가 있다")
    ]
    states = {name: weight_state(root / name) for name in job.needed() if name in weights}
    for state, word in (("missing", "없다"), ("incomplete", "받다가 끊겼거나 깨졌다")):
        if bad := [name for name, found in states.items() if found == state]:
            return [*checks, Check("models", "사전 학습 모델", "fail", f"모델 {len(bad)}개가 {word}: {', '.join(bad[:3])}", f"model_{state}",
                                   _rebuild(project, f"이 자리에 모델을 다시 받아 놓는다: {root / bad[0]}"))]
    unsure = [Path(name).name for name, found in states.items() if found == "unknown"]
    if unsure:
        return [*checks, Check("models", "사전 학습 모델", "note", f"{len(states)}개 모두 있다. {', '.join(unsure)} 는 온전한지 재지 못했다")]
    return [*checks, Check("models", "사전 학습 모델", "pass", f"{len(states)}개 모두 있고 잘리지 않았다")]


def packages(project: Project) -> Check:
    if not hasattr(contextlib.ExitStack, "enter_context"):  # engine.gpu 가 쓴다
        return Check("packages", "파이썬 패키지", "fail", f"파이썬 {sys.version.split()[0]} 은 낮다(3.11 이상)", "package_missing",
                     _rebuild(project, "파이썬 3.11 이상으로 실행한다."))
    needed = {"faster_whisper": "faster-whisper"}
    speech = project.sovits_root / "GPT_SoVITS" / "TTS_infer_pack" / "TTS.py"
    if speech.is_file() and "resampy" in speech.read_text(encoding="utf-8", errors="replace"):
        needed["resampy"] = "resampy==0.4.3"  # 학습 끝의 시험 합성이 부른다(Dockerfile 과 같은 버전)
    if absent := [name for name in needed if importlib.util.find_spec(name) is None]:
        return Check("packages", "파이썬 패키지", "fail", f"없다: {', '.join(absent)}", "package_missing",
                     _rebuild(project, "python -m pip install " + " ".join(needed[name] for name in absent)))
    return Check("packages", "파이썬 패키지", "pass", ", ".join(needed) + " 가 있다")


def base_model(project: Project) -> Check:
    if prod := registry.load_state(project)["prod"]:
        return Check("base", "비교할 기준 모델", "pass", prod)
    paths = pretrained_models.resolved_paths(project=project)
    return Check("base", "비교할 기준 모델", "fail", "학습한 모델과 비교할 기준 모델이 아직 등록되지 않았다", "base_missing",
                 "서버를 한 번 켜면 등록된다: docker compose up -d" if _in_image(project) else
                 f'python scripts/promote.py register base --gpt "{paths["gpt"]}" --sovits "{paths["sovits"]}" --prod')


# --- 사용자가 넣은 음성 -----------------------------------------------------------------------


def voice_data(project: Project) -> Check:
    """참조 음성 → 평가 문장 → 학습 녹음 순서로, 학습을 시작하지 못하게 하는 첫 문제를 찾는다."""
    bad = lambda code, detail, action: Check("data", "넣은 음성", "fail", detail, code, action)  # noqa: E731
    voice = project.config["voice"]
    audio, human = project.root / voice["ref_audio"], project.root / voice["human"]
    manifests = list((project.data / "inbox").glob("*/recordings.jsonl"))
    if not (manifests or audio.parent.is_dir() and any(audio.parent.rglob("*.wav")) or intake.snapshots(project)):
        return Check("data", "넣은 음성", "note", "아직 없다. 음성을 넣으면 바로 시작할 수 있다", "data_none")

    record = f"참조 음성을 3–10초, 16-bit PCM WAV 로 다시 녹음해 {voice['ref_audio']} 와 {voice['ref_text']}(대본)로 둔다."
    try:
        reference, _ = engine.reference(project)
        report = analyze_wav(reference)
    except (InputError, ValueError) as exc:
        return bad("ref_missing", str(exc), record)
    if failed := [check["detail"] for check in report["checks"] if check["status"] == "fail"]:
        return bad("ref_quality", f"참조 음성이 품질 11항목에서 불량이다: {failed[0]}", record)

    ids = list(load_sentences(DEFAULT_SENTENCES))
    if unread := [number for number in ids if number not in match_wavs(human, ids)]:
        return bad("eval_few", f"평가 문장 {len(ids)}개 가운데 {len(unread)}개를 읽은 녹음이 없다", f"평가 문장 {len(unread)}개를 마저 녹음한다: {', '.join(unread[:5])}")

    try:
        draft, held = intake.gather(project)
    except registry.Stop as exc:
        return bad("data_format", str(exc), "recordings.jsonl 의 그 줄을 한 줄에 JSON 하나가 되게 고친다.")
    count, first = len(draft.items), held[0] if held else None
    if count < MIN_TRAIN:
        if first and "WAV" in first["reason"]:
            return bad("data_format", f"{first['where']}: {first['reason']}",
                       "녹음을 16-bit PCM WAV 로 바꾼다: ffmpeg -i <원본> -ac 1 -c:a pcm_s16le <이름>.wav")
        why = f" 남긴 녹음 {len(held)}개의 첫 이유: {first['where']} {first['reason']}" if first else ""
        return bad("train_few", f"학습에 쓸 수 있는 녹음이 {count}개다(기준 {MIN_TRAIN}개).{why}", f"학습 문장 {MIN_TRAIN - count}개를 더 녹음한다.")
    kept = f", 수집함에 남길 녹음 {len(held)}개" if held else ""
    return Check("data", "넣은 음성", "pass", f"참조 1개, 평가 {len(ids)}개, 학습 {count}개{kept}")


# --- 모아서 보여 주기 ------------------------------------------------------------------------

EXIT = {"fail": 1, "unknown": 3}
MARK = {"pass": "됨", "note": "미확인"}


def inspect(project: Project, rehearsal_only: bool = False) -> dict:
    """모든 항목을 고치는 순서대로 본다. blocked 는 그 가운데 처음으로 막힌 것이다."""
    checks = [] if rehearsal_only else [
        *gpu_probes.environment(project), disk(project), *installation(project), packages(project), base_model(project),
    ]
    rehearsal, run = rehearse(project)
    checks.append(rehearsal)
    if not rehearsal_only:
        checks.append(voice_data(project))
    blocked = next((check for check in checks if check.status in EXIT), None)
    return {
        "ready": blocked is None and not rehearsal_only,
        "scope": "rehearsal-only" if rehearsal_only else "full",
        "blocked": blocked and blocked._asdict(),
        "checks": [check._asdict() for check in checks],
        "rehearsal": run,
    }


def show(report: dict) -> None:
    if blocked := report["blocked"]:
        print(f"막힘  {blocked['label']}: {' '.join(blocked['detail'].split())}")
        print(f"할 일  {blocked['action']}")
        return
    for check in report["checks"]:
        print(f"{MARK[check['status']]}  {check['label']}: {check['detail']}")
    if report["scope"] == "rehearsal-only":
        print("더미 음성으로 학습 직전까지 완주했다. GPU·디스크·모델·넣은 음성은 확인하지 않았다.")
    elif report["checks"][-1]["code"] == "data_none":
        print("준비됐다. 이제 음성을 녹음하거나 data/ 에 넣고 다시 실행한다.")
    else:
        print("준비됐다. 다음은 intake.py, 그다음 retrain_job.py --pause-gateway 다.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=ROOT, help="data/ 와 models/ 가 있는 폴더 (기본: 이 리포)")
    parser.add_argument("--config", type=Path, default=SCRIPTS / "canary.json", help="설정 파일 (기본: scripts/canary.json)")
    parser.add_argument("--json", action="store_true", help="모든 항목과 드라이런 기록을 JSON 으로 출력한다")
    parser.add_argument("--rehearsal-only", action="store_true", help="이 PC 의 GPU·디스크·모델·음성은 보지 않고 드라이런만 한다")
    args = parser.parse_args(argv)
    code = 0

    def command(project: Project, _args: argparse.Namespace) -> None:
        nonlocal code
        report = inspect(project, args.rehearsal_only)
        print(json.dumps(report, ensure_ascii=False, indent=2)) if args.json else show(report)
        code = EXIT[report["blocked"]["status"]] if report["blocked"] else 0

    return registry.run(command, args) or code


if __name__ == "__main__":
    sys.exit(main())
