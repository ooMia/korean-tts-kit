#!/usr/bin/env python3
"""비교용 후보 엔진 워커. 학습하지 않고 참조 음성 하나로 읽는다(제로샷). 진짜 가중치와 GPU 로는 미검증이다.

  GET  /health        {"ok": 합성할 수 있는지, "detail": 아니면 그 이유}
  GET  /capabilities  화면이 그릴 정보와 옵션 스키마. 쓸 수 있는 참조 음성의 ID 가 여기에 나온다
  POST /synthesize    {"text", "style", "options": {"reference", "seed"}} → 16-bit PCM WAV

- 요청은 파일 경로를 줄 수 없다. 참조 음성은 스키마에 나온 ID(내용의 SHA-256 앞 12자)로만 고른다.
- 모델을 내려받지 않는다. 받아 둔 폴더의 가중치가 라이선스를 확인한 그 파일인지 해시로 대조한 뒤에 올린다.
- 읽을 글과 참조 음성의 대본은 로그에 남기지 않는다.

이 파일은 이미지에 혼자 들어가므로 저장소의 다른 모듈을 부르지 않는다. torch 와 모델 패키지는 Speaker 만 쓴다.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
import re
import sys
import tempfile
import threading
import time
import traceback
import unicodedata
import wave
from array import array
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, NamedTuple

# 모델 카드에서 Apache-2.0 을 확인한 리비전(5d83992436eae1d760afd27aff78a71d676296fc)의 가중치. 출처는 README.md 에 있다.
WEIGHTS = {
    "model.safetensors": "180b3b10eb1c9f1b4db7806d5475bae3071c0243c299d49926bab1da3b6946f6",
    "speech_tokenizer/model.safetensors": "836b7b357f5ea43e889936a3709af68dfe3751881acefe4ecf0dbd30ba571258",
}
MAX_BODY = 512 * 1024
MAX_TEXT = 200
MAX_SEED = 2**31 - 1
DEFAULT_SEED = 42
REFERENCE_SEC = (3, 10)  # 기본 워커와 같은 기준. 두 엔진이 같은 참조를 받아야 비교가 된다
FRAMES_PER_SEC = 12.5  # 모델이 소리 1초에 만드는 토큰 수
UNVERIFIED = "비교용 후보라 품질과 속도는 미검증이다"


class Refused(Exception):
    """요청을 들어줄 수 없다. status 가 4xx 면 부른 쪽, 5xx 면 워커의 문제다."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class Reference(NamedTuple):
    id: str
    audio: Path
    text: str


def current_reference(folder: Path) -> Reference:
    """지금 쓰는 참조 음성. 기본 워커처럼 ref.current.json 이 가리키는 파일을, 없으면 ref.wav 를 쓴다."""
    audio = folder / "ref.wav"
    try:
        name = json.loads((folder / "ref.current.json").read_text(encoding="utf-8"))["file"]
        if re.fullmatch(r"ref_[0-9a-f]{12}\.wav", name) and (folder / name).is_file():
            audio = folder / name
    except (OSError, ValueError, KeyError, TypeError):
        pass
    try:
        data = audio.read_bytes()
        text = audio.with_suffix(".txt").read_text(encoding="utf-8-sig").strip()
    except (OSError, ValueError):
        raise Refused(503, "참조 음성이나 그 대본이 없다. 녹음 화면에서 참조 음성을 먼저 저장한다") from None
    try:
        with wave.open(io.BytesIO(data), "rb") as wav:
            seconds, width = wav.getnframes() / wav.getframerate(), wav.getsampwidth()
    except (wave.Error, EOFError, ZeroDivisionError):
        seconds, width = 0.0, 0
    if not text or width != 2 or not REFERENCE_SEC[0] <= seconds <= REFERENCE_SEC[1]:
        raise Refused(503, "참조 음성은 대본이 있는 3–10초 16-bit PCM WAV 여야 한다")
    return Reference("ref-" + hashlib.sha256(data).hexdigest()[:12], audio, text)


def check_weights(folder: Path, expected: dict[str, str]) -> None:
    for name, digest in expected.items():
        try:
            found = hashlib.sha256()
            with open(folder / name, "rb") as file:
                while chunk := file.read(8 * 1024 * 1024):
                    found.update(chunk)
        except OSError:
            raise Refused(503, "모델 파일이 없다. 저절로 내려받지 않으므로 워커의 모델 폴더에 직접 받는다") from None
        if found.hexdigest() != digest:
            raise Refused(503, "받아 둔 모델이 라이선스를 확인한 버전과 다르거나 받다가 끊겼다. 정해 둔 버전으로 다시 받는다")


def frame_limit(text: str) -> int:
    """글 길이에 비해 이보다 길면 끝맺지 못하고 헤매는 것으로 본다. 한 글자에 0.5초, 여유 5초."""
    return int(FRAMES_PER_SEC * (5 + 0.5 * len(text)))


# 구개음화: 받침 ㄷ, ㅌ 뒤에 이·히·여 가 이어지면 모델이 글자대로 읽는 일이 있어 소리대로 적는다("굳이" → "구지").
# 자체 발음 변환이 있는 엔진에는 필요 없으므로 engines/korean_reading.py 가 아니라 여기에 둔다.
NOT_PALATALIZED = ("홑이", "밭이랑", "곧이어", "맏이모")
PALATAL_NEXT = {"이": False, "여": False, "였": False, "히": True, "혀": True, "혔": True}  # True 면 ㅊ
TAIL_SEC, FADE_SEC, CUT_DB = 0.25, 0.01, -30.0
SPEECH_END_DB = -45.0  # ㅅ, ㅎ 같은 약한 끝소리(-35 ~ -50dB)를 말소리로 보려고 잘림 판정보다 낮게 둔다
END_MARKS = (".", "!", "?", "…", "。")

# 꼬리말: 마지막 문장 끝이 필요한 만큼만 짧게 끝나는 일이 있어, 버릴 말을 붙여 문장 중간처럼 읽힌 뒤 잘라낸다.
SENTINEL = "  네."
SENTINEL_TRIES = 3  # 시드를 바꿔 가며 생성하는 횟수
RETRY_BUDGET_SEC = 40.0  # 이보다 오래 걸렸으면 더 해 보지 않는다. 부르는 쪽은 120초까지 기다린다
GAP_SEC, KEEP_SEC = 0.15, 0.25  # 잘라낼 수 있는 간격의 최소 길이, 말 뒤에 남기는 길이
SENTINEL_MAX_SEC, BLIP_SEC = 1.2, 0.1  # 간격 뒤 토막의 최대 길이, 끝의 잡음으로 보는 길이
REF_PAD_SEC = 0.5  # 참조 음성 뒤에 덧붙이는 무음. 꼬리말 앞 간격이 더 자주 생긴다


def palatalize(text: str) -> str:
    out = list(unicodedata.normalize("NFC", text))
    source = "".join(out)
    for i in range(len(out) - 1):
        code, following = ord(source[i]) - 0xAC00, source[i + 1]
        if not 0 <= code < 11172 or following not in PALATAL_NEXT or code % 28 not in (7, 25):  # 받침 ㄷ, ㅌ
            continue
        if any(source.startswith(word, i) for word in NOT_PALATALIZED):
            continue
        aspirated = code % 28 == 25 or PALATAL_NEXT[following]
        vowel_and_coda = (ord(following) - 0xAC00) % 588
        out[i] = chr(0xAC00 + code - code % 28)
        out[i + 1] = chr(0xAC00 + (14 if aspirated else 12) * 588 + vowel_and_coda)
    return "".join(out)


def spoken_form(text: str) -> str:
    """모델에 넘길 글. 끝맺는 부호가 없으면 마지막 음절 전에 생성이 끝나는 일이 있어 마침표를 붙인다."""
    spoken = palatalize(text).rstrip()
    return spoken if spoken.endswith(END_MARKS) else spoken + "."


def _frame_levels(samples: list[float], size: int) -> list[float]:
    return [math.sqrt(sum(v * v for v in samples[at:at + size]) / len(samples[at:at + size]))
            for at in range(0, len(samples), size)]


def ends_abruptly(samples: list[float], rate: int) -> bool:
    """마지막 10ms 에 아직 큰 소리가 있으면 파형이 중간에 잘린 것으로 본다.

    모델이 종료 토큰을 일찍 내 마지막 음절을 삼킨 출력은 끝이 조용하므로 여기서 걸리지 않는다.
    """
    size = max(1, int(rate * FADE_SEC))
    peak = max(_frame_levels(samples, size), default=0.0)
    return peak > 0 and _frame_levels(samples[-size:], size)[0] > peak * 10 ** (CUT_DB / 20)


def pad_tail(samples: list[float], rate: int) -> list[float]:
    """말끝 뒤 무음이 TAIL_SEC 보다 짧으면 채운다. 채울 때는 끝을 fade 한다."""
    size = max(1, int(rate * FADE_SEC))
    levels = _frame_levels(samples, size)
    floor = max(levels, default=0.0) * 10 ** (SPEECH_END_DB / 20)
    if floor <= 0:
        return list(samples)
    last = max(index for index, level in enumerate(levels) if level >= floor)
    quiet = len(samples) - min(len(samples), (last + 1) * size)
    missing = int(rate * TAIL_SEC) - quiet
    if missing <= 0:
        return list(samples)
    out, fade = list(samples), min(size, quiet)  # 말소리 구간은 건드리지 않는다
    for k in range(fade):
        out[len(out) - fade + k] *= 1 - (k + 1) / fade
    return out + [0.0] * missing


def trim_sentinel(samples: list[float], rate: int) -> list[float] | None:
    """꼬리말을 떼어 낸 소리. 깨끗한 간격이 없으면 어디서 자를지 알 수 없으므로 None."""
    size = max(1, int(rate * FADE_SEC))
    levels = _frame_levels(samples, size)
    floor = max(levels, default=0.0) * 10 ** (SPEECH_END_DB / 20)
    if not floor > 0:
        return None
    runs: list[list[int]] = []  # 소리가 이어지는 구간 [시작, 끝)
    for index, level in enumerate(levels):
        if level < floor:
            continue
        if runs and index - runs[-1][1] < round(GAP_SEC / FADE_SEC):
            runs[-1][1] = index + 1
        else:
            runs.append([index, index + 1])
    while len(runs) > 1 and runs[-1][1] - runs[-1][0] < round(BLIP_SEC / FADE_SEC):
        runs.pop()
    if len(runs) < 2 or runs[-1][1] - runs[-1][0] > round(SENTINEL_MAX_SEC / FADE_SEC):
        return None
    end, start = runs[-2][1], runs[-1][0]
    return samples[:min(start, end + round(KEEP_SEC / FADE_SEC)) * size]


def to_wav(samples: list[float], rate: int) -> bytes:
    if not math.isfinite(sum(samples)):
        raise ValueError("숫자가 아닌 샘플이 있다")
    pcm = array("h", (round(max(-1.0, min(1.0, value)) * 32767) for value in samples))
    if sys.byteorder == "big":
        pcm.byteswap()
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(pcm.tobytes())
    return out.getvalue()


class Speaker:
    """모델을 부르는 유일한 곳. qwen-tts 0.1.1 의 음성 복제 함수 두 개만 쓴다."""

    def __init__(self, folder: Path, device: str) -> None:
        import torch
        from qwen_tts import Qwen3TTSModel

        if device.startswith("cuda") and not torch.cuda.is_available():
            raise Refused(503, "GPU 를 찾지 못했다. Docker 가 NVIDIA GPU 를 쓸 수 있는지 확인한다")
        self.torch = torch
        self.model = Qwen3TTSModel.from_pretrained(
            str(folder), local_files_only=True, device_map=device, attn_implementation="sdpa",
            dtype=torch.bfloat16 if device.startswith("cuda") else torch.float32,
        )

    def prepare(self, reference: Reference) -> Any:
        with wave.open(str(reference.audio), "rb") as wav:
            params, data = wav.getparams(), wav.readframes(wav.getnframes())
        silence = bytes(int(params.framerate * REF_PAD_SEC) * params.nchannels * params.sampwidth)
        with tempfile.TemporaryDirectory() as folder:  # 원본 참조 음성은 건드리지 않는다
            padded = str(Path(folder) / "reference.wav")
            with wave.open(padded, "wb") as wav:
                wav.setparams(params)
                wav.writeframes(data + silence)
            return self.model.create_voice_clone_prompt(ref_audio=padded, ref_text=reference.text)

    def speak(self, text: str, voice: Any, seed: int, max_frames: int) -> tuple[list[float], int]:
        self.torch.manual_seed(seed)
        waves, rate = self.model.generate_voice_clone(
            text=text, language="Korean", voice_clone_prompt=voice, max_new_tokens=max_frames,
        )
        return waves[0].tolist(), rate

    def release(self) -> None:
        if self.torch.cuda.is_available():
            self.torch.cuda.empty_cache()


class Worker:
    def __init__(self, model_dir: Path, reference_dir: Path, *, device: str = "cuda:0",
                 weights: dict[str, str] | None = None, speaker: Any = Speaker) -> None:
        self.model_dir, self.reference_dir, self.device = model_dir, reference_dir, device
        self.weights = WEIGHTS if weights is None else weights
        self.make_speaker = speaker
        self.speaker: Any = None
        self.trouble = "모델을 올리는 중이다. 끝나면 합성할 수 있다"
        self.voice: tuple[str, Any] | None = None  # 마지막 참조 음성에서 뽑아 둔 것
        self.lock = threading.Lock()  # GPU 하나를 한 요청씩 쓴다

    def load(self) -> None:
        try:
            check_weights(self.model_dir, self.weights)
            self.speaker = self.make_speaker(self.model_dir, self.device)
        except Refused as exc:
            self.trouble = str(exc)
        except Exception as exc:  # noqa: BLE001 - 어떤 이유든 상태로 알리고 서버는 살려 둔다
            traceback.print_exc()
            self.trouble = OUT_OF_MEMORY if is_oom(exc) else "모델을 올리지 못했다. 이유는 워커의 로그에 있다"
        print(f"후보 워커: {self.health()['detail']}", flush=True)

    def health(self) -> dict[str, Any]:
        if self.speaker is None:
            return {"ok": False, "detail": self.trouble}
        try:
            current_reference(self.reference_dir)
        except Refused as exc:
            return {"ok": False, "detail": str(exc)}
        return {"ok": True, "detail": f"합성할 수 있다. {UNVERIFIED}"}

    def capabilities(self) -> dict[str, Any]:
        properties: dict[str, Any] = {
            "seed": {"type": "integer", "minimum": 0, "maximum": MAX_SEED, "default": DEFAULT_SEED,
                     "description": "같은 결과를 다시 만들기 위한 시드."},
        }
        try:
            reference = current_reference(self.reference_dir).id
        except Refused:
            pass
        else:
            properties["reference"] = {"type": "string", "enum": [reference], "default": reference,
                                       "description": "등록된 참조 음성의 ID. 파일 경로는 받지 않는다."}
        return {
            "display_name": "비교용 후보 B (미검증)",
            "description": "학습하지 않고 지금 참조 음성으로 읽는다. 기본 워커와 같은 문장으로 비교할 때만 쓴다.",
            "styles": [],
            "default_style": None,
            "formats": ["wav"],
            "inline_style_tags": False,
            "max_text_length": MAX_TEXT,
            "options_schema": {"type": "object", "additionalProperties": False, "properties": properties},
        }

    def synthesize(self, text: str, style: str, options: dict[str, Any]) -> bytes:
        seed = options.get("seed", DEFAULT_SEED)
        if len(text) > MAX_TEXT:
            raise Refused(413, f"글이 {len(text)}자다. {MAX_TEXT}자까지 받는다")
        if style:
            raise Refused(400, "이 후보는 말투(style)를 고를 수 없다")
        if unknown := options.keys() - {"seed", "reference"}:
            raise Refused(400, f"모르는 옵션이다: {', '.join(sorted(unknown))}")
        if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= MAX_SEED:
            raise Refused(400, f"seed 는 0부터 {MAX_SEED}까지의 정수다")
        if self.speaker is None:
            raise Refused(503, self.trouble)
        with self.lock:
            reference = current_reference(self.reference_dir)
            if options.get("reference", reference.id) != reference.id:
                raise Refused(400, "등록되지 않은 참조 음성이다. 참조를 바꿨으면 목록을 다시 읽는다")
            limit = frame_limit(text)  # 한도는 받은 글을 기준으로 한다
            try:
                if self.voice is None or self.voice[0] != reference.id:
                    self.voice = (reference.id, self.speaker.prepare(reference))
                samples, rate, trimmed = self._speak(spoken_form(text), seed, limit)
                wav = to_wav(pad_tail(samples, rate), rate)
            except Exception as exc:  # noqa: BLE001 - 어떤 실패든 5xx 로 답한다
                # 메시지에는 읽을 글이 섞일 수 있어 종류와 위치만 남긴다
                print(f"합성 실패: {type(exc).__name__}\n{''.join(traceback.format_tb(exc.__traceback__))}", file=sys.stderr, flush=True)
                oom = is_oom(exc)
                exc.__traceback__ = None  # 실패한 계산이 잡고 있던 GPU 메모리를 놓는다
                self.speaker.release()
                raise Refused(503 if oom else 500, OUT_OF_MEMORY if oom else "소리를 만들지 못했다. 이유는 워커의 로그에 있다") from None
        if trimmed:  # 끝을 잘라낸 소리라 아래의 두 검사는 해당하지 않는다
            return wav
        if round(len(samples) / rate * FRAMES_PER_SEC) >= limit - 1:  # 한도에 걸리면 한도보다 한 프레임 적게 나온다
            raise Refused(500, "글 길이에 비해 소리가 끝나지 않아 멈췄다. 잘린 소리는 돌려주지 않는다")
        if ends_abruptly(samples, rate):
            raise Refused(500, "소리가 말하는 중에 잘려 끝났다. 잘린 소리는 돌려주지 않는다. seed 를 바꿔 다시 만든다")
        return wav

    def _speak(self, spoken: str, seed: int, limit: int) -> tuple[list[float], int, bool]:
        """꼬리말을 붙여 읽고 떼어 낸다. 떼어 낼 수 없으면 꼬리말 없이 읽는다. 꼬리말이 남은 소리는 내보내지 않는다."""
        started = time.monotonic()
        for attempt in range(SENTINEL_TRIES):
            if attempt and time.monotonic() - started > RETRY_BUDGET_SEC:
                break
            samples, rate = self.speaker.speak(spoken + SENTINEL, self.voice[1], (seed + attempt) % (MAX_SEED + 1), limit)
            if round(len(samples) / rate * FRAMES_PER_SEC) < limit - 1 and (cut := trim_sentinel(samples, rate)):
                return cut, rate, True
        samples, rate = self.speaker.speak(spoken, self.voice[1], seed, limit)
        return samples, rate, False


OUT_OF_MEMORY = "GPU 메모리가 모자란다. 기본 워커와 GPU 를 쓰는 다른 프로그램을 멈추고 다시 켠다"


def is_oom(exc: BaseException) -> bool:
    return type(exc).__name__ == "OutOfMemoryError"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass  # 읽을 글이 로그에 남지 않게 한다

    def reply(self, status: int, body: dict | bytes) -> None:
        kind = "audio/wav" if isinstance(body, bytes) else "application/json; charset=utf-8"
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self.reply(200, self.server.worker.health())
        elif self.path == "/capabilities":
            self.reply(200, self.server.worker.capabilities())
        else:
            self.reply(404, {"error": "없는 주소다"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/synthesize":
            return self.reply(404, {"error": "없는 주소다"})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= MAX_BODY:
                raise ValueError
            body = json.loads(self.rfile.read(size))
            text, style, options = body["text"], body.get("style", ""), body.get("options", {})
            if not (isinstance(text, str) and text.strip() and isinstance(style, str) and isinstance(options, dict)):
                raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError):
            return self.reply(400, {"error": "본문은 text, style, options 를 담은 JSON 이어야 한다"})
        try:
            self.reply(200, self.server.worker.synthesize(text.strip(), style, options))
        except Refused as exc:
            self.reply(exc.status, {"error": str(exc)})


def make_server(host: str, port: int, worker: Worker) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    server.worker = worker
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="비교용 후보 엔진 워커(미검증)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8081)
    args = parser.parse_args()
    candidate = Worker(
        Path(os.environ.get("TTS_WORKER_MODEL_DIR") or "model"),
        Path(os.environ.get("TTS_WORKER_REFERENCE_DIR") or "reference"),
        device=os.environ.get("TTS_WORKER_DEVICE") or "cuda:0",
    )
    with make_server(args.host, args.port, candidate) as running:
        print("후보 워커가 켜졌다(미검증). 모델을 확인하고 올린다. 몇 분 걸릴 수 있다", flush=True)
        threading.Thread(target=candidate.load, daemon=True).start()  # 올리는 동안에도 /health 는 바로 답한다
        try:
            running.serve_forever()
        except KeyboardInterrupt:
            pass
