#!/usr/bin/env python3
"""숫자와 영어를 한국어로 읽는 대로 적는다: "12만 8천 원" → "십이만 팔천 원".

엔진마다 숫자를 다르게, 때로는 틀리게 읽으므로(research/README.md 의 E07, E08) 글이 엔진으로 나가기 직전에
바꾼다. 학습 대본도 읽는 대로 한글로 적으므로(prepare_prompts.py) 학습과 합성의 표기가 같아진다.

- **확신이 없으면 원문을 그대로 둔다.** 읽는 법이 둘 이상이거나("3번", "3:15", "1/2") 모르는 영어는 지금까지처럼
  엔진에 맡긴다. 지우거나 오류를 내지 않는다. 원하는 읽기가 있으면 글에 한글로 적는다.
- 표준 라이브러리만 쓰고 특정 엔진을 모른다. 아래 표에 단위나 낱말을 더해 넓힌다.

GPU 없이 확인하기:
  python engines/korean_reading.py "12만 8천 원"
"""

from __future__ import annotations

import re
import sys
import unicodedata

# --- 표 --------------------------------------------------------------------------------------

DIGITS = "영일이삼사오육칠팔구"
SCALES = {"십": 10, "백": 100, "천": 1000, "만": 10**4, "억": 10**8, "조": 10**12}
NATIVE_ONES = ("", "한", "두", "세", "네", "다섯", "여섯", "일곱", "여덟", "아홉")
NATIVE_TENS = ("", "열", "스물", "서른", "마흔", "쉰", "예순", "일흔", "여든", "아흔")
MONTHS = {6: "유월", 10: "시월"}

# 하나, 둘, 셋으로 세는 단위와 그렇게 세는 가장 큰 수. 넘으면 일, 이, 삼으로 읽는다.
NATIVE_UNITS = {
    **dict.fromkeys(
        ("개", "명", "마리", "살", "잔", "병", "권", "장", "대", "그루", "송이", "켤레", "벌", "채", "척", "자루", "가지", "곳", "군데",
         "달", "사람", "통", "줄", "봉지", "상자", "조각", "그릇", "접시", "컵", "쌍", "끼", "바퀴", "걸음", "모금", "방울", "포기",
         "다발", "묶음", "글자", "팀", "건", "세트", "정거장", "번째"), 99),
    "시": 12, "시간": 20, "배": 19,
}
SINO_UNITS = (
    "년", "월", "일", "분", "초", "원", "도", "점", "층", "호", "호선", "호실", "회", "회차", "차", "위", "등", "등급", "세", "인", "인분", "인용",
    "학년", "학기", "반", "쪽", "페이지", "퍼센트", "프로", "주", "주년", "주일", "주차", "개월", "개국", "개년", "박", "번지", "동", "급",
    "단계", "승", "패", "골", "평", "포인트", "달러", "유로", "엔", "위안", "파운드", "분기", "분의", "일간", "년간", "월호", "차선", "미터",
    "항", "종", "세대", "프레임", "배속", "센티미터", "밀리미터", "킬로미터", "그램", "킬로그램", "킬로", "리터", "인치", "볼트", "와트", "칼로리", "킬로칼로리", "바이트", "메가바이트",
    "기가바이트", "테라바이트", "헤르츠", "데시벨",
)
# 99 까지는 뜻에 따라 읽는 법이 갈린다: 3번(삼 번·세 번), 3판, 3편, 3.1절. 대와 장도 자리에 따라 갈린다(_unit)
AMBIGUOUS_UNITS = ("번", "판", "편", "절")
SYMBOL_UNITS = {
    "%p": "퍼센트포인트", "%": "퍼센트", "℃": "도", "°C": "도", "°": "도", "km": "킬로미터", "cm": "센티미터", "mm": "밀리미터", "m": "미터",
    "kg": "킬로그램", "mg": "밀리그램", "g": "그램", "L": "리터", "l": "리터", "mL": "밀리리터", "ml": "밀리리터", "KB": "킬로바이트",
    "MB": "메가바이트", "GB": "기가바이트", "TB": "테라바이트", "Hz": "헤르츠", "kHz": "킬로헤르츠", "MHz": "메가헤르츠", "GHz": "기가헤르츠",
    "kW": "킬로와트", "W": "와트", "dB": "데시벨", "ms": "밀리초",
    "㎞": "킬로미터", "㎝": "센티미터", "㎜": "밀리미터", "㎏": "킬로그램", "㎡": "제곱미터",
}
CURRENCIES = {"$": "달러", "€": "유로", "£": "파운드", "₩": "원", "￦": "원"}

LETTERS = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", (
    "에이 비 씨 디 이 에프 지 에이치 아이 제이 케이 엘 엠 엔 오 피 큐 알 에스 티 유 브이 더블유 엑스 와이 제트").split()))
WORDS = {
    "ai": "에이아이", "android": "안드로이드", "app": "앱", "apple": "애플", "chatgpt": "챗지피티", "chrome": "크롬", "claude": "클로드",
    "docker": "도커", "email": "이메일", "excel": "엑셀", "git": "깃", "github": "깃허브", "google": "구글", "ipad": "아이패드",
    "iphone": "아이폰", "java": "자바", "javascript": "자바스크립트", "jpeg": "제이펙", "json": "제이슨", "lan": "랜", "led": "엘이디",
    "linux": "리눅스", "macos": "맥오에스", "ok": "오케이", "pin": "핀", "python": "파이썬", "ram": "램", "react": "리액트", "sim": "심",
    "typescript": "타입스크립트", "usb": "유에스비", "vip": "브이아이피", "wi-fi": "와이파이", "wifi": "와이파이", "windows": "윈도우",
    "yaml": "야믈", "youtube": "유튜브",
}
# 대문자로만 적혀 있어도 약어가 아닌 것: 영어 낱말과 로마 숫자
NOT_INITIALISMS = set("AND ARE THE YOU YES ALL OFF OUT NO GO ON UP IN IS IT'S TO OF OR II III IV VI VII VIII IX XI XII".split())

# --- 숫자 읽기 ---------------------------------------------------------------------------------


def sino(number: int) -> str:
    """일, 이, 삼. 128000 → 십이만 팔천. 10000 은 "일만"이 아니라 "만"이다."""
    groups = []
    for scale, name in ((10**12, "조"), (10**8, "억"), (10**4, "만"), (1, "")):
        part, number = divmod(number, scale)
        if not part:
            continue
        said = ""
        for place, unit in ((1000, "천"), (100, "백"), (10, "십"), (1, "")):
            digit, part = divmod(part, place)
            if digit:
                said += ("" if digit == 1 and unit else DIGITS[digit]) + unit
        groups.append(name if said == "일" and name == "만" and not groups else said + name)
    return " ".join(groups) or DIGITS[0]


def native(number: int) -> str:
    """하나, 둘, 셋을 단위 앞에서 읽는 꼴. 21 → 스물한."""
    return "스무" if number == 20 else NATIVE_TENS[number // 10] + NATIVE_ONES[number % 10]


def one_by_one(digits: str, zero: str = "영") -> str:
    return "".join(DIGITS[int(d)] if d != "0" else zero for d in digits)


# --- 문법 --------------------------------------------------------------------------------------

_WHOLE = re.compile(r"[0-9]{1,3}(?:,[0-9]{3})+|0|[1-9][0-9]{0,15}")
_DECIMAL = re.compile(r"([0-9]{1,3}(?:,[0-9]{3})+|0|[1-9][0-9]{0,15})\.([0-9]+)")
_CLOCK = re.compile(r"([01]?[0-9]|2[0-4]):([0-5][0-9])")
_DATE = re.compile(r"((?:19|20)[0-9]{2})([-.])(0?[1-9]|1[0-2])\2(0?[1-9]|[12][0-9]|3[01])")
_PHONE = re.compile(r"(0[0-9]{1,2})-([0-9]{3,4})-([0-9]{4})")
_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,2})(?:\.(?:0|[1-9][0-9]{0,2})){2}")
_SIDES = re.compile(r"([0-9][0-9,.]*)[~〜–]([0-9][0-9,.]*)")
_EVENT = re.compile(r"\s?(?:전쟁|민주화|혁명|운동|광복|사변|절)|\s?\([월화수목금토일]\)")  # 6.25 전쟁, 12.30(수)처럼 날짜인 소수

_JOSA = (r"(?:은|는|이나|이|가|을|를|의|에게|에서|에|도|만큼|만|께서|께|뿐|과|와|으로|로|이랑|랑|까지|부터|보다|처럼|마다|밖에|조차|든|나|라도|라는|라고)")
_COPULA = (r"(?:(?:입니|이에|예요|이었|였|이고|이며|이면|이니|이라|라면|인데|이지|이죠|이야|이다|이네)[가-힣]*"
           r"|인가요?|인지|인|일까요?|일|다|고요?|며|면|지만|지요|죠|네요?|요|야)")
_SUFFIX = r"(?:씩|쯤|경|정도|가량|짜리|간|당|째|이상|이하|미만|초과|전|후|뒤|반|동안|안|내|대)"
TAIL = re.compile(rf"{_SUFFIX}{{0,2}}{_JOSA}{{0,2}}(?:{_COPULA})?")

_HANGUL_UNITS = re.compile("|".join(sorted((*NATIVE_UNITS, *SINO_UNITS, *AMBIGUOUS_UNITS), key=len, reverse=True)))
_SYMBOL = re.compile(
    r"\s?(" + "|".join(map(re.escape, sorted(SYMBOL_UNITS, key=len, reverse=True))) + r")(?![A-Za-z0-9/·²³%^])")
_SCALE = re.compile(r"[십백천]?[만억조]|[십백천]")
_MORE = re.compile(r"\s?([0-9][0-9,]*)")
_COUNTED = re.compile(r"\s?(?:반복|연속|이상|넘|더|정도|모두|했|눌|읽|봤|시도|실패|성공)")
_LABELLED = re.compile(r"(?:을|은|으로|에|의)?\s(?:문제|버튼|출구|문항|항목|버스|선수|트랙|채널|단자|창구|게이트|파일|그림|표|답)")

_VEHICLES = re.compile(r"[를가는도와]|\s?(?:중|이상|이하|정도|더|모두|있|없|샀|왔)|\s*(?:[.,!?)]|$)")
_SECRET = re.compile(r"(?:번호|코드|암호)(?:는|은|가|:)?\s*$")  # 비밀번호는 1234: 한 자씩 읽을 수도 있다
LOOK = 80  # 앞뒤로 살피는 글자 수. 긴 글에서도 걸리는 시간이 길이에 비례한다

_WORD = r"[A-Za-z][A-Za-z0-9]*(?:[._/\\:@&'+#-]+[A-Za-z0-9]+)*[+#]*"
_CLOCK_BEFORE = re.compile(r"(?:오전|오후|새벽|아침|저녁|밤|낮)\s?$")
_CLOCK_AFTER = re.compile(r"(?:에|부터|까지|경|쯤)(?![가-힣])")

TOKEN = re.compile("|".join((
    r"(?P<keep>\S*(?:://|@)\S*|\[[0-9]+(?:,\s*[0-9]+)*\]|[A-Za-z0-9_.-]*[/\\_][A-Za-z0-9_./\\-]+(?<=[A-Za-z0-9]))",
    r"(?P<day>(?<![0-9])(?:19|20)[0-9]{2}\. (?:0?[1-9]|1[0-2])\. (?:0?[1-9]|[12][0-9]|3[01])(?![0-9])\.?)",
    rf"(?P<latin>{_WORD}(?: +{_WORD})*)",
    r"(?P<number>[$€£₩￦]?[0-9](?:[0-9.,:/·~〜–×=*^+-]*[0-9])?)",
)))


def _spoken_word(word: str) -> str | None:
    """영어 낱말 하나의 한글 읽기. 모르면 None."""
    if said := WORDS.get(word.lower()):
        return said
    if not re.fullmatch(r"[A-Z]{1,5}", word) or word in NOT_INITIALISMS:
        return None
    vowels = [letter in "AEIOU" for letter in word]
    if len(word) > 3 and any(vowels) or vowels == [False, True, False]:  # NASA, RUN 처럼 낱말로 읽을 수 있다
        return None
    return "".join(LETTERS[letter] for letter in word)


def _spoken_latin(run: str) -> str | None:
    """빈칸으로 이어진 영어. 하나라도 모르면 영어 문장일 수 있으므로 모두 그대로 둔다."""
    said = [_spoken_word(word) for word in run.split()]
    return None if None in said else " ".join(said)  # type: ignore[arg-type]


def _amount(token: str) -> tuple[str, int | None] | None:
    """숫자 토막의 (읽기, 정수 값). 소수는 값이 None 이다. 읽을 수 없는 모양이면 None."""
    if _WHOLE.fullmatch(token):
        value = int(token.replace(",", ""))
        return (sino(value), value) if value < 10**16 else None
    if found := _DECIMAL.fullmatch(token):
        return f"{sino(int(found[1].replace(',', '')))} 점 {one_by_one(found[2])}", None
    return None


def _date(year: str, month: str, day: str) -> str:
    return f"{sino(int(year))} 년 {MONTHS.get(int(month)) or sino(int(month)) + ' 월'} {sino(int(day))} 일"


class _Reader:
    """글 하나를 왼쪽부터 읽는다. at 은 다음에 볼 자리다."""

    def __init__(self, text: str) -> None:
        self.text = text

    def read(self) -> str:
        out, at, joined = [], 0, False
        while found := TOKEN.search(self.text, at):
            out.append(self.text[at:found.start()])
            joined = joined and out[-1] in ("", "~", "〜", "–")  # 앞 숫자에 이어진 것: 3시30분, 3개~5개
            if found["number"]:
                said, end = self._number(found.start(), found["number"], found.end(), joined)
            else:
                end = found.end()
                said = _spoken_latin(found["latin"]) if found["latin"] else None
                if found["day"]:
                    said = _date(*re.findall(r"[0-9]+", found["day"]))
                elif self.text[end:end + 1] in tuple("-_/") and re.match(r"[-_/][A-Za-z0-9]", self.text[end:]):
                    said = None
            if said is not None and out[-1][-1:] == "-" and self._minus(found.start()):
                out[-1] = out[-1][:-1] + "마이너스 "
            if said is not None and joined:
                out[-1] = "에서 " if out[-1] else " "
            out.append(self.text[found.start():end] if said is None else said)
            at, joined = end, said is not None
        return "".join(out) + self.text[at:]

    # --- 둘레 보기 ---

    def _minus(self, start: int) -> bool:
        return self.text[start].isdigit() and re.search(r"(?:^|[\s(])-$", self.text[max(0, start - 2):start]) is not None

    def _in_english(self, start: int, end: int) -> bool:
        """앞이나 뒤에 이어진 말이 읽지 못한 영어인가. 그러면 숫자도 영어로 읽을 자리일 수 있다."""
        before = re.search(rf"({_WORD}(?: +{_WORD})*) +[-(]?$", self.text[max(0, start - LOOK):start])
        after = re.match(rf" +({_WORD}(?: +{_WORD})*)", self.text[end:end + LOOK])
        return any(found and _spoken_latin(found[1]) is None for found in (before, after))

    def _word(self, at: int) -> str:
        return re.match(r"[가-힣]*", self.text[at:at + LOOK])[0]

    # --- 숫자 ---

    def _number(self, start: int, token: str, end: int, joined: bool) -> tuple[str | None, int]:
        """(읽기, 끝난 자리). 읽지 않으면 (None, 그대로 둘 끝)."""
        text = self.text
        before, after = text[max(0, start - LOOK):start], text[end:end + LOOK]
        if re.search(r"[+*=×÷^#&'/:·_]$|[^\s(]-$|(?:^|\s)\.$", before) or not joined and re.search(r"[~〜–]$", before):
            return None, end
        if attached := re.match(r"[A-Za-z][A-Za-z0-9]*(?:/[A-Za-z0-9]+)?", after):  # 5G, 3D, 100km/h
            if not _SYMBOL.match(text, end):
                return None, end + attached.end()
        elif re.match(r"[+*=×÷^/:·~〜–_-]", after) and not re.match(r"[~〜:–-](?:\s|$)|[~〜–][$€£₩￦]", after):
            return None, end

        if token[0] in CURRENCIES:
            return self._money(start, token, end)
        if found := _PHONE.fullmatch(token):
            return " ".join(one_by_one(part, zero="공") for part in found.groups()), end
        if found := _DATE.fullmatch(token):
            return _date(found[1], found[3], found[4]), end
        if _VERSION.fullmatch(token):
            major, minor, patch = map(int, token.split("."))
            if major >= 20 and 1 <= minor <= 12 and 1 <= patch <= 31:  # 26.12.30 은 날짜일 수 있다
                return None, end
            return " 점 ".join(sino(int(part)) for part in token.split(".")), end
        if found := _CLOCK.fullmatch(token):
            if _CLOCK_BEFORE.search(before) or _CLOCK_AFTER.match(text, end):
                hour, minute = int(found[1]), int(found[2])
                return self._counted(hour, sino(hour), "시") + (f" {sino(minute)} 분" if minute else ""), end
            return None, end
        if found := _SIDES.fullmatch(token):
            return self._range(found[1], found[2], start, end)
        return self._quantity(start, token, end)

    def _money(self, start: int, token: str, end: int) -> tuple[str | None, int]:
        amount = _amount(token[1:])
        if amount is None or self._in_english(start, end) or re.match(r"\s?[십백천만억조]", self.text[end:end + 2]):
            return None, end
        return f"{amount[0]} {CURRENCIES[token[0]]}", end

    def _range(self, low: str, high: str, start: int, end: int) -> tuple[str | None, int]:
        first, last = _amount(low), _amount(high)
        if first is None or last is None:
            return None, end
        if unit := self._unit(end, last[1]):
            name, stop = unit
            if name is None:
                return None, end
            return f"{self._counted(first[1], first[0], name)}에서 {self._counted(last[1], last[0], name)}", stop
        if _SCALE.match(self.text, end) or self._in_english(start, end) or not self._closed(end):
            return None, end
        return f"{first[0]}에서 {last[0]}", end

    def _quantity(self, start: int, token: str, end: int) -> tuple[str | None, int]:
        text = self.text
        amount = _amount(token)
        if amount is None:
            # 05분처럼 앞에 0 이 붙은 두 자리는 시각과 날짜에서만 읽는다
            found = re.fullmatch(r"0[0-9]", token) and re.match(r"[시분초월일](?![가-힣])", text[end:end + 2])
            if not found:
                return None, end
            amount = sino(int(token)), int(token)
        said, value = amount
        if value is None and _EVENT.match(text, end):
            return None, end
        if scaled := self._scaled(said, end):
            said, stop = scaled
            unit = self._unit(stop, 10_000)
            if said is None:
                return None, stop
            if unit is None:
                return (said, stop) if self._closed(stop, scaled=True) else (None, end)
            return (None, end) if unit[0] is None else (f"{said} {unit[0]}", unit[1])

        ordinal = re.search(r"(?<![가-힣])제\s?$", text[max(0, start - 3):start]) is not None  # 제3장
        if text.startswith("여 ", end) and value is not None and value >= 10 and value % 10 == 0:  # 10여 명
            return said, end
        if unit := self._unit(end, value, ordinal):
            name, stop = unit
            if name is None:
                return None, end
            return f"{said} {name}" if ordinal else self._counted(value, said, name), stop
        if _SECRET.search(text[max(0, start - LOOK):start]):
            return None, end
        if (value is None or value >= 100) and re.match(r"[가-힣]", text[end:end + 1]):
            return said, end  # 모르는 단위라도 큰 수와 소수는 읽는 법이 하나다
        if self._in_english(start, end) or not self._closed(end):
            return None, end
        if value is not None and value >= 10_000 and "," not in token:  # 482913 은 번호일 수 있다
            return None, end
        return said, end

    def _scaled(self, said: str, end: int) -> tuple[str | None, int] | None:
        """12만 8천, 1억 2천만, 12만 500원처럼 한글 자릿수와 섞어 적은 수. 섞어 적지 않았으면 None."""
        text, parts, last = self.text, [], 10**16
        while found := _SCALE.match(text, end):
            size = 1
            for letter in found[0]:
                size *= SCALES[letter]
            word = self._word(found.end())
            whole = word in ("", "여") or self._unit(found.end(), 10_000) or TAIL.fullmatch(word)
            if size >= last or not whole:
                break
            silent = said == "일" and (size < 10**8 or found[0][0] in "십백천")  # 1만, 1천만은 만, 천만
            parts.append(("" if silent else said) + found[0])
            last, stop = size, found.end()
            more = _MORE.match(text, stop)
            amount = _amount(more[1]) if more else None
            if amount is None or amount[1] is None or amount[1] >= last:
                break
            said, end = amount[0], more.end()
            if not _SCALE.match(text, end):  # 12만 500원. 끝자리는 바로 단위가 붙은 것만 잇는다
                if unit := self._unit(end, 10_000):
                    if amount[1] < 100 and (unit[0] in NATIVE_UNITS or unit[0] in AMBIGUOUS_UNITS):  # 1만 5개
                        return None, end
                    return " ".join((*parts, said)), end
                break
        return (" ".join(parts), stop) if parts else None

    # --- 단위 ---

    def _unit(self, end: int, value: int | None, ordinal: bool = False) -> tuple[str | None, int] | None:
        """바로 뒤의 단위 (이름, 끝난 자리). 단위가 없으면 None, 단위는 있는데 읽는 법을 정할 수 없으면 (None, 자리)."""
        text = self.text
        if found := _SYMBOL.match(text, end):
            stop = found.end()
            return (None, stop) if self._in_english(end, stop) else (SYMBOL_UNITS[found[1]], stop)
        at = end + 1 if text[end:end + 1] == " " else end
        word = self._word(at)
        if word.startswith("여") and at == end:  # 100여 개
            return None
        found = _HANGUL_UNITS.match(word)
        while found and not TAIL.fullmatch(word[found.end():]):  # 시즌, 도시처럼 다른 낱말이면 더 짧은 단위를 본다
            found = next((shorter for size in range(found.end() - 1, 0, -1) if (shorter := _HANGUL_UNITS.fullmatch(word[:size]))), None)
        if not found:
            return None
        name, stop = found[0], at + found.end()
        after = text[stop:stop + LOOK]
        if ordinal or value is not None and value >= 100:  # 99 까지만 하나, 둘로 센다
            return (None if name == "시" else name), stop
        if name == "대" and re.match(r"\s?[0-9]", after):  # 3대 2
            return "대*", stop
        if name == "번":
            return self._times(after, stop)
        if name in AMBIGUOUS_UNITS or name == "시" and (value is None or value > 24):
            return None, stop
        if name == "장" and re.match(r"(?:에서|에|의)(?![가-힣])", after):  # 책의 장
            return None, stop
        if name == "대" and (not _VEHICLES.match(after) or value is not None and value >= 10 and value % 10 == 0):  # 20대, 5대 은행
            return None, stop
        return name, stop

    @staticmethod
    def _times(after: str, stop: int) -> tuple[str | None, int]:
        """1번 문제는 일 번, 3번 반복은 세 번. 둘 다 아니면 정하지 않는다."""
        if re.match(r"씩|이나|만에|쯤", after) or _COUNTED.match(after):
            return "번", stop
        if _LABELLED.match(after) or re.match(r"(?:을|은|으로)(?![가-힣])", after):
            return "번*", stop
        return None, stop

    @staticmethod
    def _counted(value: int | None, said: str, name: str) -> str:
        """수와 단위. 이름 끝의 * 는 하나, 둘로 세지 않는다는 표시다."""
        if name.startswith("월") and value in MONTHS:
            return MONTHS[value] + name[1:]
        if name == "번째" and value == 1:
            return "첫 번째"
        limit = 99 if name == "번" else NATIVE_UNITS.get(name, 0)
        if value and value <= limit:
            said = native(value)
        return f"{said} {name.rstrip('*')}"

    def _closed(self, end: int, scaled: bool = False) -> bool:
        """숫자에 바로 붙은 한글이 조사뿐인가. 모르는 낱말이 붙었으면 단위일 수 있다."""
        word = self._word(end)
        return TAIL.fullmatch(word) is not None or scaled and word == "여"


def to_spoken(text: str) -> str:
    """읽는 대로 한글로 적은 글. 두 번 바꿔도 같다. 숫자와 영어가 없으면 그대로다."""
    text = unicodedata.normalize("NFC", text)
    return _Reader(text).read() if re.search(r"[0-9A-Za-z]", text) else text


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(to_spoken(" ".join(sys.argv[1:])))
