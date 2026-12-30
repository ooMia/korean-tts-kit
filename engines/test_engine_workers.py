#!/usr/bin/env python3
"""엔진 워커의 경계: 한 엔진이 한 Dockerfile 이고, 새 엔진을 붙여도 코어가 바뀌지 않는지 본다.

- compose.yaml: 프로필마다 켜지는 서비스, 기본 워커의 포트와 볼륨, 겹치지 않는 포트, 후보 워커의 격리
  (docker compose config 를 부른다. 데몬은 없어도 된다. docker compose 가 없으면 이 부분만 건너뛴다)
- Dockerfile: 엔진마다 자기 폴더에 있고, 코어 이미지에는 엔진 폴더가 들어가지 않는다
- engines/voxcpm2/worker.py: 코어의 HttpVendorEngine 으로 실제 HTTP 로 붙어 계약과 '합성하지 않음'을 확인한다

실행: python3 -m unittest engines.test_engine_workers
"""

from __future__ import annotations

import functools
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engines.base import EngineInputError, EngineUpstreamError, SynthesisRequest  # noqa: E402
from engines.http_vendor import HttpVendorEngine  # noqa: E402

VOICE = "/workspace/GPT-SoVITS/voice"  # 기본 워커가 data/ 와 models/ 를 보는 곳
ENGINE_NAMES = re.compile(r"voxcpm|openbmb|sovits|qwen|alibaba", re.I)
PROFILES = {
    "": {"tts"},
    "gpt-sovits": {"tts"},
    "mock": {"tts", "mock"},
    "voxcpm2": {"tts", "voxcpm2", "voxcpm2-ui"},
    "qwen3-tts": {"tts", "qwen3-tts", "qwen3-tts-ui"},
}


@functools.cache
def has_compose() -> bool:
    try:
        return subprocess.run(["docker", "compose", "version"], capture_output=True).returncode == 0
    except OSError:
        return False


@functools.cache
def rendered(*profiles: str) -> dict:
    """docker compose config 가 풀어 낸 결과. 이 PC 의 .env 와 COMPOSE_* 는 섞지 않는다."""
    drop = ("COMPOSE_", "TTS_", "GSV_", "VOXCPM2_", "QWEN3_")
    env = {key: value for key, value in os.environ.items() if not key.startswith(drop)}
    with tempfile.TemporaryDirectory() as folder:
        empty = Path(folder) / "empty.env"
        empty.write_text("", encoding="utf-8")
        flags = [part for name in profiles if name for part in ("--profile", name)]
        done = subprocess.run(["docker", "compose", "--env-file", str(empty), "-f", str(ROOT / "compose.yaml"), *flags, "config", "--format", "json"],
                              capture_output=True, text=True, encoding="utf-8", env=env)
    if done.returncode:
        raise AssertionError(done.stderr)
    return json.loads(done.stdout)


def mounts(service: dict) -> dict[str, tuple[str, bool]]:
    """컨테이너 안의 자리 → (저장소 루트에서 본 호스트 폴더, 읽기 전용인지)"""
    return {item["target"]: (Path(os.path.relpath(item["source"], ROOT)).as_posix(), item.get("read_only", False)) for item in service["volumes"]}


@unittest.skipUnless(has_compose(), "docker compose 가 없다")
class ComposeProfileTests(unittest.TestCase):
    def test_each_profile_renders_and_starts_only_its_services(self) -> None:
        for profile, services in PROFILES.items():
            with self.subTest(profile or "(없음)"):
                self.assertEqual(set(rendered(profile)["services"]), services)

    def test_the_default_worker_keeps_its_ports_and_volumes(self) -> None:
        for profile in PROFILES:
            with self.subTest(profile or "(없음)"):
                self.assertEqual(rendered(profile)["services"]["tts"], rendered()["services"]["tts"])
        tts = rendered()["services"]["tts"]
        self.assertEqual(tts["image"], "korean-tts-kit")
        self.assertEqual([(port["host_ip"], port["published"], port["target"]) for port in tts["ports"]], [("127.0.0.1", "9880", 9880)])
        self.assertEqual(mounts(tts), {
            f"{VOICE}/data": ("data", False),
            f"{VOICE}/models": ("models", False),
            "/workspace/models/pretrained_models/gsv-v5-pretrained": ("../GPT_SoVITS/pretrained_models/gsv-v5-pretrained", True),
        })
        self.assertEqual(tts["deploy"]["resources"]["reservations"]["devices"][0]["capabilities"], ["gpu"])

    def test_everything_can_run_side_by_side(self) -> None:
        services = rendered("gpt-sovits", "mock", "voxcpm2", "qwen3-tts")["services"]
        ports = [port["published"] for item in services.values() for port in item.get("ports", [])]
        self.assertEqual(len(ports), len(set(ports)), ports)
        images = [item["image"] for item in services.values()]
        self.assertEqual(len(images), len(set(images)), images)
        for name, item in services.items():
            with self.subTest(name):
                self.assertNotIn("container_name", item)
                self.assertTrue(all(port["host_ip"] == "127.0.0.1" for port in item.get("ports", [])))

    def test_only_the_default_worker_can_write_the_real_data(self) -> None:
        for name, item in rendered("mock", "voxcpm2", "qwen3-tts")["services"].items():
            if name == "tts":
                continue
            for target, (source, read_only) in mounts(item).items():
                with self.subTest(f"{name}:{target}"):
                    self.assertTrue(read_only or source.startswith("worker-data/"), source)

    def test_the_candidate_is_cut_off_and_reads_the_data_only(self) -> None:
        config = rendered("voxcpm2")
        worker, core = config["services"]["voxcpm2"], config["services"]["voxcpm2-ui"]
        self.assertEqual(mounts(worker)["/app/data"], ("data", True))
        self.assertEqual(mounts(worker)["/app/output"], ("worker-data/voxcpm2/output", False))
        self.assertNotIn("ports", worker)
        self.assertEqual(list(worker["networks"]), ["voxcpm2"])
        self.assertTrue(config["networks"]["voxcpm2"]["internal"])  # 인터넷에 닿지 않아 모델을 저절로 받을 수 없다
        self.assertEqual(core["environment"]["TTS_BACKEND"], "http-vendor")
        self.assertEqual(core["environment"]["TTS_VENDOR_BASE_URL"], "http://voxcpm2:8081")
        self.assertIn("voxcpm2", core["depends_on"])

    def test_the_comparison_worker_sees_the_reference_but_not_the_recordings(self) -> None:
        config = rendered("qwen3-tts")
        worker, core = config["services"]["qwen3-tts"], config["services"]["qwen3-tts-ui"]
        self.assertEqual(mounts(worker), {"/app/reference": ("data/eval", True), "/app/model": ("worker-data/qwen3-tts/model", True)})
        self.assertNotIn("ports", worker)
        self.assertEqual(list(worker["networks"]), ["qwen3-tts"])
        self.assertTrue(config["networks"]["qwen3-tts"]["internal"])
        self.assertEqual(core["environment"]["TTS_BACKEND"], "http-vendor")
        self.assertEqual(core["environment"]["TTS_VENDOR_BASE_URL"], "http://qwen3-tts:8081")
        self.assertIn("qwen3-tts", core["depends_on"])

    def test_the_mock_and_the_core_need_no_gpu(self) -> None:
        services = rendered("mock", "voxcpm2", "qwen3-tts")["services"]
        for name in ("mock", "voxcpm2-ui", "qwen3-tts-ui"):
            with self.subTest(name):
                self.assertNotIn("deploy", services[name])
                self.assertEqual(services[name]["build"]["dockerfile"], "Dockerfile.standalone")


class DockerfileTests(unittest.TestCase):
    def test_each_engine_has_its_own_dockerfile(self) -> None:
        self.assertFalse((ROOT / "Dockerfile").exists())
        compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
        for engine in ("gpt_sovits", "voxcpm2", "qwen3_tts"):
            with self.subTest(engine):
                self.assertTrue((ROOT / "engines" / engine / "Dockerfile").is_file())
                self.assertIn(f"engines/{engine}", compose)

    def test_the_core_image_has_no_engine_folder(self) -> None:
        text = (ROOT / "Dockerfile.standalone").read_text(encoding="utf-8")
        copied = " ".join(re.findall(r"^COPY (.+)$", text, re.M))
        self.assertIn("engines/http_vendor.py", copied)
        for folder in (path.parent.name for path in (ROOT / "engines").glob("*/Dockerfile")):
            self.assertNotIn(folder, copied)
        self.assertNotRegex(text, r"(?m)^RUN .*pip install")

    def test_the_core_image_has_every_module_its_engines_import(self) -> None:
        text = (ROOT / "Dockerfile.standalone").read_text(encoding="utf-8")
        copied = set(re.findall(r"engines/(\w+)\.py", " ".join(re.findall(r"^COPY (.+)$", text, re.M))))
        needed = set()
        for name in copied - {"registry"}:  # registry 는 고른 엔진만 그때 불러온다
            source = (ROOT / "engines" / f"{name}.py").read_text(encoding="utf-8")
            needed |= set(re.findall(r"^\s*from engines\.(\w+) import", source, re.M))
        self.assertIn("korean_reading", needed)
        self.assertLessEqual(needed, copied)

    def test_the_core_does_not_know_the_candidate(self) -> None:
        files = [*ROOT.glob("controller/*.py"), *ROOT.glob("engines/*.py"), *ROOT.glob("engines/gpt_sovits/*.py"),
                 *ROOT.glob("scripts/*.py"), *ROOT.glob("studio/*.*")]
        self.assertGreater(len(files), 30)
        for path in files:
            if not path.name.startswith("test_"):
                self.assertNotRegex(path.read_text(encoding="utf-8"), r"(?i)voxcpm|qwen", path)

    def test_the_candidate_image_downloads_no_weights(self) -> None:
        folder = ROOT / "engines" / "voxcpm2"
        text = (folder / "Dockerfile").read_text(encoding="utf-8")
        steps = "\n".join(line for line in text.splitlines() if not line.startswith("#")) + (folder / "worker.py").read_text(encoding="utf-8")
        self.assertNotRegex(steps, r"snapshot_download|from_pretrained|huggingface|hf download|curl|wget|https?://(?!127\.0\.0\.1)")
        self.assertIn("HF_HUB_OFFLINE=1", steps)
        for name in ("Dockerfile", "README.md", "worker.py"):
            self.assertIn("미검증", (folder / name).read_text(encoding="utf-8"), name)


class CandidateWorkerTests(unittest.TestCase):
    """코어가 쓰는 어댑터로 붙는다. 코어에는 이 엔진을 위한 코드가 한 줄도 없다."""

    def setUp(self) -> None:
        spec = importlib.util.spec_from_file_location("candidate_worker", ROOT / "engines" / "voxcpm2" / "worker.py")
        self.worker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.worker)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.models = Path(folder.name)
        server = self.worker.make_server("127.0.0.1", 0, self.models)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join()))
        self.engine = HttpVendorEngine(f"http://127.0.0.1:{server.server_port}")

    def test_it_never_says_it_is_ready(self) -> None:
        empty = self.engine.health()
        (self.models / "model.safetensors").write_bytes(b"x")
        filled = self.engine.health()
        for health in (empty, filled):
            self.assertTrue(health["reachable"])
            self.assertFalse(health["ok"])
        self.assertIn("모델 파일이 없다", empty["detail"])
        self.assertIn("미검증", filled["detail"])

    def test_it_refuses_instead_of_making_a_sound(self) -> None:
        with self.assertRaises(EngineUpstreamError) as caught:
            self.engine.synthesize(SynthesisRequest("안녕하세요."))
        self.assertEqual(caught.exception.kind, "http")
        self.assertIn("HTTP 501", str(caught.exception))
        self.assertIn("소리를 만들지 않는다", str(caught.exception))

    def test_the_core_reads_its_capabilities(self) -> None:
        self.assertIn("미검증", self.engine.capabilities()["display_name"])
        self.assertEqual(self.engine.options_schema(), self.worker.CAPABILITIES["options_schema"])
        with self.assertRaises(EngineInputError):
            self.engine.synthesize(SynthesisRequest("안녕하세요.", options={"unknown": 1}))

    def test_a_broken_request_is_the_callers_fault(self) -> None:
        for payload in ({}, {"text": " "}, {"text": 1}, {"text": "가", "options": []}, []):
            with self.subTest(payload), self.assertRaises(EngineInputError):
                self.engine._post_synthesize(payload)

    def test_the_real_part_only_has_to_fill_one_function(self) -> None:
        """synthesize() 를 채우면 그 바이트가 코어까지 그대로 간다."""
        from engines.mock import MockEngine

        wav = MockEngine().synthesize(SynthesisRequest("가"))
        self.worker.synthesize = lambda text, style, options: wav
        self.assertEqual(self.engine.synthesize(SynthesisRequest("안녕하세요.")), wav)

    def test_the_user_never_sees_an_engine_name(self) -> None:
        shown = [json.dumps(self.engine.describe(), ensure_ascii=False), str(self.engine.health()), self.worker.NOT_CONNECTED, self.worker.MODEL_MISSING]
        with self.assertRaises(EngineUpstreamError) as caught:
            self.engine.synthesize(SynthesisRequest("안녕하세요."))
        for text in (*shown, str(caught.exception)):
            self.assertNotRegex(text, ENGINE_NAMES)


if __name__ == "__main__":
    unittest.main()
