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

- 통과해도 서비스는 바뀌지 않는다. 사람이 듣고 승인하는 단계(promote.py approve)가 남는다.
- 음성과 점수는 data/gates/<시각>-<model_id>/ 에 남고, 판정은 그 모델의 manifest.json 에 적힌다.
- 받아쓰기는 CPU 로 하며, 그동안 GPU 는 서비스에 돌려준다.

종료 코드: 0 통과, 1 통과하지 못함, 2 입력 문제, 3 GPU 가 쓰이는 중이라 지금은 못 함
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import math
import shutil
import sys
import time

import engine
import eval_tts
import prepare_eval_set
import registry
from engine import Engine, EngineError
from registry import InputError, Project, Rejected

WARM_UP = "안녕하세요. 목소리를 준비하고 있습니다."


def p95(values: list[float]) -> float:
    return sorted(values)[math.ceil(0.95 * len(values)) - 1]


def conditions(project: Project) -> str:
    limits = project.config["gate"]
    return (
        f"생성 실패·무음·클리핑 0건, CER 증가 {limits['max_cer_increase']}%p 이내, "
        f"RTF {limits['max_rtf']} 이내, p95 {limits['max_p95_sec']}초 이내"
    )


def missing(project: Project) -> list[str]:
    """평가하기 전에 갖춰야 하는데 없는 것."""
    found = []
    if not registry.load_state(project)["prod"]:
        found.append("비교할 prod 모델이 없다: promote.py register <id> --gpt … --sovits … --prod")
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


class Gate:
    """모델 하나의 평가. GPU 를 쓰는 synthesize 와 쓰지 않는 judge 로 나뉜다."""

    def __init__(self, project: Project, model_id: str) -> None:
        self.project = project
        self.model_id = model_id
        self.limits = project.config["gate"]
        self.baseline = registry.load_state(project)["prod"]
        self.sentences = eval_tts.load_sentences(eval_tts.DEFAULT_SENTENCES)
        registry.load_manifest(project, model_id)
        if model_id == self.baseline:
            raise InputError(f"지금 서비스하는 모델이다: {model_id}. 비교할 새 모델을 지정한다.")

    # --- GPU 를 쓰는 부분 ---

    def synthesize(self) -> None:
        for model_id in (self.baseline, self.model_id):
            registry.verify_weights(self.project, model_id)
        self.folder = self.project.data / "gates" / f"{time.strftime('%Y%m%d-%H%M%S')}-{self.model_id}"
        gateway = self.project.config["gateway"]
        speaker = Engine(self.project, self.project.config["engine"]["ports"][0])
        try:
            _, failures = self._read(speaker, self.baseline, gateway["sync_budget_sec"])
            if failures:
                raise Rejected(f"기준 모델이 문장을 다 읽지 못해 비교할 수 없다({self.baseline}). " + " / ".join(failures[:3]))
            # 새 모델은 카나리로 나갔을 때와 같은 시간 안에 답해야 한다
            self.takes, self.failures = self._read(speaker, self.model_id, gateway["canary_timeout_sec"])
        finally:
            speaker.stop()

    def _read(self, speaker: Engine, model_id: str, timeout: float) -> tuple[dict[str, dict], list[str]]:
        """평가 문장을 읽어 저장한다. (문장별 걸린 시간과 소리 길이, 실패 이유)"""
        folder = self.folder / model_id
        folder.mkdir(parents=True)
        takes, failures = {}, []
        what = "준비"
        try:
            speaker.ensure(self.project.weights(model_id))
            # 가중치를 올린 뒤 첫 요청은 유난히 느려서 재지 않는다
            speaker.speak(WARM_UP, self.project.config["gateway"]["sync_budget_sec"])
            for what, sentence in self.sentences.items():
                started = time.monotonic()
                try:
                    wav = speaker.speak(sentence["text"], timeout)
                except EngineError as exc:
                    if exc.kind in ("timeout", "network"):  # 엔진이 멈췄으므로 나머지도 답하지 못한다
                        raise
                    failures.append(f"{what}: {exc}")
                    continue
                elapsed = time.monotonic() - started
                seconds, _, clipped = engine.measure(wav)
                (folder / f"{what}.wav").write_bytes(wav)
                takes[what] = {"elapsed_sec": round(elapsed, 3), "audio_sec": round(seconds, 3)}
                if clipped >= self.limits["clip_run"]:
                    failures.append(f"{what}: 클리핑(최대 진폭에 {clipped}샘플 이어서 붙었다)")
        except EngineError as exc:
            failures.append(f"{what}: {exc}")
        print(f"{model_id}: {len(takes)}/{len(self.sentences)}문장을 읽었다", flush=True)
        return takes, failures

    # --- GPU 를 쓰지 않는 부분 ---

    def judge(self) -> None:
        """조건을 따져 manifest 에 적는다. 통과하지 못하면 Rejected."""
        result = {
            "passed": False,
            "baseline": self.baseline,
            "at": registry.now(),
            "folder": self.folder.relative_to(self.project.root).as_posix(),
            "limits": self.limits,
            "reasons": self.failures,
        }
        if not self.failures:  # 이미 실패했으면 몇 분 걸리는 받아쓰기는 하지 않는다
            result.update(self._measure())
            result["reasons"] = self._exceeded(result)
            result["passed"] = not result["reasons"]
        registry.write_json(self.folder / "gate.json", {**result, "takes": self.takes})
        if result["passed"]:
            self._prepare_listening()
        registry.record_evaluation(self.project, self.model_id, gate=result)
        if not result["passed"]:
            raise Rejected(f"자동 평가를 통과하지 못했다: {self.model_id}\n- " + "\n- ".join(result["reasons"]))
        print(f"자동 평가를 통과했다: {self.model_id}. 서비스는 그대로다.")
        print(f"들어 볼 세트: {self.folder} (eval-ui/index.html 에서 이 폴더와 eval_manifest.json 을 고른다)")

    def _measure(self) -> dict:
        errors = {}
        for model_id in (self.baseline, self.model_id):
            folder = self.folder / model_id
            eval_tts.cmd_transcribe(argparse.Namespace(
                wav_dir=folder, sentences=eval_tts.DEFAULT_SENTENCES, model=self.limits["asr_model"], device="cpu",
            ))
            heard = eval_tts.load_heard(folder)
            errors[model_id] = [eval_tts.score(sentence, heard[pid]) for pid, sentence in self.sentences.items()]
        before, after = errors[self.baseline], errors[self.model_id]
        gap, low, high = eval_tts.difference(before, after)
        elapsed = [take["elapsed_sec"] for take in self.takes.values()]
        audio = [take["audio_sec"] for take in self.takes.values()]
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

    def _exceeded(self, result: dict) -> list[str]:
        cer, limits = result["cer"], self.limits
        print(f"CER {cer['baseline']}% → {cer['candidate']}% (차이의 95% 구간 {cer['interval'][0]:+} ~ {cer['interval'][1]:+}%p)")
        print(f"RTF {result['rtf']}, p95 {result['p95_sec']}초")
        reasons = []
        if cer["difference"] > limits["max_cer_increase"]:
            reasons.append(f"CER 이 {cer['difference']:+}%p 달라졌다(기준 +{limits['max_cer_increase']}%p 이내)")
        if result["rtf"] > limits["max_rtf"]:
            reasons.append(f"RTF 가 {result['rtf']} 이다(기준 {limits['max_rtf']} 이내)")
        if result["p95_sec"] > limits["max_p95_sec"]:
            reasons.append(f"응답 시간 p95 가 {result['p95_sec']}초다(기준 {limits['max_p95_sec']}초 이내)")
        return reasons

    def _prepare_listening(self) -> None:
        """사람 녹음을 옆에 복사하고 eval-ui 가 읽는 매니페스트를 만든다. 시스템 이름은 모델 이름 그대로다."""
        human = self.project.root / self.project.config["voice"]["human"]
        (self.folder / "me").mkdir()
        try:
            adopted = json.loads((human / "adopted.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            adopted = {}
        if not isinstance(adopted, dict):
            adopted = {}
        for pid, wavs in eval_tts.match_wavs(human, list(self.sentences)).items():
            chosen = next((wav for wav in wavs if wav.name == adopted.get(pid)), wavs[-1])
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
