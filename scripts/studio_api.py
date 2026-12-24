#!/usr/bin/env python3
"""통합 화면이 부르는 API. 녹음을 받아 제자리에 저장하고, 학습·평가·승격 명령을 대신 실행한다.

tts_gateway.py --studio 가 같은 포트에서 함께 연다. 혼자 실행하지는 않는다.

  GET  /                                통합 화면. /recorder/ 와 /eval/ 은 기존 화면에 연결 스크립트를 붙인 것이다
  GET  /api/studio                      무엇이 준비됐고, 무엇이 돌고 있고, 어떤 모델이 있는지
  GET  /api/prompts/<ref|eval|train>    읽을 문장과 이미 저장한 문장
  POST /api/recordings/<종류>/<번호>     WAV 본문을 저장한다. 같은 문장을 다시 보내면 새 녹음이 대신한다
  POST /api/train                       검사(intake.py)와 학습·자동 평가(retrain_job.py)
  POST /api/stop                        돌고 있는 작업을 멈춘다
  GET  /api/listening/<모델>            청취 평가 세트의 매니페스트와 소리 목록
  POST /api/models/<모델>/evaluate      자동 평가만 다시 한다(gate_check.py)
  POST /api/models/<모델>/approve       eval-ui 결과로 승인한다
  POST /api/models/<모델>/promote       승인된 모델을 서비스에 쓴다
  POST /api/rollback                    직전 모델로 되돌린다

- 이 PC 의 주소(localhost)로 온 요청에만 답한다. 터널로 게이트웨이를 밖에 열어도 녹음과 학습은 열리지 않는다.
- 명령은 정해진 것만 실행하고, 요청에서 온 글을 명령에 넣지 않는다. 모델 이름은 형식과 등록 여부를 확인한다.
- 학습이 지키는 규칙(품질, 누수, 자동 평가, 사람의 승인)은 기존 스크립트가 그대로 검사한다.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple
from urllib.parse import unquote

import engine
import promote
import registry
from eval_tts import DEFAULT_SENTENCES, load_sentences, match_wavs
from prepare_prompts import is_rejected_take, load_records, wav_info, write_atomic
from quality_gate_cli import analyze_wav
from registry import ROOT, SCRIPTS, Project, Stop

LOOPBACK = ("localhost", "127.0.0.1", "[::1]")
# 터널·프록시를 거친 요청에 붙는 헤더. 터널이 Host 를 localhost 로 바꿔 보내더라도 통합 화면은 열지 않는다.
VIA_PROXY_HEADERS = ("CF-Connecting-IP", "CF-Ray", "X-Forwarded-For", "Forwarded")
PAGES = {
    "/": ("studio/app.html", None),
    "/recorder/": ("recorder/recorder/index.html", "connect-recorder.js"),
    "/eval/": ("eval-ui/index.html", "connect-eval.js"),
}
SHARED = {f"/studio/{name}": f"studio/{name}" for name in ("session.js", "connect-recorder.js", "connect-eval.js")}
REFERENCE = {
    "prompt_id": "ref",
    "text": "안녕하세요. 오늘은 조용한 방에서 평소 말하는 속도로 또박또박 글을 읽고 있습니다.",
}
SPEAKER = "speaker1"  # canary.json 의 intake.speaker 와 같아야 학습에 들어간다
MIN_TRAIN = 10  # 이보다 적으면 검증용을 떼고 남는 것이 너무 적다
MAX_AUDIO = 16 * 1024 * 1024
MAX_JSON = 4 * 1024 * 1024
LOG_LINES = 40


class Problem(Exception):
    """요청을 들어줄 수 없다. status 는 HTTP 상태 코드다."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class Reply(NamedTuple):
    body: dict | bytes
    kind: str = "application/json; charset=utf-8"


def page(path: str) -> Reply | None:
    """토큰 없이 주는 화면 파일. 비밀은 들어 있지 않다."""
    if path == "/favicon.ico":  # 브라우저가 토큰 없이 묻는다. 401 을 주면 콘솔에 실패가 남는다
        return Reply(b"", "image/x-icon")
    if path in SHARED:
        return Reply((ROOT / SHARED[path]).read_bytes(), "text/javascript; charset=utf-8")
    if path not in PAGES:
        return None
    file, script = PAGES[path]
    html = (ROOT / file).read_text(encoding="utf-8")
    if script:
        tags = "".join(f'<script src="/studio/{name}"></script>\n' for name in ("session.js", script))
        before, _, after = html.rpartition("</body>")
        html = f"{before}{tags}</body>{after}"
    return Reply(html.encode(), "text/html; charset=utf-8")


class Work:
    """차례로 실행하는 명령 묶음. 한 번에 하나만 돈다."""

    def __init__(self, kind: str, commands: list[list[str]], log: Path) -> None:
        self.kind, self.commands, self.log = kind, commands, log
        self.started_at = registry.now()
        self.code: int | None = None
        self.stopped = False
        self.process: subprocess.Popen | None = None
        self.changing = threading.Lock()
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_bytes(b"")
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self) -> None:
        code = 1
        try:
            for command in self.commands:
                with open(self.log, "ab") as output, self.changing:
                    if self.stopped:
                        return
                    self.process = subprocess.Popen(
                        command, stdin=subprocess.DEVNULL, stdout=output, stderr=output, start_new_session=True,
                        env={**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1"},
                    )
                code = self.process.wait()
                if code:
                    return
        finally:
            self.code = code

    def stop(self, seconds: float = 30) -> None:
        """종료 신호를 보낸다. 받은 스크립트가 학습기와 엔진을 내리고 끝난다."""
        with self.changing:
            self.stopped = True
            process = self.process
            if process and process.poll() is None:
                process.terminate()
        self.thread.join(seconds)
        if self.thread.is_alive() and process:
            engine.kill_tree(process)

    def report(self) -> dict:
        lines = self.log.read_text(encoding="utf-8", errors="replace").splitlines()
        return {
            "kind": self.kind, "running": self.code is None, "code": self.code, "stopped": self.stopped,
            "started_at": self.started_at, "lines": lines[-LOG_LINES:],
        }


class Studio:
    def __init__(self, project: Project) -> None:
        self.project = project
        self.inbox = project.data / "inbox" / "studio"
        self.voice = {key: project.root / path for key, path in project.config["voice"].items()}
        self.work: Work | None = None
        self.busy = threading.Lock()  # 작업을 시작하거나 녹음을 저장하는 동안

    def close(self) -> None:
        if self.running:
            self.work.stop()

    @property
    def running(self) -> bool:
        return self.work is not None and self.work.code is None

    # --- 길 찾기 ---

    def answer(self, method: str, path: str, headers, read: Callable[[int], bytes]) -> Reply:
        routes = (
            ("GET", r"/api/studio", lambda: Reply(self.status())),
            ("GET", r"/api/prompts/(ref|eval|train)", lambda kind: Reply(self.prompts(kind))),
            ("POST", r"/api/recordings/(ref|eval|train)/([\w.-]+)",
             lambda kind, number: Reply(self.record(kind, number, headers.get("X-Prompt-Text", ""), read(MAX_AUDIO)))),
            ("POST", r"/api/recordings/(train|eval)/([\w.-]+)/adopt/(\d+)",
             lambda kind, number, take: Reply(self.adopt(kind, number, int(take)))),
            ("GET", r"/api/takes/(train|eval)/([\w.-]+)/(\d+)\.wav",
             lambda kind, number, take: self.take_audio(kind, number, int(take))),
            ("POST", r"/api/train", lambda: Reply(self.train())),
            ("POST", r"/api/stop", lambda: Reply(self.stop())),
            ("GET", r"/api/listening/([\w.-]+)", lambda model: Reply(self.listening(model))),
            ("GET", r"/api/listening/([\w.-]+)/([\w.-]+)/([\w-]+)\.wav", self.sound),
            ("POST", r"/api/models/([\w.-]+)/evaluate", lambda model: Reply(self.evaluate(model))),
            ("POST", r"/api/models/([\w.-]+)/approve", lambda model: Reply(self.approve(model, read(MAX_JSON)))),
            ("POST", r"/api/models/([\w.-]+)/promote", lambda model: Reply(self.promote(model))),
            ("POST", r"/api/rollback", lambda: Reply({"message": self._promote("rollback")})),
        )
        found = [(verb, match, action) for verb, pattern, action in routes if (match := re.fullmatch(pattern, path))]
        for verb, match, action in found:
            if verb == method:
                try:
                    return action(*match.groups())
                except Stop as exc:
                    raise Problem(409, str(exc)) from exc
        raise Problem(405 if found else 404, "이 주소에서는 할 수 없는 요청이다." if found else "없는 주소다.")

    # --- 문장과 녹음 ---

    def _sentences(self, kind: str) -> dict[str, dict]:
        if kind == "ref":
            return {REFERENCE["prompt_id"]: REFERENCE}
        if kind == "eval":
            return load_sentences(DEFAULT_SENTENCES)
        path = self.project.data / "prompts" / "prompts.jsonl"
        if not path.is_file():
            raise Problem(409, f"학습용 대본이 없다: {path}")
        return {row["prompt_id"]: row for row in load_records(path)}

    def _rows(self) -> list[dict]:
        path = self.inbox / "recordings.jsonl"
        lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
        return [json.loads(line) for line in lines]

    def _recorded(self, kind: str) -> list[str]:
        if kind == "ref":
            try:
                engine.reference(self.project)
            except Stop:
                return []
            return [REFERENCE["prompt_id"]]
        if kind == "eval":
            ids = list(load_sentences(DEFAULT_SENTENCES))
            found = match_wavs(self.voice["human"], ids)
            return [number for number in ids if number in found]
        return [row["prompt_id"] for row in self._rows() if not is_rejected_take(row)]

    def prompts(self, kind: str) -> dict:
        keep = ("prompt_id", "text", "license", "check")
        rows = [{key: row[key] for key in keep if row.get(key)} for row in self._sentences(kind).values()]
        reply = {"kind": kind, "prompts": rows, "recorded": self._recorded(kind)}
        if kind in ("eval", "train"):
            reply["takes"] = self._takes(kind)  # 문장마다 저장된 take 와 반영된 한 개
        return reply

    def _takes(self, kind: str) -> dict[str, list[dict]]:
        """문장마다 저장된 녹음(take) 목록. accepted 가 지금 데이터에 반영되는 한 개다."""
        if kind == "train":
            out: dict[str, list[dict]] = {}
            for row in self._rows():
                number = row.get("prompt_id")
                if not number:
                    continue
                out.setdefault(number, []).append({
                    "take": int(row.get("take") or 1),
                    "filename": row.get("filename") or row.get("audio") or "",
                    "accepted": not is_rejected_take(row),
                    "created_at": row.get("created_at") or "",
                    "duration_sec": row.get("duration_sec"),
                })
            for items in out.values():
                items.sort(key=lambda item: item["take"])
            return out
        if kind == "eval":
            ids = list(load_sentences(DEFAULT_SENTENCES))
            adopted = self._adopted_eval()
            out = {}
            for number, wavs in match_wavs(self.voice["human"], ids).items():
                chosen = next((wav for wav in wavs if wav.name == adopted.get(number)), wavs[-1])
                used: set[int] = set()
                items = []
                for wav in wavs:
                    found = re.search(r"_take(\d+)\.wav$", wav.name)
                    take = int(found.group(1)) if found else None
                    if take is None or take in used:
                        take = max(used, default=0) + 1
                    used.add(take)
                    items.append({"take": take, "filename": wav.name, "accepted": wav == chosen, "created_at": "", "duration_sec": None})
                out[number] = sorted(items, key=lambda item: item["take"])
            return out
        return {}

    def _adopted_eval(self) -> dict[str, str]:
        path = self.voice["human"] / "adopted.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return {str(key): str(value) for key, value in data.items()} if isinstance(data, dict) else {}

    def _save_adopted_eval(self, adopted: dict[str, str]) -> None:
        write_atomic(self.voice["human"] / "adopted.json", json.dumps(adopted, ensure_ascii=False, indent=1) + "\n")

    def record(self, kind: str, number: str, shown: str, wav: bytes) -> dict:
        prompt = self._sentences(kind).get(number)
        if not prompt:
            raise Problem(404, f"없는 문장이다: {number}")
        if unquote(shown) != prompt["text"]:
            raise Problem(409, "화면의 문장이 서버의 대본과 다르다. 화면을 새로 고친 뒤 다시 녹음한다.")
        with self.busy:
            if kind != "train" and self.running:
                raise Problem(409, "학습이나 평가에 쓰고 있는 녹음이다. 작업이 끝난 뒤에 바꾼다.")
            folder = {"ref": self.voice["ref_audio"].parent, "eval": self.voice["human"], "train": self.inbox}[kind]
            folder.mkdir(parents=True, exist_ok=True)
            handle, name = tempfile.mkstemp(suffix=".part", dir=folder)
            path = Path(name)
            try:
                with os.fdopen(handle, "wb") as file:
                    file.write(wav)
                self._inspect(kind, path)
                saved = getattr(self, f"_keep_{kind}")(prompt, path)
            finally:
                path.unlink(missing_ok=True)
        return {"saved": saved.relative_to(self.project.root).as_posix(), "recorded": self._recorded(kind)}

    def _inspect(self, kind: str, path: Path) -> None:
        """브라우저가 통과시켰어도 다시 검사한다. 평가 문장은 길어서 길이를 따지지 않는다."""
        try:
            report = analyze_wav(path)
        except ValueError as exc:
            raise Problem(422, f"WAV 로 읽을 수 없다: {exc}") from exc
        failed = [r["detail"] for r in report["reasons"] if r["status"] == "fail" and (kind != "eval" or r["id"] != "duration")]
        info = wav_info(path)
        if kind == "ref" and not failed and not (info and 3 <= info[0] <= 10):
            failed = ["참조 음성은 3–10초여야 한다"]
        if failed:
            raise Problem(422, "다시 녹음한다. " + "; ".join(failed))

    def _keep_ref(self, prompt: dict, path: Path) -> Path:
        os.replace(path, self.voice["ref_audio"])
        write_atomic(self.voice["ref_text"], prompt["text"] + "\n")
        return self.voice["ref_audio"]

    def _keep_eval(self, prompt: dict, path: Path) -> Path:
        """새 take 로 저장한다. 앞선 take 는 남겨 두고, 가장 최근 take 가 기본으로 반영된다."""
        number, folder = prompt["prompt_id"], self.voice["human"]
        others = match_wavs(folder, list(load_sentences(DEFAULT_SENTENCES))).get(number, [])
        used = {int(found.group(1)) for wav in others if (found := re.search(r"_take(\d+)\.wav$", wav.name))}
        target = folder / f"read_{number}_take{max(used, default=0) + 1:02d}.wav"
        os.replace(path, target)
        adopted = self._adopted_eval()
        if adopted.pop(number, None) is not None:  # 새로 녹음했으니 이전의 '반영' 선택은 풀린다
            self._save_adopted_eval(adopted)
        return target

    def _keep_train(self, prompt: dict, path: Path) -> Path:
        """새 녹음을 적고, 같은 문장의 앞선 녹음은 다음 스냅샷부터 뺀다. 소리 파일은 지우지 않는다."""
        rows, digest = self._rows(), registry.sha256(path)
        same = [row for row in rows if row["prompt_id"] == prompt["prompt_id"]]
        if same and same[-1]["sha256"] == digest:
            return self.inbox / same[-1]["filename"]
        take = 1 + len(same)
        target = self.inbox / f"read_{prompt['prompt_id']}_take{take:02d}.wav"
        dropped = [row["sha256"] for row in same if not is_rejected_take(row)]
        for row in same:
            row.update(status="rejected", accepted=False)
        seconds, rate = wav_info(path)
        rows.append({
            "created_at": registry.now(), "prompt_id": prompt["prompt_id"], "purpose": "read", "take": take,
            "filename": target.name, "audio": target.name, "text": prompt["text"], "speaker": SPEAKER, "language": "ko",
            "duration_sec": round(seconds, 3), "sample_rate": rate, "license": prompt["license"], "sha256": digest,
            "status": "accepted", "accepted": True,
        })
        os.replace(path, target)
        write_atomic(self.inbox / "recordings.jsonl", "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))
        if dropped:
            listed = self.project.data / "approved" / "dropped.txt"
            before = listed.read_text(encoding="utf-8-sig") if listed.exists() else ""
            before += "" if not before or before.endswith("\n") else "\n"
            write_atomic(listed, before + "".join(f"{old}\n" for old in dropped))
        return target

    def _edit_dropped(self, add: list[str], remove: list[str]) -> None:
        """dropped.txt 에서 remove 한 체크섬을 빼고 add 한 체크섬을 더한다."""
        path = self.project.data / "approved" / "dropped.txt"
        lines = path.read_text(encoding="utf-8-sig").splitlines() if path.exists() else []
        comments = [line for line in lines if line.strip().startswith("#")]
        entries = [line.strip() for line in lines if line.strip() and not line.strip().startswith("#")]
        kept = [entry for entry in entries if not any(sha and sha.lower().startswith(entry.lower()) for sha in remove)]
        for sha in add:
            if sha and not any(sha.lower().startswith(entry.lower()) for entry in kept):
                kept.append(sha)
        if kept == entries:
            return
        write_atomic(path, "".join(f"{line}\n" for line in [*comments, *kept]))

    def adopt(self, kind: str, number: str, take: int) -> dict:
        """같은 문장의 여러 take 가운데 데이터에 반영할 한 개를 고른다."""
        if not self._sentences(kind).get(number):
            raise Problem(404, f"없는 문장이다: {number}")
        with self.busy:
            if self.running:
                raise Problem(409, "학습이나 평가에 쓰고 있는 녹음이다. 작업이 끝난 뒤에 바꾼다.")
            if kind == "train":
                rows = self._rows()
                same = [row for row in rows if row.get("prompt_id") == number]
                target = next((row for row in same if int(row.get("take") or 0) == take), None)
                name = (target.get("filename") or "") if target else ""
                if target is None or Path(name).name != name or not (self.inbox / name).is_file():
                    raise Problem(404, f"없는 녹음이다: {number} take {take}")
                before = [row for row in same if not is_rejected_take(row)]
                for row in same:
                    chosen = row is target
                    row.update(status="accepted" if chosen else "rejected", accepted=chosen)
                write_atomic(self.inbox / "recordings.jsonl", "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))
                self._edit_dropped(
                    add=[row.get("sha256", "") for row in before if row is not target],
                    remove=[target.get("sha256", "")],
                )
                saved = name
            elif kind == "eval":
                item = next((item for item in self._takes("eval").get(number, []) if item["take"] == take), None)
                if item is None:
                    raise Problem(404, f"없는 녹음이다: {number} take {take}")
                adopted = self._adopted_eval()
                adopted[number] = item["filename"]
                self._save_adopted_eval(adopted)
                saved = item["filename"]
            else:
                raise Problem(405, "참조 음성은 한 개만 둔다.")
        return {"adopted": saved, "recorded": self._recorded(kind)}

    def take_audio(self, kind: str, number: str, take: int) -> Reply:
        """저장된 take 한 개의 소리. 없는 take·폴더 밖 경로는 404."""
        if kind == "train":
            folder = self.inbox
            target = next((row for row in self._rows() if row.get("prompt_id") == number and int(row.get("take") or 0) == take), None)
            path = folder / (target.get("filename") or "") if target else None
        else:
            folder = self.voice["human"]
            item = next((item for item in self._takes("eval").get(number, []) if item["take"] == take), None)
            path = folder / item["filename"] if item else None
        if path is None or path.parent.resolve() != folder.resolve() or not path.is_file():
            raise Problem(404, "없는 녹음이다.")
        return Reply(path.read_bytes(), "audio/wav")

    # --- 상태 ---

    def missing(self) -> list[str]:
        """학습을 시작하기 전에 더 녹음할 것."""
        found = []
        if not self._recorded("ref"):
            found.append("참조 음성 1개")
        if left := len(load_sentences(DEFAULT_SENTENCES)) - len(self._recorded("eval")):
            found.append(f"평가 문장 {left}개")
        # 녹음기에서 내려받아 직접 넣어 둔 폴더도 센다
        count = sum(
            not is_rejected_take(row)
            for path in (self.project.data / "inbox").glob("*/recordings.jsonl") for row in load_records(path)
        )
        if count < MIN_TRAIN:
            found.append(f"학습 문장 {MIN_TRAIN - count}개")
        return found

    def status(self) -> dict:
        state = registry.load_state(self.project)
        models = []
        for model in reversed(registry.manifests(self.project)):
            gate, listening = (model["eval_summary"].get(key) for key in ("gate", "listening"))
            current = bool(gate) and gate["baseline"] == state["prod"]
            models.append({
                "id": model["model_id"], "status": model["status"], "created_at": model["created_at"],
                "trained": model["dataset_version"] is not None,
                "gate": gate and {key: gate.get(key) for key in ("passed", "reasons", "cer", "rtf", "p95_sec")},
                "current": current,
                "approved": current and bool(listening) and listening["passed"] and listening["baseline"] == state["prod"],
            })
        return {
            "recordings": {
                kind: {"done": len(self._recorded(kind)), "total": len(self._sentences(kind))} for kind in ("ref", "eval", "train")
            },
            "minimum": MIN_TRAIN,
            "missing": self.missing(),
            "work": self.work.report() if self.work else None,
            "serving": {key: state[key] for key in ("prod", "previous_prod", "canary")},
            "models": models,
        }

    # --- 작업 ---

    def _command(self, script: str, *arguments: str) -> list[str]:
        place = ["--root", str(self.project.root), "--config", str(self.project.config_path)]
        return [sys.executable, str(SCRIPTS / script), *place, *arguments]

    def _start(self, kind: str, *commands: list[str]) -> dict:
        with self.busy:
            if self.running:
                raise Problem(409, "다른 작업이 돌고 있다. 끝난 뒤에 다시 한다.")
            self.work = Work(kind, list(commands), self.project.data / "studio" / "work.log")
        return self.work.report()

    def train(self) -> dict:
        if missing := self.missing():
            raise Problem(409, "먼저 녹음할 것이 있다: " + ", ".join(missing))
        return self._start("train", self._command("intake.py"), self._command("retrain_job.py", "--pause-gateway"))

    def _manifest(self, model: str) -> dict:
        try:
            return registry.load_manifest(self.project, model)
        except registry.InputError as exc:
            raise Problem(404, str(exc)) from exc

    def evaluate(self, model: str) -> dict:
        self._manifest(model)
        return self._start("evaluate", self._command("gate_check.py", model, "--pause-gateway"))

    def stop(self) -> dict:
        if not self.running:
            raise Problem(409, "돌고 있는 작업이 없다.")
        self.work.stop()
        return self.work.report()

    # --- 듣고 바꾸기 ---

    def _gate_folder(self, model: str) -> Path:
        gate = self._manifest(model)["eval_summary"].get("gate")
        folder = self.project.root / gate["folder"] if gate and gate["passed"] else None
        if not folder or not (folder / "eval_manifest.json").is_file():
            raise Problem(409, f"들어 볼 세트가 없다: {model}. 자동 평가를 통과해야 생긴다.")
        return folder

    def listening(self, model: str) -> dict:
        folder = self._gate_folder(model)
        files = sorted(path.relative_to(folder).as_posix() for path in folder.glob("*/*.wav"))
        return {"manifest": json.loads((folder / "eval_manifest.json").read_text(encoding="utf-8")), "files": files}

    def sound(self, model: str, system: str, number: str) -> Reply:
        folder = self._gate_folder(model)
        path = folder / system / f"{number}.wav"
        if path not in folder.glob("*/*.wav"):
            raise Problem(404, "없는 소리다.")
        return Reply(path.read_bytes(), "audio/wav")

    def _promote(self, *arguments: str) -> str:
        result = subprocess.run(
            self._command("promote.py", *arguments), capture_output=True, text=True, encoding="utf-8",
            env={**os.environ, "PYTHONUTF8": "1"}, timeout=600,
        )
        if result.returncode:
            raise Problem(409, result.stderr.strip() or result.stdout.strip())
        return result.stdout.strip()

    def approve(self, model: str, results: bytes) -> dict:
        folder = self._gate_folder(model)
        path = folder / "eval_results.new.json"  # 승인된 뒤에만 앞의 결과를 대신한다
        write_atomic(path, results.decode("utf-8", errors="replace"))
        try:
            said = self._promote("approve", model, "--results", str(path))
            os.replace(path, folder / "eval_results.json")
        finally:
            path.unlink(missing_ok=True)
        return {"message": said}

    def promote(self, model: str) -> dict:
        """승인을 먼저 확인하므로, 카나리는 승격 규칙을 지키려고 잠깐만 거친다."""
        self._manifest(model)
        state = registry.load_state(self.project)
        promote.require(self.project, model, state["prod"], "gate", "listening")
        said = []
        if state["canary"] != model or not state["canary_weight"]:
            said.append(self._promote("canary", model, "--weight", "10"))
        said.append(self._promote("promote", model))
        return {"message": "\n".join(said)}
