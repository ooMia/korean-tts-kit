#!/usr/bin/env python3
"""학습 설정 검사의 계약: 서버와 브라우저(Zod)가 같은 글에 같은 판정을 내린다.

통과해야 하는 글과 거절해야 하는 글을 모두 두 쪽에 돌려 항목과 종류까지 견준다. 브라우저 쪽은 Node.js 로 실제 파일을 돌린다.
"""

from __future__ import annotations

import json
import random
import re
import shutil
import subprocess
import unittest
from pathlib import Path

import registry  # noqa: F401  다른 모듈을 찾는 길을 놓는다
from engines import training_options
from engines.registry import build_training_backend, training_document
from engines.training_options import OptionRule, OptionsError, OptionSpec
from fixtures import ProjectTest

ROOT = Path(__file__).resolve().parents[1]
CASES = json.loads((ROOT / "scripts/settings_cases.json").read_text(encoding="utf-8"))
NODE = shutil.which("node")
REF = {"default": "x", "min": "x", "max": "x", "step": "x", "choices": "x"}
OTHER = (  # 아직 쓰는 엔진이 없는 형식까지 본다
    OptionSpec("speed", "속도", "number", 1.0, REF, min=0.5, max=2.0),
    OptionSpec("loose", "끝을 모르는 수", "number", 1.0, REF, note="확인 안 함"),
    OptionSpec("size", "크기", "choice", "m", REF, choices=("s", "m", "l")),
    OptionSpec("fast", "빠르게", "boolean", False, REF),
    OptionSpec("low", "작은 쪽", "integer", 1, REF, min=-5, max=9, step=2),
    OptionSpec("high", "큰 쪽", "integer", 5, REF, min=0, max=9),
)
RULES = (OptionRule("low", "high", "이유"),)


def browser(document: dict, engine: str, texts: list[str]) -> list[dict]:
    asked = json.dumps({"document": document, "engine": engine, "texts": texts})
    done = subprocess.run([NODE, str(ROOT / "studio/scripts/settings_harness.js")], input=asked, capture_output=True, text=True,
                          encoding="utf-8", timeout=60)
    if done.returncode:
        raise AssertionError(done.stderr)
    return json.loads(done.stdout)


def server(validate, text: str, document: dict, engine: str) -> tuple[list, dict | None]:
    """브라우저가 보내기 전에 하는 것처럼 공개 이름만 서버가 쓰는 이름으로 바꿔 검사한다."""
    names = {item["x-name"]: name for name, item in document["$defs"][engine]["properties"].items()}
    options = json.loads(text)
    if isinstance(options, dict):
        options = {names.get(name, name): value for name, value in options.items()}
    try:
        return [], validate(options)
    except OptionsError as exc:
        return pairs(issue._asdict() for issue in exc.issues), None


def pairs(issues) -> list:
    return sorted(([issue["field"], issue["code"]] for issue in issues), key=str)


class DocumentTests(ProjectTest):
    def setUp(self) -> None:
        super().setUp()
        self.document = training_document(self.project)

    def test_one_document_holds_every_engine(self) -> None:
        self.assertEqual(set(self.document["$defs"]), {"gpt-sovits", "mock", "http-vendor"})
        self.assertEqual(self.document["properties"]["engine"]["enum"], list(self.document["$defs"]))
        for name, options in self.document["$defs"].items():
            self.assertIs(options["additionalProperties"], False, name)
        self.assertEqual(self.document["$defs"]["mock"]["properties"], {})

    def test_every_end_says_where_it_comes_from_or_why_not(self) -> None:
        for name, item in self.document["$defs"]["gpt-sovits"]["properties"].items():
            for key in ("minimum", "maximum"):
                with self.subTest(name, end=key):
                    found = item["x-evidence"][key]
                    self.assertTrue(found["source"] if found["verified"] else found["reason"], found)
        batch = self.document["$defs"]["gpt-sovits"]["properties"]["batch_size"]["x-evidence"]
        self.assertEqual((batch["minimum"]["verified"], batch["maximum"]["verified"]), (True, False))
        loose = training_options.options_document(OTHER)["properties"]["loose"]
        self.assertNotIn("maximum", loose)
        self.assertEqual(loose["x-evidence"]["maximum"], {"verified": False, "source": "x", "reason": "확인 안 함"})


    def test_the_written_names_hide_the_engine(self) -> None:
        names = [item["x-name"] for item in self.document["$defs"]["gpt-sovits"]["properties"].values()]
        self.assertEqual(len(set(names)), len(names))
        self.assertNotRegex(" ".join(names), "(?i)gpt|sovits")


class PresetTests(ProjectTest):
    def test_the_four_presets_explain_themselves(self) -> None:
        backend = build_training_backend("default")
        presets = backend.option_presets(self.project)
        self.assertEqual([preset.id for preset in presets], ["fast-smoke", "safe-small-dataset", "low-vram-8gb", "conservative-baseline"])
        specs = {spec.name: spec for spec in backend.options_schema(self.project)}
        for preset in presets:
            with self.subTest(preset.id):
                backend.validate_options(self.project, preset.options)
                self.assertTrue(preset.prevents)
                for case in preset.prevents:
                    self.assertTrue(case["case"] and case["detail"])
                    self.assertRegex(case["source"], r"^(https://github\.com/ooMia/korean-tts-kit/(issues|pull)/\d+|korean-tts-kit:[\w./-]+)$")
                    if case["source"].startswith("korean-tts-kit:"):
                        self.assertTrue((ROOT / case["source"].split(":")[1]).is_file())
                self.assertTrue(preset.bounds)
                self.assertLessEqual(set(preset.bounds), set(preset.options))
                for name, ends in preset.bounds.items():
                    self.assertEqual(set(ends), {"min", "max"})
                    for key, end in ends.items():
                        if end["verified"]:
                            self.assertTrue(end["source"])
                            self.assertTrue(preset.options[name] >= end["value"] if key == "min" else preset.options[name] <= end["value"])
                            self.assertTrue(specs[name].min <= end["value"] <= specs[name].max)
                        else:  # 확인하지 못한 끝에는 숫자를 채우지 않는다
                            self.assertIsNone(end["value"])
                            self.assertTrue(end["reason"])


@unittest.skipUnless(NODE, "Node.js 가 없어 브라우저 쪽 검사를 돌리지 못한다")
class ContractTests(ProjectTest):
    def setUp(self) -> None:
        super().setUp()
        self.backend = build_training_backend("default")
        self.document = training_document(self.project)

    def compare(self, texts: list[str], document: dict, engine: str, validate) -> list[list]:
        verdicts = []
        for text, seen in zip(texts, browser(document, engine, texts), strict=True):
            wrong, values = server(validate, text, document, engine)
            with self.subTest(text=text):
                self.assertEqual(pairs(seen["issues"]), wrong)
                self.assertEqual(seen["again"], values)  # 통과하면 기본값을 채운 결과도 같다
            verdicts.append(wrong)
        return verdicts

    def own(self, texts: list[str]) -> list[list]:
        return self.compare(texts, self.document, "gpt-sovits", lambda options: self.backend.validate_options(self.project, options))

    def test_the_shared_cases(self) -> None:
        verdicts = self.own([case["text"] for case in CASES["cases"]])
        for case, found in zip(CASES["cases"], verdicts, strict=True):
            with self.subTest(case["name"]):
                self.assertEqual(found, sorted(case["issues"], key=str))

    def test_every_option_around_both_ends(self) -> None:
        texts = []
        for spec in self.backend.options_schema(self.project):
            for value in (spec.min - spec.step, spec.min, spec.min + spec.step, spec.max - spec.step, spec.max, spec.max + spec.step, "1", None, True, [], {}):
                texts.append(json.dumps({spec.name: round(value, 6) if isinstance(value, float) else value}))
        verdicts = self.own(texts)
        self.assertTrue(any(verdicts) and not all(verdicts))

    def test_random_combinations(self) -> None:
        dice = random.Random(8)
        pool = [0, 1, 2, 3, 5, 8, 9, 15, 16, 25, 26, 40, 41, 50, 51, -1, 0.2, 0.25, 0.4, 0.6, 0.65, 0.33, 8.0, "8", None, True]
        names = [spec.name for spec in self.backend.options_schema(self.project)] + ["nope"]
        verdicts = self.own([json.dumps({name: dice.choice(pool) for name in dice.sample(names, dice.randint(1, 4))}) for _ in range(400)])
        self.assertGreater(sum(not wrong for wrong in verdicts), 10)
        self.assertGreater(sum(bool(wrong) for wrong in verdicts), 100)

    def test_the_presets_and_the_other_engines(self) -> None:
        self.assertFalse(any(self.own([json.dumps(preset.options) for preset in self.backend.option_presets(self.project)])))
        mock = build_training_backend("mock")
        verdicts = self.compare(["{}", '{"gpt_epochs": 10}'], self.document, "mock", lambda options: mock.validate_options(self.project, options))
        self.assertEqual(verdicts, [[], [["gpt_epochs", "unknown_key"]]])

    def test_the_kinds_no_engine_uses_yet(self) -> None:
        document = training_options.training_document({"other": training_options.options_document(OTHER, RULES)})
        values = {"speed": [0.4, 0.5, 1, 2.5], "loose": [-1e9, 1e9, "x"], "size": ["s", "xl", 1, None], "fast": [True, 0, "true"],
                  "low": [-5, -3, -4, 9, 1], "high": [0, 3, 10]}
        texts = [json.dumps({name: value}) for name, found in values.items() for value in found]
        verdicts = self.compare(texts, document, "other", lambda options: training_options.validate(OTHER, options, RULES))
        self.assertEqual({code for wrong in verdicts for _, code in wrong}, {"minimum", "maximum", "choice", "type", "step", "conflict"})

    def test_a_broken_text_names_the_line(self) -> None:
        for case, seen in zip(CASES["broken"], browser(self.document, "gpt-sovits", [case["text"] for case in CASES["broken"]]), strict=True):
            with self.subTest(case["name"]):
                self.assertEqual([(issue["code"], issue["line"]) for issue in seen["issues"]], [("syntax", case["line"])])
                with self.assertRaises(ValueError):
                    json.loads(case["text"])

    def test_every_problem_points_at_its_own_line(self) -> None:
        text = '{\n  "sovits_epochs": 99,\n  "gpt_epochs": 15,\n  "gpt_epochs": "x",\n  "nope": 1\n}'
        issues = browser(self.document, "gpt-sovits", [text])[0]["issues"]
        self.assertEqual([(issue["field"], issue["code"], issue["line"]) for issue in issues],
                         [("sovits_epochs", "maximum", 2), ("gpt_epochs", "duplicate", 4), ("nope", "unknown_key", 5)])
        for issue in issues:
            self.assertRegex(issue["message"], r"[가-힣]")

    def test_the_bundle_is_the_pinned_zod(self) -> None:
        pinned = json.loads((ROOT / "studio/package.json").read_text(encoding="utf-8"))["devDependencies"]["zod"]
        lock = json.loads((ROOT / "studio/package-lock.json").read_text(encoding="utf-8"))["packages"]["node_modules/zod"]
        self.assertEqual(lock["version"], pinned)
        self.assertEqual(re.match(r"/\* zod ([\d.]+)", (ROOT / "studio/vendor/zod.js").read_text(encoding="utf-8"))[1], pinned)
        self.assertIn(".strict()", (ROOT / "studio/settings-schema.js").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
