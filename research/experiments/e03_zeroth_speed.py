"""Zeroth-Korean 1,000개 녹음의 길이와 글자 수로 읽는 속도를 잰다.

stats   저장된 값으로 표를 다시 계산한다(기본, 인터넷 불필요)
collect <출력.json>  Hugging Face 에서 같은 위치의 행을 다시 받아 FLAC 머리 64바이트만 읽고 길이를 잰다
"""
import json, re, statistics as st, sys, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SAVED = Path(__file__).resolve().parents[1] / "data/zeroth_clip_seconds.json"
OFFSETS = [0, 2500, 5000, 7500, 10000, 12500, 15000, 17500, 20000, 22000]


def get(url, headers={}, size=-1):
    for k in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=40) as r:
                return r.read(size)
        except OSError:
            time.sleep(1.5 * (k + 1))
    raise SystemExit("받지 못했다: " + url.split("?")[0])


def rows(offset):
    q = urllib.parse.urlencode(dict(dataset="kresnik/zeroth_korean", config="default", split="train", offset=offset, length=100))
    return json.loads(get("https://datasets-server.huggingface.co/rows?" + q))["rows"]


def measure(r):
    r = r["row"]
    x = int.from_bytes(get(r["audio"][0]["src"], {"Range": "bytes=0-63"}, 64)[18:26], "big")  # FLAC STREAMINFO
    rate = x >> 44
    return dict(spk=r["speaker_id"], id=r["id"], text=r["text"], chars=len(re.sub(r"\s", "", r["text"])), sec=(x & ((1 << 36) - 1)) / rate, rate=rate, ch=((x >> 41) & 7) + 1, bits=((x >> 36) & 31) + 1)


def stats(data):
    sp = sorted(a["chars"] / a["sec"] for a in data)
    q = lambda v, p: v[min(len(v) - 1, int(p * len(v)))]
    print("녹음", len(data), "화자", len({a["spk"] for a in data}), "형식", {(a["rate"], a["ch"], a["bits"]) for a in data})
    print("초당 글자 p5=%.2f 중앙값=%.2f p95=%.2f" % (q(sp, .05), st.median(sp), q(sp, .95)))
    for lo, hi in ((20, 30), (30, 35), (35, 40), (40, 45), (45, 50), (50, 60), (60, 99)):
        v = sorted(a["sec"] for a in data if lo <= a["chars"] < hi)
        print(f"{lo}-{hi - 1}자 n={len(v)} 중앙값 {st.median(v):.2f}초 10초 초과 {100 * sum(x > 10 for x in v) / len(v):.0f}%")
    for hi in (60, 50, 48, 45, 42, 40):
        v = [a["sec"] for a in data if 12 <= a["chars"] <= hi]
        print(f"12-{hi}자 n={len(v)} 10초 초과 {100 * sum(x > 10 for x in v) / len(v):.1f}%")


if sys.argv[1:2] == ["collect"]:
    with ThreadPoolExecutor(5) as ex:
        found = [r for part in ex.map(rows, OFFSETS) for r in part]
    with ThreadPoolExecutor(24) as ex:
        data = list(ex.map(measure, found))
    Path(sys.argv[2]).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    old = {a["id"]: a["sec"] for a in json.loads(SAVED.read_text(encoding="utf-8"))}
    print("저장본과 길이가 같은 녹음", sum(old.get(a["id"]) == a["sec"] for a in data), "/", len(data))
    stats(data)
else:
    stats(json.loads(SAVED.read_text(encoding="utf-8")))
