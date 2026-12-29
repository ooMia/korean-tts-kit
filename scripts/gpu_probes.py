#!/usr/bin/env python3
"""사람이 1클릭으로 돌리는 GPU 프로브 — P1_BASE_REPRO(기준 모델로 실패 문장 재합성)와 P2_CKPT_PREVIEW(체크포인트 미리듣기).

studio_workbench.py 가 Studio.busy 를 쥔 채 부른다. 저절로 돌지 않는다. GPU 는 `engine.gpu(pause=True)` 안에서만 쓰고,
엔진은 언제나 내린다. 소리는 `data/probes/` 에, 결과는 `data/studio/routing_log.jsonl` 에 남긴다. `models/` 와
`serving.json` 은 읽기만 한다.

엔진이 실패하면(engine_error) 원인을 모르는 것이다. 정상이나 불량으로 세지 않고, 다시 눌러 볼 수 있게 기억해 두지 않는다.

맨 아래 `environment` 는 학습하기 전에 이 자리에서 GPU 를 쓸 수 있는지만 본다(ready_check.py 가 부른다). 합성하지 않고,
아무것도 내려받거나 바꾸지 않으며, 재지 못한 것은 통과로 세지 않는다.
"""

from __future__ import annotations

import base64
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import checkpoints
import engine
import eval_tts
import failure_router
import gate_check
import registry
from engine import Engine, EngineError
from failure_router import P1_BASE_REPRO, P2_CKPT_PREVIEW
from quality_gate_cli import analyze_wav
from registry import Lock, Project

CKPT_HIGH_DROP_DB = 6.0  # 체크포인트의 고역 비율이 기준보다 이만큼 넘게 낮으면 먹먹해진 것이다
PREVIEW_SENTENCES = 2  # 문장을 고르지 않으면 실패 문장 가운데 앞의 둘만 들어 본다
MAX_PREVIEW_AUDIO = 6 * 1024 * 1024  # 응답 하나에 담는 소리의 합. 넘는 소리는 data/probes/ 에만 있다


# --- 합성과 측정 ----------------------------------------------------------------------------


def _speak(project: Project, weights: tuple[Path, Path], files: dict[str, Path]) -> dict[str, EngineError | None]:
    """문장마다 읽어 files 의 자리에 저장한다. 실패한 문장은 그 오류를 돌려준다. GPU 를 쓰는 것은 이 함수뿐이다."""
    texts = eval_tts.load_sentences(eval_tts.DEFAULT_SENTENCES)
    done: dict[str, EngineError | None] = {}
    with engine.gpu(project, pause=True):
        for path in files.values():  # 이번에 만들지 못했는데 지난번 소리가 이번 것처럼 남아 있으면 안 된다
            path.unlink(missing_ok=True)
        speaker = Engine(project, project.config["engine"]["ports"][0])
        try:
            speaker.ensure(weights)
            for pid, path in files.items():
                try:
                    wav = speaker.speak(texts[pid]["text"], project.config["gateway"]["sync_budget_sec"])
                except EngineError as exc:
                    if exc.kind in ("timeout", "network"):  # 엔진이 멈췄으므로 나머지도 답하지 못한다
                        raise
                    done[pid] = exc
                    continue
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(wav)
                done[pid] = None
        except EngineError as exc:
            done.update({pid: exc for pid in files if pid not in done})
        finally:
            speaker.stop()
    return done


def _measure(path: Path) -> dict:
    """P0 와 같은 방식으로 잰다(failure_router.probe_p0_saved_wav)."""
    seconds, loudness, clipped = engine.measure(path.read_bytes())
    try:
        high_ratio = analyze_wav(path).get("high_ratio_db")
    except (OSError, ValueError):
        high_ratio = None
    return {
        "rms_dbfs": round(loudness, 2), "audio_sec": round(seconds, 3), "clipped": clipped,
        "high_ratio_db": round(high_ratio, 2) if isinstance(high_ratio, (int, float)) else None,
    }


def _listen(path: Path, failure: EngineError | None) -> tuple[dict, str | None]:
    """(측정값, 엔진 오류). 무음은 speak 이 오류로 알리지만 오류가 아니라 측정 결과다."""
    if failure is None:
        try:
            return _measure(path), None
        except (EngineError, OSError) as exc:
            failure = exc
    if getattr(failure, "code", None) == "SILENT_OUTPUT":
        return {"rms_dbfs": failure.evidence.get("loudness_dbfs"), "audio_sec": None, "clipped": 0, "high_ratio_db": None}, None
    return {"rms_dbfs": None, "audio_sec": None, "clipped": None, "high_ratio_db": None}, str(failure)[:300]


def _worst(results: list[str], order: tuple[str, ...]) -> str:
    return min(results, key=order.index)


def _clip_run(project: Project, gate: dict | None) -> int:
    limits = (gate or {}).get("limits")
    return int((limits if isinstance(limits, dict) and "clip_run" in limits else project.config["gate"])["clip_run"])


# --- 원장 ----------------------------------------------------------------------------------


def _once(project: Project, model_id: str, probe: dict, run: Callable[[], dict]) -> tuple[dict, bool]:
    """같은 입력으로 결과를 얻은 적이 있으면 그것을, 없으면 run 의 결과를 원장에 적고 돌려준다. (결과, 원장에 있었는지)"""
    for event in reversed(failure_router.read_routing_log(project)):
        found = event.get("probe") if event.get("event") == "probe" else None
        if isinstance(found, dict) and found.get("id") == probe["id"] and found.get("inputs_sha256") == probe["inputs_sha256"] \
                and found.get("result") != "engine_error":
            return {**found, "at": event.get("at")}, True
    result = {**probe, **run()}
    entry = failure_router.append_routing_log(project, {"event": "probe", "model_id": model_id, "probe": result})
    return {**result, "at": entry["at"]}, False


# --- P1: 기준 모델도 이 문장을 못 읽는가 ------------------------------------------------------


def base_repro(project: Project, *, model_id: str, gate: dict, gate_folder: Path, sentences: list[str]) -> tuple[dict, bool]:
    """게이트의 기준 모델로 실패 문장을 다시 읽는다. 기준도 이상하면 재학습이 아니라 참조·엔진 문제다."""
    baseline = gate["baseline"]
    registry.verify_weights(project, baseline)
    name = gate_folder.relative_to(project.root).as_posix()
    reference = gate_check.reference_snapshot(project)["sha256"]
    files = {pid: project.data / "probes" / gate_folder.name / f"base_{pid}.wav" for pid in sentences}
    clip_run = _clip_run(project, gate)

    def verdict(measured: dict, error: str | None) -> str:
        if error is not None:
            return "engine_error"
        if measured["rms_dbfs"] is None or measured["rms_dbfs"] < failure_router.P0_NORMAL_AT_DBFS:
            return "base_silent"  # P0 처럼 −45~−40 경계 구간도 정상으로 단정하지 않는다
        if measured["clipped"] >= clip_run:
            return "base_clipped"
        if measured["high_ratio_db"] is not None and measured["high_ratio_db"] < failure_router.P0_MUFFLED_BELOW_DB:
            return "base_muffled"
        return "base_normal"

    def run() -> dict:
        spoken = _speak(project, project.weights(baseline), files)
        heard = {pid: _listen(files[pid], spoken[pid]) for pid in sentences}
        errors = [error for _, error in heard.values() if error]
        return {
            "result": _worst([verdict(*item) for item in heard.values()],
                             ("engine_error", "base_silent", "base_clipped", "base_muffled", "base_normal")),
            "measured": {pid: measured for pid, (measured, _) in heard.items()},
            **({"error": errors[0]} if errors else {}),
        }

    return _once(project, model_id, {
        "id": P1_BASE_REPRO,
        "inputs_sha256": failure_router._inputs_sha(name, P1_BASE_REPRO, model_id, ",".join(sentences), reference),
        "gate_folder": name, "gate_baseline": baseline, "ref_sha256": reference, "sentences": sentences,
        "thresholds": {
            "silent_below_dbfs": failure_router.P0_SILENT_BELOW_DBFS, "normal_at_dbfs": failure_router.P0_NORMAL_AT_DBFS,
            "muffled_below_db": failure_router.P0_MUFFLED_BELOW_DB, "clip_run": clip_run,
        },
        "cost": {"gpu": True, "est_sec": 10, "human": True},
    }, run)


# --- P2: 앞선 체크포인트는 이 문장을 읽는가 -----------------------------------------------------


def _base_high_ratio(project: Project, gate: dict | None, gate_folder: Path | None, pid: str) -> float | None:
    """기준 모델이 같은 문장을 읽은 소리의 고역 비율. 게이트가 저장한 것, 없으면 P1 이 저장한 것."""
    if not gate or gate_folder is None or not isinstance(gate.get("baseline"), str):
        return None
    for path in (gate_folder / gate["baseline"] / f"{pid}.wav", project.data / "probes" / gate_folder.name / f"base_{pid}.wav"):
        if path.is_file():
            try:
                return _measure(path)["high_ratio_db"]
            except (EngineError, OSError):
                continue
    return None


def checkpoint_preview(project: Project, *, run_id: str, index: dict, pair: dict, model_id: str, gate: dict | None,
                       gate_folder: Path | None, sentences: list[str]) -> tuple[dict, bool]:
    """체크포인트 한 쌍으로 실패 문장을 읽어 본다. 등록하지 않는다. 돌려주는 결과의 preview 에는 소리도 들어 있다."""
    weights = checkpoints.verify(project, index, pair)
    name = gate_folder.relative_to(project.root).as_posix() if gate_folder else None
    reference = gate_check.reference_snapshot(project)["sha256"]
    folder = project.data / "probes" / (gate_folder.name if gate_folder else run_id)
    files = {pid: folder / f"{pair['pair_id']}_{pid}.wav" for pid in sentences}
    clip_run, silence = _clip_run(project, gate), project.config["synthesis"]["silence_dbfs"]

    def verdict(measured: dict, error: str | None) -> str:
        if error is not None:
            return "engine_error"
        if measured["rms_dbfs"] is None or measured["rms_dbfs"] < silence or measured["clipped"] >= clip_run:
            return "checkpoint_bad"
        ratio, base = measured["high_ratio_db"], measured["base_high_ratio_db"]
        if ratio is not None and base is not None and base - ratio > CKPT_HIGH_DROP_DB:
            return "checkpoint_bad"
        return "checkpoint_ok"

    def run() -> dict:
        spoken = _speak(project, weights, files)
        preview, errors = [], []
        for pid in sentences:
            measured, error = _listen(files[pid], spoken[pid])
            measured["base_high_ratio_db"] = _base_high_ratio(project, gate, gate_folder, pid)
            preview.append({"sentence": pid, "result": verdict(measured, error), "measured": measured})
            errors += [error] if error else []
        return {
            # 하나라도 나쁘게 읽었으면 나쁜 체크포인트다. 읽지 못한 문장은 그다음이다
            "result": _worst([item["result"] for item in preview], ("checkpoint_bad", "engine_error", "checkpoint_ok")),
            "preview": preview,
            **({"error": errors[0]} if errors else {}),
        }

    items = checkpoints.recorded(index, pair)
    probe, cached = _once(project, model_id, {
        "id": P2_CKPT_PREVIEW,
        "inputs_sha256": failure_router._inputs_sha(name or "", P2_CKPT_PREVIEW, model_id, ",".join(sentences), reference,
                                                    run_id, pair["pair_id"], items["gpt"]["sha256"], items["sovits"]["sha256"]),
        "gate_folder": name, "gate_baseline": (gate or {}).get("baseline"), "ref_sha256": reference, "sentences": sentences,
        "run_id": run_id, "pair_id": pair["pair_id"],
        "thresholds": {"silence_dbfs": silence, "clip_run": clip_run, "max_high_drop_db": CKPT_HIGH_DROP_DB},
        "cost": {"gpu": True, "est_sec": 20, "human": True},
    }, run)
    return {**probe, "preview": _with_audio(probe["preview"], files)}, cached


def _with_audio(preview: list[dict], files: dict[str, Path]) -> list[dict]:
    """원장에는 소리를 적지 않으므로 응답을 만들 때 파일에서 붙인다. 없거나 너무 크면 null 이다."""
    left, listed = MAX_PREVIEW_AUDIO, []
    for item in preview:
        path = files[item["sentence"]]
        size = path.stat().st_size if path.is_file() else None
        fits = size is not None and size <= left
        left -= size if fits else 0
        listed.append({**item, "audio_wav_base64": base64.b64encode(path.read_bytes()).decode("ascii") if fits else None})
    return listed


# --- 학습 전: 이 자리에서 GPU 를 쓸 수 있는가 ----------------------------------------------------

NVIDIA_SMI = ["nvidia-smi"]
PROBE_TIMEOUT_SEC = 90  # torch 를 처음 불러오는 데 오래 걸릴 수 있다
TRAIN_PEAK_MIB = 6083  # 이슈 #8 에 적힌 학습 한 번의 최고값(RTX 4060 Laptop 8GB, v2ProPlus, 배치 1)

# 다른 파이썬에서 돌린다. torch 가 죽거나 멈춰도 점검은 끝까지 간다.
_TORCH_PROBE = """
import json
found = {"torch": None}
try:
    import torch
except ImportError:
    pass
else:
    found.update(torch=torch.__version__, cuda=torch.version.cuda, available=bool(torch.cuda.is_available()))
    if found["available"]:
        try:
            torch.ones(4, device="cuda:0").sum().item()
        except Exception as exc:
            found["error"] = f"{type(exc).__name__}: {exc}"[:200]
print(json.dumps(found))
"""


class Check(NamedTuple):
    """점검 하나의 결과.

    status 는 pass(재서 됨), fail(재서 안 됨), unknown(재지 못해 막음), note(재지 못했거나 아직 없지만 막지 않음)이다.
    """

    id: str
    label: str
    status: str
    detail: str
    code: str | None = None
    action: str | None = None


def _ask(command: list[str]) -> tuple[int, str]:
    """(종료 코드, 출력). 실행하지 못하거나 답이 없으면 OSError 나 SubprocessError."""
    done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          stdin=subprocess.DEVNULL, timeout=PROBE_TIMEOUT_SEC)
    return done.returncode, (done.stdout + "\n" + done.stderr).strip()


def _smi() -> tuple[Check, list[str]]:
    """(GPU 가 보이는지, 첫 번째 GPU 의 [이름, 드라이버, 전체 MiB, 쓰는 MiB])"""
    check = lambda *rest: Check("gpu", "GPU", *rest)  # noqa: E731
    driver = "https://www.nvidia.com/Download/index.aspx 의 NVIDIA 드라이버를 Windows 에 설치하고 PC 를 다시 켠다."
    again = "Windows 터미널에서 nvidia-smi 를 실행해 GPU 이름이 나오는지 본다."
    try:
        code, out = _ask([*NVIDIA_SMI, "--query-gpu=name,driver_version,memory.total,memory.used", "--format=csv,noheader,nounits"])
    except FileNotFoundError:
        return check("fail", "이 환경에서 NVIDIA GPU 가 보이지 않는다(nvidia-smi 가 없다)", "gpu_missing", driver), []
    except (OSError, subprocess.SubprocessError) as exc:
        return check("unknown", f"GPU 를 재지 못했다(nvidia-smi: {type(exc).__name__})", "undetermined", again), []
    said = out.lower()
    if "no devices were found" in said:
        return check("fail", "NVIDIA GPU 가 없다(nvidia-smi: No devices were found)", "gpu_missing", driver), []
    if "driver/library version mismatch" in said or "couldn't communicate with the nvidia driver" in said:
        return check("fail", f"NVIDIA 드라이버가 맞지 않는다({out.splitlines()[0]})", "cuda_mismatch",
                     "PC 를 다시 켠다(드라이버를 새로 설치한 뒤 다시 켜지 않으면 이렇게 된다)."), []
    fields = [field.strip() for field in out.splitlines()[0].split(",")] if out else []
    if code or len(fields) != 4:
        return check("unknown", f"GPU 를 재지 못했다(nvidia-smi 종료 코드 {code})", "undetermined", again), []
    return check("pass", f"{fields[0]}, 드라이버 {fields[1]}"), fields


def _cuda() -> Check:
    """학습에 쓰는 파이썬의 torch 가 GPU 로 실제 계산을 하는지."""
    check = lambda *rest: Check("cuda", "CUDA", *rest)  # noqa: E731
    try:
        code, out = _ask([sys.executable, "-c", _TORCH_PROBE])
        found = json.loads(out.splitlines()[0]) if code == 0 and out else None
    except (OSError, subprocess.SubprocessError, ValueError):
        code, found = None, None
    if not isinstance(found, dict) or "torch" not in found:
        return check("unknown", f"CUDA 를 재지 못했다(torch 를 불러오다 멈췄다, 종료 코드 {code})", "undetermined",
                     'python -c "import torch; print(torch.cuda.is_available())" 를 실행해 나온 오류를 고친다.')
    if found["torch"] is None:
        return check("unknown", "CUDA 를 재지 못했다(이 파이썬에 torch 가 없다)", "undetermined",
                     "GPT-SoVITS 컨테이너 안에서 다시 실행한다: "
                     "docker compose exec tts python scripts/ready_check.py --root /workspace/GPT-SoVITS/voice")
    if found["cuda"] is None:
        return check("fail", f"CPU 전용 torch {found['torch']} 가 설치돼 있다", "cuda_mismatch",
                     "CUDA 용 torch 가 든 이미지로 바꾼다: docker compose up --build -d")
    if not found["available"] or found.get("error"):
        why = found.get("error") or "torch.cuda.is_available() 이 False"
        return check("fail", f"GPU 는 있지만 torch {found['torch']}(CUDA {found['cuda']})가 쓰지 못한다: {why}", "cuda_mismatch",
                     f"CUDA {found['cuda']} 를 지원하는 최신 NVIDIA 드라이버로 올린다: https://www.nvidia.com/Download/index.aspx")
    return check("pass", f"torch {found['torch']}, CUDA {found['cuda']} 로 계산이 된다")


def _vram(project: Project, total: str, used: str) -> Check:
    check = lambda *rest: Check("vram", "GPU 메모리", *rest)  # noqa: E731
    if not (total.isdecimal() and used.isdecimal()):
        return check("unknown", f"GPU 메모리를 재지 못했다(전체 {total}, 사용 {used})", "undetermined",
                     "Windows 터미널에서 nvidia-smi 를 실행해 Memory-Usage 에 숫자가 나오는지 본다.")
    whole, held, limit = int(total), int(used), project.config["gpu"]["max_idle_mib"]
    need = f"학습 최고 사용량 {TRAIN_PEAK_MIB}MiB(이슈 #8 의 실측 1회)"
    small = f"배치 1 로도 모자란다. 전체 메모리가 8GB 이상인 GPU 가 있는 PC 에서 실행한다(지금 {whole}MiB)."
    if whole < TRAIN_PEAK_MIB:
        return check("fail", f"GPU 메모리가 작다: 전체 {whole}MiB, {need}", "vram_low", small)
    if held > limit:
        lock = Lock(project, "gpu")  # 게이트웨이나 다른 작업이 쥐고 있으면 잡히지 않는다
        if not lock.acquire():
            return check("note", f"전체 {whole}MiB. 게이트웨이가 GPU 를 쓰는 중이라 빈 메모리는 재지 못했다. 학습은 --pause-gateway 로 비우고 다시 잰다")
        lock.release()
        return check("fail", f"다른 프로그램이 GPU 메모리 {held}MiB 를 쓰고 있다(기준 {limit}MiB)", "gpu_busy",
                     "nvidia-smi 의 Processes 에 나오는 GPU 프로그램을 끈다.")
    if whole - held < TRAIN_PEAK_MIB:
        return check("fail", f"GPU 메모리가 작다: 빈 메모리 {whole - held}MiB, {need}", "vram_low", small)
    return check("pass", f"전체 {whole}MiB, 비어 있음 {whole - held}MiB. {need}")


def environment(project: Project) -> list[Check]:
    """GPU, CUDA, GPU 메모리를 고치는 순서대로 잰다. 앞이 막혀 재지 않은 것은 unknown 으로 둔다."""
    if project.config["engine"]["device"] == "cpu":
        return [Check("gpu", "GPU", "note", "설정(engine.device)이 cpu 라 GPU 를 재지 않았다")]
    gpu, fields = _smi()
    if gpu.status != "pass":
        return [gpu, *(Check(name, label, "unknown", "GPU 가 먼저 보여야 잴 수 있다", "undetermined", gpu.action)
                       for name, label in (("cuda", "CUDA"), ("vram", "GPU 메모리")))]
    return [gpu, _cuda(), _vram(project, fields[2], fields[3])]
