#!/usr/bin/env python3
"""학습 한 번이 남긴 말투 에포크들을 같은 조건으로 읽게 해 표 하나로 비교한다. 음색은 마지막 에포크로 고정한다.

사용 예:
  python scripts/compare_epochs.py --dry-run               무엇을 몇 번 읽을지만 본다
  python scripts/compare_epochs.py --pause-gateway         가장 최근 학습의 에포크를 골고루 8개 비교한다
  python scripts/compare_epochs.py ft-20261229-020000 --epochs 1,3,5,8,15 --pause-gateway

순서
  1. 평가 문장의 절반을 시드를 바꿔 가며 읽고 받아쓴다. 학습을 시작한 모델(base)도 함께 읽는다
  2. base 보다 받아쓰기 오류율이 gate.max_cer_increase %p 넘게 나쁘거나, 길이가 이상한 문장이 많은 에포크를 뺀다
  3. 남은 것 가운데 오류율이 낮은 셋만 나머지 절반의 문장으로 다시 확인한다. 고를 때 쓴 문장으로 다시 재면 후하게 나온다

- 숫자는 듣지 않아도 될 에포크를 거르는 데만 쓴다. 억양은 재지 못하므로 남은 것은 사람이 듣고 고른다.
- 길이가 이상한 문장은 본인 녹음과 대본에 견줘 찾는다. 길면 반복, 짧으면 누락을 의심한다.
- 토큰 손실은 평가 문장의 본인 녹음에서 잰 참고값이고, 재지 못해도 비교는 끝까지 한다.
- 모델을 등록하거나 서비스를 바꾸지 않는다. 결과는 data/runs/<실행>/epoch_comparison.json, 소리는 옆의 comparison/ 에 남는다.

종료 코드: 0 비교를 마침, 1 비교하지 못함, 2 입력 문제, 3 GPU 가 쓰이는 중이라 지금은 못 함
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import shutil
import sys
from pathlib import Path

import checkpoints
import engine
import eval_tts
import gate_check
import registry
from engine import Engine, EngineError
from engines.registry import build_training_backend
from prepare_prompts import wav_info
from registry import InputError, Project, Rejected

RESULT = "epoch_comparison.json"
SHOWN = 8  # 고르지 않으면 비교할 에포크 수
SEEDS = 3
SHORTLIST = 3
# 본인 녹음의 길이나 대본의 글자 수에 견준 비율. 재서 정한 값이 아니라 눈에 띄게 다른 것만 잡도록 넉넉히 잡았다
SOUND_RATIO = (0.6, 1.6)
LETTER_RATIO = (0.7, 1.3)
BASE = "base"


def spread(epochs: list[int], count: int) -> list[int]:
    """처음과 마지막을 넣어 골고루 count 개."""
    if len(epochs) <= count:
        return epochs
    return sorted({epochs[round(i * (len(epochs) - 1) / (count - 1))] for i in range(count)})


def newest_run(project: Project) -> str:
    """비교할 말투 에포크를 둘 이상 남긴 가장 최근 학습."""
    for path in sorted((project.data / "runs").glob("*/checkpoints/index.json"), reverse=True):
        run = path.parent.parent.name
        with contextlib.suppress(checkpoints.Broken):
            if len(checkpoints.style_pairs(checkpoints.load(project, run) or {"tracks": {"sovits": [], "gpt": []}, "pairs": []})) > 1:
                return run
    raise InputError("비교할 에포크를 남긴 학습이 없다. 이 버전에서 다시 학습하면 말투 에포크가 모두 남는다.")


def suspicion(sentence: dict, heard: str, seconds: float, own_seconds: float) -> str | None:
    """본인 녹음이나 대본보다 눈에 띄게 길거나 짧으면 그 이유."""
    said = len(eval_tts.letters(heard)) / min(
        (len(eval_tts.letters(text)) for text in (sentence["text"], sentence.get("reading")) if text), key=lambda n: abs(n - len(eval_tts.letters(heard))))
    length = seconds / own_seconds
    if said > LETTER_RATIO[1] or length > SOUND_RATIO[1]:
        return "반복 의심"
    if said < LETTER_RATIO[0] or length < SOUND_RATIO[0]:
        return "누락 의심"
    return None


class Comparison:
    def __init__(self, project: Project, run_id: str | None, epochs: list[int] | None, seeds: int) -> None:
        self.project = project
        self.run_id = run_id or newest_run(project)
        job = project.data / "runs" / self.run_id / "job.json"
        if Path(self.run_id).name != self.run_id or not job.is_file():
            raise InputError(f"없는 학습이다: {self.run_id}")
        self.job = json.loads(job.read_text(encoding="utf-8"))
        self.index = checkpoints.load(project, self.run_id)
        pairs = checkpoints.style_pairs(self.index) if self.index else {}
        if len(pairs) < 2:
            raise InputError(f"비교할 말투 에포크가 둘 이상 남아 있지 않다: {self.run_id}. 이 버전에서 다시 학습하면 모두 남는다.")
        if absent := sorted(set(epochs or ()) - set(pairs)):
            raise InputError(f"남아 있지 않은 에포크다: {', '.join(map(str, absent))}. 있는 것: {', '.join(map(str, pairs))}")
        if seeds < 1:
            raise InputError("--seeds 는 1 이상이어야 한다.")
        self.pairs = {epoch: pairs[epoch] for epoch in (sorted(set(epochs)) if epochs else spread(list(pairs), SHOWN))}
        self.voice_epoch = checkpoints.recorded(self.index, next(iter(pairs.values())))["sovits"]["epoch"]
        self.sentences = eval_tts.load_sentences(eval_tts.DEFAULT_SENTENCES)
        ids = list(self.sentences)
        self.halves = {"select": ids[::2], "confirm": ids[1::2]}  # 같은 범주가 이어져 있으므로 번갈아 나눈다
        self.seeds = [int(project.config["synthesis"].get("seed", 0)) + i for i in range(seeds)]
        self.base = self._base()
        self.folder = project.data / "runs" / self.run_id / "comparison"
        self.failed: dict[tuple[str, int, str], str] = {}

    def _base(self) -> str | None:
        """학습을 시작한 모델. 등록돼 있지 않으면 지금 서비스하는 모델."""
        manifest = self.project.models / str(self.job.get("model_id")) / "manifest.json"
        parent = registry.load_manifest(self.project, self.job["model_id"]).get("parent_model_id") if manifest.is_file() else None
        return parent or registry.load_state(self.project)["prod"]

    def plan(self) -> list[str]:
        systems, seeds, half = len(self.pairs) + 1, len(self.seeds), len(self.halves["select"])
        return [
            f"학습    {self.run_id}, 음색은 {self.voice_epoch} 에포크로 고정",
            f"비교    {self.base} 와 말투 에포크 {', '.join(map(str, self.pairs))}",
            f"읽기    {half}문장 × 시드 {seeds}개 × {systems} = {half * seeds * systems}번, 확인에 많아야 {len(self.halves['confirm']) * seeds * (SHORTLIST + 1)}번 더",
        ]

    # --- 읽고 받아쓰기 ---

    def _place(self, name: str, seed: int) -> Path:
        return self.folder / name / f"seed{seed}"

    def _speak(self, weights: dict[str, tuple[Path, Path]], ids: list[str]) -> None:
        """GPU 를 쓴다. 한 문장의 실패는 적어 두고 넘어간다. 엔진이 멈추면 한 번 다시 켠다."""
        speaker = Engine(self.project, self.project.config["engine"]["ports"][0], model_profile=self.job.get("model_profile"))
        limit = self.project.config["gateway"]["sync_budget_sec"]
        try:
            for number, (name, pair) in enumerate(weights.items(), 1):
                print(f"소리 만들기 {number}/{len(weights)}: {self._label(name)}", flush=True)
                stuck = 0
                speaker.ensure(pair)
                for seed in self.seeds:
                    place = self._place(name, seed)
                    place.mkdir(parents=True, exist_ok=True)
                    for pid in ids:
                        try:
                            wav = speaker.speak(self.sentences[pid]["text"], limit, options={"seed": seed})
                        except EngineError as exc:
                            self.failed[name, seed, pid] = str(exc)
                            if exc.kind in ("timeout", "network"):
                                stuck += 1
                                if stuck > 1:
                                    raise
                                speaker.stop()
                                speaker.ensure(pair)
                            continue
                        (place / f"{pid}.wav").write_bytes(wav)
        except EngineError as exc:
            raise Rejected(f"소리를 만들다 엔진이 멈췄다: {registry.hide_places(str(exc), self.project.root, self.project.sovits_root)}") from exc
        finally:
            speaker.stop()

    def _score(self, asr, name: str, ids: list[str]) -> dict:
        """받아쓰기 오류율과 이상한 문장. 읽지 못한 문장은 모두 틀린 것으로 센다."""
        errors, flagged, ratios = [], [], []
        for seed in self.seeds:
            place = self._place(name, seed)
            heard = {}
            if any(place.glob("*.wav")):
                with contextlib.redirect_stdout(io.StringIO()):
                    eval_tts.cmd_transcribe(argparse.Namespace(wav_dir=place, sentences=eval_tts.DEFAULT_SENTENCES), asr)
                heard = eval_tts.load_heard(place)
            for pid in ids:
                if (name, seed, pid) in self.failed:
                    letters = len(eval_tts.letters(self.sentences[pid]["text"]))
                    errors.append((letters, letters))
                    flagged.append({"sentence": pid, "seed": seed, "why": "읽지 못함"})
                    continue
                errors.append(eval_tts.score(self.sentences[pid], heard[pid]))
                seconds, own = wav_info(place / f"{pid}.wav")[0], self.own[pid]
                ratios.append(seconds / own)
                if why := suspicion(self.sentences[pid], heard[pid], seconds, own):
                    flagged.append({"sentence": pid, "seed": seed, "why": why})
        return {"cer": round(eval_tts.cer(errors), 2), "flagged": flagged,
                "length_ratio": round(sum(ratios) / len(ratios), 2) if ratios else None}

    def _round(self, half: str, names: list[str], pause: bool, before=lambda: None) -> dict[str, dict]:
        weights = {name: self.weights[name] for name in names}
        with engine.gpu(self.project, pause=pause):
            before()
            self._speak(weights, self.halves[half])
        found = {}
        for number, name in enumerate(names, 1):
            print(f"받아쓰기 {number}/{len(names)}: {self._label(name)}", flush=True)
            found[name] = self._score(self.asr, name, self.halves[half])
        return found

    @staticmethod
    def _label(name: str) -> str:
        return "학습 전 모델" if name == BASE else f"말투 {name.removeprefix('e')} 에포크"

    # --- 순서 ---

    def _losses(self) -> dict[str, dict]:
        """참고값이라 실패해도 비교를 멈추지 않는다."""
        folder = self.folder / "tokens"
        folder.mkdir(parents=True)
        print("토큰 손실 재기(참고)", flush=True)
        takes = {pid: (path, self.sentences[pid]["text"]) for pid, path in self.human.items()}
        try:
            backend = build_training_backend()
            found = backend.style_losses(self.project, self.job.get("model_profile"), takes, {name: pair[0] for name, pair in self.weights.items()}, folder)
            self.loss_note = None
            return found
        except (RuntimeError, OSError, ValueError, registry.Stop) as exc:
            self.loss_note = f"토큰 손실은 재지 못했다({registry.hide_places(str(exc), self.project.root, self.project.sovits_root)}). 나머지 비교에는 영향이 없다."
            print(self.loss_note, flush=True)
            return {}

    def _why_out(self, row: dict, base: dict) -> str | None:
        limit = self.project.config["gate"]["max_cer_increase"]
        if row["cer"] - base["cer"] > limit:
            return f"오류율이 학습 전보다 {row['cer'] - base['cer']:.1f}%p 높다(기준 {limit}%p)"
        if len(row["flagged"]) > len(base["flagged"]):
            return f"길이가 이상하거나 읽지 못한 소리가 {len(row['flagged'])}개로 학습 전({len(base['flagged'])}개)보다 많다"
        return None

    def run(self, pause: bool) -> dict:
        shutil.rmtree(self.folder, ignore_errors=True)  # 앞선 비교의 소리가 섞이지 않게 한다
        self.human = gate_check.human_takes(self.project, list(self.sentences))
        self.own = {pid: wav_info(path)[0] for pid, path in self.human.items()}
        registry.verify_weights(self.project, self.base)
        self.weights = {BASE: self.project.weights(self.base)}
        self.weights.update({f"e{epoch}": checkpoints.verify(self.project, self.index, pair) for epoch, pair in self.pairs.items()})
        self.asr = gate_check.load_asr(self.project.config["gate"]["asr_model"])  # 못 하면 GPU 를 쓰기 전에 알린다

        losses: dict[str, dict] = {}
        chosen = self._round("select", list(self.weights), pause, lambda: losses.update(self._losses()))
        rows = []
        for name, measured in chosen.items():
            epoch = None if name == BASE else int(name[1:])
            rows.append({
                "name": name, "epoch": epoch, "pair_id": self.pairs[epoch]["pair_id"] if epoch else None, **measured,
                "token_loss": losses.get(name, {}).get("loss"), "token_top3": losses.get(name, {}).get("top3"),
                "excluded": None if name == BASE else self._why_out(measured, chosen[BASE]), "confirm": None, "suggested": False,
            })
        left = sorted((row for row in rows if row["epoch"] and not row["excluded"]), key=lambda row: (row["cer"], row["epoch"]))[:SHORTLIST]
        if left:
            print(f"확인할 에포크: {', '.join(str(row['epoch']) for row in left)}", flush=True)
            again = self._round("confirm", [BASE, *(row["name"] for row in left)], pause)
            for row in rows:
                if row["name"] in again:
                    row["confirm"] = again[row["name"]]
            for row in left:
                why = self._why_out(row["confirm"], again[BASE])
                row["excluded"], row["suggested"] = (f"다른 문장으로 확인: {why}" if why else None), why is None
        result = {
            "run_id": self.run_id, "created_at": registry.now(), "base_model": self.base, "voice_epoch": self.voice_epoch,
            "seeds": self.seeds, "sentences": self.halves, "max_cer_increase": self.project.config["gate"]["max_cer_increase"],
            "rows": rows, "suggested": [row["pair_id"] for row in left if row["suggested"]], "loss_note": self.loss_note,
            "folder": self.folder.relative_to(self.project.root).as_posix(),
        }
        registry.write_json(self.folder.parent / RESULT, result)
        return result


def load(project: Project, run_id: str) -> dict | None:
    """저장해 둔 비교 결과. 없거나 읽을 수 없으면 None."""
    try:
        found = json.loads((project.data / "runs" / run_id / RESULT).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) and isinstance(found.get("rows"), list) else None


def table(result: dict) -> str:
    lines = [f"{'말투':<8}{'오류율':>8}{'이상한 소리':>10}{'길이 비율':>9}{'토큰 손실':>9}{'확인 오류율':>10}  판단"]
    for row in result["rows"]:
        show = lambda value: "-" if value is None else str(value)  # noqa: E731
        verdict = "비교 기준" if row["epoch"] is None else row["excluded"] or ("들어 볼 것" if row["suggested"] else "더 낮은 것이 있다")
        lines.append(f"{show(row['epoch'] or '학습 전'):<8}{row['cer']:>8}{len(row['flagged']):>10}{show(row['length_ratio']):>9}"
                     f"{show(row['token_loss']):>9}{show((row['confirm'] or {}).get('cer')):>10}  {verdict}")
    return "\n".join(lines)


def compare(project: Project, args: argparse.Namespace) -> None:
    try:
        epochs = [int(text) for text in args.epochs.split(",")] if args.epochs else None
    except ValueError:
        raise InputError("--epochs 는 쉼표로 나눈 숫자여야 한다. 예: 1,3,5") from None
    comparison = Comparison(project, args.run_id, epochs, args.seeds)
    print("\n".join(comparison.plan()), flush=True)
    problems = gate_check.missing(project)
    if args.dry_run:
        for problem in problems:
            print(f"아직 없는 것: {problem}")
        return
    if problems:
        raise InputError("\n".join(problems))
    result = comparison.run(args.pause_gateway)
    print(table(result))
    if result["suggested"]:
        print(f"들어 볼 에포크 {len(result['suggested'])}개를 골랐다. 숫자가 비슷하면 듣고 고른다.")
    else:
        print("학습 전 모델보다 나빠지지 않은 에포크가 없다. 녹음을 늘리거나 다시 녹음하는 쪽을 먼저 본다.")


def main(argv: list[str] | None = None) -> int:
    parser = registry.make_parser(__doc__)
    parser.add_argument("run_id", nargs="?", help="비교할 학습 (기본: 가장 최근)")
    parser.add_argument("--epochs", help=f"비교할 말투 에포크. 예: 1,3,5 (기본: 골고루 {SHOWN}개)")
    parser.add_argument("--seeds", type=int, default=SEEDS, help=f"문장마다 시드를 바꿔 읽는 횟수 (기본 {SEEDS})")
    parser.add_argument("--pause-gateway", action="store_true", help="게이트웨이가 GPU 를 쓰고 있으면 잠시 내리고 비교한다")
    return registry.run(compare, parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
