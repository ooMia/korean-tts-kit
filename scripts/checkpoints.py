#!/usr/bin/env python3
"""학습 중간 체크포인트를 남기고 읽는다. scripts/ 의 다른 스크립트가 함께 쓰는 부분이고 혼자 실행하지는 않는다.

data/runs/<run_id>/checkpoints/
  <학습기가 지은 이름>.pth, .ckpt   학습 도중의 SoVITS, GPT 가중치. 저절로 지우지 않는다
  index.json                       어느 에포크이고 체크섬이 무엇인지, 어느 둘을 짝지어 들어 볼지

말투는 기본으로 에포크마다, 음색은 retrain.checkpoint_every(기본 0)를 켰을 때만 남긴다. 여기 있는 가중치는 등록한 모델이 아니다. 모델로 쓰려면
되감기(rewind)로 새 staging 모델을 만들고 자동 평가를 거친다.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

import registry
from registry import Project, Rejected

INDEX = "index.json"
# GPT-SoVITS 의 s2_train.py 는 <이름>_e<에포크>_s<스텝>.pth, s1_train.py 는 <이름>-e<에포크>.ckpt 로 저장한다
# v3/v4 LoRA(s2_train_v3_lora.py)는 끝에 _l<rank> 가 붙는다: <이름>_e<에포크>_s<스텝>_l32.pth (v5 는 Zero-Shot 전용이라 파인튜닝하지 않는다)
_EPOCH = re.compile(r"_e(\d+)_s(\d+)(?:_l\d+)?\.pth$|-e(\d+)\.ckpt$")
_SHA256: dict[tuple[str, int, int], str] = {}


class Broken(Rejected):
    """목록이 깨졌거나 파일이 목록과 다르다."""


def epoch_of(path: Path) -> tuple[int, int | None]:
    """(에포크, 스텝). 이름에서 알 수 없으면 (-1, None)."""
    found = _EPOCH.search(path.name)
    if not found:
        return -1, None
    return (int(found[1]), int(found[2])) if found[1] else (int(found[3]), None)


def last_of(paths: list[Path]) -> Path:
    """마지막 에포크의 가중치. 같은 에포크가 여럿이면 나중에 쓴 것."""
    return max(paths, key=lambda path: (epoch_of(path)[0], path.stat().st_mtime_ns))


def folder_of(project: Project, run_id: str) -> Path:
    return project.data / "runs" / run_id / "checkpoints"


# --- 남기기 --------------------------------------------------------------------------------


def _copy(source: Path, target: Path) -> None:
    """작업 폴더는 곧 지우므로 되도록 같은 파일을 가리키게 해, 학습 직후 디스크를 두 배로 쓰지 않는다."""
    try:
        os.link(source, target)
    except OSError:  # 하드 링크를 지원하지 않는 공유 폴더
        shutil.copyfile(source, target)


def _pairs(sovits: list[dict], gpt: list[dict], epochs: dict[str, int]) -> list[dict]:
    """SoVITS 마다 진행률(에포크/전체 에포크)이 가장 가까운 GPT 를 짝짓는다. 똑같이 가까우면 더 배운 쪽이다."""
    pairs = []
    for left in sovits if gpt else ():
        done = left["epoch"] / epochs["sovits"]
        right = min(gpt, key=lambda item: (round(abs(item["epoch"] / epochs["gpt"] - done), 9), -item["epoch"]))
        pairs.append({
            "pair_id": f"p-s2e{left['epoch']}_gpte{right['epoch']}",
            "sovits": left["file"],
            "gpt": right["file"],
            "progress": round((done + right["epoch"] / epochs["gpt"]) / 2, 3),
        })
    # 말투만 바꾼 비교. 음색을 마지막 에포크로 고정하므로 소리의 차이는 말투 에포크 때문이다
    if sovits and gpt:
        last, made = max(sovits, key=lambda item: item["epoch"]), {pair["pair_id"] for pair in pairs}
        for right in gpt:
            if (pair_id := f"p-s2e{last['epoch']}_gpte{right['epoch']}") not in made:
                pairs.append({
                    "pair_id": pair_id, "sovits": last["file"], "gpt": right["file"],
                    "progress": round((last["epoch"] / epochs["sovits"] + right["epoch"] / epochs["gpt"]) / 2, 3),
                })
    return sorted(pairs, key=lambda pair: pair["progress"])


def style_pairs(index: dict) -> dict[int, dict]:
    """음색을 마지막으로 고정하고 말투 에포크만 다른 쌍. {말투 에포크: 쌍}"""
    last = max(index["tracks"]["sovits"], key=lambda item: item["epoch"], default=None)
    epochs = {item["file"]: item["epoch"] for item in index["tracks"]["gpt"]}
    return dict(sorted((epochs[pair["gpt"]], pair) for pair in index["pairs"] if last and pair["sovits"] == last["file"]))


def save(project: Project, run_id: str, weights: Path, *, dataset_version: str, every: int, style_every: int | None = None, epochs: dict[str, int]) -> dict:
    """weights 폴더의 가중치를 모두 복사하고 목록을 쓴다. 실패하면 OSError 이고, 반쯤 복사한 폴더는 남기지 않는다."""
    folder = folder_of(project, run_id)
    try:
        folder.mkdir(parents=True)
        tracks: dict[str, list[dict]] = {}
        for track, pattern in (("sovits", "*.pth"), ("gpt", "*.ckpt")):
            tracks[track] = []
            for source in sorted(weights.glob(pattern), key=lambda path: (epoch_of(path), path.name)):
                target = folder / source.name
                _copy(source, target)
                epoch, step = epoch_of(source)
                tracks[track].append({
                    "file": source.name, "epoch": epoch, **({"step": step} if track == "sovits" else {}),
                    "sha256": registry.sha256(target), "size_bytes": target.stat().st_size,
                })
        index = {
            "run_id": run_id,
            "dataset_version": dataset_version,
            "checkpoint_every": every,
            "style_checkpoint_every": every if style_every is None else style_every,
            "created_at": registry.now(),
            "tracks": tracks,
            "pairs": _pairs(tracks["sovits"], tracks["gpt"], epochs),
        }
        registry.write_json(folder / INDEX, index)  # 다 복사한 뒤에 쓰므로 목록이 있으면 파일도 있다
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return index


# --- 읽기 ----------------------------------------------------------------------------------


def load(project: Project, run_id: str) -> dict | None:
    """목록. 체크포인트를 남기지 않은 실행이면 None, 읽을 수 없으면 Broken."""
    path = folder_of(project, run_id) / INDEX
    if not path.is_file():
        return None
    try:
        index = json.loads(path.read_text(encoding="utf-8"))
        if index["run_id"] != run_id:
            raise ValueError(f"다른 실행의 목록이다: {index['run_id']!r}")
        known = {track: {item["file"]: item["sha256"] for item in index["tracks"][track]} for track in ("sovits", "gpt")}
        for names in known.values():
            for name in names:
                if Path(name).name != name or name in ("", ".", ".."):  # 이 폴더 밖의 파일은 읽지 않는다
                    raise ValueError(f"파일 이름이 아니다: {name!r}")
        for pair in index["pairs"]:
            if not isinstance(pair["pair_id"], str) or any(pair[track] not in known[track] for track in known):
                raise ValueError(f"목록에 없는 파일을 가리키는 쌍: {pair.get('pair_id')!r}")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise Broken(f"체크포인트 목록을 읽을 수 없다: {run_id}/checkpoints/{INDEX} ({type(exc).__name__}: {exc})") from exc
    return index


def find(index: dict | None, pair_id: str) -> dict | None:
    return next((pair for pair in (index or {}).get("pairs", []) if pair["pair_id"] == pair_id), None)


def recorded(index: dict, pair: dict) -> dict[str, dict]:
    """쌍의 GPT, SoVITS 파일에 대해 목록에 적힌 것."""
    return {track: next(item for item in index["tracks"][track] if item["file"] == pair[track]) for track in ("gpt", "sovits")}


def _sha256(path: Path) -> str:
    """화면을 그릴 때마다 수백 MB 를 다시 읽지 않도록 크기와 수정 시각이 같으면 앞서 계산한 값을 쓴다."""
    stat = os.stat(path)
    key = str(path), stat.st_size, stat.st_mtime_ns
    if key not in _SHA256:
        _SHA256[key] = registry.sha256(path)
    return _SHA256[key]


def state(project: Project, index: dict) -> list[dict]:
    """쌍마다 파일이 있는지와 목록의 체크섬과 같은지."""
    folder = folder_of(project, index["run_id"])
    pairs = []
    for pair in index["pairs"]:
        items = recorded(index, pair)
        present = all((folder / item["file"]).is_file() for item in items.values())
        try:
            same = present and all(_sha256(folder / item["file"]) == item["sha256"] for item in items.values())
        except OSError:
            same = False
        pairs.append({**pair, "files_present": present, "sha_ok": same})
    return pairs


def verify(project: Project, index: dict, pair: dict) -> tuple[Path, Path]:
    """(GPT, SoVITS) 가중치 파일. 쓰기 직전이므로 체크섬을 언제나 다시 계산한다. 다르면 Broken."""
    folder = folder_of(project, index["run_id"])
    items = recorded(index, pair)
    for item in items.values():
        path = folder / item["file"]
        if not path.is_file() or registry.sha256(path) != item["sha256"]:
            raise Broken(f"학습할 때 남긴 파일과 다르다: {path.name}. 이 체크포인트는 쓸 수 없다.")
    return folder / items["gpt"]["file"], folder / items["sovits"]["file"]
