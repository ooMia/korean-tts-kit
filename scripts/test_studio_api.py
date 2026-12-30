#!/usr/bin/env python3
"""통합 화면 API 의 테스트. 게이트웨이를 실제로 켜고, 녹음부터 새 모델로 바꾸는 데까지 HTTP 로만 한다."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import shutil
import sys
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

import checkpoints
import registry
import engine
import failure_codes
import failure_router
import gate_check
import gate_migrate
import ready_check
import script_check
import serve
import studio_api
import studio_workbench
import tts_gateway
from controller.schema_validator import ValidationError, validate as validate_schema
from engines.gpt_sovits.adapter import build_payload, list_styles, resolve_reference
from eval_tts import DEFAULT_SENTENCES, load_sentences
from fakes import SCRIPTS, make_wav, voice_of, write
from fixtures import ProjectTest, listening, make_snapshot
from generate_bad_examples import hard_clip, scale, synth_low_boost, synth_voice, write_mono16_wav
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

    def ensure_ref(self) -> dict:
        """테스트용 참조 음성을 두고 지금 참조 스냅샷을 돌려준다(게이트의 reference 기록용)."""
        evaluation = self.project.data / "eval"
        wav = evaluation / "ref.wav"
        if not wav.is_file():
            evaluation.mkdir(parents=True, exist_ok=True)
            wav.write_bytes(make_wav("참조 음성입니다", seconds=4.0))
            (evaluation / "ref.txt").write_text("참조 음성입니다\n", encoding="utf-8")
        return gate_check.reference_snapshot(self.project)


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
        self.assertEqual(len(row["quality_gate"]["checks"]), 11)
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
    def test_commercial_gateway_does_not_log_token(self):
        with mock.patch.dict(os.environ, TTS_COMMERCIAL_ONLY="true", TTS_GATEWAY_TOKEN=TOKEN), \
             mock.patch.object(sys, "stdout", io.StringIO()) as output, \
             mock.patch.object(serve.tts_gateway, "serve"):
            serve.start(self.project, mock.Mock())
        self.assertNotIn(TOKEN, output.getvalue())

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

    def test_commercial_policy_in_embedded_controller(self):
        with mock.patch.dict(os.environ, TTS_COMMERCIAL_ONLY="true"):
            status, body = self.api("GET", "/api/engines")
            self.assertEqual(status, 200)
            for item in body["engines"]:
                self.assertEqual(item["license"]["commercial_use"], "unknown")
                self.assertEqual(self.synthesize({"text": "test", "engine": item["engine_id"]})[0], 403)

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
            "reference": self.ensure_ref(),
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


class ModelProfileApiTests(StudioTest):
    """사전 학습 모델 프로필 API · Zero-Shot 등록 · v5 파인튜닝 400 거절(Zero-Shot 전용)."""

    def test_profiles_endpoint_reports_registry_and_local_weight_state(self) -> None:
        status, body = self.api("GET", "/api/models/profiles")
        self.assertEqual(status, 200, body)
        self.assertEqual((body["default"], body["env_var"]), ("v2ProPlus", "PRETRAINED_MODELS_ROOT"))
        self.assertEqual([item["id"] for item in body["profiles"]], ["v2ProPlus", "v5-turbo", "v5-dev"])
        by_id = {item["id"]: item for item in body["profiles"]}
        self.assertEqual(body["zero_shot_only_notice_ko"], "Zero-Shot 전용 · 업스트림 파인튜닝 미지원")
        turbo = by_id["v5-turbo"]
        self.assertTrue(turbo["zero_shot_ready"])
        self.assertFalse(turbo["finetune_ready"])
        self.assertFalse(turbo["supports_finetune"])
        self.assertTrue(turbo["zero_shot_only"])
        self.assertFalse(turbo["experimental_finetune"])
        self.assertEqual(turbo["zero_shot_only_notice_ko"], "Zero-Shot 전용 · 업스트림 파인튜닝 미지원")
        self.assertIsNone(turbo["finetune_plan"])
        self.assertIn("gsv-v5-pretrained", turbo["resolved_dir"])
        self.assertIn("promote.py", " ".join(turbo["zero_shot_plan"]["command"]))
        v2 = by_id["v2ProPlus"]
        self.assertTrue(v2["finetune_ready"])
        self.assertFalse(v2["zero_shot_only"])
        self.assertFalse(v2["experimental_finetune"])
        self.assertIsNotNone(v2["finetune_plan"])
        self.assertEqual(v2["finetune_plan"]["mode"], "finetune")
        self.assertTrue(by_id["v5-dev"]["zero_shot_only"])
        self.assertFalse(by_id["v5-dev"]["finetune_ready"])
        self.assertIsNone(by_id["v5-dev"]["finetune_plan"])

        # 누락 가중치 → 친절한 경로 안내 + 체크 명령
        (self.project.sovits_root / "GPT_SoVITS/pretrained_models/gsv-v5-pretrained/vocoder.pth").unlink()
        status, body = self.api("GET", "/api/models/profiles")
        turbo = {item["id"]: item for item in body["profiles"]}["v5-turbo"]
        self.assertFalse(turbo["zero_shot_ready"])
        self.assertIn("gsv-v5-pretrained/vocoder.pth", turbo["missing_zero_shot"])
        self.assertIn("gsv-v5-pretrained", turbo["check_command"])
        self.assertIn(r"F:\FDE\GPT-SOVITS\GPT_SOVITS\PRETRAINED_MODELS\gsv-v5-pretrained", turbo["check_command_windows"])

        status, config = self.api("GET", "/api/runs/config")
        self.assertEqual(status, 200)
        self.assertEqual(config["engine"]["model_profile"], "v2ProPlus")
        self.assertNotIn("gpt_sovits_root", json.dumps(config))

    def test_zero_shot_train_registers_profile_model_and_rejects_bad_input(self) -> None:
        for bad in ({"model_profile": "nope", "mode": "zero-shot"}, {"model_profile": "v5-turbo", "mode": "nope"}, {"nope": 1}):
            self.assertEqual(self.api("POST", "/api/train", bad)[0], 422, bad)
        # 참조 음성이 없으면 Zero-Shot 등록도 거절한다
        status, body = self.api("POST", "/api/train", {"model_profile": "v5-turbo", "mode": "zero-shot"})
        self.assertEqual(status, 409, body)
        self.assertIn("참조 음성", body["error"]["message"])

        # Zero-Shot 은 참조 음성만 있으면 된다(평가·학습 문장 녹음은 필요 없다)
        self.record_all("ref")
        status, body = self.api("POST", "/api/train", {"model_profile": "v5-turbo", "mode": "zero-shot"})
        self.assertEqual(status, 200, body)
        self.assertEqual((body["kind"], body["model_id"], body["running"]), ("zero-shot", "base-v5turbo", True))
        until(lambda: not self.studio.running, 90)
        self.assertEqual(self.studio.work.code, 0, self.studio.work.report()["lines"])
        manifest = registry.load_manifest(self.project, "base-v5turbo")
        self.assertEqual((manifest["config"]["model_profile"], manifest["config"]["mode"]), ("v5-turbo", "zero-shot"))
        self.assertEqual(manifest["status"], "staging")
        self.assertEqual(json.loads(self.project.weights("base-v5turbo")[1].read_text(encoding="utf-8"))["voice"], 120)
        studio = self.api("GET", "/api/studio")[1]
        model = {item["id"]: item for item in studio["models"]}["base-v5turbo"]
        self.assertEqual((model["model_profile"], model["mode"]), ("v5-turbo", "zero-shot"))
        # 두 번째 요청은 이미 등록된 모델을 알려 준다
        status, body = self.api("POST", "/api/train", {"model_profile": "v5-turbo", "mode": "zero-shot"})
        self.assertEqual((status, body["already"], body["model_id"]), (200, True, "base-v5turbo"))
        # v2ProPlus Zero-Shot 은 serve.py 가 만든 base 그 자체다
        status, body = self.api("POST", "/api/train", {"model_profile": "v2ProPlus", "mode": "zero-shot"})
        self.assertEqual((status, body["already"], body["model_id"]), (200, True, "base"))

    def test_zero_shot_missing_weights_returns_guidance_and_v5_finetune_is_400(self) -> None:
        self.record_all("ref")
        (self.project.sovits_root / "GPT_SoVITS/pretrained_models/gsv-v5-pretrained/s2Gv5turbo.pth").unlink()
        status, body = self.api("POST", "/api/train", {"model_profile": "v5-turbo", "mode": "zero-shot"})
        self.assertEqual(status, 409, body)
        message = body["error"]["message"]
        for word in ("s2Gv5turbo.pth", "gsv-v5-pretrained", r"F:\FDE\GPT-SOVITS\GPT_SOVITS\PRETRAINED_MODELS\gsv-v5-pretrained"):
            self.assertIn(word, message)
        self.assertFalse(self.project.model("base-v5turbo").exists())

        # 가중치를 되돌리고 v5-turbo 로 소수 데이터셋 파인튜닝을 요청하면 HTTP 400 + 명확한 한국어 오류
        write(self.project.sovits_root / "GPT_SoVITS/pretrained_models/gsv-v5-pretrained/s2Gv5turbo.pth", json.dumps({"voice": 120}))
        self.record_all("eval")
        self.record_all("train", 12)
        for profile in ("v5-turbo", "v5-dev"):
            with self.subTest(profile=profile):
                status, body = self.api("POST", "/api/train", {"model_profile": profile, "mode": "finetune"})
                self.assertEqual(status, 400, body)
                message = body["error"]["message"]
                self.assertIn("Zero-Shot 전용", message)
                self.assertIn("파인튜닝을 지원하지 않는다", message)
                self.assertIn("v2ProPlus", message)
                self.assertFalse(self.studio.running)
        runs = self.project.data / "runs"
        self.assertEqual(list(runs.glob("*")) if runs.exists() else [], [])
        models = self.api("GET", "/api/studio")[1]["models"]
        self.assertNotIn("v5-turbo", [item.get("model_profile") for item in models])


class WorkbenchPhase2Tests(StudioTest):
    """심화 워크벤치 ② QC · ③ Training · ④ Eval 라우트(Phase 2)."""

    GATE_LIMITS_KEYS = ("max_cer_increase", "max_rtf", "max_p95_sec", "clip_run", "asr_model")

    def jsonl_rows(self, prompt_ids: list[str], **overrides) -> str:
        """독립 녹음기가 쓰는 recordings.jsonl 행(스키마 v1, sha256 선택)."""
        table = {item["prompt_id"]: item for item in self.api("GET", "/api/prompts/train")[1]["prompts"]}
        lines = []
        for number, pid in enumerate(prompt_ids):
            prompt = table[pid]
            name = f"read_{pid}_take01.wav"
            row = {
                "created_at": registry.now(), "prompt_id": pid, "purpose": "read", "take": 1,
                "filename": name, "audio": name, "text": prompt["text"], "speaker": studio_api.SPEAKER,
                "language": "ko", "duration_sec": round(4.5 + 0.05 * number, 2), "sample_rate": 48000, "channels": 1,
                "license": prompt.get("license", "CC-BY-4.0"), "status": "accepted", "accepted": True,
                "quality_gate": {"verdict": "pass", "checks": [], "reasons": [], "params": {}},
            }
            row.update(overrides)
            lines.append(json.dumps(row, ensure_ascii=False))
        return "\n".join(lines) + "\n"

    def post_text(self, path: str, text: str) -> tuple[int, dict]:
        status, _, body = self.ask("POST", path, text.encode("utf-8"), Host="localhost", Content_Type="text/plain; charset=utf-8")
        return status, json.loads(body)

    def gate_record(self, model: str = "cand", **changes) -> dict:
        record = {
            "passed": True, "baseline": "base", "at": registry.now(),
            "folder": f"data/gates/20260101-{model}", "limits": dict(self.project.config["gate"]), "reasons": [],
            "cer": {"baseline": 5.0, "candidate": 5.4, "difference": 0.4, "interval": [-0.5, 1.3]},
            "rtf": 0.42, "p95_sec": 2.1, "reference": self.ensure_ref(),
        }
        record.update(changes)
        return record

    def add_candidate(self, model: str = "cand", voice: int = 101, gate: dict | None = None,
                      gate_file: dict | None = None) -> str:
        registry.register(self.project, model, *self.weights(model, voice))
        if gate is not None:
            registry.record_evaluation(self.project, model, gate=gate)
        if gate_file is not None:
            folder = self.project.data / "gates" / f"20260101-{model}"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "gate.json").write_text(json.dumps(gate_file), encoding="utf-8")
            (folder / "eval_manifest.json").write_text(json.dumps({"sentences": []}), encoding="utf-8")
        return model

    # --- ② Voice Spec & Dataset QC ---

    def test_voice_spec_and_dataset_empty_state(self) -> None:
        status, spec = self.api("GET", "/api/voice-spec")
        self.assertEqual(status, 200)
        self.assertFalse(spec["ref"]["exists"])
        self.assertEqual((spec["limits"]["min_sec"], spec["limits"]["max_sec"]), (3.0, 10.0))
        self.assertEqual((spec["limits"]["channels"], spec["limits"]["bit_depth"]), (1, 16))
        self.assertEqual(spec["limits"]["target_sr"], [24000, 44100])
        self.assertEqual(spec["quality_ids"], [
            "clipping", "volume", "duration", "padding", "snr",
            "peak", "clarity", "active_rms", "bandwidth", "dc_offset", "internal_silence",
        ])
        self.assertEqual(spec["licenses"], ["Apache-2.0", "MIT", "CC-BY-4.0", "CC0-1.0"])
        for key in ("clip_abs", "rms_fail_dbfs", "rms_warn_dbfs", "min_sec", "max_sec", "pad_fail_ms", "pad_warn_ms", "snr_fail_db", "snr_warn_db",
                    "peak_warn_dbfs", "peak_fail_dbfs", "clarity_warn_db", "clarity_fail_db", "active_rms_warn_db", "active_rms_fail_db",
                    "baseline_min_samples", "band_cutoff_hz", "band_warn_db", "band_fail_db", "dc_offset_warn", "internal_silence_warn_ms"):
            self.assertIn(key, spec["thresholds"])
        # 참조 음성을 녹음하면 파일 헤더를 실제로 읽어 실측을 채운다
        self.assertEqual(self.record("ref", studio_api.REFERENCE, self.wav())[0], 200)
        status, spec = self.api("GET", "/api/voice-spec")
        self.assertTrue(spec["ref"]["exists"] and spec["ref_text"])
        self.assertAlmostEqual(spec["ref"]["duration_sec"], 5.0, places=1)
        self.assertEqual((spec["ref"]["sample_rate"], spec["ref"]["channels"], spec["ref"]["bit_depth"]), (48000, 1, 16))
        # 빈 데이터: 스냅샷 0 · 작업용 번들 없음 · 게이트 모두 unmet
        status, data = self.api("GET", "/api/dataset")
        self.assertEqual(status, 200)
        self.assertEqual((data["snapshots"], data["latest"], data["prompts_count"]), ([], None, 50))
        self.assertFalse(data["bundle"]["exists"])
        self.assertEqual(data["bundle"]["gates"]["1"]["gate"], "unmet")
        status, bundle = self.api("GET", "/api/bundle")
        self.assertEqual(status, 200)
        self.assertFalse(bundle["exists"])
        self.assertEqual((bundle["artifacts"], bundle["artifacts_count"]), ([], 0))

    def test_dataset_snapshot_summary_and_corrupt_snapshot_409(self) -> None:
        folder = make_snapshot(self.project, 3)
        status, data = self.api("GET", "/api/dataset")
        self.assertEqual(status, 200)
        self.assertEqual(len(data["snapshots"]), 1)
        snap = data["snapshots"][0]
        self.assertEqual(snap["name"], folder.name)
        self.assertEqual(data["latest"], folder.name)
        self.assertEqual(snap["train"] + snap["val"], 3)
        self.assertEqual(snap["added"], 3)
        self.assertEqual((snap["removed"], snap["held_count"]), (0, 0))
        self.assertTrue(snap["created_at"])
        # 빈 본문 검증은 최신 스냅샷 번들을 본다
        status, _, body = self.ask("POST", "/api/dataset/validate", b"", Host="localhost")
        validated = json.loads(body)
        self.assertEqual(status, 200, validated)
        self.assertTrue(validated["valid"])
        self.assertEqual(validated["source"], folder.name)
        self.assertEqual(validated["gates"]["1"]["gate"], "done")
        self.assertEqual(validated["gates"]["2"]["gate"], "done")
        self.assertEqual(validated["gates"]["3"]["gate"], "ready")
        # 스냅샷 파일이 바뀌면 검증 실패로 409 를 돌려준다
        (folder / "extra.txt").write_text("tampered\n", encoding="utf-8")
        status, body = self.api("GET", "/api/dataset")
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "conflict")

    def test_dataset_takes_quality_results(self) -> None:
        prompt = self.api("GET", "/api/prompts/train")[1]["prompts"][0]
        self.assertEqual(self.record("train", prompt, self.wav(1))[0], 200)
        self.assertEqual(self.record("train", prompt, self.wav(2))[0], 200)
        number = next(iter(load_sentences(DEFAULT_SENTENCES)))
        sentence = load_sentences(DEFAULT_SENTENCES)[number]
        self.assertEqual(self.record("eval", {"prompt_id": number, "text": sentence["text"]}, self.wav(3))[0], 200)
        status, data = self.api("GET", "/api/dataset/takes?kind=train")
        self.assertEqual(status, 200, data)
        takes = data["takes"][prompt["prompt_id"]]
        self.assertEqual([item["take"] for item in takes], [1, 2])
        self.assertEqual([item["adopted"] for item in takes], [False, True])
        quality = takes[1]["quality"]
        self.assertEqual(quality["verdict"], "pass")
        self.assertEqual([check["id"] for check in quality["checks"]], [
            "clipping", "volume", "duration", "padding", "snr",
            "peak", "clarity", "active_rms", "bandwidth", "dc_offset", "internal_silence",
        ])
        for check in quality["checks"]:
            self.assertEqual(check["status"], "pass")
            self.assertTrue(check["detail"])
        self.assertIsNotNone(takes[1]["duration_sec"])
        self.assertTrue(takes[1]["created_at"])
        # 기존 행에 저장된 quality_gate 가 있으면 그대로 싣는다
        rows = [json.loads(line) for line in (self.studio.inbox / "recordings.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(rows[1]["quality_gate"]["verdict"], "pass")
        status, data = self.api("GET", "/api/dataset/takes?kind=eval")
        self.assertEqual(status, 200, data)
        eval_takes = data["takes"][number]
        self.assertEqual(len(eval_takes), 1)
        self.assertEqual(eval_takes[0]["quality"]["verdict"], "pass")
        self.assertEqual(len(eval_takes[0]["quality"]["checks"]), 11)
        status, body = self.api("GET", "/api/dataset/takes?kind=bogus")
        self.assertEqual((status, body["error"]["code"]), (404, "not_found"))

    def test_dataset_quality_check_judges_without_saving(self) -> None:
        # 측면 재녹음 패널: 저장하지 않고 11항목 품질 게이트를 바로 판정한다(저장 규칙과 같은 기준).
        status, _, body = self.ask("POST", "/api/dataset/quality-check?kind=train", self.wav(1), Host="localhost", Content_Type="audio/wav")
        reply = json.loads(body)
        self.assertEqual(status, 200, reply)
        self.assertEqual(reply["kind"], "train")
        self.assertTrue(reply["savable"])
        self.assertEqual(reply["blocking_reasons"], [])
        self.assertEqual(reply["quality"]["verdict"], "pass")
        self.assertEqual([check["id"] for check in reply["quality"]["checks"]], list(studio_workbench.QUALITY_IDS))
        self.assertAlmostEqual(reply["duration_sec"], 5.0, places=1)
        self.assertEqual((reply["sample_rate"], reply["channels"]), (48000, 1))
        # 판정만 하고 저장하지 않는다
        self.assertEqual(self.api("GET", "/api/dataset/takes?kind=train")[1]["takes"], {})

        # 불량(클리핑)은 저장할 수 없다 — blocking_reasons 에 이유가 온다
        clipped = self.tmp / "clipped.wav"
        write_mono16_wav(clipped, hard_clip(scale(synth_voice(48000, 5.0, seed=3), 5.0), 0.9995), 48000)
        status, _, body = self.ask("POST", "/api/dataset/quality-check?kind=train", clipped.read_bytes(), Host="localhost", Content_Type="audio/wav")
        bad = json.loads(body)
        self.assertEqual(status, 200, bad)
        self.assertFalse(bad["savable"])
        self.assertEqual(bad["quality"]["verdict"], "fail")
        self.assertTrue(any("클리핑" in reason for reason in bad["blocking_reasons"]))
        self.assertIn("clipping", [check["id"] for check in bad["quality"]["checks"] if check["status"] == "fail"])

        # 평가 문장은 긴 문장을 허용한다: 길이 불량은 train 은 막고 eval 은 막지 않는다
        long_wav = self.tmp / "long.wav"
        write_mono16_wav(long_wav, synth_voice(48000, 5.0, seed=5) * 3, 48000)
        long_bytes = long_wav.read_bytes()
        status, _, body = self.ask("POST", "/api/dataset/quality-check?kind=train", long_bytes, Host="localhost", Content_Type="audio/wav")
        long_train = json.loads(body)
        self.assertEqual(status, 200, long_train)
        self.assertFalse(long_train["savable"])
        self.assertTrue(any("허용 범위" in reason for reason in long_train["blocking_reasons"]))
        status, _, body = self.ask("POST", "/api/dataset/quality-check?kind=eval", long_bytes, Host="localhost", Content_Type="audio/wav")
        long_eval = json.loads(body)
        self.assertEqual(status, 200, long_eval)
        self.assertTrue(long_eval["savable"])
        self.assertEqual([check["status"] for check in long_eval["quality"]["checks"] if check["id"] == "duration"], ["fail"])

        # 잘못된 요청
        self.assertEqual(self.ask("POST", "/api/dataset/quality-check?kind=bogus", self.wav(1), Host="localhost", Content_Type="audio/wav")[0], 404)
        self.assertEqual(self.ask("POST", "/api/dataset/quality-check?kind=train", b"", Host="localhost", Content_Type="audio/wav")[0], 422)
        self.assertEqual(self.ask("POST", "/api/dataset/quality-check?kind=train", b"not a wav", Host="localhost", Content_Type="audio/wav")[0], 422)

    def test_bundle_import_recordings_valid_and_gates(self) -> None:
        prompts = [item["prompt_id"] for item in self.api("GET", "/api/prompts/train")[1]["prompts"]]
        first = self.jsonl_rows(prompts[:3])
        status, reply = self.post_text("/api/bundle/import-recordings?split_ratio=0&seed=42", first)
        self.assertEqual(status, 200, reply)
        self.assertTrue(reply["valid"], reply)
        self.assertEqual((reply["bundle"], reply["rows"]), ("data/studio/pipeline_bundle.json", 3))
        self.assertEqual((reply["added"], reply["skipped"], reply["prompts_added"]), (3, 0, 3))
        self.assertEqual(reply["gates"]["0"]["gate"], "done")
        self.assertEqual(reply["gates"]["1"]["gate"], "done")
        self.assertEqual(reply["gates"]["2"]["gate"], "ready")
        self.assertTrue((self.project.data / "studio" / "pipeline_bundle.json").is_file())
        # 같은 파일을 다시 올리면 중복 없이 넘어간다
        status, again = self.post_text("/api/bundle/import-recordings?split_ratio=0&seed=42", first)
        self.assertEqual(status, 200, again)
        self.assertEqual((again["added"], again["skipped"], again["prompts_added"]), (0, 3, 0))
        # GET /api/bundle: 아티팩트 표에 필요한 열이 모두 있다
        status, bundle = self.api("GET", "/api/bundle")
        self.assertEqual(status, 200)
        self.assertTrue(bundle["exists"] and bundle["valid"])
        self.assertEqual((bundle["artifacts_count"], len(bundle["artifacts"])), (3, 3))
        artifact = bundle["artifacts"][0]
        for column in ("prompt_id", "take", "role", "speaker_id", "group_id", "parent_id", "status", "split", "sha256"):
            self.assertIn(column, artifact)
        self.assertEqual((artifact["role"], artifact["source_stage"], artifact["split"]), ("me", "1", None))
        warnings = {item["code"] for item in bundle["warnings"]}
        self.assertIn("missing_sha256", warnings)  # 독립 녹음기 행에는 sha256 이 선택이다(N1)
        # GET /api/dataset 도 같은 작업용 번들 상태를 싣는다
        data = self.api("GET", "/api/dataset")[1]
        self.assertTrue(data["bundle"]["exists"] and data["bundle"]["valid"])
        # 빈 본문 검증: 스냅샷은 없으므로 작업용 번들을 검증한다
        status, _, body = self.ask("POST", "/api/dataset/validate", b"", Host="localhost")
        validated = json.loads(body)
        self.assertEqual(status, 200, validated)
        self.assertTrue(validated["valid"])
        self.assertEqual(validated["gates"]["2"]["gate"], "ready")
        # 분할을 켜고 새 문장을 가져오면 2단계까지 끝나고 3단계가 준비된다
        more = prompts[3:8]
        status, second = self.post_text("/api/bundle/import-recordings?split_ratio=0.1&seed=42", self.jsonl_rows(more))
        self.assertEqual(status, 200, second)
        self.assertEqual((second["added"], second["skipped"], second["prompts_added"]), (5, 0, 5))
        self.assertEqual(second["gates"]["2"]["gate"], "done")
        self.assertEqual(second["gates"]["3"]["gate"], "ready")
        splits = {item["split"] for item in self.api("GET", "/api/bundle")[1]["artifacts"] if item["prompt_id"] in more}
        self.assertEqual(splits, {"train", "val"})
        # 질의 값이 잘못되면 422
        self.assertEqual(self.post_text("/api/bundle/import-recordings?split_ratio=2", first)[0], 422)
        self.assertEqual(self.post_text("/api/bundle/import-recordings?seed=abc", first)[0], 422)

    def test_bundle_import_recordings_errors_413_422_409(self) -> None:
        prompt = self.api("GET", "/api/prompts/train")[1]["prompts"][0]
        pid = prompt["prompt_id"]
        valid = self.jsonl_rows([pid])
        self.assertEqual(self.post_text("/api/bundle/import-recordings", valid)[0], 200)
        # 깨진 JSONL 문법 → 422
        status, body = self.post_text("/api/bundle/import-recordings", "{not json\n")
        self.assertEqual((status, body["error"]["code"]), (422, "unprocessable"))
        # prompt_id 가 없는 행 → 422
        self.assertEqual(self.post_text("/api/bundle/import-recordings", json.dumps({"text": "x", "take": 1}) + "\n")[0], 422)
        # 빈 본문 → 422
        self.assertEqual(self.post_text("/api/bundle/import-recordings", "")[0], 422)
        # UTF-8 이 아닌 본문 → 422
        status, _, body = self.ask("POST", "/api/bundle/import-recordings", b"\xff\xfe", Host="localhost")
        self.assertEqual(status, 422)
        # 본문 한도(MAX_JSON) 초과 → 413
        with mock.patch.object(studio_api, "MAX_JSON", 200):
            status, _, body = self.ask("POST", "/api/bundle/import-recordings", valid.encode("utf-8"), Host="localhost")
            self.assertEqual(status, 413)
            self.assertEqual(json.loads(body)["error"]["code"], "payload_too_large")
        # 같은 (prompt_id, take, role) 의 내용이 다르면 409 충돌
        conflict = self.jsonl_rows([pid], status="rejected", accepted=False)
        status, body = self.post_text("/api/bundle/import-recordings", conflict)
        self.assertEqual((status, body["error"]["code"]), (409, "conflict"))
        # 실패한 요청은 번들을 바꾸지 않는다
        self.assertEqual(self.api("GET", "/api/bundle")[1]["artifacts_count"], 1)
        # 없는 주소·메서드
        self.assertEqual(self.api("GET", "/api/bundle/import-recordings")[0], 405)
        self.assertEqual(self.api("GET", "/api/dataset/nope")[0], 404)
        self.assertEqual(self.api("POST", "/api/voice-spec")[0], 405)

    def test_bundle_import_json_merge_validate_and_conflicts(self) -> None:
        def bundle_of(prompt_id: str) -> dict:
            return {
                "format": "korean-tts-kit-pipeline-bundle", "version": 1,
                "created_at": registry.now(), "updated_at": registry.now(), "label": "test",
                "prompts": [{"prompt_id": prompt_id, "text": "테스트 문장", "license": "CC-BY-4.0", "group_id": f"g-{prompt_id}"}],
                "stages": {stage: {"skipped": False, "completed": False} for stage in ("0", "0-1", "0-2", "1", "2", "3", "4", "5")},
                "artifacts": [{
                    "id": f"me:{prompt_id}:t1", "prompt_id": prompt_id, "take": 1, "role": "me", "speaker_id": "speaker1",
                    "group_id": f"g-{prompt_id}", "source_stage": "1", "sha256": "a" * 64, "parent_id": None,
                    "status": "accepted", "split": "train",
                }],
            }

        status, reply = self.api("POST", "/api/bundle/import", bundle_of("x01"))
        self.assertEqual(status, 200, reply)
        self.assertTrue(reply["valid"])
        self.assertEqual((reply["added"], reply["skipped"]), (1, 0))
        self.assertEqual(reply["gates"]["1"]["gate"], "done")
        self.assertEqual(reply["gates"]["2"]["gate"], "done")
        self.assertEqual(reply["gates"]["3"]["gate"], "ready")
        # 같은 번들을 다시 → identical 은 skipped
        status, again = self.api("POST", "/api/bundle/import", bundle_of("x01"))
        self.assertEqual((status, again["added"], again["skipped"]), (200, 0, 1))
        # 같은 키에 다른 내용 → 409
        conflict = bundle_of("x01")
        conflict["artifacts"][0]["status"] = "rejected"
        status, body = self.api("POST", "/api/bundle/import", conflict)
        self.assertEqual((status, body["error"]["code"]), (409, "conflict"))
        # 형식 오류 → 422 (검증 결과 자체는 200 valid:false)
        self.assertEqual(self.api("POST", "/api/bundle/import", {"format": "nope"})[0], 422)
        self.assertEqual(self.api("POST", "/api/bundle/import", [])[0], 422)
        status, _, _ = self.ask("POST", "/api/bundle/import", b"{broken", Host="localhost")
        self.assertEqual(status, 422)
        status, validated = self.api("POST", "/api/dataset/validate", {"bundle": bundle_of("y02")})
        self.assertEqual(status, 200)
        self.assertTrue(validated["valid"])
        broken = bundle_of("y03")
        broken["artifacts"][0]["role"] = "robot"
        status, validated = self.api("POST", "/api/dataset/validate", {"bundle": broken})
        self.assertEqual(status, 200)
        self.assertFalse(validated["valid"])
        self.assertTrue(any(item["code"] == "invalid_role" for item in validated["errors"]))
        self.assertEqual(self.api("POST", "/api/dataset/validate", {"nope": 1})[0], 422)
        status, _, _ = self.ask("POST", "/api/dataset/validate", b"not json", Host="localhost")
        self.assertEqual(status, 422)
        # 번들이 하나도 없을 때 빈 본문 검증은 409
        (self.project.data / "studio" / "pipeline_bundle.json").unlink()
        self.assertEqual(self.api("POST", "/api/dataset/validate", b"")[0], 409)

    # --- ③ Training & Experiments ---

    def test_runs_config_history_and_log_detail(self) -> None:
        status, config = self.api("GET", "/api/runs/config")
        self.assertEqual(status, 200)
        self.assertTrue(config["read_only"])
        self.assertEqual((config["retrain"]["sovits_epochs"], config["retrain"]["gpt_epochs"]), (8, 15))
        self.assertEqual(config["retrain"]["batch_size"], 1)
        self.assertEqual(config["retrain"]["text_low_lr_rate"], 0.4)
        self.assertEqual(config["engine"]["ports"], self.project.config["engine"]["ports"])
        self.assertEqual((config["intake"]["speaker"], config["intake"]["val_ratio"], config["intake"]["seed"]), ("speaker1", 0.1, 42))
        self.assertEqual(config["approval"]["min_mushra"], 30)
        self.assertEqual(config["gate"]["max_cer_increase"], 1.0)
        # 로컬 경로·GPU 명령은 내보내지 않는다
        text = json.dumps(config)
        self.assertNotIn("gpt_sovits_root", text)
        self.assertNotIn("nvidia-smi", text)
        self.assertNotIn("query", config["engine"])
        status, data = self.api("GET", "/api/runs")
        self.assertEqual((status, data), (200, {"runs": []}))
        # 실행 기록 파일 하나를 두고 이력·로그 꼬리를 본다
        folder = self.project.data / "runs" / "ft-20260101-000000"
        folder.mkdir(parents=True)
        job = {
            "model_id": "ft-20260101-000000", "dataset_version": "dataset-v20260101", "started_at": registry.now(),
            "status": "failed", "error": "s2_train: 종료 코드 1",
            "steps": {"1-get-text": {"seconds": 1.5, "peak_mib": 100}, "s2_train": {"seconds": 2.25, "peak_mib": 4200}},
        }
        (folder / "job.json").write_text(json.dumps(job), encoding="utf-8")
        (folder / "job.log").write_text("".join(f"line {i}\n" for i in range(1, 61)), encoding="utf-8")
        status, data = self.api("GET", "/api/runs")
        self.assertEqual(status, 200)
        run = data["runs"][0]
        self.assertEqual((run["id"], run["model_id"], run["status"]), ("ft-20260101-000000", "ft-20260101-000000", "failed"))
        self.assertEqual((run["dataset_version"], run["error"]), ("dataset-v20260101", "s2_train: 종료 코드 1"))
        self.assertEqual((run["total_seconds"], run["peak_mib"], run["registered"]), (3.75, 4200, False))
        self.assertEqual([step["name"] for step in run["steps"]], ["1-get-text", "s2_train"])
        status, detail = self.api("GET", "/api/runs/ft-20260101-000000")
        self.assertEqual(status, 200)
        self.assertEqual(len(detail["log_tail"]), 40)
        self.assertEqual((detail["log_tail"][0], detail["log_tail"][-1]), ("line 21", "line 60"))
        self.assertEqual(detail["job"]["error"], "s2_train: 종료 코드 1")
        self.assertEqual(detail["summary"]["total_seconds"], 3.75)
        for missing in ("/api/runs/ghost", "/api/runs/..", "/api/runs/ft-20260101-000000/../../x"):
            self.assertEqual(self.api("GET", missing)[0], 404, missing)

    # --- ④ Eval & Canary ---

    def test_gate_before_evaluation_is_null_and_unknown_model_404(self) -> None:
        self.add_candidate("cand")
        status, detail = self.api("GET", "/api/models/cand/gate")
        self.assertEqual(status, 200, detail)
        self.assertIsNone(detail["gate"])
        self.assertIsNone(detail["gate_source"])
        self.assertEqual(detail["status"], "staging")
        self.assertFalse(detail["canary_ready"])
        self.assertEqual(detail["next_canary_weight"], 10)
        self.assertTrue(any("자동 평가" in reason for reason in detail["canary_reasons"]))
        self.assertFalse(detail["promote_ready"])
        self.assertTrue(detail["promote_reasons"])
        status, body = self.api("GET", "/api/models/ghost/gate")
        self.assertEqual((status, body["error"]["code"]), (404, "not_found"))
        status, regression = self.api("GET", "/api/models/cand/regression")
        self.assertEqual(status, 200, regression)
        self.assertFalse(regression["comparable"])
        self.assertEqual(regression["rows"], [])
        self.assertIn("자동 게이트", regression["reason"])
        self.assertEqual(self.api("GET", "/api/models/ghost/regression")[0], 404)

    def test_gate_regression_metrics_and_baseline_mismatch(self) -> None:
        record = self.gate_record("cand")
        gate_file = {**record, "takes": {"s01": {"elapsed_sec": 2.1, "audio_sec": 5.0}}}
        self.add_candidate("cand", gate=record, gate_file=gate_file)
        status, detail = self.api("GET", "/api/models/cand/gate")
        self.assertEqual(status, 200, detail)
        self.assertTrue(detail["gate"]["passed"])
        self.assertEqual(detail["gate_source"], "gate.json")
        self.assertIn("takes", detail["gate"])
        self.assertEqual(detail["gate"]["cer"]["difference"], 0.4)
        self.assertEqual(detail["eval_summary"]["gate"]["passed"], True)
        self.assertTrue(detail["canary_ready"])
        self.assertEqual(detail["next_canary_weight"], 10)
        self.assertEqual(detail["canary_reasons"], [])
        self.assertFalse(detail["promote_ready"])
        self.assertEqual(detail["serving_prod"], "base")
        status, regression = self.api("GET", "/api/models/cand/regression")
        self.assertEqual(status, 200, regression)
        self.assertTrue(regression["comparable"])
        self.assertEqual(regression["baseline"], "base")
        self.assertEqual([row["metric"] for row in regression["rows"]], ["CER", "RTF", "p95"])
        cer = regression["rows"][0]
        self.assertEqual((cer["baseline"], cer["candidate"], cer["delta"]), (5.0, 5.4, 0.4))
        self.assertEqual(cer["limit"], self.project.config["gate"]["max_cer_increase"])
        self.assertTrue(all(row["pass"] for row in regression["rows"]))
        self.assertIsNone(regression["listening"])
        # 기준 불일치: 게이트의 비교 대상(base)과 요청한 기준이 다르면 comparable:false + 경고
        self.add_candidate("other", voice=102)
        status, regression = self.api("GET", "/api/models/cand/regression?baseline=other")
        self.assertEqual(status, 200)
        self.assertFalse(regression["comparable"])
        self.assertIn("other", regression["reason"])
        self.assertEqual(len(regression["rows"]), 3)
        self.assertEqual(self.api("GET", "/api/models/cand/regression?baseline=ghost")[0], 404)
        # 기대에 못 미치는 게이트: CER 증가가 기준을 넘으면 그 행이 pass:false
        failing = self.gate_record("bad", passed=False, reasons=["CER 이 +2.5%p 달라졌다"],
                                   cer={"baseline": 5.0, "candidate": 7.5, "difference": 2.5, "interval": [0.2, 4.1]})
        self.add_candidate("bad", voice=103, gate=failing, gate_file=failing)
        status, regression = self.api("GET", "/api/models/bad/regression")
        self.assertEqual(status, 200)
        self.assertTrue(regression["comparable"])
        self.assertFalse(regression["rows"][0]["pass"])
        self.assertTrue(regression["rows"][1]["pass"])
        self.assertEqual(regression["failures"], ["CER 이 +2.5%p 달라졌다"])

    def test_canary_steps_and_errors(self) -> None:
        record = self.gate_record("cand")
        gate_file = {**record, "takes": {}}
        self.add_candidate("cand", gate=record, gate_file=gate_file)
        # 잘못된 weight·본문 → 422
        for bad in ({"weight": 20}, {"weight": "10"}, {"weight": True}, {"weight": 10, "x": 1}, {}):
            self.assertEqual(self.api("POST", "/api/models/cand/canary", bad)[0], 422, bad)
        status, _, _ = self.ask("POST", "/api/models/cand/canary", b"{broken", Host="localhost")
        self.assertEqual(status, 422)
        self.assertEqual(self.api("POST", "/api/models/ghost/canary", {"weight": 10})[0], 404)
        # 게이트 전 모델·prod 모델 → 409
        self.add_candidate("nogate", voice=104)
        status, body = self.api("POST", "/api/models/nogate/canary", {"weight": 10})
        self.assertEqual((status, body["error"]["code"]), (409, "conflict"))
        status, body = self.api("POST", "/api/models/base/canary", {"weight": 10})
        self.assertEqual((status, body["error"]["code"]), (409, "conflict"))
        # 단계 건너뜀(10 없이 50) → 409
        status, body = self.api("POST", "/api/models/cand/canary", {"weight": 50})
        self.assertEqual((status, body["error"]["code"]), (409, "conflict"))
        # 10% → 200, 게이트웨이가 따라온다
        until(lambda: self.health()[0] == 200, 30)
        status, body = self.api("POST", "/api/models/cand/canary", {"weight": 10})
        self.assertEqual(status, 200, body)
        self.assertEqual((body["serving"]["canary"], body["serving"]["canary_weight"]), ("cand", 10))
        detail = self.api("GET", "/api/models/cand/gate")[1]
        self.assertEqual(detail["next_canary_weight"], 50)
        self.assertTrue(detail["canary_ready"])
        # 100 은 청취 승인 전이라 409
        self.assertEqual(self.api("POST", "/api/models/cand/canary", {"weight": 100})[0], 409)
        status, body = self.api("POST", "/api/models/cand/canary", {"weight": 50})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["serving"]["canary_weight"], 50)
        detail = self.api("GET", "/api/models/cand/gate")[1]
        self.assertEqual(detail["next_canary_weight"], 100)
        self.assertFalse(detail["canary_ready"])
        self.assertTrue(any("청취 승인" in reason for reason in detail["canary_reasons"]))
        # 듣고 승인하면 100 → 승격 가능
        status, reply = self.api("POST", "/api/models/cand/approve", listening("cand", "base"))
        self.assertEqual(status, 200, reply)
        detail = self.api("GET", "/api/models/cand/gate")[1]
        self.assertTrue(detail["canary_ready"])
        self.assertEqual(detail["next_canary_weight"], 100)
        self.assertTrue(detail["promote_ready"])  # 승인되면 promote.py 규칙상 100% 전이라도 승격할 수 있다
        status, body = self.api("POST", "/api/models/cand/canary", {"weight": 100})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["serving"]["canary_weight"], 100)
        detail = self.api("GET", "/api/models/cand/gate")[1]
        self.assertTrue(detail["promote_ready"])
        self.assertEqual(detail["canary_reasons"], ["이미 카나리 비중이 100% 다."])
        self.assertFalse(detail["canary_ready"])
        status, regression = self.api("GET", "/api/models/cand/regression")
        self.assertTrue(regression["listening"]["passed"])
        self.assertTrue(regression["listening_comparable"])
        self.assertEqual(regression["listening"]["mushra"]["candidate"], 80.0)

    # --- Phase A: 미측정 "넘음" 버그·REF_STALE 가드·회귀 라우터 ---

    SILENT = ["s03", "s04", "q01", "q05", "e03", "e04", "l02", "l04"]

    def silent_gate(self, model: str = "cand", *, at: str | None = None, dataset_version: str | None = None,
                    write_base: bool = True) -> tuple[dict, dict]:
        """무음 8문장으로 탈락한 v2 gate.json + manifest 기록을 만든다."""
        folder = self.project.data / "gates" / f"20260101-{model}"
        folder.mkdir(parents=True, exist_ok=True)
        records = [
            {"sentence": pid, "code": "SILENT_OUTPUT", "detail": {"loudness_dbfs": -64.0, "threshold_dbfs": -50.0}}
            for pid in self.SILENT
        ]
        metrics = {"cer": False, "rtf": False, "p95": False, "clarity": False, "bandwidth": False, "loudness": False}
        rel = folder.relative_to(self.project.root).as_posix()
        codes = failure_codes.classify_records(records, {
            "model_id": model, "gate_baseline": "base", "dataset_version": dataset_version,
            "gate_folder": rel, "metrics_evaluated": metrics, "sentence_order": self.SILENT,
        })
        gate = {
            "schema_version": 2, "model_id": model, "passed": False, "baseline": "base",
            "at": at or registry.now(), "folder": rel, "limits": dict(self.project.config["gate"]),
            "reference": self.ensure_ref(), "dataset_version": dataset_version,
            "reasons": [f"{pid}: 무음이 돌아왔다(-64 dBFS)" for pid in self.SILENT],
            "takes": {f"ok{index:02d}": {"elapsed_sec": 1.0, "audio_sec": 2.0} for index in range(22)},
            "sentence_failures": {pid: {"code": "SILENT_OUTPUT", "detail": {"loudness_dbfs": -64.0, "threshold_dbfs": -50.0}}
                                  for pid in self.SILENT},
            "metrics_evaluated": metrics, "failure_codes": codes,
        }
        (folder / "gate.json").write_text(json.dumps(gate, ensure_ascii=False), encoding="utf-8")
        if write_base:
            (folder / "base").mkdir(exist_ok=True)
            voice = synth_voice(16000, 1.0)
            for pid in self.SILENT:
                # 고역이 살아 있는 정상 기준음(P0 base_normal) — 200Hz 가짜 신호는 base_muffled 로 판정된다
                write_mono16_wav(folder / "base" / f"{pid}.wav", voice, 16000)
        summary = {key: value for key, value in gate.items() if key != "takes"}
        return gate, summary

    def test_unmeasured_metrics_are_not_rendered_as_fail(self) -> None:
        _, summary = self.silent_gate("cand")
        registry.register(self.project, "cand", *self.weights("cand", 101), parent="base", dataset_version="dataset-v20260101")
        registry.record_evaluation(self.project, "cand", gate=summary)
        status, regression = self.api("GET", "/api/models/cand/regression")
        self.assertEqual(status, 200, regression)
        self.assertEqual([row["status"] for row in regression["rows"]], ["not_evaluated"] * 3)
        self.assertTrue(all(row["pass"] is None for row in regression["rows"]))
        self.assertEqual(regression["not_evaluated"], ["CER", "RTF", "p95"])
        self.assertEqual(regression["metrics_evaluated"], {"cer": False, "rtf": False, "p95": False})
        # 드롭다운 기준이 달라도 라우팅·경고는 gate.json 기준(base)을 쓴다
        self.add_candidate("other", voice=102)
        status, regression = self.api("GET", "/api/models/cand/regression?baseline=other")
        self.assertEqual(status, 200)
        self.assertFalse(regression["comparable"])
        self.assertEqual(regression["baseline_guard"]["gate_baseline"], "base")
        self.assertEqual(regression["baseline_guard"]["requested_baseline"], "other")
        self.assertTrue(regression["baseline_guard"]["requested_differs"])
        self.assertIn("게이트 기준(base)", regression["baseline_guard"]["message"])

    def test_a_legacy_gate_without_reference_is_not_canary_ready(self) -> None:
        record = self.gate_record("cand", reference=None)
        self.add_candidate("cand", gate=record, gate_file=record)
        status, detail = self.api("GET", "/api/models/cand/gate")
        self.assertEqual(status, 200, detail)
        self.assertFalse(detail["canary_ready"])
        self.assertTrue(any("재평가 필요" in reason for reason in detail["canary_reasons"]), detail["canary_reasons"])
        status, body = self.api("POST", "/api/models/cand/canary", {"weight": 10})
        self.assertEqual(status, 409, body)
        self.assertIn("재평가 필요", body["error"]["message"])

    def test_routing_banner_probe_links_and_loop_breaker(self) -> None:
        gate, summary = self.silent_gate("cand", dataset_version="dataset-v20260101")
        registry.register(self.project, "cand", *self.weights("cand", 101), parent="base", dataset_version="dataset-v20260101")
        registry.record_evaluation(self.project, "cand", gate=summary)
        status, routing = self.api("GET", "/api/models/cand/routing?baseline=other")
        self.assertEqual(status, 200, routing)
        self.assertEqual((routing["status"], routing["source_kind"]), ("routed", "v2"))
        self.assertEqual(routing["gate_baseline"], "base")
        self.assertTrue(routing["baseline_guard"]["requested_differs"])
        self.assertTrue(routing["baseline_guard"]["message"])
        self.assertEqual(routing["primary"]["code"], "SILENT_OUTPUT")
        self.assertEqual(routing["sentences"], self.SILENT)
        self.assertEqual(routing["probe"]["id"], "P0_SAVED_WAV")
        self.assertEqual(routing["probe"]["result"], "base_normal")
        self.assertTrue(all(item["rms_dbfs"] > -40 for item in routing["probe"]["measured"].values()))
        self.assertEqual(routing["effective"]["target_node"], "N3_TRAIN")
        self.assertEqual(routing["metrics_not_evaluated"], ["CER", "RTF", "p95"])
        self.assertIn("무음 8/30", routing["headline"])
        self.assertIn("미측정", routing["headline"])
        training = next(link for link in routing["links"] if link["tab"] == "training")
        query = urllib.parse.parse_qs(urllib.parse.urlparse(training["href"]).query)
        self.assertEqual(query["tab"], ["training"])
        self.assertEqual(query["from"], ["eval"])
        self.assertEqual(query["model"], ["cand"])
        self.assertEqual(query["code"], ["SILENT_OUTPUT"])
        self.assertEqual(query["sentences"], [",".join(self.SILENT)])
        self.assertEqual(query["gate_baseline"], ["base"])
        self.assertTrue(any(link["tab"] == "dataset" for link in routing["links"]))
        # 같은 게이트를 다시 읽어도 라우트를 두 번 세지 않는다
        second = self.api("GET", "/api/models/cand/routing")[1]
        self.assertEqual((second["status"], second["count"]), ("routed", 1))
        log = failure_router.read_routing_log(self.project)
        self.assertEqual(len([event for event in log if event["event"] == "route"]), 1)
        # 같은 증거로 게이트를 다시 돌려 결과가 그대로면 2회 → HOLD_BLOCKED
        gate["at"] = "2026-01-02T00:00:00Z"
        (self.project.data / "gates" / "20260101-cand" / "gate.json").write_text(json.dumps(gate, ensure_ascii=False), encoding="utf-8")
        third = self.api("GET", "/api/models/cand/routing")[1]
        self.assertEqual(third["status"], "hold_blocked")
        self.assertEqual(third["count"], 2)
        self.assertTrue(third["hold"]["active"])
        self.assertTrue(third["hold"]["checklist"])
        self.assertIn("HOLD_BLOCKED", third["headline"])
        self.assertTrue((self.project.data / "studio" / "routing_hold.json").is_file())
        # 증거(데이터 스냅샷)가 바뀌면 자동 해제되고 count=1
        manifest_path = self.project.model("cand") / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["dataset_version"] = "dataset-v20260102"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        fourth = self.api("GET", "/api/models/cand/routing")[1]
        self.assertEqual((fourth["status"], fourth["count"]), ("routed", 1))
        self.assertIsNone(fourth["hold"])
        self.assertTrue(any(event["event"] == "evidence_changed" for event in failure_router.read_routing_log(self.project)))
        self.assertEqual(self.api("GET", "/api/models/ghost/routing")[0], 404)

    def test_routing_reads_legacy_sidecar_and_unclassified_v1(self) -> None:
        registry.register(self.project, "legacy", *self.weights("legacy", 105), parent="base", dataset_version="dataset-v20260101")
        folder = self.project.data / "gates" / "20260101-legacy"
        folder.mkdir(parents=True, exist_ok=True)
        v1 = {
            "passed": False, "baseline": "base", "at": "2026-01-01T00:00:00Z",
            "folder": folder.relative_to(self.project.root).as_posix(),
            "limits": dict(self.project.config["gate"]),
            "reasons": [f"{pid}: 무음이 돌아왔다(-64 dBFS)" for pid in self.SILENT],
            "takes": {"ok00": {"elapsed_sec": 1.0, "audio_sec": 2.0}},
        }
        (folder / "gate.json").write_text(json.dumps(v1, ensure_ascii=False), encoding="utf-8")
        registry.record_evaluation(self.project, "legacy", gate=v1)
        # 사이드카 없음 → UNCLASSIFIED
        status, routing = self.api("GET", "/api/models/legacy/routing")
        self.assertEqual(status, 200, routing)
        self.assertEqual((routing["status"], routing["source_kind"]), ("unclassified", "unclassified"))
        self.assertEqual(routing["primary"]["code"], "UNCLASSIFIED")
        # 오프라인 마이그레이션 사이드카를 쓰면 legacy_mapped (자동 프로브 없음)
        sidecar = gate_migrate.classify_legacy(v1, model_id="legacy", gate_folder=v1["folder"])
        (folder / "gate.classified.json").write_text(json.dumps(sidecar, ensure_ascii=False), encoding="utf-8")
        status, routing = self.api("GET", "/api/models/legacy/routing")
        self.assertEqual(status, 200, routing)
        self.assertEqual((routing["status"], routing["source_kind"]), ("routed", "legacy_mapped"))
        self.assertTrue(routing["legacy_mapped"])
        self.assertEqual(routing["primary"]["code"], "SILENT_OUTPUT")
        self.assertEqual(routing["primary"]["evidence"]["count"], 8)
        self.assertIsNone(routing["probe"])
        self.assertEqual(routing["reference"]["status"], "unknown")

    # --- M6 · N4 레거시 ---

    def test_legacy_page_route_banner_links_and_jsonl_delegation_scripts(self) -> None:
        status, headers, html = self.ask("GET", "/studio/legacy/", Host="localhost", Authorization="")
        self.assertEqual((status, headers["Content-Type"]), (200, "text/html; charset=utf-8"))
        page = html.decode()
        order = [page.index(f"/studio/{name}") for name in ("session.js", "ui-state.js", "connect-legacy.js")]
        self.assertEqual(order, sorted(order))
        # 원본 studio/index.html 은 file:// 오프라인 번들 도구 그대로다(상대 링크·네트워크 호출 1개 유지)
        self.assertIn("../recorder/recorder/index.html", page)
        self.assertIn("../eval-ui/index.html", page)
        self.assertEqual(page.count("fetch("), 1)
        script_status, _, script = self.ask("GET", "/studio/connect-legacy.js", Host="localhost", Authorization="")
        self.assertEqual(script_status, 200)
        text = script.decode()
        for marker in (
            "legacyBanner", "deprecated", "/workbench/?tab=dataset", "/api/bundle/import-recordings", ".jsonl",
            "../recorder/", "/recorder/", "../eval-ui/", "/eval/", "rewireLinks", "stopPropagation", "text/plain",
        ):
            self.assertIn(marker, text, f"connect-legacy.js 에 빠졌다: {marker}")
        self.assertNotIn("https://", text)
        # 레거시 전용 라우트도 이 PC 밖에서는 열리지 않는다
        self.assertEqual(self.ask("GET", "/studio/legacy/", Host="tts.example.com")[0], 404)
        self.assertEqual(self.ask("GET", "/studio/connect-legacy.js", Host="localhost")[0], 200)
        self.assertEqual(self.ask("GET", "/studio/legacy/", Host="localhost")[0], 200)  # 토큰 없이 페이지(공유 JS)는 열린다


class GpuProbeTests(StudioTest):
    """④ 1클릭 GPU 프로브와 ③ 체크포인트 미리듣기·되감기. 엔진은 가짜이고, 실행 하나를 학습해 둔 상태에서 시작한다."""

    RUN = "ft-20260101-000000"
    FAILED = ["s03", "q01", "l02"]
    FOLDER = f"data/gates/20260101-{RUN}"

    def setUp(self) -> None:
        super().setUp()
        self.reference = self.ensure_ref()
        registry.register(self.project, self.RUN, *self.weights("final", 101, mode="silent"), parent="base",
                          dataset_version="dataset-v20260101")
        folder = self.project.data / "runs" / self.RUN
        write(folder / "job.json", json.dumps({
            "model_id": self.RUN, "dataset_version": "dataset-v20260101", "started_at": registry.now(), "status": "registered", "steps": {},
        }))

    def baseline(self, mode: str, name: str | None = None) -> str:
        """mode 대로 말하는 기준 모델과, 그 기준으로 탈락한 게이트."""
        name = name or f"base-{mode}"
        registry.register(self.project, name, *self.weights(name, 100, mode=mode))
        self.write_gate(name)
        return name

    def write_gate(self, baseline: str, folder: str | None = None) -> None:
        records = [{"sentence": pid, "code": "SILENT_OUTPUT", "detail": {"loudness_dbfs": -64.0, "threshold_dbfs": -50.0}} for pid in self.FAILED]
        metrics = {"cer": False, "rtf": False, "p95": False}
        gate = {
            "schema_version": 2, "model_id": self.RUN, "passed": False, "baseline": baseline, "at": registry.now(),
            "folder": folder or self.FOLDER, "limits": dict(self.project.config["gate"]), "reference": self.reference, "reasons": ["무음"],
            "takes": {}, "metrics_evaluated": metrics,
            "failure_codes": failure_codes.classify_records(records, {
                "model_id": self.RUN, "gate_baseline": baseline, "gate_folder": folder or self.FOLDER, "metrics_evaluated": metrics,
            }),
        }
        write(self.project.root / (folder or self.FOLDER) / "gate.json", json.dumps(gate, ensure_ascii=False))
        registry.record_evaluation(self.project, self.RUN, gate={key: value for key, value in gate.items() if key != "takes"})

    def keep(self, first: str = "bright", second: str = "silent") -> dict:
        """실행이 남긴 체크포인트 두 쌍. first, second 는 그 쌍이 말하는 방식이다."""
        weights = self.tmp / "trained"
        for (sovits, gpt), mode in (((2, 4), first), ((8, 15), second)):
            text = json.dumps({"voice": 200 + sovits, "mode": mode})
            write(weights / f"{self.RUN}_e{sovits}_s{sovits}.pth", text)
            write(weights / f"{self.RUN}-e{gpt}.ckpt", text)
        return checkpoints.save(self.project, self.RUN, weights, dataset_version="dataset-v20260101", every=2,
                                epochs={"sovits": 8, "gpt": 15})

    def probe(self, probe_id: str = "P1_BASE_REPRO", **fields) -> tuple[int, dict]:
        return self.api("POST", "/api/routing/probe", {"model": self.RUN, "gate_folder": self.FOLDER, "probe_id": probe_id, **fields})

    def pair_path(self, pair: str, action: str, run: str | None = None) -> str:
        return f"/api/runs/{run or self.RUN}/checkpoints/{pair}/{action}"

    def served(self) -> tuple:
        """프로브가 바꾸면 안 되는 것."""
        return registry.load_state(self.project), registry.manifests(self.project)

    def logged(self) -> list[dict]:
        return [event["probe"] for event in failure_router.read_routing_log(self.project) if event["event"] == "probe"
                and event["probe"]["id"] in ("P1_BASE_REPRO", "P2_CKPT_PREVIEW")]

    def test_the_base_model_reads_the_failed_sentence_again(self) -> None:
        for mode, result in (("bright", "base_normal"), ("silent", "base_silent"), ("ok", "base_muffled"), ("clipped", "base_clipped")):
            with self.subTest(result=result):
                baseline, before = self.baseline(mode), self.served()
                status, reply = self.probe()
                self.assertEqual((status, reply["cached"]), (200, False), reply)
                probe = reply["probe"]
                self.assertEqual((probe["id"], probe["result"], probe["gate_baseline"]), ("P1_BASE_REPRO", result, baseline))
                self.assertEqual((probe["sentences"], list(probe["measured"])), (["s03"], ["s03"]))
                self.assertEqual(set(probe["measured"]["s03"]), {"rms_dbfs", "audio_sec", "clipped", "high_ratio_db"})
                self.assertEqual(probe["cost"]["gpu"], True)
                self.assertRegex(probe["inputs_sha256"], r"^[0-9a-f]{64}$")
                # 배너를 바로 다시 그릴 수 있게 새 라우팅이 함께 온다
                self.assertEqual((reply["routing"]["probe"]["id"], reply["routing"]["probe"]["result"]), ("P1_BASE_REPRO", result))
                # 모델과 서빙 상태는 그대로이고, 소리는 data/probes/ 에만 있다
                self.assertEqual(self.served(), before)
                if result != "base_silent":
                    self.assertEqual(voice_of((self.project.data / "probes" / f"20260101-{self.RUN}" / "base_s03.wav").read_bytes()), 100)
                shutil.rmtree(self.project.data / "probes", ignore_errors=True)
                self.assertEqual([p for p in self.project.root.rglob("base_s03.wav")], [])
                (self.project.data / "studio" / "routing_log.jsonl").unlink()

    def test_the_gateway_comes_back_after_a_probe(self) -> None:
        self.baseline("bright")
        until(lambda: self.health()[0] == 200)
        self.assertEqual(self.probe()[1]["probe"]["result"], "base_normal")
        until(lambda: self.health()[0] == 200)
        self.assertEqual(self.voice(), 100)

    def test_the_same_question_is_answered_from_the_log(self) -> None:
        self.baseline("bright")
        first = self.probe()[1]
        with mock.patch.object(engine, "gpu", side_effect=AssertionError("GPU 를 다시 썼다")):
            status, again = self.probe()
        self.assertEqual((status, again["cached"], again["probe"]["result"]), (200, True, "base_normal"))
        self.assertEqual(again["probe"]["inputs_sha256"], first["probe"]["inputs_sha256"])
        self.assertEqual(len(self.logged()), 1)
        # 다른 문장이면 다시 잰다
        status, other = self.probe(sentences=["q01", "l02"])
        self.assertEqual((status, other["cached"], other["probe"]["sentences"]), (200, False, ["q01", "l02"]))

    def test_an_engine_that_fails_is_reported_and_can_be_tried_again(self) -> None:
        self.baseline("error")
        status, reply = self.probe()
        self.assertEqual((status, reply["probe"]["result"]), (200, "engine_error"), reply)
        self.assertIn("boom", reply["probe"]["error"])
        self.assertNotEqual(reply["routing"]["effective"]["branch"], "base_normal")
        # 실패를 기억해 두면 다시 해 볼 수 없으므로, 두 번째도 엔진을 켠다
        self.assertEqual(self.probe()[1]["cached"], False)
        self.assertEqual([item["result"] for item in self.logged()], ["engine_error"] * 2)
        # 엔진은 남지 않는다
        lock = registry.Lock(self.project, "pause")
        self.assertTrue(lock.acquire())
        lock.release()

    def test_requests_that_cannot_be_probed(self) -> None:
        self.baseline("bright")
        write(self.project.data / "secret" / "gate.json", "{}")
        self.add_other_gate()
        for status, change in (
            (422, {"probe_id": "P0_SAVED_WAV"}), (422, {"probe_id": "P4_BASE_NEWREF"}), (422, {"probe_id": None}),
            (422, {"model": None}), (422, {"model": 3}), (422, {"gate_folder": None}), (422, {"gate_folder": ""}),
            (422, {"gate_folder": "data/secret"}), (422, {"gate_folder": "data/gates/../secret"}), (422, {"gate_folder": "/etc"}),
            (422, {"gate_folder": "data/gates"}), (422, {"gate_folder": "data/gates/20260101-other"}),
            (422, {"sentences": "s03"}), (422, {"sentences": []}), (422, {"sentences": ["../s03"]}), (422, {"sentences": [3]}),
            (422, {"command": "rm"}), (422, {"pair_id": "p-s2e2_gpte4"}),
            (404, {"model": "ghost"}), (404, {"gate_folder": "data/gates/ghost"}),
            (404, {"probe_id": "P2_CKPT_PREVIEW"}), (404, {"probe_id": "P2_CKPT_PREVIEW", "pair_id": "p-s2e2_gpte4"}),
        ):
            with self.subTest(change=change):
                fields = {"model": self.RUN, "gate_folder": self.FOLDER, "probe_id": "P1_BASE_REPRO", **change}
                got, reply = self.api("POST", "/api/routing/probe", {key: value for key, value in fields.items() if value is not None})
                self.assertEqual(got, status, reply)
        self.assertEqual(self.api("POST", "/api/routing/probe", b"{")[0], 422)
        self.assertEqual(self.api("POST", "/api/routing/probe", b"")[0], 422)
        self.assertEqual(self.api("GET", "/api/routing/probe")[0], 405)
        self.assertIn("자동", self.probe("P0_SAVED_WAV")[1]["error"]["message"])
        self.assertEqual(self.logged(), [])

    def add_other_gate(self) -> None:
        registry.register(self.project, "other", *self.weights("other", 102))
        write(self.project.data / "gates" / "20260101-other" / "gate.json", json.dumps({"model_id": "other", "baseline": "base"}))

    def test_nothing_runs_while_the_gpu_is_in_use(self) -> None:
        self.baseline("bright")
        self.keep()
        rewind = self.pair_path("p-s2e2_gpte4", "rewind")
        with mock.patch.object(studio_api.Studio, "running", True):
            for status, reply in (self.probe(), self.probe("P2_CKPT_PREVIEW"), self.api("POST", self.pair_path("p-s2e2_gpte4", "preview")),
                                  self.api("POST", rewind)):
                self.assertEqual(status, 409, reply)
                self.assertIn("끝난 뒤", reply["error"]["message"])
        # 화면 밖에서(예약 실행) 도는 학습도 마찬가지다
        lock = registry.Lock(self.project, "pause")
        self.assertTrue(lock.acquire())
        self.addCleanup(lock.release)
        with mock.patch.object(engine.Lock, "acquire", return_value=False):
            self.assertEqual(self.probe()[0], 409)
        self.assertEqual(self.logged(), [])

    def test_checkpoints_of_a_run_are_listed(self) -> None:
        path = f"/api/runs/{self.RUN}/checkpoints"
        status, reply = self.api("GET", path)
        self.assertEqual((status, reply["pairs"], reply["run_id"]), (200, [], self.RUN))
        self.assertIn("체크포인트 없음", reply["note"])
        index = self.keep()
        status, reply = self.api("GET", path)
        self.assertEqual((status, reply["checkpoint_every"], reply["dataset_version"]), (200, 2, "dataset-v20260101"))
        self.assertEqual(reply["tracks"], index["tracks"])
        self.assertEqual([(pair["pair_id"], pair["files_present"], pair["sha_ok"]) for pair in reply["pairs"]],
                         [("p-s2e2_gpte4", True, True), ("p-s2e8_gpte4", True, True), ("p-s2e8_gpte15", True, True)])
        self.assertEqual((reply["style_checkpoint_every"], reply["comparable"]), (2, True))
        folder = checkpoints.folder_of(self.project, self.RUN)
        write(folder / index["pairs"][0]["sovits"], "바뀜")
        (folder / index["pairs"][-1]["gpt"]).unlink()
        self.assertEqual([(pair["files_present"], pair["sha_ok"]) for pair in self.api("GET", path)[1]["pairs"]], [(True, False), (True, True), (False, False)])
        for text in ("{", "[]", json.dumps({**index, "run_id": "../x"}), json.dumps(index).replace(index["pairs"][0]["gpt"], "../../job.json")):
            write(folder / "index.json", text)
            self.assertEqual(self.api("GET", path)[0], 409, text[:40])
        for missing in ("ghost", ".."):
            self.assertEqual(self.api("GET", f"/api/runs/{missing}/checkpoints")[0], 404)

    def test_style_epochs_are_compared_from_the_screen(self) -> None:
        path = f"/api/runs/{self.RUN}"
        self.assertEqual(self.api("GET", f"{path}/comparison")[1], {"run_id": self.RUN, "comparison": None, "work": None})
        self.assertEqual(self.api("POST", f"{path}/compare")[0], 409)  # 남긴 에포크가 없다
        self.assertEqual(self.api("POST", "/api/runs/ghost/compare")[0], 404)
        self.keep()
        with mock.patch.object(studio_api, "Work", autospec=True) as started:
            started.return_value.code = None
            started.return_value.kind = "compare"
            started.return_value.report.return_value = {"kind": "compare", "running": True, "code": None, "stopped": False, "started_at": "x", "lines": ["소리 만들기 1/3"]}
            self.assertEqual(self.api("POST", f"{path}/compare")[0], 200)
            kind, (command,), _log = started.call_args.args
            started.return_value.commands = [command]
            self.assertEqual((kind, Path(command[1]).name, command[-2:]), ("compare", "compare_epochs.py", [self.RUN, "--pause-gateway"]))
            self.assertEqual(self.api("GET", f"{path}/comparison")[1]["work"]["lines"], ["소리 만들기 1/3"])
            self.assertEqual(self.api("POST", f"{path}/compare")[0], 409)  # 한 번에 하나만 돈다
        self.studio.work = None

    def test_a_checkpoint_can_be_heard_without_becoming_a_model(self) -> None:
        self.baseline("bright")
        self.keep()
        self.assertEqual(self.probe(sentences=self.FAILED)[0], 200)
        before = self.served()
        status, reply = self.api("POST", self.pair_path("p-s2e2_gpte4", "preview"))
        self.assertEqual((status, reply["cached"]), (200, False), reply)
        probe = reply["probe"]
        self.assertEqual((probe["id"], probe["result"], probe["pair_id"]), ("P2_CKPT_PREVIEW", "checkpoint_ok", "p-s2e2_gpte4"))
        self.assertEqual([item["sentence"] for item in probe["preview"]], ["s03", "q01"])  # 실패한 문장 가운데 대표 둘
        for item in probe["preview"]:
            self.assertEqual(item["result"], "checkpoint_ok")
            self.assertEqual(voice_of(base64.b64decode(item["audio_wav_base64"])), 202)
            self.assertIsNotNone(item["measured"]["base_high_ratio_db"])
        self.assertEqual(reply["routing"]["effective"]["checkpoint_branch"], "checkpoint_ok")
        self.assertEqual(self.served(), before)
        # 원장에는 소리를 넣지 않고, 다시 물으면 저장해 둔 소리로 답한다
        self.assertNotIn("audio_wav_base64", json.dumps(self.logged()))
        with mock.patch.object(engine, "gpu", side_effect=AssertionError("GPU 를 다시 썼다")):
            again = self.probe("P2_CKPT_PREVIEW", pair_id="p-s2e2_gpte4")[1]
        self.assertEqual((again["cached"], again["probe"]["preview"]), (True, probe["preview"]))
        # 다른 쌍은 다른 질문이다. 무음이면 나쁜 체크포인트다
        status, reply = self.probe("P2_CKPT_PREVIEW", pair_id="p-s2e8_gpte15")
        self.assertEqual((status, reply["cached"], reply["probe"]["result"]), (200, False, "checkpoint_bad"))
        self.assertIsNone(reply["probe"]["preview"][0]["audio_wav_base64"])

    def test_a_checkpoint_duller_than_the_base_is_bad(self) -> None:
        self.baseline("bright")
        self.keep(first="ok", second="clipped")
        self.probe(sentences=["s03", "q01"])
        for pair in ("p-s2e2_gpte4", "p-s2e8_gpte15"):
            self.assertEqual(self.api("POST", self.pair_path(pair, "preview"))[1]["probe"]["result"], "checkpoint_bad", pair)

    def test_a_preview_that_could_not_run_is_not_a_bad_checkpoint(self) -> None:
        self.baseline("bright")
        self.keep(first="error")
        status, reply = self.api("POST", self.pair_path("p-s2e2_gpte4", "preview"))
        self.assertEqual((status, reply["probe"]["result"]), (200, "engine_error"))
        self.assertEqual(reply["routing"]["effective"]["checkpoint_branch"], None)

    def test_a_run_that_was_never_evaluated_can_still_be_heard(self) -> None:
        self.keep()
        status, reply = self.api("POST", self.pair_path("p-s2e2_gpte4", "preview"), {"sentences": ["n01"]})
        self.assertEqual((status, reply["probe"]["result"]), (200, "checkpoint_ok"), reply)
        self.assertEqual([item["sentence"] for item in reply["probe"]["preview"]], ["n01"])
        self.assertIsNone(reply["probe"]["preview"][0]["measured"]["base_high_ratio_db"])
        self.assertEqual(len(self.api("POST", self.pair_path("p-s2e2_gpte4", "preview"))[1]["probe"]["preview"]), 2)

    def test_rewinding_makes_a_new_candidate_with_its_lineage(self) -> None:
        self.keep()
        before = registry.load_state(self.project)
        status, reply = self.api("POST", self.pair_path("p-s2e2_gpte4", "rewind"))
        self.assertEqual(status, 200, reply)
        self.assertEqual(reply, {"model_id": f"{self.RUN}-p-s2e2-gpte4", "parent_model_id": self.RUN, "dataset_version": "dataset-v20260101"})
        manifest = registry.load_manifest(self.project, reply["model_id"])
        self.assertEqual((manifest["status"], manifest["parent_model_id"], manifest["dataset_version"]), ("staging", self.RUN, "dataset-v20260101"))
        self.assertEqual((manifest["config"]["rewind"]["run_id"], manifest["config"]["rewind"]["pair_id"]), (self.RUN, "p-s2e2_gpte4"))
        self.assertEqual([json.loads(path.read_text(encoding="utf-8"))["voice"] for path in self.project.weights(reply["model_id"])], [202, 202])
        self.assertEqual((manifest["eval_summary"], registry.load_state(self.project)), ({}, before))  # 평가와 서빙은 다음 단계다
        self.assertFalse(self.studio.running)
        # 두 번 만들 수 없다
        self.assertEqual(self.api("POST", self.pair_path("p-s2e2_gpte4", "rewind"))[0], 409)

    def test_changed_or_missing_checkpoints_are_refused(self) -> None:
        index = self.keep()
        write(checkpoints.folder_of(self.project, self.RUN) / index["pairs"][0]["gpt"], "바뀜")
        for action in ("preview", "rewind"):
            with self.subTest(action=action):
                self.assertEqual(self.api("POST", self.pair_path("p-s2e2_gpte4", action))[0], 409)
                self.assertEqual(self.api("POST", self.pair_path("p-s2e9_gpte9", action))[0], 404)
                self.assertEqual(self.api("POST", self.pair_path("p-s2e2_gpte4", action, run="ghost"))[0], 404)
                self.assertEqual(self.api("GET", self.pair_path("p-s2e2_gpte4", action))[0], 405)
        write(checkpoints.folder_of(self.project, self.RUN) / "index.json", "{")
        self.assertEqual(self.api("POST", self.pair_path("p-s2e2_gpte4", "rewind"))[0], 409)
        self.assertEqual({model["model_id"] for model in registry.manifests(self.project)}, {"base", self.RUN})


class ReferenceVersioningTests(StudioTest):
    """Issue #8: 새 참조 음성은 내용 해시 파일명으로 저장하고 포인터로 바꿔 경로 캐시를 깬다."""

    def test_saving_a_new_reference_uses_a_new_hashed_path(self) -> None:
        first, second = self.wav(1), self.wav(2)
        status, reply = self.record("ref", studio_api.REFERENCE, first)
        self.assertEqual(status, 200, reply)
        saved_a = reply["saved"]
        self.assertRegex(saved_a, r"^data/eval/ref_[0-9a-f]{12}\.wav$")
        self.assertEqual((self.project.root / saved_a).read_bytes(), first)
        # 호환용 ref.wav·ref.txt 도 같이 갱신된다
        self.assertEqual((self.project.data / "eval" / "ref.wav").read_bytes(), first)
        self.assertEqual(
            (self.project.data / "eval" / "ref.txt").read_text(encoding="utf-8").strip(),
            studio_api.REFERENCE["text"],
        )
        pointer = json.loads((self.project.data / "eval" / "ref.current.json").read_text(encoding="utf-8"))
        self.assertEqual(pointer["file"], Path(saved_a).name)
        self.assertEqual(pointer["sha256"], hashlib.sha256(first).hexdigest())

        status, reply = self.record("ref", studio_api.REFERENCE, second)
        self.assertEqual(status, 200, reply)
        saved_b = reply["saved"]
        self.assertNotEqual(saved_a, saved_b)
        self.assertTrue((self.project.root / saved_a).is_file())  # 옛 참조 파일은 남긴다
        self.assertEqual((self.project.root / saved_b).read_bytes(), second)
        self.assertEqual((self.project.data / "eval" / "ref.wav").read_bytes(), second)
        self.assertEqual(engine.reference(self.project)[0], self.project.root / saved_b)

    def test_path_cache_bug_is_reproduced_and_busted(self) -> None:
        # GPT-SoVITS TTS.py 는 불러온 참조를 ref_audio_path 문자열로 기억(캐시)한다.
        cache: dict[str, bytes] = {}

        def synth(ref_path: str) -> bytes:
            if ref_path not in cache:
                cache[ref_path] = Path(ref_path).read_bytes()
            return cache[ref_path]

        first, second = self.wav(1), self.wav(2)
        self.assertEqual(self.record("ref", studio_api.REFERENCE, first)[0], 200)
        legacy = self.project.data / "eval" / "ref.wav"
        # 옛코드처럼 ref.wav 하나를 덮어쓴다면: 같은 경로라 캐시가 옛 참조를 계속 준다(버그 재현)
        self.assertEqual(synth(str(legacy)), first)
        self.assertEqual(self.record("ref", studio_api.REFERENCE, second)[0], 200)
        self.assertEqual(legacy.read_bytes(), second)
        self.assertEqual(synth(str(legacy)), first)

        # 해결: engine.reference() 가 포인터의 새 해시 경로를 돌려주고 그 경로는 캐시에 없다
        audio, script = engine.reference(self.project)
        self.assertEqual(audio.name, f"ref_{hashlib.sha256(second).hexdigest()[:12]}.wav")
        self.assertEqual(synth(str(audio)), second)
        self.assertNotEqual(audio, legacy)
        self.assertEqual(script, studio_api.REFERENCE["text"])
        payload = build_payload("안녕하세요", (audio, script), {})
        self.assertEqual(Path(payload["ref_audio_path"]), audio.resolve())
        # 게이트웨이의 style 해석도 같은 경로이며, 해시 파일은 style 목록에 끼지 않는다
        resolved, text = resolve_reference(self.project.data / "eval", "ref")
        self.assertEqual((resolved, text), (audio, studio_api.REFERENCE["text"]))
        self.assertEqual(list_styles(self.project.data / "eval"), ["ref"])

    def test_synthesis_right_after_new_reference_uses_new_path(self) -> None:
        until(lambda: self.health()[0] == 200)
        self.assertEqual(self.record("ref", studio_api.REFERENCE, self.wav(1))[0], 200)
        seen = []
        original = engine.Engine.speak

        def spy(self_engine, text, timeout, speed=1.0, *, options=None, ref=None):
            seen.append(ref)
            return original(self_engine, text, timeout, speed, options=options, ref=ref)

        body = {"text": "안녕하세요.", "style": "ref", "engine": "gpt_sovits"}
        with mock.patch.object(engine.Engine, "speak", spy):
            status, _headers, raw = self.ask("POST", "/v1/synthesize", body, Host="localhost")
            self.assertEqual(status, 200, raw[:200])
            self.assertEqual(self.record("ref", studio_api.REFERENCE, self.wav(2))[0], 200)
            status, _headers, raw = self.ask("POST", "/v1/synthesize", body, Host="localhost")
            self.assertEqual(status, 200, raw[:200])
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0][0].name, f"ref_{hashlib.sha256(self.wav(1)).hexdigest()[:12]}.wav")
        self.assertEqual(seen[1][0].name, f"ref_{hashlib.sha256(self.wav(2)).hexdigest()[:12]}.wav")
        self.assertNotEqual(seen[0][0], seen[1][0])


class ReferenceStrictnessTests(StudioTest):
    """참조 음성은 본인 기준 대비 불량이면 422, 기준 표본 10개 미만일 때는 경고 허용."""

    def muffled_ref(self) -> bytes:
        path = self.tmp / "muffled_ref.wav"
        write_mono16_wav(path, synth_low_boost(48000, 5.0), 48000)
        return path.read_bytes()

    def test_relative_fail_rejects_ref_only_when_baseline_is_ready(self) -> None:
        prompts = self.api("GET", "/api/prompts/train")[1]["prompts"]
        self.assertEqual(self.record("train", prompts[0], self.wav(1))[0], 200)  # 기준 표본 1개
        muffled = self.muffled_ref()
        status, reply = self.record("ref", studio_api.REFERENCE, muffled)
        self.assertEqual(status, 200, reply)  # 10개 미만: 경고로만, 저장 허용

        for index, prompt in enumerate(prompts[1:10], start=2):
            self.assertEqual(self.record("train", prompt, self.wav(index))[0], 200)
        baseline = self.api("GET", "/api/prompts/train")[1]["baseline"]
        self.assertEqual((baseline["samples"], baseline["ready"]), (10, True))
        saved_baseline = json.loads((self.project.data / "studio" / "voice_baseline.json").read_text(encoding="utf-8"))
        self.assertEqual(saved_baseline["samples"], 10)

        status, reply = self.record("ref", studio_api.REFERENCE, muffled)
        self.assertEqual(status, 422, reply)
        self.assertIn("선명도", reply["error"]["message"])
        # 정상 참조는 기준이 있어도 통과한다
        status, reply = self.record("ref", studio_api.REFERENCE, self.wav(11))
        self.assertEqual(status, 200, reply)
        self.assertIn("ref_", reply["saved"])

    def test_a_reference_saved_before_the_baseline_is_checked_again_before_training(self) -> None:
        self.assertEqual(self.record("ref", studio_api.REFERENCE, self.muffled_ref())[0], 200)
        self.record_all("eval")
        prompts = self.api("GET", "/api/prompts/train")[1]["prompts"]
        for index, prompt in enumerate(prompts[:10]):
            self.assertEqual(self.record("train", prompt, self.wav(index))[0], 200)
        status = self.api("GET", "/api/studio")[1]
        self.assertEqual(status["missing"], [])
        self.assertIn("선명도", status["reference_problem"])
        code, reply = self.api("POST", "/api/train")
        self.assertEqual(code, 409)
        self.assertIn("참조 음성을 바꾼 뒤", reply["error"]["message"])
        self.assertIn("ref_quality", ready_check.voice_data(self.project, self.studio.training_backend()).code)

        # 반영한 학습 녹음을 참조로 고르면 풀린다. 학습 녹음은 그대로 남는다
        number = prompts[3]["prompt_id"]
        code, reply = self.api("POST", f"/api/reference/from-train/{number}/1")
        self.assertEqual(code, 200, reply)
        self.assertEqual((reply["reference"]["text"], reply["reference"]["source"]), (prompts[3]["text"], f"train:{number}:1"))
        self.assertEqual((self.project.root / reply["saved"]).read_bytes(), self.wav(3))
        self.assertEqual(engine.reference(self.project), (self.project.root / reply["saved"], prompts[3]["text"]))
        self.assertTrue((self.studio.inbox / f"read_{number}_take01.wav").is_file())
        self.assertIsNone(self.api("GET", "/api/studio")[1]["reference_problem"])

    def test_only_an_accepted_take_becomes_the_reference(self) -> None:
        prompt = self.api("GET", "/api/prompts/train")[1]["prompts"][0]
        url = f"/api/reference/from-train/{prompt['prompt_id']}"
        self.assertEqual(self.api("POST", f"{url}/1")[0], 404)
        self.assertEqual(self.record("train", prompt, self.wav(1))[0], 200)
        self.assertEqual(self.record("train", prompt, self.wav(2))[0], 200)
        self.assertEqual(self.api("POST", f"{url}/1")[0], 409)  # 반영하지 않은 take
        self.assertIsNone(self.api("GET", "/api/prompts/ref")[1]["reference"])


class TrainingDataTests(StudioTest):
    """학습 전 요약과 대본 확인(Issue #8)."""

    def test_the_summary_names_recordings_unlike_the_rest(self) -> None:
        prompts = self.api("GET", "/api/prompts/train")[1]["prompts"]
        for index, prompt in enumerate(prompts[:11]):
            self.assertEqual(self.record("train", prompt, self.wav(index))[0], 200)
        self.assertEqual(self.record("train", prompts[11], self.wav(gain=0.5))[0], 200)
        found = self.api("GET", "/api/training/data")[1]
        self.assertEqual(found["count"], 12)
        self.assertAlmostEqual(found["seconds"], 12 * len(self.sound) / 48000, delta=0.2)
        self.assertEqual([item["prompt_id"] for item in found["outliers"]], [prompts[11]["prompt_id"]])
        self.assertIn("작다", found["outliers"][0]["reasons"][0])
        self.assertEqual((found["scripts"]["total"], found["scripts"]["checked"]), (12, 0))

    def heard(self, prompt: dict, text: str) -> str:
        """받아쓰기가 끝난 것처럼 적어 두고, 이 녹음의 id 를 돌려준다."""
        digest = next(row["sha256"] for row in self.studio._rows() if row["prompt_id"] == prompt["prompt_id"])
        write(script_check.heard_file(self.project), json.dumps({"model": "fake", "heard": {digest: text}}, ensure_ascii=False))
        return digest[:12]

    def test_a_person_settles_what_the_transcript_doubts(self) -> None:
        prompts = self.api("GET", "/api/prompts/train")[1]["prompts"]
        prompt = prompts[0]
        self.assertEqual(self.record("train", prompt, self.wav(1))[0], 200)
        self.assertEqual(self.api("POST", f"/api/reference/from-train/{prompt['prompt_id']}/1")[0], 200)
        key = self.heard(prompt, "전혀 다른 말로 들렸다")
        flagged = self.api("GET", "/api/training/data")[1]["scripts"]["flagged"]
        self.assertEqual([(item["id"], item["heard"]) for item in flagged], [(key, "전혀 다른 말로 들렸다")])

        for bad in ({"text": " "}, {"text": "가|나"}, {"text": next(iter(load_sentences(DEFAULT_SENTENCES).values()))["text"]}, [], {}):
            self.assertEqual(self.api("POST", f"/api/scripts/{key}/text", bad)[0], 422, bad)
        code, reply = self.api("POST", f"/api/scripts/{key}/text", {"text": "실제로 말한 문장입니다."})
        self.assertEqual((code, reply["scripts"]["flagged"]), (200, []), reply)
        # 녹음, 앞으로 보일 대본, 이 녹음을 쓰는 참조 음성의 대본이 함께 바뀐다
        self.assertEqual(self.studio._rows()[0]["text"], "실제로 말한 문장입니다.")
        validate_schema(self.studio._rows()[0], RECORDING_SCHEMA)
        after = self.api("GET", "/api/prompts/train")[1]["prompts"]
        self.assertEqual([p["text"] for p in after], ["실제로 말한 문장입니다.", *(p["text"] for p in prompts[1:])])
        self.assertEqual(engine.reference(self.project)[1], "실제로 말한 문장입니다.")

    def test_a_confirmed_recording_is_not_listed_again(self) -> None:
        prompt = self.api("GET", "/api/prompts/train")[1]["prompts"][0]
        self.assertEqual(self.record("train", prompt, self.wav(1))[0], 200)
        key = self.heard(prompt, "다르게 들렸다")
        self.assertEqual(self.api("POST", f"/api/scripts/{key}/confirm")[0], 200)
        self.assertEqual(self.api("GET", "/api/training/data")[1]["scripts"]["flagged"], [])
        self.assertEqual(self.studio._rows()[0]["text"], prompt["text"])
        self.assertEqual(self.api("POST", "/api/scripts/000000000000/confirm")[0], 404)

    def test_the_check_runs_as_a_job(self) -> None:
        with mock.patch.object(studio_api, "Work") as started:
            started.return_value.report.return_value = {}
            self.assertEqual(self.api("POST", "/api/scripts/check")[0], 200)
        kind, commands, _log = started.call_args.args
        self.assertEqual((kind, Path(commands[0][1]).name), ("scripts", "script_check.py"))
        self.studio.work = None


if __name__ == "__main__":
    unittest.main()
