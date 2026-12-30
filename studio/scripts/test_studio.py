#!/usr/bin/env python3
"""studio/ 테스트 (Python 3 표준 라이브러리 + 선택적 Node.js).

검증 범위:
  - bundle_cli.py: init/add/import-recordings/export-stage/merge/validate/plan-commands,
    sha256 기록(--no-hash), 잘못된 role·깨진 parent_id·중복 (prompt_id, take, role) 거부,
    train/val group_id 누수 검출, 단계별 Entry Gate.
  - bridge.py: 임시 localhost 포트에서 /health, /api/plan, /api/validate-bundle,
    /api/gsv/status(도달·미도달·타임아웃·루프백 제한), CORS(와일드카드 없음),
    경로 순회 거부, 임의 명령 실행 없음(AST 검사 + 부작용 파일 확인).
  - index.html 정적 검사: 외부 CDN·URL 없음, 0-1/0-2 <details><summary> 기본 닫힘,
    선형 0–5 단계, 단계마다 Import/Export/Skip·게이트 배지·관계형 아티팩트 표,
    fetch 는 브리지 상태 확인 버튼에서만.
  - Node.js 가 있으면 CORE 순수 함수 단위 검증(검증·게이트·내보내기·병합·명령 계획·데모).

실행:
  python3 -m unittest discover -s studio/scripts -p 'test_*.py' -v
"""

from __future__ import annotations

import ast
import contextlib
import hashlib
import http.client
import io
import json
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
STUDIO = HERE.parent
ROOT = STUDIO.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(STUDIO))

import bridge  # noqa: E402
import bundle_cli  # noqa: E402

INDEX_HTML = STUDIO / "index.html"
BRIDGE_PY = STUDIO / "bridge.py"
BUNDLE_CLI_PY = HERE / "bundle_cli.py"
NODE = shutil.which("node")


def run_cli(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = bundle_cli.main(argv)
    return code, out.getvalue(), err.getvalue()


def valid_bundle() -> dict:
    bundle = bundle_cli.new_bundle("테스트 번들")
    bundle["prompts"] = [
        {"prompt_id": "p0001", "text": "첫 번째 문장입니다.", "license": "CC-BY-4.0", "group_id": "g-p0001"},
        {"prompt_id": "p0002", "text": "두 번째 문장입니다.", "license": "CC-BY-4.0", "group_id": "g-p0002"},
    ]
    sha = hashlib.sha256(b"demo-audio").hexdigest()
    bundle["artifacts"] = [
        {
            "id": "me:p0001:t1", "prompt_id": "p0001", "take": 1, "role": "me",
            "speaker_id": "speaker1", "group_id": "g-p0001", "source_stage": "1",
            "sha256": sha, "parent_id": None, "status": "accepted", "split": "train",
        },
        {
            "id": "me:p0002:t1", "prompt_id": "p0002", "take": 1, "role": "me",
            "speaker_id": "speaker1", "group_id": "g-p0002", "source_stage": "1",
            "sha256": sha, "parent_id": None, "status": "accepted", "split": "val",
        },
    ]
    bundle["stages"]["0-1"]["skipped"] = True
    bundle["stages"]["0-2"]["skipped"] = True
    return bundle


def sample_recordings() -> list[dict]:
    return [
        {
            "created_at": "2026-12-23T00:00:00Z", "prompt_id": "p0001", "purpose": "read", "take": 1,
            "filename": "read_p0001_take01.wav", "audio": "read_p0001_take01.wav",
            "text": "첫 번째 문장입니다.", "speaker": "speaker1", "language": "ko",
            "duration_sec": 4.0, "sample_rate": 48000, "channels": 1, "license": "CC-BY-4.0",
            "status": "rejected", "accepted": False,
        },
        {
            "created_at": "2026-12-23T00:00:01Z", "prompt_id": "p0001", "purpose": "read", "take": 2,
            "filename": "read_p0001_take02.wav", "audio": "read_p0001_take02.wav",
            "text": "첫 번째 문장입니다.", "speaker": "speaker1", "language": "ko",
            "duration_sec": 4.1, "sample_rate": 48000, "channels": 1, "license": "CC-BY-4.0",
            "status": "accepted", "accepted": True,
        },
        {
            "created_at": "2026-12-23T00:00:02Z", "prompt_id": "p0002", "purpose": "read", "take": 1,
            "filename": "read_p0002_take01.wav", "audio": "read_p0002_take01.wav",
            "text": "두 번째 문장입니다.", "speaker": "speaker1", "language": "ko",
            "duration_sec": 3.5, "sample_rate": 48000, "channels": 1, "license": "CC-BY-4.0",
            "status": "accepted", "accepted": True,
        },
    ]


class BundleCliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="studio-cli-")
        self.tmp = Path(self._tmp.name)
        self.bundle = self.tmp / "pipeline_bundle.json"

    def tearDown(self):
        self._tmp.cleanup()

    def init_bundle(self, *extra: str) -> None:
        code, _out, err = run_cli(["init", "--out", str(self.bundle), *extra])
        self.assertEqual(code, 0, err)

    def test_init_creates_valid_bundle_and_overwrite_guard(self):
        code, stdout, err = run_cli(["init", "--out", str(self.bundle), "--label", "첫 번들", "--skip", "0-1"])
        self.assertEqual(code, 0, err)
        self.assertIn("빈 번들", stdout)
        data = json.loads(self.bundle.read_text(encoding="utf-8"))
        self.assertEqual(data["format"], bundle_cli.BUNDLE_FORMAT)
        self.assertEqual(data["version"], 1)
        self.assertEqual(data["label"], "첫 번들")
        self.assertEqual(set(data["stages"]), set(bundle_cli.STAGES))
        self.assertTrue(data["stages"]["0-1"]["skipped"])
        self.assertFalse(data["stages"]["0-2"]["skipped"])
        self.assertEqual(data["artifacts"], [])
        self.assertEqual(data["prompts"], [])
        before = self.bundle.read_text(encoding="utf-8")
        code, _out, err = run_cli(["init", "--out", str(self.bundle)])
        self.assertEqual(code, 2)
        self.assertIn("--overwrite", err)
        self.assertEqual(self.bundle.read_text(encoding="utf-8"), before)
        code, _out, _err = run_cli(["init", "--out", str(self.bundle), "--overwrite"])
        self.assertEqual(code, 0)

    def test_add_records_sha256_and_no_hash(self):
        self.init_bundle()
        wav = self.tmp / "read_p0001_take01.wav"
        wav.write_bytes(b"RIFF-demo-audio-bytes")
        expected = hashlib.sha256(wav.read_bytes()).hexdigest()
        code, stdout, err = run_cli([
            "add", "--bundle", str(self.bundle), "--prompt-id", "p0001", "--take", "1", "--role", "me",
            "--path", str(wav), "--split", "train", "--text", "첫 문장입니다.", "--license", "CC-BY-4.0",
        ])
        self.assertEqual(code, 0, err)
        self.assertIn("sha256=있음", stdout)
        data = json.loads(self.bundle.read_text(encoding="utf-8"))
        self.assertEqual(data["artifacts"][0]["sha256"], expected)
        self.assertEqual(data["artifacts"][0]["id"], "me:p0001:t1")
        self.assertEqual(data["artifacts"][0]["group_id"], "g-p0001")
        self.assertEqual(len(data["prompts"]), 1)
        code, stdout, err = run_cli([
            "add", "--bundle", str(self.bundle), "--prompt-id", "p0002", "--take", "1", "--role", "me",
            "--path", str(wav), "--no-hash", "--media-dir", str(self.tmp),
        ])
        self.assertEqual(code, 0, err)
        self.assertIn("sha256=없음", stdout)
        data = json.loads(self.bundle.read_text(encoding="utf-8"))
        self.assertIsNone(data["artifacts"][1]["sha256"])

    def test_add_rejects_invalid_role_broken_parent_and_duplicate(self):
        self.init_bundle()
        code, _out, err = run_cli(["add", "--bundle", str(self.bundle), "--prompt-id", "p0001", "--take", "1", "--role", "robot"])
        self.assertEqual(code, 1)
        self.assertIn("invalid_role", err)
        self.assertEqual(json.loads(self.bundle.read_text(encoding="utf-8"))["artifacts"], [])

        code, _out, err = run_cli([
            "add", "--bundle", str(self.bundle), "--prompt-id", "p0001", "--take", "1", "--role", "me",
            "--parent-id", "me:missing:t9",
        ])
        self.assertEqual(code, 1)
        self.assertIn("broken_parent", err)
        self.assertEqual(json.loads(self.bundle.read_text(encoding="utf-8"))["artifacts"], [])

        code, _out, err = run_cli(["add", "--bundle", str(self.bundle), "--prompt-id", "p0001", "--take", "1", "--role", "me", "--no-hash"])
        self.assertEqual(code, 0, err)
        code, _out, err = run_cli(["add", "--bundle", str(self.bundle), "--prompt-id", "p0001", "--take", "1", "--role", "me", "--no-hash"])
        self.assertEqual(code, 1)
        self.assertIn("duplicate_artifact", err)
        self.assertEqual(len(json.loads(self.bundle.read_text(encoding="utf-8"))["artifacts"]), 1)

    def test_validate_reports_structural_errors(self):
        self.init_bundle()
        data = json.loads(self.bundle.read_text(encoding="utf-8"))
        data["artifacts"] = [
            {"id": "a1", "prompt_id": "p1", "take": 1, "role": "me", "speaker_id": "s", "group_id": "g1",
             "source_stage": "1", "sha256": None, "parent_id": "a2", "status": "accepted"},
            {"id": "a2", "prompt_id": "p1", "take": 1, "role": "base", "speaker_id": "s", "group_id": "g1",
             "source_stage": "4", "sha256": None, "parent_id": "a3", "status": "accepted"},
        ]
        self.bundle.write_text(json.dumps(data), encoding="utf-8")
        code, stdout, _err = run_cli(["validate", "--bundle", str(self.bundle), "--json"])
        self.assertEqual(code, 1)
        result = json.loads(stdout)
        self.assertFalse(result["valid"])
        self.assertIn("broken_parent", [e["code"] for e in result["errors"]])
        self.assertIn("gates", result)

        code, _out, _err = run_cli(["validate", "--bundle", str(self.tmp / "nope.json")])
        self.assertEqual(code, 2)

    def test_duplicate_key_and_cycle_validation(self):
        self.init_bundle()
        data = json.loads(self.bundle.read_text(encoding="utf-8"))
        data["artifacts"] = [
            {"id": "a1", "prompt_id": "p1", "take": 1, "role": "me", "speaker_id": "s", "group_id": "g1",
             "source_stage": "1", "sha256": None, "parent_id": "a2", "status": "accepted"},
            {"id": "a2", "prompt_id": "p2", "take": 1, "role": "me", "speaker_id": "s", "group_id": "g2",
             "source_stage": "1", "sha256": None, "parent_id": "a1", "status": "accepted"},
            {"id": "a3", "prompt_id": "p1", "take": 1, "role": "me", "speaker_id": "s", "group_id": "g1",
             "source_stage": "1", "sha256": None, "parent_id": None, "status": "accepted"},
        ]
        self.bundle.write_text(json.dumps(data), encoding="utf-8")
        result = bundle_cli.validate_bundle(data)
        codes = {e["code"] for e in result["errors"]}
        self.assertIn("duplicate_artifact", codes)
        self.assertIn("parent_cycle", codes)

    def test_group_leakage_detection(self):
        data = valid_bundle()
        # 같은 group_id 가 train 과 val 에 동시에 들어가도록 바꾼다(프롬프트는 서로 다르다).
        data["artifacts"][1]["group_id"] = "g-p0001"
        result = bundle_cli.validate_bundle(data)
        self.assertFalse(result["valid"])
        codes = [e["code"] for e in result["errors"]]
        self.assertIn("group_leakage", codes)
        self.assertNotIn("prompt_leakage", codes)
        self.bundle.write_text(json.dumps(data), encoding="utf-8")
        code, stdout, _err = run_cli(["validate", "--bundle", str(self.bundle), "--json"])
        self.assertEqual(code, 1)
        self.assertIn("group_leakage", stdout)

        # 같은 prompt_id 가 서로 다른 group_id 로 train/val 에 나뉘어도 누수다.
        prompt_leak = valid_bundle()
        prompt_leak["artifacts"][1]["prompt_id"] = "p0001"
        prompt_leak["artifacts"][1]["take"] = 2
        prompt_leak["artifacts"][1]["id"] = "me:p0001:t2"
        codes2 = [e["code"] for e in bundle_cli.validate_bundle(prompt_leak)["errors"]]
        self.assertIn("prompt_leakage", codes2)
        self.assertNotIn("group_leakage", codes2)

    def test_import_recordings_creates_artifacts_prompts_and_splits(self):
        self.init_bundle("--skip", "0-1", "--skip", "0-2")
        media = self.tmp / "media"
        media.mkdir()
        wav = media / "read_p0001_take02.wav"
        wav.write_bytes(b"fake-wave-bytes")
        rec = self.tmp / "recordings.jsonl"
        rec.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in sample_recordings()) + "\n", encoding="utf-8")
        code, stdout, err = run_cli([
            "import-recordings", "--bundle", str(self.bundle), "--recordings", str(rec),
            "--media-dir", str(media), "--split-ratio", "0.5", "--seed", "42",
        ])
        self.assertEqual(code, 0, err)
        self.assertIn("3행", stdout)
        data = json.loads(self.bundle.read_text(encoding="utf-8"))
        self.assertEqual(len(data["artifacts"]), 3)
        self.assertEqual(len(data["prompts"]), 2)
        by_id = {a["id"]: a for a in data["artifacts"]}
        self.assertEqual(by_id["me:p0001:t1"]["status"], "rejected")
        self.assertEqual(by_id["me:p0001:t2"]["status"], "accepted")
        self.assertEqual(by_id["me:p0001:t2"]["sha256"], hashlib.sha256(b"fake-wave-bytes").hexdigest())
        self.assertIsNone(by_id["me:p0001:t1"]["sha256"])  # 파일이 없는 take
        self.assertEqual(by_id["me:p0001:t1"]["group_id"], "g-p0001")
        splits = {a["group_id"]: a["split"] for a in data["artifacts"]}
        self.assertEqual(len(set(splits.values())), 2)  # group 단위로 train/val 이 나뉜다
        self.assertEqual(len(set(splits.values())), 2)
        all_p = {p["prompt_id"] for p in data["prompts"]}
        self.assertEqual(all_p, {"p0001", "p0002"})
        code, _out, _err = run_cli(["validate", "--bundle", str(self.bundle)])
        self.assertEqual(code, 0)
        gates = bundle_cli.compute_stage_gates(data)
        self.assertEqual(gates["0"]["gate"], "done")
        self.assertEqual(gates["0-1"]["gate"], "skipped")
        self.assertEqual(gates["0-2"]["gate"], "skipped")
        self.assertEqual(gates["1"]["gate"], "done")
        self.assertEqual(gates["2"]["gate"], "done")
        self.assertEqual(gates["3"]["gate"], "ready")
        self.assertEqual(gates["4"]["gate"], "unmet")
        self.assertEqual(gates["5"]["gate"], "unmet")
        # 같은 파일을 다시 가져오면 중복으로 거부된다.
        code, _out, err = run_cli(["import-recordings", "--bundle", str(self.bundle), "--recordings", str(rec), "--no-hash"])
        self.assertEqual(code, 1)
        self.assertIn("duplicate_artifact", err)

    def test_export_stage_filters_by_stage(self):
        data = valid_bundle()
        sha = hashlib.sha256(b"base").hexdigest()
        data["artifacts"].append({
            "id": "base:p0001:t1", "prompt_id": "p0001", "take": 1, "role": "base",
            "speaker_id": "speaker1", "group_id": "g-p0001", "source_stage": "4",
            "sha256": sha, "parent_id": "me:p0002:t1", "status": "accepted", "split": None,
        })
        data["stages"]["3"]["completed"] = True
        self.bundle.write_text(json.dumps(data), encoding="utf-8")
        out2 = self.tmp / "stage2_export.json"
        code, _stdout, err = run_cli(["export-stage", "--bundle", str(self.bundle), "--stage", "2", "--out", str(out2)])
        self.assertEqual(code, 0, err)
        exported = json.loads(out2.read_text(encoding="utf-8"))
        self.assertEqual({a["id"] for a in exported["artifacts"]}, {"me:p0001:t1", "me:p0002:t1"})
        self.assertEqual(exported["export"]["stage"], "2")
        self.assertTrue(exported["stages"]["0-1"]["skipped"])
        code, _out, err = run_cli(["export-stage", "--bundle", str(self.bundle), "--stage", "2", "--out", str(out2)])
        self.assertEqual(code, 2)
        self.assertIn("--overwrite", err)
        out4 = self.tmp / "stage4_export.json"
        code, _out, err = run_cli(["export-stage", "--bundle", str(self.bundle), "--stage", "4", "--out", str(out4)])
        self.assertEqual(code, 0, err)
        self.assertEqual(len(json.loads(out4.read_text(encoding="utf-8"))["artifacts"]), 3)
        code, _out, _err = run_cli(["export-stage", "--bundle", str(self.bundle), "--stage", "9", "--out", str(self.tmp / "x.json")])
        self.assertEqual(code, 2)

    def test_merge_machine_a_stage2_into_machine_b(self):
        machine_a = self.tmp / "machine_a.json"
        machine_a.write_text(json.dumps(valid_bundle()), encoding="utf-8")
        export = self.tmp / "stage2_export.json"
        code, _out, err = run_cli(["export-stage", "--bundle", str(machine_a), "--stage", "2", "--out", str(export)])
        self.assertEqual(code, 0, err)
        machine_b = self.tmp / "machine_b.json"
        code, _out, err = run_cli(["init", "--out", str(machine_b)])
        self.assertEqual(code, 0, err)
        code, stdout, err = run_cli(["merge", "--base", str(machine_b), "--add", str(export)])
        self.assertEqual(code, 0, err)
        self.assertIn("추가 2개", stdout)
        merged = json.loads(machine_b.read_text(encoding="utf-8"))
        self.assertEqual(len(merged["artifacts"]), 2)
        self.assertTrue(merged["stages"]["0-1"]["skipped"])
        gates = bundle_cli.compute_stage_gates(merged)
        self.assertEqual(gates["2"]["gate"], "done")
        self.assertEqual(gates["3"]["gate"], "ready")
        # 같은 번들을 다시 합치면 동일 중복으로 건너뛴다.
        code, stdout, err = run_cli(["merge", "--base", str(machine_b), "--add", str(export)])
        self.assertEqual(code, 0, err)
        self.assertIn("동일 중복 2개", stdout)
        self.assertEqual(len(json.loads(machine_b.read_text(encoding="utf-8"))["artifacts"]), 2)
        # 같은 키인데 내용이 다르면 충돌로 거부한다.
        conflict = json.loads(export.read_text(encoding="utf-8"))
        conflict["artifacts"][0]["status"] = "rejected"
        conflict_path = self.tmp / "conflict.json"
        conflict_path.write_text(json.dumps(conflict), encoding="utf-8")
        code, _out, err = run_cli(["merge", "--base", str(machine_b), "--add", str(conflict_path)])
        self.assertEqual(code, 1)
        self.assertIn("artifact_conflict", err)

    def test_plan_commands_dry_run_defaults_and_runtimes(self):
        self.bundle.write_text(json.dumps(valid_bundle()), encoding="utf-8")
        code, stdout, err = run_cli(["plan-commands", "--bundle", str(self.bundle)])
        self.assertEqual(code, 0, err)
        self.assertIn("DRY-RUN", stdout)
        self.assertIn("api_v2.py", stdout)
        self.assertIn("webui.py ko_KR", stdout)
        self.assertIn("batch_size=1", stdout)
        self.assertIn("is_half=true", stdout)
        self.assertIn("eval_tts.py synth", stdout)
        self.assertIn("-a 0.0.0.0 -p 9880", stdout)
        code, stdout_json, err = run_cli(["plan-commands", "--bundle", str(self.bundle), "--json"])
        self.assertEqual(code, 0, err)
        plan = json.loads(stdout_json)
        self.assertTrue(plan["dry_run"])
        self.assertTrue(plan["valid"])
        self.assertEqual([s["stage"] for s in plan["stages"]], ["3", "4"])
        stage3 = plan["stages"][0]
        self.assertEqual(stage3["params"]["batch_size"], 1)
        self.assertTrue(stage3["params"]["is_half"])
        ids3 = [c["id"] for c in stage3["commands"]]
        self.assertIn("1A", ids3)
        self.assertIn("1B", ids3)
        stage4 = plan["stages"][1]
        self.assertEqual(stage4["commands"][0]["id"], "api_v2")

        code, stdout_win, err = run_cli([
            "plan-commands", "--bundle", str(self.bundle), "--runtime", "windows",
            "--batch-size", "2", "--no-half",
        ])
        self.assertEqual(code, 0, err)
        self.assertIn(r"runtime\python.exe api_v2.py -a 127.0.0.1 -p 9880", stdout_win)
        self.assertIn("batch_size=2", stdout_win)
        self.assertIn("is_half=false", stdout_win)

        # 잘못된 번들이면 드라이런 계획도 실패한다.
        bad = valid_bundle()
        bad["artifacts"][0]["role"] = "nope"
        bad_path = self.tmp / "bad.json"
        bad_path.write_text(json.dumps(bad), encoding="utf-8")
        code, stdout_bad, _err = run_cli(["plan-commands", "--bundle", str(bad_path)])
        self.assertEqual(code, 1)
        self.assertIn("invalid_role", stdout_bad)

    def test_no_command_execution_imports_in_cli(self):
        tree = ast.parse(BUNDLE_CLI_PY.read_text(encoding="utf-8"))
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module.split(".")[0])
        self.assertNotIn("subprocess", imports)
        self.assertTrue(imports <= set(sys.stdlib_module_names), imports - set(sys.stdlib_module_names))


class BridgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="studio-bridge-")
        cls.tmp = Path(cls._tmp.name)
        cls.bundle_path = cls.tmp / "pipeline_bundle.json"
        cls.bundle_path.write_text(json.dumps(valid_bundle(), ensure_ascii=False), encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def start_bridge(self, bundle_path: Path | None = None, **kwargs):
        server = bridge.make_server("127.0.0.1", 0, bundle_path=bundle_path, quiet=True, **kwargs)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def stop():
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

        self.addCleanup(stop)
        return server, server.server_address[1]

    @staticmethod
    def request(port: int, method: str, path: str, body=None, headers: dict | None = None,
                raw_body: bytes | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        hdrs = dict(headers or {})
        payload = raw_body
        if payload is None and body is not None:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=payload, headers=hdrs)
        res = conn.getresponse()
        data = res.read()
        result_headers = {k.lower(): v for k, v in res.getheaders()}
        conn.close()
        return res.status, result_headers, data

    def test_health_endpoint(self):
        _server, port = self.start_bridge(self.bundle_path)
        status, headers, data = self.request(port, "GET", "/health")
        self.assertEqual(status, 200)
        body = json.loads(data)
        self.assertIs(body["ok"], True)
        self.assertEqual(body["mode"], "dry-run")
        self.assertIn("gsv_api", body)
        self.assertEqual(body["gsv_api"]["url"], bridge.DEFAULT_GSV_API)
        self.assertTrue(body["bundle"]["exists"])
        self.assertEqual(headers["content-type"], "application/json; charset=utf-8")
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertNotIn("access-control-allow-origin", headers)

        _server2, port2 = self.start_bridge(None, mode="live")
        status, _h, data = self.request(port2, "GET", "/health")
        body = json.loads(data)
        self.assertEqual(status, 200)
        self.assertEqual(body["mode"], "live")
        self.assertFalse(body["bundle"]["exists"])

    def test_plan_endpoint_and_missing_bundle(self):
        _server, port = self.start_bridge(self.bundle_path)
        status, _h, data = self.request(port, "GET", "/api/plan")
        self.assertEqual(status, 200)
        body = json.loads(data)
        self.assertTrue(body["ok"])
        self.assertTrue(body["valid"])
        self.assertTrue(body["dry_run"])
        self.assertEqual([s["stage"] for s in body["plan"]["stages"]], ["3", "4"])
        text = json.dumps(body, ensure_ascii=False)
        self.assertIn("api_v2.py", text)
        self.assertIn("is_half", text)
        self.assertEqual(body["stage_gates"]["3"]["gate"], "ready")
        self.assertEqual(body["stage_gates"]["4"]["gate"], "unmet")

        _server2, port2 = self.start_bridge(None)
        status, _h, data = self.request(port2, "GET", "/api/plan")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(data)["error"], "bundle_not_found")

    def test_validate_bundle_endpoint_valid_and_invalid(self):
        _server, port = self.start_bridge(self.bundle_path)
        status, _h, data = self.request(port, "POST", "/api/validate-bundle", valid_bundle())
        self.assertEqual(status, 200)
        body = json.loads(data)
        self.assertTrue(body["ok"])
        self.assertTrue(body["valid"])
        self.assertEqual(body["gates"]["2"]["gate"], "done")

        bad = valid_bundle()
        bad["artifacts"][0]["role"] = "robot"
        bad["artifacts"][1]["parent_id"] = "missing-parent"
        status, _h, data = self.request(port, "POST", "/api/validate-bundle", bad)
        self.assertEqual(status, 200)
        body = json.loads(data)
        self.assertFalse(body["valid"])
        codes = {e["code"] for e in body["errors"]}
        self.assertIn("invalid_role", codes)
        self.assertIn("broken_parent", codes)

        # {"bundle": ...} 래퍼도 받는다.
        status, _h, data = self.request(port, "POST", "/api/validate-bundle", {"bundle": valid_bundle()})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(data)["valid"])

        status, _h, data = self.request(port, "POST", "/api/validate-bundle", raw_body=b"{not json",
                                        headers={"Content-Type": "application/json"})
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(data)["error"], "invalid_json")

        big = b'{"x":"' + b"a" * (bridge.MAX_BODY_BYTES + 10) + b'"}'
        status, _h, data = self.request(port, "POST", "/api/validate-bundle", raw_body=big,
                                        headers={"Content-Type": "application/json"})
        self.assertEqual(status, 413)
        self.assertEqual(json.loads(data)["error"], "payload_too_large")

    def test_gsv_status_reachability_timeout_and_loopback_only(self):
        _server, port = self.start_bridge(self.bundle_path, gsv_api="http://127.0.0.1:9")

        class Dummy(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                self.send_response(404)
                self.end_headers()

            def log_message(self, *args):
                pass

        dummy = ThreadingHTTPServer(("127.0.0.1", 0), Dummy)
        threading.Thread(target=dummy.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (dummy.shutdown(), dummy.server_close()))
        dummy_port = dummy.server_address[1]

        status, _h, data = self.request(port, "POST", "/api/gsv/status", {"api": f"http://127.0.0.1:{dummy_port}", "timeout": 1})
        body = json.loads(data)
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertTrue(body["reachable"])
        self.assertEqual(body["status"], 404)

        # 연결 거부: 서버가 없어도 예외 없이 reachable=false 로 응답한다.
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        closed_port = sock.getsockname()[1]
        sock.close()
        status, _h, data = self.request(port, "POST", "/api/gsv/status", {"api": f"http://127.0.0.1:{closed_port}", "timeout": 0.3})
        body = json.loads(data)
        self.assertEqual(status, 200)
        self.assertFalse(body["reachable"])
        self.assertIsNotNone(body["error"])

        # 응답하지 않는 서버: 짧은 타임아웃으로 돌아온다.
        slow = socket.socket()
        slow.bind(("127.0.0.1", 0))
        slow.listen(1)
        slow_port = slow.getsockname()[1]
        self.addCleanup(slow.close)
        status, _h, data = self.request(port, "POST", "/api/gsv/status", {"api": f"http://127.0.0.1:{slow_port}", "timeout": 0.2})
        body = json.loads(data)
        self.assertEqual(status, 200)
        self.assertFalse(body["reachable"])
        self.assertIsNotNone(body["error"])

        # 루프백이 아닌 주소는 거부한다(SSRF 방지).
        status, _h, data = self.request(port, "POST", "/api/gsv/status", {"api": "http://example.com:9880"})
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(data)["error"], "only_loopback_api_allowed")
        status, _h, data = self.request(port, "POST", "/api/gsv/status", {"api": "file:///etc/passwd"})
        self.assertEqual(status, 400)
        status, _h, data = self.request(port, "POST", "/api/gsv/status", {"timeout": True})
        self.assertEqual(status, 400)

    def test_cors_localhost_only_and_never_wildcard(self):
        _server, port = self.start_bridge(self.bundle_path)
        status, headers, _data = self.request(port, "GET", "/health", headers={"Origin": "http://localhost:8000"})
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("access-control-allow-origin"), "http://localhost:8000")
        self.assertNotEqual(headers.get("access-control-allow-origin"), "*")

        status, headers, _data = self.request(port, "GET", "/health", headers={"Origin": "http://127.0.0.1:5500"})
        self.assertEqual(headers.get("access-control-allow-origin"), "http://127.0.0.1:5500")

        for origin in ("https://evil.example", "http://localhost.evil.example", "null"):
            status, headers, _data = self.request(port, "GET", "/health", headers={"Origin": origin})
            self.assertEqual(status, 200)
            self.assertNotIn("access-control-allow-origin", headers, origin)

        status, headers, _data = self.request(port, "OPTIONS", "/health", headers={"Origin": "http://localhost:8000"})
        self.assertEqual(status, 204)
        self.assertEqual(headers.get("access-control-allow-origin"), "http://localhost:8000")
        self.assertIn("POST", headers.get("access-control-allow-methods", ""))
        self.assertNotEqual(headers.get("access-control-allow-origin"), "*")

        status, headers, _data = self.request(port, "OPTIONS", "/health", headers={"Origin": "https://evil.example"})
        self.assertEqual(status, 204)
        self.assertNotIn("access-control-allow-origin", headers)

    def test_path_traversal_unknown_routes_and_methods(self):
        _server, port = self.start_bridge(self.bundle_path)
        forbidden_paths = [
            "/../bridge.py",
            "/%2e%2e/bridge.py",
            "/static/%2e%2e/bridge.py",
            "/..%2fbridge.py",
            "/bridge.py",
            "/index.html",
            "/etc/passwd",
            "/health/../bridge.py",
        ]
        for path in forbidden_paths:
            status, _h, data = self.request(port, "GET", path)
            self.assertIn(status, (400, 404), path)
            body = data.decode("utf-8", "replace")
            self.assertNotIn("BridgeHandler", body)
            self.assertNotIn("def do_GET", body)

        status, _h, data = self.request(port, "GET", "/nope")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(data)["error"], "not_found")

        status, _h, data = self.request(port, "PUT", "/health", body={})
        self.assertEqual(status, 405)
        status, _h, data = self.request(port, "DELETE", "/health")
        self.assertEqual(status, 405)
        status, _h, data = self.request(port, "POST", "/health", body={})
        self.assertEqual(status, 405)
        status, _h, data = self.request(port, "GET", "/api/validate-bundle")
        self.assertEqual(status, 405)

    def test_never_executes_arbitrary_commands(self):
        marker = self.tmp / "pwned-marker"
        malicious = valid_bundle()
        malicious["prompts"][0]["text"] = f"$(touch {marker}) ; touch {marker}"
        malicious["note"] = f"`touch {marker}`"
        malicious["cmd"] = f"touch {marker}"
        bundle_path = self.tmp / "malicious.json"
        bundle_path.write_text(json.dumps(malicious, ensure_ascii=False), encoding="utf-8")
        _server, port = self.start_bridge(bundle_path)
        status, _h, data = self.request(port, "GET", "/api/plan")
        self.assertEqual(status, 200)
        body = json.loads(data)
        self.assertTrue(body["valid"])
        self.assertTrue(body["dry_run"])
        status, _h, data = self.request(port, "POST", "/api/validate-bundle", malicious)
        self.assertEqual(status, 200)
        status, _h, data = self.request(port, "POST", "/api/gsv/status", {"api": f"$(touch {marker})"})
        self.assertEqual(status, 400)
        self.assertFalse(marker.exists(), "브리지가 요청 내용으로 명령을 실행했습니다")

    def test_bridge_source_is_stdlib_only_and_has_no_exec(self):
        source = BRIDGE_PY.read_text(encoding="utf-8")
        tree = ast.parse(source)
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module.split(".")[0])
        forbidden_modules = {"gradio", "starlette", "fastapi", "flask", "subprocess", "shutil"}
        self.assertEqual(imports & forbidden_modules, set())
        self.assertTrue(imports <= set(sys.stdlib_module_names) | {"bundle_cli"}, imports - set(sys.stdlib_module_names))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = ast.unparse(node.func)
                self.assertNotIn(name, {"eval", "exec", "compile", "__import__", "os.system", "os.popen", "os.execv", "os.spawnl"})
        self.assertEqual(bridge.DEFAULT_HOST, "127.0.0.1")
        with self.assertRaises(ValueError):
            bridge.make_server("0.0.0.0", 0)
        with self.assertRaises(ValueError):
            bridge.make_server("127.0.0.1", 0, gsv_api="http://example.com:9880")
        self.assertFalse(bridge.is_loopback_url("http://127.0.0.1.evil.com"))
        self.assertTrue(bridge.is_loopback_url("http://127.0.0.1:9880"))
        self.assertTrue(bridge.is_loopback_url("http://localhost:9880"))
        self.assertEqual(bridge.allowed_cors_origin("*"), None)
        self.assertEqual(bridge.allowed_cors_origin("file://"), None)

    def test_bridge_cli_rejects_remote_host_without_flag(self):
        sink = io.StringIO()
        with contextlib.redirect_stderr(sink):
            code = bridge.main(["--host", "0.0.0.0", "--port", "0"])
        self.assertEqual(code, 2)
        with contextlib.redirect_stderr(sink):
            code = bridge.main(["--gsv-api", "http://example.com:9880"])
        self.assertEqual(code, 2)


class StudioHtmlStaticTests(unittest.TestCase):
    def setUp(self):
        self.html = INDEX_HTML.read_text(encoding="utf-8")

    def test_single_file_no_external_cdn_or_network_on_load(self):
        self.assertTrue(INDEX_HTML.is_file())
        self.assertIn('<meta name="viewport"', self.html)
        self.assertEqual(self.html.count("<script"), 1)
        self.assertNotIn("<script src", self.html)
        self.assertNotIn("<link", self.html)
        self.assertNotIn("@import", self.html)
        self.assertNotIn("XMLHttpRequest", self.html)
        self.assertNotIn("WebSocket", self.html)
        self.assertNotIn("sendBeacon", self.html)
        hosts = set(re.findall(r"https?://([A-Za-z0-9.\-]+)", self.html))
        self.assertTrue(hosts <= {"127.0.0.1", "localhost"}, hosts)
        # 네트워크 호출은 브리지 상태 확인 함수 안에서만, file:// 가드와 함께 한 번만 있다.
        self.assertEqual(self.html.count("fetch("), 1)
        fetch_pos = self.html.index("fetch(")
        fn_pos = self.html.index("async function checkBridge()")
        self.assertLess(fn_pos, fetch_pos)
        between = self.html[fn_pos:fetch_pos]
        self.assertIn('location.protocol === "file:"', between)

    def test_optional_stages_are_closed_details_with_summary_and_skip(self):
        for stage, needle in (("0-1", "UVR5"), ("0-2", "Whisper")):
            match = re.search(r'<details[^>]*id="stage-' + re.escape(stage) + r'"[^>]*>', self.html)
            self.assertIsNotNone(match, f"<details id=stage-{stage}> 없음")
            self.assertNotRegex(match.group(0), r"\bopen\b", "0-1/0-2 는 기본 닫힘이어야 한다")
            start = match.start()
            end = self.html.index("</details>", start)
            block = self.html[start:end]
            self.assertIn("<summary>", block)
            self.assertIn(stage, block[:block.index("</summary>")])
            self.assertIn(needle, block[:block.index("</summary>")])
            self.assertIn(f'data-gate-badge="{stage}"', block[:block.index("</summary>")])
            for action in ("import", "export", "skip"):
                self.assertIn(f'data-action="{action}" data-stage="{stage}"', block)
            self.assertIn(f'data-table="{stage}"', block)
            self.assertIn(f'data-import-input="{stage}"', block)
        # Skip 버튼 문구는 JS 가 해제로 바꾼다.
        self.assertIn("건너뜀", self.html)
        self.assertIn("해제", self.html)

    def test_linear_stage_order_and_titles(self):
        ids = ["stage-0", "stage-0-1", "stage-0-2", "stage-1", "stage-2", "stage-3", "stage-4", "stage-5"]
        positions = [self.html.index(f'id="{i}"') for i in ids]
        self.assertEqual(positions, sorted(positions))
        titles = [
            "대본 준비",
            "슬라이싱 · 노이즈 제거",
            "ASR 전사 · 교정",
            "녹음 · 불량 검증",
            "매니페스트 · 누수 방지 분할",
            "포맷 · 학습 (1A/1B)",
            "기준선 · 합성",
            "블라인드 평가",
        ]
        positions = [self.html.index(t) for t in titles]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("0 → 1 → 2 → 3 → 4 → 5", self.html)
        self.assertIn("../recorder/recorder/index.html", self.html)
        self.assertIn("../eval-ui/index.html", self.html)
        self.assertIn("prepare_prompts.py", self.html)
        self.assertIn("api_v2.py", self.html)

    def test_every_stage_has_gate_badge_controls_and_relational_table_columns(self):
        required_columns = ["prompt_id", "take", "role", "speaker_id", "group_id", "parent_id", "status", "sha256"]
        for stage in ("0", "0-1", "0-2", "1", "2", "3", "4", "5"):
            self.assertIn(f'data-gate-badge="{stage}"', self.html, stage)
            for action in ("import", "export", "skip"):
                self.assertIn(f'data-action="{action}" data-stage="{stage}"', self.html, f"{stage}:{action}")
            self.assertIn(f'data-import-input="{stage}"', self.html, stage)
            match = re.search(r'<table[^>]*data-table="' + re.escape(stage) + r'"[^>]*>[\s\S]*?</thead>', self.html)
            self.assertIsNotNone(match, f"stage {stage} artifact table 없음")
            head = match.group(0)
            for column in required_columns:
                self.assertIn(f"<th>{column}</th>", head, f"{stage}: {column}")
        for label in ("준비됨", "미충족", "건너뜀", "완료"):
            self.assertIn(label, self.html)
        for phrase in ("Entry Gate", "Import JSON", "Export JSON", "Machine A", "Machine B", "pipeline_bundle.json"):
            self.assertIn(phrase, self.html, phrase)

    def test_demo_button_command_builder_defaults_and_bridge_opt_in(self):
        self.assertIn("데모 번들 불러오기", self.html)
        self.assertIn('id="demoBtn"', self.html)
        self.assertIn('id="optBatch" value="1"', self.html)
        self.assertRegex(self.html, r'id="optIsHalf"\s+checked')
        self.assertIn('id="optRuntime"', self.html)
        self.assertIn('data-cmd-preview="3"', self.html)
        self.assertIn('data-cmd-preview="4"', self.html)
        self.assertIn("is_half=true", self.html)
        self.assertIn("batch_size=", self.html)
        bridge_input = re.search(r'<input[^>]*id="bridgeEnable"[^>]*>', self.html)
        self.assertIsNotNone(bridge_input)
        self.assertNotRegex(bridge_input.group(0), r"\bchecked\b")
        self.assertIn('id="bridgeUrl"', self.html)
        self.assertIn('id="bridgeCheckBtn"', self.html)
        self.assertIn("file://에서는 꺼 둡니다", self.html)

    def test_core_markers_and_required_functions(self):
        self.assertEqual(self.html.count("/* CORE_START */"), 1)
        self.assertEqual(self.html.count("/* CORE_END */"), 1)
        core = extract_core(self.html)
        for fn in (
            "function validateBundle(",
            "function computeStageGates(",
            "function buildStageExport(",
            "function mergeBundles(",
            "function buildCommandPlan(",
            "function createDemoBundle(",
            "function makeArtifactId(",
            "function shortSha(",
        ):
            self.assertIn(fn, core, f"CORE에 {fn} 없음")
        self.assertNotIn("document.", core)
        self.assertNotIn("window.", core)
        self.assertNotIn("location.", core)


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
    "\n;globalThis.__core = { STAGES, ROLES, STATUSES, GATE_LABELS, validateBundle, computeStageGates, buildStageExport, mergeBundles, buildCommandPlan, renderCommandPlanText, createDemoBundle, newEmptyBundle, makeArtifactId, shortSha };",
  ctx
);
const c = ctx.__core;
function assert(cond, msg) { if (!cond) { console.error('FAIL: ' + msg); process.exit(1); } }
function codes(v) { return v.errors.map(e => e.code); }

// 1) 데모 번들: 유효하고 모든 게이트 상태가 나온다
const demo = c.createDemoBundle('2026-12-23T00:00:00Z');
const dv = c.validateBundle(demo);
assert(dv.valid === true, 'demo valid: ' + JSON.stringify(dv.errors));
assert(demo.artifacts.length === 4, 'demo 4 artifacts');
const dg = c.computeStageGates(demo, dv);
assert(dg['0'].gate === 'done', '0 done');
assert(dg['0-1'].gate === 'skipped' && dg['0-1'].label === '건너뜀', '0-1 skipped');
assert(dg['0-2'].gate === 'skipped', '0-2 skipped');
assert(dg['1'].gate === 'done', '1 done');
assert(dg['2'].gate === 'done', '2 done');
assert(dg['3'].gate === 'ready' && dg['3'].label === '준비됨', '3 ready');
assert(dg['4'].gate === 'unmet' && dg['4'].label === '미충족', '4 unmet');
assert(dg['5'].gate === 'unmet', '5 unmet');
const parented = demo.artifacts.find(a => a.parent_id === 'me:p0001:t1');
assert(parented && parented.id === 'me:p0001:t2', 'parent link');

// 2) Skip 토글
const toggled = JSON.parse(JSON.stringify(demo));
toggled.stages['0-1'].skipped = false;
let tg = c.computeStageGates(toggled);
assert(tg['0-1'].gate === 'ready', '0-1 unskip → ready');
toggled.stages['1'].skipped = true;
tg = c.computeStageGates(toggled);
assert(tg['1'].gate === 'skipped', '1 skip → skipped');

// 3) 검증 오류
let bad = c.newEmptyBundle('', '2026-12-23T00:00:00Z');
bad.prompts = [{ prompt_id: 'p1', text: 'x' }];
bad.artifacts = [{ id: 'a1', prompt_id: 'p1', take: 1, role: 'robot', speaker_id: 's', group_id: 'g1', source_stage: '1', status: 'accepted' }];
assert(codes(c.validateBundle(bad)).indexOf('invalid_role') >= 0, 'invalid_role');
bad = c.newEmptyBundle('', '2026-12-23T00:00:00Z');
bad.prompts = [{ prompt_id: 'p1', text: 'x' }];
bad.artifacts = [
  { id: 'a1', prompt_id: 'p1', take: 1, role: 'me', speaker_id: 's', group_id: 'g1', source_stage: '1', status: 'accepted', parent_id: 'missing' },
  { id: 'a2', prompt_id: 'p1', take: 1, role: 'base', speaker_id: 's', group_id: 'g1', source_stage: '4', status: 'accepted' }
];
assert(codes(c.validateBundle(bad)).indexOf('broken_parent') >= 0, 'broken_parent');
const dup = c.newEmptyBundle('', '2026-12-23T00:00:00Z');
dup.prompts = [{ prompt_id: 'p1', text: 'x' }];
const art = { id: 'a1', prompt_id: 'p1', take: 1, role: 'me', speaker_id: 's', group_id: 'g1', source_stage: '1', status: 'accepted' };
dup.artifacts = [art, Object.assign({}, art, { id: 'a2' })];
assert(codes(c.validateBundle(dup)).indexOf('duplicate_artifact') >= 0, 'duplicate_artifact');
const leak = c.newEmptyBundle('', '2026-12-23T00:00:00Z');
leak.prompts = [{ prompt_id: 'p1', text: 'x' }, { prompt_id: 'p2', text: 'y' }];
leak.artifacts = [
  { id: 'a1', prompt_id: 'p1', take: 1, role: 'me', speaker_id: 's', group_id: 'shared', source_stage: '1', status: 'accepted', split: 'train' },
  { id: 'a2', prompt_id: 'p2', take: 1, role: 'me', speaker_id: 's', group_id: 'shared', source_stage: '1', status: 'accepted', split: 'val' }
];
const lcodes = codes(c.validateBundle(leak));
assert(lcodes.indexOf('group_leakage') >= 0, 'group_leakage');
assert(c.validateBundle(null).errors[0].code === 'invalid_bundle', 'null bundle');

// 4) 단계 내보내기
const withBase = JSON.parse(JSON.stringify(demo));
withBase.artifacts.push({ id: 'base:p0001:t1', prompt_id: 'p0001', take: 1, role: 'base', speaker_id: 'speaker1', group_id: 'g-p0001', source_stage: '4', sha256: 'a'.repeat(64), parent_id: 'me:p0001:t2', status: 'accepted', split: null });
const ex2 = c.buildStageExport(withBase, '2', '2026-12-23T01:00:00Z');
assert(ex2.export.stage === '2', 'export stage 2');
assert(ex2.artifacts.length === 4 && ex2.artifacts.every(a => a.source_stage === '1'), 'stage 2 export excludes stage 4');
assert(ex2.prompts.length === 3 && ex2.export.exported_at === '2026-12-23T01:00:00Z', 'export includes prompts/meta');
const ex4 = c.buildStageExport(withBase, '4', '2026-12-23T01:00:00Z');
assert(ex4.artifacts.length === 5, 'stage 4 export includes base');

// 5) 병합 (Machine A → Machine B)
const machineB = c.newEmptyBundle('B', '2026-12-23T00:00:00Z');
const merged = c.mergeBundles(machineB, ex2);
assert(merged.ok === true && merged.added === 4, 'merge added 4: ' + JSON.stringify(merged.errors));
assert(merged.bundle.stages['0-1'].skipped === true, 'merge keeps skipped');
let mg = c.computeStageGates(merged.bundle);
assert(mg['3'].gate === 'ready', 'merged 3 ready');
const again = c.mergeBundles(merged.bundle, ex2);
assert(again.ok === true && again.added === 0 && again.skipped === 4, 'merge idempotent');
const conflict = JSON.parse(JSON.stringify(ex2));
conflict.artifacts[1].status = 'rejected';
const conflictRes = c.mergeBundles(merged.bundle, conflict);
assert(conflictRes.ok === false && conflictRes.errors.some(e => e.code === 'artifact_conflict'), 'merge conflict');

// 6) 드라이런 명령 계획
const plan = c.buildCommandPlan(demo, {});
assert(plan.dry_run === true && plan.valid === true, 'plan header');
assert(plan.stages.length === 2 && plan.stages[0].stage === '3' && plan.stages[1].stage === '4', 'plan stages 3/4');
assert(plan.stages[0].params.batch_size === 1 && plan.stages[0].params.is_half === true, '8GB safe defaults');
const ptext = c.renderCommandPlanText(plan);
assert(ptext.indexOf('is_half=true') >= 0 && ptext.indexOf('batch_size=1') >= 0, 'plan text defaults');
assert(ptext.indexOf('api_v2.py') >= 0 && ptext.indexOf('webui.py ko_KR') >= 0, 'plan text commands');
assert(ptext.indexOf('-a 0.0.0.0 -p 9880') >= 0, 'docker api listens 0.0.0.0');
const planWin = c.buildCommandPlan(demo, { runtime: 'windows', batchSize: 2, isHalf: false });
const wtext = c.renderCommandPlanText(planWin);
assert(wtext.indexOf('api_v2.py -a 127.0.0.1 -p 9880') >= 0, 'windows api listens 127.0.0.1');
assert(wtext.indexOf('batch_size=2') >= 0 && wtext.indexOf('is_half=false') >= 0, 'options reflected');

// 7) 기타 순수 함수
assert(c.makeArtifactId('p0001', 2, 'me') === 'me:p0001:t2', 'makeArtifactId');
assert(c.shortSha('a'.repeat(64)).length === 13, 'shortSha shortens');
assert(c.ROLES.join(',') === 'me,base,tuned,anchor_3k5,anchor_7k', 'roles');
assert(c.STAGES.join(',') === '0,0-1,0-2,1,2,3,4,5', 'stages');

console.log('JS_CORE_OK');
"""


class WorkbenchStaticTests(unittest.TestCase):
    """심화 워크벤치 셸 · 엔진 콘솔 · UI 상태 스크립트 정적 검사 (Phase 1)."""

    def test_workbench_shell_and_scripts_exist(self):
        for name in ("workbench.html", "workbench.js", "engine-console.js", "ui-state.js"):
            path = STUDIO / name
            self.assertTrue(path.is_file(), f"없는 파일: {path}")
        html = (STUDIO / "workbench.html").read_text(encoding="utf-8")
        for marker in (
            'role="tablist"', "aria-selected", 'role="tab"', "panel-engine", "panel-dataset", "panel-training",
            "panel-eval", "Engine Console", "Voice Spec", "Training", "Canary", "Phase 2", "간편 모드", "serverChip",
        ):
            self.assertIn(marker, html, f"workbench.html 에 빠졌다: {marker}")
        for forbidden in ("https://", "cdn.", "unpkg", "jsdelivr"):
            self.assertNotIn(forbidden, html)

    def test_ui_state_contract_keys_and_schemas(self):
        script = (STUDIO / "ui-state.js").read_text(encoding="utf-8")
        for marker in (
            "korean-tts-kit-ui-v1", "korean-tts-kit-recorder-v1-", "version", "mode", "tab", "sentence",
            "prompt_id", "engine", "eval", "localStorage", "rememberSentence", "query('tab')", "query('set')", "query('model')",
        ):
            self.assertIn(marker, script, f"ui-state.js 에 빠졌다: {marker}")
        for tab in ("engine", "dataset", "training", "eval"):
            self.assertIn(f"'{tab}'", script)
        schema = json.loads((STUDIO / "schema" / "ui-state.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(
            set(schema["required"]),
            {"version", "mode", "tab", "sentence", "model", "baseline", "engine", "eval"},
        )
        recording = json.loads((STUDIO / "schema" / "recording-row.schema.json").read_text(encoding="utf-8"))
        for key in ("created_at", "prompt_id", "purpose", "take", "filename", "audio", "text", "speaker", "language",
                    "duration_sec", "sample_rate", "channels", "license", "status", "accepted", "quality_gate"):
            self.assertIn(key, recording["required"])
        for key in ("sha256", "group_id", "parent_id", "split"):
            self.assertIn(key, recording["properties"])
        self.assertNotIn("sha256", recording["required"])  # 독립 녹음기는 sha256 이 선택이다

    def test_quick_mode_has_one_click_mode_switch_and_keeps_pr4_ux(self):
        html = (STUDIO / "app.html").read_text(encoding="utf-8")
        self.assertIn('aria-label="모드"', html)
        self.assertIn("간편 모드", html)
        self.assertIn("심화 워크벤치", html)
        self.assertIn("/workbench/?tab=engine", html)
        self.assertIn("/studio/ui-state.js", html)
        self.assertIn("mode: 'workbench'", html)
        # PR #4 UX 보존 표식: 연속 녹음·배지·take 스코핑·말하기 문구·표시 중에만 폴링
        for marker in ("let speaking = ''", "data.recordings.ref.done ? speaking", "setInterval", "visibilityState"):
            self.assertIn(marker, html)
        connect = (STUDIO / "connect-recorder.js").read_text(encoding="utf-8")
        for marker in (
            "uiState.rememberSentence", "uiState.sentence", "korean-tts-kit-recorder-v1-",
            "가져온 녹음", "read_only", "★ 반영됨", "저장하고 다음 문장", "미완료 문장만 보기",
        ):
            self.assertIn(marker, connect, f"connect-recorder.js 에서 PR #4 UX 표식이 빠졌다: {marker}")

    def test_engine_console_uses_shared_script(self):
        html = (STUDIO / "engine-console.html").read_text(encoding="utf-8")
        self.assertIn('<script src="engine-console.js"></script>', html)
        self.assertIn("engineConsole.mount({ embedded: false })", html)
        script = (STUDIO / "engine-console.js").read_text(encoding="utf-8")
        self.assertIn("engineConsole", script)
        self.assertIn("embedded", script)
        self.assertIn("/api/engines/presets", script)
        self.assertIn("/api/engines/health", script)
        self.assertIn("/v1/synthesize", script)

    def test_phase2_tabs_are_real_and_use_workbench_routes(self):
        # Phase 2: 나머지 3탭이 안내 화면이 아니라 실제 블록과 API 를 갖는다
        html = (STUDIO / "workbench.html").read_text(encoding="utf-8")
        for marker in (
            "voiceSpec", "qualitySpec", "qcProgress", "takesTable", "takesKind", "snapshotList", "bundleGates",
            "bundleTable", "importRecordingsInput", "importBundleInput", "bundleRefreshBtn",
            "trainParams", "trainRunCard", "trainStartBtn", "trainStopBtn", "runTable", "runDetail", "runLog",
            "학습 파라미터", "실행 이력", "중간 체크포인트 청취는 Phase 3",
            "modelTable", "modelDetailCard", "gateSummary", "canaryBtn", "promoteBtn", "rollbackBtn",
            "regressionTable", "baselineSelect", "listeningSummary", "servingSummary", "requestTable",
        ):
            self.assertIn(marker, html, f"workbench.html 에 빠졌다: {marker}")
        self.assertNotIn("Phase 2에서 열립니다", html)  # placeholder 안내가 사라졌다
        script = (STUDIO / "workbench.js").read_text(encoding="utf-8")
        for marker in (
            "/api/voice-spec", "/api/dataset/takes?kind=", "/api/dataset/validate", "/api/bundle/import-recordings",
            "/api/bundle/import", "/api/runs/config", "/api/runs", "/gate", "/regression", "/canary",
            "/api/serving", "/api/studio", "/api/recordings/", "/api/takes/", "/api/rollback", "/api/train", "/api/stop",
            "datasetApi", "trainingApi", "evalApi",
        ):
            self.assertIn(marker, script, f"workbench.js 에 빠졌다: {marker}")
        # UI 는 버튼 활성 조건을 다시 계산하지 않고 서버가 준 canary_ready/promote_ready/reasons 를 그대로 쓴다
        for marker in ("canary_ready", "promote_ready", "canary_reasons", "promote_reasons", "next_canary_weight", "comparable"):
            self.assertIn(marker, script, f"workbench.js 에 빠졌다: {marker}")
        # 중간 체크포인트 청취는 Phase 3 이므로 Phase 2 에는 체크포인트 API 호출이 없다
        self.assertNotIn("/checkpoints", script)
        self.assertNotIn("/checkpoints", html)

    def test_dataset_fail_summary_tooltip_and_side_recorder_markers(self):
        # ② take 이력 = 실패 중심 요약 · 품질 라벨 hover/focus 툴팁 · 측면 PiP 재녹음(페이지 이동 0)
        html = (STUDIO / "workbench.html").read_text(encoding="utf-8")
        for marker in (
            "takesSummary", "takesFilterFailed", "takesFilterAll", "실패만", "전체 take 보기",
            "qualityTooltip", "rerecordDrawer", "drawerPromptText", "drawerPrevQuality",
            "drawerRecordBtn", "drawerSaveBtn", "drawerNextBtn", "drawerCloseBtn", "drawerGate",
            "다음 실패 문장", "측면 재녹음", "qualitySpecDetails",
        ):
            self.assertIn(marker, html, f"workbench.html 에 빠졌다: {marker}")
        script = (STUDIO / "workbench.js").read_text(encoding="utf-8")
        for marker in (
            "QUALITY_GUIDE", "qualityTips", "data-quality-tip", "무슨 뜻?", "이렇게 고쳐요",
            "앞뒤 침묵", "소리 찢어짐", "잡음 많음", "고음 없음", "한쪽 쏠림", "중간 침묵",
            "재녹음", "datasetRecorder", "getNext", "openRerecord", "실패만", "전체 take 보기",
            "/api/dataset/takes?kind=", "/api/prompts/", "data-tip-detail", "aria-describedby",
        ):
            self.assertIn(marker, script, f"workbench.js 에 빠졌다: {marker}")
        for quality_id in ("clipping", "volume", "duration", "padding", "snr", "peak", "clarity", "active_rms", "bandwidth", "dc_offset", "internal_silence"):
            self.assertIn(quality_id + ":", script, f"quality guide 에 빠졌다: {quality_id}")
        recorder = (STUDIO / "dataset-recorder.js").read_text(encoding="utf-8")
        for marker in (
            "datasetRecorder", "/api/dataset/quality-check", "/api/recordings/", "encodeMono16Wav",
            "getUserMedia", "AudioWorkletNode", "다음 실패 문장", "drawerRecordBtn", "drawerNextBtn",
            "X-Prompt-Text", "echoCancellation", "autoGainControl", "noiseSuppression",
        ):
            self.assertIn(marker, recorder, f"dataset-recorder.js 에 빠졌다: {marker}")
        for forbidden in ("https://", "cdn.", "unpkg", "jsdelivr"):
            self.assertNotIn(forbidden, recorder)
        # 전용 녹음기 페이지는 그대로 둔다
        original = (ROOT / "recorder" / "recorder" / "index.html").read_text(encoding="utf-8")
        self.assertIn("analyzePcmSamples", original)

    def test_connect_legacy_script_contract(self):
        # M6·N4: 서버 모드에서만 주입되는 어댑터가 배너·링크 재배선·JSONL 위임을 맡는다
        path = STUDIO / "connect-legacy.js"
        self.assertTrue(path.is_file(), "connect-legacy.js 가 없다")
        script = path.read_text(encoding="utf-8")
        for marker in (
            "legacyBanner", "deprecated", "/workbench/?tab=dataset", "/api/bundle/import-recordings", ".jsonl",
            "rewireLinks", "../recorder/", "../eval-ui/", "/recorder/", "/eval/", "addEventListener('change'", "stopPropagation",
        ):
            self.assertIn(marker, script, f"connect-legacy.js 에 빠졌다: {marker}")
        for forbidden in ("https://", "cdn.", "unpkg", "jsdelivr", "googleapis"):
            self.assertNotIn(forbidden, script)
        # 원본 index.html 은 건드리지 않았다: file:// 오프라인 번들 도구로 그대로 남는다
        html = INDEX_HTML.read_text(encoding="utf-8")
        self.assertNotIn("connect-legacy", html)
        self.assertEqual(html.count("fetch("), 1)
        self.assertIn("../recorder/recorder/index.html", html)
        self.assertIn("../eval-ui/index.html", html)

    def test_phase_a_routing_banner_and_context_banner_markers(self):
        # Phase A: ④ 권장 회귀 조치 배너 · 대상 탭 회귀 컨텍스트 배너 · "미측정" 표시
        html = (STUDIO / "workbench.html").read_text(encoding="utf-8")
        for marker in (
            "routingBanner", "routingBody", "routingStatusPill",
            "routing-context-engine", "routing-context-dataset", "routing-context-training",
            "권장 회귀 조치",
        ):
            self.assertIn(marker, html, f"workbench.html 에 빠졌다: {marker}")
        script = (STUDIO / "workbench.js").read_text(encoding="utf-8")
        for marker in (
            "/routing", "routingBanner", "renderRouting", "loadRouting", "routing-context-",
            "from", "sentences", "gate_baseline", "미측정", "not_evaluated", "HOLD_BLOCKED",
            "routingHoldChecklist", "routingFixBaseline", "routingContextBack", "baseline_guard", "probe_id",
        ):
            self.assertIn(marker, script, f"workbench.js 에 빠졌다: {marker}")
        # 라우팅 링크는 ④ 에서 대상 탭으로 넘기는 고정 쿼리를 쓴다
        self.assertIn("'/workbench/?tab=eval&model='", script)
        self.assertIn("encodeURIComponent(ctx.model)", script)

    def test_phase_b_checkpoint_table_and_gpu_probe_markers(self):
        # Phase B: ③ 체크포인트 표·미리듣기·되감기 · ④ 1클릭 GPU 프로브·재학습 비활성
        html = (STUDIO / "workbench.html").read_text(encoding="utf-8")
        for marker in ("checkpointTable", "checkpointNote", "checkpointPreview", "--checkpoint-every 2", "checkpoint_every: 0", "gpt_checkpoint_every: 1", "compareTable", "compareBtn"):
            self.assertIn(marker, html, f"workbench.html 에 빠졌다: {marker}")
        self.assertNotIn("Phase 3에서 열립니다", html)
        script = (STUDIO / "workbench.js").read_text(encoding="utf-8")
        for marker in (
            "probeRunBtn", "/api/routing/probe", "재합성 (GPU ~10초 · 게이트웨이 잠시 정지)", "manual_probe", "disabled_reason", "aria-disabled",
            "이전 체크포인트 되감기 가능: ", "?tab=training&run=", "checkpointTable", "previewBtn-", "rewindBtn-", "미리듣기",
            "이 체크포인트로 후보 만들기", "window.confirm", "audio_wav_base64", "?tab=eval&model=",
            "체크포인트 없음", "comparison", "studioGuide.render",
        ):
            self.assertIn(marker, script, f"workbench.js 에 빠졌다: {marker}")
        client = (STUDIO / "run-checkpoints.js").read_text(encoding="utf-8")
        for marker in ("/checkpoints", "preview", "rewind"):
            self.assertIn(marker, client)
        self.assertNotIn("https://", client)

    @unittest.skipUnless(NODE, "Node.js 가 없어 화면 동작 검증을 건너뜁니다")
    def test_v5_zero_shot_only_ui_disables_finetune_and_shows_badge(self):
        html = (STUDIO / "workbench.html").read_text(encoding="utf-8")
        script = (STUDIO / "workbench.js").read_text(encoding="utf-8")
        self.assertIn("Zero-Shot 전용 · 업스트림 파인튜닝 미지원", html)
        for marker in (
            "supports_finetune", "zero_shot_only_notice_ko", "normalizeMode", "renderModeOptions",
            "소수 데이터셋 파인튜닝 (미지원)", "파인튜닝 미지원 · Zero-Shot 전용",
        ):
            self.assertIn(marker, script, f"workbench.js 에 빠졌다: {marker}")

    def test_phase_b_buttons_work_in_a_stub_browser(self):
        proc = subprocess.run([NODE, str(HERE / "workbench_harness.js"), str(STUDIO)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout}\nstderr={proc.stderr}")
        self.assertIn("WORKBENCH_OK", proc.stdout)

    @unittest.skipUnless(NODE, "Node.js 가 없어 구문 검사를 건너뜁니다")
    def test_workbench_scripts_syntax_node_check(self):
        for name in ("workbench.js", "guide.js", "connect-legacy.js", "engine-console.js", "ui-state.js", "dataset-recorder.js"):
            proc = subprocess.run([NODE, "--check", str(STUDIO / name)], capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 0, f"{name}: {proc.stderr}")


@unittest.skipUnless(NODE, "Node.js 가 없어 CORE JS 실행 검증을 건너뜁니다")
class LabStaticTests(unittest.TestCase):
    def setUp(self) -> None:
        self.html = (STUDIO / "lab.html").read_text(encoding="utf-8")
        self.script = (STUDIO / "lab.js").read_text(encoding="utf-8")

    def test_six_places_in_one_order(self) -> None:
        tabs = re.findall(r'role="tab" id="tab-(\w+)"[^>]*>([^<]+)<', self.html)
        self.assertEqual(tabs, [("check", "녹음 점검"), ("settings", "학습 설정"), ("history", "작업 기록"),
                                ("experiments", "실험 비교"), ("release", "평가·배포"), ("synth", "합성")])

    def test_every_id_the_script_uses_exists(self) -> None:
        used = set(re.findall(r"\$\('([\w-]+)'\)", self.script)) | set(re.findall(r"fill\('(\w+)'", self.script))
        self.assertLessEqual(used, set(re.findall(r'id="([\w-]+)"', self.html)))

    def test_the_form_knows_no_engine_option(self) -> None:
        for name in ("sovits_epochs", "gpt_epochs", "batch_size", "text_low_lr_rate", "checkpoint_every", "gpt_checkpoint_every"):
            self.assertNotIn(name, self.script + self.html)

    def test_nothing_is_loaded_from_outside(self) -> None:
        self.assertNotRegex(self.html, r'(?:src|href)="https?:|@import|url\(')
        for name in ("lab.js", "epochs.js", "settings-schema.js"):
            self.assertNotIn("innerHTML", (STUDIO / name).read_text(encoding="utf-8"))

    def test_the_words_hide_the_engine(self) -> None:
        shown = re.sub(r"(?s)<style>.*?</style>", "", self.html) + self.script + (STUDIO / "epochs.js").read_text(encoding="utf-8")
        self.assertNotRegex(shown, "(?i)gpt-?sovits|sovits")

    def test_script_syntax(self) -> None:
        if shutil.which("node") is None:
            self.skipTest("Node.js 가 없다")
        for name in ("lab.js", "epochs.js", "settings-schema.js", "vendor/zod.js"):
            subprocess.run(["node", "--check", str(STUDIO / name)], check=True)


class StudioCoreNodeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="studio-core-")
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
