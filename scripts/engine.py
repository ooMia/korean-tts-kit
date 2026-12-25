#!/usr/bin/env python3
"""GPT-SoVITS 추론 서버(api_v2.py)를 켜고, 가중치를 바꾸고, 돌아온 소리를 확인한다.

scripts/ 의 다른 스크립트가 함께 쓰는 부분이고 혼자 실행하지는 않는다. api_v2.py 는 다음 이유로 답을
그대로 믿지 않는다.
- 합성하다 예외가 나도 1초짜리 무음을 200 으로 보낸다.
- 설정에 적힌 가중치 파일이 없으면 알리지 않고 사전학습 모델로 바꿔 쓴다.
- 요청 하나를 처리하는 동안 다른 요청에 답하지 않고, 시작한 합성은 취소할 수 없다.
"""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import math
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
from array import array
from collections.abc import Iterator
from itertools import groupby
from operator import mul
from pathlib import Path

import pretrained_models
import registry
from engines.gpt_sovits.adapter import build_payload, resolve_reference_path
from prepare_prompts import wav_info
from registry import InputError, Lock, NotNow, Project

# 옛 이름. 새 코드는 pretrained_models.resolved_paths() 로 경로를 읽는다.
PRETRAINED = "GPT_SoVITS/pretrained_models"
FULL_SCALE = 32767

# 목소리가 담긴 요청이 시스템 프록시로 나가지 않게 한다.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class EngineError(Exception):
    """합성 실패. kind 는 timeout(답이 없음), network(연결 안 됨), http(거절), audio(빈 소리나 무음).

    code·evidence 는 실패 상태 그래프(`failure_codes.py`)가 문자열을 읽지 않고 분류할 수 있게
    판정하는 그 자리에서 남기는 구조화 값이다. 예: code="SILENT_OUTPUT",
    evidence={"loudness_dbfs": -64.0, "threshold_dbfs": -50.0}.
    """

    def __init__(self, kind: str, message: str, code: str | None = None, evidence: dict | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.code = code or "ENGINE_ERROR"
        self.evidence = dict(evidence or {})


def measure(wav: bytes) -> tuple[float, float, int]:
    """(길이 초, RMS dBFS, 최대 진폭에 이어서 붙은 샘플 수)"""
    try:
        with wave.open(io.BytesIO(wav), "rb") as file:
            if file.getsampwidth() != 2:
                raise wave.Error("16-bit 가 아니다")
            rate, samples = file.getframerate(), array("h", file.readframes(file.getnframes()))
    except (wave.Error, EOFError, ValueError) as exc:
        raise EngineError("audio", f"WAV 로 읽을 수 없다({len(wav)}바이트, {exc})",
                          evidence={"engine_kind": "audio_unreadable"}) from exc
    if not samples:
        raise EngineError("audio", "소리가 비어 있다", evidence={"engine_kind": "audio_empty"})
    power = sum(map(mul, samples, samples)) / len(samples)
    clipped = 0
    if max(samples) >= FULL_SCALE or min(samples) <= -FULL_SCALE:
        clipped = max(sum(1 for _ in run) for full, run in groupby(samples, lambda s: abs(s) >= FULL_SCALE) if full)
    return len(samples) / rate, 10 * math.log10(max(power, 1e-3) / 32768**2), clipped


def kill_tree(process: subprocess.Popen) -> None:
    """프로세스와 그 자식을 끝낸다. start_new_session=True 로 켠 프로세스에만 쓴다."""
    if process.poll() is None:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True)
    process.wait()


def reference(project: Project) -> tuple[Path, str]:
    """참조 음성과 그 대본. 모든 합성이 이 한 쌍만 쓴다.

    data/eval/ref.current.json 포인터가 있으면 내용 해시 파일명(ref_<sha12>.wav)의 경로를 돌려준다.
    같은 ref.wav 를 덮어쓰면 GPT-SoVITS 가 경로로 기억한 옛 참조를 계속 쓰므로, 경로 자체를 바꾼다.
    """
    audio = resolve_reference_path(project.root / project.config["voice"]["ref_audio"])
    script = project.root / project.config["voice"]["ref_text"]
    if audio != project.root / project.config["voice"]["ref_audio"]:
        script = audio.with_suffix(".txt")
    for path in (audio, script):
        if not path.is_file():
            raise InputError(f"참조 음성과 그 대본이 필요하다. 없는 파일: {path}")
    info = wav_info(audio)
    if info is None or not 3 <= info[0] <= 10:  # 벗어나면 GPT-SoVITS 가 합성을 거절한다
        length = "읽을 수 없다" if info is None else f"{info[0]:.1f}초다"
        raise InputError(f"참조 음성은 3–10초 PCM WAV 여야 하는데 {length}: {audio}")
    return audio, script.read_text(encoding="utf-8-sig").strip()


def _listening(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


class Engine:
    """api_v2.py 프로세스 하나. 한 번에 한 요청만 처리하므로 쓰는 쪽이 lock 을 잡고 쓴다."""

    def __init__(self, project: Project, port: int, model_profile: str | None = None) -> None:
        self.project = project
        self.port = port
        self.lock = threading.Lock()
        self.process: subprocess.Popen | None = None
        self.loaded: tuple[Path, Path] | None = None
        configured = (project.config.get("engine") or {}).get("model_profile") if isinstance(project.config.get("engine"), dict) else None
        try:
            self.profile_id = pretrained_models.resolve_profile_id(model_profile if model_profile is not None else configured)
        except pretrained_models.ProfileError as exc:
            raise InputError(str(exc)) from exc
        self.profile = pretrained_models.profile(self.profile_id)
        self.paths = pretrained_models.resolved_paths(self.profile_id, project=project)

    def has(self, weights: tuple[Path, Path]) -> bool:
        """살아 있고 이 가중치가 올라가 있는지."""
        process = self.process
        return self.loaded == weights and process is not None and process.poll() is None

    def ensure(self, weights: tuple[Path, Path]) -> None:
        """(GPT, SoVITS) 가중치로 말할 준비를 한다. 꺼져 있으면 켜고, 다른 가중치가 올라가 있으면 바꾼다."""
        for path in weights:
            if not path.is_file():
                raise EngineError("http", f"가중치 파일이 없다: {path}",
                                  evidence={"engine_kind": "weights_missing", "path": str(path)})
        if problem := self._unreadable(weights[1]):
            raise EngineError("http", problem, evidence={"engine_kind": "profile_missing"})
        process = self.process
        if process is None or process.poll() is not None:
            self._start(weights)
        elif self.loaded != weights:
            self.loaded = None
            for kind, path in zip(("gpt", "sovits"), weights):
                query = urllib.parse.urlencode({"weights_path": str(path)})
                self._call(f"/set_{kind}_weights?{query}", self.project.config["engine"]["load_timeout_sec"])
        self.loaded = weights

    def _unreadable(self, sovits: Path) -> str | None:
        """V5 로 등록한 모델인데 지금의 GPT-SoVITS 에 V5 가 없으면 그 까닭.

        V5 를 모르는 GPT-SoVITS 는 처음 보는 가중치의 버전을 파일 크기로 짐작해 잘못 읽는다. V5 이미지에서 등록한
        모델을 둔 채 평소 이미지로 돌아가면 그렇게 되므로, 올리기 전에 멈춘다.
        """
        try:
            config = json.loads((sovits.parent / "manifest.json").read_text(encoding="utf-8"))["config"]
        except (OSError, ValueError, KeyError, TypeError):
            return None  # 등록하기 전의 가중치다
        profile_id, _mode = pretrained_models.identity(config)
        vocoder = pretrained_models.resolved_paths(profile_id, project=self.project)["vocoder"]
        if vocoder is None or vocoder.is_file():
            return None
        return f"{profile_id} 모델인데 이 GPT-SoVITS 에는 V5 가 없다({vocoder}). V5 이미지로 켜거나 v2ProPlus 모델로 바꾼다."

    def evict(self) -> bool:
        """강제로 끝난 프로세스가 이 포트에 남긴 엔진을 끈다. 있었으면 True."""
        if not _listening(self.port):
            return False
        with contextlib.suppress(EngineError):
            self._call("/control?command=exit", timeout=5)
        self._wait(lambda: not _listening(self.port), 10, f"포트를 다른 프로그램이 쓰고 있다: {self.port}", evidence_kind="port_busy")
        return True

    def _start(self, weights: tuple[Path, Path]) -> None:
        settings = self.project.config["engine"]
        self.evict()
        folder = self.project.data / "engine"
        # 서버가 가중치를 바꿀 때마다 설정 파일을 다시 쓰므로 엔진마다 따로 둔다. JSON 은 YAML 로도 읽힌다.
        config = folder / f"{self.port}.yaml"
        registry.write_json(config, {
            "custom": {
                "version": self.profile["version"],
                "device": settings["device"],
                "is_half": settings["is_half"],
                "t2s_weights_path": str(weights[0]),
                "vits_weights_path": str(weights[1]),
                "bert_base_path": str(self.paths["bert"]),
                "cnhuhbert_base_path": str(self.paths["hubert"]),
            }
        })
        log = folder / f"{self.port}.log"
        with open(log, "wb") as file:
            self.process = process = subprocess.Popen(
                [sys.executable, "api_v2.py", "-a", "127.0.0.1", "-p", str(self.port), "-c", str(config)],
                cwd=self.project.sovits_root, stdin=subprocess.DEVNULL, stdout=file, stderr=file, start_new_session=True,
            )
        # 모델을 다 올린 뒤에야 포트가 열린다.
        self._wait(lambda: _listening(self.port), settings["start_timeout_sec"], "엔진이 켜지지 않는다", process, evidence_kind="start_failed")

    def _wait(self, done, seconds: float, problem: str, process: subprocess.Popen | None = None, *, evidence_kind: str | None = None) -> None:
        deadline = time.monotonic() + seconds
        while not done():
            died = process is not None and process.poll() is not None
            if died or time.monotonic() > deadline:
                self.stop()
                log = self.project.data / "engine" / f"{self.port}.log"
                tail = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-3:] if process else []
                kind = "network" if died else "timeout"
                evidence = {"engine_kind": evidence_kind or ("start_failed" if died else "timeout"), "timeout_sec": seconds}
                if tail:
                    evidence["log_tail"] = " / ".join(tail)
                raise EngineError(kind, " / ".join([problem, *tail]), evidence=evidence)
            time.sleep(0.05)

    def stop(self) -> None:
        process, self.process, self.loaded = self.process, None, None
        if process:
            kill_tree(process)

    def _call(self, path: str, timeout: float, payload: dict | None = None) -> bytes:
        data = json.dumps(payload).encode() if payload else None
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data, headers={"Content-Type": "application/json"}
        )
        try:
            with _OPENER.open(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:300].decode("utf-8", errors="replace")
            raise EngineError("http", f"엔진이 거절했다({exc.code}): {detail}",
                              evidence={"engine_kind": "http", "http_status": exc.code, "message_excerpt": detail[:200]}) from exc
        except (OSError, http.client.HTTPException) as exc:
            if isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError):
                raise EngineError("timeout", f"엔진이 {timeout:.0f}초 안에 답하지 않았다",
                                  evidence={"engine_kind": "timeout", "timeout_sec": timeout}) from exc
            raise EngineError("network", f"엔진에 연결하지 못했다: {exc}", evidence={"engine_kind": "network"}) from exc

    def speak(
        self,
        text: str,
        timeout: float,
        speed: float = 1.0,
        *,
        options: dict | None = None,
        ref: tuple[Path, str] | None = None,
    ) -> bytes:
        """정해 둔 참조 음성과 설정으로 읽은 WAV. 소리가 없으면 실패로 친다.

        api_v2.py 요청 본문은 engines/gpt_sovits/adapter.py 의 build_payload 하나가 만든다.
        options 가 있으면 합성 설정 위에 엔진 옵션(검증된 스키마 값)을 올린다.
        ref 는 (참조 WAV, 대본) 쌍이다. 없으면 project 설정의 참조 음성을 쓴다.
        """
        audio, script = ref if ref is not None else reference(self.project)
        settings = dict(self.project.config["synthesis"])
        silence = settings.pop("silence_dbfs")
        merged = {**settings, "speed_factor": speed}
        if options:
            merged.update({key: value for key, value in options.items() if value is not None})
        wav = self._call("/tts", timeout, build_payload(text, (audio, script), merged))
        loudness = measure(wav)[1]
        if loudness < silence:
            raise EngineError(
                "audio", f"무음이 돌아왔다({loudness:.0f} dBFS)",
                code="SILENT_OUTPUT", evidence={"loudness_dbfs": round(loudness, 2), "threshold_dbfs": silence},
            )
        return wav


# --- GPU 를 나눠 쓰는 규칙 -----------------------------------------------------------------


def used_mib(project: Project) -> int:
    """지금 GPU 에 잡힌 메모리."""
    command = project.config["gpu"]["query"]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=30, check=True)
        return int(result.stdout.split()[0])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError) as exc:
        raise InputError(f"GPU 사용량을 읽지 못했다: {' '.join(command)} ({exc})") from exc


def wait_until_idle(project: Project, seconds: float) -> None:
    """GPU 메모리가 비기를 기다린다. 시간 안에 비지 않으면 NotNow."""
    if project.config["engine"]["device"] == "cpu":
        return
    limit = project.config["gpu"]["max_idle_mib"]
    deadline = time.monotonic() + seconds
    while (used := used_mib(project)) > limit:
        if time.monotonic() > deadline:
            raise NotNow(f"GPU 메모리 {used}MiB 를 누가 쓰고 있다(기준 {limit}MiB). 추론과 학습을 함께 돌리지 않는다.")
        time.sleep(1)


def take(project: Project, seconds: float = 0) -> None:
    """gpu 잠금을 잡은 뒤에 부른다. 강제로 끝난 프로세스가 남긴 엔진을 끄고 GPU 메모리가 비었는지 확인한다."""
    try:
        left = [Engine(project, port).evict() for port in project.config["engine"]["ports"]]
    except EngineError as exc:
        raise NotNow(str(exc)) from exc
    wait_until_idle(project, project.config["gpu"]["release_timeout_sec"] if any(left) else seconds)


@contextlib.contextmanager
def gpu(project: Project, pause: bool = False) -> Iterator[None]:
    """GPU 를 혼자 쓴다. 누가 쓰고 있으면 NotNow.

    pause=True 이면 게이트웨이에 비켜 달라고 한다. 게이트웨이는 하던 합성을 마치고 엔진을 내렸다가, 이 작업이
    끝나면 다시 올린다. 작업이 강제로 끝나도 잠금은 운영체제가 풀어 주므로 서비스가 멈춘 채 남지 않는다.
    """
    settings = project.config
    patience = settings["gateway"]["sync_budget_sec"] + 30 if pause else 0
    busy = "게이트웨이나 다른 작업이 GPU 를 쓰고 있다."
    if not pause:
        busy += " 게이트웨이라면 --pause-gateway 를 붙여 잠시 내리고 할 수 있다."
    with contextlib.ExitStack() as held:
        if pause:
            held.enter_context(Lock(project, "pause").hold(5, "다른 학습이나 평가가 이미 진행 중이다."))
        held.enter_context(Lock(project, "gpu").hold(patience, busy))
        take(project, settings["gpu"]["release_timeout_sec"] if pause else 0)
        yield


def pause_requested(project: Project) -> bool:
    """학습이나 평가가 GPU 를 비워 달라고 했는지."""
    lock = Lock(project, "pause")
    if lock.acquire():
        lock.release()
        return False
    return True
