#!/usr/bin/env python3
"""실패와 롤백을 처음부터 끝까지 한 번 겪어 보는 훈련. 예상과 다른 단계가 있으면 거기서 멈추고 1로 끝난다.

  python scripts/drill.py > docs/canary-drill.log

명령, 게이트웨이, 잠금, 레지스트리는 실제 코드를 따로 켠 프로세스로 돌린다. GPT-SoVITS 와 받아쓰기(Whisper)만
가짜(fakes.py)다. 그래서 순서와 안전장치는 확인할 수 있지만 음질, 속도, GPU 메모리는 알 수 없다. 임시 폴더에서
돌고 실제 data/ 와 models/ 는 건드리지 않는다. 컨테이너(Linux) 안에서 실행한다.
"""

from __future__ import annotations

import argparse
import contextlib
import http.client
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import edge
import registry
from engine import _listening
from fakes import BASE, SCRIPTS, make_sovits_root, voice_of, write
from fixtures import listening, make_project, make_voice
from generate_bad_examples import synth_voice, write_mono16_wav
from prepare_prompts import ensure_utf8_stdio

TOKEN = "drill-token-0123456789"
PROD, CANARY = "tts-primary.example", "tts-canary.example"
VOICES = {"base": 100, "mumbler": 110, "fading": 120}  # 학습한 모델은 201
INTRO = """실패와 롤백 훈련 기록

다시 만들기: python scripts/drill.py > docs/canary-drill.log
명령, 게이트웨이, 잠금, 레지스트리는 실제 코드이고 GPT-SoVITS 와 받아쓰기(Whisper)는 가짜다. 음질, 속도, GPU
메모리는 이 기록으로 알 수 없다. 모든 명령에 붙인 시험용 --root 와 --config 는 뺐다."""


class Unexpected(Exception):
    pass


class Drill:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.project = make_project(folder, gateway={"canary_timeout_sec": 1}, retrain={"min_new_items": 10})
        make_voice(self.project)
        write(folder / "stub/faster_whisper.py", f"import sys\nsys.path.insert(0, {str(SCRIPTS)!r})\nfrom fakes import FakeWhisper as WhisperModel\n")
        self.environment = {name: value for name, value in os.environ.items() if name not in edge.NEEDED} | {
            "PYTHONPATH": str(folder / "stub"),
            "PYTHONUNBUFFERED": "1",
            "TTS_GATEWAY_TOKEN": TOKEN,
            "TTS_PRIMARY_ORIGIN": f"https://{PROD}",
            "TTS_CANARY_ORIGIN": f"https://{CANARY}",
        }
        self.started: list[subprocess.Popen] = []
        self.steps = 0

    # --- 기록하고 확인하기 ---

    def say(self, text: str) -> None:
        for name, folder in (("korean-tts-kit", self.project.root), ("GPT-SoVITS", self.project.sovits_root)):
            text = text.replace(str(folder), name)
        print(text, flush=True)

    def step(self, title: str) -> None:
        self.steps += 1
        self.say(f"\n[{self.steps}] {title}")

    def expect(self, what: str, actual: object, expected: object) -> None:
        if actual != expected:
            raise Unexpected(f"{what}: {expected!r} 이어야 하는데 {actual!r} 이다")
        shown = ", ".join(map(str, actual)) if isinstance(actual, list) else actual
        self.say(f"확인  {what}: {shown}")

    # --- 실제 명령과 요청 ---

    def launch(self, script: str, *args: object, **options) -> subprocess.Popen:
        self.say(f"$ python scripts/{script} {' '.join(map(str, args))}".rstrip())
        place = ["--root", str(self.project.root), "--config", str(self.folder / "canary.json")]
        process = subprocess.Popen(
            [sys.executable, str(SCRIPTS / script), *place, *map(str, args)],
            env=self.environment, stderr=subprocess.STDOUT, text=True, encoding="utf-8", **options,
        )
        self.started.append(process)
        return process

    def finish(self, process: subprocess.Popen, code: int) -> None:
        out, _ = process.communicate(timeout=60)
        lines = [line for line in out.splitlines() if not re.match(r"\[\d+/\d+\] ", line)]
        for line in lines:
            self.say(f"  {line}".rstrip())
        if skipped := len(out.splitlines()) - len(lines):
            self.say(f"  (받아쓴 문장 {skipped}줄은 뺐다)")
        self.expect("종료 코드", process.returncode, code)

    def run(self, script: str, *args: object, code: int = 0) -> None:
        self.finish(self.launch(script, *args, stdout=subprocess.PIPE), code)

    def request(self, method: str, path: str, body: dict | None = None, host: str = PROD) -> tuple[int, dict, bytes]:
        connection = http.client.HTTPConnection("127.0.0.1", self.project.config["gateway"]["port"], timeout=30)
        with contextlib.closing(connection):
            headers = {"Host": host, "Authorization": f"Bearer {TOKEN}"}
            connection.request(method, path, json.dumps(body) if body else None, headers)
            response = connection.getresponse()
            return response.status, dict(response.headers), response.read()

    def answers(self, count: int, host: str = PROD) -> list[str]:
        """요청마다 답한 모델. 서버의 말만 믿지 않고 소리가 그 모델의 목소리인지도 본다."""
        found = []
        for _ in range(count):
            status, headers, wav = self.request("POST", "/tts", {"text": "안녕하세요."}, host)
            if status == 200 and voice_of(wav) != VOICES.get(headers["X-TTS-Model"], 201):
                raise Unexpected(f"{headers['X-TTS-Model']} 이라고 답했지만 목소리는 {voice_of(wav)} 번이다")
            found.append(headers["X-TTS-Model"] if status == 200 else f"HTTP {status}")
        return found

    def wait_for(self, status: str) -> None:
        """게이트웨이가 그 상태가 되기를 기다린다."""
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            with contextlib.suppress(OSError):
                if json.loads(self.request("GET", "/healthz")[2])["status"] == status:
                    return
            time.sleep(0.02)
        raise Unexpected(f"게이트웨이가 {status} 상태가 되지 않았다")

    def open_gateway(self) -> subprocess.Popen:
        with open(self.folder / "gateway.log", "a", encoding="utf-8") as log:
            gateway = self.launch("tts_gateway.py", stdout=log)
        self.wait_for("ok")
        return gateway

    def engines(self) -> int:
        """켜져 있는 엔진 수."""
        return sum(map(_listening, self.project.config["engine"]["ports"]))

    def close(self) -> None:
        """켜 둔 것을 모두 끈다."""
        for process in self.started:
            if process.poll() is None:
                process.terminate()
                process.wait(20)

    @property
    def state(self) -> dict:
        return registry.load_state(self.project)

    def models(self) -> list[str]:
        return [manifest["model_id"] for manifest in registry.manifests(self.project)]

    def weights(self, name: str, **behaviour) -> list[str]:
        """가짜 가중치로 모델을 등록할 때 쓰는 인자."""
        text = json.dumps({"voice": VOICES[name], **behaviour})
        gpt, sovits = (write(self.folder / "GPT-SoVITS" / f"{name}.{kind}", text) for kind in ("ckpt", "pth"))
        return [name, "--gpt", str(gpt), "--sovits", str(sovits)]


# --- 장면 ----------------------------------------------------------------------------------


def first_model(drill: Drill) -> subprocess.Popen:
    drill.step("사전학습 모델을 prod 로 등록하고 게이트웨이를 켠다")
    gpt, sovits = (drill.project.sovits_root / path for path in BASE)
    drill.run("promote.py", "register", "base", "--gpt", gpt, "--sovits", sovits, "--prod")
    gateway = drill.open_gateway()
    drill.expect("요청 3개에 답한 모델", drill.answers(3), ["base"] * 3)
    return gateway


def recordings(drill: Drill) -> None:
    drill.step("녹음을 검사해 통과한 것만 스냅샷으로 올린다")
    voice, inbox = synth_voice(16000, 3.5), drill.project.data / "inbox" / "batch1"
    rows = []
    for i in range(14):
        name = f"read_p{i:04d}_take01.wav"
        samples = [(i + 1) / 32768, *voice[1:]]
        write_mono16_wav(inbox / name, [s * 20 for s in samples] if i == 12 else samples, 16000)
        rows.append({
            "prompt_id": f"p{i:04d}", "audio": name, "text": f"{i} 번째로 읽는 문장입니다.", "speaker": "speaker1",
            "license": "CC-BY-NC-4.0" if i == 13 else "CC0-1.0", "status": "accepted", "accepted": True,
        })
    write(inbox / "recordings.jsonl", "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))
    drill.run("intake.py")


def failed_training(drill: Drill) -> None:
    drill.step("학습이 메모리 부족으로 실패해도 서비스는 그대로다")
    make_sovits_root(drill.project.sovits_root, s2_train="exit")
    before = drill.state
    drill.run("retrain_job.py", "--if-due", "--pause-gateway", code=1)
    drill.wait_for("ok")
    drill.expect("등록된 모델", drill.models(), ["base"])
    drill.expect("서빙 상태가 그대로인지", drill.state == before, True)
    drill.expect("요청 3개에 답한 모델", drill.answers(3), ["base"] * 3)

    drill.step("한 번 실패한 스냅샷을 예약 실행이 되풀이하지 않는다")
    drill.run("retrain_job.py", "--if-due", "--pause-gateway", code=3)
    make_sovits_root(drill.project.sovits_root)


def training(drill: Drill) -> str:
    bundle = next((drill.project.data / "approved").glob("dataset-v*")) / "pipeline_bundle.json"
    drill.step("서비스가 GPU 를 쓰고 있으면 학습하지 않는다")
    drill.run("retrain_job.py", "--bundle", bundle, code=3)

    drill.step("서비스를 잠시 내리고 학습한 뒤 자동 평가까지 한다")
    job = drill.launch("retrain_job.py", "--bundle", bundle, "--pause-gateway", stdout=subprocess.PIPE)
    drill.wait_for("paused")
    drill.expect("학습하는 동안 온 요청", drill.answers(1), ["HTTP 503"])
    drill.finish(job, 0)
    drill.wait_for("ok")
    drill.expect("학습이 끝난 뒤 요청 3개에 답한 모델", drill.answers(3), ["base"] * 3)
    trained = drill.models()[-1]
    drill.expect("새 모델의 상태", registry.load_manifest(drill.project, trained)["status"], "staging")
    return trained


def failed_gate(drill: Drill) -> None:
    drill.step("말을 흘리는 모델은 자동 평가에서 걸리고 청취 세트도 만들지 않는다")
    drill.run("promote.py", "register", *drill.weights("mumbler", mode="mumble"))
    drill.run("gate_check.py", "mumbler", "--pause-gateway", code=1)
    drill.expect("청취 세트 수", len(list(drill.project.data.glob("gates/*-mumbler/eval_manifest.json"))), 0)
    drill.run("promote.py", "canary", "mumbler", "--weight", "10", code=1)
    drill.wait_for("ok")


def canary(drill: Drill, trained: str) -> None:
    drill.step("자동 평가를 통과해도 사람이 승인하기 전에는 카나리까지만 나간다")
    drill.run("promote.py", "canary", trained, "--weight", "10")
    wait_until_loaded(drill, trained)
    drill.expect("라우터가 prod 로 보낸 요청 2개", drill.answers(2), ["base"] * 2)
    drill.expect("라우터가 카나리로 보낸 요청 2개", drill.answers(2, CANARY), [trained] * 2)
    drill.run("promote.py", "promote", trained, code=1)
    drill.run("promote.py", "canary", trained, "--weight", "50")
    drill.run("promote.py", "canary", trained, "--weight", "100", code=1)

    drill.step("카나리를 한 줄로 내린다. 라우터의 정책이 아직 낡았어도 prod 가 답한다")
    drill.run("promote.py", "rollback")
    drill.expect("라우터가 카나리로 보낸 요청 2개", drill.answers(2, CANARY), ["base"] * 2)


def promotion(drill: Drill, trained: str) -> None:
    drill.step("사람이 듣고 승인하면 승격한다")
    results = write(drill.project.data / "eval_results.json", json.dumps(listening(trained, "base")))
    drill.run("promote.py", "canary", trained, "--weight", "10")
    drill.run("promote.py", "approve", trained, "--results", results)
    drill.run("promote.py", "promote", trained)
    drill.expect("요청 3개에 답한 모델", drill.answers(3), [trained] * 3)

    drill.step("승격한 모델도 한 줄로 직전 prod 로 되돌린다")
    drill.run("promote.py", "rollback")
    drill.expect("요청 3개에 답한 모델", drill.answers(3), ["base"] * 3)


def failing_canary(drill: Drill) -> None:
    drill.step("평가는 통과했지만 서비스하다 고장 난 카나리는 prod 가 대신 답하다가 저절로 내려간다")
    healthy = 62  # 자동 평가에서 엔진 하나가 읽는 횟수. 그 뒤로 거절, 무음, 무응답이 이어진다
    drill.run("promote.py", "register", *drill.weights("fading", mode=["ok"] * healthy + ["error", "silent", "hang"]))
    drill.run("gate_check.py", "fading", "--pause-gateway")
    drill.wait_for("ok")
    drill.run("promote.py", "canary", "fading", "--weight", "10")
    wait_until_loaded(drill, "fading")
    drill.expect(f"처음 {healthy}개에 답한 모델", sorted(set(drill.answers(healthy, CANARY))), ["fading"])
    drill.expect("그다음 3개에 답한 모델", drill.answers(3, CANARY), ["base"] * 3)
    log = [json.loads(line) for line in drill.project.request_log.read_text(encoding="utf-8").splitlines()]
    drill.expect("카나리가 실패한 까닭", [entry["error"] for entry in log if entry["error"]], ["http", "audio", "timeout"])
    drill.expect("카나리 비중", drill.state["canary_weight"], 0)
    alarm = [line for line in (drill.folder / "gateway.log").read_text(encoding="utf-8").splitlines() if "경보" in line]
    drill.say(f"  게이트웨이  {alarm[-1]}")


def crash(drill: Drill, gateway: subprocess.Popen) -> None:
    drill.step("게이트웨이가 강제로 죽어도 다시 켜면 같은 상태로 이어진다")
    gateway.send_signal(signal.SIGKILL)
    gateway.wait()
    drill.expect("GPU 메모리를 쥔 채 남은 엔진", drill.engines(), 1)
    drill.open_gateway()
    drill.expect("요청 3개에 답한 모델", drill.answers(3), ["base"] * 3)

    drill.step("끄면 엔진을 남기지 않는다")
    drill.close()
    drill.expect("아직 켜져 있는 엔진", drill.engines(), 0)

    drill.step("남은 기록")
    drill.run("promote.py", "status")


def wait_until_loaded(drill: Drill, model_id: str) -> None:
    """카나리는 다 올라간 뒤부터 요청을 받는다. 그 전에는 prod 가 답한다."""
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        said = (drill.folder / "gateway.log").read_text(encoding="utf-8").splitlines()
        if any(line.endswith(f"올렸다: {model_id}") for line in said):
            return
        time.sleep(0.02)
    raise Unexpected(f"카나리가 엔진에 올라가지 않았다: {model_id}")


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args(argv)
    print(INTRO, flush=True)
    with tempfile.TemporaryDirectory() as folder:
        drill = Drill(Path(folder).resolve())
        try:
            gateway = first_model(drill)
            recordings(drill)
            failed_training(drill)
            trained = training(drill)
            failed_gate(drill)
            canary(drill, trained)
            promotion(drill, trained)
            failing_canary(drill)
            crash(drill, gateway)
        except (Unexpected, subprocess.TimeoutExpired) as exc:
            drill.say(f"예상과 다르다. {exc}")
            return 1
        finally:
            drill.close()
    print("\n모든 단계가 예상대로 끝났다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
