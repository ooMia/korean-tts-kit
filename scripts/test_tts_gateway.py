#!/usr/bin/env python3
"""tts_gateway.py 의 테스트. 게이트웨이를 실제로 켜고 HTTP 로 요청한다. 엔진만 가짜 프로세스다."""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import unittest
import wave
from collections.abc import Iterator
from unittest import mock

import engine
import registry
import tts_gateway
from fakes import make_wav, said, voice_of, write
from fixtures import ReadyTest

TOKEN = "test-token-0123456789"


def until(done, seconds: float = 10) -> None:
    """조건이 참이 되기를 기다린다."""
    deadline = time.monotonic() + seconds
    while not done():
        if time.monotonic() > deadline:
            raise AssertionError("기다리던 상태가 되지 않았다")
        time.sleep(0.02)


class GatewayTest(ReadyTest):
    """prod 는 base(목소리 100), 카나리는 cand(목소리 101)."""

    def setUp(self) -> None:
        super().setUp()
        environment = mock.patch.dict(os.environ, {
            "TTS_GATEWAY_TOKEN": TOKEN,
            "TTS_PRIMARY_ORIGIN": "https://tts-primary.example",
            "TTS_CANARY_ORIGIN": "https://tts-canary.example",
        })
        environment.start()
        self.addCleanup(environment.stop)
        self.alarms = io.StringIO()

    def start(self, weight: int = 0, **behaviour) -> tts_gateway.Gateway:
        """카나리 모델을 behaviour 대로 행동하게 등록하고 게이트웨이를 켠다."""
        registry.register(self.project, "cand", *self.weights("cand", 101, **behaviour))
        if weight:
            self.serve(canary="cand", canary_weight=weight)
        self.gateway = tts_gateway.Gateway(self.project)
        for redirect in (contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(self.alarms)):
            redirect.__enter__()
            self.addCleanup(redirect.__exit__, None, None, None)
        self.gateway.start("127.0.0.1")
        self.addCleanup(self.gateway.close)
        until(self.ready)
        return self.gateway

    def serve(self, **state) -> dict:
        return registry.change_state(self.project, "test", lambda _: state)

    def ready(self) -> bool:
        """받을 트래픽이 있는 모델이 모두 올라갔는지."""
        state = registry.load_state(self.project)
        return self.health()[0] == 200 and all(
            any(e.has(self.project.weights(name)) for e in self.gateway.engines) for name in self.gateway.wanted(state)
        )

    def ask(self, method: str, path: str, body: object = None, **headers: str) -> tuple[int, dict, bytes]:
        """(상태 코드, 응답 헤더, 본문)"""
        connection = http.client.HTTPConnection("127.0.0.1", self.project.config["gateway"]["port"], timeout=30)
        with contextlib.closing(connection):
            data = body if body is None or isinstance(body, bytes) else json.dumps(body).encode()
            headers = {"Authorization": f"Bearer {TOKEN}", **{name.replace("_", "-"): value for name, value in headers.items()}}
            connection.request(method, path, data, headers)
            response = connection.getresponse()
            return response.status, dict(response.headers), response.read()

    def speech(self, text: str = "안녕하세요.", host: str = "localhost", **fields) -> tuple[int, dict, bytes]:
        body = {"model": "tts-1", "voice": "alloy", "input": text, "response_format": "wav", **fields}
        return self.ask("POST", "/v1/audio/speech", body, Host=host)

    def voice(self, **kwargs) -> int:
        status, _, wav = self.speech(**kwargs)
        self.assertEqual(status, 200, wav)
        return voice_of(wav)

    def health(self) -> tuple[int, dict]:
        status, _, body = self.ask("GET", "/healthz", Authorization="")
        return status, json.loads(body)

    @property
    def state(self) -> dict:
        return registry.load_state(self.project)


class RequestTests(GatewayTest):
    def test_commercial_mode_blocks_unreviewed_legacy_routes(self) -> None:
        self.start()
        with mock.patch.dict(os.environ, TTS_COMMERCIAL_ONLY="true"):
            for path in ("/v1/audio/speech", "/tts", "/jobs"):
                with self.subTest(path=path):
                    self.assertEqual(self.ask("POST", path, {"input": "test", "text": "test"})[0], 403)

    def test_openai_style_request(self) -> None:
        self.start()
        status, headers, wav = self.speech("안녕하세요. 반갑습니다.")
        self.assertEqual((status, headers["Content-Type"], headers["X-TTS-Model"]), (200, "audio/wav", "base"))
        self.assertEqual((said(wav), voice_of(wav)), ("안녕하세요. 반갑습니다.", 100))

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg 가 필요하다")
    def test_mp3_is_the_default_like_openai(self) -> None:
        self.start()
        status, headers, mp3 = self.ask("POST", "/v1/audio/speech", {"model": "tts-1", "voice": "x", "input": "안녕하세요."})
        self.assertEqual((status, headers["Content-Type"]), (200, "audio/mpeg"))
        self.assertTrue(mp3[:3] == b"ID3" or mp3[0] == 0xFF, mp3[:8])

    def test_without_ffmpeg_wav_still_works(self) -> None:
        self.start()
        with mock.patch.object(shutil, "which", return_value=None):
            self.assertEqual(self.speech(response_format="mp3")[0], 501)
            self.assertEqual(self.speech()[0], 200)

    def test_gpt_sovits_style_request(self) -> None:
        self.start()
        status, headers, wav = self.ask("POST", "/tts", {"text": "안녕하세요.", "speed_factor": 1.2})
        self.assertEqual((status, headers["Content-Type"], voice_of(wav)), (200, "audio/wav", 100))

    def test_a_body_without_a_length_is_read(self) -> None:
        # Worker 가 본문을 흘려보내면 길이를 적지 않은 chunked 로 온다
        self.start()
        body = json.dumps({"text": "길이를 적지 않은 요청."}).encode()
        connection = http.client.HTTPConnection("127.0.0.1", self.project.config["gateway"]["port"], timeout=30)
        with contextlib.closing(connection):
            headers = {"Authorization": f"Bearer {TOKEN}"}
            connection.request("POST", "/tts", iter([body[:10], body[10:]]), headers, encode_chunked=True)
            response = connection.getresponse()
            self.assertEqual((response.status, said(response.read())), (200, "길이를 적지 않은 요청."))

    def test_a_slow_reader_gets_the_whole_answer(self) -> None:
        # given: 연결의 버퍼에 다 들어가지 않는 큰 소리
        self.start()
        audio = bytes(32 << 20)
        connection = http.client.HTTPConnection("127.0.0.1", self.project.config["gateway"]["port"], timeout=30)
        with (
            mock.patch.object(tts_gateway, "encode", return_value=audio),
            mock.patch.object(tts_gateway.Handler, "timeout", 0.5),
            contextlib.closing(connection),
        ):
            connection.request("POST", "/tts", json.dumps({"text": "길다."}), {"Authorization": f"Bearer {TOKEN}"})
            response = connection.getresponse()
            # when: 제한 시간보다 오래 나눠 받는다
            received = 0
            for _ in range(5):
                time.sleep(0.2)
                received += len(response.read(1 << 20))
            received += len(response.read())
        # then
        self.assertEqual(received, len(audio))

    def test_bad_requests(self) -> None:
        self.start()
        good = {"model": "tts-1", "voice": "x", "input": "안녕하세요.", "response_format": "wav"}
        speech, tts, jobs = "/v1/audio/speech", "/tts", "/jobs"
        cases = {
            "JSON 이 아님": (400, speech, b"{"),
            "객체가 아님": (400, speech, b"[]"),
            "글이 없음": (400, speech, {**good, "input": ""}),
            "읽을 글자가 없음": (400, speech, {**good, "input": "…!?"}),
            "글이 문자열이 아님": (400, speech, {**good, "input": 3}),
            "모르는 형식": (400, speech, {**good, "response_format": "flac"}),
            "문자열이 아닌 형식": (400, speech, {**good, "response_format": ["wav"]}),
            "너무 빠름": (400, speech, {**good, "speed": 5}),
            "숫자가 아닌 속도": (400, speech, {**good, "speed": "빨리"}),
            "SSE": (400, speech, {**good, "stream_format": "sse"}),
            "참조 음성을 바꾸려 함": (400, tts, {"text": "안녕하세요.", "ref_audio_path": "/etc/passwd"}),
            "한 번에 답하기에 긴 글": (413, speech, {**good, "input": "가" * 301}),
            "잡으로도 긴 글": (413, jobs, {**good, "input": "가" * 4097}),
            "너무 큰 본문": (413, speech, b" " * 100_000),
            "없는 주소": (404, "/set_gpt_weights", good),
        }
        for name, (expected, path, body) in cases.items():
            with self.subTest(name):
                status, _, answer = self.ask("POST", path, body)
                self.assertEqual(status, expected, answer)
                self.assertTrue(json.loads(answer)["error"]["message"])
        self.assertIn("/jobs", self.speech("가" * 301)[2].decode())

    def test_a_token_is_required(self) -> None:
        self.start()
        for wrong in ("", "Bearer", "Bearer wrong", f"Basic {TOKEN}", "Bearer 토큰".encode().decode("latin-1")):
            self.assertEqual(self.ask("POST", "/tts", {"text": "안녕하세요."}, Authorization=wrong)[0], 401)
        self.assertEqual(self.ask("GET", "/jobs/x", Authorization="")[0], 401)

    def test_the_text_is_not_logged(self) -> None:
        self.start()
        secret = "아무도 보면 안 되는 글."
        self.speech(secret)
        log = self.project.request_log.read_text(encoding="utf-8")
        entry = json.loads(log.splitlines()[-1])
        self.assertEqual((entry["model"], entry["ok"], entry["chars"]), ("base", True, len(secret)))
        self.assertNotIn("보면", log)


class CrowdTests(GatewayTest):
    overrides = {"gateway": {"max_requests": 2}}

    def test_more_requests_than_it_can_finish_are_turned_away(self) -> None:
        # given: 천천히 말하는 prod
        registry.register(self.project, "slow", *self.weights("slow", 90, speak_sec=0.5))
        self.serve(prod="slow")
        self.start()
        # when
        answers: list[tuple[int, dict]] = []
        threads = [threading.Thread(target=lambda: answers.append(self.speech()[:2])) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        # then
        self.assertEqual(sorted(status for status, _ in answers), [200, 200, 429, 429])
        self.assertTrue(all("Retry-After" in headers for status, headers in answers if status == 429))


class LateTests(GatewayTest):
    overrides = {"gateway": {"sync_budget_sec": 1.0, "canary_timeout_sec": 0.5}}

    def test_a_request_that_waited_too_long_does_not_cost_the_engine(self) -> None:
        # given: 한 번 읽는 데 0.7초가 걸리는 prod
        registry.register(self.project, "slow", *self.weights("slow", 90, speak_sec=0.7))
        self.serve(prod="slow")
        self.start()
        process = next(e.process for e in self.gateway.engines if e.process)
        # when: 두 번째 요청은 0.3초밖에 남지 않았을 때 차례가 온다
        answers: list[tuple[int, dict]] = []
        threads = [threading.Thread(target=lambda: answers.append(self.speech()[:2])) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        # then: 멀쩡한 엔진을 끝내지 않는다
        self.assertEqual(sorted(status for status, _ in answers), [200, 429])
        self.assertIsNone(process.poll())
        time.sleep(0.5)
        self.assertEqual(self.voice(), 90)


class RoutingTests(GatewayTest):
    PRIMARY, CANARY = "tts-primary.example", "tts-canary.example"

    def test_the_address_the_router_chose_decides(self) -> None:
        self.start(weight=10)
        self.assertEqual([self.voice(host=self.PRIMARY), self.voice(host=self.CANARY)], [100, 101])

    def test_without_the_router_the_weight_decides(self) -> None:
        self.start(weight=10)
        with mock.patch.object(tts_gateway.random, "random", side_effect=[0.099, 0.1]):
            self.assertEqual([self.voice(), self.voice()], [101, 100])

    def test_an_outdated_router_cannot_reach_a_canary_that_was_taken_down(self) -> None:
        self.start(weight=10)
        self.serve(canary=None, canary_weight=0)
        self.assertEqual(self.voice(host=self.CANARY), 100)

    def test_no_traffic_means_none(self) -> None:
        self.start(weight=10)
        self.serve(canary_weight=0)
        self.assertEqual(self.voice(host=self.CANARY), 100)

    def test_forcing_one_side(self) -> None:
        self.start(weight=10)
        self.serve(force_target="primary")
        self.assertEqual(self.voice(host=self.CANARY), 100)
        self.serve(force_target="canary")
        self.assertEqual(self.voice(host=self.PRIMARY), 101)

    def test_a_canary_that_is_still_loading_is_not_waited_for(self) -> None:
        # given: 올리는 데 오래 걸리는 카나리
        self.start(load_sec=3)
        self.serve(canary="cand", canary_weight=100)
        # when / then
        started = time.monotonic()
        self.assertEqual(self.voice(), 100)
        self.assertLess(time.monotonic() - started, 1.5)


class FallbackTests(GatewayTest):
    def stopped(self) -> dict:
        """카나리가 내려갔다는 기록."""
        self.assertEqual((self.state["canary"], self.state["canary_weight"], self.state["prod"]), ("cand", 0, "base"))
        event = registry.events(self.project)[-1]
        self.assertEqual(event["event"], "canary_stopped")
        self.assertIn("cand", self.alarms.getvalue())
        return event

    def covered_by_prod(self, mode: str, word: str) -> None:
        """세 번 모두 prod 가 대신 답하고, 세 번째에 카나리를 내린다."""
        self.start(weight=100, mode=mode)
        self.assertEqual([self.voice() for _ in range(2)], [100, 100])
        self.assertEqual(self.state["canary_weight"], 100)
        self.assertEqual(self.voice(), 100)
        self.assertIn(word, self.stopped()["reason"])

    def test_errors(self) -> None:
        self.covered_by_prod("error", "거절")

    def test_silence(self) -> None:
        self.covered_by_prod("silent", "무음")

    def test_empty_answers(self) -> None:
        self.covered_by_prod("empty", "읽을 수 없다")

    def test_the_router_is_told_too(self) -> None:
        with mock.patch.object(tts_gateway.edge, "push", return_value="KV 에 올렸다") as push:
            self.covered_by_prod("error", "거절")
            until(lambda: "KV 에 올렸다" in self.alarms.getvalue())
        self.assertEqual(push.call_args.args[0]["canary_weight"], 0)

    def test_successes_in_between_reset_the_count(self) -> None:
        self.start(weight=100, mode=["error", "error", "ok"])
        self.assertEqual([self.voice() for _ in range(6)], [100, 100, 101] * 2)
        self.assertEqual(self.state["canary_weight"], 100)

    def test_a_text_no_model_can_read_is_not_the_canarys_fault(self) -> None:
        # given
        registry.register(self.project, "broken", *self.weights("broken", 90, mode="error"))
        self.serve(prod="broken")
        self.start(weight=100, mode="error")
        # when
        statuses = [self.speech()[0] for _ in range(4)]
        # then: 라우터가 다른 쪽으로 다시 보내지 않도록 502–504 가 아닌 500 이다
        self.assertEqual(statuses, [500] * 4)
        self.assertEqual(self.state["canary_weight"], 100)

    def test_a_canary_that_cannot_be_loaded_is_stopped(self) -> None:
        self.start()
        path = self.project.weights("cand")[1]
        path.unlink()
        with mock.patch.object(tts_gateway, "RETRY_SEC", 0):
            self.serve(canary="cand", canary_weight=100)
            until(lambda: registry.events(self.project)[-1]["event"] == "canary_stopped")
        self.assertIn("sovits.pth", self.stopped()["reason"])
        self.assertEqual(self.voice(), 100)


class UnloadableTests(GatewayTest):
    def test_a_previous_model_that_could_not_be_kept_ready_is_loaded_once_it_is_needed(self) -> None:
        # given: 직전 prod 를 미리 올리지 못했다
        with mock.patch.object(self, "ready", return_value=True):
            self.serve(prod="base")
            gateway = self.start()
        weights = self.project.weights("cand")[1]
        content = weights.read_bytes()
        weights.unlink()
        self.serve(previous_prod="cand")
        until(lambda: "올리지 못했다" in self.alarms.getvalue())
        # when
        weights.write_bytes(content)
        self.serve(previous_prod=None, canary="cand", canary_weight=100)
        # then
        until(lambda: any(e.has(self.project.weights("cand")) for e in gateway.engines))
        self.assertEqual(self.voice(), 101)


class ClosingTests(GatewayTest):
    overrides = {"gateway": {"max_consecutive_failures": 1}}

    def test_turning_it_off_is_not_a_failure_and_leaves_no_engine(self) -> None:
        # given: 카나리가 답을 만드는 중이다
        self.start(weight=100, speak_sec=30)
        statuses: list[int] = []
        waiting = threading.Thread(target=lambda: statuses.append(self.speech()[0]))
        waiting.start()
        until(lambda: any(e.lock.locked() for e in self.gateway.engines))
        # when
        self.gateway.close()
        waiting.join()
        # then
        self.assertEqual(statuses, [503])
        self.assertEqual(self.state["canary_weight"], 100)
        self.assertEqual([e.process for e in self.gateway.engines], [None, None])
        self.assertEqual([engine._listening(e.port) for e in self.gateway.engines], [False, False])


class HangingCanaryTests(GatewayTest):
    overrides = {"gateway": {"canary_timeout_sec": 0.4}}

    def test_prod_answers_and_is_never_blocked(self) -> None:
        # given: 답하지 않는 카나리
        self.start(weight=10, speak_sec=30)
        hanging = next(e.process for e in self.gateway.engines if e.has(self.project.weights("cand")))
        covered: list[int] = []
        waiting = threading.Thread(target=lambda: covered.append(self.voice(host="tts-canary.example")))
        waiting.start()
        time.sleep(0.15)
        # when: 카나리가 멈춰 있는 동안 prod 로 온 요청
        started = time.monotonic()
        direct = self.voice(host="tts-primary.example")
        # then
        self.assertLess(time.monotonic() - started, 0.25)
        waiting.join()
        self.assertEqual((direct, covered), (100, [100]))
        self.assertIsNotNone(hanging.poll())  # 취소할 수 없는 합성을 붙잡고 있는 엔진은 끝내고 다시 켠다


class SwitchTests(GatewayTest):
    def test_promotion_and_rollback_need_no_loading(self) -> None:
        # given
        self.start(weight=10)
        processes = [e.process for e in self.gateway.engines]
        for state, voice in (
            ({**registry.NOTHING_SERVED, "prod": "cand", "previous_prod": "base"}, 101),
            ({**registry.NOTHING_SERVED, "prod": "base"}, 100),
        ):
            # when
            started = time.monotonic()
            del state["revision"]
            revision = self.serve(**state)["revision"]
            # then: 바로 다음 요청부터 새 모델이 답한다
            self.assertEqual(self.health(), (200, {"status": "ok", "revision": revision}))
            self.assertEqual(self.voice(), voice)
            self.assertLess(time.monotonic() - started, 1)
        self.assertEqual([e.process for e in self.gateway.engines], processes)

    def test_a_broken_or_missing_state_file_changes_nothing(self) -> None:
        self.start()
        write(self.project.models / "serving.json", '{"prod": ')
        self.assertEqual(self.voice(), 100)
        (self.project.models / "serving.json").unlink()
        self.assertEqual((self.voice(), self.health()[0]), (100, 200))


class PauseTests(GatewayTest):
    def test_training_gets_the_gpu_and_the_service_returns_afterwards(self) -> None:
        # given: 답을 만드는 중인 요청과 그 뒤에서 기다리는 요청
        registry.register(self.project, "slow", *self.weights("slow", 90, speak_sec=0.5))
        self.serve(prod="slow")
        self.start()
        statuses: list[int] = []
        requests = [threading.Thread(target=lambda: statuses.append(self.speech()[0])) for _ in range(2)]
        for request in requests:
            request.start()
            time.sleep(0.1)
        # when
        with engine.gpu(self.project, pause=True):
            for request in requests:
                request.join()
            # then: 하던 답은 마치고, 기다리던 요청이 엔진을 다시 켜는 일은 없다
            self.assertEqual(sorted(statuses), [200, 503])
            self.assertEqual([e.process for e in self.gateway.engines], [None, None])
            status, headers, _ = self.speech()
            self.assertEqual((status, "Retry-After" in headers), (503, True))
            self.assertEqual(self.health()[1]["status"], "paused")
        until(self.ready)
        self.assertEqual(self.voice(), 90)

    def test_a_gateway_started_during_training_waits_for_its_turn(self) -> None:
        with engine.gpu(self.project):
            with mock.patch.object(self, "ready", return_value=True):
                self.start()
            self.assertEqual(self.health()[1]["status"], "paused")
            self.assertEqual([e.process for e in self.gateway.engines], [None, None])
        until(self.ready)
        self.assertEqual(self.voice(), 100)


class RecoveryTests(GatewayTest):
    def test_a_crashed_prod_engine_comes_back(self) -> None:
        self.start()
        engine_ = next(e for e in self.gateway.engines if e.process)
        engine_.process.kill()
        engine_.process.wait()
        self.assertEqual(self.voice(), 100)

    def test_engines_left_by_a_killed_gateway_are_replaced(self) -> None:
        # given
        left = [engine.Engine(self.project, port) for port in self.project.config["engine"]["ports"]]
        for speaker in left:
            speaker.ensure(self.weights("old", 90))
            self.addCleanup(speaker.stop)
        # when
        self.start()
        # then
        self.assertEqual(self.voice(), 100)
        self.assertNotIn(None, [speaker.process.wait(5) for speaker in left])


class JobTests(GatewayTest):
    overrides = {"gateway": {"sync_max_chars": 20}}
    TEXT = "첫 번째 문장은 이렇습니다. 두 번째 문장입니다! 세 번째 문장도 있나요? 마지막 문장입니다."

    def submit(self, text: str = TEXT) -> str:
        status, _, body = self.ask("POST", "/jobs", {"input": text, "response_format": "wav"}, Host="tts-canary.example")
        self.assertEqual(status, 202, body)
        return json.loads(body)["id"]

    def job(self, job_id: str) -> dict:
        return json.loads(self.ask("GET", f"/jobs/{job_id}")[2])

    def finished(self, job_id: str) -> str:
        until(lambda: self.job(job_id)["status"] in ("done", "failed"))
        return self.job(job_id)["status"]

    def assertReadBy(self, job_id: str, voice: int) -> None:
        """나눠 읽은 조각이 모두 한 목소리이고 빠진 글이 없다."""
        status, headers, body = self.ask("GET", f"/jobs/{job_id}/audio")
        self.assertEqual((status, headers["Content-Type"]), (200, "audio/wav"))
        pieces = tts_gateway.split(self.TEXT, 20)
        with wave.open(io.BytesIO(body)) as audio:
            for piece in pieces:
                with wave.open(io.BytesIO(make_wav(piece))) as one:
                    length = one.getnframes()
                part = audio.readframes(length)
                self.assertEqual(int.from_bytes(part[:2], "little", signed=True), voice)
            self.assertEqual(audio.tell(), audio.getnframes())

    def test_a_long_text_is_read_in_the_background(self) -> None:
        self.start()
        self.assertEqual(self.speech(self.TEXT)[0], 413)
        job_id = self.submit()
        self.assertEqual(self.finished(job_id), "done")
        self.assertReadBy(job_id, 100)

    def test_one_voice_reads_the_whole_text_even_if_the_canary_fails_midway(self) -> None:
        self.start(weight=10, mode=["ok", "ok", "silent"])
        job_id = self.submit()
        self.assertEqual(self.finished(job_id), "done")
        self.assertReadBy(job_id, 100)

    def test_a_canary_can_read_a_job(self) -> None:
        self.start(weight=10)
        job_id = self.submit()
        self.assertEqual(self.finished(job_id), "done")
        self.assertReadBy(job_id, 101)

    def test_a_job_waits_while_the_gpu_is_used_for_training(self) -> None:
        self.start()
        with engine.gpu(self.project, pause=True):
            job_id = self.submit()
            time.sleep(0.3)
            self.assertIn(self.job(job_id)["status"], ("queued", "running"))
            self.assertEqual(self.ask("GET", f"/jobs/{job_id}/audio")[0], 409)
        self.assertEqual(self.finished(job_id), "done")
        self.assertReadBy(job_id, 100)

    def test_a_failed_job_says_so(self) -> None:
        registry.register(self.project, "broken", *self.weights("broken", 90, mode="error"))
        self.serve(prod="broken")
        self.start()
        job_id = self.submit()
        self.assertEqual(self.finished(job_id), "failed")
        self.assertEqual(self.ask("GET", f"/jobs/{job_id}/audio")[0], 500)

    def test_an_unknown_job_is_not_found(self) -> None:
        self.start()
        for path in ("/jobs/none", "/jobs/none/audio", "/jobs/../../etc/passwd"):
            self.assertEqual(self.ask("GET", path)[0], 404)

    def test_old_results_are_deleted_and_the_line_is_limited(self) -> None:
        with mock.patch.object(tts_gateway, "KEPT_JOBS", 1):
            self.start()
            first, second = self.submit(), self.submit()
            self.assertEqual([self.finished(second)], ["done"])
            self.assertEqual(self.ask("GET", f"/jobs/{first}")[0], 404)
            with engine.gpu(self.project, pause=True):
                statuses = [self.ask("POST", "/jobs", {"input": "안녕하세요."})[0] for _ in range(8)]
        self.assertEqual((statuses[0], statuses[-1]), (202, 429))


class SplitTests(unittest.TestCase):
    def test_cuts_at_sentence_ends_first(self) -> None:
        cases = {
            "짧다.": ["짧다."],
            "하나다. 둘이다. 셋이다.": ["하나다. 둘이다.", "셋이다."],
            "값 3.5다. 그렇다. 맞다.": ["값 3.5다.", "그렇다. 맞다."],
            "아주 길어서 쉼표에서, 나눈다": ["아주 길어서", "쉼표에서, 나눈다"],
            "가나다라마바사아자차카타파하": ["가나다라마바사아자차", "카타파하"],
            "하나다.\n둘이다. ...": ["하나다.\n둘이다."],
        }
        for text, expected in cases.items():
            with self.subTest(text):
                self.assertEqual(tts_gateway.split(text, 10), expected)


class OneEngineTests(GatewayTest):
    def test_one_engine_switches_between_the_models(self) -> None:
        # given: 두 엔진을 함께 올릴 메모리가 없는 PC
        self.project.config["engine"]["ports"].pop()
        self.start(weight=10)
        # when / then
        hosts = ("tts-primary.example", "tts-canary.example", "tts-primary.example")
        self.assertEqual([self.voice(host=host) for host in hosts], [100, 101, 100])


class CommandTests(GatewayTest):
    def test_it_needs_a_model_to_serve(self) -> None:
        (self.project.models / "serving.json").unlink()
        code, out = self.run_cli(tts_gateway, "--dry-run")
        self.assertEqual(code, 2, out)
        self.assertIn("promote.py register", out)

    def test_it_needs_a_reference_voice(self) -> None:
        (self.project.data / "eval" / "ref.wav").unlink()
        code, out = self.run_cli(tts_gateway, "--dry-run")
        self.assertEqual(code, 2, out)
        self.assertIn("ref.wav", out)

    def test_a_port_in_use_is_explained(self) -> None:
        with socket.create_server(("127.0.0.1", self.project.config["gateway"]["port"])):
            code, out = self.run_cli(tts_gateway)
        self.assertEqual(code, 2, out)
        self.assertIn("포트", out)

    def test_dry_run_starts_nothing(self) -> None:
        code, out = self.run_cli(tts_gateway, "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn("base", out)
        self.assertFalse((self.project.data / "engine").exists())

    @contextlib.contextmanager
    def command(self, **environment: str) -> Iterator[subprocess.Popen]:
        process = subprocess.Popen(
            [sys.executable, tts_gateway.__file__, "--root", self.project.root, "--config", self.tmp / "canary.json"],
            env={**os.environ, **environment}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
        )
        with process:
            try:
                yield process
            finally:
                process.kill()

    def test_a_short_or_missing_token_is_refused(self) -> None:
        for token in ("", "short"):
            with self.command(TTS_GATEWAY_TOKEN=token) as process:
                out, _ = process.communicate(timeout=10)
                self.assertEqual(process.returncode, 2, out)
                self.assertIn("TTS_GATEWAY_TOKEN", out)

    @unittest.skipUnless(os.name == "posix", "종료 신호는 컨테이너(Linux)에서만 쓴다")
    def test_stopping_the_command_stops_the_engines(self) -> None:
        def up() -> bool:
            with contextlib.suppress(OSError):
                return self.health()[0] == 200
            return False

        ports = self.project.config["engine"]["ports"]
        with self.command() as process:
            until(up)
            with self.command() as second:  # 하나만 켤 수 있다
                self.assertEqual(second.wait(10), 3)
            process.send_signal(signal.SIGTERM)
            process.wait(10)
        self.assertEqual([engine._listening(port) for port in ports], [False, False])


if __name__ == "__main__":
    unittest.main()
