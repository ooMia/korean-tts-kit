#!/usr/bin/env python3
"""엔진마다 다른 학습 옵션의 선언과 검증. 표준 라이브러리만 쓴다.

- 옵션이 무엇이고 어디까지 되는지는 각 학습 어댑터(engines/<엔진>/training.py)가 OptionSpec 으로 선언한다.
  화면은 이 선언만 보고 폼을 그리고, 서버와 명령은 같은 선언으로 검사한다.
- 상한과 하한에는 근거(source_ref)가 있어야 한다. 근거를 찾지 못했으면 None 으로 두고 note 에 "확인 안 함"을 적는다.
  둘 다 아니면 선언하는 순간 오류가 난다. 그럴듯한 값을 채워 넣지 못하게 하려는 것이다.
- 근거를 찾았지만 이 범위 전체에는 맞지 않는 값은 unverified 에 이유를 적는다. 화면과 API 에 verified: false 로 나간다.
- 오류 문구에는 내부 이름 대신 label 을 쓴다. 모르는 항목만 받은 이름을 그대로 돌려준다.
- options_document() 가 만드는 JSON Schema 하나를 서버의 검사와 브라우저의 Zod 검사(studio/settings-schema.js)가 함께 쓴다.
  표준에 없는 규칙은 x- 로 시작하는 항목에 둔다. 둘의 판정이 같은지는 scripts/test_settings_contract.py 가 본다.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from decimal import Decimal
from typing import Any, NamedTuple

UNVERIFIED = "확인 안 함"
JSON_TYPES = {"integer": "integer", "number": "number", "boolean": "boolean", "choice": None}


class OptionsError(ValueError):
    """옵션이 선언과 맞지 않는다.

    errors 는 사용자에게 그대로 보이는 문장의 목록이고, issues 는 같은 내용을 화면이 입력 칸에 붙일 수 있게 나눈 것이다.
    """

    def __init__(self, issues: "list[Issue]") -> None:
        self.issues = list(issues)
        self.errors = [issue.message for issue in self.issues]
        super().__init__(" ".join(self.errors))


class Issue(NamedTuple):
    """맞지 않는 것 하나. field 가 None 이면 옵션 전체의 문제다."""

    field: str | None
    code: str  # type, unknown_key, choice, minimum, maximum, step, conflict
    message: str


class OptionRule(NamedTuple):
    """두 옵션 사이의 조건: field 는 limit 보다 클 수 없다."""

    field: str
    limit: str
    reason: str


class _OptionSpec(NamedTuple):
    name: str
    label: str
    type: str  # integer, number, boolean, choice
    default: Any
    source_ref: dict[str, str]  # {"default" | "min" | "max" | "step" | "choices": 근거가 있는 파일과 줄}
    min: float | None = None
    max: float | None = None
    step: float | None = None
    choices: tuple | None = None
    advanced: bool = False
    help: str = ""
    note: str = ""
    unverified: dict[str, str] | None = None  # {"min" | "max": 근거가 부족한 이유}
    public: str = ""  # 화면의 JSON 에 적는 이름. 엔진 내부 이름이 name 에 들어 있을 때만 정한다


class OptionSpec(_OptionSpec):
    """옵션 하나. 근거 없는 값은 만들 때 거절한다."""

    __slots__ = ()

    def __new__(cls, *args: Any, **kwargs: Any) -> "OptionSpec":
        spec = super().__new__(cls, *args, **kwargs)
        if spec.type not in JSON_TYPES:
            raise ValueError(f"{spec.name}: 모르는 형식이다: {spec.type}")
        if (spec.type == "choice") != bool(spec.choices):
            raise ValueError(f"{spec.name}: choices 는 choice 형식에만, 그리고 반드시 적는다")
        for key in ("default", "min", "max", "step", "choices"):
            if getattr(spec, key) is not None and not spec.source_ref.get(key):
                raise ValueError(f"{spec.name}: {key} 의 근거(source_ref)가 없다")
        if spec.type in ("integer", "number") and None in (spec.min, spec.max) and UNVERIFIED not in spec.note:
            raise ValueError(f"{spec.name}: 상한이나 하한이 없으면 note 에 '{UNVERIFIED}'을 적는다")
        return spec

    def describe(self) -> dict[str, Any]:
        """화면과 API 에 내보내는 모양. 확인하지 못한 상한과 하한은 null 그대로 나간다."""
        return {**self._asdict(), "choices": list(self.choices) if self.choices else None, "source_ref": dict(self.source_ref)}

    def json_schema(self) -> dict[str, Any]:
        found: dict[str, Any] = {"type": JSON_TYPES[self.type]} if JSON_TYPES[self.type] else {"enum": list(self.choices or ())}
        if self.min is not None:
            found["minimum"] = self.min
        if self.max is not None:
            found["maximum"] = self.max
        return found

    def evidence(self) -> dict[str, dict[str, Any]]:
        """상한과 하한마다 확인했는지, 어디서 확인했는지, 못 했으면 왜인지."""
        found = {}
        for key, name in (("min", "minimum"), ("max", "maximum")):
            if self.type not in ("integer", "number"):
                continue
            reason = (self.unverified or {}).get(key) or (self.note if getattr(self, key) is None else None)
            found[name] = {"verified": reason is None, "source": self.source_ref.get(key), "reason": reason}
        return found

    def property_schema(self) -> dict[str, Any]:
        """options_document() 에 들어가는 모양. 표준 항목은 json_schema() 와 같다."""
        found = {**self.json_schema(), "title": self.label, "description": self.help, "default": self.default,
                 "x-name": self.public or self.name, "x-advanced": self.advanced, "x-note": self.note, "x-evidence": self.evidence()}
        if self.step is not None:  # multipleOf 는 0 에서 세고 이진 소수의 오차로 0.35 를 거절하기도 해서 쓰지 않는다
            found["x-step"] = {"from": self.min or 0, "by": self.step}
        return found


class OptionPreset(NamedTuple):
    """자주 쓰는 조합. options 에 없는 항목은 이 PC 의 기본값을 쓴다.

    prevents 는 이 조합이 막으려는, 이슈·PR·문서에 실제로 적힌 사례다. bounds 는 값마다 이 조합에서 벗어나면 안 되는 하한과 상한이고,
    근거가 없는 끝은 value 없이 verified: false 와 이유만 남긴다.
    """

    id: str
    label: str
    help: str
    options: dict[str, Any]
    source_ref: str
    prevents: list[dict[str, str]] = []
    bounds: dict[str, dict[str, dict[str, Any]]] = {}

    def describe(self) -> dict[str, Any]:
        return self._asdict()


def options_document(specs: Iterable[OptionSpec], rules: Iterable[OptionRule] = ()) -> dict[str, Any]:
    """엔진 하나의 학습 옵션 전체를 적은 JSON Schema."""
    return {
        "type": "object", "additionalProperties": False,
        "properties": {spec.name: spec.property_schema() for spec in specs},
        "x-rules": [rule._asdict() for rule in rules],
    }


def training_document(engines: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """엔진별 선언을 하나로 묶은 JSON Schema. engine 의 값에 따라 options 에 맞는 선언이 정해진다."""
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema", "title": "학습 설정",
        "type": "object", "required": ["engine", "options"], "additionalProperties": False,
        "properties": {"engine": {"enum": list(engines)}, "options": {"type": "object"}},
        "oneOf": [{"properties": {"engine": {"const": name}, "options": {"$ref": f"#/$defs/{name}"}}} for name in engines],
        "$defs": engines,
    }


def _scalar_code(spec: OptionSpec, value: Any) -> str:
    """json_schema() 를 통과하지 못한 값이 어느 규칙에 걸렸는지. 한 값은 한 규칙에만 걸린다."""
    if spec.type == "choice":
        return "choice"
    number = isinstance(value, int if spec.type == "integer" else (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    if spec.type == "boolean" or not number:
        return "type"
    return "minimum" if spec.min is not None and value < spec.min else "maximum"


def validate(specs: Iterable[OptionSpec], options: Any, rules: Iterable[OptionRule] = ()) -> dict[str, Any]:
    """받은 옵션을 검사하고 빠진 값은 기본값으로 채워 돌려준다. 맞지 않는 것을 모두 모아 OptionsError 를 낸다.

    형식은 엄격하게 본다. "8", 8.0, true 는 정수가 아니다. step 이 있으면 하한(없으면 0)에서 센 간격에도 맞아야 한다. 기본값은 이 PC 의 설정에서 온 것이라 다시 검사하지 않는다.
    rules 는 값이 하나씩 모두 맞을 때만 본다.
    """
    from controller.schema_validator import ValidationError, validate as check  # 엔진을 모르는 순수 모듈이다

    if not isinstance(options, dict):
        raise OptionsError([Issue(None, "type", "학습 옵션은 JSON 객체여야 한다.")])
    known = {spec.name: spec for spec in specs}
    issues = [Issue(name, "unknown_key", f"이 엔진의 학습 옵션이 아니다: '{name}'.") for name in options if name not in known]
    values = {}
    for name, spec in known.items():
        values[name] = options.get(name, spec.default)
        if name not in options:
            continue
        try:
            check(spec.json_schema(), options[name])
        except ValidationError as exc:
            issues += [Issue(name, _scalar_code(spec, options[name]), f"{spec.label}: {error.removeprefix('옵션: ')}") for error in exc.errors]
        except OverflowError:  # 부동소수점으로 바꿀 수 없을 만큼 큰 정수
            issues.append(Issue(name, "maximum" if options[name] > 0 else "minimum", f"{spec.label}: 너무 큰 수다."))
        else:
            # 이진 소수의 오차로 0.35 같은 값을 거절하지 않도록 적힌 그대로의 십진수로 센다
            if spec.step is not None and (Decimal(str(options[name])) - Decimal(str(spec.min or 0))) % Decimal(str(spec.step)):
                issues.append(Issue(name, "step", f"{spec.label}: {spec.min or 0}부터 {spec.step} 간격이어야 한다(지금 {options[name]})."))
    if options and not issues:
        issues = [Issue(rule.field, "conflict", f"{known[rule.field].label}: {known[rule.limit].label}({values[rule.limit]}) 이하여야 한다(지금 {values[rule.field]}).")
                  for rule in rules if values[rule.field] > values[rule.limit]]
    if issues:
        raise OptionsError(issues)
    return values
