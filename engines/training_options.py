#!/usr/bin/env python3
"""엔진마다 다른 학습 옵션의 선언과 검증. 표준 라이브러리만 쓴다.

- 옵션이 무엇이고 어디까지 되는지는 각 학습 어댑터(engines/<엔진>/training.py)가 OptionSpec 으로 선언한다.
  화면은 이 선언만 보고 폼을 그리고, 서버와 명령은 같은 선언으로 검사한다.
- 상한과 하한에는 근거(source_ref)가 있어야 한다. 근거를 찾지 못했으면 None 으로 두고 note 에 "확인 안 함"을 적는다.
  둘 다 아니면 선언하는 순간 오류가 난다. 그럴듯한 값을 채워 넣지 못하게 하려는 것이다.
- 오류 문구에는 내부 이름 대신 label 을 쓴다. 모르는 항목만 받은 이름을 그대로 돌려준다.
"""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal
from typing import Any, NamedTuple

UNVERIFIED = "확인 안 함"
JSON_TYPES = {"integer": "integer", "number": "number", "boolean": "boolean", "choice": None}


class OptionsError(ValueError):
    """옵션이 선언과 맞지 않는다. errors 는 사용자에게 그대로 보이는 문장의 목록이다."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = list(errors)
        super().__init__(" ".join(self.errors))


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


class OptionPreset(NamedTuple):
    """자주 쓰는 조합. options 에는 기본값과 다른 것만 적는다."""

    id: str
    label: str
    help: str
    options: dict[str, Any]
    source_ref: str

    def describe(self) -> dict[str, Any]:
        return self._asdict()


def validate(specs: Iterable[OptionSpec], options: Any) -> dict[str, Any]:
    """받은 옵션을 검사하고 빠진 값은 기본값으로 채워 돌려준다. 맞지 않는 것을 모두 모아 OptionsError 를 낸다.

    형식은 엄격하게 본다. "8", 8.0, true 는 정수가 아니다. step 이 있으면 하한(없으면 0)에서 센 간격에도 맞아야 한다. 기본값은 이 PC 의 설정에서 온 것이라 다시 검사하지 않는다.
    """
    from controller.schema_validator import ValidationError, validate as check  # 엔진을 모르는 순수 모듈이다

    if not isinstance(options, dict):
        raise OptionsError(["학습 옵션은 JSON 객체여야 한다."])
    known = {spec.name: spec for spec in specs}
    errors = [f"이 엔진의 학습 옵션이 아니다: '{name}'." for name in options if name not in known]
    values = {}
    for name, spec in known.items():
        values[name] = options.get(name, spec.default)
        if name not in options:
            continue
        try:
            check(spec.json_schema(), options[name])
        except ValidationError as exc:
            errors += [f"{spec.label}: {error.removeprefix('옵션: ')}" for error in exc.errors]
        except OverflowError:  # 부동소수점으로 바꿀 수 없을 만큼 큰 정수
            errors.append(f"{spec.label}: 너무 큰 수다.")
        else:
            # 이진 소수의 오차로 0.35 같은 값을 거절하지 않도록 적힌 그대로의 십진수로 센다
            if spec.step is not None and (Decimal(str(options[name])) - Decimal(str(spec.min or 0))) % Decimal(str(spec.step)):
                errors.append(f"{spec.label}: {spec.min or 0}부터 {spec.step} 간격이어야 한다(지금 {options[name]}).")
    if errors:
        raise OptionsError(errors)
    return values
