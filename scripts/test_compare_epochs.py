#!/usr/bin/env python3
"""말투 에포크 비교가 나쁜 에포크를 거르고, 남은 것만 다른 문장으로 다시 확인하는지 본다."""

from __future__ import annotations

import json
import unittest
from unittest import mock

import checkpoints
import compare_epochs
import engine
import registry
from engines.gpt_sovits.training import GptSovitsTrainingBackend
from fakes import make_wav, said, write
from fixtures import ReadyTest
from registry import Lock

RUN = "ft-20260101-000000"


class CompareTest(ReadyTest):
    styles = {1: "mumble", 5: None, 10: None, 15: "repeat"}

    def setUp(self) -> None:
        super().setUp()
        weights = self.tmp / "trained"
        write(weights / "x_e8_s8.pth", json.dumps({"voice": 201}))
        for epoch, style in self.styles.items():
            write(weights / f"x-e{epoch}.ckpt", json.dumps({"voice": 201, "epoch": epoch, **({"style": style} if style else {})}))
        self.folder = self.project.data / "runs" / RUN
        write(self.folder / "job.json", json.dumps({"model_id": RUN, "status": "registered"}))
        self.index = checkpoints.save(self.project, RUN, weights, dataset_version="dataset-v20260101", every=0, style_every=1,
                                      epochs={"sovits": 8, "gpt": 15})
        self.losses = {}
        patched = mock.patch.object(GptSovitsTrainingBackend, "style_losses", lambda _self, *_args: self.losses)
        patched.start()
        self.addCleanup(patched.stop)

    def compare(self, *args: str) -> tuple[int, str]:
        return self.run_cli(compare_epochs, *args)

    def rows(self) -> dict:
        return {row["epoch"]: row for row in compare_epochs.load(self.project, RUN)["rows"]}


class ComparisonTests(CompareTest):
    def test_bad_epochs_are_dropped_and_the_rest_are_confirmed_on_other_sentences(self) -> None:
        # given
        self.losses = {"base": {"loss": 5.0, "top3": 0.5}, "e5": {"loss": 4.0, "top3": 0.6}}
        service = (self.project.models / "serving.json").read_text(encoding="utf-8")
        # when
        code, out = self.compare("--seeds", "2")
        # then
        self.assertEqual(code, 0, out)
        result, rows = compare_epochs.load(self.project, RUN), self.rows()
        self.assertEqual(list(rows), [None, 1, 5, 10, 15])
        self.assertEqual((result["base_model"], result["voice_epoch"], len(result["seeds"])), ("base", 8, 2))
        self.assertIn("오류율", rows[1]["excluded"])
        self.assertIn("오류율", rows[15]["excluded"])
        self.assertEqual({item["why"] for item in rows[15]["flagged"]}, {"반복 의심"})
        self.assertEqual({item["why"] for item in rows[1]["flagged"]} - {"누락 의심"}, set())
        self.assertGreater(rows[15]["length_ratio"], rows[5]["length_ratio"])
        # then: 고를 때 쓴 문장과 확인할 때 쓴 문장이 겹치지 않고, 합하면 전부다
        halves = result["sentences"]
        self.assertEqual((set(halves["select"]) & set(halves["confirm"]), len(halves["select"]) + len(halves["confirm"])), (set(), 30))
        self.assertEqual(result["suggested"], ["p-s2e8_gpte5", "p-s2e8_gpte10"])
        self.assertIsNone(rows[1]["confirm"])
        self.assertEqual((rows[5]["confirm"]["cer"], rows[5]["token_loss"], rows[10]["token_loss"]), (0.0, 4.0, None))
        self.assertIn("들어 볼 것", out)
        # then: 아무것도 등록하지 않고 서비스도 그대로다
        self.assertEqual([m["model_id"] for m in registry.manifests(self.project)], ["base"])
        self.assertEqual((self.project.models / "serving.json").read_text(encoding="utf-8"), service)
        lock = Lock(self.project, "gpu")
        self.assertTrue(lock.acquire())
        lock.release()

    def test_every_seed_is_used(self) -> None:
        seen, speak = [], engine.Engine.speak

        def spy(speaker, text, timeout, *args, options=None, **kwargs):
            seen.append(options["seed"])
            return speak(speaker, text, timeout, *args, options=options, **kwargs)

        with mock.patch.object(engine.Engine, "speak", spy):
            self.compare("--epochs", "5,10", "--seeds", "3")
        self.assertEqual({seed: seen.count(seed) for seed in set(seen)}, {42: 90, 43: 90, 44: 90})  # (3 + 확인 3) × 15문장
        self.assertEqual(list(self.rows()), [None, 5, 10])

    def test_the_token_loss_is_only_a_reference(self) -> None:
        with mock.patch.object(GptSovitsTrainingBackend, "style_losses", side_effect=RuntimeError(f"종료 코드 1 {self.project.root}/x")):
            code, out = self.compare("--epochs", "5,10", "--seeds", "1")
        self.assertEqual(code, 0, out)
        result = compare_epochs.load(self.project, RUN)
        self.assertIn("재지 못했다", result["loss_note"])
        self.assertNotIn(str(self.project.root), result["loss_note"])
        self.assertEqual(len(result["suggested"]), 2)

    def test_a_dry_run_only_shows_the_amount_of_work(self) -> None:
        code, out = self.compare("--dry-run", "--epochs", "5,10", "--seeds", "1")
        self.assertEqual(code, 0, out)
        self.assertIn("= 45번", out)
        self.assertIsNone(compare_epochs.load(self.project, RUN))
        self.assertFalse((self.folder / "comparison").exists())

    def test_what_cannot_be_compared(self) -> None:
        for args, said_ in ((["--epochs", "3"], "남아 있지 않은 에포크"), (["--epochs", "x"], "쉼표"), (["ghost"], "없는 학습"), (["--seeds", "0"], "1 이상")):
            with self.subTest(args):
                code, out = self.compare(*args)
                self.assertEqual(code, 2, out)
                self.assertIn(said_, out)
        self.index["pairs"] = self.index["pairs"][-1:]
        write(self.folder / "checkpoints" / "index.json", json.dumps(self.index))
        self.assertEqual(self.compare(RUN)[0], 2)
        self.assertEqual(self.compare()[0], 2)

    def test_nothing_is_worth_hearing(self) -> None:
        code, out = self.compare("--epochs", "1,15", "--seeds", "1")
        self.assertEqual(code, 0, out)
        self.assertEqual(compare_epochs.load(self.project, RUN)["suggested"], [])
        self.assertIn("나빠지지 않은 에포크가 없다", out)


class SilentEpochTests(CompareTest):
    styles = {5: "silent", 10: None}

    def test_a_silent_epoch_counts_as_all_wrong(self) -> None:
        code, out = self.compare("--seeds", "1")
        self.assertEqual(code, 0, out)
        self.assertEqual((self.rows()[5]["cer"], self.rows()[5]["length_ratio"], len(self.rows()[5]["flagged"])), (100.0, None, 15))
        self.assertEqual(compare_epochs.load(self.project, RUN)["suggested"], ["p-s2e8_gpte10"])


class RuleTests(unittest.TestCase):
    def test_epochs_are_spread_evenly_and_keep_both_ends(self) -> None:
        self.assertEqual(compare_epochs.spread(list(range(1, 16)), 8), [1, 3, 5, 7, 9, 11, 13, 15])
        self.assertEqual(compare_epochs.spread([5, 10], 8), [5, 10])
        found = compare_epochs.spread(list(range(1, 31)), 8)
        self.assertEqual((found[0], found[-1], len(found)), (1, 30, 8))

    def test_length_against_the_script_and_the_own_recording(self) -> None:
        sentence = {"text": "3시에 만나요", "reading": "세 시에 만나요"}
        check = lambda heard, seconds: compare_epochs.suspicion(sentence, heard, seconds, 2.0)  # noqa: E731
        self.assertIsNone(check("세 시에 만나요", 2.0))
        self.assertIsNone(check("3시에 만나요", 2.4))
        self.assertEqual(check("세 시에 만나요 세 시에 만나요", 2.4), "반복 의심")
        self.assertEqual(check("세 시에 만나요", 3.5), "반복 의심")
        self.assertEqual(check("세 시", 2.0), "누락 의심")
        self.assertEqual(check("세 시에 만나요", 1.0), "누락 의심")
        self.assertEqual(check("", 2.0), "누락 의심")

    def test_the_fake_voice_really_repeats(self) -> None:
        self.assertEqual(said(make_wav("가나" * 2)), "가나가나")


if __name__ == "__main__":
    unittest.main()
