"""고정한 버전의 모델 카드에 적힌 가중치 라이선스를 읽는다. 코드의 라이선스는 보지 않는다.

사용법: python e18_weight_licenses.py <캐시 폴더>/licenses
"""
import re, sys
from pathlib import Path

for card in sorted(Path(sys.argv[1]).glob("*.md")):
    text = card.read_text(encoding="utf-8")
    head = re.search(r"\A---\n(.*?)\n---", text, re.S)
    name = re.search(r"^license: *(.+)$", head.group(1), re.M) if head else None
    limits = [i for i, line in enumerate(text.splitlines(), 1) if "academic purposes only" in line]
    print(f"{card.stem} | {name.group(1).strip() if name else '표기 없음'}" + (f" | {limits[0]}번째 줄에 academic purposes only" if limits else ""))
