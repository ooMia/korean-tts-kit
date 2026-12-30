#!/usr/bin/env python3
"""학습·점검 백엔드가 지켜야 하는 공통 계약. 추론 계약(engines/base.py)의 학습 쪽 짝이다.

- 표준 라이브러리만 쓴다. 엔진 이름, 폴더 구조, 가중치 파일 이름은 각 어댑터 안에만 둔다.
- 부르는 쪽(scripts/ready_check.py, scripts/retrain_job.py)은 이 계약만 본다. 어댑터는
  engines/registry.py 의 build_training_backend() 가 고른다.
- 사용자에게 보이는 글(Check.detail·action, Problem.message, TrainingPlan.lines, 예외 문구)에는 엔진 이름과 내부
  경로를 넣지 않는다. 진단에 필요한 내부 이름은 internal 과 debug() 로만 내보내고, --verbose 일 때만 보인다.
"""

from __future__ import annotations

import re
import shutil
from abc import ABC, abstractmethod
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

from engines.training_options import OptionPreset, OptionRule, OptionSpec, options_document, validate

REPO_ROOT = Path(__file__).resolve().parent.parent
PREPARE_COMMAND = "docker compose up --build -d"  # 이미지 하나에 코드, 사전 학습 모델, 의존성이 모두 들어 있다


def hide_places(text: str, root: Path | None, engine: Path | None = None) -> str:
    """이 PC 의 폴더 위치를 뺀다. 프로젝트 안은 data/… 처럼 상대 경로로, 엔진 폴더 안은 <엔진 파일>로 바뀐다."""
    for folder in dict.fromkeys(str(place) for place in (root, REPO_ROOT) if place):
        text = re.sub(re.escape(folder) + r"[\\/]", "", text)
        text = re.sub(re.escape(folder) + r"(?![\w.-])", "프로젝트 폴더", text)
    return re.sub(re.escape(str(engine)) + r"""[^\s"',:)]*""", "<엔진 파일>", text) if engine else text


class TrainingUnavailable(Exception):
    """이 백엔드로는 학습할 수 없다. 문구는 그대로 사용자에게 보인다."""


class Check(NamedTuple):
    """점검 하나의 결과.

    status 는 pass(재서 됨), fail(재서 안 됨), unknown(재지 못해 막음), note(재지 못했거나 아직 없지만 막지 않음)이다.
    internal 은 --verbose 에서만 보이는 내부 이름과 경로다.
    """

    id: str
    label: str
    status: str
    detail: str
    code: str | None = None
    action: str | None = None
    internal: str | None = None


class Problem(NamedTuple):
    """학습을 시작하지 못하게 하는 것 하나."""

    message: str
    internal: str | None = None


class TrainingRequest(NamedTuple):
    """학습 한 번에 필요한 것. 엔진을 모르는 값만 담는다."""

    project: Any  # scripts/registry.py 의 Project
    snapshot: Path
    bundle: dict
    checkpoint_every: int | None = None
    model_profile: str | None = None
    style_checkpoint_every: int | None = None  # 말투 학습만 따로 정한 간격. 없으면 설정을 따른다
    options: dict | None = None  # validate_options() 를 거친 학습 옵션. 없으면 설정을 따른다
    parent_run_id: str | None = None  # 어느 실행의 조건에서 출발했는지


class TrainingPlan(NamedTuple):
    """실행하지 않고 보여 주는 계획."""

    lines: tuple[str, ...]
    problems: tuple[Problem, ...]


class TrainingBackend(ABC):
    """학습 백엔드 하나가 구현하는 계약."""

    backend_id: str = ""  # --verbose 에서만 보인다
    trains: bool = True  # 실제로 학습할 수 있는지. False 면 점검이 '준비됐다'고 말하지 않는다
    private_env: tuple[str, ...] = ()  # 드라이런의 자식 프로세스에 넘기지 않을 환경 변수

    def __init__(self) -> None:
        self.debug: Callable[[str], None] = lambda _text: None

    # --- 계약 ---

    @abstractmethod
    def check_env(self, project: Any) -> list[Check]:
        """이 자리에서 학습할 수 있는지 고치는 순서대로 본다. 아무것도 바꾸거나 내려받지 않는다."""

    @abstractmethod
    def problems(self, request: TrainingRequest) -> list[Problem]:
        """학습하기 전에 갖춰야 하는데 없는 것. 비어 있으면 시작할 수 있다."""

    @abstractmethod
    def dry_run(self, request: TrainingRequest) -> TrainingPlan:
        """무엇을 어떤 순서로 할지. 학습하지 않고 파일도 만들지 않는다."""

    @abstractmethod
    def train(self, request: TrainingRequest) -> str:
        """학습하고 시험 합성까지 되면 staging 으로 등록한 뒤 모델 이름을 돌려준다. GPU 잠금은 부르는 쪽이 잡는다."""

    def prepare_command(self) -> str:
        """이 백엔드가 쓰는 코드, 모델, 의존성을 준비하는 명령 한 줄."""
        return PREPARE_COMMAND

    # --- 선택. 기본 동작이 있다 ---

    def style_losses(self, project: Any, model_profile: str | None, takes: dict[str, tuple[Path, str]], weights: dict[str, Path],
                     folder: Path) -> dict[str, dict]:
        """학습하지 않은 녹음에서 말투 가중치마다 잰 {loss, top3, tokens}. 재지 못하면 RuntimeError. GPU 잠금은 부르는 쪽이 잡는다."""
        raise RuntimeError("이 학습 백엔드는 토큰 손실을 재지 않는다")

    def options_schema(self, project: Any) -> tuple[OptionSpec, ...]:
        """화면과 명령에서 바꿀 수 있는 학습 옵션. 선언하지 않은 것은 받지 않는다."""
        return ()

    def option_presets(self, project: Any) -> tuple[OptionPreset, ...]:
        """자주 쓰는 옵션 조합."""
        return ()

    def option_rules(self) -> tuple[OptionRule, ...]:
        """하나씩 보면 맞지만 함께 쓸 수 없는 값의 조건."""
        return ()

    def options_document(self, project: Any) -> dict[str, Any]:
        """이 엔진의 학습 옵션 전체를 적은 JSON Schema. 화면과 서버가 같은 것을 본다."""
        return options_document(self.options_schema(project), self.option_rules())

    def validate_options(self, project: Any, options: Any) -> dict[str, Any]:
        """옵션을 이 엔진의 선언으로 검사하고 기본값을 채운다. 맞지 않으면 OptionsError."""
        return validate(self.options_schema(project), options, self.option_rules())

    def check_profile(self, project: Any, model_profile: str | None) -> None:
        """이 프로필로 학습할 수 없으면 입력 오류를 낸다. 데이터를 읽기 전에 부른다."""

    def rehearsal_config(self, project: Any, folder: Path) -> dict:
        """드라이런이 쓸 설정. 진짜 엔진 자리를 folder 안의 빈 파일로 바꾼다."""
        return dict(project.config)

    def public(self, project: Any, text: str) -> str:
        """예외 문구처럼 내용을 미리 알 수 없는 글에서 이 PC 의 폴더 위치를 뺀다. data/… 처럼 상대 경로만 남는다.

        고정된 문구의 엔진 이름은 지우지 않는다. 그런 문구는 처음부터 쓰지 않아야 하고, 테스트가 잡아야 한다.
        """
        return hide_places(text, project.root, engine=getattr(project, "sovits_root", None))


# --- 어댑터가 함께 쓰는 것 --------------------------------------------------------------------


def disk_check(project: Any, need_gb: float) -> Check:
    """data/ 와 models/ 가 있는 드라이브 가운데 더 좁은 쪽을 본다."""
    smallest = None
    for place in (project.data, project.models):
        folder = place
        while not folder.exists():
            folder = folder.parent
        try:
            free = shutil.disk_usage(folder).free / 1024**3
        except OSError as exc:
            return Check("disk", "디스크", "unknown", f"{place.name}/ 폴더의 디스크 여유를 재지 못했다({type(exc).__name__})", "undetermined",
                         f"{place.name}/ 폴더를 읽을 수 있게 한다.", str(exc))
        smallest = min(filter(None, (smallest, (free, place.name))))
    free, name = smallest
    detail = f"{name}/ 폴더의 드라이브 여유 {free:.1f}GB(기준 {need_gb}GB, 재 본 값이 아니라 여유 있게 잡은 값)"
    if free < need_gb:
        return Check("disk", "디스크", "fail", detail, "disk_low", f"{name}/ 폴더가 있는 드라이브를 {need_gb - free:.1f}GB 이상 비운다.")
    return Check("disk", "디스크", "pass", detail)


# --- 학습하지 않는 백엔드 ---------------------------------------------------------------------

USE_DEFAULT = "환경 변수 TTS_BACKEND 를 비우고(또는 default 로 두고) 다시 실행한다."


class MockTrainingBackend(TrainingBackend):
    """시험용. GPU 와 모델 없이 점검과 드라이런의 흐름만 확인한다. 가짜 모델을 등록하지 않으려고 학습은 거절한다."""

    backend_id = "mock"
    trains = False

    def check_env(self, project: Any) -> list[Check]:
        return [Check("backend", "학습 백엔드", "note", "시험용이라 GPU 와 모델을 보지 않았고 학습도 하지 않는다", "backend_mock")]

    def problems(self, request: TrainingRequest) -> list[Problem]:
        return []

    def dry_run(self, request: TrainingRequest) -> TrainingPlan:
        count = sum(item["split"] == "train" for item in request.bundle["artifacts"])
        return TrainingPlan((f"데이터  {request.snapshot.name}: 학습 {count}개", "시험용 백엔드라 실제로 학습하지 않는다."), ())

    def train(self, request: TrainingRequest) -> str:
        raise TrainingUnavailable(f"시험용 백엔드는 학습하지 않는다. {USE_DEFAULT}")


class ExternalTrainingBackend(TrainingBackend):
    """합성을 외부 HTTP 서비스에 맡긴 경우. 그 서비스의 학습 기능은 이 계약에 없다."""

    backend_id = "http-vendor"
    trains = False
    message = "외부 합성 서비스를 쓰는 설정에서는 이 PC 에서 학습할 수 없다"

    def check_env(self, project: Any) -> list[Check]:
        return [Check("backend", "학습 백엔드", "fail", self.message, "backend_unsupported", USE_DEFAULT)]

    def check_profile(self, project: Any, model_profile: str | None) -> None:
        raise TrainingUnavailable(f"{self.message}. {USE_DEFAULT}")

    def problems(self, request: TrainingRequest) -> list[Problem]:
        return [Problem(f"{self.message}. {USE_DEFAULT}")]

    def dry_run(self, request: TrainingRequest) -> TrainingPlan:
        return TrainingPlan((), tuple(self.problems(request)))

    def train(self, request: TrainingRequest) -> str:
        raise TrainingUnavailable(f"{self.message}. {USE_DEFAULT}")
