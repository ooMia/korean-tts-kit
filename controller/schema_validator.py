#!/usr/bin/env python3
"""JSON Schema 부분집합으로 엔진 옵션의 기본값을 채우고 검증한다 (표준 라이브러리만).

지원하는 키워드:
  type(문자열 또는 문자열 목록), properties, required, additionalProperties(false),
  default, enum, minimum, maximum
검증에 쓰지 않는 표시용 키워드:
  description, x-group, x-advanced

- `validate(schema, value)` 는 기본값을 채운 새 값을 돌려주고, 맞지 않으면 모든 오류를 모아
  ValidationError 를 낸다. 입력 값을 바꾸지 않는다.
- 외부 `jsonschema` 패키지를 쓰지 않는다.
"""

from __future__ import annotations

import copy
import math
from typing import Any


class ValidationError(ValueError):
    """옵션 검증 실패. errors 는 사람이 읽을 수 있는 오류 문자열 목록이다."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


_TYPE_NAMES = {
    "object": "객체",
    "string": "문자열",
    "boolean": "참/거짓",
    "integer": "정수",
    "number": "숫자",
    "null": "null",
    "array": "배열",
}


def _kind(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, (list, tuple)):
        return "array"
    return type(value).__name__


def _accepts(expected: str, value: Any) -> bool:
    if expected == "object":
        return isinstance(value, dict)
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    if expected == "null":
        return value is None
    if expected == "array":
        return isinstance(value, (list, tuple))
    return True


def _same(a: Any, b: Any) -> bool:
    """bool 과 0/1 을 섞지 않고 JSON 값이 같은지 본다."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    return a == b


def _label(path: str) -> str:
    return f"옵션 '{path}'" if path else "옵션"


def _check(schema: dict[str, Any], value: Any, path: str, errors: list[str]) -> Any:
    """값 하나를 검사하고 기본값을 채운 정규화 값을 돌려준다."""
    if "enum" in schema and not any(_same(value, item) for item in schema["enum"]):
        shown = ", ".join(repr(item) for item in schema["enum"])
        errors.append(f"{_label(path)}: 허용된 값이 아니다(지금 {value!r}). 허용: {shown}")
        return value

    expected = schema.get("type")
    if expected is not None:
        types = expected if isinstance(expected, list) else [expected]
        if not any(_accepts(name, value) for name in types):
            wanted = " 또는 ".join(_TYPE_NAMES.get(name, name) for name in types)
            errors.append(f"{_label(path)}: {wanted}여야 한다(지금 {_kind(value)}).")
            return value

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{_label(path)}: {schema['minimum']} 이상이어야 한다(지금 {value}).")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{_label(path)}: {schema['maximum']} 이하여야 한다(지금 {value}).")

    if isinstance(value, dict):
        return _check_object(schema, value, path, errors)
    return value


def _check_object(
    schema: dict[str, Any], value: dict[str, Any], path: str, errors: list[str]
) -> dict[str, Any]:
    properties = schema.get("properties", {})
    result: dict[str, Any] = {}
    for key in schema.get("required", []):
        if key not in value and "default" not in properties.get(key, {}):
            child = f"{path}.{key}" if path else key
            errors.append(f"필수 옵션이 빠졌다: '{child}'")
    if schema.get("additionalProperties") is False:
        for key in value:
            if key not in properties:
                child = f"{path}.{key}" if path else key
                errors.append(f"지원하지 않는 옵션이다: '{child}'")
    else:
        for key, item in value.items():
            if key not in properties:
                result[key] = item
    for key, prop in properties.items():
        child = f"{path}.{key}" if path else key
        if key in value:
            result[key] = _check(prop, value[key], child, errors)
        elif "default" in prop:
            result[key] = copy.deepcopy(prop["default"])
    return result


def validate(schema: dict[str, Any], value: Any) -> Any:
    """스키마에 맞는지 검사하고 기본값을 채운 값을 돌려준다. 맞지 않으면 ValidationError."""
    errors: list[str] = []
    if schema.get("type") == "object" and not isinstance(value, dict):
        raise ValidationError([f"옵션은 JSON 객체여야 한다(지금 {_kind(value)})."])
    result = _check(schema, value, "", errors)
    if errors:
        raise ValidationError(errors)
    return result


# 호출하는 쪽이 읽기 쉬운 별칭
validate_options = validate
