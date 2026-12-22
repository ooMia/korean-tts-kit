"""Zeroth-Korean 공식 압축 파일의 폴더 구조를 앞부분 40MB 로 확인한다.

사용법: python e15_zeroth_archive.py <캐시>/zeroth-part/part.tgz
"""
import sys, tarfile
from collections import Counter
from pathlib import PurePosixPath

files, scripts = Counter(), []
try:
    with tarfile.open(sys.argv[1], "r|gz") as t:
        for m in t:
            p = PurePosixPath(m.name)
            if m.isfile():
                files[p.suffix or "확장자 없음", len(p.parts) - 1] += 1
            if p.name.endswith(".trans.txt"):
                scripts.append(p)
except (EOFError, tarfile.ReadError):
    pass  # 앞부분만 받았으므로 끝이 잘려 있다
for (suffix, depth), n in sorted(files.items(), key=lambda x: -x[1]):
    print(f"{suffix} 파일 {n}개, 폴더 깊이 {depth}")
print("전사문", len(scripts), "개, 예:", scripts[0])
print("이름이 폴더와 맞는 전사문:", sum(p.name == f"{p.parts[2]}_{p.parts[1]}.trans.txt" for p in scripts))
print("한 단계 폴더의 *.trans.txt 로 찾을 수 있는 전사문:", sum(len(p.parts) == 2 for p in scripts))
