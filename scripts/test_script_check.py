#!/usr/bin/env python3
"""script_check.py 와, 대본을 고친 녹음을 다시 올리는 intake 테스트. 실행: python scripts/test_script_check.py"""

from __future__ import annotations

import json
import types
import unittest
from unittest import mock

import intake
import registry
import script_check
from fakes import make_wav, write
from fixtures import ProjectTest, make_snapshot


class NumberTests(unittest.TestCase):
    def test_numbers_are_read_like_the_scripts(self) -> None:
        for heard, read in (("26도", "이십육도"), ("1,500원", "천오백원"), ("10000명", "만명"), ("2026년", "이천이십육년"),
                            ("110만", "백십만"), ("3억", "삼억"), ("120000", "십이만"), ("0점", "0점")):
            self.assertEqual(script_check.read_numbers(heard), read)


class ScriptCheckTests(ProjectTest):
    TEXTS = {"a": "오늘은 날씨가 참 맑고 좋습니다", "b": "내일은 이십육 도까지 오릅니다", "c": "저녁에는 비가 조금 내립니다"}

    def setUp(self) -> None:
        super().setUp()
        self.folder = self.project.data / "inbox" / "studio"
        self.asked = []
        test = self

        class Whisper:
            def __init__(self, *_args, **_kwargs) -> None: ...

            def transcribe(self, path, **_kwargs):
                test.asked.append(path.rsplit("/", 1)[-1])
                return [types.SimpleNamespace(text=test.heard[test.asked[-1][0]])], None

        self.heard = {"a": self.TEXTS["a"], "b": "내일은 26도까지 오릅니다.", "c": "저녁에는 눈이 많이 내립니다"}
        fake = mock.patch.dict("sys.modules", faster_whisper=types.SimpleNamespace(WhisperModel=Whisper))
        fake.start()
        self.addCleanup(fake.stop)
        self.save(self.TEXTS)

    def save(self, texts: dict[str, str], **extra) -> None:
        rows = []
        for number, text in texts.items():
            path = self.folder / f"{number}.wav"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(make_wav(number, seconds=1.0))
            rows.append({"prompt_id": number, "filename": path.name, "text": text, "sha256": registry.sha256(path),
                         "speaker": "speaker1", "license": "CC0-1.0", **extra})
        write(self.folder / "recordings.jsonl", "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))

    def test_only_a_recording_that_differs_is_listed(self) -> None:
        code, out = self.run_cli(script_check)
        self.assertEqual(code, 0, out)
        found = script_check.review(self.project)
        self.assertEqual((found["total"], found["checked"]), (3, 3))
        self.assertEqual([(item["prompt_id"], item["heard"]) for item in found["flagged"]], [("c", self.heard["c"])])
        self.assertGreater(found["flagged"][0]["percent"], script_check.FLAG_PERCENT)

    def test_a_second_run_only_hears_new_recordings(self) -> None:
        self.run_cli(script_check)
        self.heard["d"] = "새로 읽은 문장입니다"
        self.save({**self.TEXTS, "d": "새로 읽은 문장입니다"})
        self.asked.clear()
        self.run_cli(script_check)
        self.assertEqual(self.asked, ["d.wav"])

    def test_a_known_typo_is_listed_before_anything_is_heard(self) -> None:
        self.save({"108_003_1945": "금요일 대구의 낮 최고기온은 이십 육 로 예보됐습니다"})
        flagged = script_check.review(self.project)["flagged"]
        self.assertEqual([(item["prompt_id"], item["percent"]) for item in flagged], [("108_003_1945", None)])
        self.assertIn("도", flagged[0]["note"])
        self.save({"108_003_1945": "금요일 대구의 낮 최고기온은 이십 육 도로 예보됐습니다"})
        self.assertEqual(script_check.review(self.project)["flagged"], [])

    def test_a_model_that_cannot_be_prepared_says_what_to_do(self) -> None:
        with mock.patch.dict("sys.modules", faster_whisper=None):
            code, out = self.run_cli(script_check)
        self.assertEqual(code, 2)
        self.assertIn("faster-whisper", out)

    def test_dry_run_hears_nothing(self) -> None:
        code, out = self.run_cli(script_check, "--dry-run")
        self.assertEqual((code, self.asked), (0, []))
        self.assertIn("3개", out)


class RewriteTests(ProjectTest):
    def correct(self, text: str) -> None:
        wav = self.project.data / "inbox" / "made" / "0.wav"
        row = {"prompt_id": "p0000", "text": text, "speaker": "speaker1", "license": "CC0-1.0", "filename": wav.name,
               "text_edited_at": "2026-12-30T00:00:00Z"}
        write(wav.parent / "recordings.jsonl", json.dumps(row, ensure_ascii=False) + "\n")

    def test_a_corrected_script_makes_a_new_snapshot_with_the_same_split(self) -> None:
        old = make_snapshot(self.project, 3)
        before = intake.verify_snapshot(old)["artifacts"]
        self.correct("고친 학습 문장")
        code, out = self.run_cli(intake)
        self.assertEqual(code, 0, out)
        new = intake.snapshots(self.project)[-1]
        self.assertNotEqual(new, old)
        after = intake.verify_snapshot(new)
        self.assertEqual([item["text"] for item in after["artifacts"]], ["고친 학습 문장", "학습 문장 1", "학습 문장 2"])
        self.assertEqual([item["split"] for item in after["artifacts"]], [item["split"] for item in before])
        self.assertEqual({p["prompt_id"]: p["text"] for p in after["prompts"]}["p0000"], "고친 학습 문장")
        # 이전 스냅샷은 그대로이고, 다시 실행해도 새로 만들지 않는다
        self.assertEqual(intake.verify_snapshot(old)["artifacts"], before)
        self.run_cli(intake)
        self.assertEqual(intake.snapshots(self.project)[-1], new)


if __name__ == "__main__":
    unittest.main()
