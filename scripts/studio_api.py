#!/usr/bin/env python3
"""통합 화면이 부르는 API. 녹음을 받아 제자리에 저장하고, 학습·평가·승격 명령을 대신 실행한다.

tts_gateway.py --studio 가 같은 포트에서 함께 연다. 혼자 실행하지는 않는다.

  GET  /                                간편 모드. /workbench/ 는 심화 워크벤치, /recorder/ 와 /eval/ 은 기존 화면에 연결 스크립트를 붙인 것이다
  GET  /api/studio                      무엇이 준비됐고, 무엇이 돌고 있고, 어떤 모델이 있는지
  GET  /api/prompts/<ref|eval|train>    읽을 문장과 이미 저장한 문장
  POST /api/recordings/<종류>/<번호>     WAV 본문을 저장한다. 같은 문장을 다시 보내면 새 녹음이 대신한다
  POST /api/train                       검사(intake.py)와 학습·자동 평가(retrain_job.py). 선택 JSON {model_profile, mode(\"zero-shot\"|\"finetune\")}
                                        학습 옵션은 {options, parent_run_id, engine} 으로 더한다. 선언에 없거나 범위를 벗어나면 422
  POST /api/stop                        돌고 있는 작업을 멈춘다
  GET  /api/listening/<모델>            청취 평가 세트의 매니페스트와 소리 목록
  POST /api/models/<모델>/evaluate      자동 평가만 다시 한다(gate_check.py)
  POST /api/models/<모델>/approve       eval-ui 결과로 승인한다(검증 뒤에만 eval_results.json 을 바꿔 끼운다)
  POST /api/models/<모델>/promote       승인된 모델을 서비스에 쓴다
  POST /api/rollback                    직전 모델로 되돌린다
  GET  /api/engines/presets             엔진별 옵션 프리셋 (data/studio/engine-presets.json)
  POST /api/engines/presets             옵션을 그 엔진 options_schema 로 검증해 저장한다
  GET  /api/serving                     서빙 상태·최근 이벤트·모델별 요청 통계
  GET  /studio/legacy/                  예전 선형 허브(오프라인 file:// 번들 도구). serve 시 connect-legacy.js 가 배너·링크 재배선·recordings.jsonl 업로드 위임을 붙인다

- /api/engines · /api/engines/health · /v1/synthesize 는 controller/ 핵심을 임베드한 tts_gateway 쪽에서 답한다.
- 심화 워크벤치의 ② QC · ③ Training · ④ Eval 라우트(/api/dataset* · /api/bundle* · /api/runs* · /api/voice-spec ·
  /api/routing/probe · /api/models/<id>/gate|regression|routing|canary)는 studio_workbench.py 가 Studio.answer 에서 위임받아 답한다.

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

import attempts
import engine
import pretrained_models
import promote
import registry
import script_check
import studio_guide
from engines.base import EngineInputError
from engines.gpt_sovits.adapter import pointer_file
from engines.registry import build_training_backend
from engines.training_base import TrainingBackend
from engines.training_options import OptionsError
from eval_tts import DEFAULT_SENTENCES, letters, load_sentences, match_wavs
from prepare_prompts import is_rejected_take, load_records, normalize_text, wav_info, write_atomic
from quality_gate_cli import ACTIVE_RMS_WARN_DB, CLARITY_WARN_DB, analyze_wav, compute_baseline
from registry import ROOT, SCRIPTS, Project, Stop

# 이 PC 의 주소(localhost). ::1 은 Host 헤더를 hostname 으로 정규화한 IPv6 주소다(L6).
LOOPBACK = ("localhost", "127.0.0.1", "::1", "[::1]")
# 터널·프록시를 거친 요청에 붙는 헤더. 터널이 Host 를 localhost 로 바꿔 보내더라도 통합 화면은 열지 않는다.
VIA_PROXY_HEADERS = ("CF-Connecting-IP", "CF-Ray", "X-Forwarded-For", "Forwarded")
PAGES = {
    # app.html 은 session.js · ui-state.js 를 직접 부른다(page() 는 script 를 주입하지 않는다).
    "/": ("studio/app.html", ()),
    "/workbench/": ("studio/workbench.html", ("session.js", "ui-state.js", "guide.js", "engine-console.js", "run-checkpoints.js", "dataset-recorder.js", "workbench.js")),
    # 녹음 점검부터 배포까지 한 화면에서 하는 통합 워크벤치. 학습 옵션 폼은 GET /api/training/schema 로만 그린다.
    "/lab/": ("studio/lab.html", ("session.js", "ui-state.js", "run-checkpoints.js", "training-data.js", "vendor/zod.js", "settings-schema.js", "epochs.js", "lab.js")),
    "/recorder/": ("recorder/recorder/index.html", ("session.js", "ui-state.js", "connect-recorder.js")),
    "/eval/": ("eval-ui/index.html", ("session.js", "ui-state.js", "connect-eval.js")),
    # 레거시 선형 허브(M6·N4). 원본 studio/index.html 은 file:// 오프라인 도구로 그대로 두고,
    # 서버 모드에서만 connect-legacy.js 가 deprecated 배너·절대 경로 재배선·recordings.jsonl 업로드 위임을 붙인다.
    "/studio/legacy/": ("studio/index.html", ("session.js", "ui-state.js", "connect-legacy.js")),
}
SHARED = {
    f"/studio/{name}": f"studio/{name}"
    for name in (
        "session.js", "ui-state.js", "guide.js", "connect-recorder.js", "connect-eval.js", "connect-legacy.js",
        "engine-console.js", "run-checkpoints.js", "dataset-recorder.js", "workbench.js", "lab.js", "training-data.js",
        "settings-schema.js", "epochs.js", "vendor/zod.js",
    )
}
REFERENCE = {
    "prompt_id": "ref",
    "text": "어제 퇴근하고 집에 오는 길에 시장에 들러서 과일을 조금 샀어요. 생각보다 훨씬 달더라고요.",
}
SPEAKER = "speaker1"  # canary.json 의 intake.speaker 와 같아야 학습에 들어간다
MIN_TRAIN = 10  # 이보다 적으면 검증용을 떼고 남는 것이 너무 적다
MAX_AUDIO = 16 * 1024 * 1024
MAX_JSON = 4 * 1024 * 1024
LOG_LINES = 40
ERROR_CODES = {
    400: "bad_request", 401: "unauthorized", 404: "not_found", 405: "method_not_allowed",
    409: "conflict", 411: "content_length_required", 413: "payload_too_large",
    422: "unprocessable", 503: "unavailable",
}


class Problem(Exception):
    """요청을 들어줄 수 없다. status 는 HTTP 상태 코드다."""

    def __init__(self, status: int, message: str, code: str | None = None, details: list[str] | None = None,
                 issues: list[dict] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code or ERROR_CODES.get(status, "error")
        self.details = list(details) if details else []
        self.issues = list(issues) if issues else []  # 화면이 입력 칸에 붙이는 [{field, code, message}]


class Reply(NamedTuple):
    body: dict | bytes
    kind: str = "application/json; charset=utf-8"


def optional_body(headers, read: Callable[[int], bytes], limit: int = MAX_JSON) -> bytes:
    """POST /api/train 처럼 본문이 있어도 없어도 되는 요청의 본문. 없으면 빈 바이트."""
    value = headers.get("Content-Length", "0") if headers else "0"
    try:
        length = int(value)
    except (TypeError, ValueError):
        return read(limit)  # 잘못된 길이 헤더는 기존 검사(411)에 맡긴다
    if length <= 0:
        return b""
    return read(limit)


def page(path: str) -> Reply | None:
    """토큰 없이 주는 화면 파일. 비밀은 들어 있지 않다."""
    if path == "/favicon.ico":  # 브라우저가 토큰 없이 묻는다. 401 을 주면 콘솔에 실패가 남는다
        return Reply(b"", "image/x-icon")
    if path in SHARED:
        return Reply((ROOT / SHARED[path]).read_bytes(), "text/javascript; charset=utf-8")
    if path not in PAGES:
        return None
    file, scripts = PAGES[path]
    html = (ROOT / file).read_text(encoding="utf-8")
    if scripts:
        tags = "".join(f'<script src="/studio/{name}"></script>\n' for name in scripts)
        before, _, after = html.rpartition("</body>")
        html = f"{before}{tags}</body>{after}"
    return Reply(html.encode(), "text/html; charset=utf-8")


def quality_gate_summary(report: dict) -> dict:
    """recording-row.schema.json v1 의 quality_gate: 판정·검사 항목·사유·임계값 요약."""
    return {
        "verdict": report.get("status", "pass"),
        "checks": report.get("checks", []),
        "reasons": report.get("reasons", []),
        "params": report.get("limits", {}),
    }


def _write_bytes_atomic(path: Path, data: bytes) -> None:
    """bytes 를 임시 파일에 쓰고 한 번에 바꿔 끼운다(호환용 ref.wav 갱신)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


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
        self.saved_baseline: dict | None = None
        self.reference_check: tuple = (None, None)  # (무엇을 검사했는지, 그 결과)
        self.busy = threading.Lock()  # 작업을 시작하거나 녹음을 저장하는 동안
        # 9880 게이트웨이가 임베드 컨트롤러를 붙일 자리.
        # tts_gateway.Gateway 가 self.controller = Controller(...) 로 채운다.
        self.controller = None

    def close(self) -> None:
        if self.running:
            self.work.stop()

    @property
    def running(self) -> bool:
        return self.work is not None and self.work.code is None

    # --- 길 찾기 ---

    def answer(self, method: str, path: str, headers, read: Callable[[int], bytes], query: str = "") -> Reply:
        routes = (
            ("GET", r"/api/studio", lambda: Reply(self.status())),
            ("GET", r"/api/prompts/(ref|eval|train)", lambda kind: Reply(self.prompts(kind))),
            ("POST", r"/api/recordings/(ref|eval|train)/([\w.-]+)",
             lambda kind, number: Reply(self.record(kind, number, headers.get("X-Prompt-Text", ""), read(MAX_AUDIO)))),
            ("POST", r"/api/recordings/(train|eval)/([\w.-]+)/adopt/(\d+)",
             lambda kind, number, take: Reply(self.adopt(kind, number, int(take)))),
            ("POST", r"/api/reference/from-train/([\w.-]+)/(\d+)", lambda number, take: Reply(self.reference_from_train(number, int(take)))),
            ("GET", r"/api/training/data", lambda: Reply(self.training_data())),
            ("POST", r"/api/scripts/check", lambda: Reply(self._start("scripts", self._command("script_check.py")))),
            ("POST", r"/api/scripts/([0-9a-f]{12})/confirm", lambda key: Reply(self.settle_script(key))),
            ("POST", r"/api/scripts/([0-9a-f]{12})/text", lambda key: Reply(self.settle_script(key, read(MAX_JSON)))),
            ("GET", r"/api/takes/(train|eval)/([\w.-]+)/(\d+)\.wav",
             lambda kind, number, take: self.take_audio(kind, number, int(take))),
            ("POST", r"/api/train", lambda: Reply(self.train(optional_body(headers, read, MAX_JSON)))),
            ("POST", r"/api/stop", lambda: Reply(self.stop())),
            ("GET", r"/api/listening/([\w.-]+)", lambda model: Reply(self.listening(model))),
            ("GET", r"/api/listening/([\w.-]+)/([\w.-]+)/([\w-]+)\.wav", self.sound),
            ("POST", r"/api/models/([\w.-]+)/evaluate", lambda model: Reply(self.evaluate(model))),
            ("POST", r"/api/models/([\w.-]+)/approve", lambda model: Reply(self.approve(model, read(MAX_JSON)))),
            ("POST", r"/api/models/([\w.-]+)/promote", lambda model: Reply(self.promote(model))),
            ("POST", r"/api/rollback", lambda: Reply({"message": self._promote("rollback")})),
            ("GET", r"/api/engines/presets", lambda: Reply(self.presets())),
            ("POST", r"/api/engines/presets", lambda: Reply(self.save_preset(read(MAX_JSON)))),
            ("GET", r"/api/serving", lambda: Reply(self.serving())),
        )
        found = [(verb, match, action) for verb, pattern, action in routes if (match := re.fullmatch(pattern, path))]
        for verb, match, action in found:
            if verb == method:
                try:
                    return action(*match.groups())
                except Stop as exc:
                    raise Problem(409, str(exc)) from exc
        if found:
            raise Problem(405, "이 주소에서는 할 수 없는 요청이다.")
        # ② QC · ③ Training · ④ Eval 라우트는 studio_workbench.py 가 맡는다(없는 주소면 그쪽이 404).
        import studio_workbench

        return studio_workbench.answer(self, method, path, query, headers, read)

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
        return [json.loads(line) for line in lines if line.strip()]

    def _train_row_pairs(self) -> list[tuple[Path, dict]]:
        """data/inbox/*/recordings.jsonl 의 모든 행(L4 공용 기준). 읽지 못하는 파일은 건너뛴다."""
        pairs: list[tuple[Path, dict]] = []
        for path in sorted((self.project.data / "inbox").glob("*/recordings.jsonl")):
            try:
                rows = load_records(path)
            except (OSError, ValueError):
                continue
            for row in rows:
                if isinstance(row, dict) and row.get("prompt_id"):
                    pairs.append((path, row))
        return pairs

    def _imported_rows(self) -> list[tuple[Path, dict]]:
        """inbox/studio 밖에서 가져온 녹음 행. 읽기 전용으로 표시하고 take 편집은 하지 않는다."""
        main = self.inbox / "recordings.jsonl"
        return [(path, row) for path, row in self._train_row_pairs() if path != main]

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
        ids = [row["prompt_id"] for row in self._rows() if not is_rejected_take(row)]
        for _path, row in self._imported_rows():
            number = row.get("prompt_id")
            if number and not is_rejected_take(row) and number not in ids:
                ids.append(number)
        return ids

    def prompts(self, kind: str) -> dict:
        keep = ("prompt_id", "text", "license", "check")
        rows = [{key: row[key] for key in keep if row.get(key)} for row in self._sentences(kind).values()]
        reply = {"kind": kind, "prompts": rows, "recorded": self._recorded(kind)}
        if kind in ("eval", "train"):
            reply["takes"] = self._takes(kind)  # 문장마다 저장된 take 와 반영된 한 개
        if kind == "ref":
            reply["reference"] = self._reference()
        if kind in ("ref", "train"):  # 녹음기 코어가 본인 기준(상대 비교)을 쓸 수 있게 넘긴다
            reply["baseline"] = self._baseline()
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
                    "read_only": False,
                })
            for path, row in self._imported_rows():
                number = row.get("prompt_id")
                out.setdefault(number, []).append({
                    "take": int(row.get("take") or 1),
                    "filename": row.get("filename") or row.get("audio") or "",
                    "accepted": not is_rejected_take(row),
                    "created_at": row.get("created_at") or "",
                    "duration_sec": row.get("duration_sec"),
                    "read_only": True,
                    "source": path.parent.name,
                })
            for items in out.values():
                items.sort(key=lambda item: (item["read_only"], item["take"]))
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
            if self.running:  # 학습·평가 중에는 train 포함 모든 녹음 저장을 막는다(L2)
                raise Problem(409, "학습이나 평가에 쓰고 있는 녹음이다. 작업이 끝난 뒤에 바꾼다.")
            folder = {"ref": self.voice["ref_audio"].parent, "eval": self.voice["human"], "train": self.inbox}[kind]
            folder.mkdir(parents=True, exist_ok=True)
            handle, name = tempfile.mkstemp(suffix=".part", dir=folder)
            path = Path(name)
            try:
                with os.fdopen(handle, "wb") as file:
                    file.write(wav)
                report = self._inspect(kind, path)
                if kind == "train":
                    saved = self._keep_train(prompt, path, report)
                else:
                    saved = getattr(self, f"_keep_{kind}")(prompt, path)
            finally:
                path.unlink(missing_ok=True)
        return {"saved": saved.relative_to(self.project.root).as_posix(), "recorded": self._recorded(kind)}

    def _inspect(self, kind: str, path: Path) -> dict:
        """브라우저가 통과시켰어도 다시 검사한다. 평가 문장은 길어서 길이를 따지지 않는다.

        ref·train 은 통과한 학습 녹음의 중앙값(baseline)을 넣어 상대 기준을 켠다.
        기준 표본이 10개 미만이면 상대 기준 불량은 경고로만 나온다(참조 음성 저장 거부도 그때는 허용).
        """
        baseline = self._baseline() if kind in ("train", "ref") else None
        try:
            report = analyze_wav(path, baseline=baseline)
        except ValueError as exc:
            raise Problem(422, f"WAV 로 읽을 수 없다: {exc}") from exc
        failed = [r["detail"] for r in report["reasons"] if r["status"] == "fail" and (kind != "eval" or r["id"] != "duration")]
        info = wav_info(path)
        if kind == "ref" and not failed and not (info and 3 <= info[0] <= 10):
            failed = ["참조 음성은 3–10초여야 한다"]
        if failed:
            raise Problem(422, "다시 녹음한다. " + "; ".join(failed))
        return report

    def _stored_metrics(self, row: dict) -> dict | None:
        """행에 저장된 quality_gate 에서 선명도·말소리 음량을 꺼낸다. 없으면 None."""
        gate = row.get("quality_gate")
        if not isinstance(gate, dict):
            return None
        checks = gate.get("checks") if isinstance(gate.get("checks"), list) else []
        by_id = {check.get("id"): check for check in checks if isinstance(check, dict)}
        verdict = gate.get("verdict") if gate.get("verdict") in ("pass", "warn", "fail") else "pass"
        clarity = (by_id.get("clarity") or {}).get("metrics", {}).get("clarity_db")
        active = (by_id.get("active_rms") or {}).get("metrics", {}).get("active_rms_dbfs")
        if clarity is None or active is None:
            return None
        return {"status": verdict, "clarity_db": clarity, "active_rms_dbfs": active}

    def _baseline(self) -> dict | None:
        """불량이 아닌 학습 녹음들의 선명도·말소리 음량 중앙값(본인 기준). 없으면 None.

        계산한 기준은 data/studio/voice_baseline.json 에 저장해 CLI(--baseline)에서도 쓴다.
        """
        reports: list[dict] = []
        for row in self._rows():
            if is_rejected_take(row):
                continue
            metrics = self._stored_metrics(row)
            if metrics is None:
                filename = row.get("filename") or row.get("audio") or ""
                path = self.inbox / filename
                if not filename or not path.is_file():
                    continue
                try:
                    report = self._analyzed(path)
                except ValueError:
                    continue
                metrics = {"status": report["status"], "clarity_db": report.get("clarity_db"),
                           "active_rms_dbfs": report.get("active_rms_dbfs")}
            if metrics.get("clarity_db") is None or metrics.get("active_rms_dbfs") is None:
                continue
            reports.append(metrics)
        baseline = compute_baseline(reports)
        if not baseline.get("samples"):
            return None
        target = self.project.data / "studio" / "voice_baseline.json"
        if self.saved_baseline == baseline and target.is_file():  # 화면이 몇 초마다 물으므로 바뀔 때만 적는다
            return baseline
        recorded = {**baseline, "source": "accepted_train_recordings", "updated_at": registry.now()}
        try:
            write_atomic(target, json.dumps(recorded, ensure_ascii=False, indent=1) + "\n")
            self.saved_baseline = baseline
        except OSError:
            pass
        return baseline

    def _keep_ref(self, prompt: dict, path: Path, source: str | None = None) -> Path:
        """새 참조 음성을 내용 해시 파일명(ref_<sha12>.wav)으로 저장하고 포인터를 원자적으로 바꾼다.

        GPT-SoVITS 는 참조 음성을 경로 문자열로 기억(캐시)하므로, 같은 ref.wav 를 덮어쓰면
        재시작 없이 새 참조가 반영되지 않는다. 내용이 바뀌면 파일명도 바뀌게 해 캐시를 비운다.
        ref.wav·ref.txt 는 호환용으로 함께 갱신하고, data/eval/ref.current.json 이 지금 참조를 가리킨다.
        """
        folder = self.voice["ref_audio"].parent
        digest = registry.sha256(path)
        target = folder / f"ref_{digest[:12]}.wav"
        if not target.exists():
            os.replace(path, target)
        text = prompt["text"].strip() + "\n"
        write_atomic(folder / f"ref_{digest[:12]}.txt", text)
        _write_bytes_atomic(self.voice["ref_audio"], target.read_bytes())
        write_atomic(self.voice["ref_text"], text)
        write_atomic(
            pointer_file(folder, "ref"),
            json.dumps(
                {
                    "style": "ref",
                    "file": target.name,
                    "sha256": digest,
                    "text_file": target.with_suffix(".txt").name,
                    "updated_at": registry.now(),
                    **({"source": source} if source else {}),
                },
                ensure_ascii=False,
                indent=1,
            ) + "\n",
        )
        return target

    def _train_take(self, number: str, take: int) -> dict | None:
        return next((row for row in self._rows() if row.get("prompt_id") == number and int(row.get("take") or 0) == take), None)

    def reference_from_train(self, number: str, take: int) -> dict:
        """반영한 학습 녹음을 참조 음성으로도 쓴다. 학습 녹음은 그대로 둔다."""
        with self.busy:
            if self.running:
                raise Problem(409, "학습이나 평가에 쓰고 있는 참조 음성이다. 작업이 끝난 뒤에 바꾼다.")
            row = self._train_take(number, take)
            name = (row.get("filename") or "") if row else ""
            if not row or Path(name).name != name or not (self.inbox / name).is_file():
                raise Problem(404, f"없는 녹음이다: {number} take {take}")
            if is_rejected_take(row):
                raise Problem(409, "반영하지 않은 녹음이다. 먼저 반영한 뒤 참조 음성으로 고른다.")
            self._inspect("ref", self.inbox / name)
            saved = self._copy_ref(row)
        return {"saved": saved.relative_to(self.project.root).as_posix(), "reference": self._reference()}

    def _copy_ref(self, row: dict) -> Path:
        folder = self.voice["ref_audio"].parent
        folder.mkdir(parents=True, exist_ok=True)
        handle, name = tempfile.mkstemp(suffix=".part", dir=folder)
        copy = Path(name)
        try:
            with os.fdopen(handle, "wb") as file:
                file.write((self.inbox / row["filename"]).read_bytes())
            return self._keep_ref({"text": row["text"]}, copy, source=f"train:{row['prompt_id']}:{row.get('take') or 1}")
        finally:
            copy.unlink(missing_ok=True)

    def _reference(self) -> dict | None:
        """지금 쓰는 참조 음성의 파일, 대본, 고른 학습 녹음(직접 녹음했으면 null)."""
        try:
            audio, text = engine.reference(self.project)
        except Stop:
            return None
        try:
            pointer = json.loads(pointer_file(self.voice["ref_audio"].parent, "ref").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pointer = None
        current = isinstance(pointer, dict) and pointer.get("file") == audio.name
        info = wav_info(audio)
        return {
            "file": audio.name, "text": text, "duration_sec": round(info[0], 3) if info else None,
            "source": pointer.get("source") if current else None,
        }

    def _analyzed(self, path: Path) -> dict:
        import studio_workbench

        return studio_workbench._analyze_cached(path)

    def reference_problem(self) -> str | None:
        """참조 음성으로 학습과 평가를 하면 안 되는 이유. 저장한 뒤에 정해진 본인 기준으로도 다시 본다."""
        try:
            audio, _text = engine.reference(self.project)
            stat = audio.stat()
        except (Stop, OSError):
            return None  # 참조가 없다는 말은 missing 이 한다
        baseline = self._baseline()
        key = (str(audio), stat.st_size, stat.st_mtime_ns, json.dumps(baseline, sort_keys=True))
        if self.reference_check[0] != key:
            try:
                failed = [check["detail"] for check in analyze_wav(audio, baseline=baseline)["reasons"] if check["status"] == "fail"]
            except ValueError as exc:
                failed = [str(exc)]
            self.reference_check = (key, "; ".join(failed) or None)
        return self.reference_check[1]

    def training_data(self) -> dict:
        """학습 버튼을 누르기 전에 볼 요약: 개수, 길이, 본인 평균에서 벗어난 녹음, 참조 음성, 대본 대조."""
        baseline = self._baseline()
        ready = bool(baseline and baseline.get("ready"))
        count, seconds, outliers = 0, 0.0, []
        for manifest, row in self._train_row_pairs():
            name = Path(str(row.get("filename") or row.get("audio") or "")).name
            path = manifest.parent / name
            if is_rejected_take(row) or not name or not path.is_file():
                continue
            count += 1
            info = wav_info(path)
            seconds += info[0] if info else 0.0
            metrics = self._stored_metrics(row)
            if metrics is None:
                try:
                    metrics = self._analyzed(path)
                except ValueError:
                    continue
            if not ready or metrics.get("clarity_db") is None or metrics.get("active_rms_dbfs") is None:
                continue
            clarity = metrics["clarity_db"] - baseline["clarity_db"]
            loudness = metrics["active_rms_dbfs"] - baseline["active_rms_dbfs"]
            reasons = []
            if clarity < -CLARITY_WARN_DB:
                reasons.append(f"선명도가 본인 평균보다 {-clarity:.1f}dB 낮다")
            if abs(loudness) > ACTIVE_RMS_WARN_DB:
                reasons.append(f"말소리가 본인 평균보다 {abs(loudness):.1f}dB {'크다' if loudness > 0 else '작다'}")
            if reasons:
                outliers.append({
                    "prompt_id": row["prompt_id"], "take": int(row.get("take") or 1), "text": row.get("text") or "", "reasons": reasons,
                    "read_only": manifest.parent != self.inbox,
                })
        return {
            "count": count, "seconds": round(seconds, 1), "baseline": baseline, "outliers": outliers,
            "reference": self._reference(), "reference_problem": self.reference_problem(),
            "scripts": script_check.review(self.project),
        }

    def settle_script(self, key: str, body: bytes | None = None) -> dict:
        """대본과 다르다고 나온 녹음을 사람이 정리한다. 본문이 없으면 대본대로 읽은 것이고, 있으면 {text} 로 대본을 고친다."""
        with self.busy:
            if self.running:
                raise Problem(409, "학습이나 평가에 쓰고 있는 녹음이다. 작업이 끝난 뒤에 바꾼다.")
            found = next(((path, row) for path, row in script_check.recordings(self.project)
                          if script_check.digest(path, row).startswith(key)), None)
            if found is None:
                raise Problem(404, "없는 녹음이다.")
            path, row = found
            digest, text = script_check.digest(path, row), str(row["text"])
            if body is not None:
                if path.parent != self.inbox:
                    raise Problem(409, "다른 폴더에서 가져온 녹음의 대본은 그 폴더의 recordings.jsonl 에서 고친다.")
                text = self._script_text(body)
                self._rewrite_script(digest, row["prompt_id"], text)
            confirmed = script_check._load(script_check.confirmed_file(self.project))
            confirmed[digest] = letters(text)
            script_check.confirmed_file(self.project).parent.mkdir(parents=True, exist_ok=True)
            registry.write_json(script_check.confirmed_file(self.project), confirmed)
        return {"id": key, "text": text, "scripts": script_check.review(self.project)}

    def _script_text(self, body: bytes) -> str:
        try:
            given = json.loads(body.decode("utf-8-sig"))["text"]
        except (UnicodeDecodeError, ValueError, KeyError, TypeError) as exc:
            raise Problem(422, "본문은 {\"text\": \"실제로 말한 문장\"} 이어야 한다.") from exc
        text = normalize_text(given) if isinstance(given, str) else ""
        if not letters(text) or len(text) > 300 or "|" in text:
            raise Problem(422, "대본은 1–300자이고 '|' 를 쓸 수 없다.")
        evaluated = {letters(s[k]) for s in load_sentences(DEFAULT_SENTENCES).values() for k in ("text", "reading") if s.get(k)}
        if letters(text) in evaluated:
            raise Problem(422, "평가에 쓰는 문장이다. 학습하면 평가할 수 없다.")
        return text

    def _rewrite_script(self, digest: str, number: str, text: str) -> None:
        """이 녹음의 대본과, 앞으로 녹음할 때 보일 대본을 함께 고친다. 이미 만든 스냅샷은 그대로고 다음 스냅샷부터 바뀐다."""
        rows = self._rows()
        for row in rows:
            if row.get("sha256") == digest:
                row.update(text=text, text_edited_at=registry.now())
                if (reference := self._reference()) and reference["source"] == f"train:{row['prompt_id']}:{row.get('take') or 1}":
                    self._copy_ref(row)
        write_atomic(self.inbox / "recordings.jsonl", "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))
        prompts = self.project.data / "prompts" / "prompts.jsonl"
        if prompts.is_file():
            lines = [json.loads(line) for line in prompts.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
            for line in lines:
                if line.get("prompt_id") == number:
                    line["text"] = text
            write_atomic(prompts, "".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines))

    def _keep_eval(self, prompt: dict, path: Path) -> Path:
        """새 take 로 저장하고 반영한다. 앞선 take 는 남긴다."""
        number, folder = prompt["prompt_id"], self.voice["human"]
        others = match_wavs(folder, list(load_sentences(DEFAULT_SENTENCES))).get(number, [])
        used = {int(found.group(1)) for wav in others if (found := re.search(r"_take(\d+)\.wav$", wav.name))}
        target = folder / f"read_{number}_take{max(used, default=0) + 1:02d}.wav"
        os.replace(path, target)
        adopted = self._adopted_eval()
        adopted[number] = target.name  # 직접 넣어 둔 파일의 이름이 뒤에 오더라도 새 녹음을 쓴다
        self._save_adopted_eval(adopted)
        return target

    def _keep_train(self, prompt: dict, path: Path, report: dict | None = None) -> Path:
        """새 녹음을 적고, 같은 문장의 앞선 녹음은 다음 스냅샷부터 뺀다. 소리 파일은 지우지 않는다.

        recording-row.schema.json v1(N1): channels · quality_gate · sha256 을 함께 적는다.
        """
        rows, digest = self._rows(), registry.sha256(path)
        same = [row for row in rows if row["prompt_id"] == prompt["prompt_id"]]
        if same and same[-1]["sha256"] == digest:
            return self.inbox / same[-1]["filename"]
        take = 1 + len(same)
        target = self.inbox / f"read_{prompt['prompt_id']}_take{take:02d}.wav"
        dropped = [row["sha256"] for row in same if not is_rejected_take(row)]
        for row in same:
            row.update(status="rejected", accepted=False)
        if report is None:
            report = analyze_wav(path)
        seconds, rate = wav_info(path)
        rows.append({
            "created_at": registry.now(), "prompt_id": prompt["prompt_id"], "purpose": "read", "take": take,
            "filename": target.name, "audio": target.name, "text": prompt["text"], "speaker": SPEAKER, "language": "ko",
            "duration_sec": round(seconds, 3), "sample_rate": rate, "channels": int(report.get("channels") or 1),
            "license": prompt["license"], "status": "accepted", "accepted": True,
            "quality_gate": quality_gate_summary(report), "sha256": digest,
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

    def missing(self, training: bool = True) -> list[str]:
        """학습을 시작하기 전에 더 녹음할 것. 이미 만든 스냅샷으로 학습하면 학습 문장은 세지 않는다."""
        found = []
        if not self._recorded("ref"):
            found.append("참조 음성 1개")
        if left := len(load_sentences(DEFAULT_SENTENCES)) - len(self._recorded("eval")):
            found.append(f"평가 문장 {left}개")
        if not training:
            return found
        # 녹음기에서 내려받아 직접 넣어 둔 폴더도 센다(status.done 과 같은 기준, L4)
        count = sum(not is_rejected_take(row) for _path, row in self._train_row_pairs())
        if count < MIN_TRAIN:
            found.append(f"학습 문장 {MIN_TRAIN - count}개")
        return found

    def status(self) -> dict:
        state = registry.load_state(self.project)
        models, evaluating = [], attempts.running(self.project)
        for model in reversed(registry.manifests(self.project)):
            gate, listening = (model["eval_summary"].get(key) for key in ("gate", "listening"))
            current = bool(gate) and gate["baseline"] == state["prod"]
            models.append({
                "id": model["model_id"], "status": model["status"], "created_at": model["created_at"],
                "dataset_version": model["dataset_version"], "parent_model_id": model.get("parent_model_id"),
                "trained": model["dataset_version"] is not None,
                "model_profile": pretrained_models.identity(model.get("config"), model.get("dataset_version"))[0],
                "mode": pretrained_models.identity(model.get("config"), model.get("dataset_version"))[1],
                "gate": gate and {key: gate.get(key) for key in ("passed", "reasons", "cer", "rtf", "p95_sec", "at")},
                "current": current,
                "approved": current and bool(listening) and listening["passed"] and listening["baseline"] == state["prod"],
                "attempt": self._attempt(model["model_id"], evaluating),
                "recheck": studio_guide.recheck_reason(self.project, model, state["prod"]),
                "run": studio_guide.checkpoint_run(self.project, model),
                "listening_refused": studio_guide.refusal(self.project, model),
            })
        status = {
            "recordings": {
                kind: {"done": len(self._recorded(kind)), "total": len(self._sentences(kind))} for kind in ("ref", "eval", "train")
            },
            "minimum": MIN_TRAIN,
            "missing": self.missing(),
            "reference_problem": self.reference_problem(),
            "work": self.work.report() if self.work else None,
            "serving": {key: state[key] for key in ("prod", "previous_prod", "canary")},
            "models": models,
        }
        return {**status, "guide": studio_guide.build(self.project, status)}

    def _attempt(self, model: str, evaluating: bool) -> dict | None:
        """판정까지 가지 못한 마지막 자동 평가. 끝난 평가는 gate 에 있다."""
        found = attempts.last(self.project, model, evaluating)
        return found and {key: found[key] for key in ("state", "phase", "at", "message", "action")}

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

    def train(self, body: bytes = b"") -> dict:
        """학습 시작(또는 Zero-Shot 모델 등록). 본문이 있으면 {model_profile, mode, options, parent_run_id, dataset_id, engine} 로 고른다.

        dataset_id 를 주면 새 녹음을 검사해 넣지 않고 parent_run_id 가 학습한 그 스냅샷으로 다시 학습한다.
        """
        fields: dict = {}
        if body and body.strip():
            try:
                loaded = json.loads(body.decode("utf-8-sig"))
            except (UnicodeDecodeError, ValueError) as exc:
                raise Problem(422, f"본문을 JSON 으로 읽을 수 없다: {type(exc).__name__}: {exc}") from exc
            if not isinstance(loaded, dict):
                raise Problem(422, "본문은 JSON 객체여야 한다.")
            fields = loaded
        unknown = sorted(set(fields) - {"model_profile", "mode", "options", "parent_run_id", "dataset_id", "engine"})
        if unknown:
            raise Problem(422, "모르는 항목이다: " + ", ".join(unknown))
        configured = (self.project.config.get("engine") or {}).get("model_profile") if isinstance(self.project.config.get("engine"), dict) else None
        try:
            profile_id = pretrained_models.resolve_profile_id(fields.get("model_profile") or configured)
        except pretrained_models.ProfileError as exc:
            raise Problem(422, str(exc)) from exc
        profile = pretrained_models.profile(profile_id)
        mode = fields.get("mode") or "finetune"
        if mode not in pretrained_models.MODES:
            raise Problem(422, f"모드는 {' 또는 '.join(pretrained_models.MODES)} 여야 한다: {mode}")
        extra = self._training_options(fields) if mode == "finetune" else []
        if mode == "zero-shot" and (given := sorted(set(fields) & {"options", "parent_run_id", "dataset_id", "engine"})):
            raise Problem(422, "학습하지 않는 모드에서는 쓸 수 없는 항목이다: " + ", ".join(given))
        if mode == "zero-shot":
            if not profile["supports_zero_shot"]:
                raise Problem(422, f"이 프로필은 Zero-Shot 을 지원하지 않는다: {profile_id}")
            return self._zero_shot(profile)
        if not profile["supports_finetune"]:
            raise Problem(400, pretrained_models.finetune_unsupported_message(profile_id))
        bundle = self._parent_bundle(fields)
        if missing := self.missing(training=bundle is None):
            raise Problem(409, "먼저 녹음할 것이 있다: " + ", ".join(missing))
        if problem := self.reference_problem():
            raise Problem(409, f"참조 음성을 바꾼 뒤 학습한다. 다시 녹음하거나 반영한 학습 녹음에서 고른다: {problem}")
        command = self._command("retrain_job.py", "--pause-gateway", "--model-profile", profile_id, *extra)
        if bundle:
            return self._start("train", [*command, "--bundle", str(bundle)])
        return self._start("train", self._command("intake.py"), command)

    def _parent_bundle(self, fields: dict) -> Path | None:
        """dataset_id 가 있으면 출발한 실행이 학습한 스냅샷의 번들."""
        if fields.get("dataset_id") is None:
            return None
        if fields.get("parent_run_id") is None:
            raise Problem(422, "dataset_id 는 parent_run_id 와 함께 준다.")
        import studio_workbench

        _folder, job = studio_workbench._run_job(self.project, fields["parent_run_id"])
        if fields["dataset_id"] != job.get("dataset_version"):
            raise Problem(422, "dataset_id 가 출발한 실행이 학습한 데이터와 다르다.")
        bundle = studio_workbench.parent_bundle(self.project, job)
        if bundle is None:
            raise Problem(409, "그 실행이 학습한 데이터 스냅샷이 남아 있지 않다. 지금 녹음으로 다시 학습한다.")
        return bundle

    def training_backend(self) -> TrainingBackend:
        try:
            return build_training_backend()
        except ValueError as exc:
            raise Problem(409, str(exc)) from exc

    def _training_options(self, fields: dict) -> list[str]:
        """학습 옵션을 지금 엔진의 선언으로 검사하고, retrain_job.py 에 넘길 인자로 바꾼다.

        명령에 들어가는 것은 검사를 거친 숫자·참거짓·선택지와, 실제로 있는 실행의 이름뿐이다.
        """
        arguments: list[str] = []
        if "engine" in fields and fields["engine"] != (now := self.training_backend().backend_id):
            raise Problem(422, f"지금 학습에 쓰는 엔진은 {now} 이다. 화면을 새로 고친 뒤 다시 한다.")
        if "options" in fields:
            try:
                values = self.training_backend().validate_options(self.project, fields["options"])
            except OptionsError as exc:
                raise Problem(422, str(exc), code="invalid_options", details=exc.errors,
                              issues=[issue._asdict() for issue in exc.issues]) from exc
            arguments += ["--options", json.dumps({name: values[name] for name in fields["options"]})]
        if (parent := fields.get("parent_run_id")) is not None:
            if not isinstance(parent, str) or not registry.run_exists(self.project, parent):
                raise Problem(422, "parent_run_id 는 있는 실행의 이름이어야 한다.")
            arguments += ["--parent-run", parent]
        return arguments

    def _zero_shot(self, profile: dict) -> dict:
        """사전 학습 가중치를 그대로 Zero-Shot 모델로 등록한다(학습 없음)."""
        inspected = pretrained_models.inspect_profile(profile["id"], project=self.project)
        if not inspected["zero_shot_ready"]:
            raise Problem(
                409,
                f"사전 학습 가중치가 없다({profile['id']}): 누락 {', '.join(inspected['missing_zero_shot'])} · "
                f"경로 {inspected['resolved_dir']} · 확인 명령 {inspected['check_command']} · "
                f"Windows 기본 경로 예 {inspected['v5_doc_dir_windows'] if profile['pretrained_dir'] == 'gsv-v5-pretrained' else inspected['doc_root_windows']}",
                details=inspected["missing_zero_shot"],
            )
        if not self._recorded("ref"):
            raise Problem(409, "먼저 녹음할 것이 있다: 참조 음성 1개")
        model_id = inspected["zero_shot_model_id"]
        if self.project.model(model_id).exists():
            return {
                "kind": "zero-shot", "running": False, "code": 0, "stopped": False,
                "started_at": None, "lines": [f"이미 등록된 Zero-Shot 모델이다: {model_id}"],
                "already": True, "model_id": model_id,
            }
        state = registry.load_state(self.project)
        arguments = ["register", model_id, "--model-profile", profile["id"], "--mode", "zero-shot"]
        if not state["prod"]:
            arguments.append("--prod")
        report = self._start("zero-shot", self._command("promote.py", *arguments))
        return {**report, "already": False, "model_id": model_id}

    def _model(self, model: str) -> Path:
        """등록된 모델 폴더. 없거나 형식이 틀린 모델 id 는 404 다(L5)."""
        try:
            folder = self.project.model(model)
        except registry.InputError as exc:
            raise Problem(404, f"등록되지 않은 모델이다: {model}", code="not_found") from exc
        if not (folder / "manifest.json").is_file():
            raise Problem(404, f"등록되지 않은 모델이다: {model}", code="not_found")
        return folder

    def evaluate(self, model: str) -> dict:
        self._model(model)
        return self._start("evaluate", self._command("gate_check.py", model, "--pause-gateway"))

    def stop(self) -> dict:
        if not self.running:
            raise Problem(409, "돌고 있는 작업이 없다.")
        self.work.stop()
        return self.work.report()

    # --- 듣고 바꾸기 ---

    def _gate_folder(self, model: str) -> Path:
        self._model(model)
        gate = registry.load_manifest(self.project, model)["eval_summary"].get("gate")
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
        """청취 결과를 검증하고 승인한 뒤에만 eval_results.json 을 바꿔 끼운다(L3)."""
        folder = self._gate_folder(model)
        try:
            text = results.decode("utf-8-sig")
            data = json.loads(text)
        except (UnicodeDecodeError, ValueError) as exc:
            raise Problem(422, f"승인 결과 JSON 을 읽을 수 없다: {type(exc).__name__}: {exc}") from exc
        if not isinstance(data, dict):
            raise Problem(422, "승인 결과는 JSON 객체여야 한다.")
        gate_at = registry.load_manifest(self.project, model)["eval_summary"]["gate"].get("at", "")
        path = folder / "eval_results.json"
        part = folder / "eval_results.json.part"
        write_atomic(part, text if text.endswith("\n") else text + "\n")
        try:
            message = self._promote("approve", model, "--results", str(part))
        except BaseException as exc:
            part.unlink(missing_ok=True)
            if isinstance(exc, Problem):
                studio_guide.remember_refusal(self.project, model, gate_at, str(exc))
            raise
        studio_guide.remember_refusal(self.project, model, gate_at, None)
        os.replace(part, path)  # 검증·승인이 끝난 뒤에만 정본을 바꾼다
        return {"message": message}

    def promote(self, model: str) -> dict:
        """승인을 먼저 확인하므로, 카나리는 승격 규칙을 지키려고 잠깐만 거친다."""
        self._model(model)
        state = registry.load_state(self.project)
        promote.require(self.project, model, state["prod"], "gate", "listening")
        said = []
        if state["canary"] != model or not state["canary_weight"]:
            said.append(self._promote("canary", model, "--weight", "10"))
        said.append(self._promote("promote", model))
        return {"message": "\n".join(said)}

    # --- 심화 워크벤치 (Phase 1: 프리셋·서빙 상태) ---

    def presets(self) -> dict:
        path = self.project.data / "studio" / "engine-presets.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        return {"presets": data if isinstance(data, dict) else {}}

    def save_preset(self, body: bytes) -> dict:
        """엔진 옵션 초안을 그 엔진의 options_schema 로 검증해 data/studio/engine-presets.json 에 둔다."""
        try:
            fields = json.loads(body.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise Problem(422, f"본문이 JSON 이 아니다: {exc}") from exc
        if not isinstance(fields, dict):
            raise Problem(422, "본문은 JSON 객체여야 한다.")
        unknown = sorted(set(fields) - {"engine_id", "options"})
        if unknown:
            raise Problem(422, f"알 수 없는 요청 항목이다: {', '.join(unknown)}")
        engine_id, options = fields.get("engine_id"), fields.get("options", {})
        if not isinstance(engine_id, str) or not engine_id:
            raise Problem(422, "engine_id 는 비어 있지 않은 문자열이어야 한다.")
        if not isinstance(options, dict):
            raise Problem(422, "options 는 JSON 객체여야 한다.")
        engine_obj = self.controller.registry.find(engine_id) if self.controller is not None else None
        if engine_obj is None:
            raise Problem(404, f"등록되지 않은 엔진이다: {engine_id}", code="engine_not_found")
        try:
            validated = engine_obj.validate_options(options)
        except EngineInputError as exc:
            raise Problem(422, str(exc), details=getattr(exc, "details", None)) from exc
        with self.busy:
            presets = self.presets()["presets"]
            presets[engine_id] = validated
            path = self.project.data / "studio" / "engine-presets.json"
            write_atomic(path, json.dumps(presets, ensure_ascii=False, indent=1) + "\n")
        return {"engine_id": engine_id, "options": validated, "saved": True}

    def serving(self) -> dict:
        state = registry.load_state(self.project)
        return {
            "serving": {
                key: state[key]
                for key in ("prod", "previous_prod", "canary", "canary_weight", "force_target", "revision")
            },
            "events": registry.events(self.project)[-10:],
            "requests": promote.summarize_requests(self.project),
            "work": self.work.report() if self.work else None,
        }
