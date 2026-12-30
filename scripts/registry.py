#!/usr/bin/env python3
"""모델 레지스트리와 서빙 상태. scripts/ 의 다른 스크립트가 함께 쓰는 부분이고 혼자 실행하지는 않는다.

models/<model_id>/{manifest.json, gpt.ckpt, sovits.pth}   등록한 뒤로 가중치는 바뀌지 않는다
models/serving.json                                       지금 무엇을 서비스하는지 정하는 유일한 파일
models/events.jsonl                                       바뀐 기록과 알림. 덧붙이기만 한다

모든 명령의 종료 코드: 0 됨, 1 조건을 통과하지 못했거나 실패, 2 입력 문제, 3 지금은 할 때가 아님
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import signal
import sys
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

try:
    import fcntl

    def _lock(file) -> None:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
except ImportError:  # Windows
    import msvcrt

    def _lock(file) -> None:
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
# engines/ · controller/ (3계층 경계) 와 다른 모듈의 스크립트를 찾을 수 있게 한다.
sys.path.append(str(ROOT))
for folder in ("pipeline", "recorder", "eval-ui"):
    sys.path.append(str(ROOT / folder / "scripts"))

from engines.training_base import hide_places  # noqa: E402
from prepare_prompts import ensure_utf8_stdio, write_atomic  # noqa: E402

SCHEMA = json.loads((ROOT / "models" / "manifest.schema.json").read_text(encoding="utf-8"))
WEIGHTS = {"gpt": "gpt.ckpt", "sovits": "sovits.pth"}
NOTHING_SERVED = {
    "revision": 0,
    "prod": None,
    "previous_prod": None,
    "canary": None,
    "canary_weight": 0,
    "force_target": None,
}


class Stop(Exception):
    """명령을 멈춘다. code 가 종료 코드다."""

    code = 1


class Rejected(Stop):
    """조건을 통과하지 못했거나 실패했다."""


class InputError(Stop):
    """사용자가 고칠 수 있는 입력 문제."""

    code = 2


class NotNow(Stop):
    """잘못된 것은 없지만 지금은 할 때가 아니다."""

    code = 3


class Project:
    """프로젝트 폴더와 설정."""

    def __init__(self, root: Path = ROOT, config: Path = SCRIPTS / "canary.json") -> None:
        self.root = Path(root).resolve()
        self.config_path = Path(config).resolve()
        try:
            self.config = json.loads(Path(config).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise InputError(f"설정을 읽지 못했다: {config} ({exc})") from exc
        self.models = self.root / "models"
        self.data = self.root / "data"
        self.request_log = self.data / "gateway" / "requests.jsonl"  # 게이트웨이가 요청마다 한 줄씩 적는다
        self.sovits_root = (self.root / self.config["gpt_sovits_root"]).resolve()

    def model(self, model_id: str) -> Path:
        if errors := _errors(model_id, SCHEMA["properties"]["model_id"], "model_id"):
            raise InputError(errors[0])
        return self.models / model_id

    def weights(self, model_id: str) -> tuple[Path, Path]:
        """(GPT, SoVITS) 가중치 파일."""
        folder = self.model(model_id)
        return folder / WEIGHTS["gpt"], folder / WEIGHTS["sovits"]


# --- 명령줄 --------------------------------------------------------------------------------


ENV_KIT_ROOT = "TTS_KIT_ROOT"
ROOT_HELP = f"data/ 와 models/ 가 있는 폴더 (기본: 환경 변수 {ENV_KIT_ROOT}, 없으면 이 리포)"


def default_root() -> Path:
    """--root 를 주지 않았을 때의 폴더. 이미지가 환경 변수로 정해 두어 컨테이너 안에서는 경로를 적지 않아도 된다."""
    return Path(os.environ.get(ENV_KIT_ROOT, "").strip() or ROOT)


def make_parser(doc: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=doc, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=default_root(), help=ROOT_HELP)
    parser.add_argument("--config", type=Path, default=SCRIPTS / "canary.json", help="설정 파일 (기본: scripts/canary.json)")
    parser.add_argument("--dry-run", action="store_true", help="검사만 하고 아무것도 바꾸지 않는다")
    return parser


def run(command: Callable[[Project, argparse.Namespace], None], args: argparse.Namespace) -> int:
    ensure_utf8_stdio()
    # 종료 신호를 받거나 터미널이 닫혀도 finally 를 거쳐, 켜 둔 학습기와 엔진을 내리고 끝낸다
    for name in ("SIGTERM", "SIGHUP"):
        number = getattr(signal, name, None)
        if number and signal.getsignal(number) != signal.SIG_IGN:  # nohup 으로 켰으면 그대로 둔다
            signal.signal(number, lambda *_: sys.exit(143))
    project = None
    try:
        project = Project(args.root, args.config)
        command(project, args)
    except Stop as exc:  # 이 PC 의 폴더 위치는 빼고, data/… 처럼 쓰는 사람이 아는 자리만 남긴다
        shown = str(exc) if getattr(args, "verbose", False) else hide_places(str(exc), Path(args.root).resolve(), project and project.sovits_root)
        print(shown, file=sys.stderr)
        return exc.code
    return 0


# --- 파일과 잠금 ---------------------------------------------------------------------------


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        while block := file.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def _patiently(change: Callable[[], object]) -> None:
    """Windows 에서는 백신 검사처럼 누가 파일을 읽고 있는 동안 바꾸거나 옮기지 못한다. 잠시 기다려 다시 해 본다."""
    for delay in (0.1, 0.3, 1.0, 3.0):
        try:
            return change()
        except PermissionError:
            time.sleep(delay)
    change()


def write_json(path: Path, data: dict) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    _patiently(lambda: write_atomic(path, text))


def settle(building: Path, folder: Path, finished: Iterable[Path]) -> None:
    """다 쓴 폴더를 제자리에 놓는다. finished 는 더는 바뀌지 않을 파일이다."""
    for path in finished:
        with contextlib.suppress(OSError):  # 공유 폴더에서는 안 될 수 있다. 바뀌었는지는 체크섬으로 확인한다
            path.chmod(0o444)
    _patiently(lambda: building.rename(folder))


class Lock:
    """다른 프로세스와 겹치지 않게 하는 잠금. 프로세스가 어떻게 끝나든 운영체제가 풀어 준다.

    Docker 의 Windows 공유 폴더에서는 파일 잠금을 믿을 수 없어 임시 폴더에 둔다. 그래서 같은 컨테이너
    안에서만 통한다.
    """

    def __init__(self, project: Project, name: str) -> None:
        key = hashlib.sha256(str(project.root).encode()).hexdigest()[:12]
        self.path = Path(tempfile.gettempdir()) / f"korean-tts-kit-{key}-{name}.lock"
        self.file = None

    def acquire(self, wait: float = 0.0) -> bool:
        deadline = time.monotonic() + wait
        file = open(self.path, "a+b")
        while True:
            try:
                _lock(file)
            except OSError:
                if time.monotonic() >= deadline:
                    file.close()
                    return False
                time.sleep(0.05)
            else:
                self.file = file
                return True

    def release(self) -> None:
        if self.file:
            self.file.close()
            self.file = None

    @contextlib.contextmanager
    def hold(self, wait: float, busy: str) -> Iterator[None]:
        if not self.acquire(wait):
            raise NotNow(busy)
        try:
            yield
        finally:
            self.release()


def _changing(project: Project):
    """상태와 매니페스트를 바꾸는 동안만 잠깐 잡는다. 롤백이 기다리지 않도록 큰 파일은 이 밖에서 다룬다."""
    return Lock(project, "state").hold(10, "다른 명령이 레지스트리를 바꾸고 있다. 잠시 뒤에 다시 실행한다.")


# --- 매니페스트 ----------------------------------------------------------------------------

_TYPES = {"object": dict, "string": str, "boolean": bool, "null": type(None)}


def _errors(value: object, schema: dict, where: str) -> list[str]:
    """JSON Schema 에서 manifest.schema.json 이 쓰는 규칙만 검사한다."""
    types = [schema["type"]] if isinstance(schema.get("type"), str) else schema.get("type", [])
    if types and not any(isinstance(value, _TYPES[name]) for name in types):
        return [f"{where}: {' 또는 '.join(types)} 이어야 한다"]
    if "enum" in schema and value not in schema["enum"]:
        return [f"{where}: {', '.join(schema['enum'])} 가운데 하나여야 한다"]
    if isinstance(value, str) and not re.search(schema.get("pattern", ""), value):
        return [f"{where}: 형식에 맞지 않는다 ({value!r})"]
    if not isinstance(value, dict):
        return []
    known = schema.get("properties", {})
    errors = [f"{where}.{key}: 빠졌다" for key in schema.get("required", []) if key not in value]
    for key, item in value.items():
        if key in known:
            errors += _errors(item, known[key], f"{where}.{key}")
        elif schema.get("additionalProperties") is False:
            errors.append(f"{where}.{key}: 모르는 항목이다")
    return errors


def manifest_errors(manifest: dict) -> list[str]:
    return _errors(manifest, SCHEMA, "manifest")


def _save_manifest(folder: Path, manifest: dict) -> None:
    if errors := manifest_errors(manifest):
        raise InputError("\n".join(errors))
    write_json(folder / "manifest.json", manifest)


def load_manifest(project: Project, model_id: str) -> dict:
    try:
        return json.loads((project.model(model_id) / "manifest.json").read_text(encoding="utf-8"))
    except OSError as exc:
        raise InputError(f"등록되지 않은 모델이다: {model_id}") from exc


def manifests(project: Project) -> list[dict]:
    """등록된 모든 모델. 먼저 등록한 것이 앞이다."""
    found = [json.loads(p.read_text(encoding="utf-8")) for p in project.models.glob("[!.]*/manifest.json")]
    return sorted(found, key=lambda m: (m["created_at"], m["model_id"]))


def register(
    project: Project,
    model_id: str,
    gpt: Path,
    sovits: Path,
    *,
    parent: str | None = None,
    dataset_version: str | None = None,
    config: dict | None = None,
) -> dict:
    """가중치를 복사해 staging 상태로 등록한다. 다 쓴 뒤에 폴더 이름을 바꾸므로 반쯤 쓴 모델은 남지 않는다."""
    folder = project.model(model_id)
    building = project.models / f".{model_id}"
    with Lock(project, "register").hold(600, "다른 모델을 등록하고 있다. 잠시 뒤에 다시 실행한다."):
        if folder.exists():
            raise Rejected(f"이미 등록된 이름이다: {model_id}. 등록한 모델은 바꾸지 않는다.")
        shutil.rmtree(building, ignore_errors=True)
        building.mkdir(parents=True)
        try:
            hashes = {}
            for kind, source in (("gpt", gpt), ("sovits", sovits)):
                target = building / WEIGHTS[kind]
                try:
                    shutil.copyfile(source, target)
                except OSError as exc:
                    raise InputError(f"가중치를 읽지 못했다: {source} ({exc})") from exc
                hashes[kind] = sha256(target)
            manifest = {
                "model_id": model_id,
                "parent_model_id": parent,
                "dataset_version": dataset_version,
                "weights_sha256": hashes,
                "config": config or {},
                "eval_summary": {},
                "status": "staging",
                "created_at": now(),
            }
            _save_manifest(building, manifest)
            with _changing(project):
                settle(building, folder, [building / name for name in WEIGHTS.values()])
                identity = {key: (config or {}).get(key) for key in ("model_profile", "mode") if (config or {}).get(key)}
                log_event(project, "registered", model_id=model_id, dataset_version=dataset_version, **identity)
        except BaseException:
            shutil.rmtree(building, ignore_errors=True)
            raise
    return manifest


def verify_weights(project: Project, model_id: str) -> None:
    """가중치 파일이 등록할 때와 같은지 확인한다."""
    expected = load_manifest(project, model_id)["weights_sha256"]
    for kind, name in WEIGHTS.items():
        path = project.model(model_id) / name
        if not path.is_file() or sha256(path) != expected[kind]:
            raise Rejected(f"등록한 파일과 다르다: {path}. 이 모델은 쓸 수 없다.")


def run_exists(project: Project, run_id: str) -> bool:
    """data/runs/ 에 있는 학습 실행인지. 폴더 밖을 가리키는 이름은 없는 것으로 친다."""
    return bool(re.fullmatch(r"[A-Za-z0-9][\w.-]*", run_id)) and (project.data / "runs" / run_id / "job.json").is_file()


def record_evaluation(project: Project, model_id: str, **results: dict) -> None:
    """eval_summary 에 결과를 적는다. 예: gate={...}"""
    with _changing(project):
        manifest = load_manifest(project, model_id)
        manifest["eval_summary"].update(results)
        _save_manifest(project.model(model_id), manifest)


# --- 서빙 상태와 기록 ----------------------------------------------------------------------


def load_state(project: Project) -> dict:
    path = project.models / "serving.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else dict(NOTHING_SERVED)


def change_state(project: Project, event: str, change: Callable[[dict], dict], **note: object) -> dict:
    """상태를 한 번에 바꾸고 기록한다. change 는 바꿀 값만 돌려주고, 조건이 맞지 않으면 Stop 을 던진다."""
    with _changing(project):
        state = load_state(project)
        state = {**state, **change(state), "revision": state["revision"] + 1}
        write_json(project.models / "serving.json", state)
        for manifest in manifests(project):
            served = {state["canary"]: "canary", state["prod"]: "prod"}.get(manifest["model_id"])
            status = served or ("staging" if manifest["status"] == "staging" else "archived")
            if status != manifest["status"]:
                _save_manifest(project.model(manifest["model_id"]), {**manifest, "status": status})
        log_event(project, event, **note, **state)
    return state


def log_event(project: Project, event: str, **fields: object) -> None:
    project.models.mkdir(parents=True, exist_ok=True)
    with open(project.models / "events.jsonl", "a", encoding="utf-8") as file:
        file.write(json.dumps({"at": now(), "event": event, **fields}, ensure_ascii=False) + "\n")


def events(project: Project) -> list[dict]:
    path = project.models / "events.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
