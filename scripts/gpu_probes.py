#!/usr/bin/env python3
"""사람이 1클릭으로 돌리는 GPU 프로브 — P1_BASE_REPRO(기준 모델로 실패 문장 재합성)와 P2_CKPT_PREVIEW(체크포인트 미리듣기).

studio_workbench.py 가 Studio.busy 를 쥔 채 부른다. 저절로 돌지 않는다. GPU 는 `engine.gpu(pause=True)` 안에서만 쓰고,
엔진은 언제나 내린다. 소리는 `data/probes/` 에, 결과는 `data/studio/routing_log.jsonl` 에 남긴다. `models/` 와
`serving.json` 은 읽기만 한다.

엔진이 실패하면(engine_error) 원인을 모르는 것이다. 정상이나 불량으로 세지 않고, 다시 눌러 볼 수 있게 기억해 두지 않는다.
"""

from __future__ import annotations

import base64
from collections.abc import Callable
from pathlib import Path

import checkpoints
import engine
import eval_tts
import failure_router
import gate_check
import registry
from engine import Engine, EngineError
from failure_router import P1_BASE_REPRO, P2_CKPT_PREVIEW
from quality_gate_cli import analyze_wav
from registry import Project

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
