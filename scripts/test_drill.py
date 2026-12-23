#!/usr/bin/env python3
"""drill.py 의 테스트. 훈련이 끝까지 예상대로 되고, 커밋한 기록이 지금 코드의 출력과 같은지 본다."""

from __future__ import annotations

import contextlib
import io
import os
import re
import subprocess
import sys
import unittest
from unittest import mock

import drill
from fakes import SCRIPTS

LOG = SCRIPTS.parent / "docs" / "canary-drill.log"


def without_numbers(text: str) -> list[str]:
    """시각, 걸린 시간, 날짜가 든 이름은 할 때마다 다르다."""
    return re.sub(r"\d+([-:.TZ]*\d+)*", "0", text).splitlines()


@unittest.skipUnless(os.name == "posix", "컨테이너(Linux) 안에서 하는 훈련이다")
class DrillTests(unittest.TestCase):
    def test_everything_goes_as_expected_and_the_committed_log_is_up_to_date(self) -> None:
        self.maxDiff = None
        done = subprocess.run([sys.executable, str(SCRIPTS / "drill.py")], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr)
        self.assertEqual(
            without_numbers(LOG.read_text(encoding="utf-8")), without_numbers(done.stdout),
            "다시 만든다: python scripts/drill.py > docs/canary-drill.log",
        )

    def test_a_command_that_never_ends_is_reported_like_any_other_surprise(self) -> None:
        stuck = subprocess.TimeoutExpired("gate_check.py", 60)
        with mock.patch.object(drill, "first_model", side_effect=stuck), contextlib.redirect_stdout(io.StringIO()) as out:
            code = drill.main([])
        self.assertEqual(code, 1)
        self.assertIn("gate_check.py", out.getvalue())

    def test_help_does_not_start_the_drill(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit):
            drill.main(["--help"])
        self.assertIn("docs/canary-drill.log", out.getvalue())
        self.assertNotIn("[1]", out.getvalue())


if __name__ == "__main__":
    unittest.main()
