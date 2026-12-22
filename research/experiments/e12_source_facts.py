"""문서가 근거로 삼는 외부 코드의 줄이 고정한 버전에 실제로 있는지 확인한다.

사용법: python e12_source_facts.py <캐시 폴더>
"""
import json, re, sys, urllib.request
from pathlib import Path

C = Path(sys.argv[1])
FACTS = [
    ("음성 폴더를 지정하면 목록의 파일 이름만 쓴다", "gptsovits-mirror/GPT_SoVITS/prepare_datasets/2-get-hubert-wav32k.py", r"wav_name = os\.path\.basename\(wav_name\)"),
    ("지정하지 않으면 목록에 적힌 경로를 그대로 연다", "gptsovits-mirror/GPT_SoVITS/prepare_datasets/2-get-hubert-wav32k.py", r"wav_path=wav_name"),
    ("SoVITS 학습은 2-name2text.txt 를 읽는다", "gptsovits-mirror/GPT_SoVITS/module/data_utils.py", r"2-name2text\.txt"),
    ("SoVITS 학습은 4-cnhubert 를 읽는다", "gptsovits-mirror/GPT_SoVITS/module/data_utils.py", r"4-cnhubert"),
    ("SoVITS 학습은 5-wav32k 를 읽는다", "gptsovits-mirror/GPT_SoVITS/module/data_utils.py", r"5-wav32k"),
    ("API 기본 포트는 9880 이다", "gptsovits-mirror/api_v2.py", r"9880"),
    ("API 로 GPT 가중치를 바꾼다", "gptsovits-mirror/api_v2.py", r"/set_gpt_weights"),
    ("API 로 SoVITS 가중치를 바꾼다", "gptsovits-mirror/api_v2.py", r"/set_sovits_weights"),
    ("제작자 Space 는 v2ProPlus 를 쓴다", "gsv-space/inference_webui.py", r"v2Pro/s2Gv2ProPlus\.pth"),
    ("제작자 Space 는 s1v3.ckpt 를 쓴다", "gsv-space/inference_webui.py", r"s1v3\.ckpt"),
    ("참조 음성은 3~10초만 받는다(16kHz 로 48000~160000 표본)", "gsv-space/inference_webui.py", r"wav16k\.shape\[0\] > 160000 or wav16k\.shape\[0\] < 48000"),
    ("'한국어'는 all_ko 로, 글자를 모두 한국어로 읽는다", "gsv-space/inference_webui.py", r'"韩文": "all_ko"'),
    ("'한국어·영어 혼합'은 ko 로, 영어를 따로 읽는다", "gsv-space/inference_webui.py", r'"韩英混合": "ko"'),
    ("SoVITS 학습은 0.6초보다 길고 54초보다 짧은 음성만 쓴다", "gptsovits-mirror/GPT_SoVITS/module/data_utils.py", r"54 > duration > 0\.6"),
    ("SoVITS 학습은 음성이 100개보다 적으면 반복해서 늘린다", "gptsovits-mirror/GPT_SoVITS/module/data_utils.py", r"min_num = 100"),
    ("CosyVoice 는 가중치 파일이 없어도 경고만 한다", "cosyvoice-space/cosyvoice/bin/train.py", r"logging\.warning\('checkpoint \{\} do not exsist!"),
    ("CosyVoice 는 prefetch 를 DataLoader 에 그대로 넘긴다", "cosyvoice-space/cosyvoice/utils/train_utils.py", r"prefetch_factor=args\.prefetch"),
    ("CosyVoice 도구는 목록을 공백으로 나눈다", "cosyvoice-mirror/tools/make_parquet_list.py", r"replace\('\\n', ''\)\.split\(\)"),
    ("CosyVoice 는 text_frontend 를 끌 수 있다", "cosyvoice-space/cosyvoice/cli/cosyvoice.py", r"text_frontend=True"),
]
bad = 0
for claim, name, pattern in FACTS:
    text = (C / name).read_text(encoding="utf-8")
    m = re.search(pattern, text)
    bad += m is None
    print(f"{'확인' if m else '없음'} | {claim} | {name}" + (f":{text[:m.start()].count(chr(10)) + 1}" if m else ""))
print("미리 뽑은 content/speaker/prosody 특징을 읽는 곳:", [p.name for g in ("gptsovits-mirror", "cosyvoice-space") for p in (C / g).rglob("*.py") if re.search(r"features/(content|speaker|prosody)", p.read_text(encoding="utf-8"))])
# 가중치 목록은 고정한 모델 버전에서 바로 읽는다
MODEL = "FunAudioLLM/Fun-CosyVoice3-0.5B-2512/revision/29e01c4e8d000f4bcd70751be16fa94bf3d85a18"
info = json.load(urllib.request.urlopen(f"https://huggingface.co/api/models/{MODEL}", timeout=30))
names = {f["rfilename"] for f in info["siblings"]}
print("CosyVoice3 공식 모델:", info["cardData"]["license"], "|", " ".join(f"{n}={'있음' if n in names else '없음'}" for n in ("llm.pt", "flow.pt", "hift.pt", "hifigan.pt")))
sys.exit(bool(bad))
