#!/usr/bin/env python3
"""숫자·영어 읽기 변환기(korean_reading.py)의 회귀 테스트. 글자 변환만 본다. 소리는 만들지 않는다.

실행:
  python3 -m unittest discover -s engines -p 'test_*.py' -v
"""

from __future__ import annotations

import re
import subprocess
import sys
import time
import unicodedata
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engines.korean_reading import to_spoken  # noqa: E402

SENTENCES = ROOT / "pipeline" / "scripts" / "eval_sentences_ko.tsv"


def rows() -> list[dict]:
    header, *lines = SENTENCES.read_text(encoding="utf-8").splitlines()
    return [dict(zip(header.split("\t"), line.split("\t"))) for line in lines]


class ReadingTest(unittest.TestCase):
    def reads(self, cases: dict[str, str]) -> None:
        for text, spoken in cases.items():
            with self.subTest(text):
                self.assertEqual(to_spoken(text), spoken)

    def keeps(self, *texts: str) -> None:
        self.reads({text: text for text in texts})


class EvalSentenceTests(ReadingTest):
    def test_number_and_english_sentences_match_the_reading_column(self) -> None:
        found = {row["text"]: row["reading"] for row in rows() if row["reading"]}
        self.assertEqual(len(found), 10)
        self.reads(found)

    def test_sentences_without_digits_or_latin_are_not_touched(self) -> None:
        plain = [row["text"] for row in rows() if not row["reading"]]
        self.assertEqual(len(plain), 20)
        self.keeps(*plain)

    def test_the_file_still_exercises_the_converter(self) -> None:
        # text 열을 읽는 대로 고쳐 쓰면 변환기가 틀려도 평가가 알아채지 못한다.
        self.assertTrue(all(re.search(r"[0-9A-Za-z]", row["text"]) for row in rows() if row["reading"]))


class NumberTests(ReadingTest):
    def test_whole_numbers(self) -> None:
        self.reads({
            "0": "영", "10": "십", "11": "십일", "100": "백", "110": "백십", "2026": "이천이십육",
            "10000원": "만 원", "10,000원": "만 원", "111,111원": "십일만 천백십일 원", "100,010,000원": "일억 일만 원",
            "1,234,567원": "백이십삼만 사천오백육십칠 원", "30000개": "삼만 개",
        })

    def test_numbers_already_written_with_korean_scales(self) -> None:
        self.reads({
            "1만 원": "만 원", "1억 원": "일억 원", "3천만 원": "삼천만 원", "1억 2천만 원": "일억 이천만 원",
            "1만2천원": "만 이천 원", "12만 500원": "십이만 오백 원", "3.5만 명": "삼 점 오만 명", "5천 명": "오천 명",
            "3만을 더하면": "삼만을 더하면", "1만원대": "만 원대", "5만큼": "오만큼", "2천여 명이": "이천여 명이", "100여 개": "백여 개", "10여 명": "십여 명",
        })

    def test_decimals_are_read_digit_by_digit(self) -> None:
        self.reads({
            "사과 1.5개": "사과 일 점 오 개", "0.5도": "영 점 오 도", "3.14": "삼 점 일사", "0.05초": "영 점 영오 초",
            "36.5도": "삼십육 점 오 도", "10.0점": "십 점 영 점",
        })

    def test_native_counters(self) -> None:
        self.reads({
            "1개": "한 개", "2명": "두 명", "3마리": "세 마리", "4잔": "네 잔", "20살": "스무 살", "21살": "스물한 살",
            "99개": "아흔아홉 개", "100개": "백 개", "0개": "영 개", "5 개": "다섯 개", "3개월": "삼 개월", "3개국": "삼 개국",
            "3가지로": "세 가지로", "3조각": "세 조각", "책 3권을": "책 세 권을", "2배": "두 배", "20배": "이십 배",
            "2달 뒤": "두 달 뒤", "2달러": "이 달러", "5개입니다": "다섯 개입니다", "3개씩": "세 개씩", "5개요": "다섯 개요",
            "3명께서": "세 명께서", "5개인데요": "다섯 개인데요", "3개라면": "세 개라면", "2명인가요": "두 명인가요", "3정거장": "세 정거장",
        })

    def test_hours_are_native_only_on_the_twelve_hour_clock(self) -> None:
        self.reads({
            "오후 0시": "오후 영 시", "1시": "한 시", "12시": "열두 시", "15시에": "십오 시에", "09시 05분": "아홉 시 오 분",
            "3시간 30분": "세 시간 삼십 분", "3시30분": "세 시 삼십 분", "24시간": "이십사 시간",
            "오후 3:15에": "오후 세 시 십오 분에", "15:00부터": "십오 시부터",
        })

    def test_dates(self) -> None:
        self.reads({
            "6월 10일": "유월 십 일", "10월": "시월", "6월호": "유월호", "90년대": "구십 년대", "2026-12-30": "이천이십육 년 십이 월 삼십 일",
            "2026.06.01": "이천이십육 년 유월 일 일", "2026. 12. 30.": "이천이십육 년 십이 월 삼십 일",
        })

    def test_order_and_labels(self) -> None:
        self.reads({
            "1번째": "첫 번째", "2번째": "두 번째", "11번째": "열한 번째", "100번째": "백 번째",
            "1번 문제": "일 번 문제", "3번을 누르세요": "삼 번을 누르세요", "3번 반복": "세 번 반복", "2번씩": "두 번씩",
            "제3장": "제삼 장", "제2회": "제이 회", "3층": "삼 층", "3대 2": "삼 대 이", "제1조 2항": "제일조 이 항",
            "버스 5대를": "버스 다섯 대를", "서버 3대 중 1대가": "서버 세 대 중 한 대가", "버스 3대.": "버스 세 대.",
        })

    def test_labels_and_counts_sound_the_same_from_a_hundred(self) -> None:
        # 99 까지만 하나, 둘로 세므로 그보다 크면 뜻을 몰라도 읽는 법이 하나다
        self.reads({
            "120번 버스": "백이십 번 버스", "100번": "백 번", "100대 기업": "백 대 기업", "1백만 대": "백만 대", "101편": "백일 편",
        })

    def test_symbols_and_latin_units(self) -> None:
        self.reads({
            "50%": "오십 퍼센트", "1.5%로": "일 점 오 퍼센트로", "3%p": "삼 퍼센트포인트", "25℃": "이십오 도",
            "5kg": "오 킬로그램", "1.5 km": "일 점 오 킬로미터", "16GB": "십육 기가바이트", "3㎏": "삼 킬로그램", "-3도": "마이너스 삼 도",
            "$5": "오 달러", "₩1,000": "천 원",
        })

    def test_ranges(self) -> None:
        self.reads({
            "3~5개": "세 개에서 다섯 개", "10~20분": "십 분에서 이십 분", "3–10초": "삼 초에서 십 초", "3~5": "삼에서 오", "1.5~2배": "일 점 오 배에서 두 배",
            "3개~5개": "세 개에서 다섯 개", "₩5,000~₩10,000": "오천 원에서 만 원", "오전 9시~오후 6시": "오전 아홉 시~오후 여섯 시",
        })

    def test_versions_and_phone_numbers(self) -> None:
        self.reads({
            "버전 2.0.1": "버전 이 점 영 점 일", "010-1234-5678": "공일공 일이삼사 오육칠팔",
            "02-123-4567로": "공이 일이삼 사오육칠로",
        })


class EnglishTests(ReadingTest):
    def test_initialisms_are_spelled_out(self) -> None:
        self.reads({
            "CPU": "씨피유", "AI가": "에이아이가", "HTML": "에이치티엠엘", "USB": "유에스비", "B등급": "비등급",
            "A와 B": "에이와 비", "비타민 C": "비타민 씨",
        })

    def test_known_words(self) -> None:
        self.reads({
            "python": "파이썬", "GitHub에": "깃허브에", "JSON": "제이슨", "iPhone 15": "아이폰 십오", "Wi-Fi": "와이파이",
            "Python 3.12": "파이썬 삼 점 일이", "Python API": "파이썬 에이피아이",
        })


class LeftAloneTests(ReadingTest):
    """확신이 없으면 고치지 않는다. 반만 고친 문장도 만들지 않는다."""

    def test_ambiguous_numbers(self) -> None:
        self.keeps(
            "3번", "20대", "5대 은행", "3판", "3편", "3장에서", "3:15", "1/2", "12/25", "3-5", "1,2,3", "1,23", "3·1절", "3.1절",
            "6.25 전쟁", "인증번호 482913", "비밀번호는 1234입니다", "12.30(수)", "26.12.30", "1만 5개", "007", "3도시", "3지점", "3고객", "5인원", "25시", "3+5", ".5", "3x4", "#8", "3~5만 원", "3~5번",
        )

    def test_unknown_english(self) -> None:
        self.keeps(
            "Kubernetes를 쓴다", "NASA", "RUN", "Hello world", "I have 3 apples", "Google Cloud API", "It costs $5 today",
            "up 50% today", "e스포츠", "제II형", "APIs", "NEW",
        )

    def test_codes_addresses_and_file_names(self) -> None:
        self.keeps(
            "https://example.com/a1?b=2", "me@example.com", "main.py", "v2.0", "MP3", "5G", "4K", "EC2", "GPT-4", "COVID-19",
            "192.168.0.1", "100km/h", "data/eval/ref.wav", "각주 [1] 참고.",
        )

    def test_other_text_survives_around_a_conversion(self) -> None:
        self.reads({
            "  줄바꿈\n그리고 3개!  ": "  줄바꿈\n그리고 세 개!  ", "(3개, 5명)": "(세 개, 다섯 명)", "": "",
            "main.py 3개": "main.py 세 개", "Kubernetes 3개": "Kubernetes 세 개",
        })


class PropertyTests(unittest.TestCase):
    TEXTS = [row["text"] for row in rows()] + [
        "3번 문제는 12만 8천 원, 1.5개, B등급", "010-1234-5678 로 3~5분 안에", "iPhone 15 와 5G, 2026.12.30",
        "-3도 50% $5 v2.0.1 3/4 1,2,3 25시", "3" * 40, "1조 2억 3만 4천 5백 60원", "0", "-", "~3", "3~", "3.", "...3", "①②",
    ]

    def test_converting_twice_changes_nothing(self) -> None:
        for text in self.TEXTS:
            with self.subTest(text):
                once = to_spoken(text)
                self.assertEqual(to_spoken(once), once)

    def test_decomposed_hangul_is_read_the_same(self) -> None:
        self.assertEqual(to_spoken(unicodedata.normalize("NFD", "사과 5개를")), "사과 다섯 개를")

    def test_long_input_does_not_stall(self) -> None:
        for piece in ("3이나이나이나이나이나이나이나이나이나이나이나이나이나이나이나이나힣 ", "a b ", "3 a ", "1,", "12만 ", "A-", "3~"):
            with self.subTest(piece):
                started = time.perf_counter()
                to_spoken(piece * (10_000 // len(piece)))
                self.assertLess(time.perf_counter() - started, 3)

    def test_every_small_number_reads_without_error(self) -> None:
        for number in range(10001):
            for unit in ("", "개", "원", "시", "번째"):
                self.assertTrue(to_spoken(f"{number}{unit}"))


class CommandTests(unittest.TestCase):
    def test_the_file_shows_a_reading_without_a_gpu(self) -> None:
        done = subprocess.run(
            [sys.executable, str(ROOT / "engines" / "korean_reading.py"), "12만 8천 원"], capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual((done.returncode, done.stdout), (0, "십이만 팔천 원\n"))


if __name__ == "__main__":
    unittest.main()
