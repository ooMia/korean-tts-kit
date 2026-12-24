#!/usr/bin/env python3
"""통합 화면 API 의 테스트. 게이트웨이를 실제로 켜고, 녹음부터 새 모델로 바꾸는 데까지 HTTP 로만 한다."""

from __future__ import annotations

import hashlib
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
from controller.schema_validator import ValidationError, validate as validate_schema
from eval_tts import DEFAULT_SENTENCES, load_sentences
from fakes import SCRIPTS, voice_of, write
from fixtures import ProjectTest, listening
from generate_bad_examples import synth_voice, write_mono16_wav
from registry import ROOT
from test_tts_gateway import TOKEN, GatewayTest, until

WHISPER = "import sys; sys.path.insert(0, {!r}); from fakes import FakeWhisper as WhisperModel"
SCHEMA_DIR = ROOT / "studio" / "schema"
RECORDING_SCHEMA = json.loads((SCHEMA_DIR / "recording-row.schema.json").read_text(encoding="utf-8"))
UI_STATE_SCHEMA = json.loads((SCHEMA_DIR / "ui-state.schema.json").read_text(encoding="utf-8"))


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
        # L2: 진행 중에는 train 포함 모든 녹음 저장·adopt 가 409 다
        prompt = self.api("GET", "/api/prompts/train")[1]["prompts"][0]
        status, reply = self.record("train", prompt, self.wav(7))
        self.assertEqual(status, 409, reply)
        self.assertEqual(reply["error"]["code"], "conflict")
        self.assertEqual(self.api("POST", f"/api/recordings/train/{prompt['prompt_id']}/adopt/1")[0], 409)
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
        self.assertEqual(json.loads((self.studio.voice["human"] / "adopted.json").read_text(encoding="utf-8")), {number: f"read_{number}_take03.wav"})
        self.assertEqual(self.ask("GET", f"/api/takes/eval/{number}/99.wav", Host="localhost")[0], 404)

    def test_long_evaluation_sentences_are_kept(self) -> None:
        path = self.tmp / "long.wav"
        write_mono16_wav(path, synth_voice(48000, 13.0), 48000)
        sentence = load_sentences(DEFAULT_SENTENCES)["l01"]
        self.assertEqual(self.record("eval", sentence, path.read_bytes())[0], 200)
        self.assertEqual(self.record("ref", studio_api.REFERENCE, path.read_bytes())[0], 422)

    def test_train_rows_follow_recording_row_schema_v1(self) -> None:
        # N1: 서버가 쓴 행이 studio/schema/recording-row.schema.json 을 만족한다
        prompt = self.api("GET", "/api/prompts/train")[1]["prompts"][0]
        self.assertEqual(self.record("train", prompt, self.wav(1))[0], 200)
        row = json.loads((self.studio.inbox / "recordings.jsonl").read_text(encoding="utf-8").splitlines()[0])
        validate_schema(RECORDING_SCHEMA, row)
        self.assertEqual(row["channels"], 1)
        self.assertRegex(row["sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(row["quality_gate"]["verdict"], "pass")
        for key in ("checks", "reasons", "params"):
            self.assertIn(key, row["quality_gate"])
        self.assertEqual(len(row["quality_gate"]["checks"]), 5)
        self.assertEqual(row["filename"], row["audio"])
        self.assertEqual((row["speaker"], row["language"]), ("speaker1", "ko"))
        self.assertEqual((row["status"], row["accepted"]), ("accepted", True))
        # 스키마가 실제로 잘못된 행을 막는다
        broken = {key: value for key, value in row.items() if key != "channels"}
        with self.assertRaises(ValidationError):
            validate_schema(RECORDING_SCHEMA, broken)
        # UI 상태 스키마도 기본 모양을 통과하고, 계약 밖 키는 막는다
        for value in ("quick", "workbench"):
            sample = {
                "version": 1, "mode": value, "tab": "engine",
                "sentence": {"ref": {"prompt_id": "ref", "filter": False},
                             "eval": {"prompt_id": "", "filter": False},
                             "train": {"prompt_id": "p0001", "filter": True}},
                "model": "", "baseline": "base",
                "engine": {"id": "mock", "style": "", "options": {}},
                "eval": {"model": "", "baseline": "", "filter": "all"},
            }
            validate_schema(UI_STATE_SCHEMA, sample)
            with self.assertRaises(ValidationError):
                validate_schema(UI_STATE_SCHEMA, {**sample, "extra": 1})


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

    def test_ipv6_and_uppercase_hosts_open_the_studio(self) -> None:
        # L6: [::1]:9880 · [::1] · ::1 · LOCALHOST:9880 을 모두 이 PC 의 주소로 본다
        for host in ("[::1]", "[::1]:9880", "::1", "LOCALHOST:9880", "127.0.0.1:9880"):
            with self.subTest(host=host):
                self.assertEqual(self.api("GET", "/api/studio", Host=host)[0], 200)
        for host in ("[::1]:9880", "LOCALHOST:9880"):
            self.assertEqual(self.ask("GET", "/api/studio", Host=host, CF_Connecting_IP="203.0.113.9")[0], 404)

    def test_workbench_page_and_shared_scripts(self) -> None:
        status, headers, html = self.ask("GET", "/workbench/", Host="localhost", Authorization="")
        self.assertEqual((status, headers["Content-Type"]), (200, "text/html; charset=utf-8"))
        page = html.decode()
        order = [page.index(f"/studio/{name}") for name in ("session.js", "ui-state.js", "engine-console.js", "workbench.js")]
        self.assertEqual(order, sorted(order))
        for marker in ("Engine Console", "Voice Spec", "Training", "Canary", "Phase 2"):
            self.assertIn(marker, page)
        for name in ("ui-state.js", "engine-console.js", "workbench.js"):
            self.assertEqual(self.ask("GET", f"/studio/{name}", Host="localhost", Authorization="")[0], 200)
        studio_home = self.ask("GET", "/", Host="localhost", Authorization="")[2].decode()
        self.assertIn("/studio/ui-state.js", studio_home)
        self.assertIn('aria-label="모드"', studio_home)
        self.assertIn("간편 모드", studio_home)
        self.assertIn("심화 워크벤치", studio_home)
        self.assertIn('/workbench/?tab=engine', studio_home)
        recorder = self.ask("GET", "/recorder/", Host="localhost", Authorization="")[2].decode()
        self.assertLess(recorder.index("/studio/ui-state.js"), recorder.index("/studio/connect-recorder.js"))
        eval_page = self.ask("GET", "/eval/", Host="localhost", Authorization="")[2].decode()
        self.assertLess(eval_page.index("/studio/ui-state.js"), eval_page.index("/studio/connect-eval.js"))
        self.assertEqual(self.ask("GET", "/workbench/", Host="tts.example.com")[0], 404)
        self.assertEqual(self.ask("GET", "/studio/ui-state.js", Host="tts.example.com")[0], 404)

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

    def test_connected_recorder_saves_fresh_take_and_stops_playback(self) -> None:
        script = (ROOT / "studio" / "connect-recorder.js").read_text(encoding="utf-8")
        # 버튼으로 녹음을 멈춘 뒤 Enter 를 누르면 다시 녹음하지 않고 저장한다
        self.assertIn("document.activeElement === $('recordBtn')", script)
        self.assertIn("const justRecorded =", script)
        self.assertIn("if (!justRecorded &&", script)
        # 녹음을 시작하면 앞선 take 재생을 멈추고, 녹음 중에는 틀지 않는다
        self.assertIn("classList.contains('recording')", script)
        self.assertIn("['recordBtn', 'rerecordBtn']", script)
        self.assertIn("player.pause(); }, true)", script)
        self.assertIn("if (recording()) throw new Error", script)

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

    def test_prepare_recovers_when_base_exists_but_state_is_missing(self) -> None:
        # L1: base 등록 뒤 change_state 전에 끊긴 상태(폴더만 있고 serving.json 없음)에서도 prepare() 가 이어 붙인다
        with mock.patch.object(sys, "stdout", io.StringIO()):
            serve.prepare(self.project)
        (self.project.models / "serving.json").unlink()
        self.assertTrue(self.project.model("base").exists())
        with mock.patch.object(sys, "stdout", io.StringIO()):
            serve.prepare(self.project)
            serve.prepare(self.project)
        self.assertEqual(registry.load_state(self.project)["prod"], "base")
        self.assertEqual([path.name for path in self.project.models.glob("base")], ["base"])


class EngineEmbedTests(StudioTest):
    """9880 한 포트에 임베드된 컨트롤러·프리셋·/api/serving."""

    def synthesize(self, payload: object, **headers: str) -> tuple[int, dict, bytes]:
        return self.ask("POST", "/v1/synthesize", payload, **{"Host": "localhost", **headers})

    def test_engines_catalog_has_mock_and_gpt_sovits_with_schema(self) -> None:
        status, body = self.api("GET", "/api/engines")
        self.assertEqual(status, 200)
        engines = {item["engine_id"]: item for item in body["engines"]}
        self.assertEqual(set(engines), {"mock", "gpt_sovits"})
        self.assertEqual(body["default_engine"], "mock")
        for item in engines.values():
            self.assertEqual(item["options_schema"]["type"], "object")
            self.assertIn("styles", item["capabilities"])
        # N2: 참조 음성은 data/eval 의 ref.wav·ref.txt 하나이고 기본 style 은 ref 다
        self.assertEqual(engines["gpt_sovits"]["capabilities"]["styles"], [])
        self.assertEqual(self.record("ref", studio_api.REFERENCE, self.wav())[0], 200)
        status, body = self.api("GET", "/api/engines")
        gsv_engine = {item["engine_id"]: item for item in body["engines"]}["gpt_sovits"]
        self.assertEqual(gsv_engine["capabilities"]["styles"], ["ref"])
        self.assertEqual(gsv_engine["capabilities"]["default_style"], "ref")

    def test_engine_health_reports_gateway_state(self) -> None:
        until(lambda: self.health()[0] == 200)
        status, body = self.api("GET", "/api/engines/health")
        self.assertEqual(status, 200)
        self.assertTrue(body["engines"]["mock"]["ok"])
        self.assertEqual(body["gateway"]["status"], "ok")
        self.assertIn("revision", body["gateway"])
        self.assertEqual(body["status"], "degraded")  # gpt_sovits: 아직 참조 음성이 없다
        self.assertFalse(body["engines"]["gpt_sovits"]["ok"])
        self.record("ref", studio_api.REFERENCE, self.wav())
        status, body = self.api("GET", "/api/engines/health")
        self.assertTrue(body["engines"]["gpt_sovits"]["ok"])
        self.assertEqual(body["engines"]["gpt_sovits"]["styles"], ["ref"])
        self.assertEqual(body["status"], "ok")

    def test_synthesize_mock_returns_wav_and_header(self) -> None:
        status, headers, wav = self.synthesize({
            "text": "안녕하세요.", "style": "default", "engine": "mock",
            "options": {"duration_sec": 0.4, "frequency": 500},
        })
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "audio/wav")
        self.assertEqual(headers["X-TTS-Engine"], "mock")
        self.assertEqual(wav[:4], b"RIFF")
        self.assertGreater(len(wav), 44)

    def test_synthesize_uses_default_engine_when_omitted(self) -> None:
        status, headers, _wav = self.synthesize({"text": "기본 엔진", "options": {"duration_sec": 0.2}})
        self.assertEqual(status, 200)
        self.assertEqual(headers["X-TTS-Engine"], "mock")

    def test_synthesize_contract_errors(self) -> None:
        status, _, raw = self.synthesize(b"{not json")
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw)["error"]["code"], "invalid_json")
        status, _, raw = self.synthesize({"text": "안녕", "engine": "mock", "temperature": 0.5})
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw)["error"]["code"], "unknown_field")
        status, _, raw = self.synthesize({"text": "안녕", "engine": "mock", "options": {"frequency": 99999}})
        self.assertEqual(status, 400)
        error = json.loads(raw)["error"]
        self.assertEqual(error["code"], "invalid_request")
        self.assertTrue(error["details"])
        status, _, raw = self.synthesize({"text": "안녕", "engine": "nope"})
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(raw)["error"]["code"], "engine_not_found")
        status, _, _ = self.ask("POST", "/v1/synthesize", {"text": "안녕", "engine": "mock"}, Host="localhost", Authorization="")
        self.assertEqual(status, 401)
        status, _, _ = self.ask("GET", "/v1/synthesize", Host="localhost")
        self.assertEqual(status, 405)

    def test_synthesize_without_reference_is_409(self) -> None:
        until(lambda: self.health()[0] == 200)
        status, _, raw = self.synthesize({"text": "안녕하세요.", "style": "ref", "engine": "gpt_sovits"})
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(raw)["error"]["code"], "reference_missing")

    def test_synthesize_gpt_sovits_uses_the_gateway_engine_pool(self) -> None:
        until(lambda: self.health()[0] == 200)
        self.assertEqual(self.record("ref", studio_api.REFERENCE, self.wav())[0], 200)
        status, headers, wav = self.synthesize({
            "text": "안녕하세요.", "style": "ref", "engine": "gpt_sovits", "options": {"top_k": 9},
        })
        self.assertEqual(status, 200, wav[:200])
        self.assertEqual(headers["Content-Type"], "audio/wav")
        self.assertEqual(headers["X-TTS-Engine"], "gpt_sovits")
        self.assertEqual(voice_of(wav), 100)  # 지금 served 모델(base)의 목소리
        serving = self.api("GET", "/api/serving")[1]
        self.assertGreaterEqual(serving["requests"]["base"]["count"], 1)

    def test_synthesize_and_workbench_are_closed_outside_this_pc(self) -> None:
        body = {"text": "안녕", "engine": "mock"}
        self.assertEqual(self.ask("POST", "/v1/synthesize", body, Host="tts.example.com")[0], 404)
        self.assertEqual(self.ask("POST", "/v1/synthesize", body, Host="localhost", CF_Connecting_IP="203.0.113.9")[0], 404)
        self.assertEqual(self.ask("POST", "/v1/synthesize", body, Host="localhost", X_Forwarded_For="203.0.113.9")[0], 404)
        self.assertEqual(self.ask("GET", "/workbench/", Host="tts.example.com")[0], 404)
        self.assertEqual(self.ask("GET", "/workbench/", Host="localhost", X_Forwarded_For="203.0.113.9")[0], 404)
        self.assertEqual(self.ask("GET", "/api/engines", Host="tts.example.com")[0], 404)

    def test_presets_are_validated_and_saved(self) -> None:
        self.assertEqual(self.api("GET", "/api/engines/presets"), (200, {"presets": {}}))
        status, reply = self.api("POST", "/api/engines/presets", {"engine_id": "mock", "options": {"duration_sec": 1.5}})
        self.assertEqual(status, 200, reply)
        self.assertTrue(reply["saved"])
        self.assertEqual(reply["options"]["duration_sec"], 1.5)
        self.assertEqual(reply["options"]["tone"], "sine")  # 스키마 기본값 병합
        self.assertEqual(self.api("GET", "/api/engines/presets")[1]["presets"]["mock"]["duration_sec"], 1.5)
        stored = json.loads((self.project.data / "studio" / "engine-presets.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["mock"]["frequency"], 440.0)
        self.assertEqual(self.ask("POST", "/api/engines/presets", {"engine_id": "mock", "options": {"frequency": 99999}}, Host="localhost")[0], 422)
        self.assertEqual(self.ask("POST", "/api/engines/presets", {"engine_id": "nope", "options": {}}, Host="localhost")[0], 404)
        self.assertEqual(self.ask("POST", "/api/engines/presets", b"{not json", Host="localhost")[0], 422)
        # 실패한 저장은 파일을 바꾸지 않는다
        self.assertEqual(self.api("GET", "/api/engines/presets")[1]["presets"]["mock"]["duration_sec"], 1.5)

    def test_serving_reports_state_events_and_request_stats(self) -> None:
        until(lambda: self.health()[0] == 200)
        self.assertEqual(self.record("ref", studio_api.REFERENCE, self.wav())[0], 200)
        self.assertEqual(self.speech()[0], 200)
        status, body = self.api("GET", "/api/serving")
        self.assertEqual(status, 200)
        self.assertEqual(body["serving"]["prod"], "base")
        self.assertEqual(body["serving"]["revision"], 1)
        self.assertIn("base", body["requests"])
        self.assertGreaterEqual(body["requests"]["base"]["count"], 1)
        self.assertEqual(body["requests"]["base"]["failed"], 0)
        self.assertIsNotNone(body["requests"]["base"]["p95_sec"])
        self.assertTrue(any(event["event"] == "bootstrapped" for event in body["events"]))


class ApprovalTests(StudioTest):
    def make_candidate(self) -> str:
        registry.register(self.project, "cand", *self.weights("cand", 101))
        folder = self.project.data / "gates" / "20260101-cand"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "eval_manifest.json").write_text(json.dumps({"sentences": []}), encoding="utf-8")
        registry.record_evaluation(self.project, "cand", gate={
            "passed": True, "baseline": "base", "at": registry.now(),
            "folder": folder.relative_to(self.project.root).as_posix(),
        })
        return "cand"

    def test_broken_json_is_422_and_keeps_the_old_file(self) -> None:
        model = self.make_candidate()
        path = self.project.data / "gates" / "20260101-cand" / "eval_results.json"
        self.assertEqual(self.api("POST", f"/api/models/{model}/approve", b"{broken")[0], 422)
        self.assertFalse(path.exists())
        path.write_text('{"old": true}\n', encoding="utf-8")
        self.assertEqual(self.api("POST", f"/api/models/{model}/approve", b"{broken")[0], 422)
        self.assertEqual(path.read_text(encoding="utf-8"), '{"old": true}\n')
        self.assertEqual(self.api("POST", f"/api/models/{model}/approve", b"[]")[0], 422)

    def test_rejected_listening_is_409_and_keeps_the_old_file(self) -> None:
        model = self.make_candidate()
        folder = self.project.data / "gates" / "20260101-cand"
        path = folder / "eval_results.json"
        path.write_text('{"old": true}\n', encoding='utf-8')
        bad = {"tool": "korean-tts-kit eval-ui", "demo": False, "mushra": {"rows": []}, "turing": {"rows": []}}
        status, reply = self.api("POST", f"/api/models/{model}/approve", bad)
        self.assertEqual(status, 409, reply)
        self.assertEqual(path.read_text(encoding="utf-8"), '{"old": true}\n')
        self.assertEqual(list(folder.glob("eval_results.json.part")), [])
        self.assertNotIn("listening", registry.load_manifest(self.project, model)["eval_summary"])

    def test_approved_results_are_written_atomically_and_hashed(self) -> None:
        model = self.make_candidate()
        folder = self.project.data / "gates" / "20260101-cand"
        path = folder / "eval_results.json"
        status, reply = self.api("POST", f"/api/models/{model}/approve", listening(model, "base"))
        self.assertEqual(status, 200, reply)
        self.assertEqual(list(folder.glob("eval_results.json.part")), [])
        stored = registry.load_manifest(self.project, model)["eval_summary"]["listening"]
        self.assertTrue(stored["passed"])
        self.assertEqual(stored["results_sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["tool"], "korean-tts-kit eval-ui")


class StatusTests(StudioTest):
    def test_imported_inbox_folder_counts_in_done_and_missing(self) -> None:
        # L4: 다른 inbox 폴더의 녹음도 status.done 과 missing 에 같이 반영된다
        before = self.api("GET", "/api/studio")[1]
        self.assertEqual(before["recordings"]["train"], {"done": 0, "total": 50})
        self.assertIn("학습 문장 10개", before["missing"])
        prompt = self.api("GET", "/api/prompts/train")[1]["prompts"][0]
        other = self.project.data / "inbox" / "other"
        other.mkdir(parents=True, exist_ok=True)
        filename = f"read_{prompt['prompt_id']}_take01.wav"
        row = {
            "created_at": registry.now(), "prompt_id": prompt["prompt_id"], "purpose": "read", "take": 1,
            "filename": filename, "audio": filename, "text": prompt["text"], "speaker": studio_api.SPEAKER,
            "language": "ko", "duration_sec": 4.0, "sample_rate": 48000, "channels": 1,
            "license": prompt["license"], "status": "accepted", "accepted": True,
            "quality_gate": {"verdict": "pass", "checks": [], "reasons": [], "params": {}},
        }
        (other / "recordings.jsonl").write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
        (other / filename).write_bytes(self.wav())
        after = self.api("GET", "/api/studio")[1]
        self.assertEqual(after["recordings"]["train"], {"done": 1, "total": 50})
        self.assertIn("학습 문장 9개", after["missing"])
        prompts = self.api("GET", "/api/prompts/train")[1]
        self.assertIn(prompt["prompt_id"], prompts["recorded"])
        imported = [item for item in prompts["takes"][prompt["prompt_id"]] if item.get("read_only")]
        self.assertEqual(len(imported), 1)
        self.assertEqual(imported[0]["source"], "other")
        # 가져온 녹음은 읽기 전용: 반영·듣기는 inbox/studio 정본만
        self.assertEqual(self.api("POST", f"/api/recordings/train/{prompt['prompt_id']}/adopt/1")[0], 404)
        self.assertEqual(self.ask("GET", f"/api/takes/train/{prompt['prompt_id']}/1.wav", Host="localhost")[0], 404)


class ModelErrorTests(StudioTest):
    def test_unknown_model_is_404_and_unmet_precondition_stays_409(self) -> None:
        # L5: 없는 모델 id 는 404, 있는 모델의 전제 조건 미충족은 409
        for method, path in (
            ("GET", "/api/listening/ghost"),
            ("POST", "/api/models/ghost/evaluate"),
            ("POST", "/api/models/ghost/approve"),
            ("POST", "/api/models/ghost/promote"),
        ):
            with self.subTest(path=path):
                status, body = self.api(method, path, {} if method == "POST" else None)
                self.assertEqual(status, 404, body)
                self.assertEqual(body["error"]["code"], "not_found")
        status, body = self.api("GET", "/api/listening/base")
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "conflict")
        status, body = self.api("POST", "/api/models/base/approve", b"{}")
        self.assertEqual(status, 409)
        status, body = self.api("POST", "/api/models/base/promote")
        self.assertEqual(status, 409)


if __name__ == "__main__":
    unittest.main()
