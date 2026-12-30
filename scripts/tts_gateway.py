#!/usr/bin/env python3
"""합성 엔진 앞에 두는 서버. 요청을 prod 와 카나리로 나누고, 카나리가 실패하면 prod 가 대신 답한다.

사용 예 (컨테이너 안에서 켠다. 컨테이너 밖에서 부르려면 --host 0.0.0.0):
  TTS_GATEWAY_TOKEN=16자이상의토큰 python scripts/tts_gateway.py --host 0.0.0.0

  POST /v1/audio/speech    OpenAI 형식. input, response_format(mp3 기본, wav), speed 만 쓰고 나머지는 무시한다
  POST /tts                {"text": "…", "media_type": "wav", "speed_factor": 1.0}. 참조 음성은 바꿀 수 없다
  POST /jobs               긴 글. /v1/audio/speech 와 같은 본문을 보내면 id 를 바로 돌려준다
  GET  /jobs/<id>          queued, running, done, failed
  GET  /jobs/<id>/audio    다 됐으면 소리, 아직이면 409
  GET  /healthz            토큰 없이 본다. 지금 상태로 답할 준비가 됐으면 200
  --studio 를 붙이면 같은 포트에서 녹음·학습·평가 화면(/), 심화 워크벤치(/workbench/), 임베드 컨트롤러
  (GET /api/engines · /api/engines/health, POST /v1/synthesize)도 연다. 주소는 studio_api.py 에 있다

- 무엇을 서비스할지는 models/serving.json 만 보고 정하고 요청마다 새로 읽는다. 그래서 승격과 롤백이 바로 적용된다.
- prod 와 다음에 필요한 모델(카나리, 없으면 직전 prod)을 엔진 두 개에 미리 올려 둔다.
- 카나리가 연속으로 실패하면(기준 gateway.max_consecutive_failures) 비중을 0 으로 내리고 models/events.jsonl 과
  화면에 알린다. 다시 올리는 것은 사람이 promote.py 로 한다.
- 학습이나 평가가 GPU 를 비워 달라고 하면(--pause-gateway) 하던 합성을 마치고 엔진을 내렸다가, 끝나면 다시 올린다.
  그동안은 503 으로 답하고, 맡겨 둔 잡은 끝난 뒤에 이어서 한다.

종료 코드: 0 사람이 끔, 2 입력 문제, 3 이미 켜져 있음
"""

from __future__ import annotations

import argparse
import contextlib
import hmac
import io
import json
import os
import queue
import random
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import traceback
import wave
from collections import Counter
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlsplit

import edge
import registry
import studio_api
from controller import app as controller_app
from engine import Engine, EngineError, pause_requested, reference, take
from registry import InputError, Lock, NotNow, Project, Rejected

RETRY_SEC = 10  # 올리지 못한 모델을 다시 올려 보는 간격
KEPT_JOBS = 10  # 결과를 남겨 두는 끝난 잡의 수
MAX_BODY = 64 * 1024
READ_LIMIT = 1024 * 1024  # 이보다 긴 본문은 읽다 말고 끊는다
CONTENT_TYPES = {"wav": "audio/wav", "mp3": "audio/mpeg"}


class Refused(Exception):
    """요청을 들어줄 수 없다. status 는 HTTP 상태 코드다."""

    def __init__(
        self, status: int, message: str, retry_after: int | None = None, code: str | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after
        self.code = code or studio_api.ERROR_CODES.get(status, "error")


# --- 요청과 소리 ---------------------------------------------------------------------------


class Speech(NamedTuple):
    """검사를 마친 요청."""

    text: str
    format: str
    speed: float


def parse(body: bytes, path: str, max_chars: int) -> Speech:
    try:
        fields = json.loads(body)
    except ValueError as exc:
        raise Refused(400, "본문이 JSON 이 아니다.") from exc
    if not isinstance(fields, dict):
        raise Refused(400, "본문은 JSON 객체여야 한다.")
    if path == "/tts":
        if unknown := fields.keys() - {"text", "media_type", "speed_factor"}:
            raise Refused(400, f"쓸 수 없는 항목이다: {', '.join(sorted(unknown))}. text, media_type, speed_factor 만 받는다.")
        text, kind, speed = fields.get("text"), fields.get("media_type", "wav"), fields.get("speed_factor", 1.0)
    else:
        if fields.get("stream_format", "audio") != "audio":
            raise Refused(400, "stream_format 은 audio 만 된다.")
        text, kind, speed = fields.get("input"), fields.get("response_format", "mp3"), fields.get("speed", 1.0)
    if not isinstance(text, str) or not re.search(r"[^\W_]", text):
        raise Refused(400, "읽을 글이 없다.")
    if len(text) > max_chars:
        hint = "" if path == "/jobs" else " 긴 글은 /jobs 로 보낸다."
        raise Refused(413, f"글이 {len(text)}자다. 여기서는 {max_chars}자까지 된다.{hint}")
    if not isinstance(kind, str) or kind not in CONTENT_TYPES:
        raise Refused(400, "소리 형식은 wav 와 mp3 만 된다.")
    if kind == "mp3" and not shutil.which("ffmpeg"):
        raise Refused(501, "이 서버에는 ffmpeg 가 없어 mp3 를 만들지 못한다. wav 로 요청한다.")
    if not isinstance(speed, (int, float)) or not 0.25 <= speed <= 4.0:
        raise Refused(400, "속도는 0.25 부터 4.0 까지다.")
    return Speech(text, kind, float(speed))


def split(text: str, limit: int) -> list[str]:
    """limit 자 이하로 나눈다. 문장 끝에서, 없으면 빈칸에서 자른다. 읽을 글자가 없는 조각은 버린다."""
    pieces, rest = [], text.strip()
    while len(rest) > limit:
        cut = limit
        for end in (r"[.!?…]+[\"'”’)]*(?=\s)|\n", r"\s"):
            if ends := [match.end() for match in re.finditer(end, rest[:limit])]:
                cut = ends[-1]
                break
        pieces.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    return [piece for piece in [*pieces, rest] if re.search(r"[^\W_]", piece)]


def join(wavs: list[bytes]) -> bytes:
    if len(wavs) == 1:
        return wavs[0]
    joined = io.BytesIO()
    with wave.open(joined, "wb") as out:
        for i, data in enumerate(wavs):
            with wave.open(io.BytesIO(data), "rb") as part:
                if i == 0:
                    out.setparams(part.getparams())
                out.writeframes(part.readframes(part.getnframes()))
    return joined.getvalue()


def encode(wav: bytes, kind: str) -> bytes:
    if kind == "wav":
        return wav
    command = ["ffmpeg", "-v", "error", "-i", "pipe:0", "-f", "mp3", "-b:a", "128k", "pipe:1"]
    return subprocess.run(command, input=wav, stdout=subprocess.PIPE, check=True, timeout=60).stdout


# --- 어느 모델이 답할지 --------------------------------------------------------------------


def active(state: dict) -> list[str]:
    """지금 요청을 받는 모델. prod 가 먼저다."""
    models = [state["prod"]]
    if state["canary"] and state["force_target"] != "primary" and (state["canary_weight"] or state["force_target"]):
        models.append(state["canary"])
    return models


def choose(state: dict, host: str) -> str:
    """이 요청에 답할 모델. 라우터가 고른 주소보다 이 PC 의 상태가 먼저다."""
    prod, *canary = active(state)
    if not canary:
        return prod
    if state["force_target"]:
        return canary[0]
    chosen = {urlsplit(os.environ.get(name, "")).hostname: model for name, model in (
        ("TTS_PRIMARY_ORIGIN", prod), ("TTS_CANARY_ORIGIN", canary[0]),
    )}
    if host and host in chosen:
        return chosen[host]
    return canary[0] if random.random() * 100 < state["canary_weight"] else prod


class Job:
    def __init__(self, speech: Speech, host: str) -> None:
        self.id = secrets.token_urlsafe(12)
        self.speech = speech
        self.host = host
        self.status = "queued"
        self.model_id = ""


class Gateway:
    """엔진을 돌보고 요청에 답한다."""

    def __init__(self, project: Project, studio: studio_api.Studio | None = None) -> None:
        self.project = project
        self.studio = studio
        self.settings = project.config["gateway"]
        self.engines = [Engine(project, port) for port in project.config["engine"]["ports"]]
        self.last_state = dict(registry.NOTHING_SERVED)
        self.folder = project.data / "gateway" / "jobs"
        self.awake = threading.Event()  # GPU 를 쓰는 동안 켜져 있다
        self.stopping = threading.Event()
        self.gpu = Lock(project, "gpu")
        self.waited_for = ""
        self.retry_at: dict[tuple[str, bool], float] = {}  # (모델, 지금 요청을 받는지)
        self.failures: Counter[str] = Counter()  # 카나리의 연속 실패
        self.counting = threading.Lock()
        self.slots = threading.BoundedSemaphore(self.settings["max_requests"])
        self.line: queue.Queue[Job] = queue.Queue(self.settings["max_requests"])
        self.jobs: dict[str, Job] = {}
        # 9880 에 임베드되는 컨트롤러(/api/engines · /v1/synthesize). --studio 일 때만 만든다.
        self.controller = self._make_controller() if studio is not None else None

    def _make_controller(self):
        """controller/ 의 HTTP 껍데기 없는 핵심을 같은 프로세스·같은 토큰·같은 엔진 풀에 붙인다."""
        from controller.app import Controller
        from engines.registry import build_registry

        engines = build_registry(
            refs_dir=self.project.data / "eval",
            default_style="ref",
            gateway_synthesize=self.synthesize_engine,
            gateway_status=self.status_summary,
        )
        controller = Controller(engines, gateway_status=self.status_summary)
        if self.studio is not None:
            self.studio.controller = controller
        return controller

    def status_summary(self) -> dict:
        """게이트웨이 상태: ok(합성 가능) | loading(모델 올리는 중) | paused(학습·평가로 쉼)."""
        state = self.state()
        status = "paused"
        if self.awake.is_set():
            status = "ok" if state["prod"] and self._loaded(state["prod"]) else "loading"
        return {"status": status, "revision": state["revision"], "prod": state["prod"]}

    # --- 켜고 끄기 ---

    def check(self) -> None:
        """켤 준비가 됐는지. 아니면 InputError."""
        if not self.studio:  # 통합 화면에서는 참조 음성도 켠 뒤에 녹음한다
            reference(self.project)
        if not self.state()["prod"]:
            raise InputError("서비스할 모델이 없다. 먼저 promote.py register base --model-profile standard --prod 로 등록한다.")

    def start(self, host: str) -> None:
        self.check()
        self._clear_jobs()  # 강제로 꺼졌을 때 남은 소리
        self.folder.mkdir(parents=True)
        try:
            self._take_gpu()
        except NotNow as exc:
            self._waiting(str(exc))
        try:
            self.server = ThreadingHTTPServer((host, self.settings["port"]), Handler)
        except OSError as exc:
            self.gpu.release()
            raise InputError(f"{self.settings['port']} 포트를 열지 못했다. 다른 프로그램이 쓰고 있는지 본다: {exc}") from exc
        self.server.gateway = self
        self.listener, self.supervisor, worker = (
            threading.Thread(target=run, daemon=True) for run in (self.server.serve_forever, self._supervise, self._work)
        )
        for thread in (self.listener, self.supervisor, worker):
            thread.start()

    def wait(self) -> None:
        while self.listener.is_alive():
            self.listener.join(1)

    def close(self) -> None:
        """켜는 중이거나 합성 중이어도 바로 끝낸다. 엔진을 하나도 남기지 않는다."""
        if self.studio:
            self.studio.close()
        self.stopping.set()
        self.awake.clear()  # 이제부터는 아무도 엔진을 새로 켜지 않는다
        self.server.shutdown()
        self.server.server_close()
        while self.supervisor.is_alive():
            for speaker in self.engines:
                speaker.stop()
            self.supervisor.join(0.2)
        for speaker in self.engines:
            while not speaker.lock.acquire(timeout=0.2):
                speaker.stop()
            speaker.stop()
            speaker.lock.release()
        self.gpu.release()
        self._clear_jobs()

    def _clear_jobs(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)

    # --- 상태 ---

    def state(self) -> dict:
        with contextlib.suppress(OSError, ValueError):
            state = registry.load_state(self.project)
            if state["prod"]:  # 파일이 없어지거나 깨지면 마지막으로 읽은 상태로 계속한다
                self.last_state = state
        return self.last_state

    def wanted(self, state: dict) -> list[str]:
        """미리 올려 둘 모델. 엔진이 하나뿐이면 prod 만이다."""
        models = [*active(state), state["previous_prod"]]
        return [model for model in models if model][: len(self.engines)]

    def health(self) -> tuple[int, dict]:
        info = self.status_summary()
        return 200 if info["status"] == "ok" else 503, {"status": info["status"], "revision": info["revision"]}

    def _loaded(self, model_id: str) -> bool:
        weights = self.project.weights(model_id)
        return any(speaker.has(weights) for speaker in self.engines)

    def _place(self, state: dict, model_id: str) -> Engine:
        """이 모델이 올라가 있는 엔진. 없으면 올려도 되는, 곧 필요한 모델이 없는 엔진."""
        weights = self.project.weights(model_id)
        keep = [self.project.weights(model) for model in self.wanted(state)]
        return next(
            (speaker for speaker in self.engines if speaker.has(weights)),
            next((speaker for speaker in self.engines if not any(map(speaker.has, keep))), self.engines[-1]),
        )

    # --- 엔진 돌보기 ---

    def _supervise(self) -> None:
        while not self.stopping.wait(0.2):
            try:
                if pause_requested(self.project):
                    if self.awake.is_set():
                        self._rest()
                    continue
                if not self.awake.is_set():
                    self._take_gpu()
                self._prepare()
            except registry.Stop as exc:
                self._waiting(str(exc))
                self.stopping.wait(1)
            except Exception:  # 여기서 멈추면 죽은 엔진을 다시 켤 사람이 없다
                traceback.print_exc()
                self.stopping.wait(RETRY_SEC)

    def _take_gpu(self) -> None:
        """GPU 를 맡는다. 다른 작업이 쓰고 있으면 NotNow."""
        if not self.gpu.acquire():
            raise NotNow("학습이나 평가가 GPU 를 쓰고 있다. 끝나기를 기다린다.")
        try:
            take(self.project)
        except BaseException:
            self.gpu.release()
            raise
        self.waited_for = ""
        self.retry_at.clear()
        self.awake.set()
        print("GPU 를 쓰기 시작한다.", flush=True)

    def _waiting(self, reason: str) -> None:
        if reason != self.waited_for:
            print(reason, flush=True)
        self.waited_for = reason

    def _rest(self) -> None:
        print("학습이나 평가가 GPU 를 비워 달라고 했다. 하던 합성을 마치고 쉰다.", flush=True)
        self.awake.clear()
        for speaker in self.engines:
            with speaker.lock:
                speaker.stop()
        self.gpu.release()

    def _prepare(self) -> None:
        """필요한 모델을 올려 둔다. 그래야 승격과 롤백이 엔진을 고르는 일로 끝난다."""
        state = self.state()
        for model_id in self.wanted(state):
            serving = model_id in active(state)
            if self._loaded(model_id) or time.monotonic() < self.retry_at.get((model_id, serving), 0):
                continue
            speaker = self._place(state, model_id)
            if not speaker.lock.acquire(blocking=False):
                continue
            try:
                speaker.ensure(self.project.weights(model_id))
                print(f"엔진 {speaker.port} 에 올렸다: {model_id}", flush=True)
            except EngineError as exc:
                if self.stopping.is_set():
                    return
                print(f"엔진에 올리지 못했다: {model_id}. {exc}", file=sys.stderr, flush=True)
                # 직전 prod 는 미리 올려 두는 것뿐이라 메모리가 모자랄 때 계속 시도하지 않는다
                self.retry_at[model_id, serving] = time.monotonic() + (RETRY_SEC if serving else float("inf"))
                if model_id == state["canary"]:
                    self._canary_failed(model_id, exc)
            finally:
                speaker.lock.release()

    # --- 답하기 ---

    def read(self, texts: list[str], speed: float, host: str, deadline: float | None = None) -> tuple[bytes, str]:
        """(WAV, 답한 모델). 처음부터 끝까지 한 모델이 읽는다. 카나리가 실패하면 prod 가 처음부터 다시 읽는다.

        deadline 이 없으면 잡이다. 잡은 GPU 를 비워 준 동안 기다렸다가 이어서 한다.
        """
        state = self.state()
        model_id, failure = choose(state, host), None
        if model_id != state["prod"] and (len(self.engines) == 1 or self._loaded(model_id)):
            try:
                wav = join([self._read_piece(model_id, text, speed, deadline) for text in texts])
                self.failures[model_id] = 0
                return wav, model_id
            except EngineError as exc:
                failure = exc
                if exc.kind in ("timeout", "network"):
                    self._canary_failed(model_id, exc)
        while True:
            prod = self.state()["prod"]
            try:
                wav = join([self._read_piece(prod, text, speed, deadline) for text in texts])
            except EngineError as exc:
                if exc.kind != "withdrawn":
                    raise
                continue  # 읽는 동안 prod 가 바뀌었다
            if failure and failure.kind in ("http", "audio"):  # prod 는 읽은 글이므로 글이 아니라 카나리의 문제다
                self._canary_failed(model_id, failure)
            return wav, prod

    def _read_piece(self, model_id: str, text: str, speed: float, deadline: float | None) -> bytes:
        while True:
            if deadline is None:
                self.awake.wait()
            elif not self.awake.is_set():
                raise Refused(503, "학습이나 평가를 하느라 잠시 쉰다. /jobs 에 맡겨 두면 끝난 뒤에 한다.", retry_after=60)
            state = self.state()
            if model_id not in active(state):
                raise EngineError("withdrawn", f"이제 서비스하지 않는 모델이다: {model_id}")
            limit = self.settings["sync_budget_sec" if model_id == state["prod"] else "canary_timeout_sec"]
            patience = -1 if deadline is None else max(0.0, min(limit, deadline - time.monotonic()))
            speaker = self._place(state, model_id)
            if not speaker.lock.acquire(timeout=patience):
                raise EngineError("busy", "앞선 요청이 끝나지 않았다")
            try:
                if self.awake.is_set():  # 기다리는 동안 GPU 를 비워 줬으면 엔진을 다시 켜지 않는다
                    return self._speak(speaker, model_id, text, speed, limit, deadline)
            finally:
                speaker.lock.release()

    def _speak(
        self, speaker: Engine, model_id: str, text: str, speed: float, limit: float, deadline: float | None
    ) -> bytes:
        started, left, error = time.monotonic(), limit, None
        try:
            speaker.ensure(self.project.weights(model_id))
            started = time.monotonic()  # 가중치를 올린 시간은 모델의 느림이 아니다
            if deadline is not None:
                left = min(limit, deadline - started)
            return speaker.speak(text, max(0.1, left), speed)
        except EngineError as exc:
            if exc.kind == "timeout" and left < 0.9 * limit:  # 앞선 요청을 기다리느라 시간이 모자랐을 뿐이다
                exc.kind = "busy"
            elif exc.kind in ("timeout", "network"):  # 시작한 합성은 취소할 수 없으므로 엔진을 새로 켠다
                speaker.stop()
            error = exc.kind
            raise
        finally:
            self._log_request(model_id, started, error, len(text))

    def _log_request(self, model_id: str, started: float, error: str | None, chars: int) -> None:
        line = {
            "at": registry.now(), "model": model_id, "ok": error is None, "error": error,
            "elapsed_sec": round(time.monotonic() - started, 3), "chars": chars,
        }
        self.project.request_log.parent.mkdir(parents=True, exist_ok=True)
        with open(self.project.request_log, "a", encoding="utf-8") as log:
            log.write(json.dumps(line) + "\n")

    def synthesize_engine(self, text: str, style: str, options: dict) -> bytes:
        """9880 임베드 컨트롤러의 gpt_sovits 엔진(GatewayGSVEngine)이 부르는 함수.

        같은 게이트웨이 엔진 풀(Engine.ensure) · 엔진 잠금 · pause 규칙 · GPU 잠금을 그대로 쓴다.
        게이트웨이가 쉬는 중이면 kind="paused"(503) 를, 엔진 장애는 EngineError kind 를 올린다.
        """
        from engines.base import EngineUpstreamError
        from engines.gpt_sovits.adapter import resolve_reference

        if self.stopping.is_set():
            raise EngineUpstreamError("unavailable", "게이트웨이가 꺼지는 중이다.")
        if not self.awake.is_set() or pause_requested(self.project):
            raise EngineUpstreamError("paused", "학습이나 평가를 하느라 잠시 합성을 쉽니다. 끝나면 다시 쓸 수 있다.")
        state = self.state()
        model_id = state["prod"]
        if not model_id:
            raise EngineUpstreamError("unavailable", "서비스할 모델이 없다.")
        ref = resolve_reference(self.project.data / "eval", style or "ref")
        budget = self.settings["sync_budget_sec"]
        deadline = time.monotonic() + budget
        speaker = self._place(state, model_id)
        if not speaker.lock.acquire(timeout=min(budget, 10.0)):
            raise EngineUpstreamError("timeout", "앞선 요청이 끝나지 않았다")
        error, spoken_at = None, time.monotonic()
        try:
            if not self.awake.is_set() or pause_requested(self.project):
                raise EngineUpstreamError("paused", "학습이나 평가를 하느라 잠시 합성을 쉽니다. 끝나면 다시 쓸 수 있다.")
            speaker.ensure(self.project.weights(model_id))
            spoken_at = time.monotonic()
            return speaker.speak(text, max(0.1, min(budget, deadline - spoken_at)), options=options, ref=ref)
        except EngineError as exc:
            if exc.kind in ("timeout", "network"):
                speaker.stop()
            error = exc.kind
            raise EngineUpstreamError(exc.kind, str(exc)) from exc
        except EngineUpstreamError as exc:
            error = exc.kind
            raise
        finally:
            speaker.lock.release()
            self._log_request(model_id, spoken_at, error, len(text))

    def _canary_failed(self, model_id: str, exc: EngineError) -> None:
        """연속으로 실패한 카나리를 내리고 알린다."""

        def stop(state: dict) -> dict:
            if model_id not in active(state)[1:]:
                raise Rejected("그 사이에 이미 내려갔다.")
            return {"canary_weight": 0, "force_target": None}

        if self.stopping.is_set():  # 서버를 끄느라 생긴 실패다
            return
        limit = self.settings["max_consecutive_failures"]
        with self.counting:
            self.failures[model_id] += 1
            if self.failures[model_id] < limit:
                return
            reason = f"연속 {limit}번 실패했다. 마지막 이유: {exc}"
            try:
                state = registry.change_state(self.project, "canary_stopped", stop, model_id=model_id, reason=reason)
            except NotNow as busy:  # 세던 수를 남겨 두어 다음 실패 때 다시 내린다
                return print(f"경보: 카나리를 내리지 못했다({model_id}). {busy}", file=sys.stderr, flush=True)
            except Rejected:
                state = None
            self.failures[model_id] = 0
        if state:
            print(f"경보: 카나리를 내리고 모든 요청을 prod 로 보낸다({model_id}). {reason}", file=sys.stderr, flush=True)
            threading.Thread(target=self._tell_edge, args=(state,), daemon=True).start()

    def _tell_edge(self, state: dict) -> None:
        if message := edge.push(state):
            print(message, file=sys.stderr, flush=True)

    # --- 잡 ---

    def submit(self, speech: Speech, host: str) -> Job:
        job = Job(speech, host)
        self.jobs[job.id] = job
        try:
            self.line.put_nowait(job)
        except queue.Full:
            del self.jobs[job.id]
            raise Refused(429, "맡아 둔 잡이 많다. 잠시 뒤에 다시 보낸다.", retry_after=30) from None
        return job

    def audio_of(self, job: Job) -> Path:
        return self.folder / job.id

    def _work(self) -> None:
        while True:
            job = self.line.get()
            job.status = "running"
            try:
                texts = split(job.speech.text, self.settings["sync_max_chars"])
                wav, job.model_id = self.read(texts, job.speech.speed, job.host)
                self.audio_of(job).write_bytes(encode(wav, job.speech.format))
                job.status = "done"
            except Exception as exc:  # 잡 하나가 실패해도 다음 잡은 계속한다
                job.status = "failed"
                print(f"잡이 실패했다({job.id}): {exc}", file=sys.stderr, flush=True)
            finished = [other for other in list(self.jobs.values()) if other.status in ("done", "failed")]
            for old in finished[:-KEPT_JOBS]:
                del self.jobs[old.id]
                self.audio_of(old).unlink(missing_ok=True)


# --- HTTP ----------------------------------------------------------------------------------


class Handler(BaseHTTPRequestHandler):
    timeout = 30  # 요청을 보내다 멈춘 손님을 기다리는 시간

    @property
    def gateway(self) -> Gateway:
        return self.server.gateway

    @property
    def host(self) -> str:
        """Host 헤더를 소문자 hostname 으로 정규화한다.

        L6: [::1]:9880 · [::1] · ::1 · LOCALHOST:9880 을 모두 같은 주소로 본다.
        """
        raw = (self.headers.get("Host") or "").strip()
        if not raw:
            return ""
        try:
            found = urlsplit("//" + raw).hostname
        except ValueError:
            found = None
        if found:
            return found.lower()
        return raw.strip("[]").split("]", 1)[0].lower()

    def do_GET(self) -> None:
        if urlsplit(self.path).path == "/healthz":
            return self._send(*self.gateway.health())
        if not self._studio("GET"):
            self._answer(self._show_job)

    def do_POST(self) -> None:
        if not self._studio("POST"):
            self._answer(self._make_speech)

    def _check_token(self) -> None:
        given = self.headers.get("Authorization", "").encode("utf-8", errors="replace")
        if not hmac.compare_digest(given, b"Bearer " + os.environ["TTS_GATEWAY_TOKEN"].encode()):
            raise Refused(401, "Authorization: Bearer 토큰이 맞지 않는다.")

    def _studio(self, method: str) -> bool:
        """통합 화면의 요청이면 답하고 True. 이 PC 의 주소로 오지 않은 요청은 없는 주소로 친다."""
        studio, parts = self.gateway.studio, urlsplit(self.path)
        path = parts.path
        if not studio or self.host not in studio_api.LOOPBACK:
            return False
        if any(self.headers.get(name) for name in studio_api.VIA_PROXY_HEADERS):
            return False  # 터널·프록시를 거친 요청은 Host 를 바꿔 보내도 화면을 열지 않는다
        length = self.headers.get("Content-Length", "0")
        self.unread = int(length) if length.isdecimal() else 0
        engine_route = path in ("/api/engines", "/api/engines/health", "/v1/synthesize")
        try:
            reply = studio_api.page(path) if method == "GET" else None
            if reply:
                self._send(200, reply.body, {"Content-Type": reply.kind, "Cache-Control": "no-store"})
                return True
            if not path.startswith("/api/") and not engine_route:
                return False
            self._check_token()
            if engine_route:
                self._controller(method, path)
                return True
            reply = studio.answer(method, path, self.headers, self._read_upload, parts.query)
            self._send(200, reply.body, {"Content-Type": reply.kind, "Cache-Control": "no-store"})
        except controller_app.RequestError as exc:
            self.rfile.read(min(self.unread, studio_api.MAX_AUDIO))
            error = {"code": exc.code, "message": exc.message}
            if exc.details:
                error["details"] = exc.details
            self._send(exc.status, {"error": error}, exc.headers)
        except (Refused, studio_api.Problem) as exc:
            self.rfile.read(min(self.unread, studio_api.MAX_AUDIO))  # 읽지 않고 끊으면 손님이 답을 받지 못할 수 있다
            error = {"code": getattr(exc, "code", None) or "error", "message": str(exc)}
            details = getattr(exc, "details", None)
            if details:
                error["details"] = details
            if issues := getattr(exc, "issues", None):
                error["issues"] = issues
            self._send(exc.status, {"error": error})
        except Exception:
            traceback.print_exc()
            self._send(500, {"error": {"code": "internal_error", "message": "요청을 처리하지 못했다. 컨테이너의 출력을 확인한다."}})
        return True

    def _controller(self, method: str, path: str) -> None:
        """controller/ 핵심(GET /api/engines · /api/engines/health, POST /v1/synthesize)을 그대로 부른다."""
        controller = self.gateway.controller
        if method != "POST":
            status, payload, extra = controller_app.core_get(controller, path)
            self._send(status, payload, {"Cache-Control": "no-store", **extra})
            return
        if path != "/v1/synthesize":
            controller_app.core_post(controller, path, b"")  # 405/404 를 만든다(본문을 읽기 전에)
        body = self._read_upload(controller_app.MAX_BODY_BYTES)
        status, wav, kind, extra = controller_app.core_post(controller, path, body)
        self._send(status, wav, {"Content-Type": kind, "Cache-Control": "no-store", **extra})

    def _read_upload(self, limit: int) -> bytes:
        length = self.headers.get("Content-Length", "")
        if not length.isdecimal():
            raise Refused(411, "본문의 길이가 필요하다.")
        if int(length) > limit:
            size = f"{limit // 1024 // 1024}MB" if limit >= 1024 * 1024 else f"{limit // 1024}KB"
            raise Refused(413, f"본문이 {size} 를 넘는다.")
        self.unread = 0
        return self.rfile.read(int(length))

    def _answer(self, action: Callable[[str, bytes], None]) -> None:
        try:
            body = self._read_body()  # 거절하더라도 먼저 읽는다. 읽지 않고 끊으면 손님이 답을 받지 못할 수 있다
            self._check_token()
            action(urlsplit(self.path).path, body)
        except Refused as exc:
            extra = {"Retry-After": str(exc.retry_after)} if exc.retry_after else {}
            self._send(exc.status, {"error": {"message": str(exc)}}, extra)
        except Exception as exc:
            # 그냥 끊거나 502–504 로 답하면 라우터가 같은 요청을 한 번 더 보낸다
            print(f"답하지 못했다: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            self._send(500, {"error": {"message": "소리를 만들지 못했다."}})

    def _make_speech(self, path: str, body: bytes) -> None:
        gateway, settings = self.gateway, self.gateway.settings
        if path not in ("/tts", "/v1/audio/speech", "/jobs"):
            raise Refused(404, "없는 주소다.")
        # Legacy routes select model weights outside the reviewed engine catalog.
        if controller_app.commercial_only():
            raise Refused(403, "상업 모드에서는 승인된 엔진을 /v1/synthesize 로 지정한다.")
        if gateway.studio:
            try:
                reference(gateway.project)
            except InputError as exc:
                raise Refused(409, "참조 음성이 아직 없다. 통합 화면에서 먼저 녹음한다.") from exc
        if path == "/jobs":
            job = gateway.submit(parse(body, path, settings["job_max_chars"]), self.host)
            return self._send(202, {"id": job.id, "status": job.status})
        speech = parse(body, path, settings["sync_max_chars"])
        if not gateway.slots.acquire(blocking=False):
            raise Refused(429, "요청이 많다. 잠시 뒤에 다시 보낸다.", retry_after=5)
        try:
            deadline = time.monotonic() + settings["sync_budget_sec"]
            wav, model_id = gateway.read([speech.text], speech.speed, self.host, deadline)
        except EngineError as exc:
            if exc.kind != "busy":
                raise
            raise Refused(429, "앞선 요청이 많아 제때 읽지 못했다. 잠시 뒤에 다시 보낸다.", retry_after=5) from exc
        finally:
            gateway.slots.release()
        self._send_audio(encode(wav, speech.format), speech.format, model_id)

    def _show_job(self, path: str, _body: bytes) -> None:
        match = re.fullmatch(r"/jobs/([\w-]+)(/audio)?", path)
        job = self.gateway.jobs.get(match[1]) if match else None
        if not job:
            raise Refused(404, "없는 주소이거나 지워진 잡이다. 끝난 잡은 최근 것만 남기고, 서버를 다시 켜면 모두 사라진다.")
        if not match[2]:
            return self._send(200, {"id": job.id, "status": job.status})
        if job.status == "failed":
            raise Refused(500, "이 잡은 실패했다.")
        if job.status != "done":
            raise Refused(409, "아직 만들고 있다.", retry_after=5)
        self._send_audio(self.gateway.audio_of(job).read_bytes(), job.speech.format, job.model_id)

    def _read_body(self) -> bytes:
        body = b""
        try:
            for part in self._parts():
                body += part
                if len(body) >= READ_LIMIT:
                    break
        except ValueError as exc:
            raise Refused(400, "본문의 길이를 읽을 수 없다.") from exc
        if len(body) > MAX_BODY:
            raise Refused(413, f"본문이 {MAX_BODY // 1024}KB 를 넘는다.")
        return body

    def _parts(self) -> Iterator[bytes]:
        if self.headers.get("Transfer-Encoding", "").lower() != "chunked":
            yield self.rfile.read(min(int(self.headers.get("Content-Length") or 0), READ_LIMIT))
            return
        while size := int(self.rfile.readline(32).split(b";")[0], 16):
            yield self.rfile.read(min(size, READ_LIMIT))
            self.rfile.readline(8)
        while self.rfile.readline(1024).strip():  # 본문 뒤에 붙은 헤더
            pass

    def _send_audio(self, audio: bytes, kind: str, model_id: str) -> None:
        self._send(200, audio, {"Content-Type": CONTENT_TYPES[kind], "X-TTS-Model": model_id})

    def _send(self, status: int, body: dict | bytes, headers: dict[str, str] | None = None) -> None:
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        with contextlib.suppress(OSError):  # 기다리다 끊은 손님
            self.send_response(status)
            for name, value in {"Content-Type": "application/json; charset=utf-8", **(headers or {})}.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            shutil.copyfileobj(io.BytesIO(data), self.wfile)  # 나눠 써야 큰 소리를 천천히 받는 손님을 끊지 않는다

    def log_message(self, *_args) -> None:
        """주소와 글을 남기지 않는다. 요청 기록은 data/gateway/requests.jsonl 에 있다."""


def serve(project: Project, args: argparse.Namespace) -> None:
    if len(os.environ.get("TTS_GATEWAY_TOKEN", "")) < 16:
        raise InputError("환경 변수 TTS_GATEWAY_TOKEN 에 16자 이상의 토큰을 넣는다. 토큰이 없으면 누구나 내 목소리를 쓸 수 있다.")
    gateway = Gateway(project, studio_api.Studio(project) if args.studio else None)
    gateway.check()
    address = f"http://{args.host}:{gateway.settings['port']}"
    if args.dry_run:
        models = ", ".join(gateway.wanted(gateway.state()))
        return print(f"주소  {address}\n모델  {models} (엔진 {len(gateway.engines)}개)")
    with Lock(project, "gateway").hold(0, "게이트웨이가 이미 켜져 있다."), contextlib.suppress(KeyboardInterrupt):
        gateway.start(args.host)
        try:
            print(f"{address} 에서 기다린다. 끄려면 Ctrl+C", flush=True)
            gateway.wait()
        finally:
            gateway.close()


def main(argv: list[str] | None = None) -> int:
    parser = registry.make_parser(__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="기다릴 주소 (기본 127.0.0.1, 컨테이너 안에서는 0.0.0.0)")
    parser.add_argument("--studio", action="store_true", help="녹음·학습·평가 화면도 같은 포트에서 연다")
    return registry.run(serve, parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
