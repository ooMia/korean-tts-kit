#!/usr/bin/env python3
"""새 모델을 지금 서비스하는 모델(prod)과 같은 조건으로 합성해 비교하고, 통과하면 청취 평가 세트를 만든다.

사용 예:
  python scripts/gate_check.py --dry-run              무엇으로 무엇을 재는지만 본다
  python scripts/gate_check.py                        가장 최근에 등록한 staging 모델을 평가한다
  python scripts/gate_check.py ft-20261223-020000 --pause-gateway   서비스를 잠시 내리고 평가한다

두 모델이 같은 참조 음성, 같은 시드로 평가 문장 30개를 읽는다. 통과 조건은 scripts/canary.json 의 gate 에 있다.
  1. 새 모델의 생성 실패·무음·클리핑이 하나도 없다
  2. 받아쓰기 오류율(CER)이 prod 보다 gate.max_cer_increase %p 넘게 나빠지지 않는다
  3. RTF(합성 시간/소리 길이)와 문장별 응답 시간의 p95 가 기준 안이다

선명도·고역·음량·억양 폭은 본인 녹음과 나란히 재서 보여 주기만 하고 통과 조건에는 넣지 않는다(voice_metrics.py).

- 통과해도 서비스는 바뀌지 않는다. 사람이 듣고 승인하는 단계(promote.py approve)가 남는다.
- 음성과 점수는 data/gates/<시각>-<model_id>/ 에 남고, 판정은 그 모델의 manifest.json 에 적힌다.
- 받아쓰기는 CPU 로 하며, 그동안 GPU 는 서비스에 돌려준다.

`gate.json` 은 v2(schema_version 2)다. 실패는 문자열을 다시 읽지 않고 판정하는 자리에서 구조화 코드
(`sentence_failures` · `failure_codes[]`, 계약은 `failure_codes.py`)로 적는다. 게이트가 쓴 참조 음성의
내용 해시(`reference.sha256`)도 함께 남겨, 참조가 바뀐 뒤의 합격 게이트를 `promote.require` 가 거른다.

종료 코드: 0 통과, 1 통과하지 못함, 2 입력 문제, 3 GPU 가 쓰이는 중이라 지금은 못 함
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import math
import shutil
import sys
import time
from pathlib import Path

import attempts
import engine
import eval_tts
import failure_codes
import prepare_eval_set
import pretrained_models
import registry
import voice_metrics
from engine import Engine, EngineError
from registry import InputError, Project, Rejected

WARM_UP = "안녕하세요. 목소리를 준비하고 있습니다."


def p95(values: list[float]) -> float:
    return sorted(values)[math.ceil(0.95 * len(values)) - 1]


def _gateway_stats(project: Project) -> dict | None:
    """게이트웨이 요청 통계(requests.jsonl) 요약. 게이트 때의 참조용."""
    try:
        lines = project.request_log.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    seen: dict[str, list[dict]] = {}
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and isinstance(entry.get("model"), str):
            seen.setdefault(entry["model"], []).append(entry)
    if not seen:
        return None
    summary = {}
    for model, requests in seen.items():
        answered = [r["elapsed_sec"] for r in requests if r.get("ok")]
        summary[model] = {
            "count": len(requests),
            "failed": len(requests) - len(answered),
            "p95_sec": round(p95(answered), 3) if answered else None,
        }
    return summary


def conditions(project: Project) -> str:
    limits = project.config["gate"]
    return (
        f"생성 실패·무음·클리핑 0건, CER 증가 {limits['max_cer_increase']}%p 이내, "
        f"RTF {limits['max_rtf']} 이내, p95 {limits['max_p95_sec']}초 이내"
    )


def reference_snapshot(project: Project) -> dict:
    """게이트가 쓰는 참조 음성의 스냅샷 — 내용 해시(sha256)·대본 해시·포인터 갱신 시각.

    이 값이 gate.json v2 의 `reference` 로 남고, `promote.require` 와 라우터가 지금 참조와 비교한다.
    """
    audio, text = engine.reference(project)
    try:
        relative = audio.resolve().relative_to(project.root.resolve()).as_posix()
    except ValueError:
        relative = str(audio)
    updated_at = None
    pointer = project.data / "eval" / "ref.current.json"
    try:
        data = json.loads(pointer.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if isinstance(data, dict) and data.get("file") == audio.name:
        updated_at = data.get("updated_at")
    digest = registry.sha256(audio)
    return {
        "audio": relative,
        "sha256": digest,
        "sha12": digest[:12],
        "text_sha256": hashlib.sha256(text.strip().encode("utf-8")).hexdigest(),
        "pointer_updated_at": updated_at,
    }


def missing(project: Project) -> list[str]:
    """평가하기 전에 갖춰야 하는데 없는 것."""
    found = []
    if not registry.load_state(project)["prod"]:
        found.append("비교할 prod 모델이 없다: promote.py register base --model-profile standard --prod")
    try:
        engine.reference(project)
    except InputError as exc:
        found.append(str(exc))
    human = project.root / project.config["voice"]["human"]
    ids = list(eval_tts.load_sentences(eval_tts.DEFAULT_SENTENCES))
    if unread := [pid for pid in ids if pid not in eval_tts.match_wavs(human, ids)]:
        found.append(f"평가 문장을 직접 읽은 녹음이 {human} 에 {len(unread)}개 없다: {', '.join(unread[:5])}")
    try:
        import faster_whisper  # noqa: F401
    except ImportError:
        found.append("받아쓰기 도구가 없다: pip install faster-whisper")
    return found


def human_takes(project: Project, ids: list[str]) -> dict[str, Path]:
    """평가 문장마다 반영하기로 고른 본인 녹음."""
    human = project.root / project.config["voice"]["human"]
    try:
        adopted = json.loads((human / "adopted.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        adopted = {}
    if not isinstance(adopted, dict):
        adopted = {}
    return {
        pid: next((wav for wav in wavs if wav.name == adopted.get(pid)), wavs[-1])
        for pid, wavs in eval_tts.match_wavs(human, ids).items()
    }


def load_asr(name: str):
    """받아쓰기 모델. 준비하지 못하면 사용자가 할 일을 함께 알린다."""
    try:
        return eval_tts.load_asr(name, "cpu")
    except eval_tts.InputError as exc:
        raise attempts.Unfinished(
            f"{exc}.", "처음 한 번은 인터넷에서 내려받는다. 인터넷 연결과 디스크 여유를 확인한 뒤 자동 평가를 다시 한다. 학습한 모델은 그대로 있다.",
        ) from exc


class Gate:
    """모델 하나의 평가. GPU 를 쓰는 synthesize 와 쓰지 않는 judge 로 나뉜다."""

    def __init__(self, project: Project, model_id: str) -> None:
        self.project = project
        self.model_id = model_id
        self.limits = project.config["gate"]
        self.baseline = registry.load_state(project)["prod"]
        self.sentences = eval_tts.load_sentences(eval_tts.DEFAULT_SENTENCES)
        manifest = registry.load_manifest(project, model_id)
        self.dataset_version = manifest.get("dataset_version")
        self.model_config = manifest.get("config") if isinstance(manifest.get("config"), dict) else {}
        self.model_profile, self.mode = pretrained_models.identity(self.model_config, self.dataset_version)
        if model_id == self.baseline:
            raise InputError(f"지금 서비스하는 모델이다: {model_id}. 비교할 새 모델을 지정한다.")
        self.folder = None
        self.reference: dict | None = None
        self.reference_end: dict | None = None
        self.takes: dict[str, dict] = {}
        self.baseline_takes: dict[str, dict] = {}
        self.failures: list[str] = []
        self.baseline_failures: list[str] = []
        self.sentence_failures: dict[str, dict] = {}
        self.baseline_sentence_failures: dict[str, dict] = {}
        self.blocker: dict | None = None
        self.blocker_message: str | None = None
        self.attempt: attempts.Attempt | None = None

    @contextlib.contextmanager
    def recording(self):
        """평가하는 동안의 진행과 끝나지 못한 이유를 data/evals/ 에 남긴다. synthesize 와 judge 를 모두 감싼다."""
        with attempts.recorded(self.project, self.model_id) as self.attempt:
            yield self

    def _progress(self, phase: str, done: int = 0, total: int = 0) -> None:
        if self.attempt:
            self.attempt.progress(phase, done, total)

    # --- GPU 를 쓰는 부분 ---

    def synthesize(self) -> None:
        self.folder = self.project.data / "gates" / f"{time.strftime('%Y%m%d-%H%M%S')}-{self.model_id}"
        self.reference = reference_snapshot(self.project)
        for model_id in (self.baseline, self.model_id):
            try:
                registry.verify_weights(self.project, model_id)
            except Rejected as exc:
                self.blocker = {"code": "WEIGHTS_CHANGED", "detail": {"model_id": model_id, "message": str(exc)}}
                self.blocker_message = str(exc)
                return
        gateway = self.project.config["gateway"]
        speaker = Engine(self.project, self.project.config["engine"]["ports"][0], model_profile=self.model_profile)
        try:
            self.baseline_takes, self.baseline_failures, self.baseline_sentence_failures = self._read(
                speaker, self.baseline, gateway["sync_budget_sec"]
            )
            if self.baseline_failures:
                self.blocker = {
                    "code": "BASELINE_UNREADABLE",
                    "detail": {
                        "baseline_model": self.baseline,
                        "failures_count": len(self.baseline_failures),
                        "first_failures": [
                            {"sentence": record.get("sentence"), "code": record.get("code"), "detail": record.get("detail")}
                            for record in self.baseline_sentence_failures.values()
                        ],
                    },
                }
                self.blocker_message = (
                    f"기준 모델이 문장을 다 읽지 못해 비교할 수 없다({self.baseline}). "
                    + " / ".join(self.baseline_failures[:3])
                )
                return
            # 새 모델은 카나리로 나갔을 때와 같은 시간 안에 답해야 한다
            self.takes, self.failures, self.sentence_failures = self._read(
                speaker, self.model_id, gateway["canary_timeout_sec"]
            )
        finally:
            speaker.stop()

    def _record(self, sentence: str | None, exc: EngineError) -> dict:
        detail = dict(exc.evidence or {})
        if not detail.get("engine_kind"):
            detail["engine_kind"] = {
                "timeout": "timeout", "network": "network", "http": "http", "audio": "audio_unreadable",
            }.get(exc.kind, exc.kind)
        code = exc.code or "ENGINE_ERROR"
        if code != "SILENT_OUTPUT":
            detail.setdefault("message_excerpt", str(exc)[:200])
        return {"sentence": sentence, "code": code, "detail": detail}

    def _read(self, speaker: Engine, model_id: str, timeout: float) -> tuple[dict[str, dict], list[str], dict[str, dict]]:
        """평가 문장을 읽어 저장한다. (문장별 걸린 시간과 소리 길이, 실패 이유, 구조화 실패 레코드)"""
        folder = self.folder / model_id
        folder.mkdir(parents=True, exist_ok=True)
        takes: dict[str, dict] = {}
        failures: list[str] = []
        records: dict[str, dict] = {}
        what = "준비"
        before = 0 if model_id == self.baseline else len(self.sentences)
        self._progress("speak", before, 2 * len(self.sentences))
        try:
            speaker.ensure(self.project.weights(model_id))
            # 가중치를 올린 뒤 첫 요청은 유난히 느려서 재지 않는다
            speaker.speak(WARM_UP, self.project.config["gateway"]["sync_budget_sec"])
            for number, (what, sentence) in enumerate(self.sentences.items()):
                if number % 5 == 0:
                    self._progress("speak", before + number, 2 * len(self.sentences))
                started = time.monotonic()
                try:
                    wav = speaker.speak(sentence["text"], timeout)
                except EngineError as exc:
                    if exc.kind in ("timeout", "network"):  # 엔진이 멈췄으므로 나머지도 답하지 못한다
                        raise
                    failures.append(f"{what}: {exc}")
                    records[what] = self._record(what, exc)
                    continue
                elapsed = time.monotonic() - started
                seconds, _, clipped = engine.measure(wav)
                (folder / f"{what}.wav").write_bytes(wav)
                takes[what] = {"elapsed_sec": round(elapsed, 3), "audio_sec": round(seconds, 3)}
                if clipped >= self.limits["clip_run"]:
                    failures.append(f"{what}: 클리핑(최대 진폭에 {clipped}샘플 이어서 붙었다)")
                    records[what] = {
                        "sentence": what, "code": "CLIPPING",
                        "detail": {"run_samples": clipped, "clip_run": self.limits["clip_run"], "source": "gate",
                                   "threshold": "abs >= 32767 연속"},
                    }
        except EngineError as exc:
            failures.append(f"{what}: {exc}")
            records[what] = self._record(what if what != "준비" else None, exc)
        print(f"{model_id}: {len(takes)}/{len(self.sentences)}문장을 읽었다", flush=True)
        return takes, failures, records

    # --- GPU 를 쓰지 않는 부분 ---

    def _summary(self) -> dict:
        """schema_version 2 gate.json 의 틀. 나머지 키는 judge 가 채운다."""
        return {
            "schema_version": failure_codes.SCHEMA_VERSION,
            "model_id": self.model_id,
            "passed": False,
            "baseline": self.baseline,
            "at": registry.now(),
            "folder": self.folder.relative_to(self.project.root).as_posix(),
            "limits": self.limits,
            "reference": self.reference,
            "reference_end": self.reference_end,
            "dataset_version": self.dataset_version,
            "model_profile": self.model_profile,
            "mode": self.mode,
            "reasons": [],
            "takes": self.takes,
            "baseline_takes": self.baseline_takes,
            "sentence_failures": {
                pid: {"code": record["code"], "detail": record["detail"]}
                for pid, record in self.sentence_failures.items()
            },
            "metrics_evaluated": {"cer": False, "rtf": False, "p95": False, "clarity": False, "bandwidth": False, "loudness": False},
            "measurements": {
                "candidate": {
                    "sentences_ok": len(self.takes),
                    "sentences_failed": len(self.sentences) - len(self.takes),
                    "clarity_db_median": None, "high_ratio_db_median": None, "active_rms_dbfs_median": None,
                    "pitch_range_st_median": None,
                },
                "baseline": {
                    "sentences_ok": len(self.baseline_takes),
                    "sentences_failed": len(self.sentences) - len(self.baseline_takes),
                    "clarity_db_median": None, "high_ratio_db_median": None, "active_rms_dbfs_median": None,
                    "pitch_range_st_median": None,
                },
            },
            "failure_codes": [],
        }

    def _context(self, result: dict, records: list[dict]) -> dict:
        return {
            "model_id": self.model_id,
            "gate_baseline": self.baseline,
            "dataset_version": self.dataset_version,
            "gate_folder": result["folder"],
            "metrics_evaluated": result["metrics_evaluated"],
            "sentence_order": list(self.sentences),
            "clip_run": self.limits["clip_run"],
        }

    def judge(self) -> None:
        """조건을 따져 manifest 에 적는다. 통과하지 못하면 Rejected."""
        try:
            self.reference_end = reference_snapshot(self.project)
        except InputError:
            self.reference_end = None
        result = self._summary()
        result["reference_end"] = self.reference_end

        if self.blocker is not None:
            result["reasons"] = [self.blocker_message or "자동 평가를 진행할 수 없다"]
            records = [{"sentence": None, "code": self.blocker["code"], "detail": self.blocker["detail"]}]
            result["failure_codes"] = failure_codes.classify_records(records, self._context(result, records))
            registry.write_json(self.folder / "gate.json", result)
            raise attempts.Unfinished(result["reasons"][0], (
                "참조 음성과 기준 모델의 소리를 4. 말하기에서 들어 보고, 참조 음성을 다시 녹음한 뒤 자동 평가를 다시 한다."
                if self.blocker["code"] == "BASELINE_UNREADABLE" else "가중치 파일이 바뀌었으므로 다시 학습한다."
            ))

        extra_records: list[dict] = []
        self._progress("judge")
        if not self.failures:  # 이미 실패했으면 몇 분 걸리는 받아쓰기는 하지 않는다
            measured = self._measure()
            result.update(measured)
            result["metrics_evaluated"].update({"cer": True, "rtf": True, "p95": True})
            self._compare_voices(result)
            reasons, exceeded_records = self._exceeded_records(result)
            result["reasons"] = reasons
            extra_records.extend(exceeded_records)
        else:
            result["reasons"] = list(self.failures)
        if (
            self.reference
            and self.reference_end
            and self.reference.get("sha256") != self.reference_end.get("sha256")
        ):
            extra_records.append({
                "sentence": None, "code": "REF_STALE",
                "detail": {"gate_ref": self.reference, "current_ref": self.reference_end, "changed_during_gate": True},
            })
        records = list(self.sentence_failures.values()) + extra_records
        result["failure_codes"] = failure_codes.classify_records(records, self._context(result, records))
        result["passed"] = not result["reasons"]
        registry.write_json(self.folder / "gate.json", result)
        summary = {key: value for key, value in result.items() if key not in ("takes", "baseline_takes")}
        if result["passed"]:
            self._prepare_listening()
        registry.record_evaluation(self.project, self.model_id, gate=summary)
        if self.attempt:
            self.attempt.judged = True
        if not result["passed"]:
            raise Rejected(f"자동 평가를 통과하지 못했다: {self.model_id}\n- " + "\n- ".join(result["reasons"]))
        print(f"자동 평가를 통과했다: {self.model_id}. 서비스는 그대로다.")
        print(f"들어 볼 세트: {self.folder.relative_to(self.project.root).as_posix()} (eval-ui/index.html 에서 이 폴더와 eval_manifest.json 을 고른다)")

    def _measure(self) -> dict:
        errors = {}
        heard = {}
        total = 2 * len(self.sentences)
        self._progress("transcribe", 0, total)
        asr = load_asr(self.limits["asr_model"])
        for before, model_id in ((0, self.baseline), (len(self.sentences), self.model_id)):
            folder = self.folder / model_id
            eval_tts.cmd_transcribe(
                argparse.Namespace(wav_dir=folder, sentences=eval_tts.DEFAULT_SENTENCES, model=self.limits["asr_model"], device="cpu"),
                asr, lambda done, _total, before=before: self._progress("transcribe", before + done, total),
            )
            heard[model_id] = eval_tts.load_heard(folder)
            errors[model_id] = [eval_tts.score(sentence, heard[model_id][pid]) for pid, sentence in self.sentences.items()]
        before, after = errors[self.baseline], errors[self.model_id]
        gap, low, high = eval_tts.difference(before, after)
        elapsed = [take["elapsed_sec"] for take in self.takes.values()]
        audio = [take["audio_sec"] for take in self.takes.values()]
        self._error_rows = [
            {
                "pid": pid,
                "errors": after[index][0],
                "baseline_errors": before[index][0],
                "letters": after[index][1],
                "heard": heard[self.model_id].get(pid, ""),
            }
            for index, pid in enumerate(self.sentences)
        ]
        return {
            "cer": {
                "baseline": round(eval_tts.cer(before), 2),
                "candidate": round(eval_tts.cer(after), 2),
                "difference": round(gap, 2),
                "interval": [round(low, 2), round(high, 2)],
            },
            "rtf": round(sum(elapsed) / sum(audio), 3),
            "p95_sec": p95(elapsed),
        }

    def _compare_voices(self, result: dict) -> None:
        """본인 녹음, 기준 모델, 새 모델의 선명도와 억양 폭을 적는다. 합격 여부는 바꾸지 않는다."""
        human = {pid: voice_metrics.measure(path) for pid, path in human_takes(self.project, list(self.sentences)).items()}
        baseline, candidate = (
            {pid: voice_metrics.measure(self.folder / model_id / f"{pid}.wav") for pid in self.sentences}
            for model_id in (self.baseline, self.model_id)
        )
        rows = voice_metrics.compare(human, baseline, candidate)
        result["voice"] = {"rows": rows, "reading": voice_metrics.reading(rows)}
        for row in rows:
            for who in ("baseline", "candidate"):
                result["measurements"][who][f"{row['metric']}_median"] = row[who]
        measured = {row["metric"]: row["sentences"] > 0 for row in rows}
        result["metrics_evaluated"].update(
            clarity=measured["clarity_db"], bandwidth=measured["high_ratio_db"], loudness=measured["active_rms_dbfs"],
        )

    def _exceeded(self, result: dict) -> list[str]:
        reasons, _ = self._exceeded_records(result)
        return reasons

    def _exceeded_records(self, result: dict) -> tuple[list[str], list[dict]]:
        cer, limits = result["cer"], self.limits
        print(f"CER {cer['baseline']}% → {cer['candidate']}% (차이의 95% 구간 {cer['interval'][0]:+} ~ {cer['interval'][1]:+}%p)")
        print(f"RTF {result['rtf']}, p95 {result['p95_sec']}초")
        reasons: list[str] = []
        records: list[dict] = []
        if cer["difference"] > limits["max_cer_increase"]:
            reasons.append(f"CER 이 {cer['difference']:+}%p 달라졌다(기준 +{limits['max_cer_increase']}%p 이내)")
            worst = sorted(self._error_rows, key=lambda row: (-row["errors"], row["pid"]))[:3]
            records.append({
                "sentence": None, "code": "CER_REGRESSION",
                "detail": {
                    "cer_baseline": cer["baseline"], "cer_candidate": cer["candidate"],
                    "difference": cer["difference"], "interval": cer["interval"],
                    "limit_pct_point": limits["max_cer_increase"],
                    "worst_sentences": [
                        {"pid": row["pid"], "errors": row["errors"], "letters": row["letters"], "heard": row["heard"]}
                        for row in worst
                    ],
                },
            })
        elapsed = [take["elapsed_sec"] for take in self.takes.values()]
        audio = [take["audio_sec"] for take in self.takes.values()]
        if result["rtf"] > limits["max_rtf"]:
            reasons.append(f"RTF 가 {result['rtf']} 이다(기준 {limits['max_rtf']} 이내)")
            records.append({
                "sentence": None, "code": "RTF_HIGH",
                "detail": {
                    "rtf": result["rtf"], "limit": limits["max_rtf"],
                    "total_elapsed_sec": round(sum(elapsed), 3), "total_audio_sec": round(sum(audio), 3),
                    "n": len(elapsed),
                },
            })
        if result["p95_sec"] > limits["max_p95_sec"]:
            reasons.append(f"응답 시간 p95 가 {result['p95_sec']}초다(기준 {limits['max_p95_sec']}초 이내)")
            slowest = sorted(
                (
                    {"pid": pid, "elapsed_sec": take["elapsed_sec"], "audio_sec": take["audio_sec"]}
                    for pid, take in self.takes.items()
                ),
                key=lambda row: (-row["elapsed_sec"], row["pid"]),
            )[:3]
            guarded = _gateway_stats(self.project)
            records.append({
                "sentence": None, "code": "LATENCY_P95",
                "detail": {
                    "p95_sec": result["p95_sec"], "limit_sec": limits["max_p95_sec"],
                    "n": len(elapsed), "p95_index": math.ceil(0.95 * len(elapsed)) - 1 if elapsed else None,
                    "rtf": result["rtf"], "slowest": slowest,
                    "gateway": guarded,
                },
            })
        return reasons, records

    def _prepare_listening(self) -> None:
        """사람 녹음을 옆에 복사하고 eval-ui 가 읽는 매니페스트를 만든다. 시스템 이름은 모델 이름 그대로다."""
        (self.folder / "me").mkdir()
        for pid, chosen in human_takes(self.project, list(self.sentences)).items():
            shutil.copyfile(chosen, self.folder / "me" / f"{pid}.wav")
        systems = [f"--system={name}={self.folder / name}" for name in ("me", self.baseline, self.model_id)]
        with contextlib.redirect_stdout(io.StringIO()) as said:
            code = prepare_eval_set.main(
                [*systems, f"--sentences={eval_tts.DEFAULT_SENTENCES}", f"--out={self.folder / 'eval_manifest.json'}"]
            )
        if code:
            raise Rejected(f"청취 평가 세트를 만들지 못했다: {said.getvalue()}")


def newest_staging(project: Project) -> str:
    waiting = [m["model_id"] for m in registry.manifests(project) if m["status"] == "staging"]
    if not waiting:
        raise InputError("평가를 기다리는 staging 모델이 없다. 먼저 retrain_job.py 로 학습하거나 모델 이름을 지정한다.")
    return waiting[-1]


def check(project: Project, args: argparse.Namespace) -> None:
    gate = Gate(project, args.model_id or newest_staging(project))
    problems = missing(project)
    if args.dry_run:
        print(f"비교  {gate.baseline or '(prod 없음)'} → {gate.model_id}, 문장 {len(gate.sentences)}개")
        print(f"조건  {conditions(project)}")
        for problem in problems:
            print(f"아직 없는 것: {problem}")
        return
    if problems:
        raise InputError("\n".join(problems))
    with gate.recording():
        with engine.gpu(project, pause=args.pause_gateway):
            gate.synthesize()
        gate.judge()


def main(argv: list[str] | None = None) -> int:
    parser = registry.make_parser(__doc__)
    parser.add_argument("model_id", nargs="?", help="평가할 모델 (기본: 가장 최근에 등록한 staging)")
    parser.add_argument("--pause-gateway", action="store_true", help="게이트웨이가 GPU 를 쓰고 있으면 잠시 내리고 평가한다")
    return registry.run(check, parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
