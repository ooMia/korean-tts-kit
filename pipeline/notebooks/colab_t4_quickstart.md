# Colab T4(15GB) 오프로드 런북 — Fun-CosyVoice3-0.5B

이 문서는 **로컬 Windows + 8GB VRAM에서 풀 파인튜닝이 버거울 때 Colab T4(15GB)로 짧게 넘기는** 절차를 셀 단위로 정리한 마크다운 런북이다. 실제 `.ipynb` 가 아니라 diff·검수가 쉬운 문서로 둔다.

> ⚠️ **검증 범위 안내**: 아래 코드 셀은 이 저장소 작업 환경에 GPU가 없어 **실제 GPU에서 실행해 검증하지 않았다.** 명령과 경로는 FunAudioLLM/CosyVoice 공식 README·`examples/libritts/cosyvoice3/run.sh` 를 참고해 작성했으며, 패키지 버전·저장소 변경으로 달라질 수 있다. 실행 시점에 공식 저장소에서 다시 확인한다. VRAM 수치·소요 시간은 실측값이 아니라 추정이다.
>
> **실행 순서**: 먼저 0–2절과 5절만 실행해 학습하지 않은 모델을 로컬의 GPT-SoVITS 기준선과 비교한다. CosyVoice3가 더 나을 때만 3·4·6절의 학습으로 넘어간다.
>
> Colab은 개인 음성 파일을 다루는 임시 런타임이므로, 작업이 끝나면 런타임을 삭제하고 실제 음성·전사문은 저장소에 넣지 않는다(`data/` 는 `.gitignore` 대상).

## 0. 준비와 GPU 확인

```python
# [셀 1 · 미검증] T4 15GB인지 확인
!nvidia-smi
import torch
print("torch", torch.__version__, "cuda", torch.cuda.is_available())
print("device", torch.cuda.get_device_name(0), "vram GB",
      round(torch.cuda.get_device_properties(0).total_memory / 1024**3, 1))
```

- 목표: `Tesla T4`, 약 15GB. 다른 GPU가 잡히면 이 런북의 배치 가정을 다시 확인한다.
- `Runtime > Change runtime type > Hardware accelerator: T4 GPU`.

## 1. CosyVoice 받기와 환경

```bash
# [셀 2 · 미검증] 공식 저장소 (서브모듈 포함)
%cd /content
!git clone --recursive https://github.com/FunAudioLLM/CosyVoice.git
%cd CosyVoice
!git submodule update --init --recursive
```

```bash
# [셀 3 · 미검증] 의존성 (공식 README는 conda 기준; Colab은 pip/venv로 대체해도 됨)
!pip install -q -r requirements.txt
# ttsfrd는 선택 사항(텍스트 정규화 품질용). 리눅스 x86_64 전용 휠이라 없으면 wetext로 동작한다.
!apt-get -qq update && apt-get -qq install -y sox libsox-dev
```

공식 README의 `conda create -n cosyvoice python=3.10` 경로를 그대로 옮기려면 Colab에 Miniconda를 설치해 써도 된다. 단 **T4의 PyTorch/CUDA 휠 조합**이 Colab 기본 이미지와 맞는지 먼저 확인한다(특히 `torch` 버전과 `pip install -r requirements.txt` 가 torch를 덮어쓰지 않는지).

## 2. 모델 다운로드

```python
# [셀 4 · 미검증] Hugging Face에서 Fun-CosyVoice3-0.5B 받기
from huggingface_hub import snapshot_download
snapshot_download('FunAudioLLM/Fun-CosyVoice3-0.5B-2512',
                  local_dir='pretrained_models/Fun-CosyVoice3-0.5B')
# 선택: 텍스트 정규화용 ttsfrd 리소스
# snapshot_download('FunAudioLLM/CosyVoice-ttsfrd', local_dir='pretrained_models/CosyVoice-ttsfrd')
```

- 라이선스: 저장소·모델 카드 모두 Apache-2.0(카드의 "academic purposes only" 면책 문구 해석은 [02 모듈](../02-disentanglement-and-training.md#22-fun-cosyvoice3-05b--8gb에서는-추론lora-풀-파인튜닝은-오프로드) 참고, 상업 배포 전 확인 항목).

## 3. 우리 매니페스트를 CosyVoice 입력으로 변환

로컬에서 `build_dataset_manifest.py --split-dir` 로 만든 `cosyvoice_train.jsonl` · `cosyvoice_val.jsonl` 과 녹음 WAV를 Colab의 `/content/data/` **한 폴더에** 올린다.

```python
# [셀 5 · 미검증] JSONL → wav.scp / text / utt2spk / spk2utt / instruct
import json, pathlib

def convert(manifest_path, out_dir, instruct_text):
    manifest = pathlib.Path(manifest_path)
    out = pathlib.Path(out_dir); out.mkdir(parents=True, exist_ok=True)
    rows = [json.loads(l) for l in manifest.read_text(encoding="utf-8").splitlines() if l.strip()]
    wav_scp, text, utt2spk, spk2utt, instruct = [], [], [], {}, []
    for r in rows:
        utt = r["utt"]; spk = r["speaker"]
        # 녹음은 JSONL 과 같은 폴더에 있으므로 파일 이름만 쓴다(Windows 경로도 처리한다).
        wav = manifest.parent / pathlib.PureWindowsPath(r["audio"]).name
        assert wav.is_file(), f"녹음 파일이 없다: {wav}"
        # 공식 도구는 빈칸에서 줄을 나누므로 이름에 빈칸이 있으면 경로가 잘린다.
        assert " " not in wav.name + spk, f"이름에서 빈칸을 뺀다: {wav.name}, {spk}"
        wav_scp.append(f"{utt} {wav}")
        text.append(f"{utt} {r['text']}")
        utt2spk.append(f"{utt} {spk}")
        spk2utt.setdefault(spk, []).append(utt)
        instruct.append(f"{utt} {instruct_text}")
    (out/"wav.scp").write_text("\n".join(wav_scp)+"\n", encoding="utf-8")
    (out/"text").write_text("\n".join(text)+"\n", encoding="utf-8")
    (out/"utt2spk").write_text("\n".join(utt2spk)+"\n", encoding="utf-8")
    (out/"spk2utt").write_text("\n".join(f"{s} {' '.join(u)}" for s, u in spk2utt.items())+"\n", encoding="utf-8")
    (out/"instruct").write_text("\n".join(instruct)+"\n", encoding="utf-8")

INSTRUCT = "You are a helpful assistant.<|endofprompt|>"  # 공식 run.sh 기본값
convert("/content/data/cosyvoice_train.jsonl", "/content/CosyVoice/data/train", INSTRUCT)
convert("/content/data/cosyvoice_val.jsonl", "/content/CosyVoice/data/dev", INSTRUCT)
```

> 데이터 누수 방지 분할은 로컬 `build_dataset_manifest.py` 가 이미 보장한다(같은 문장·같은 prompt_id 가 train/val 에 동시에 가지 않음). Colab에서 다시 섞지 않는다.

## 4. 오프라인 특징 추출과 parquet 준비

공식 `examples/libritts/cosyvoice3/run.sh` 의 stage 1–3 에 해당한다. 8GB 로컬에서는 이 단계를 CPU ONNX 로 미리 돌려 캐시해 두는 것이 핵심이다.

```bash
%%bash
# [셀 6 · 미검증] campplus 임베딩·음성 토큰 추출 후 parquet 생성
set -e
cd /content/CosyVoice
export PYTHONPATH=/content/CosyVoice:/content/CosyVoice/third_party/Matcha-TTS
PRETRAINED=/content/CosyVoice/pretrained_models/Fun-CosyVoice3-0.5B

for x in train dev; do
  dir=/content/CosyVoice/data/$x
  python tools/extract_embedding.py --dir $dir --onnx_path $PRETRAINED/campplus.onnx
  python tools/extract_speech_token.py --dir $dir --onnx_path $PRETRAINED/speech_tokenizer_v3.onnx
  mkdir -p $dir/parquet
  python tools/make_parquet_list.py --num_utts_per_parquet 1000 --num_processes 4 \
    --src_dir $dir --des_dir $dir/parquet
done
```

- 경로·스크립트 인자는 저장소 개정에 따라 조금씩 다르다. 공식 `run.sh` 의 해당 stage 를 그대로 복사해 쓰는 것이 안전하다.
- 임베딩이 Python list 로 저장되면 학습에서 문제가 된다는 외부 보고가 있으니, `utt2embedding.pt`/`spk2embedding.pt` 가 `numpy.float32` 배열인지 확인한다.

## 5. 기준선 추론(학습 전)

`eval_sentences_ko.tsv` 와 기준선에 쓴 참조 음성 `ref.wav` 를 `/content/data/` 에 올린다. 참조 음성과 문장이 같아야 GPT-SoVITS와 비교할 수 있다.

```python
# [셀 7 · 미검증] 학습하지 않은 모델로 평가 문장 30개를 합성한다
%cd /content/CosyVoice
import csv, pathlib, sys
import torch, torchaudio
sys.path.append("third_party/Matcha-TTS")
from cosyvoice.cli.cosyvoice import AutoModel
from cosyvoice.utils.common import set_all_random_seed

REF_WAV, REF_TEXT = "/content/data/ref.wav", "참조 음성에서 말한 문장"
out = pathlib.Path("/content/data/cosy"); out.mkdir(parents=True, exist_ok=True)
model = AutoModel(model_dir="pretrained_models/Fun-CosyVoice3-0.5B")
with open("/content/data/eval_sentences_ko.tsv", encoding="utf-8-sig", newline="") as f:
    rows = list(csv.DictReader(f, delimiter="\t"))
for row in rows:
    set_all_random_seed(42)
    chunks = model.inference_zero_shot(
        row["text"], "You are a helpful assistant.<|endofprompt|>" + REF_TEXT, REF_WAV,
        text_frontend=False)  # 기본값이면 한국어 문장의 숫자를 영어 단어로 바꾼다(3시 → three시)
    speech = torch.concat([c["tts_speech"] for c in chunks], dim=1)
    torchaudio.save(str(out / f"{row['prompt_id']}.wav"), speech, model.sample_rate)
print(len(rows), "문장을 저장했다:", out)
```

`/content/data/cosy` 를 로컬의 `data/eval/cosy` 로 내려받아 리포 루트에서 비교한다. 표를 읽는 법은 [02 모듈 5.1절](../02-disentanglement-and-training.md#51-고정-문장으로-비교하기-eval_ttspy)에 있다.

```powershell
python pipeline/scripts/eval_tts.py transcribe --wav-dir data/eval/cosy
python pipeline/scripts/eval_tts.py report --system me=data/eval/me --system base=data/eval/base --system cosy=data/eval/cosy
```

- T4 15GB에서 FP16 추론 피크는 대략 2–4GB로 추정한다(미실측). OOM 이 나면 배치·최대 토큰 길이를 줄인다.

## 6. 학습: 우선 LoRA, 풀 SFT는 마지막 선택

### 6.1 LoRA (권장)

업스트림 공식 예제는 llm/flow/hifigan을 나눠 학습하는 풀 SFT 경로만 제공한다. LoRA는 PEFT 통합 스크립트(외부 구현)가 필요하며, 외부 단일 보고는 r16·DeepSpeed Stage 2에서 피크 약 6.96GB(RTX 3090 Ti 24GB)를 기록했다(우리가 재현하지 않은 값). T4 15GB에서는 여유가 있지만 **배치·시퀀스 길이는 작게** 잡는다.

```bash
# [셀 8 · 미검증] 외부 LoRA 도구를 쓸 경우의 형태 예시 (도구·인자 이름은 사용 직전에 확인)
# pip install peft
# python your_lora_trainer.py \
#   --pretrained pretrained_models/Fun-CosyVoice3-0.5B \
#   --train_jsonl data/train/parquet/data.list \
#   --val_jsonl data/dev/parquet/data.list \
#   --lora_r 16 --lora_alpha 64 --targets q_proj,k_proj,v_proj,o_proj \
#   --accum_grad 2 --use_amp --max_epochs 15 --early_stop_patience 3 \
#   --out_dir /content/drive/MyDrive/tts_vc/lora_run
```

### 6.2 공식 풀 SFT 경로 (T4 15GB에서는 위험)

```bash
%%bash
# [셀 9 · 미검증] 공식 run.sh stage 5 형태. T4 15GB는 여유가 작다.
set -e
cd /content/CosyVoice/examples/libritts/cosyvoice3
export PYTHONPATH=/content/CosyVoice:/content/CosyVoice/third_party/Matcha-TTS
export CUDA_VISIBLE_DEVICES=0
DATA=/content/CosyVoice/data
PRETRAINED=/content/CosyVoice/pretrained_models/Fun-CosyVoice3-0.5B

for model in llm flow; do
  test -f $PRETRAINED/$model.pt  # 파일이 없어도 train.py 는 경고만 남기고 처음부터 학습한다
  torchrun --nnodes=1 --nproc_per_node=1 \
    /content/CosyVoice/cosyvoice/bin/train.py \
    --train_engine torch_ddp \
    --config conf/cosyvoice3.yaml \
    --train_data $DATA/train/parquet/data.list \
    --cv_data $DATA/dev/parquet/data.list \
    --qwen_pretrain_path $PRETRAINED/CosyVoice-BlankEN \
    --onnx_path $PRETRAINED \
    --model $model \
    --checkpoint $PRETRAINED/$model.pt \
    --model_dir exp/cosyvoice3/$model/torch_ddp \
    --tensorboard_dir tensorboard/cosyvoice3/$model/torch_ddp \
    --ddp.dist_backend gloo \
    --num_workers 1 \
    --prefetch 10 \
    --use_amp
done
```

- 보코더(`hifigan`)는 학습하지 않는다. 모델 저장소에는 `hifigan.pt` 가 없고 `hift.pt` 만 있어, 공식 예제의 이름을 그대로 쓰면 사전학습 가중치 없이 처음부터 학습한다.
- `--prefetch` 는 `--num_workers` 가 1 이상일 때만 쓸 수 있다. 0이면 PyTorch `DataLoader` 가 `ValueError` 로 멈춘다.
- `--onnx_path` 는 [공식 스페이스의 `train.py`](https://huggingface.co/spaces/FunAudioLLM/Fun-CosyVoice3-0.5B/blob/8f4b0bef877a96a87bd1e317d887825badfcf0d6/cosyvoice/bin/train.py) 에 없는 인자다. GitHub 최신본이 받는지는 확인하지 못했다. `unrecognized arguments` 로 멈추면 이 줄을 뺀다.
- 공식 `conf/cosyvoice3.yaml` 기본값은 `accum_grad: 2`, SFT 시 `lr: 1e-5`·`constantlr` 이다. 배치·에폭은 OOM 과 val 손실을 보며 낮춘다.
- 외부 보고 기준 풀 SFT 피크가 약 13GB(3090 Ti 24GB)라 **T4 15GB에서도 아슬아슬하다.** 풀 SFT가 꼭 필요하면 Colab 대신 GCP L4 24GB Spot VM을 짧게 띄워 끝내고 즉시 삭제하는 편이 안전하다(시간당 단가·리전 GPU 쿼터는 콘솔 미실측 → **확인 필요**).

## 7. 평가와 체크포인트 회수

```python
# [셀 10 · 미검증] 학습 산출물을 Drive로 복사(런타임 종료 시 로컬 디스크는 사라짐)
from google.colab import drive
drive.mount('/content/drive')
!mkdir -p /content/drive/MyDrive/tts_vc
!cp -r /content/CosyVoice/examples/libritts/cosyvoice3/exp /content/drive/MyDrive/tts_vc/exp_cosyvoice3
```

- 복사한 폴더에 `.pt` 파일이 있는지 Drive에서 직접 확인한 뒤에 런타임을 삭제한다. `!cp` 는 실패해도 노트북이 멈추지 않는다.
- 평가는 5절과 같은 문장·참조 음성으로 다시 합성해 비교한다. 학습에 쓴 문장으로 평가하면 암기 효과가 섞인다.

## 8. 마무리(비용·개인정보)

1. 체크포인트·결과를 Drive(또는 외장 HDD)로 옮겼는지 확인한다.
2. `Runtime > Disconnect and delete runtime` 으로 Colab 런타임을 삭제한다.
3. GCP를 썼다면 VM을 **즉시 중지·삭제**하고 버킷의 개인 음성 파일도 정리한다.
4. 저장소에는 코드·문서·합성 테스트만 남긴다(`git status --short` 로 `*.wav`·`data/` 0건 확인).

> 같은 절차를 GPT-SoVITS로 Colab에서 돌리는 경로는 공식 저장소 README의 Colab 배지·안내를 따른다. 로컬 8GB Windows에서 GPT-SoVITS는 [02 모듈 2.1절](../02-disentanglement-and-training.md#21-gpt-sovits--windows-로컬-8gb-주력-경로)의 통합 패키지 경로를 우선한다.
