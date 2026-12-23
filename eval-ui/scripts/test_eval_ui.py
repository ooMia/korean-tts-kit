#!/usr/bin/env python3
"""eval-ui 테스트 (Python 3 표준 라이브러리 + 선택적 ffmpeg·Node.js).

검증 범위:
  - prepare_eval_set.py: 시스템 폴더 매칭, 빠진 문장 번호 리포트, 12초 초과 플래그,
    샘플레이트 불일치·낮은 샘플레이트, 여러 take, 시드·덮어쓰기 보호, 입력 오류,
    ffmpeg 없음(종료 코드 3), ffmpeg 로 3.5 kHz·7 kHz 앵커/정규화/동일 열화 사본 생성과 감쇠 확인
  - eval-ui/index.html: 외부 URL·네트워크 API 없음, 두 모드·동일 열화·신뢰도·데모·내보내기 정적 검사,
    CORE_START..CORE_END 구획과 순수 함수
  - Node.js 가 있으면 CORE 구문 검사와 순수 함수 단위 검증
    (cqsLabel, degradationSpec, butterworthQs, shuffleWithSeed, 추출/매칭,
     buildMushraStimuli, checkCredibility, summarizeMushra, summarizeTuring, CSV/JSON 내보내기)

실행:
  python3 -m unittest discover -s eval-ui/scripts -p 'test_*.py' -v
"""

from __future__ import annotations

import contextlib
import io
import json
import math
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

import prepare_eval_set as prep  # noqa: E402

INDEX_HTML = ROOT / "index.html"
NODE = shutil.which("node")
FFMPEG = prep.find_ffmpeg()


def write_wav(path: Path, seconds: float, sr: int = 24000, freq: float = 300.0, amp: float = 0.4,
              high_freq: float | None = 4200.0, high_amp: float = 0.08) -> None:
    """합성 PCM WAV. high_freq 가 있으면 고주파 성분을 섞어 저역통과 감쇠를 재기 쉽게 한다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(round(seconds * sr))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        frames = bytearray()
        for i in range(n):
            v = amp * math.sin(2 * math.pi * freq * i / sr)
            if high_freq:
                v += high_amp * math.sin(2 * math.pi * high_freq * i / sr)
            frames += struct.pack("<h", int(max(-1.0, min(1.0, v)) * 32767))
        w.writeframes(frames)


def read_wav(path: Path) -> tuple[list[float], int]:
    with wave.open(str(path), "rb") as w:
        sr = w.getframerate()
        n = w.getnframes()
        data = struct.unpack("<" + "h" * n, w.readframes(n))
    return [x / 32768.0 for x in data], sr


def tone_amp(samples: list[float], sr: int, freq: float) -> float:
    start = int(len(samples) * 0.25)
    end = min(len(samples), start + int(sr * 0.4))
    re = im = 0.0
    for i in range(start, end):
        t = (i - start) / sr
        re += samples[i] * math.cos(2 * math.pi * freq * t)
        im += samples[i] * math.sin(2 * math.pi * freq * t)
    n = end - start
    return 2 * math.hypot(re, im) / n if n else 0.0


SENTENCES_TSV = "\n".join([
    "prompt_id\tcategory\ttext\treading\tcheck",
    "s01\t평서\t첫 번째 문장입니다.\t\t자연스러운가",
    "s02\t평서\t두 번째 문장입니다.\t\t길이를 보는가",
    "s03\t의문\t세 번째 문장일까요?\t\t끝을 올리는가",
    "s04\t숫자\t열두 시에 만나요.\t\t숫자를 읽는가",
]) + "\n"


def run_prep(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = prep.main(argv)
    return code, out.getvalue(), err.getvalue()


class PrepareEvalSetTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="eval-ui-prep-")
        self.tmp = Path(self._tmp.name)
        self.me = self.tmp / "eval" / "me"
        self.base = self.tmp / "eval" / "base"
        self.tuned = self.tmp / "eval" / "tuned"
        # me: s01, s02, s04 (s03 없음)
        write_wav(self.me / "s01.wav", 2.0)
        write_wav(self.me / "s02.wav", 2.0)
        write_wav(self.me / "s04.wav", 2.0, high_freq=9000.0)  # 7 kHz 앵커 감쇠 확인용 9 kHz 성분
        # base: s01(+ 다른 take), s02(13초 → 길이 플래그), s03 (s04 없음)
        write_wav(self.base / "s01.wav", 2.0)
        write_wav(self.base / "extra_s01_take2.wav", 2.0)
        write_wav(self.base / "s02.wav", 13.0)
        write_wav(self.base / "s03.wav", 2.0)
        # tuned: s01(48000 Hz → 샘플레이트 불일치), s02 (s03, s04 없음)
        write_wav(self.tuned / "s01.wav", 2.0, sr=48000)
        write_wav(self.tuned / "s02.wav", 2.0)
        self.sentences = self.tmp / "sentences.tsv"
        self.sentences.write_text(SENTENCES_TSV, encoding="utf-8")
        self.out = self.tmp / "eval" / "eval_manifest.json"

    def tearDown(self):
        self._tmp.cleanup()

    def base_argv(self, out: Path | None = None) -> list[str]:
        return [
            "--system", f"me={self.me}",
            "--system", f"base={self.base}",
            "--system", f"tuned={self.tuned}",
            "--sentences", str(self.sentences),
            "--out", str(out or self.out),
        ]

    def test_manifest_matching_and_metadata(self):
        code, stdout, stderr = run_prep(self.base_argv())
        self.assertEqual(code, 0, stderr)
        self.assertTrue(self.out.is_file())
        m = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(m["format"], "korean-tts-kit-eval-manifest")
        self.assertEqual(m["version"], 1)
        self.assertEqual(m["seed"], 42)
        self.assertEqual([s["id"] for s in m["sentences"]], ["s01", "s02", "s03", "s04"])
        self.assertEqual(m["sentences"][0]["text"], "첫 번째 문장입니다.")
        self.assertEqual(m["sentences"][2]["category"], "의문")
        systems = {s["id"]: s for s in m["systems"]}
        self.assertEqual(list(systems), ["me", "base", "tuned"])
        self.assertEqual(systems["me"]["role"], "reference")
        self.assertEqual(systems["base"]["role"], "tts")
        self.assertEqual(systems["tuned"]["role"], "tts")
        s01 = m["sentences"][0]
        self.assertEqual(set(s01["files"]), {"me", "base", "tuned"})
        for sys_id, path in s01["files"].items():
            self.assertTrue(Path(path).is_file(), f"{sys_id}: {path}")
        self.assertEqual(s01["sample_rates"], {"me": 24000, "base": 24000, "tuned": 48000})
        self.assertAlmostEqual(s01["durations_sec"]["me"], 2.0, places=2)
        # 완전한 문장은 s01 하나(s02 는 me/base 있지만 tuned 있음 → 사실 s02 도 완전? tuned/s02 있음)
        complete = {s["id"] for s in m["sentences"] if all(k in s["files"] for k in ("me", "base", "tuned"))}
        self.assertEqual(m["summary"]["complete_sentences"], len(complete))
        self.assertEqual(m["summary"]["sentence_count"], 4)
        self.assertEqual(m["summary"]["reference_system"], "me")
        self.assertEqual([s["id"] for s in m["systems"] if s["role"] == "anchor"], [])
        self.assertIn("평가 매니페스트:", stdout)

    def test_missing_id_reporting(self):
        code, stdout, stderr = run_prep(self.base_argv())
        self.assertEqual(code, 0, stderr)
        m = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(m["missing"]["me"], ["s03"])
        self.assertEqual(m["missing"]["base"], ["s04"])
        self.assertEqual(m["missing"]["tuned"], ["s03", "s04"])
        self.assertEqual(m["summary"]["missing_count"], 4)
        self.assertIn("빠진 문장", stdout)
        self.assertIn("tuned 2개", stdout)

    def test_multiple_takes_flag(self):
        code, _out, _err = run_prep(self.base_argv())
        self.assertEqual(code, 0)
        m = json.loads(self.out.read_text(encoding="utf-8"))
        takes = [f for f in m["flags"] if f["type"] == "multiple_takes"]
        self.assertEqual(len(takes), 1)
        self.assertEqual(takes[0]["system"], "base")
        self.assertEqual(takes[0]["sentence_id"], "s01")
        self.assertIn("extra_s01_take2.wav", takes[0]["files"])
        # 이름순 마지막 파일(s01.wav)을 쓴다(eval_tts.py 와 같은 규칙).
        self.assertEqual(takes[0]["used"], "s01.wav")

    def test_duration_gt_12s_flag(self):
        code, stdout, _err = run_prep(self.base_argv())
        self.assertEqual(code, 0)
        m = json.loads(self.out.read_text(encoding="utf-8"))
        over = [f for f in m["flags"] if f["type"] == "duration_gt_max"]
        self.assertEqual(len(over), 1)
        self.assertEqual(over[0]["system"], "base")
        self.assertEqual(over[0]["sentence_id"], "s02")
        self.assertGreater(over[0]["duration_sec"], 12.0)
        self.assertEqual(over[0]["limit_sec"], 12.0)
        self.assertEqual(m["summary"]["duration_gt_max_count"], 1)
        self.assertIn("길이>12초", stdout)

    def test_custom_max_duration_threshold(self):
        argv = self.base_argv() + ["--max-duration", "20"]
        code, _out, _err = run_prep(argv)
        self.assertEqual(code, 0)
        m = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual([f for f in m["flags"] if f["type"] == "duration_gt_max"], [])

    def test_sample_rate_mismatch_and_low_sample_rate(self):
        write_wav(self.tuned / "s02.wav", 2.0, sr=8000)  # 낮은 샘플레이트
        code, stdout, _err = run_prep(self.base_argv())
        self.assertEqual(code, 0)
        m = json.loads(self.out.read_text(encoding="utf-8"))
        mismatches = [f for f in m["flags"] if f["type"] == "sample_rate_mismatch"]
        self.assertEqual([f["sentence_id"] for f in mismatches], ["s01", "s02"])
        self.assertEqual(mismatches[0]["sample_rates"]["tuned"], 48000)
        low = [f for f in m["flags"] if f["type"] == "low_sample_rate"]
        self.assertEqual(len(low), 1)
        self.assertEqual(low[0]["sample_rate"], 8000)
        self.assertEqual(low[0]["sentence_id"], "s02")
        self.assertIn("샘플레이트 불일치", stdout)
        self.assertIn("낮은 샘플레이트", stdout)

    def test_unreadable_wav_flag(self):
        (self.tuned / "zz_bad_s03.wav").write_bytes(b"not a wav file")
        code, _stdout, _err = run_prep(self.base_argv())
        self.assertEqual(code, 0)
        m = json.loads(self.out.read_text(encoding="utf-8"))
        bad = [f for f in m["flags"] if f["type"] == "unreadable_wav"]
        self.assertEqual(len(bad), 1)
        self.assertEqual(bad[0]["system"], "tuned")
        self.assertEqual(bad[0]["sentence_id"], "s03")

    def test_seed_and_deterministic_output(self):
        code, _out, _err = run_prep(self.base_argv())
        self.assertEqual(code, 0)
        first = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(first["seed"], 42)
        # 같은 시드로 다시 쓰면(created_at 만 다름) 문장·파일·플래그가 같다.
        code, _out, _err = run_prep(self.base_argv() + ["--overwrite"])
        self.assertEqual(code, 0)
        second = json.loads(self.out.read_text(encoding="utf-8"))
        for key in ("seed", "sentences", "missing", "flags", "systems", "summary"):
            self.assertEqual(first[key], second[key], key)
        code, _out, _err = run_prep(self.base_argv() + ["--overwrite", "--seed", "7"])
        self.assertEqual(code, 0)
        third = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(third["seed"], 7)
        self.assertEqual(third["sentences"], first["sentences"])

    def test_overwrite_guard(self):
        code, _out, _err = run_prep(self.base_argv())
        self.assertEqual(code, 0)
        before = self.out.read_text(encoding="utf-8")
        code, _out, err = run_prep(self.base_argv())
        self.assertEqual(code, 2)
        self.assertIn("--overwrite", err)
        self.assertEqual(self.out.read_text(encoding="utf-8"), before)

    def test_input_errors(self):
        cases = [
            [],
            ["--system", "badformat"],
            ["--system", f"me={self.tmp / 'does_not_exist'}"],
            ["--system", f"me={self.me}", "--system", f"me={self.base}"],
            ["--system", f"me={self.me}", "--sentences", str(self.tmp / "nope.tsv")],
            self.base_argv() + ["--normalize"],
        ]
        for argv in cases:
            code, _out, _err = run_prep(argv)
            self.assertEqual(code, 2, argv)

    def test_duplicate_sentence_ids_rejected(self):
        dup = self.tmp / "dup.tsv"
        dup.write_text("prompt_id\ttext\ns01\t하나\ns01\t둘\n", encoding="utf-8")
        argv = self.base_argv()
        argv[argv.index("--sentences") + 1] = str(dup)
        code, _out, err = run_prep(argv)
        self.assertEqual(code, 2)
        self.assertIn("중복", err)

    def test_sentences_discovered_without_tsv(self):
        argv = [
            "--system", f"me={self.me}",
            "--system", f"base={self.base}",
            "--system", f"tuned={self.tuned}",
            "--out", str(self.out),
        ]
        code, _out, err = run_prep(argv)
        self.assertEqual(code, 0, err)
        m = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual([s["id"] for s in m["sentences"]], ["s01", "s02", "s03", "s04"])
        self.assertEqual(m["sentences"][0]["text"], "")

    def test_anchors_skip_when_ffmpeg_missing(self):
        original = prep.find_ffmpeg
        prep.find_ffmpeg = lambda: None
        try:
            code, stdout, stderr = run_prep(self.base_argv() + ["--generate-anchors"])
        finally:
            prep.find_ffmpeg = original
        self.assertEqual(code, 3)
        self.assertIn("ffmpeg", stderr)
        self.assertIn("건너뜀", stdout)
        m = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertTrue(m["anchors"]["requested"])
        self.assertFalse(m["anchors"]["generated"])
        self.assertEqual(m["anchors"]["reason"], "ffmpeg_not_found")

    @unittest.skipUnless(FFMPEG, "ffmpeg 가 없어 앵커 생성 테스트를 건너뜁니다")
    def test_generate_anchors_and_copies_with_ffmpeg(self):
        anchors_dir = self.tmp / "anchors_out"
        code, stdout, stderr = run_prep(
            self.base_argv() + [
                "--generate-anchors", "--anchors-dir", str(anchors_dir),
                "--normalize", "--matched-degradation",
            ]
        )
        self.assertEqual(code, 0, f"stdout={stdout}\nstderr={stderr}")
        m = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertTrue(m["anchors"]["generated"])
        self.assertEqual(m["anchors"]["systems"], ["anchor_7k", "anchor_3p5k"])
        systems = {s["id"]: s for s in m["systems"]}
        self.assertEqual(systems["anchor_3p5k"]["role"], "anchor")
        self.assertEqual(systems["anchor_3p5k"]["filter_hz"], 3500)
        self.assertEqual(systems["anchor_7k"]["filter_hz"], 7000)
        s01 = m["sentences"][0]
        self.assertIn("anchor_3p5k", s01["files"])
        self.assertIn("anchor_7k", s01["files"])
        a35 = anchors_dir / "anchor_3p5k" / "s01.wav"
        a7 = anchors_dir / "anchor_7k" / "s01.wav"
        self.assertTrue(a35.is_file())
        self.assertTrue(a7.is_file())
        self.assertTrue((anchors_dir / "anchor_3p5k" / "s04.wav").is_file())
        self.assertFalse((anchors_dir / "anchor_3p5k" / "s03.wav").exists())  # me 에 s03 이 없다
        # 3.5 kHz 앵커: 4.2 kHz 성분이 크게 줄고 300 Hz 는 그대로다.
        orig, sr = read_wav(self.me / "s01.wav")
        low, sr_low = read_wav(a35)
        self.assertEqual(sr_low, sr)
        self.assertAlmostEqual(len(low) / sr_low, len(orig) / sr, places=1)
        ratio_low = tone_amp(low, sr_low, 4200) / tone_amp(orig, sr, 4200)
        ratio_pass = tone_amp(low, sr_low, 300) / tone_amp(orig, sr, 300)
        self.assertLess(ratio_low, 0.05, f"4.2 kHz 감쇠가 약하다: {ratio_low:.4f}")
        self.assertGreater(ratio_pass, 0.9)
        # 7 kHz 앵커: 4.2 kHz 는 통과 대역에 가까워 거의 남고, 9 kHz(s04)는 크게 줄어든다.
        high, _ = read_wav(a7)
        ratio_mid = tone_amp(high, sr, 4200) / tone_amp(orig, sr, 4200)
        self.assertGreater(ratio_mid, 0.5)
        orig9, sr9 = read_wav(self.me / "s04.wav")
        high9, sr9b = read_wav(anchors_dir / "anchor_7k" / "s04.wav")
        low9, _ = read_wav(anchors_dir / "anchor_3p5k" / "s04.wav")
        self.assertEqual(sr9, sr9b)
        ratio_9k_7k = tone_amp(high9, sr9b, 9000) / tone_amp(orig9, sr9, 9000)
        ratio_9k_3p5k = tone_amp(low9, sr9, 9000) / tone_amp(orig9, sr9, 9000)
        self.assertLess(ratio_9k_7k, 0.05, f"7 kHz 앵커의 9 kHz 감쇠가 약하다: {ratio_9k_7k:.4f}")
        self.assertLess(ratio_9k_3p5k, 0.05)
        self.assertGreater(tone_amp(high9, sr9b, 300) / tone_amp(orig9, sr9, 300), 0.9)
        # 정규화·동일 열화 사본
        self.assertTrue((anchors_dir / "normalized" / "me" / "s01.wav").is_file())
        self.assertTrue((anchors_dir / "matched_3p5k" / "base" / "s01.wav").is_file())
        self.assertTrue((anchors_dir / "matched_7k" / "tuned" / "s01.wav").is_file())
        self.assertIn("matched_degradation", m["generated"])
        self.assertIn("normalized", m["generated"])
        self.assertIn("앵커 시스템", stdout)
        # 다시 실행하면 이미 있는 파일은 건너뛴다
        code2, stdout2, _err2 = run_prep(
            self.base_argv() + [
                "--generate-anchors", "--anchors-dir", str(anchors_dir), "--overwrite",
            ]
        )
        self.assertEqual(code2, 0)
        self.assertIn("앵커 시스템", stdout2)

    def test_lowpass_filter_chain_matches_butterworth(self):
        qs = prep.butterworth_qs()
        self.assertEqual(len(qs), prep.FILTER_STAGES)
        self.assertTrue(all(qs[i] < qs[i + 1] for i in range(len(qs) - 1)))
        self.assertAlmostEqual(qs[0], 1 / (2 * math.cos(math.pi / (4 * prep.FILTER_STAGES))), places=6)
        chain = prep.lowpass_filter_chain(3500)
        parts = chain.split(",")
        self.assertEqual(len(parts), prep.FILTER_STAGES)
        for part in parts:
            self.assertTrue(part.startswith("lowpass=f=3500:poles=2:width="), part)
        self.assertIn(f"width={qs[0]:.6f}", parts[0])
        self.assertIn(f"width={qs[-1]:.6f}", parts[-1])


class EvalUiHtmlStaticTests(unittest.TestCase):
    def setUp(self):
        self.html = INDEX_HTML.read_text(encoding="utf-8")

    def test_single_file_and_no_network_or_external_assets(self):
        self.assertTrue(INDEX_HTML.is_file())
        self.assertRegex(self.html, r'<meta\s+name="viewport"')
        # 외부 CDN·링크·가져오기 0건. 문서 안에 URL 자체가 없어야 한다.
        self.assertNotRegex(self.html, r"https?://")
        self.assertNotIn("@import", self.html)
        self.assertNotIn("<script src", self.html)
        self.assertNotIn("fetch(", self.html)
        self.assertNotIn("XMLHttpRequest", self.html)
        self.assertNotIn("WebSocket", self.html)
        self.assertNotIn("sendBeacon", self.html)

    def test_two_modes_and_degradation_toggle(self):
        for phrase in (
            "MUSHRA",
            "ITU-R BS.1534-3",
            "블라인드 튜링",
            "2AFC",
            "숨김 참조",
            "3.5 kHz",
            "7 kHz",
            "동일 열화",
            "전화급 3.5 kHz",
            "광대역 7 kHz",
            "SNR ~18 dB",
            "구분 불가",
            "어느 쪽이 사람 음성인지",
            "RMS 음량 맞추기",
            "숨김 참조 ≥ 90점",
            "3.5 kHz 앵커 ≤ 10점",
        ):
            self.assertIn(phrase, self.html, phrase)

    def test_cqs_labels_demo_shortcuts_and_export(self):
        for phrase in (
            "나쁨", "미흡", "보통", "좋음", "우수",
            "데모 신호", "합성 참고음",
            "keydown", "이전 문장", "다음 문장",
            "결과 JSON 내보내기", "결과 CSV 내보내기",
            "eval_results_",
            "demoBtn", "exportJsonBtn", "exportCsvBtn",
        ):
            self.assertIn(phrase, self.html, phrase)

    def test_core_markers_and_required_functions(self):
        self.assertEqual(self.html.count("/* CORE_START */"), 1)
        self.assertEqual(self.html.count("/* CORE_END */"), 1)
        core = extract_core(self.html)
        for fn in (
            "function cqsLabel(",
            "function degradationSpec(",
            "function anchorCutoffHz(",
            "function butterworthQs(",
            "function shuffleWithSeed(",
            "function extractSentenceId(",
            "function extractSystemId(",
            "function matchStimulusFile(",
            "function buildMushraStimuli(",
            "function roleScoresFromRow(",
            "function checkCredibility(",
            "function summarizeMushra(",
            "function summarizeTuring(",
            "function buildCsv(",
            "function buildExportPayload(",
            "function buildResultCsv(",
            "function matchLoudnessGain(",
        ):
            self.assertIn(fn, core, f"CORE에 {fn} 없음")
        # CORE 구획에는 DOM 의존 코드가 없어야 한다.
        self.assertNotIn("document.", core)
        self.assertNotIn("window.", core)

    def test_audio_uses_web_audio_filters_for_anchors_and_degradation(self):
        self.assertIn("createBiquadFilter", self.html)
        self.assertIn("createBufferSource", self.html)
        self.assertIn("decodeAudioData", self.html)
        self.assertIn("createLowpassChain", self.html)
        self.assertIn("AudioContext", self.html)


def extract_core(html: str) -> str:
    start = html.index("/* CORE_START */") + len("/* CORE_START */")
    end = html.index("/* CORE_END */")
    return html[start:end]


NODE_HARNESS = r"""
const fs = require('fs');
const vm = require('vm');
const corePath = process.argv[2];
const code = fs.readFileSync(corePath, 'utf8');
const ctx = { console };
vm.createContext(ctx);
vm.runInContext(
  code +
    "\n;globalThis.__core = { EVAL_LIMITS, CQS_LABELS, DEGRADATIONS, cqsLabel, degradationSpec, anchorCutoffHz, butterworthQs, hashStringSeed, mulberry32, shuffleWithSeed, extractSentenceId, extractSystemId, matchStimulusFile, buildMushraStimuli, roleScoresFromRow, checkCredibility, summarizeMushra, summarizeTuring, buildCsv, csvEscape, buildExportPayload, buildResultCsv, matchLoudnessGain };",
  ctx
);
const c = ctx.__core;
function assert(cond, msg) { if (!cond) { console.error('FAIL: ' + msg); process.exit(1); } }
function near(a, b, eps, msg) { assert(Math.abs(a - b) <= eps, msg + ' (' + a + ' vs ' + b + ')'); }

// 1) cqsLabel 경계
assert(c.cqsLabel(0) === '나쁨', '0 → 나쁨');
assert(c.cqsLabel(19) === '나쁨', '19 → 나쁨');
assert(c.cqsLabel(20) === '미흡', '20 → 미흡');
assert(c.cqsLabel(39.9) === '미흡', '39.9 → 미흡');
assert(c.cqsLabel(40) === '보통', '40 → 보통');
assert(c.cqsLabel(60) === '좋음', '60 → 좋음');
assert(c.cqsLabel(80) === '우수', '80 → 우수');
assert(c.cqsLabel(100) === '우수', '100 → 우수');

// 2) degradationSpec
assert(c.degradationSpec('none').cutoffHz === null && c.degradationSpec('none').snrDb === null, 'none');
assert(c.degradationSpec('phone35').cutoffHz === 3500, 'phone35 cutoff');
assert(c.degradationSpec('wide70').cutoffHz === 7000, 'wide70 cutoff');
assert(c.degradationSpec('noise18').snrDb === 18 && c.degradationSpec('noise18').cutoffHz === null, 'noise18 snr');
assert(c.degradationSpec('unknown').id === 'none', 'unknown → none');

// 3) anchorCutoffHz / butterworthQs
assert(c.anchorCutoffHz('low') === 3500 && c.anchorCutoffHz('anchor_7k') === 7000, 'anchorCutoffHz');
assert(c.anchorCutoffHz('anchor_3p5k') === 3500 && c.anchorCutoffHz('me') === null, 'anchorCutoffHz 2');
const qs = c.butterworthQs(12);
assert(qs.length === 12, 'qs length');
near(qs[0], 1 / (2 * Math.cos(Math.PI / 48)), 1e-9, 'qs first');
near(qs[11], 1 / (2 * Math.cos(23 * Math.PI / 48)), 1e-9, 'qs last');
assert(qs[11] > qs[0], 'qs increasing');

// 4) hash / shuffle 결정성
assert(c.hashStringSeed('a') === c.hashStringSeed('a'), 'hash deterministic');
assert(c.hashStringSeed('a') !== c.hashStringSeed('b'), 'hash differs');
const baseItems = ['a', 'b', 'c', 'd', 'e', 'f'];
const s1 = c.shuffleWithSeed(baseItems, 42);
const s2 = c.shuffleWithSeed(baseItems, 42);
const s3 = c.shuffleWithSeed(baseItems, 43);
assert(JSON.stringify(s1) === JSON.stringify(s2), 'shuffle deterministic');
assert(s1.slice().sort().join('') === baseItems.join(''), 'shuffle keeps items');
assert(JSON.stringify(s1) !== JSON.stringify(s3), 'different seed differs');
assert(baseItems.join('') === 'abcdef', 'shuffle does not mutate input');

// 5) 파일 이름 → 문장/시스템
const ids = ['s01', 's02', 's03'];
const sys = ['me', 'base', 'tuned', 'anchor_3p5k', 'anchor_7k'];
assert(c.extractSentenceId('me/s01.wav', ids) === 's01', 'sid from path');
assert(c.extractSystemId('me/s01.wav', sys) === 'me', 'sys from folder');
assert(c.extractSentenceId('base_s02.wav', ids) === 's02', 'sid from flat name');
assert(c.extractSystemId('base_s02.wav', sys) === 'base', 'sys from flat name');
assert(c.extractSentenceId('eval/me/read_s01_take02.wav', ids) === 's01', 'sid from take name');
assert(c.extractSystemId('eval/me/read_s01_take02.wav', sys) === 'me', 'sys from nested path');
assert(c.extractSystemId('anchors/anchor_3p5k/s01.wav', sys) === 'anchor_3p5k', 'anchor sys from folder');
assert(c.extractSentenceId('readme.txt', ids) === null, 'unknown sid is null');
assert(c.extractSystemId('s01.wav', sys) === null, 'unknown sys is null');
const m1 = c.matchStimulusFile('tuned/s03.wav', ids, sys);
assert(m1 && m1.sentenceId === 's03' && m1.systemId === 'tuned', 'matchStimulusFile');
assert(c.matchStimulusFile('misc/zz.wav', ids, sys) === null, 'unmatched is null');

// 6) buildMushraStimuli
const opts = { referenceId: 'me', ttsSystemIds: ['base', 'tuned'], includeLowAnchor: true, includeMidAnchor: true, seed: 42, sentenceId: 's01' };
const st = c.buildMushraStimuli(opts);
assert(st.length === 5, 'mushra stimuli count ' + st.length);
assert(st.map(x => x.slot).join(',') === '1,2,3,4,5', 'slots 1..5');
const keys = st.map(x => x.key).sort().join(',');
assert(keys === 'anchor_low,anchor_mid,hidden_ref,sys:base,sys:tuned', 'mushra keys ' + keys);
const low = st.find(x => x.key === 'anchor_low');
const mid = st.find(x => x.key === 'anchor_mid');
const href = st.find(x => x.key === 'hidden_ref');
const baseSt = st.find(x => x.key === 'sys:base');
assert(low.filterHz === 3500 && low.systemId === 'me' && low.role === 'anchor' && low.anchorKind === 'low', 'low anchor config');
assert(mid.filterHz === 7000 && mid.anchorKind === 'mid', 'mid anchor config');
assert(href.filterHz === null && href.role === 'hidden_ref' && href.systemId === 'me', 'hidden ref config');
assert(baseSt.systemId === 'base' && baseSt.role === 'system', 'system config');
const st2 = c.buildMushraStimuli(opts);
assert(st.map(x => x.key).join(',') === st2.map(x => x.key).join(','), 'mushra order deterministic');
const stPre = c.buildMushraStimuli(Object.assign({}, opts, { anchorSystemIds: { low: 'anchor_3p5k', mid: 'anchor_7k' } }));
const lowPre = stPre.find(x => x.key === 'anchor_low');
assert(lowPre.systemId === 'anchor_3p5k' && lowPre.filterHz === null, 'pre-generated anchor config');
const stNoAnchors = c.buildMushraStimuli(Object.assign({}, opts, { includeLowAnchor: false, includeMidAnchor: false }));
assert(stNoAnchors.length === 3, 'no anchors → 3 stimuli');
const stMany = c.buildMushraStimuli(Object.assign({}, opts, { ttsSystemIds: ['a', 'b', 'c', 'd', 'e'] }));
assert(stMany.length === 1 + 2 + 3, 'tts systems capped at 3 (' + stMany.length + ')');

// 7) checkCredibility
let cr = c.checkCredibility({ hidden_ref: 95, anchor_low: 4, systems: {} }, { hiddenRefMin: 90, anchorMax: 10 });
assert(cr.pass && cr.hiddenRefOk && cr.anchorOk === true && cr.reasons.length === 0, 'credibility pass');
cr = c.checkCredibility({ hidden_ref: 85, anchor_low: 4, systems: {} }, {});
assert(!cr.pass && cr.hiddenRefOk === false && cr.anchorOk === true, 'hidden ref low fails');
assert(cr.reasons.length === 1 && cr.reasons[0].indexOf('숨김 참조') >= 0, 'hidden ref reason');
cr = c.checkCredibility({ hidden_ref: 95, anchor_low: 15, systems: {} }, {});
assert(!cr.pass && cr.anchorOk === false && cr.hiddenRefOk === true, 'anchor high fails');
assert(cr.reasons[0].indexOf('3.5 kHz 앵커') >= 0, 'anchor reason');
cr = c.checkCredibility({ hidden_ref: 95, systems: {} }, {});
assert(cr.pass && cr.anchorOk === null && cr.notes.length === 1, 'anchor absent passes with note');
cr = c.checkCredibility({ hidden_ref: 80, anchor_low: 20 }, { hiddenRefMin: 80, anchorMax: 20 });
assert(cr.pass, 'custom thresholds boundary pass');

// 8) summarizeMushra
function mushraRow(sid, scores, hiddenRef, anchorLow, mid) {
  return {
    sentence_id: sid,
    scores: scores,
    stimuli: [
      { key: 'hidden_ref', role: 'hidden_ref', system_id: 'me', filter_hz: null },
      { key: 'anchor_low', role: 'anchor', anchor_kind: 'low', system_id: 'me', filter_hz: 3500 },
      { key: 'anchor_mid', role: 'anchor', anchor_kind: 'mid', system_id: 'me', filter_hz: 7000 },
      { key: 'sys:base', role: 'system', system_id: 'base', filter_hz: null },
      { key: 'sys:tuned', role: 'system', system_id: 'tuned', filter_hz: null }
    ]
  };
}
const rows = [
  mushraRow('s01', { hidden_ref: 97, anchor_low: 5, anchor_mid: 55, 'sys:base': 60, 'sys:tuned': 80 }),
  mushraRow('s02', { hidden_ref: 70, anchor_low: 30, anchor_mid: 50, 'sys:base': 70, 'sys:tuned': 90 }),
];
const ms = c.summarizeMushra(rows, { hiddenRefMin: 90, anchorMax: 10 });
assert(ms.perSystem.length === 2, 'perSystem length');
assert(ms.perSystem[0].systemId === 'tuned' && ms.perSystem[0].mean === 85 && ms.perSystem[0].n === 2, 'tuned mean sorted first');
assert(ms.perSystem[1].systemId === 'base' && ms.perSystem[1].mean === 65, 'base mean');
assert(ms.hiddenRefMean === 83.5 && ms.anchorLowMean === 17.5, 'means of hidden ref/anchor');
assert(ms.credibility.total === 2 && ms.credibility.passCount === 1, 'credibility count');
assert(ms.credibility.rows[0].pass === true && ms.credibility.rows[1].pass === false, 'credibility rows');
assert(ms.credibility.rows[1].reasons.length === 2, 's02 has two reasons');
const msJson = c.summarizeMushra(JSON.parse(JSON.stringify(rows)), {});
assert(msJson.credibility.passCount === 1, 'summarizeMushra works on exported JSON rows');

// 9) summarizeTuring
let ts = c.summarizeTuring([
  { sentence_id: 's01', correct: true }, { sentence_id: 's02', correct: false }, { sentence_id: 's03', correct: null }
]);
assert(ts.total === 3 && ts.correct === 1 && ts.incorrect === 1 && ts.undecided === 1 && ts.decided === 2, 'turing counts');
assert(ts.accuracy === 50 && ts.adjustedAccuracy === 50, 'turing 50%');
assert(ts.turingGrade === true, '50% is turing grade');
ts = c.summarizeTuring([{ correct: true }, { correct: true }, { correct: false }]);
near(ts.accuracy, 66.7, 0.05, 'turing 66.7%');
assert(ts.turingGrade === false, '66.7% is not turing grade');
ts = c.summarizeTuring([{ correct: true }, { correct: false }, { correct: false }, { correct: null }]);
near(ts.accuracy, 33.3, 0.05, 'turing 33.3%');
near(ts.adjustedAccuracy, 37.5, 0.05, 'turing adjusted 37.5%');
assert(ts.turingGrade === true, '33.3% is turing grade');
ts = c.summarizeTuring([]);
assert(ts.accuracy === null && ts.adjustedAccuracy === null && ts.turingGrade === false, 'empty turing summary');

// 10) CSV / export payload
assert(c.csvEscape('a,b') === '"a,b"', 'csv comma');
const quote = String.fromCharCode(34);
const quoted = quote + 'say ' + quote + quote + 'hi' + quote + quote + quote;
assert(c.csvEscape('say ' + quote + 'hi' + quote) === quoted, 'csv quotes');
assert(c.csvEscape('line1\nline2') === '"line1\nline2"', 'csv newline');
assert(c.csvEscape(null) === '', 'csv null');
const csv = c.buildCsv(['a', 'b'], [[1, 'x,y'], [2, 'z']]);
assert(csv === 'a,b\n1,"x,y"\n2,z\n', 'buildCsv text');
const payload = c.buildExportPayload({
  exportedAt: '2026-12-23T00:00:00Z',
  demo: false,
  session: { seed: 42, degradation: 'phone35' },
  thresholds: { hiddenRefMin: 90, anchorMax: 10 },
  mushraRows: rows,
  turingRows: [
    { sentence_id: 's01', tts_system_id: 'base', a: 'me', b: 'base', human_side: 'A', answer: 'A', correct: true, degradation: 'none', gain_match: true, demo: false, seed: 42 },
    { sentence_id: 's02', tts_system_id: 'base', a: 'base', b: 'me', human_side: 'B', answer: 'indistinguishable', correct: null, degradation: 'none', gain_match: true, demo: false, seed: 42 }
  ]
});
assert(payload.tool === 'korean-tts-kit eval-ui' && payload.version === 1, 'payload header');
assert(payload.thresholds.hidden_ref_min === 90 && payload.thresholds.anchor_3p5k_max === 10, 'payload thresholds');
assert(payload.mushra.summary.credibility.total === 2, 'payload mushra summary');
assert(payload.turing.summary.total === 2 && payload.turing.summary.accuracy === 100, 'payload turing summary');
const outCsv = c.buildResultCsv(payload);
const lines = outCsv.trim().split('\n');
assert(lines[0] === 'mode,sentence_id,item,role,score_0_100,answer,human_side,correct,degradation,gain_match,demo,seed', 'result csv header');
assert(lines.length === 1 + 5 * 2 + 2, 'result csv row count ' + lines.length);
assert(outCsv.indexOf('mushra,s01,sys:tuned,system:tuned,80') >= 0, 'mushra csv row');
assert(outCsv.indexOf('turing,s01,base,tts_vs_human,,A,A,true') >= 0, 'turing csv row');
assert(outCsv.indexOf('turing,s02,base,tts_vs_human,,indistinguishable,B,,') >= 0, 'turing undecided csv row');

// 11) matchLoudnessGain
assert(c.matchLoudnessGain(0.05, 0.1) === 2, 'gain 2x');
assert(c.matchLoudnessGain(0, 0.1) === 1, 'zero rms → 1');
assert(c.matchLoudnessGain(1e-9, 0.1) <= 20, 'gain clamped');

console.log('JS_CORE_OK');
"""


@unittest.skipUnless(NODE, "Node.js 가 없어 CORE JS 실행 검증을 건너뜁니다")
class EvalUiCoreNodeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="eval-ui-core-")
        self.tmp = Path(self._tmp.name)
        self.html = INDEX_HTML.read_text(encoding="utf-8")
        self.core_path = self.tmp / "core.js"
        self.core_path.write_text(extract_core(self.html), encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def test_core_syntax_node_check(self):
        proc = subprocess.run([NODE, "--check", str(self.core_path)], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_full_script_syntax_node_check(self):
        start = self.html.index("<script>") + len("<script>")
        end = self.html.index("</script>", start)
        script_path = self.tmp / "all.js"
        script_path.write_text(self.html[start:end], encoding="utf-8")
        proc = subprocess.run([NODE, "--check", str(script_path)], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_core_unit_functions(self):
        harness = self.tmp / "harness.js"
        harness.write_text(NODE_HARNESS, encoding="utf-8")
        proc = subprocess.run([NODE, str(harness), str(self.core_path)], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout}\nstderr={proc.stderr}")
        self.assertIn("JS_CORE_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
