#!/usr/bin/env python3
"""테스트용 가짜 GPT-SoVITS. GPU 와 음성 모델 없이 scripts/ 를 끝까지 돌려 보기 위한 것이다.

- 가중치 파일에는 그 모델이 어떻게 행동할지가 JSON 으로 적혀 있다. 예: {"voice": 101, "mode": "silent"}
- 합성음의 첫 샘플 값은 voice 번호이고, 끝에는 "말한 글"을 담은 조각(chunk)이 붙는다. 그래서 테스트는
  서버의 말을 믿지 않고 소리 파일만 보고 어느 모델이 무슨 말을 했는지 안다.
- 실제 GPT-SoVITS 의 실패 방식을 따라 한다. 합성 중 예외가 나면 1초짜리 무음을 200 으로 돌려주고,
  1A 스크립트는 줄 하나가 실패해도 종료 코드 0 으로 끝난다.

GPT-SoVITS 폴더의 api_v2.py 와 학습 스크립트 자리에 이 파일을 부르는 한 줄짜리 파일을 놓고 쓴다.
"""

from __future__ import annotations

import argparse
import io
import json
import math
import os
import re
import socket
import struct
import sys
import threading
import time
import types
import wave
from array import array
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

SCRIPTS = Path(__file__).resolve().parent
RATE = 16000


# --- 합성음 --------------------------------------------------------------------------------


def make_wav(text: str, voice: int = 100, seconds: float | None = None, *, level: float = 1.0, clipped: bool = False,
             bright: bool = False) -> bytes:
    """말한 글과 목소리 번호가 들어 있는 200Hz 신호음. 앞뒤 0.25초는 무음이다. bright 는 고역(4kHz)도 섞는다."""
    cycle = array("h", (round(8000 * level * (math.sin(2 * math.pi * i / 80) + bright * 0.2 * math.sin(math.pi * i / 2))) for i in range(80)))
    if clipped:
        cycle = array("h", (32767 if i < 40 else -32768 for i in range(80)))
    total = round(RATE * (seconds if seconds is not None else 0.6 + 0.08 * len(text)))
    edge = array("h", bytes(2 * min(RATE // 4, total // 4)))
    body = total - 2 * len(edge)
    samples = edge + (cycle * (body // len(cycle) + 1))[:body] + edge
    if samples:
        samples[0] = voice
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(RATE)
        wav.writeframes(samples.tobytes())
    said = text.encode("utf-8")
    said += b"\0" * (len(said) % 2)
    data = out.getvalue() + b"said" + struct.pack("<I", len(said)) + said
    return data[:4] + struct.pack("<I", len(data) - 8) + data[8:]


def said(wav: bytes) -> str:
    """합성음이 실제로 말한 글."""
    at = wav.rfind(b"said")
    return wav[at + 8 :].rstrip(b"\0").decode("utf-8") if at >= 0 else ""


def voice_of(wav: bytes) -> int:
    """이 소리를 만든 모델의 목소리 번호."""
    with wave.open(io.BytesIO(wav), "rb") as f:
        return struct.unpack("<h", f.readframes(1))[0]


class FakeWhisper:
    """faster_whisper.WhisperModel 자리에 넣는다. 합성음에 적힌 글을 들은 말로 돌려준다."""

    def __init__(self, *_args, **_kwargs) -> None: ...

    def transcribe(self, path: str, **_kwargs):
        return [types.SimpleNamespace(text=said(Path(path).read_bytes()))], None


# --- api_v2.py -----------------------------------------------------------------------------


class FakeEngine(HTTPServer):
    """api_v2.py 처럼 요청을 한 번에 하나만 처리한다. 하나가 멈추면 뒤 요청도 모두 기다린다."""

    allow_reuse_address = True

    def __init__(self, port: int = 0, weights: dict[str, str] | None = None) -> None:
        super().__init__(("127.0.0.1", port), FakeEngineHandler, bind_and_activate=False)
        self.models: dict[str, dict] = {}
        self.spoken = 0
        self.requests: list[dict] = []
        for kind, path in (weights or {}).items():
            self.load(kind, path)
        # 실제 서버처럼 모델을 다 올린 뒤에야 포트를 연다
        self.server_bind()
        self.server_activate()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"

    def load(self, kind: str, path: str) -> None:
        self.models[kind] = json.loads(Path(path).read_text(encoding="utf-8"))
        time.sleep(self.models[kind].get("load_sec", 0))

    def start(self) -> "FakeEngine":
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        return self

    def close(self) -> None:
        self.shutdown()
        self.server_close()

    def handle_error(self, request, client_address) -> None:
        """기다리다 끊은 손님은 정상적인 시험 상황이므로 오류를 찍지 않는다."""


class FakeEngineHandler(BaseHTTPRequestHandler):
    server: FakeEngine

    def reply(self, status: int, body: bytes, kind: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        url = urlparse(self.path)
        if url.path == "/control":  # 실제 서버는 답하지 않고 자신을 끝낸다
            return threading.Thread(target=self.server.shutdown).start()
        kind = {"/set_gpt_weights": "gpt", "/set_sovits_weights": "sovits"}.get(url.path)
        if kind is None:
            return self.reply(404, b"{}")
        try:
            self.server.load(kind, parse_qs(url.query)["weights_path"][0])
        except (OSError, KeyError, ValueError) as exc:
            return self.reply(400, json.dumps({"message": f"change {kind} weight failed", "Exception": str(exc)}).encode())
        self.reply(200, b'{"message": "success"}')

    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(request)
        gpt, sovits = self.server.models["gpt"], self.server.models["sovits"]
        mode = gpt.get("style") or sovits.get("mode", "ok")  # style 은 말투만 다른 쌍을 흉내 낼 때 쓴다
        if isinstance(mode, list):
            mode = mode[self.server.spoken % len(mode)]
        self.server.spoken += 1
        time.sleep(sovits.get("speak_sec", 0))
        text = request["text"]
        # 두 가중치의 짝이 어긋나면 목소리 번호가 -1 이 된다.
        voice = sovits["voice"] if gpt["voice"] == sovits["voice"] else -1
        if mode == "hang":
            time.sleep(600)
        if mode == "error" or not Path(request["ref_audio_path"]).is_file():
            return self.reply(400, b'{"message": "tts failed", "Exception": "boom"}')
        if mode == "silent":
            return self.reply(200, make_wav("", 0, 1.0, level=0.0), "audio/wav")
        if mode == "empty":
            return self.reply(200, b"", "audio/wav")
        if mode == "mumble":
            text = re.sub(r"[가-힣]", lambda m: "" if m.start() % 4 == 0 else m[0], text)
        if mode == "repeat":  # 말투 모델이 과하게 배웠을 때처럼 같은 말을 되풀이한다
            text += text
        self.reply(200, make_wav(text, voice, level=sovits.get("level", 1.0), clipped=mode == "clipped", bright=mode == "bright"), "audio/wav")

    def log_message(self, *_args) -> None: ...


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run_api() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("-a")
    parser.add_argument("-p", type=int)
    parser.add_argument("-c", type=Path)
    args = parser.parse_args()
    # 실제 서버의 설정은 YAML 이다. JSON 은 YAML 이기도 하므로 우리가 쓴 파일은 그대로 읽힌다.
    custom = json.loads(args.c.read_text(encoding="utf-8"))["custom"]
    FakeEngine(args.p, {"gpt": custom["t2s_weights_path"], "sovits": custom["vits_weights_path"]}).serve_forever()


# --- 1A·1B 학습 스크립트 -------------------------------------------------------------------

PREPARE = ("1-get-text.py", "2-get-hubert-wav32k.py", "2-get-sv.py", "3-get-semantic.py")
S1_TEMPLATE = """train:
  seed: 1234
  epochs: 20
  batch_size: 8
  save_every_n_epoch: 1
  precision: 16-mixed
data:
  max_sec: 54
  pad_val: 1024 # same with EOS in model
"""
S2_TEMPLATE = {"train": {"seed": 1234, "epochs": 100, "batch_size": 32, "fp16_run": True}, "data": {}, "model": {}}


def make_sovits_root(root: Path, **failures: str) -> Path:
    """가짜 GPT-SoVITS 폴더. failures 로 스크립트마다 어떻게 실패할지 정한다. 예: s2_train="exit"."""
    base = root / "GPT_SoVITS"
    call = "import sys; sys.path.insert(0, {!r}); import fakes; fakes.{}".format(str(SCRIPTS), "{}")
    for name in PREPARE:
        write(base / "prepare_datasets" / name, call.format("run_prepare(__file__)"))
    for name in ("s1_train.py", "s2_train.py", "s2_train_v3_lora.py"):
        write(base / name, call.format("run_train(__file__)"))
    write(root / "api_v2.py", call.format("run_api()"))
    write(base / "configs/s1longer-v2.yaml", S1_TEMPLATE)
    write(base / "configs/s2v2ProPlus.json", json.dumps(S2_TEMPLATE))
    write(base / "configs/s2.json", json.dumps(S2_TEMPLATE))
    models = base / "pretrained_models"
    write(models / "s1v3.ckpt", json.dumps({"voice": 100}))
    write(models / "v2Pro/s2Gv2ProPlus.pth", json.dumps({"voice": 100}))
    write(models / "v2Pro/s2Dv2ProPlus.pth", "D")
    write(models / "sv/pretrained_eres2netv2w24s4ep4.ckpt", "sv")
    # v5 diffusion 사전 학습 모델(gsv-v5-pretrained): s2Gv5dev · s2Gv5turbo · vocoder.pth
    write(models / "gsv-v5-pretrained/s2Gv5turbo.pth", json.dumps({"voice": 120}))
    write(models / "gsv-v5-pretrained/s2Gv5dev.pth", json.dumps({"voice": 121}))
    write(models / "gsv-v5-pretrained/vocoder.pth", "V")
    for name in ("chinese-roberta-wwm-ext-large", "chinese-hubert-base"):
        write(models / name / "config.json", "{}")
    write(root / "failures.json", json.dumps(failures))
    return root


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def failure_of(script: str) -> str:
    return json.loads(Path("failures.json").read_text(encoding="utf-8")).get(re.sub(r"\W", "_", Path(script).stem), "")


def run_prepare(script: str) -> None:
    name, failure = Path(script).name, failure_of(script)
    if failure == "exit":
        sys.exit(1)
    out = Path(os.environ["opt_dir"])
    rows = [line.split("|") for line in Path(os.environ["inp_text"]).read_text(encoding="utf-8").splitlines()]
    names = [os.path.basename(row[0]) for row in rows]
    if failure == "drop":  # 한 줄이 실패해도 메시지만 찍고 정상 종료한다
        print("Traceback: boom", names.pop())
    if name == PREPARE[0]:
        write(out / "2-name2text-0.txt", "\n".join(f"{n}\tphones\tword2ph\ttext" for n in names) + "\n")
    elif name == PREPARE[3]:
        write(out / "6-name2semantic-0.tsv", "\n".join(f"{n}\t1 2 3" for n in names))
    else:
        folders = {PREPARE[1]: (("4-cnhubert", ".pt"), ("5-wav32k", "")), PREPARE[2]: (("7-sv_cn", ".pt"),)}[name]
        for folder, suffix in folders:
            for n in names:
                write(out / folder / (n + suffix), "x")


def run_train(script: str) -> None:
    failure = failure_of(script)
    if failure == "exit":
        sys.exit("CUDA out of memory")
    if failure == "hang":
        write(Path("hanging.pid"), str(os.getpid()))
        time.sleep(600)
    if failure == "unsaved":  # 저장에 실패해도 메시지만 찍고 정상 종료한다
        return print("Traceback: No space left on device")
    config_path = Path(sys.argv[-1])

    def save(folder: str, name: str, epochs: int, interval: int) -> None:
        """interval 의 배수마다, 그리고 마지막 에포크에 저장한다. 실제 학습기는 마지막도 배수일 때만 저장한다."""
        for epoch in range(1, epochs + 1):
            if epoch == epochs or epoch % interval == 0:
                behaviour = {"mode": failure or "ok"}
                if failure == "overfit":  # 절반을 넘긴 에포크부터 같은 말을 되풀이한다
                    behaviour = {"mode": "ok", **({"style": "repeat"} if 2 * epoch > epochs else {})}
                text = json.dumps({"voice": 201, "epoch": epoch, **behaviour})
                write(Path(folder) / name.format(epoch=epoch, step=30 * epoch), text)

    if Path(script).name in ("s2_train.py", "s2_train_v3_lora.py"):
        config = json.loads(config_path.read_text(encoding="utf-8"))
        train = config["train"]
        lora = Path(script).name == "s2_train_v3_lora.py"
        suffix = f"_l{train.get('lora_rank', 32)}" if lora else ""
        save(config["save_weight_dir"], config["name"] + "_e{epoch}_s{step}" + suffix + ".pth", train["epochs"], train["save_every_epoch"])
    else:
        text = config_path.read_text(encoding="utf-8")
        value = lambda key: json.loads(re.search(rf"^\s*{key}: (.+)$", text, re.M)[1])  # noqa: E731
        save(value("half_weights_save_dir"), value("exp_name") + "-e{epoch}.ckpt", value("epochs"), value("save_every_n_epoch"))


BASE = ("GPT_SoVITS/pretrained_models/s1v3.ckpt", "GPT_SoVITS/pretrained_models/v2Pro/s2Gv2ProPlus.pth")
