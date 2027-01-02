#!/usr/bin/env python3
"""비교용 후보 워커(engines/qwen3_tts/worker.py)가 코어와의 계약과 안전 규칙을 지키는지 본다.

모델 자리에는 가짜를 넣는다. 진짜 모델 패키지, 가중치, GPU 는 여기서 확인하지 않는다.
코어가 쓰는 HttpVendorEngine 으로 실제 HTTP 로 붙는다.

실행: python3 -m unittest engines.test_qwen3_worker
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import math
import re
import sys
import tempfile
import threading
import time
import unittest
import wave
from array import array
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engines.base import EngineInputError, EngineUpstreamError, SynthesisRequest  # noqa: E402
from engines.http_vendor import HttpVendorEngine  # noqa: E402

FOLDER = ROOT / "engines" / "qwen3_tts"
ENGINE_NAMES = re.compile(r"voxcpm|openbmb|sovits|qwen|alibaba|torch", re.I)
RATE = 24000
SCRIPT = "참조 음성의 비밀 대본"


def load_worker():
    spec = importlib.util.spec_from_file_location("comparison_worker", FOLDER / "worker.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def tone(seconds: float = 4.0, hz: float = 220.0, rate: int = 16000, width: int = 2) -> bytes:
    out = io.BytesIO()
    samples = array("h", (int(9000 * math.sin(2 * math.pi * hz * i / rate)) for i in range(int(seconds * rate))))
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(width)
        wav.setframerate(rate)
        wav.writeframes(samples.tobytes() if width == 2 else b"\x80" * len(samples))
    return out.getvalue()


class OutOfMemoryError(Exception):
    """torch.cuda.OutOfMemoryError 의 대역. 워커는 이름으로 알아본다."""


class FakeSpeaker:
    """부른 값을 적어 두고 정한 길이의 소리를 낸다."""

    def __init__(self, folder: Path, device: str) -> None:
        self.prepared: list = []
        self.spoken: list = []
        self.released = 0
        self.seconds = 1.0
        self.error: Exception | None = None

    def prepare(self, reference):
        self.prepared.append(reference)
        return f"voice:{reference.id}"

    def speak(self, text, voice, seed, max_frames):
        self.spoken.append((text, voice, seed, max_frames))
        if self.error:
            raise self.error
        total = int(self.seconds * RATE)
        voiced = max(0, total - int(0.3 * RATE))  # 실제 음성처럼 끝에 0.3초 무음을 둔다
        out = [math.sin(i / 20) * 0.5 for i in range(voiced)] + [0.0] * (total - voiced)
        if text.endswith("  네."):  # 꼬리말까지 읽은 소리
            out += [math.sin(i / 20) * 0.5 for i in range(RATE // 5)] + [0.0] * (RATE // 10)
        return out, RATE

    def release(self) -> None:
        self.released += 1


class WorkerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.module = load_worker()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.model, self.refs = Path(folder.name) / "model", Path(folder.name) / "eval"
        (self.model / "speech_tokenizer").mkdir(parents=True)
        self.refs.mkdir()
        self.weights = {}
        for name in self.module.WEIGHTS:
            (self.model / name).write_bytes(name.encode())
            self.weights[name] = hashlib.sha256(name.encode()).hexdigest()
        self.reference_id = self.save_reference(tone())

    def save_reference(self, wav: bytes, script: str = SCRIPT) -> str:
        """studio_api.py 처럼 해시 이름의 파일과 포인터를 남긴다."""
        sha = hashlib.sha256(wav).hexdigest()[:12]
        (self.refs / f"ref_{sha}.wav").write_bytes(wav)
        (self.refs / f"ref_{sha}.txt").write_text(script + "\n", encoding="utf-8")
        (self.refs / "ref.current.json").write_text(json.dumps({"style": "ref", "file": f"ref_{sha}.wav"}), encoding="utf-8")
        return f"ref-{sha}"

    def start(self, *, load: bool = True, **options) -> HttpVendorEngine:
        options.setdefault("speaker", FakeSpeaker)
        options.setdefault("weights", self.weights)
        self.worker = self.module.Worker(self.model, self.refs, **options)
        self.output = io.StringIO()
        if load:
            with contextlib.redirect_stdout(self.output), contextlib.redirect_stderr(self.output):
                self.worker.load()
        server = self.module.make_server("127.0.0.1", 0, self.worker)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join()))
        return HttpVendorEngine(f"http://127.0.0.1:{server.server_port}")

    def refusal(self, engine: HttpVendorEngine, text: str = "안녕하세요.", **options) -> str:
        with contextlib.redirect_stderr(self.output), self.assertRaises(EngineUpstreamError) as caught:
            engine.synthesize(SynthesisRequest(text, options=options))
        self.assertEqual(caught.exception.kind, "http")
        return str(caught.exception)

    # --- 준비 상태 ---

    def test_it_is_ready_only_after_the_model_is_loaded(self) -> None:
        engine = self.start(load=False)
        self.assertFalse(engine.health()["ok"])
        self.assertIn("올리는 중", engine.health()["detail"])
        self.assertIn("HTTP 503", self.refusal(engine))
        with contextlib.redirect_stdout(self.output):
            self.worker.load()
        self.assertTrue(engine.health()["ok"])
        self.assertIn("미검증", engine.health()["detail"])

    def test_missing_or_different_weights_are_never_loaded(self) -> None:
        def explode(*_args):
            raise AssertionError("확인하지 않은 가중치를 올렸다")

        (self.model / "model.safetensors").write_bytes(b"other version")
        self.assertIn("확인한 버전과 다르", self.start(speaker=explode).health()["detail"])
        (self.model / "model.safetensors").unlink()
        self.assertIn("모델 파일이 없다", self.start(speaker=explode).health()["detail"])

    def test_the_pinned_weights_are_the_reviewed_ones(self) -> None:
        self.assertEqual(set(self.module.WEIGHTS), {"model.safetensors", "speech_tokenizer/model.safetensors"})
        revision = "5d83992436eae1d760afd27aff78a71d676296fc"
        for path in (ROOT / "research" / "sources.lock.tsv", FOLDER / "README.md", FOLDER / "worker.py"):
            self.assertIn(revision, path.read_text(encoding="utf-8"), path)

    def test_a_load_failure_keeps_the_server_and_hides_the_reason(self) -> None:
        def broken(*_args):
            raise RuntimeError("torch says /app/model/qwen is broken")

        detail = self.start(speaker=broken).health()["detail"]
        self.assertIn("워커의 로그", detail)
        self.assertNotRegex(detail, ENGINE_NAMES)
        self.assertIn("is broken", self.output.getvalue())

    # --- 참조 음성 ---

    def test_only_the_registered_reference_id_is_accepted(self) -> None:
        engine = self.start()
        field = engine.options_schema()["properties"]["reference"]
        self.assertEqual((field["enum"], field["default"]), ([self.reference_id], self.reference_id))
        for wrong in ("/etc/passwd", "../ref.wav", "ref", "https://example.com/a.wav", "ref-000000000000", 1, None):
            with self.subTest(wrong):
                with self.assertRaises(EngineInputError):  # 코어의 스키마 검사
                    engine.synthesize(SynthesisRequest("가", options={"reference": wrong}))
                with self.assertRaises(EngineInputError):  # 코어를 거치지 않아도 워커가 거절한다
                    engine._post_synthesize({"text": "가", "style": "", "options": {"reference": wrong}})
        self.assertEqual(self.worker.speaker.spoken, [])

    def test_a_new_reference_changes_the_id_and_the_voice(self) -> None:
        engine = self.start()
        for _ in range(2):
            engine.synthesize(SynthesisRequest("가"))
        self.assertEqual(len(self.worker.speaker.prepared), 1)  # 같은 참조는 한 번만 준비한다
        new = self.save_reference(tone(hz=330))
        self.assertNotEqual(new, self.reference_id)
        with self.assertRaises(EngineInputError):
            engine._post_synthesize({"text": "가", "options": {"reference": self.reference_id}})
        engine._post_synthesize({"text": "가", "options": {"reference": new}})
        self.assertEqual([item.id for item in self.worker.speaker.prepared], [self.reference_id, new])
        self.assertEqual(self.worker.speaker.prepared[-1].text, SCRIPT)

    def test_it_reads_the_same_reference_as_the_default_worker(self) -> None:
        from engines.gpt_sovits.adapter import resolve_reference

        cases = {
            "포인터": lambda: None,
            "포인터 없음": lambda: (self.refs / "ref.current.json").unlink(),
            "포인터가 밖을 가리킴": lambda: (self.refs / "ref.current.json").write_text('{"file": "../ref_000000000000.wav"}', encoding="utf-8"),
            "깨진 포인터": lambda: (self.refs / "ref.current.json").write_text("[]", encoding="utf-8"),
        }
        (self.refs / "ref.wav").write_bytes(tone(hz=440))
        (self.refs / "ref.txt").write_text("예전 이름의 대본", encoding="utf-8")
        for name, change in cases.items():
            with self.subTest(name):
                change()
                mine, theirs = self.module.current_reference(self.refs), resolve_reference(self.refs, "ref")
                self.assertEqual((mine.audio, mine.text), theirs)

    def test_a_reference_the_default_worker_would_refuse_is_refused_here_too(self) -> None:
        cases = {"짧음": (tone(2.0), SCRIPT), "긺": (tone(11.0), SCRIPT), "8비트": (tone(width=1), SCRIPT), "WAV 아님": (b"x", SCRIPT), "대본 없음": (tone(), " ")}
        engine = self.start()
        for name, (wav, script) in cases.items():
            with self.subTest(name):
                self.save_reference(wav, script)
                self.assertFalse(engine.health()["ok"])
                self.assertIn("HTTP 503", self.refusal(engine))
                self.assertNotIn("reference", self.worker.capabilities()["options_schema"]["properties"])

    # --- 합성 ---

    def test_the_core_gets_a_16_bit_wav(self) -> None:
        engine = self.start()
        with wave.open(io.BytesIO(engine.synthesize(SynthesisRequest(" 안녕하세요. ", options={"seed": 7})))) as wav:
            self.assertEqual((wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getnframes()), (1, 2, RATE, int(0.95 * RATE)))  # 말 0.7초 + 남긴 간격 0.25초
            self.assertAlmostEqual(max(array("h", wav.readframes(RATE))) / 32767, 0.5, places=2)
        text, voice, seed, frames = self.worker.speaker.spoken[-1]
        self.assertEqual((text, voice, seed), ("안녕하세요.  네.", f"voice:{self.reference_id}", 7))
        self.assertEqual(frames, self.module.frame_limit("안녕하세요."))

    def test_loud_samples_are_limited_instead_of_wrapping(self) -> None:
        with wave.open(io.BytesIO(self.module.to_wav([2.0, -2.0, 0.0], RATE))) as wav:
            self.assertEqual(list(array("h", wav.readframes(3))), [32767, -32767, 0])

    def test_a_sound_that_never_ends_is_an_error_not_a_cut_wav(self) -> None:
        engine = self.start()
        limit = self.module.frame_limit("가")
        self.worker.speaker.seconds = (limit - 1) / self.module.FRAMES_PER_SEC
        self.assertIn("끝나지 않아", self.refusal(engine, "가"))
        self.worker.speaker.seconds = (limit - 2) / self.module.FRAMES_PER_SEC
        self.assertTrue(engine.synthesize(SynthesisRequest("가")))

    def test_the_model_gets_the_spoken_form(self) -> None:
        engine = self.start()
        engine.synthesize(SynthesisRequest("굳이 같이"))
        self.assertEqual(self.worker.speaker.spoken[-1][0], "구지 가치.  네.")

    def test_a_missing_end_mark_is_added_without_changing_the_limit(self) -> None:
        engine = self.start()
        for written, spoken in {"안녕": "안녕.", "안녕.": "안녕.", "안녕!": "안녕!", "안녕?": "안녕?", "안녕…": "안녕…", "안녕。": "안녕。"}.items():
            with self.subTest(written):
                engine.synthesize(SynthesisRequest(written))
                text, _, _, frames = self.worker.speaker.spoken[-1]
                self.assertEqual((text, frames), (spoken + "  네.", self.module.frame_limit(written)))

    def speak_without_a_gap(self, seconds: float = 0.0) -> None:
        """꼬리말을 잘라낼 간격이 없는 소리를 내는 모델."""
        fake = self.worker.speaker

        def speak(text, voice, seed, max_frames):
            fake.spoken.append((text, voice, seed, max_frames))
            time.sleep(seconds)
            return [math.sin(i / 20) * 0.5 for i in range(RATE // 2)] + [0.0] * (RATE // 10), RATE

        fake.speak = speak

    def test_a_missing_gap_retries_with_other_seeds_then_reads_without_the_sentinel(self) -> None:
        engine = self.start()
        self.speak_without_a_gap()
        engine.synthesize(SynthesisRequest("안녕", options={"seed": 2**31 - 2}))
        self.assertEqual([(text, seed) for text, _, seed, _ in self.worker.speaker.spoken],
                         [("안녕.  네.", 2**31 - 2), ("안녕.  네.", 2**31 - 1), ("안녕.  네.", 0), ("안녕.", 2**31 - 2)])

    def test_slow_attempts_are_not_retried(self) -> None:
        engine = self.start()
        self.module.RETRY_BUDGET_SEC = 0.01
        self.speak_without_a_gap(0.05)
        engine.synthesize(SynthesisRequest("안녕"))
        self.assertEqual([text for text, *_ in self.worker.speaker.spoken], ["안녕.  네.", "안녕."])

    def test_a_wave_cut_mid_sound_is_an_error(self) -> None:
        engine = self.start()
        self.worker.speaker.speak = lambda *_args: ([math.sin(i / 20) * 0.5 for i in range(RATE)], RATE)
        self.assertIn("잘려", self.refusal(engine))

    def test_a_broken_request_is_the_callers_fault(self) -> None:
        engine = self.start()
        cases = [{}, [], {"text": " "}, {"text": 1}, {"text": "가", "options": []}, {"text": "가", "style": "sad"},
                 {"text": "가" * 201}, *({"text": "가", "options": {"seed": seed}} for seed in (-1, 2**31, 1.5, True, "1")),
                 {"text": "가", "options": {"ref_audio": "/app/reference/ref.wav"}}]
        for payload in cases:
            with self.subTest(str(payload)[:60]), self.assertRaises(EngineInputError):
                engine._post_synthesize(payload)
        self.assertEqual(self.worker.speaker.spoken, [])

    def test_a_failure_frees_the_gpu_and_leaks_nothing(self) -> None:
        engine = self.start()
        for error, expected in ((OutOfMemoryError("CUDA"), "GPU 메모리가 모자란다"), (ValueError("몰래 읽은 글"), "소리를 만들지 못했다")):
            with self.subTest(expected):
                self.worker.speaker.error = error
                message = self.refusal(engine, "몰래 읽은 글")
                self.assertIn(expected, message)
                self.assertNotRegex(message, ENGINE_NAMES)
        self.assertEqual(self.worker.speaker.released, 2)
        self.assertIn("ValueError", self.output.getvalue())
        for secret in ("몰래 읽은 글", SCRIPT):
            self.assertNotIn(secret, self.output.getvalue())
        self.worker.speaker.error = None
        self.assertTrue(engine.synthesize(SynthesisRequest("가")))  # 한 번 실패해도 다음 요청은 된다

    def test_not_a_number_is_a_failure(self) -> None:
        engine = self.start()
        self.worker.speaker.speak = lambda *_args: ([0.1, float("nan")], RATE)
        self.assertIn("HTTP 500", self.refusal(engine))

    def test_the_user_never_sees_an_engine_name(self) -> None:
        engine = self.start()
        shown = [json.dumps(engine.describe(), ensure_ascii=False), str(engine.health()), self.output.getvalue()]
        self.assertIn("미검증", engine.capabilities()["display_name"])
        for text in shown:
            self.assertNotRegex(text, ENGINE_NAMES)


class PronunciationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.module = load_worker()

    def test_palatalization_is_written_as_it_sounds(self) -> None:
        cases = {"굳이": "구지", "같이 가요": "가치 가요", "닫혀": "다쳐", "붙였다": "부쳤다", "해돋이": "해도지", "밭이": "바치"}
        for written, spoken in cases.items():
            with self.subTest(written):
                self.assertEqual(self.module.palatalize(written), spoken)
                self.assertEqual(self.module.palatalize(spoken), spoken)

    def test_exceptions_and_separate_words_are_kept(self) -> None:
        for text in ("홑이불", "밭이랑", "곧이어", "같은 이유", "솥 이름", "마디", "Hello 123"):
            with self.subTest(text):
                self.assertEqual(self.module.palatalize(text), text)


class TailTests(unittest.TestCase):
    def setUp(self) -> None:
        self.module = load_worker()
        self.voice = [math.sin(i / 20) * 0.5 for i in range(RATE)]

    def test_a_wave_that_stops_mid_sound_is_detected(self) -> None:
        self.assertTrue(self.module.ends_abruptly(self.voice, RATE))
        self.assertFalse(self.module.ends_abruptly(self.voice + [0.0] * 480, RATE))
        self.assertFalse(self.module.ends_abruptly([0.0] * RATE, RATE))

    def test_a_short_tail_is_padded_to_a_quarter_second(self) -> None:
        out = self.module.pad_tail(self.voice + [0.0] * 480, RATE)
        self.assertEqual(len(out), RATE + RATE // 4)
        self.assertEqual(out[-RATE // 4:], [0.0] * (RATE // 4))
        self.assertEqual(out[:RATE - 480], self.voice[:RATE - 480])

    def test_a_weak_ending_sound_is_not_faded(self) -> None:
        weak = [math.sin(i / 3) * 0.5 * 10 ** (-40 / 20) for i in range(RATE // 10)]  # -40dB 의 ㅅ, ㅎ 자리
        out = self.module.pad_tail(self.voice + weak, RATE)
        self.assertEqual(out[:len(self.voice) + len(weak)], self.voice + weak)
        self.assertEqual(len(out), len(self.voice) + len(weak) + RATE // 4)

    def test_a_long_tail_and_silence_keep_their_length(self) -> None:
        long_tail = self.voice + [0.0] * (RATE // 2)
        self.assertEqual(len(self.module.pad_tail(long_tail, RATE)), len(long_tail))
        self.assertEqual(self.module.pad_tail([0.0] * 100, RATE), [0.0] * 100)


class SentinelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.module = load_worker()

    @staticmethod
    def sound(seconds: float) -> list[float]:
        return [math.sin(i / 20) * 0.5 for i in range(int(RATE * seconds))]

    @staticmethod
    def quiet(seconds: float) -> list[float]:
        return [0.0] * int(RATE * seconds)

    def test_the_sentinel_is_cut_at_the_gap(self) -> None:
        speech = self.sound(1.0)
        out = self.module.trim_sentinel(speech + self.quiet(0.4) + self.sound(0.3) + self.quiet(0.1), RATE)
        self.assertEqual(out, speech + self.quiet(0.25))

    def test_noise_after_the_sentinel_does_not_keep_it(self) -> None:
        speech = self.sound(1.0)
        samples = speech + self.quiet(0.2) + self.sound(0.3) + self.quiet(0.4) + self.sound(0.05)
        self.assertEqual(self.module.trim_sentinel(samples, RATE), speech + self.quiet(0.2))

    def test_without_a_clean_gap_nothing_is_cut(self) -> None:
        cases = {
            "간격이 짧다": self.sound(1.0) + self.quiet(0.1) + self.sound(0.3),
            "뒤 토막이 길다": self.sound(1.0) + self.quiet(0.3) + self.sound(1.5),
            "무음이 없다": self.sound(1.0),
            "소리가 없다": self.quiet(1.0),
            "앞이 비었다": self.quiet(0.3) + self.sound(0.3),
        }
        for name, samples in cases.items():
            with self.subTest(name):
                self.assertIsNone(self.module.trim_sentinel(samples, RATE))

    def test_the_model_hears_the_reference_with_trailing_silence(self) -> None:
        heard = {}

        class Model:
            def create_voice_clone_prompt(self, *, ref_audio, ref_text):
                with wave.open(ref_audio, "rb") as wav:
                    heard.update(params=wav.getparams(), data=wav.readframes(wav.getnframes()), text=ref_text)
                return "voice"

        with tempfile.TemporaryDirectory() as folder:
            audio = Path(folder) / "ref.wav"
            audio.write_bytes(tone())
            speaker = self.module.Speaker.__new__(self.module.Speaker)
            speaker.model = Model()
            self.assertEqual(speaker.prepare(self.module.Reference("ref-x", audio, SCRIPT)), "voice")
            self.assertEqual(audio.read_bytes(), tone())  # 원본은 그대로다
        with wave.open(io.BytesIO(tone()), "rb") as wav:
            original = wav.readframes(wav.getnframes())
        self.assertEqual(heard["data"], original + bytes(16000))  # 16kHz 16-bit 0.5초
        self.assertEqual((heard["params"].nchannels, heard["params"].framerate, heard["text"]), (1, 16000, SCRIPT))


class ImageTests(unittest.TestCase):
    def test_nothing_is_downloaded_at_build_or_start(self) -> None:
        text = (FOLDER / "Dockerfile").read_text(encoding="utf-8")
        steps = "\n".join(line for line in text.splitlines() if not line.startswith("#"))
        code = (FOLDER / "worker.py").read_text(encoding="utf-8")
        self.assertIn("HF_HUB_OFFLINE=1", steps)
        self.assertRegex(steps, r"qwen-tts==0\.1\.1 torch==\S+ torchaudio==\S+")
        self.assertNotRegex(steps + code, r"snapshot_download|hf download|huggingface-cli|curl|wget|https?://(?!127\.0\.0\.1)")
        self.assertIn("local_files_only=True", code)
        for name in ("Dockerfile", "README.md", "worker.py"):
            self.assertIn("미검증", (FOLDER / name).read_text(encoding="utf-8"), name)


if __name__ == "__main__":
    unittest.main()
