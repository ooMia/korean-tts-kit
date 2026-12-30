#!/usr/bin/env python3
"""engine.py 의 테스트. api_v2.py 자리에는 같은 주소로 답하는 가짜 서버를 실제 프로세스로 띄운다."""

from __future__ import annotations

import socket
import subprocess
import sys
import threading
import time
import unittest

import engine
import registry
from fakes import FakeEngine, make_wav, said, voice_of, write
from fixtures import ProjectTest
from registry import InputError, Lock, NotNow


def is_open(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


class MeasureTests(unittest.TestCase):
    def test_reports_length_loudness_and_the_longest_clipped_run(self) -> None:
        seconds, loudness, clipped = engine.measure(make_wav("안녕하세요", seconds=2.0))
        self.assertAlmostEqual(seconds, 2.0, places=2)
        self.assertAlmostEqual(loudness, -16.5, delta=1)
        self.assertEqual(clipped, 0)
        self.assertGreater(engine.measure(make_wav("안녕하세요", clipped=True))[2], 30)

    def test_silence_is_far_below_speech(self) -> None:
        self.assertLess(engine.measure(make_wav("", 0, 1.0, level=0.0))[1], -90)

    def test_something_that_is_not_a_wav_is_an_audio_error(self) -> None:
        for data in (b"", b"RIFF", b'{"message": "success"}', make_wav("", 0, 0.0)):
            with self.subTest(data=data[:8]), self.assertRaises(engine.EngineError) as caught:
                engine.measure(data)
            self.assertEqual(caught.exception.kind, "audio")


class VoiceTest(ProjectTest):
    """참조 음성이 있는 프로젝트."""

    def setUp(self) -> None:
        super().setUp()
        (self.project.data / "eval").mkdir(parents=True)
        (self.project.data / "eval/ref.wav").write_bytes(make_wav("참조 음성입니다", seconds=4.0))
        write(self.project.data / "eval/ref.txt", "참조 음성입니다\n")


class SpeakTests(VoiceTest):
    def speak(self, **behaviour) -> bytes:
        gpt, sovits = self.weights("m", 100, **behaviour)
        self.server = FakeEngine(weights={"gpt": gpt, "sovits": sovits}).start()
        self.addCleanup(self.server.close)
        return engine.Engine(self.project, self.server.server_port).speak("안녕하세요.", timeout=0.5, speed=1.2)

    def failure(self, **behaviour) -> str:
        with self.assertRaises(engine.EngineError) as caught:
            self.speak(**behaviour)
        return caught.exception.kind

    def test_sends_the_fixed_voice_and_settings(self) -> None:
        wav = self.speak()
        self.assertEqual(said(wav), "안녕하세요.")
        request = self.server.requests[0]
        self.assertEqual(request["ref_audio_path"], str(self.project.data / "eval/ref.wav"))
        self.assertEqual(
            {k: request[k] for k in ("prompt_text", "text_lang", "prompt_lang", "media_type", "seed", "speed_factor")},
            {"prompt_text": "참조 음성입니다", "text_lang": "ko", "prompt_lang": "ko", "media_type": "wav", "seed": 42, "speed_factor": 1.2},
        )

    def test_numbers_and_english_reach_the_engine_as_they_are_read(self) -> None:
        # 서비스, 자동 평가, 에포크 비교, 프로브가 모두 speak 을 거친다
        gpt, sovits = self.weights("m", 100)
        server = FakeEngine(weights={"gpt": gpt, "sovits": sovits}).start()
        self.addCleanup(server.close)
        engine.Engine(self.project, server.server_port).speak("새 GPU는 12만 8천 원", timeout=5)
        self.assertEqual(server.requests[0]["text"], "새 지피유는 십이만 팔천 원")

    def test_every_way_to_fail_has_a_name(self) -> None:
        # api_v2.py 는 합성에 실패해도 1초짜리 무음을 200 으로 보낸다
        self.assertEqual(self.failure(mode="silent"), "audio")
        self.assertEqual(self.failure(mode="empty"), "audio")
        self.assertEqual(self.failure(mode="error"), "http")
        self.assertEqual(self.failure(speak_sec=1.5), "timeout")

    def test_failures_carry_a_structured_code_and_evidence(self) -> None:
        # 실패 상태 그래프가 문자열을 읽지 않도록 판정하는 자리에서 코드·근거를 남긴다
        cases = {
            "silent": ("SILENT_OUTPUT", {"threshold_dbfs": self.project.config["synthesis"]["silence_dbfs"]}),
            "empty": ("ENGINE_ERROR", {"engine_kind": "audio_unreadable"}),
            "error": ("ENGINE_ERROR", {"engine_kind": "http", "http_status": 400}),
        }
        for mode, (code, evidence) in cases.items():
            with self.subTest(mode=mode), self.assertRaises(engine.EngineError) as caught:
                self.speak(mode=mode)
            error = caught.exception
            self.assertEqual(error.code, code)
            for key, value in evidence.items():
                self.assertEqual(error.evidence.get(key), value, error.evidence)
        with self.assertRaises(engine.EngineError) as caught:
            self.speak(speak_sec=1.5)
        self.assertEqual(caught.exception.code, "ENGINE_ERROR")
        self.assertEqual(caught.exception.evidence.get("engine_kind"), "timeout")
        # 무음 근거는 실제 측정값이다
        with self.assertRaises(engine.EngineError) as caught:
            self.speak(mode="silent")
        self.assertLess(caught.exception.evidence["loudness_dbfs"], -90)

    def test_a_server_that_is_gone_is_a_network_error(self) -> None:
        with self.assertRaises(engine.EngineError) as caught:
            engine.Engine(self.project, self.project.config["engine"]["ports"][0]).speak("안녕하세요.", timeout=1)
        self.assertEqual(caught.exception.kind, "network")

    def test_a_missing_reference_voice_is_an_input_error(self) -> None:
        (self.project.data / "eval/ref.txt").unlink()
        with self.assertRaisesRegex(InputError, "ref.txt"):
            self.speak()


class ProcessTests(VoiceTest):
    def setUp(self) -> None:
        super().setUp()
        self.port = self.project.config["engine"]["ports"][0]
        self.engine = engine.Engine(self.project, self.port)
        self.addCleanup(self.engine.stop)

    def voice(self) -> int:
        return voice_of(self.engine.speak("안녕하세요.", timeout=5))

    def test_starts_switches_and_stops(self) -> None:
        # given
        self.engine.ensure(self.weights("a", 101))
        self.assertEqual(self.voice(), 101)
        process = self.engine.process
        # when: 다른 가중치로 바꾸면 같은 프로세스가 새 목소리로 말한다
        self.engine.ensure(self.weights("b", 102))
        # then
        self.assertEqual(self.voice(), 102)
        self.assertIs(self.engine.process, process)
        self.engine.stop()
        self.assertFalse(is_open(self.port))
        self.assertIsNotNone(process.poll())

    def test_a_dead_engine_is_started_again(self) -> None:
        a = self.weights("a", 101)
        self.assertFalse(self.engine.has(a))
        self.engine.ensure(a)
        self.assertTrue(self.engine.has(a))
        self.engine.process.kill()
        self.engine.process.wait()
        self.assertFalse(self.engine.has(a))
        self.engine.ensure(a)
        self.assertEqual(self.voice(), 101)

    def test_it_can_be_stopped_while_it_is_starting(self) -> None:
        # given: 모델을 올리는 데 오래 걸리는 엔진
        slow = self.weights("slow", 101, load_sec=30)
        stop = threading.Timer(0.3, self.engine.stop)
        stop.start()
        self.addCleanup(stop.join)
        # when / then
        with self.assertRaises(engine.EngineError):
            self.engine.ensure(slow)
        self.assertFalse(self.engine.has(slow))

    def test_weights_that_do_not_exist_are_refused(self) -> None:
        # api_v2.py 는 설정에 적힌 가중치가 없으면 조용히 사전학습 모델을 쓴다
        a = self.weights("a", 101)
        with self.assertRaises(engine.EngineError):
            self.engine.ensure((a[0], self.tmp / "none.pth"))

    def test_an_engine_that_cannot_start_fails_at_once(self) -> None:
        write(self.project.sovits_root / "api_v2.py", "raise SystemExit('CUDA out of memory')")
        started = time.monotonic()
        with self.assertRaisesRegex(engine.EngineError, "CUDA out of memory"):
            self.engine.ensure(self.weights("a", 101))
        self.assertLess(time.monotonic() - started, 5)

    def test_an_engine_left_by_a_killed_gateway_is_replaced(self) -> None:
        # given: 주인이 강제로 끝나 남은 엔진
        left = engine.Engine(self.project, self.port)
        left.ensure(self.weights("old", 90))
        self.addCleanup(left.stop)
        # when
        self.engine.ensure(self.weights("a", 101))
        # then
        self.assertEqual(self.voice(), 101)
        self.assertIsNotNone(left.process.wait(5))


class GpuTests(ProjectTest):
    def use_gpu(self, **kwargs) -> bool:
        with engine.gpu(self.project, **kwargs):
            return True

    def test_an_idle_gpu_is_reserved_until_the_work_ends(self) -> None:
        with engine.gpu(self.project):
            self.assertFalse(Lock(self.project, "gpu").acquire())
        lock = Lock(self.project, "gpu")
        self.assertTrue(lock.acquire())
        lock.release()

    def test_a_gpu_in_use_is_left_alone(self) -> None:
        lock = Lock(self.project, "gpu")
        lock.acquire()
        self.addCleanup(lock.release)
        with self.assertRaises(NotNow):
            self.use_gpu()

    def test_memory_held_by_another_program_counts_as_in_use(self) -> None:
        self.project.config["gpu"]["query"] = [sys.executable, "-c", "print(5000)"]
        with self.assertRaisesRegex(NotNow, "5000"):
            self.use_gpu()

    def test_an_unreadable_gpu_is_an_input_error(self) -> None:
        for command in (["no-such-nvidia-smi"], [sys.executable, "-c", "raise SystemExit(9)"]):
            with self.subTest(command=command), self.assertRaises(InputError):
                self.project.config["gpu"]["query"] = command
                self.use_gpu()

    def test_an_engine_left_by_a_killed_gateway_does_not_block_the_gpu(self) -> None:
        # given: 주인은 강제로 끝났고 엔진만 남아 GPU 메모리를 쥐고 있다
        left = engine.Engine(self.project, self.project.config["engine"]["ports"][1])
        left.ensure(self.weights("old", 90))
        self.addCleanup(left.stop)
        # when / then
        self.assertTrue(self.use_gpu())
        self.assertIsNotNone(left.process.wait(5))

    def test_a_cpu_engine_does_not_need_a_gpu(self) -> None:
        self.project.config["gpu"]["query"] = ["no-such-nvidia-smi"]
        self.project.config["engine"]["device"] = "cpu"
        self.assertTrue(self.use_gpu())

    def test_pausing_asks_the_server_to_let_go_and_gives_the_gpu_back(self) -> None:
        # given: 서버는 GPU 를 쥐고 있다가 요청이 보이면 놓는다
        server = subprocess.Popen(
            [sys.executable, "-c", """
import sys, time, registry, engine
project = registry.Project(sys.argv[1])
lock = registry.Lock(project, "gpu")
print(lock.acquire(), flush=True)
while not engine.pause_requested(project): time.sleep(0.02)
lock.release()
while engine.pause_requested(project): time.sleep(0.02)
print(lock.acquire(wait=5), flush=True)
""", str(self.project.root)],
            cwd=registry.SCRIPTS, stdout=subprocess.PIPE, text=True,
        )
        self.addCleanup(server.communicate)
        self.assertEqual(server.stdout.readline().strip(), "True")
        # when / then
        self.assertTrue(self.use_gpu(pause=True))
        self.assertEqual(server.stdout.readline().strip(), "True")


if __name__ == "__main__":
    unittest.main()
