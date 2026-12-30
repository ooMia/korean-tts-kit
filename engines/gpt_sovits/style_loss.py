#!/usr/bin/env python3
"""학습에 넣지 않은 본인 녹음을 말투 가중치가 얼마나 잘 예측하는지 잰다. 새 문장에서의 손실이다.

upstream 의 학습기는 검증을 하지 않으므로, 학습이 쓰는 준비 스크립트로 평가 문장의 토큰을 뽑고 학습과 같은 계산
(forward_old)을 가중치마다 한 번씩 돌린다. 값이 낮다고 듣기 좋은 것은 아니어서 참고로만 쓴다. 재지 못해도 비교는 계속한다.

  measure()   scripts/ 쪽에서 부른다. 준비 스크립트와 이 파일을 엔진 폴더에서 차례로 실행한다
  main()      엔진의 파이썬으로 실행된다. torch 와 엔진 코드는 여기서만 불러온다
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

TIMEOUT_SEC = 1800  # 준비와 계산을 합한 시간


def measure(root: Path, environment: dict[str, str], takes: dict[str, tuple[Path, str]], weights: dict[str, Path], folder: Path,
            debug: Callable[[str], None]) -> dict[str, dict]:
    """{이름: {loss, top3, tokens}}. 하나라도 실패하면 RuntimeError. environment 의 inp_text 와 opt_dir 은 folder 를 가리킨다."""
    rows = [f"{path}|me|ko|{text}\n" for path, text in takes.values()]
    (folder / "eval.list").write_text("".join(rows), encoding="utf-8", newline="\n")
    request = {"text": str(folder / "2-name2text-0.txt"), "semantic": str(folder / "6-name2semantic-0.tsv"),
               "out": str(folder / "losses.json"), "count": len(takes), "weights": {name: str(path) for name, path in weights.items()}}
    (folder / "request.json").write_text(json.dumps(request), encoding="utf-8")
    prepare = "GPT_SoVITS/prepare_datasets"
    commands = [[f"{prepare}/{name}"] for name in ("1-get-text.py", "2-get-hubert-wav32k.py", "3-get-semantic.py")]
    deadline = time.monotonic() + TIMEOUT_SEC
    log = folder / "style_loss.log"
    with open(log, "wb") as output:
        for command in [*commands, [str(Path(__file__).resolve()), str(folder / "request.json")]]:
            debug(" ".join(command))
            try:
                code = subprocess.run([sys.executable, "-s", *command], cwd=root, env=environment, stdin=subprocess.DEVNULL,
                                      stdout=output, stderr=output, timeout=max(1.0, deadline - time.monotonic())).returncode
            except subprocess.TimeoutExpired:
                raise RuntimeError(f"{TIMEOUT_SEC // 60}분 안에 끝나지 않았다") from None
            if code:
                raise RuntimeError(f"종료 코드 {code}")
    return json.loads(Path(request["out"]).read_text(encoding="utf-8"))


def main() -> None:
    import torch
    from AR.models.t2s_lightning_module import Text2SemanticLightningModule
    from text import cleaned_text_to_sequence
    import os

    request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    read = lambda key: [line.split("\t") for line in Path(request[key]).read_text(encoding="utf-8").splitlines() if line.strip()]  # noqa: E731
    phones = {row[0]: cleaned_text_to_sequence(row[1].split(" "), os.environ["version"]) for row in read("text")}
    tokens = {row[0]: [int(token) for token in row[1].split(" ")] for row in read("semantic")}
    names = sorted(set(phones) & set(tokens))
    if len(names) != request["count"]:  # 준비 스크립트는 녹음 하나가 실패해도 정상 종료한다
        sys.exit(f"{request['count']}개 가운데 {len(names)}개만 준비됐다")
    device = "cuda" if torch.cuda.is_available() else "cpu"
    found = {}
    for label, path in request["weights"].items():
        saved = torch.load(path, map_location="cpu", weights_only=False)
        module = Text2SemanticLightningModule(saved["config"], "****", is_train=False)
        module.load_state_dict(saved["weight"])
        model = module.float().eval().to(device).model
        loss = right = predicted = counted = 0.0
        with torch.no_grad():
            for name in names:  # 길이를 맞추는 빈칸이 끼지 않게 하나씩 넣는다
                x, y = (torch.tensor([values[name]], device=device) for values in (phones, tokens))
                bert = torch.zeros((1, 1024, x.shape[1]), device=device)  # 한국어는 학습할 때도 0 이다
                total, top3 = model.forward_old(x, torch.tensor([x.shape[1]], device=device), y, torch.tensor([y.shape[1]], device=device), bert)
                loss, predicted = loss + float(total), predicted + y.shape[1] + 1  # 끝을 알리는 토큰까지 맞힌다
                right, counted = right + float(top3) * y.shape[1], counted + y.shape[1]
        found[label] = {"loss": round(loss / predicted, 4), "top3": round(right / counted, 4), "tokens": int(counted)}
        print(label, found[label], flush=True)
        del module, model
    Path(request["out"]).write_text(json.dumps(found), encoding="utf-8")


if __name__ == "__main__":
    main()
