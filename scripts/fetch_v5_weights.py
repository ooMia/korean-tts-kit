#!/usr/bin/env python3
"""GPT-SoVITS V5 사전학습 가중치를 받는다. V5 이미지를 만들 때(compose.v5.yaml) Dockerfile 이 부른다.

사용 예:
  python scripts/fetch_v5_weights.py <폴더>/gsv-v5-pretrained

- 이미 온전히 받은 파일은 다시 받지 않는다. 받다가 끊기면 반쯤 받은 파일을 남기지 않고 다시 시도한다.
- 끝까지 받았는지 길이로 확인하고, SoVITS 파일은 GPT-SoVITS 가 V5 로 알아보는 파일인지도 확인한다.
- 받는 곳: https://huggingface.co/lj1995/GPT-SoVITS 의 gsv-v5-pretrained/

종료 코드: 0 됨, 1 받지 못했거나 V5 가중치가 아님
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import os
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

REPOSITORY = "lj1995/GPT-SoVITS"
FOLDER = "gsv-v5-pretrained"
# GPT-SoVITS 는 파일 앞 8KB 의 MD5 로 버전을 알아본다(GPT_SoVITS/process_ckpt.py 의 hash_pretrained_dict).
# 값이 다르면 다른 버전으로 잘못 읽으므로 받을 때 확인한다. vocoder 는 버전을 가리지 않아 값이 없다.
WEIGHTS = {
    "s2Gv5turbo.pth": "6bc5cb2a195cc8ec22b2e723cd4d6f47",
    "s2Gv5dev.pth": "c4ce1f839a0d271e41963f9fb16ade76",
    "vocoder.pth": None,
}
HEAD = 8192
ATTEMPTS = 5


class Broken(Exception):
    """다시 받아도 나아지지 않는 문제."""


def problem(path: Path, head_md5: str | None) -> str | None:
    """받은 파일을 쓸 수 없으면 그 까닭."""
    with open(path, "rb") as file:
        head = file.read(HEAD)
    if head_md5 is None:
        # torch.save 파일은 ZIP 이거나(PK), 옛 형식이면 pickle(0x80)이다. 안내 페이지를 받은 것이면 여기서 걸린다
        return None if head.startswith((b"PK", b"\x80")) else "PyTorch 가중치 파일이 아니다"
    if (found := hashlib.md5(head).hexdigest()) != head_md5:
        return f"GPT-SoVITS 가 V5 로 알아보는 파일이 아니다(앞 8KB MD5 {found}, 기대 {head_md5})"
    if not zipfile.is_zipfile(path):  # 뒤가 잘리면 ZIP 으로 읽히지 않는다
        return "뒤가 잘렸다"
    return None


def download(url: str, target: Path) -> None:
    part = target.with_name(target.name + ".part")
    try:
        with urllib.request.urlopen(url, timeout=60) as response, open(part, "wb") as file:
            expected = response.headers.get("Content-Length")
            while chunk := response.read(1 << 20):
                file.write(chunk)
        size = part.stat().st_size
        if expected is not None and size != int(expected):
            raise OSError(f"{expected}바이트 가운데 {size}바이트만 받았다")
        os.replace(part, target)
    finally:
        part.unlink(missing_ok=True)


def fetch(name: str, folder: Path, base: str, pause: float = 5.0) -> None:
    target, head_md5 = folder / name, WEIGHTS[name]
    if target.is_file() and problem(target, head_md5) is None:
        print(f"이미 있다: {name}", flush=True)
        return
    for attempt in range(1, ATTEMPTS + 1):
        print(f"받는다: {base}/{name}", flush=True)
        try:
            download(f"{base}/{name}", target)
            break
        except urllib.error.HTTPError as exc:
            if exc.code < 500 and exc.code != 429:
                raise Broken(f"{name}: 서버가 {exc.code} 로 거절했다") from exc
            error: Exception = exc
        except (OSError, http.client.HTTPException) as exc:
            error = exc
        if attempt == ATTEMPTS:
            raise Broken(f"{name}: {ATTEMPTS}번 시도했지만 받지 못했다({error})") from error
        print(f"다시 시도한다({attempt}/{ATTEMPTS}): {error}", flush=True)
        time.sleep(pause * attempt)
    if trouble := problem(target, head_md5):
        target.unlink()
        raise Broken(f"{name}: {trouble}")
    with open(target, "rb") as file:
        print(f"{hashlib.file_digest(file, 'sha256').hexdigest()}  {name}  {target.stat().st_size}바이트", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", type=Path, help=f"받을 폴더. GPT-SoVITS 는 pretrained_models/{FOLDER} 에서 찾는다")
    parser.add_argument("--revision", default="main", help="Hugging Face 의 커밋이나 브랜치 (기본 main)")
    parser.add_argument("--endpoint", default=os.environ.get("HF_ENDPOINT") or "https://huggingface.co", help="받을 서버")
    args = parser.parse_args(argv)
    args.folder.mkdir(parents=True, exist_ok=True)
    base = f"{args.endpoint.rstrip('/')}/{REPOSITORY}/resolve/{args.revision}/{FOLDER}"
    try:
        for name in WEIGHTS:
            fetch(name, args.folder, base)
    except Broken as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
