#!/usr/bin/env python3
"""eval_tts.py 의 회귀 테스트.

실제 GPT-SoVITS 와 faster-whisper 는 쓰지 않는다. 합성은 api_v2.py 와 같은 주소로 답하는
가짜 HTTP 서버로, 전사는 가짜 모듈로 대신하고 우리 쪽 입출력과 계산만 확인한다.
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import tempfile
import threading
import unittest
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

from test_pipeline import read_jsonl, run_script, write_wav

SCRIPTS = Path(__file__).resolve().parent
EVAL = SCRIPTS / "eval_tts.py"
SENTENCES = SCRIPTS / "eval_sentences_ko.tsv"


def wav_bytes(seconds: float = 1.0, rate: int = 32000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(b"\x00\x00" * int(rate * seconds))
    return buf.getvalue()


class TempDirTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write_sentences(self, *rows: tuple[str, str, str, str]) -> Path:
        path = self.root / "sentences.tsv"
        lines = ["prompt_id\tcategory\ttext\treading", *("\t".join(r) for r in rows)]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path


class EvalSentencesTests(unittest.TestCase):
    def test_every_digit_or_latin_sentence_has_a_spoken_form(self) -> None:
        # given: ASR 이 숫자와 영어를 한글로도 원래 글자로도 적으므로 두 표기가 모두 필요하다.
        header, *lines = SENTENCES.read_text(encoding="utf-8").splitlines()
        rows = [dict(zip(header.split("\t"), line.split("\t"))) for line in lines]
        # when
        missing = [
            r["prompt_id"]
            for r in rows
            if re.search(r"[0-9A-Za-z]", r["text"]) and (not r["reading"] or re.search(r"[0-9A-Za-z]", r["reading"]))
        ]
        # then
        self.assertEqual(missing, [])
        self.assertEqual(len({r["prompt_id"] for r in rows}), len(rows))


class ReportTests(TempDirTest):
    def write_asr(self, system: str, heard: dict[str, str]) -> Path:
        folder = self.root / system
        folder.mkdir()
        (folder / "asr.jsonl").write_text(
            "".join(json.dumps({"prompt_id": k, "asr_text": v}, ensure_ascii=False) + "\n" for k, v in heard.items()),
            encoding="utf-8",
        )
        return folder

    def report(self, sentences: Path, *systems: Path) -> subprocess.CompletedProcess:
        args: list[object] = ["report", "--sentences", sentences]
        for folder in systems:
            args += ["--system", f"{folder.name}={folder}"]
        return run_script(EVAL, *args, cwd=self.root)

    def test_table_shows_error_rate_per_category(self) -> None:
        # given: 의문문 10자 중 1자를 틀리게 들었다. 띄어쓰기와 문장부호는 틀린 것으로 세지 않는다.
        sentences = self.write_sentences(
            ("s1", "평서", "비가 와서 우산을 챙겼어요.", ""), ("q1", "의문", "어디로 가면 될까요 지금?", "")
        )
        base = self.write_asr("base", {"s1": "비가와서 우산을 챙겼어요", "q1": "어디로 가면 뒬까요, 지금"})
        # when
        res = self.report(sentences, base)
        # then
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("| 평서 | 1 | 0.0% |", res.stdout)
        self.assertIn("| 의문 | 1 | 10.0% |", res.stdout)

    def test_digits_and_spoken_form_are_both_correct(self) -> None:
        # given: 같은 소리를 한 시스템에서는 숫자로, 다른 시스템에서는 한글로 받아 적었다.
        sentences = self.write_sentences(("n1", "숫자", "3시에 만나요.", "세 시에 만나요."))
        digits = self.write_asr("digits", {"n1": "3시에 만나요"})
        hangul = self.write_asr("hangul", {"n1": "세 시에 만나요"})
        # when
        res = self.report(sentences, digits, hangul)
        # then
        self.assertIn("| 숫자 | 1 | 0.0% | 0.0% |", res.stdout)

    def test_sentences_heard_as_digits_are_listed_for_listening(self) -> None:
        # given: ASR 은 "세 시"도 "삼 시"도 "3시"로 적으므로 0%여도 바르게 읽었는지 알 수 없다.
        sentences = self.write_sentences(("n1", "숫자", "3시에 만나요.", "세 시에 만나요."), ("s1", "평서", "좋아요.", ""))
        base = self.write_asr("base", {"n1": "3시에 만나요", "s1": "좋아요"})
        # when
        res = self.report(sentences, base)
        # then
        self.assertRegex(res.stdout, r"숫자로 적혀.*: n1\n")

    def test_difference_interval_separates_real_change_from_noise(self) -> None:
        # given: good 은 모두 맞고, bad 는 모든 문장에서 한 글자씩 틀리고, lucky 는 한 문장만 틀렸다.
        rows = [(f"s{i:02d}", "평서", "가나다라마바사아자차", "") for i in range(20)]
        sentences = self.write_sentences(*rows)
        good = self.write_asr("good", {r[0]: r[2] for r in rows})
        bad = self.write_asr("bad", {r[0]: "가나다라마바사아자카" for r in rows})
        lucky = self.write_asr("lucky", {r[0]: ("가나다라마바사아자카" if r[0] == "s00" else r[2]) for r in rows})
        # when
        real, noise = self.report(sentences, good, bad), self.report(sentences, good, lucky)
        # then
        self.assertIn("bad − good: +10.0%p (95% 구간 +10.0 ~ +10.0)", real.stdout)
        self.assertIn("구분되지 않는다", noise.stdout)
        self.assertNotIn("구분되지 않는다", real.stdout)

    def test_only_shared_sentences_are_compared(self) -> None:
        # given: 한 시스템에 문장 하나가 빠져 있다.
        sentences = self.write_sentences(("s1", "평서", "좋아요.", ""), ("s2", "평서", "싫어요.", ""))
        full = self.write_asr("full", {"s1": "좋아요", "s2": "전혀 다른 말"})
        part = self.write_asr("part", {"s1": "좋아요"})
        # when
        res = self.report(sentences, full, part)
        # then: 빠진 문장 때문에 full 만 나빠 보이지 않는다.
        self.assertIn("| 전체 | 1 | 0.0% | 0.0% |", res.stdout)
        self.assertIn("s2", res.stderr)

    def test_audio_changed_after_transcription_is_reported(self) -> None:
        # given: old 는 받아 적은 뒤에 음성을 다시 만들었고, new 는 음성을 만든 뒤에 받아 적었다.
        sentences = self.write_sentences(("s1", "평서", "좋아요.", ""))
        old, new = self.write_asr("old", {"s1": "좋아요"}), self.write_asr("new", {"s1": "좋아요"})
        for folder in (old, new):
            write_wav(folder / "s1.wav", 0.1)
        os.utime(old / "asr.jsonl", (0, 0))
        os.utime(new / "s1.wav", (0, 0))
        # when
        res = self.report(sentences, old, new)
        # then
        self.assertIn(f"transcribe 를 다시 실행한다: {old}", res.stderr)
        self.assertNotIn(str(new), res.stderr)

    def test_no_result_file_exits_2(self) -> None:
        sentences = self.write_sentences(("s1", "평서", "좋아요.", ""))
        res = self.report(sentences, self.root / "nothing")
        self.assertEqual(res.returncode, 2)
        self.assertIn("transcribe", res.stderr)


class FakeGptSovits(BaseHTTPRequestHandler):
    """api_v2.py 의 /tts, /set_gpt_weights, /set_sovits_weights 만 흉내 낸다."""

    calls: list[tuple[str, dict]] = []
    refuse = False

    def do_GET(self) -> None:
        url = urlparse(self.path)
        self.calls.append((url.path, {k: v[0] for k, v in parse_qs(url.query).items()}))
        self.reply(200, b'{"message": "success"}')

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.calls.append((self.path, body))
        if self.refuse:
            self.reply(400, json.dumps({"message": "tts failed", "Exception": "CUDA out of memory"}).encode())
        else:
            self.reply(200, wav_bytes())

    def reply(self, code: int, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


class SynthTests(TempDirTest):
    def setUp(self) -> None:
        super().setUp()
        FakeGptSovits.calls, FakeGptSovits.refuse = [], False
        server = ThreadingHTTPServer(("127.0.0.1", 0), FakeGptSovits)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.api = f"http://127.0.0.1:{server.server_port}"
        self.sentences = self.write_sentences(("s1", "평서", "좋아요.", ""), ("n1", "숫자", "3시에 만나요.", "세 시에 만나요."))
        write_wav(self.root / "ref.wav", 5.0)

    def synth(self, *extra: object) -> subprocess.CompletedProcess:
        return run_script(
            EVAL, "synth",
            "--sentences", self.sentences,
            "--api", self.api,
            "--ref-audio", "ref.wav",
            "--ref-text", "참조 음성에서 말한 문장입니다.",
            "--out-dir", self.root / "base",
            *extra,
            cwd=self.root,
        )

    def test_each_sentence_is_saved_under_its_id(self) -> None:
        res = self.synth()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(sorted(p.name for p in (self.root / "base").glob("*.wav")), ["n1.wav", "s1.wav"])
        # 서버는 자기 폴더에서 파일을 찾으므로 참조 음성은 절대 경로로 보내야 한다.
        path, body = FakeGptSovits.calls[0]
        self.assertEqual((path, body["text"], body["text_lang"]), ("/tts", "좋아요.", "ko"))
        self.assertEqual(Path(body["ref_audio_path"]), (self.root / "ref.wav").resolve())

    def test_the_server_gets_the_reading_and_the_run_keeps_it(self) -> None:
        # given: reading 열은 채점할 때만 쓰는 정답이다. 일부러 틀리게 적어 두면 어느 것을 보냈는지 드러난다.
        sentences = self.write_sentences(
            ("n1", "숫자", "모두 12만 8천 원입니다.", "정답 열입니다."), ("s1", "평서", "좋아요.", ""),
        )
        # when
        res = self.synth("--sentences", str(sentences))
        # then
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual([body["text"] for _, body in FakeGptSovits.calls], ["모두 십이만 팔천 원입니다.", "좋아요."])
        run = json.loads((self.root / "base" / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(run["read_as"], {"n1": "모두 십이만 팔천 원입니다."})

    def test_weights_are_loaded_first_and_recorded(self) -> None:
        # when: 미세조정한 가중치로 바꿔서 합성한다.
        res = self.synth("--sovits-weights", "SoVITS_weights/me.pth", "--gpt-weights", "GPT_weights/me.ckpt")
        # then
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(
            FakeGptSovits.calls[:2],
            [
                ("/set_sovits_weights", {"weights_path": "SoVITS_weights/me.pth"}),
                ("/set_gpt_weights", {"weights_path": "GPT_weights/me.ckpt"}),
            ],
        )
        run = json.loads((self.root / "base" / "run.json").read_text(encoding="utf-8"))
        self.assertEqual((run["sovits_weights"], run["gpt_weights"]), ("SoVITS_weights/me.pth", "GPT_weights/me.ckpt"))

    def test_reference_outside_3_to_10_seconds_stops_before_calling_server(self) -> None:
        write_wav(self.root / "ref.wav", 2.0)
        res = self.synth()
        self.assertEqual((res.returncode, FakeGptSovits.calls), (2, []))
        self.assertIn("3–10초", res.stderr)

    def test_old_results_are_not_mixed_with_new_ones(self) -> None:
        # given: 다른 설정으로 만든 결과가 이미 있다.
        write_wav(self.root / "base" / "s1.wav", 1.0)
        # when / then
        res = self.synth()
        self.assertEqual((res.returncode, FakeGptSovits.calls), (2, []))
        self.assertEqual(self.synth("--overwrite").returncode, 0)

    def test_old_transcripts_are_not_scored_as_the_new_voice(self) -> None:
        # given: 이전 합성을 받아 적은 결과가 남아 있다.
        old = self.root / "base" / "asr.jsonl"
        old.parent.mkdir()
        old.write_text('{"prompt_id": "s1", "asr_text": "이전 음성"}\n', encoding="utf-8")
        # when
        self.assertEqual(self.synth("--overwrite").returncode, 0)
        # then
        self.assertFalse(old.exists())

    def test_server_refusal_shows_reason_and_exits_1(self) -> None:
        FakeGptSovits.refuse = True
        res = self.synth()
        self.assertEqual(res.returncode, 1)
        self.assertIn("CUDA out of memory", res.stderr)

    def test_server_not_running_exits_1(self) -> None:
        self.api = "http://127.0.0.1:9"
        res = self.synth()
        self.assertEqual(res.returncode, 1)
        self.assertIn("api_v2.py", res.stderr)


class TranscribeTests(TempDirTest):
    def transcribe(self, folder: Path, sentences: Path) -> subprocess.CompletedProcess:
        # 가짜 faster_whisper: 들은 말 대신 파일 이름을 돌려준다.
        stub = self.root / "stub"
        stub.mkdir()
        (stub / "faster_whisper.py").write_text(
            "import os, types\n"
            "class WhisperModel:\n"
            "    def __init__(self, *a, **k): pass\n"
            "    def transcribe(self, path, **k):\n"
            "        return [types.SimpleNamespace(text=os.path.basename(path))], None\n",
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"PYTHONPATH": str(stub)}):
            return run_script(EVAL, "transcribe", "--wav-dir", folder, "--sentences", sentences, cwd=self.root)

    def test_last_take_of_each_sentence_is_used(self) -> None:
        # given: 녹음기가 만든 이름과 synth 가 만든 이름이 섞여 있고, 문장 번호에 '_' 가 있다.
        sentences = self.write_sentences(("105_003_1", "평서", "좋아요.", ""), ("s1", "평서", "싫어요.", ""))
        for name in ("read_105_003_1_take01", "read_105_003_1_take02", "s1", "unrelated"):
            write_wav(self.root / "me" / f"{name}.wav", 0.1)
        # when
        res = self.transcribe(self.root / "me", sentences)
        # then
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(
            read_jsonl(self.root / "me" / "asr.jsonl"),
            [
                {"prompt_id": "105_003_1", "asr_text": "read_105_003_1_take02.wav"},
                {"prompt_id": "s1", "asr_text": "s1.wav"},
            ],
        )

    def test_recording_belongs_to_the_longest_matching_id(self) -> None:
        # given: prepare_prompts.py 는 번호가 겹치면 _2 를 붙이므로 한 번호가 다른 번호를 품을 수 있다.
        sentences = self.write_sentences(("q01", "의문", "좋아요?", ""), ("q01_2", "의문", "싫어요?", ""))
        for name in ("q01", "q01_2"):
            write_wav(self.root / "me" / f"{name}.wav", 0.1)
        # when
        res = self.transcribe(self.root / "me", sentences)
        # then
        self.assertEqual(res.returncode, 0, res.stderr)
        heard = {r["prompt_id"]: r["asr_text"] for r in read_jsonl(self.root / "me" / "asr.jsonl")}
        self.assertEqual(heard, {"q01": "q01.wav", "q01_2": "q01_2.wav"})

    def test_recordings_left_out_are_named(self) -> None:
        # given: 한 문장을 그냥 읽은 녹음과 따라 읽은 녹음이 함께 있다.
        sentences = self.write_sentences(("s1", "평서", "좋아요.", ""))
        for name in ("read_s1_take01", "shadow_s1_take01"):
            write_wav(self.root / "me" / f"{name}.wav", 0.1)
        # when
        res = self.transcribe(self.root / "me", sentences)
        # then: 받아 적지 않은 녹음이 확인된 것처럼 지나가지 않는다.
        self.assertIn("read_s1_take01.wav", res.stderr)
        self.assertNotIn("shadow_s1_take01.wav", res.stderr)

    def test_folder_without_matching_wav_exits_2(self) -> None:
        sentences = self.write_sentences(("s1", "평서", "좋아요.", ""))
        write_wav(self.root / "me" / "unrelated.wav", 0.1)
        res = self.transcribe(self.root / "me", sentences)
        self.assertEqual(res.returncode, 2)
        self.assertIn("문장 번호", res.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
