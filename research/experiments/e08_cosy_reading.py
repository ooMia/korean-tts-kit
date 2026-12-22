"""CosyVoice 공식 전처리가 평가 문장을 어떤 글자로 바꾸는지 본다(음성은 만들지 않는다).

사용법: python e08_cosy_reading.py <frontend_utils.py> <평가 문장 TSV> <wetext-en 캐시>
"""
import csv, importlib.util, inflect, sys
spec = importlib.util.spec_from_file_location("frontend_utils", sys.argv[1]); fu = importlib.util.module_from_spec(spec); spec.loader.exec_module(fu)
from wetext import Normalizer
F = sys.argv[3]
en = Normalizer(F + "/tagger.fst", F + "/verbalizer.fst", lang="en")
p = inflect.engine()
for r in csv.DictReader(open(sys.argv[2], encoding="utf-8-sig"), delimiter="\t"):
    t = r["text"]; assert not fu.contains_chinese(t)
    out = fu.spell_out_number(en.normalize(t), p)
    if out != t: print(r["prompt_id"], t, "\n     ->", out)
