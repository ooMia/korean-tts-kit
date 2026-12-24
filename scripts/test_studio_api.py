#!/usr/bin/env python3
"""통합 화면 API 의 테스트. 게이트웨이를 실제로 켜고, 녹음부터 새 모델로 바꾸는 데까지 HTTP 로만 한다."""

from __future__ import annotations

import io
import json
import os
import sys
import unittest
import urllib.parse
from unittest import mock

import registry
import serve
import studio_api
import tts_gateway
from eval_tts import DEFAULT_SENTENCES, load_sentences
from fakes import SCRIPTS, voice_of, write
from fixtures import ProjectTest, listening
from generate_bad_examples import synth_voice, write_mono16_wav
from registry import ROOT
from test_tts_gateway import TOKEN, GatewayTest, until

WHISPER = "import sys; sys.path.insert(0, {!r}); from fakes import FakeWhisper as WhisperModel"


class StudioTest(GatewayTest):
    """아무것도 녹음하지 않은 새 프로젝트를 serve.py 가 준비한 상태."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.sound = synth_voice(48000, 5.0)

    def setUp(self) -> None:
        ProjectTest.setUp(self)
        fake = write(self.tmp / "stubs" / "faster_whisper.py", WHISPER.format(str(SCRIPTS))).parent
        environment = mock.patch.dict(os.environ, {"TTS_GATEWAY_TOKEN": TOKEN, "PYTHONPATH": str(fake)})
        environment.start()
        self.addCleanup(environment.stop)
        self.alarms = io.StringIO()
        quiet = mock.patch.object(sys, "stdout", io.StringIO()), mock.patch.object(sys, "stderr", self.alarms)
        for stream in quiet:
            stream.start()
            self.addCleanup(stream.stop)
        serve.prepare(self.project)
        self.studio = studio_api.Studio(self.project)
        self.gateway = tts_gateway.Gateway(self.project, self.studio)
        self.gateway.start("127.0.0.1")
        self.addCleanup(self.gateway.close)

    def wav(self, number: int = 0, gain: float | None = None) -> bytes:
        """번호마다 내용이 다른 녹음."""
        path = self.tmp / "take.wav"
        write_mono16_wav(path, [s * (gain if gain is not None else 0.9 - 0.004 * number) for s in self.sound], 48000)
        return path.read_bytes()

    def api(self, method: str, path: str, body: object = None, **headers: str) -> tuple[int, dict]:
        status, _, reply = self.ask(method, path, body, **{"Host": "localhost", **headers})
        return status, json.loads(reply)

    def record(self, kind: str, prompt: dict, wav: bytes) -> tuple[int, dict]:
        shown = urllib.parse.quote(prompt["text"])
        return self.api("POST", f"/api/recordings/{kind}/{prompt['prompt_id']}", wav, X_Prompt_Text=shown)

    def record_all(self, kind: str, count: int | None = None) -> None:
        for number, prompt in enumerate(self.api("GET", f"/api/prompts/{kind}")[1]["prompts"][:count]):
            status, reply = self.record(kind, prompt, self.wav(number))
            self.assertEqual(status, 200, reply)

    def finish(self) -> dict:
        until(lambda: not self.studio.running, 90)
        return self.api("GET", "/api/studio")[1]


class JourneyTests(StudioTest):
    def test_from_recordings_to_speaking_with_the_new_model(self) -> None:
        # given: 참조 음성이 없으면 합성도 학습도 하지 않고, 무엇이 빠졌는지 알려 준다
        until(lambda: self.health()[0] == 200)
        self.assertEqual(self.speech()[0], 409)
        status, reply = self.api("POST", "/api/train")
        self.assertEqual(status, 409)
        self.assertIn("참조 음성", reply["error"]["message"])

        # when: 화면의 문장을 모두 녹음하고 학습한다
        self.record_all("ref")
        self.assertEqual(self.voice(), 100)
        self.record_all("eval")
        # 평가 문장 하나를 다시 녹음해 take 2 를 만들고, 처음 take 1 을 반영한다: 듣기 세트에 그 take 가 들어가야 한다
        adopted_id = next(iter(load_sentences(DEFAULT_SENTENCES)))
        adopted_wav = self.wav(0)  # record_all 이 첫 문장에 쓴 소리
        self.assertEqual(self.record("eval", {"prompt_id": adopted_id, "text": load_sentences(DEFAULT_SENTENCES)[adopted_id]["text"]}, self.wav(51))[0], 200)
        taken = self.api("GET", "/api/prompts/eval")[1]["takes"][adopted_id]
        self.assertEqual([item["take"] for item in taken], [1, 2])
        self.assertEqual([item["accepted"] for item in taken], [False, True])
        self.assertEqual(self.api("POST", f"/api/recordings/eval/{adopted_id}/adopt/1")[0], 200)
        self.record_all("train", 20)
        status, reply = self.api("POST", "/api/train")
        self.assertEqual((status, reply["running"]), (200, True), reply)
        self.assertEqual(self.api("POST", "/api/train")[0], 409)
        data = self.finish()

        # then: 자동 평가를 통과한 모델이 생겼지만 서비스는 그대로다
        self.assertEqual(data["work"]["code"], 0, data["work"]["lines"])
        model = data["models"][0]
        self.assertTrue(model["gate"]["passed"] and model["current"] and not model["approved"], model)
        self.assertEqual(data["serving"]["prod"], "base")

        # and: 듣지 않고는 바꿀 수 없고, 듣고 승인하면 새 목소리로 답한다
        path = f"/api/models/{model['id']}"
        self.assertEqual(self.api("POST", f"{path}/promote")[0], 409)
        self.assertIsNone(self.state["canary"])
        files = self.api("GET", f"/api/listening/{model['id']}")[1]["files"]
        self.assertEqual(len(files), 90)
        gate_folder = registry.load_manifest(self.project, model["id"])["eval_summary"]["gate"]["folder"]
        self.assertEqual((self.project.root / gate_folder / "me" / f"{adopted_id}.wav").read_bytes(), adopted_wav)
        self.assertEqual(self.ask("GET", f"/api/listening/{model['id']}/{files[0]}", Host="localhost")[0], 200)
        status, reply = self.api("POST", f"{path}/approve", listening(model["id"]))
        self.assertEqual(status, 200, reply)
        results = self.project.root / registry.load_manifest(self.project, model["id"])["eval_summary"]["gate"]["folder"] / "eval_results.json"
        approved = results.read_bytes()
        self.assertEqual(self.api("POST", f"{path}/approve", {"broken": True})[0], 409)
        self.assertEqual(results.read_bytes(), approved)  # 승인의 근거가 된 결과는 남는다
        status, reply = self.api("POST", f"{path}/promote")
        self.assertEqual(status, 200, reply)
        self.assertEqual(self.voice(), 201)
        self.assertEqual(self.api("POST", "/api/rollback")[0], 200)
        self.assertEqual(self.voice(), 100)

    def test_stopping_gives_the_gpu_back(self) -> None:
        write(self.project.sovits_root / "failures.json", json.dumps({"s2_train": "hang"}))
        self.record_all("ref")
        self.record_all("eval")
        self.record_all("train", 12)
        self.assertEqual(self.api("POST", "/api/train")[0], 200)
        until((self.project.sovits_root / "hanging.pid").exists, 60)
        self.assertEqual(self.record("ref", studio_api.REFERENCE, self.wav(5))[0], 409)
        self.assertEqual(self.api("POST", "/api/stop")[0], 200)
        until(lambda: self.health()[0] == 200, 30)
        self.assertEqual(self.voice(), 100)


class RecordingTests(StudioTest):
    def test_a_new_take_replaces_the_old_one(self) -> None:
        prompt = self.api("GET", "/api/prompts/train")[1]["prompts"][0]
        first, second = self.wav(1), self.wav(2)
        self.assertEqual(self.record("train", prompt, first)[0], 200)
        self.assertEqual(self.record("train", prompt, first)[0], 200)  # 두 번 눌러도 하나다
        self.assertEqual(self.record("train", prompt, second)[1]["recorded"], [prompt["prompt_id"]])
        rows = [json.loads(line) for line in (self.studio.inbox / "recordings.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([row["accepted"] for row in rows], [False, True])
        self.assertEqual((self.studio.inbox / rows[1]["filename"]).read_bytes(), second)
        dropped = (self.project.data / "approved" / "dropped.txt").read_text(encoding="utf-8").split()
        self.assertEqual(dropped, [rows[0]["sha256"]])

    def test_bad_recordings_are_refused(self) -> None:
        prompt = self.api("GET", "/api/prompts/train")[1]["prompts"][0]
        self.assertEqual(self.record("train", prompt, self.wav(gain=0.003))[0], 422)
        self.assertEqual(self.record("train", prompt, b"not a wav")[0], 422)
        # 빈 본문·헤더보다 짧은 파일도 500 이 아니라 다시 녹음하라는 422 여야 한다
        self.assertEqual(self.record("train", prompt, b"")[0], 422)
        self.assertEqual(self.record("train", prompt, b"RIFF")[0], 422)
        self.assertEqual(self.record("train", {**prompt, "text": "다른 문장"}, self.wav())[0], 409)
        self.assertEqual(self.record("train", {**prompt, "prompt_id": "unknown"}, self.wav())[0], 404)
        self.assertEqual(self.api("GET", "/api/prompts/train")[1]["recorded"], [])
        self.assertEqual(list(self.studio.inbox.glob("*")), [])

    def test_train_takes_are_kept_and_one_is_adopted(self) -> None:
        prompt = self.api("GET", "/api/prompts/train")[1]["prompts"][0]
        first, second = self.wav(1), self.wav(2)
        self.assertEqual(self.record("train", prompt, first)[0], 200)
        self.assertEqual(self.record("train", prompt, second)[0], 200)
        takes = self.api("GET", "/api/prompts/train")[1]["takes"][prompt["prompt_id"]]
        self.assertEqual([item["take"] for item in takes], [1, 2])
        self.assertEqual([item["accepted"] for item in takes], [False, True])
        self.assertEqual(self.ask("GET", f"/api/takes/train/{prompt['prompt_id']}/1.wav", Host="localhost")[2], first)
        # take 1 을 다시 반영한다: take 2 가 dropped.txt 로 가고 take 1 은 dropped.txt 에서 빠진다
        status, reply = self.api("POST", f"/api/recordings/train/{prompt['prompt_id']}/adopt/1")
        self.assertEqual(status, 200, reply)
        rows = [json.loads(line) for line in (self.studio.inbox / "recordings.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([row["accepted"] for row in rows], [True, False])
        dropped = (self.project.data / "approved" / "dropped.txt").read_text(encoding="utf-8").split()
        self.assertIn(rows[1]["sha256"], dropped)
        self.assertNotIn(rows[0]["sha256"], dropped)
        takes = self.api("GET", "/api/prompts/train")[1]["takes"][prompt["prompt_id"]]
        self.assertEqual([item["accepted"] for item in takes], [True, False])
        self.assertEqual(self.api("POST", f"/api/recordings/train/{prompt['prompt_id']}/adopt/9")[0], 404)
        self.assertEqual(self.ask("GET", f"/api/takes/train/{prompt['prompt_id']}/9.wav", Host="localhost")[0], 404)
        # 데이터로 올려도 반영으로 고른 take 1 만 들어간다
        import intake
        code, said = self.run_cli(intake)
        self.assertEqual(code, 0, said)
        artifacts = intake.verify_snapshot(intake.snapshots(self.project)[-1])["artifacts"]
        self.assertEqual([item["sha256"] for item in artifacts], [rows[0]["sha256"]])

    def test_eval_takes_are_kept_and_adoptable(self) -> None:
        number = next(iter(load_sentences(DEFAULT_SENTENCES)))
        sentence = {"prompt_id": number, "text": load_sentences(DEFAULT_SENTENCES)[number]["text"]}
        first, second = self.wav(1), self.wav(2)
        self.assertEqual(self.record("eval", sentence, first)[0], 200)
        self.assertEqual(self.record("eval", sentence, second)[0], 200)
        takes = self.api("GET", "/api/prompts/eval")[1]["takes"][number]
        self.assertEqual([item["take"] for item in takes], [1, 2])
        self.assertEqual([item["accepted"] for item in takes], [False, True])
        self.assertEqual((self.studio.voice["human"] / f"read_{number}_take01.wav").read_bytes(), first)
        self.assertEqual(self.ask("GET", f"/api/takes/eval/{number}/1.wav", Host="localhost")[2], first)
        self.assertEqual(self.api("POST", f"/api/recordings/eval/{number}/adopt/1")[0], 200)
        takes = self.api("GET", "/api/prompts/eval")[1]["takes"][number]
        self.assertEqual([item["accepted"] for item in takes], [True, False])
        self.assertEqual(json.loads((self.studio.voice["human"] / "adopted.json").read_text(encoding="utf-8")), {number: f"read_{number}_take01.wav"})
        # 새로 녹음하면, 이름이 뒤에 오는 파일을 직접 넣어 두었어도 새 take 가 반영된다
        (self.studio.voice["human"] / f"zz_{number}.wav").write_bytes(first)
        self.assertEqual(self.record("eval", sentence, self.wav(3))[0], 200)
        takes = self.api("GET", "/api/prompts/eval")[1]["takes"][number]
        self.assertEqual([item["filename"] for item in takes if item["accepted"]], [f"read_{number}_take03.wav"])
        self.assertEqual(self.ask("GET", f"/api/takes/eval/{number}/99.wav", Host="localhost")[0], 404)

    def test_long_evaluation_sentences_are_kept(self) -> None:
        path = self.tmp / "long.wav"
        write_mono16_wav(path, synth_voice(48000, 13.0), 48000)
        sentence = load_sentences(DEFAULT_SENTENCES)["l01"]
        self.assertEqual(self.record("eval", sentence, path.read_bytes())[0], 200)
        self.assertEqual(self.record("ref", studio_api.REFERENCE, path.read_bytes())[0], 422)


class AccessTests(StudioTest):
    def test_only_this_pc_with_the_token(self) -> None:
        status, headers, html = self.ask("GET", "/", Host="localhost:9880", Authorization="")
        self.assertEqual((status, headers["Content-Type"]), (200, "text/html; charset=utf-8"))
        self.assertNotIn(TOKEN.encode(), html)
        self.assertEqual(self.api("GET", "/api/studio", Authorization="")[0], 401)
        self.assertEqual(self.api("GET", "/api/studio", Host="tts.example.com")[0], 404)
        self.assertEqual(self.ask("GET", "/", Host="tts.example.com")[0], 404)
        self.assertEqual(self.api("GET", "/api/train")[0], 405)

    def test_proxy_requests_do_not_open_the_studio(self) -> None:
        # 터널이 Host 를 localhost 로 바꿔 보내더라도 통합 화면과 API 는 열지 않는다
        self.assertEqual(self.api("GET", "/api/studio", CF_Connecting_IP="203.0.113.9")[0], 404)
        self.assertEqual(self.ask("GET", "/", Host="localhost", CF_Connecting_IP="203.0.113.9")[0], 404)
        self.assertEqual(self.ask("GET", "/", Host="localhost", X_Forwarded_For="203.0.113.9")[0], 404)

    def test_favicon_does_not_ask_for_a_token(self) -> None:
        status, headers, body = self.ask("GET", "/favicon.ico", Host="localhost", Authorization="")
        self.assertEqual((status, body), (200, b""))
        self.assertEqual(headers["Content-Type"], "image/x-icon")

    def test_connected_pages_carry_the_scripts(self) -> None:
        for path, script in (("/recorder/", "connect-recorder.js"), ("/eval/", "connect-eval.js")):
            html = self.ask("GET", path, Host="localhost")[2].decode()
            self.assertTrue(html.index("/studio/session.js") < html.index(f"/studio/{script}"))
            self.assertEqual(self.ask("GET", f"/studio/{script}", Host="localhost")[0], 200)

    def test_connected_recorder_reads_like_one_screen(self) -> None:
        # 대본을 녹음 버튼 위에 크게 보여 주고, 저장하면 다음 문장으로 넘어가며, 키보드로도 녹음·저장한다
        script = (ROOT / "studio" / "connect-recorder.js").read_text(encoding="utf-8")
        for phrase in (
            "recorder:prompt", "recorder:select", "저장하고 다음 문장", "keydown", "studio-prompt",
            "미완료 문장만 보기", "다음 미완료로", "반영 완료", "초안 있음", "미녹음", "★ 반영됨", "/adopt/", "/api/takes/",
            "localStorage", "korean-tts-kit-recorder-v1-",
        ):
            self.assertIn(phrase, script)
        recorder = (ROOT / "recorder" / "recorder" / "index.html").read_text(encoding="utf-8")
        self.assertIn("recorder:prompt", recorder)
        self.assertIn("recorder:select", recorder)
        # 화면에 남긴 대본 목록은 서버 상태 배지를 그린다
        self.assertNotIn("state.takes", script)

    def test_studio_page_keeps_the_last_speak_note(self) -> None:
        # 3초마다 다시 그려도 방금 합성 결과·오류 문구를 지우지 않는다
        html = (ROOT / "studio" / "app.html").read_text(encoding="utf-8")
        self.assertIn("let speaking = ''", html)
        self.assertIn("data.recordings.ref.done ? speaking", html)

    def test_paths_cannot_leave_the_listening_set(self) -> None:
        for path in ("/api/listening/../x", "/api/listening/base/../serving.wav", "/api/models/..%2f/evaluate"):
            self.assertIn(self.ask("GET", path, Host="localhost")[0], (404, 409))

    def test_large_uploads_are_refused(self) -> None:
        with mock.patch.object(studio_api, "MAX_AUDIO", 1000):
            self.assertEqual(self.record("ref", studio_api.REFERENCE, self.wav())[0], 413)

    def test_unknown_models_are_not_found(self) -> None:
        for action in ("evaluate", "approve", "promote"):
            self.assertEqual(self.api("POST", f"/api/models/nobody/{action}", {})[0], 404)
        self.assertEqual(self.api("GET", "/api/listening/nobody")[0], 404)

    def test_ipv6_loopback_without_a_port(self) -> None:
        self.assertEqual(self.ask("GET", "/", Host="[::1]")[0], 200)


class ServeTests(ProjectTest):
    def test_preparing_twice_changes_nothing(self) -> None:
        with mock.patch.object(sys, "stdout", io.StringIO()):
            serve.prepare(self.project)
            before = registry.load_state(self.project)
            serve.prepare(self.project)
        self.assertEqual(registry.load_state(self.project), before)
        self.assertEqual(before["prod"], "base")
        with mock.patch.dict(os.environ, {"TTS_GATEWAY_TOKEN": ""}):
            made = serve.token(self.project)
            self.assertEqual(serve.token(self.project), made)
        self.assertGreaterEqual(len(made), 16)


if __name__ == "__main__":
    unittest.main()
