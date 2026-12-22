"""GPT-SoVITS 의 한국어 글자 변환이 평가 문장을 어떻게 읽는지 본다(음성은 만들지 않는다).

사용법: python e07_gsv_reading.py <gsv-space 캐시> <평가 문장 TSV>
"""
import csv, re, sys
sys.path.insert(0, sys.argv[1])
import nltk.corpus, types
# g2pk2 는 영어 단어를 읽을 때만 이 사전을 쓴다. korean.g2p 는 그 전에 라틴 글자를 모두 한글로 바꾸므로 결과에 영향이 없다.
nltk.corpus.cmudict = types.SimpleNamespace(dict=lambda: {})
from text import korean
import fast_langdetect
_detect = fast_langdetect.detect
fast_langdetect.detect = lambda t, model=None, **k: _detect(t, model="lite", **k)  # 큰 판별 모델(126MB) 대신 패키지에 든 작은 모델
from text.LangSegmenter import LangSegmenter
jamo = lambda t: re.sub(r"[^ㄱ-ㅣ]", "", "".join(korean.g2p(t)))
spoken = lambda t: korean._g2p(korean.latin_to_hangul(t))
rows = list(csv.DictReader(open(sys.argv[2], encoding="utf-8-sig"), delimiter="\t"))
wrong = {}
for r in rows:
    reading = r["reading"] or r["text"]
    train_ok = jamo(r["text"]) == jamo(reading)
    parts = LangSegmenter.getTexts(r["text"])
    en = [p["text"].strip() for p in parts if p["lang"] == "en"]
    ko_ok = "".join(jamo(p["text"]) for p in parts if p["lang"] != "en") == jamo(reading) if not en else None
    c = wrong.setdefault(r["category"], [0, 0, 0, 0]); c[0] += 1; c[1] += not train_ok; c[2] += ko_ok is False; c[3] += bool(en)
    if not train_ok or en:
        print(f"{r['prompt_id']} 원문      {r['text']}\n    맞는 읽기 {reading}\n    학습 목록  {spoken(r['text'])}\n    추론(ko)   영어로 넘긴 조각={en} 나머지가 읽기와 같은가={ko_ok}")
print("범주: [문장, 학습 목록에서 읽기와 다름, 추론에서 한국어 부분이 다름, 추론에서 영어로 넘긴 조각이 있음]"); print(wrong)
