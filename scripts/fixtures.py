#!/usr/bin/env python3
"""scripts/ 테스트가 함께 쓰는 시험용 프로젝트. 임시 폴더에 만들고 저장소의 data/ 와 models/ 는 건드리지 않는다."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import edge
import registry
from eval_tts import DEFAULT_SENTENCES, load_sentences
from fakes import BASE, SCRIPTS, FakeWhisper, free_port, make_sovits_root, make_wav, write


# 엔진이 켜져 있는 동안은, 누가 켰든, GPU 메모리가 잡혀 있다
FAKE_NVIDIA_SMI = """import socket, sys
print(4000 * sum(socket.socket().connect_ex(("127.0.0.1", int(port))) == 0 for port in sys.argv[1:]))"""


def make_project(folder: Path, **overrides: dict) -> registry.Project:
    """overrides 는 설정 구획별로 덮어쓴다."""
    config = json.loads((SCRIPTS / "canary.json").read_text(encoding="utf-8"))
    config["gpt_sovits_root"] = str(make_sovits_root(folder / "GPT-SoVITS"))
    config["engine"].update(ports=[free_port(), free_port()], start_timeout_sec=20, load_timeout_sec=10)
    config["gateway"]["port"] = free_port()
    config["gpu"].update(query=[sys.executable, "-c", FAKE_NVIDIA_SMI, *map(str, config["engine"]["ports"])], release_timeout_sec=1)
    for section, values in overrides.items():
        config[section].update(values)
    write(folder / "canary.json", json.dumps(config, ensure_ascii=False))
    return registry.Project(folder / "kit", folder / "canary.json")


def make_voice(project: registry.Project) -> None:
    """참조 음성과, 평가 문장 30개를 직접 읽은 녹음."""
    evaluation = project.data / "eval"
    (evaluation / "me").mkdir(parents=True)
    (evaluation / "ref.wav").write_bytes(make_wav("참조 음성입니다", seconds=4.0))
    write(evaluation / "ref.txt", "참조 음성입니다\n")
    for number, sentence in load_sentences(DEFAULT_SENTENCES).items():
        (evaluation / "me" / f"read_{number}_take01.wav").write_bytes(make_wav(sentence["text"], voice=1))


def make_snapshot(project: registry.Project, count: int, start: int = 0) -> Path:
    """녹음 품질 검사를 건너뛰고 바로 만든 데이터 스냅샷."""
    import intake

    draft = intake.Draft(project)
    for i in range(start, start + count):
        wav = project.data / "inbox" / "made" / f"{i}.wav"
        wav.parent.mkdir(parents=True, exist_ok=True)
        wav.write_bytes(make_wav(f"학습 문장 {i}", seconds=1.0))
        row = {"prompt_id": f"p{i:04d}", "text": f"학습 문장 {i}", "speaker": "speaker1", "license": "CC0-1.0"}
        draft.add(row, wav, registry.sha256(wav))
    return intake.seal(project, draft, [])


def listening(candidate: str = "cand", baseline: str = "base", scores: tuple = (70, 80), sentences: int = 30) -> dict:
    """eval-ui 의 'JSON 내보내기'가 만드는 파일. 채점에 쓰지 않는 항목은 뺐다."""
    points = {"hidden_ref": 95, "anchor_low": 5, "anchor_mid": 30, f"sys:{baseline}": scores[0], f"sys:{candidate}": scores[1]}
    common = {"degradation": "none", "demo": False}
    ids = list(load_sentences(DEFAULT_SENTENCES))[:sentences]
    return {
        "tool": "korean-tts-kit eval-ui",
        "version": 1,
        "demo": False,
        "mushra": {"rows": [
            {**common, "sentence_id": pid, "scores": dict(points), "played": dict.fromkeys(points, True)} for pid in ids
        ]},
        "turing": {"rows": [
            {**common, "sentence_id": pid, "tts_system_id": (baseline, candidate)[i % 2],
             "correct": (True, True, False, None)[i // 2 % 4], "played": {"A": True, "B": True}}
            for i, pid in enumerate(ids)
        ]},
    }


class ProjectTest(unittest.TestCase):
    """테스트마다 새 프로젝트를 만들고, 명령을 실제 인자로 부른다."""

    overrides: dict[str, dict] = {}

    def setUp(self) -> None:
        # 서비스하는 PC 에서 테스트를 돌려도 실제 라우터의 정책은 건드리지 않는다
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for name in edge.NEEDED:
            os.environ.pop(name, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.project = make_project(self.tmp, **self.overrides)

    def run_cli(self, module, *args) -> tuple[int, str]:
        """(종료 코드, 화면에 나온 글)"""
        out = io.StringIO()
        place = ["--root", str(self.project.root), "--config", str(self.tmp / "canary.json")]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = module.main([*place, *map(str, args)])
        return code, out.getvalue()

    def weights(self, name: str, voice: int, **behaviour) -> tuple[Path, Path]:
        """voice 번호로 말하는 가중치 한 쌍."""
        text = json.dumps({"voice": voice, **behaviour})
        return write(self.tmp / "weights" / f"{name}.ckpt", text), write(self.tmp / "weights" / f"{name}.pth", text)


class ReadyTest(ProjectTest):
    """참조 음성과 직접 읽은 녹음이 있고, 사전학습 모델 base 가 prod 인 프로젝트."""

    whisper = FakeWhisper

    def setUp(self) -> None:
        super().setUp()
        installed = mock.patch.dict(sys.modules, faster_whisper=types.SimpleNamespace(WhisperModel=self.whisper))
        installed.start()
        self.addCleanup(installed.stop)
        make_voice(self.project)
        registry.register(self.project, "base", *(self.project.sovits_root / path for path in BASE))
        registry.change_state(self.project, "bootstrapped", lambda state: {"prod": "base"})
