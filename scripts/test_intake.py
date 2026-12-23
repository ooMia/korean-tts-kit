#!/usr/bin/env python3
"""intake.py 의 테스트. 녹음은 모두 코드로 만든 신호이고 실제 목소리는 쓰지 않는다."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import unittest

import intake
import registry
from eval_tts import DEFAULT_SENTENCES, load_sentences
from fakes import write
from fixtures import ProjectTest
from generate_bad_examples import synth_voice, write_mono16_wav

RATE = 16000


class IntakeTest(ProjectTest):
    @classmethod
    def setUpClass(cls) -> None:
        cls.voice = synth_voice(RATE, 3.5)

    def setUp(self) -> None:
        super().setUp()
        self.recorded = 0

    def record(self, batch: str, prompt: str, *, clipped: bool = False, **row) -> None:
        """수집함에 녹음 하나를 넣는다. 형식은 녹음기가 내보내는 것과 같다."""
        folder = self.project.data / "inbox" / batch
        name = f"read_{prompt}_take{row.get('take', 1):02d}.wav"
        self.recorded += 1  # 첫 샘플을 달리해 파일마다 체크섬이 다르게 한다
        samples = [self.recorded / 32768, *self.voice[1:]]
        write_mono16_wav(folder / name, [s * 20 for s in samples] if clipped else samples, RATE)
        self.write_row(batch, {"prompt_id": prompt, "take": 1, "audio": name, "text": f"{prompt} 번째 문장입니다.", **row})

    def write_row(self, batch: str, row: dict) -> None:
        base = {"speaker": "speaker1", "license": "CC0-1.0", "status": "accepted", "accepted": True}
        path = self.project.data / "inbox" / batch / "recordings.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as file:
            file.write(json.dumps({**base, **row}, ensure_ascii=False) + "\n")

    def promote(self) -> tuple[dict, str]:
        """(마지막 스냅샷의 번들, 화면에 나온 글)"""
        code, out = self.run_cli(intake)
        self.assertEqual(code, 0, out)
        return intake.verify_snapshot(intake.snapshots(self.project)[-1]), out


class GateTests(IntakeTest):
    def test_only_recordings_that_pass_every_check_are_promoted(self) -> None:
        # given
        self.record("b1", "p0001")
        self.record("b1", "p0002", clipped=True)
        self.record("b1", "p0003", license="CC-BY-NC-4.0")
        self.record("b1", "p0004", accepted=False, status="rejected")
        self.record("b1", "p0005", speaker="guest")
        self.record("b1", "p0006", text=load_sentences(DEFAULT_SENTENCES)["s01"]["text"])
        self.record("b1", "p0007", text="구분자가 | 들어간 문장입니다.")
        self.write_row("feedback", {"text": "이 문장을 이상하게 읽어요."})
        self.write_row("feedback", {"prompt_id": "p0009", "audio": "none.wav", "text": "파일이 없는 행입니다."})
        # when
        bundle, out = self.promote()
        # then
        self.assertEqual([a["prompt_id"] for a in bundle["artifacts"]], ["p0001"])
        report = json.loads((intake.snapshots(self.project)[-1] / "intake_report.json").read_text(encoding="utf-8"))
        reasons = {item["where"]: item["reason"] for item in report["held"]}
        for where, word in {
            "b1/recordings.jsonl:2": "클리핑",
            "b1/recordings.jsonl:3": "NC",
            "b1/recordings.jsonl:4": "녹음할 때",
            "b1/recordings.jsonl:5": "화자",
            "b1/recordings.jsonl:6": "평가",
            "b1/recordings.jsonl:7": "|",
            "feedback/recordings.jsonl:1": "음성",
            "feedback/recordings.jsonl:2": "none.wav",
        }.items():
            with self.subTest(where=where):
                self.assertIn(word, reasons[where])
                self.assertIn(where, out)
        self.assertEqual(len(reasons), 8)
        self.assertEqual(len(list((self.project.data / "inbox").rglob("*.wav"))), 7)

    def test_a_broken_manifest_stops_with_its_line(self) -> None:
        write(self.project.data / "inbox/b1/recordings.jsonl", "{broken\n")
        code, out = self.run_cli(intake)
        self.assertEqual(code, 2)
        self.assertIn("recordings.jsonl:1", out)


class SnapshotTests(IntakeTest):
    def test_a_snapshot_is_sealed_with_checksums(self) -> None:
        # given
        self.record("b1", "p0001")
        bundle, _ = self.promote()
        folder = intake.snapshots(self.project)[-1]
        wav = folder / bundle["artifacts"][0]["path"]
        self.assertEqual(bundle["artifacts"][0]["sha256"], registry.sha256(wav))
        # when / then
        wav.chmod(0o644)
        with open(wav, "ab") as file:
            file.write(b"\0")
        with self.assertRaisesRegex(registry.Rejected, wav.name):
            intake.verify_snapshot(folder)

    def test_a_file_added_to_a_snapshot_is_noticed(self) -> None:
        self.record("b1", "p0001")
        self.promote()
        folder = intake.snapshots(self.project)[-1]
        write(folder / "wavs/extra.wav", "x")
        with self.assertRaisesRegex(registry.Rejected, "extra.wav"):
            intake.verify_snapshot(folder)

    def test_the_studio_accepts_the_bundle(self) -> None:
        # given
        for i in range(6):
            self.record("b1", f"p{i:04d}")
        self.promote()
        bundle = intake.snapshots(self.project)[-1] / intake.BUNDLE
        # when
        studio = registry.ROOT / "studio/scripts/bundle_cli.py"
        checked = subprocess.run([sys.executable, studio, "validate", "--bundle", bundle], capture_output=True, encoding="utf-8")
        # then
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)

    def test_nothing_new_makes_no_snapshot(self) -> None:
        self.record("b1", "p0001")
        self.promote()
        _, out = self.promote()
        self.assertEqual(len(intake.snapshots(self.project)), 1)
        self.assertIn("새로", out)

    def test_a_new_snapshot_keeps_the_earlier_recordings_as_they_were(self) -> None:
        # given
        for i in range(8):
            self.record("b1", f"p{i:04d}")
        first, _ = self.promote()
        # when
        self.record("b2", "p0100")
        second, _ = self.promote()
        # then
        self.assertEqual(second["artifacts"][:8], first["artifacts"])
        self.assertEqual(len(second["artifacts"]), 9)
        self.assertEqual(len(intake.snapshots(self.project)), 2)

    def test_the_tenth_snapshot_of_a_day_is_newer_than_the_second(self) -> None:
        for name in ("dataset-v20261223", "dataset-v20261223-10", "dataset-v20261223-2", "dataset-v20261222-3"):
            (self.project.data / "approved" / name).mkdir(parents=True)
        self.assertEqual(
            [p.name for p in intake.snapshots(self.project)],
            ["dataset-v20261222-3", "dataset-v20261223", "dataset-v20261223-2", "dataset-v20261223-10"],
        )

    def test_a_new_snapshot_never_reuses_a_name(self) -> None:
        # given: 같은 날 셋을 만들고 가운데 것을 지웠다
        for i in range(3):
            self.record("b1", f"p{i:04d}")
            self.promote()
        shutil.rmtree(intake.snapshots(self.project)[1])
        # when
        self.record("b1", "p0009")
        self.promote()
        # then
        self.assertEqual([p.name[len("dataset-v20261223") :] for p in intake.snapshots(self.project)], ["", "-3", "-4"])

    def test_another_sentence_with_the_same_number_gets_its_own_number(self) -> None:
        # given: 대본을 새로 만들면 번호가 다시 p0001 부터 시작한다
        self.record("b1", "p0001", text="처음 대본의 첫 문장입니다.")
        self.record("b2", "p0001", text="새 대본의 첫 문장입니다.")
        self.record("b3", "p0001", text="처음 대본의 첫 문장입니다.")
        # when
        bundle, _ = self.promote()
        # then
        a, b, retake = bundle["artifacts"]
        self.assertNotEqual(a["prompt_id"], b["prompt_id"])
        self.assertEqual((retake["prompt_id"], a["take"], retake["take"]), (a["prompt_id"], 1, 2))
        self.assertEqual({p["prompt_id"]: p["text"] for p in bundle["prompts"]}[b["prompt_id"]], "새 대본의 첫 문장입니다.")

    def test_a_dropped_recording_leaves_the_next_snapshot(self) -> None:
        # given
        self.record("b1", "p0001")
        self.record("b1", "p0002")
        first, _ = self.promote()
        # when
        write(self.project.data / "approved/dropped.txt", f"# 잡음\n{first['artifacts'][0]['sha256'][:12]}\n")
        second, _ = self.promote()
        # then
        self.assertEqual([a["prompt_id"] for a in second["artifacts"]], ["p0002"])
        self.assertEqual([p["prompt_id"] for p in second["prompts"]], ["p0002"])

    def test_dry_run_only_reports(self) -> None:
        self.record("b1", "p0001")
        code, out = self.run_cli(intake, "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn("1", out)
        self.assertFalse((self.project.data / "approved").exists())


class SplitTests(IntakeTest):
    overrides = {"intake": {"val_ratio": 0.5}}

    def splits(self, bundle: dict) -> dict[str, set[str]]:
        found: dict[str, set[str]] = {}
        for item in bundle["artifacts"]:
            found.setdefault(item["group_id"], set()).add(item["split"])
        return found

    def test_recordings_of_one_group_stay_on_one_side(self) -> None:
        # given: 녹음 12개, 묶음 6개
        for i in range(12):
            self.record("b1", f"p{i:04d}", group_id=f"story-{i // 2}")
        # when
        bundle, _ = self.promote()
        # then
        splits = self.splits(bundle)
        self.assertEqual({len(s) for s in splits.values()}, {1})
        self.assertEqual(set().union(*splits.values()), {"train", "val"})
        self.assertEqual(intake.leaks(bundle), [])

    def test_a_new_recording_joins_the_side_its_group_or_sentence_is_on(self) -> None:
        # given
        for i in range(12):
            self.record("b1", f"p{i:04d}")
        first, _ = self.promote()
        side = {a["prompt_id"]: a["split"] for a in first["artifacts"]}
        # when: 같은 문장을 다시 읽었거나 같은 묶음에 속한 녹음
        for i in range(12):
            self.record("b2", f"n{i:04d}", text=f"p{i:04d} 번째 문장입니다")
            self.record("b3", f"m{i:04d}", group_id=f"g-p{i:04d}")
        second, _ = self.promote()
        # then
        for item in second["artifacts"][12:]:
            source = item["group_id"][-4:] if item["prompt_id"][0] == "m" else item["prompt_id"][-4:]
            with self.subTest(item["id"]):
                self.assertEqual(item["split"], side[f"p{source}"])
        self.assertEqual(intake.leaks(second), [])

    def test_a_recording_that_ties_both_sides_together_is_held(self) -> None:
        # given
        for i in range(12):
            self.record("b1", f"p{i:04d}")
        first, _ = self.promote()
        side = {a["split"]: a for a in first["artifacts"]}
        # when: 묶음은 train, 문장은 val 쪽이다
        self.record("b2", "n0001", group_id=side["train"]["group_id"], text=side["val"]["text"])
        self.record("b2", "n0002")
        second, out = self.promote()
        # then
        self.assertEqual([a["prompt_id"] for a in second["artifacts"][12:]], ["n0002"])
        self.assertIn("누수", out)

    def test_a_leak_made_by_hand_is_found(self) -> None:
        for i in range(12):
            self.record("b1", f"p{i:04d}")
        bundle, _ = self.promote()
        train, val = ({a["split"]: a for a in bundle["artifacts"]}[s] for s in ("train", "val"))
        for key in ("group_id", "prompt_id", "text"):
            with self.subTest(key=key):
                original, val[key] = val[key], train[key]
                self.assertEqual(len(intake.leaks(bundle)), 1)
                val[key] = original


if __name__ == "__main__":
    unittest.main()
