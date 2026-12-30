# 02. 발음·화자·운율 분리 구조와 VRAM 8GB 학습 가이드

이 모듈은 **발음/내용(content) · 화자 음색(timbre) · 운율(prosody)** 을 분리해 설계·학습·평가하는 방법과, **로컬 Windows + VRAM 8GB를 주 환경(primary), Colab T4 15GB를 학습 오프로드(fallback)** 로 두는 메모리 절감 설정을 다룬다. 수치 옆에 근거를 표시했으며, **공식 문서에 없는 값은 "추정/권장(미실측)"으로 명시**했다.

> 기준일: 2026-12-22(KST). 모델·도구의 버전과 기본값은 수시로 바뀌므로 실행 시점에 공식 저장소에서 다시 확인한다.

## 0. 확정 하드웨어 프로파일

| 구분 | 확정 사양 |
| --- | --- |
| OS / CPU | Windows 11 Pro (64-bit), Intel Core i7-12650H (12세대) |
| GPU | NVIDIA GeForce RTX 4060 Laptop GPU, **8GB VRAM** (Ada Lovelace → **`bf16` 네이티브 지원**) |
| RAM | 31.7GB (평소 여유 16–18GB) |
| 디스크 | 내장 NVMe 477GB(OS·작업 캐시) + 외장 HDD **1.86TB**(마스터 음성·데이터셋 보관) |
| 1차 실행(primary) | 로컬 Windows + 8GB VRAM. GPT-SoVITS 추론·소규모 미세조정/LoRA |
| 2차 오프로드(fallback) | Colab T4 15GB(무료/저비용 단발 실험) · GCP Compute Engine GPU(T4 16GB / L4 24GB Spot VM, 짧게 생성 → 회수 → 즉시 종료/삭제). 시간당 단가·리전 GPU 쿼터는 콘솔 미실측 → **확인 필요** |
| 보조 | macOS Pro(Apple Silicon/MPS)는 녹음·추론 보조만. CUDA 전용 패키지 제약으로 학습 메인은 비권장 |

8GB VRAM 운영 원칙은 세 가지다. ① **학습 전에 특징을 뽑아 두고**(학습기의 전처리 단계가 한다, 1.4절) 본 학습 때 인코더를 VRAM에서 내린다. ② **한 번에 하나의 모델만** 올리고(예: CosyVoice의 llm/flow/hifigan을 따로 학습), ③ **풀 파인튜닝보다 LoRA/소규모 미세조정**을 먼저 시도한다.

## 1. 3분리(disentanglement) 구조

이 절은 모델이 안에서 하는 일을 설명한다. **직접 만들 것은 없다.** GPT-SoVITS와 CosyVoice는 사전학습된 인코더로 내용과 음색을 이미 나눠 쓰며, 우리가 주는 입력은 녹음 WAV와 대본뿐이다.

```text
같은 대본/음소 내용을 공유하는 구조
        ┌──────────────── Content(발음·내용) ────────────────┐
대본 ──►│ 한국어 G2P/IPA 음소열 + HuBERT/ContentVec 연속표현  │──┐
        └────────────────────────────────────────────────────┘  │
사용자 녹음 ──► Speaker(음색) ECAPA-TDNN 화자 임베딩 ───────────┼──► TTS/VC 모델
        ┌──────────────── Prosody(운율) F0·에너지·duration ────┘      (Fun-CosyVoice3 /
        └────────────────────────────────────────────────────┘         GPT-SoVITS)
```

### 1.1 Content — 발음과 내용

- **음소열**: 완성형 한글은 초성 19·중성 21·종성 28로 분해된다. 규칙 기반 자모 분해 + 발음사전(Zeroth-Korean에 포함된 lexicon, CC BY 4.0)으로 받침·연음·경음화 같은 발음형을 만든다. 숫자·영문·고유명사는 별도 발음 변환 규칙이 필요하다.
- **연속 표현**: HuBERT(fairseq, MIT) 또는 ContentVec(MIT)의 중간층 특징은 화자 정보를 어느 정도 제거한 내용 표현이다. 같은 문장을 여러 화자가 읽은 쌍에서 내용 표현이 화자 간에 흔들리지 않게 하는 것이 핵심이다.
- **발음은 사전학습 모델에서 온다**: 이 파이프라인은 Zeroth-Korean의 전사문만 대본으로 쓰고 음성은 학습에 넣지 않는다. Zeroth-Korean 학습 분할은 3,003개 문장을 105명이 나눠 읽은 구조이며(문장 하나를 읽은 화자는 가운데값 7명) 모든 화자가 같은 문장을 읽지 않았다.

### 1.2 Speaker — 화자 음색

- **표현**: ECAPA-TDNN 화자 임베딩(발화 단위 벡터). SpeechBrain 구현은 Apache-2.0이지만 공개 가중치(`speechbrain/spkrec-ecapa-voxceleb`)는 VoxCeleb으로 학습됐고 카드 라이선스는 Apache-2.0으로 표기돼 있다. VoxCeleb 자체는 CC BY 4.0(원본 영상 저작권은 원저작자 유지)으로 안내되지만 출처 간 상업 이용 문구가 엇갈리므로 **배포 전 별도 확인 필요** 항목으로 둔다.
- **학습·적응**: 공개 사전학습 임베딩은 특징 추출·평가에 쓰고, 음색 적응은 베이스 TTS 모델(GPT-SoVITS / CosyVoice)의 화자 조건부 부분·LoRA에 사용자 녹음을 넣는 방식이 8GB에 현실적이다.
- **측정**: 생성 음성과 사용자 참조 음성의 ECAPA-TDNN 임베딩 코사인 유사도.

### 1.3 Prosody — 운율

- **특징**: 로그 F0(피치 윤곽), 에너지(RMS), 발화 길이·음소 지속시간(duration). 프레임 단위 F0는 유성음 구간에서만 뽑고 무성음 구간은 보간·마스킹한다.
- **선택**: 섀도잉 원문 화자의 억양을 빌릴지(`reference prosody`), 본인 억양을 유지할지(`self prosody`)를 실험 변수로 둔다. 발음 정확도는 사전학습 모델·G2P가, 억양·리듬은 사용자 녹음이 담당하는 식으로 나눠 볼 수 있다.

### 1.4 특징 추출은 학습기의 전처리 단계가 한다

| 학습기 | 특징을 뽑는 단계 | 학습할 때 읽는 결과 |
| --- | --- | --- |
| GPT-SoVITS | WebUI 1A 데이터 포맷팅 | 실험 폴더의 `2-name2text.txt`(음소열), `4-cnhubert`(내용), `5-wav32k`(음성) 등 |
| CosyVoice | `tools/extract_embedding.py`(`campplus.onnx`), `tools/extract_speech_token.py`(`speech_tokenizer_v3.onnx`) | `utt2embedding.pt`, `utt2speech_token.pt` 를 묶은 parquet |

- **ContentVec·ECAPA-TDNN·F0를 따로 뽑아 `.npy` 로 저장해도 두 학습기는 읽지 않는다.** ECAPA-TDNN과 F0는 5절의 평가에만 쓴다.
- GPT-SoVITS는 위 결과가 모두 있는 녹음만 학습에 쓰고, 하나라도 빠진 녹음은 멈추지 않고 건너뛴다. 1A가 끝나면 `5-wav32k` 의 파일 수가 학습 목록의 줄 수와 같은지 확인한다.
- CosyVoice 공식 예제(`examples/libritts/cosyvoice3/run.sh`)도 stage 1–2에서 campplus 임베딩과 음성 토큰을 미리 추출해 캐시하며, "온라인 추출도 지원하지만 학습 속도에 영향"이라는 주석이 있다. **특징 추출은 배치로 몰아서 하고, 본 학습 때는 인코더를 VRAM에서 내리거나 CPU ONNX 로 돌리는 것**이 피크 VRAM 절감 포인트다.
- 캐시는 `data/` 아래에 두고 `.gitignore` 로 제외한다. 내장 NVMe(477GB)는 작업 캐시, 외장 HDD(1.86TB)는 마스터 음성·데이터셋 장기 보관에 쓴다([`voice-spec/` 저장 정책](../voice-spec/02-storage-and-infra-limits.md)과 같은 구성).

## 2. 8GB VRAM 현실 판정

| 항목 | 판정 | 근거 |
| --- | --- | --- |
| **GPT-SoVITS** 코드·가중치 (MIT / MIT) | **로컬 8GB 주력 — 추론·소규모 미세조정/LoRA 가능** | 공식 Changelog: v3 풀 파인튜닝 14GB, gradient checkpointing 12GB, **v3 LoRA 8GB**("8G GPU memory is enough", 2025-02-23 커밋 `56509a1`). 2026-04-18 PR #2767이 Windows 단일 GPU v3 LoRA 흐름 개선. 공식 README: 5초 음성으로 제로샷, **1분 데이터로 파인튜닝** 가능, 추론 RTF 0.028(4060 Ti)·0.014(4090) |
| **Fun-CosyVoice3-0.5B** 코드·가중치 (Apache-2.0 / Apache-2.0) | **추론·양자화(FP16/INT8)·LoRA 는 8GB 대상, 풀 파인튜닝은 오프로드** | 공식 저장소·모델 카드는 Apache-2.0, 한국어 포함 9개 언어, 0.5B 파라미터. 공개된 최저 VRAM 수치는 확인되지 않음. 0.5B 가중치만 FP16으로 약 1GB(0.5×10⁹×2바이트, 추정)이고 토크나이저·보코더·활성값이 추가되나, 8GB 추론은 가능할 것으로 추정(미실측). 풀 파인튜닝은 외부 보고에서도 24GB 카드에서 피크 13.08GB → 8GB는 OOM 위험 큼 |
| **전처리·특징 추출** | **학습기의 전처리 단계로 먼저 끝내고 학습 시 인코더 언로드** | 위 1.4 |
| **Qwen3-TTS (0.6B Base 등)** 코드·가중치 Apache-2.0 | 선택적 비교군(추가 공부용) | 공식 저장소·모델 카드 Apache-2.0. 주력 경로는 GPT-SoVITS와 Fun-CosyVoice3 |

### 2.1 GPT-SoVITS — Windows 로컬 8GB 주력 경로

- **공식 저장소**: <https://github.com/bilibili/GPT-SoVITS> (2026-11에 옮겨짐. `RVC-Boss/GPT-SoVITS` URL은 이후 만들어진 포크이므로 문서·이슈 링크는 새 주소 기준으로 확인). 코드 MIT, 사전학습 가중치(`lj1995/GPT-SoVITS`, HF) MIT.
- **Windows 시작 경로** (공식 README):
  1. **통합 패키지**: 7-Zip 등으로 풀고 `go-webui.bat` 더블클릭(또는 `go-webui.ps1`). 추론 화면은 `go-webui-v2.bat`/`go-webui-v2.ps1` → `1-GPT-SoVITS-TTS/1C-inference`. `ffmpeg.exe`·`ffprobe.exe` 는 패키지 루트에 함께 둔다.
  2. **PowerShell 설치(직접 환경)**: `conda create -n GPTSoVits python=3.10`, `conda activate GPTSoVits` 뒤
     `pwsh -F install.ps1 --Device <CU126|CU128|CPU> --Source <HF|HF-Mirror|ModelScope> [--DownloadUVR5]`.
     RTX 4060 Laptop(Ada)은 `CU128`(또는 현재 PyTorch CUDA 12.x 휠) 기준으로 확인하고, 한국어 UI는 `python webui.py ko_KR` 처럼 언어 인자를 준다(`tools/i18n/locale/` 의 파일 이름).
- **8GB 권장 조합(권장·미실측)**:

  | 설정 | 권장값 | 근거·주의 |
  | --- | --- | --- |
  | 학습 방식 | SoVITS **LoRA(v3/v4)** 또는 **v2Pro/v2ProPlus(VITS 계열)** | v3 LoRA 8GB는 공식 최소 요구. v2Pro 계열은 추론 VRAM이 v3/v4보다 낮다는 공식 비교가 있고, 평범한 가정 녹음 품질에 더 안정적이라는 공식 위키 안내가 있음 |
  | 정밀도 | **`bf16` 네이티브(Ada) / `fp16`** | WebUI는 `is_half`(fp16) 스위치. 커스텀 스크립트에서는 bf16 AMP 선호(손실 스케일 불필요) |
  | batch size | SoVITS·GPT 모두 **1–2** | 공식 `webui.py` 기본값 계산: v3/v4 SoVITS = VRAM//8(8GB→1), v1/v2/v2Pro SoVITS = VRAM//2(8GB→4), GPT(s1) = VRAM//2. OOM 시 즉시 1로 낮춤 |
  | gradient checkpointing | LoRA에서는 기본 끔. 풀 파인튜닝이면 켬(그래도 12GB 필요 → 8GB 불가) | 공식 Changelog 2025-02-12 |
  | epochs | WebUI 기본값 유지(v2 계열 SoVITS 기본 8·최대 25, v3/v4 계열 기본 2·최대 16, GPT 기본 15) | 공식 `webui.py` 기본값. 과적합은 val 문장 청취로 판단 |
  | DPO | 1차 실행에서는 끔 | VRAM 여유가 낮음(외부 가이드도 DPO에 12GB 이상을 권장) |

- **데이터 리스트**: `build_dataset_manifest.py` 가 만든 `wav|speaker|ko|text` 파일을 1A 데이터 포맷팅에 넣는다. 공식 README의 언어 사전은 소문자 `ko` 이므로 스크립트 기본값도 `ko` 로 맞췄다.

### 2.2 Fun-CosyVoice3-0.5B — 8GB에서는 추론·LoRA, 풀 파인튜닝은 오프로드

- **공식 저장소**: <https://github.com/FunAudioLLM/CosyVoice> (Apache-2.0), 모델 <https://huggingface.co/FunAudioLLM/Fun-CosyVoice3-0.5B-2512> (카드 메타데이터 `apache-2.0`).
- **주의(법무 확인 필요)**: 모델 카드 하단에 "The content provided above is for academic purposes only and is intended to demonstrate technical capabilities..." 라는 면책 문구가 있어, 카드 메타데이터의 Apache-2.0과 상업 이용 범위가 어떻게 맞물리는지 묻는 공개 이슈가 열려 있다(2026-12-15, `QwenAudio/CosyVoice` 이슈 #1973). **상업 배포 전에는 이 문구의 해석을 확인할 항목으로 남긴다.**
- **8GB에서 할 수 있는 것(추정·일부 외부 보고)**:
  - **추론(FP16)**: 0.5B 가중치 ≈1GB + 토크나이저·보코더·런타임을 합쳐 대략 2–4GB대로 추정(미실측). 한국어 제로샷 음성 복제를 지원한다.
  - **양자화(INT8 등)**: 공식 저장소에 INT8 추론 스크립트는 확인하지 못했다. PyTorch/외부 양자화 도구로 가중치를 8bit로 줄이는 것은 **실험적 시도**로 취급한다. 시퀀스 길이·빔 탐색·배치가 활성값 메모리를 좌우하므로 `batch=1`, `max_frames`·토큰 길이 상한을 낮춘다.
  - **LoRA**: 공식 예제(`examples/libritts/cosyvoice3/run.sh`)는 llm/flow/hifigan을 나눠 학습하는 풀 SFT 경로이며, LoRA 스크립트는 업스트림에 포함되지 않는다. 외부 PEFT 통합 구현은 r16·DeepSpeed Stage 2에서 **피크 6.96GB(RTX 3090 Ti 24GB)** 를 보고했고, 같은 보고의 풀 SFT는 13.08GB였다(외부 단일 보고, 우리가 재현하지 않음). 6.96GB는 8GB 상한에 가깝다 → **8GB LoRA는 `num_workers=0`, `accum_grad=2`, 짧은 클립 위주로 시도하고, OOM 이면 Colab T4로 넘긴다.**
- **Colab T4 15GB / GCP 오프로드**:
  - Colab T4(15GB)는 단발 실험용. 풀 SFT 보도가 13.08GB 수준이라 T4에서도 여유가 크지 않으므로 **LoRA 우선**, 풀 SFT는 시도하더라도 `--use_amp`, `accum_grad: 2`(공식 `conf/cosyvoice3.yaml` 기본값), 짧은 에폭으로 제한한다.
  - GCP Compute Engine GPU(T4 16GB / L4 24GB Spot VM)는 **풀 파인튜닝이 꼭 필요할 때만** 짧게 생성 → 체크포인트를 외장 HDD/버킷으로 회수 → VM 즉시 중지·삭제(상시 기동 금지). **시간당 단가와 리전별 GPU 쿼터는 콘솔에서 확인하지 않았으므로 "확인 필요"** 로 둔다.
- **학습 전 준비(공식 `examples/libritts/cosyvoice3/run.sh` stages 0–3)**: `wav.scp`, `text`, `utt2spk`, `spk2utt`(및 `instruct`) → `tools/extract_embedding.py`(campplus.onnx) → `tools/extract_speech_token.py`(speech_tokenizer_v3.onnx) → `tools/make_parquet_list.py`. 우리 JSONL 매니페스트의 `audio`·`text`·`speaker`·`split` 이 이 파일들의 입력이 된다.

### 2.3 피크 VRAM 추정 요약(모두 미실측)

| 워크로드 | 피크 VRAM 추정 | 근거 종류 |
| --- | --- | --- |
| GPT-SoVITS v2Pro/V2ProPlus 추론(FP16) | 4–5GB대 | 외부 정리(비공식), 공식 수치 아님 |
| GPT-SoVITS v3/v4 LoRA 학습 | **8GB 최소 요구** | 공식 Changelog(2025-02-23) |
| GPT-SoVITS v3 풀 파인튜닝 | 14GB(체크포인트 12GB) | 공식 Changelog |
| Fun-CosyVoice3-0.5B 추론(FP16) | 2–4GB | 가중치 용량에서 유도한 추정(미실측) |
| Fun-CosyVoice3-0.5B LoRA r16 | 약 7GB | 외부 단일 보고(3090 Ti 24GB, 재현 안 함) |
| Fun-CosyVoice3-0.5B 풀 SFT | 약 13GB | 외부 단일 보고(3090 Ti 24GB, 재현 안 함) |

실제 Windows 8GB GPU에서 처음 돌릴 때는 PowerShell에서 `nvidia-smi -l 1` 로 VRAM을 지켜보며 배치를 낮춰 실측치를 남긴다.

## 3. 양자화·메모리 절감 체크리스트

| 항목 | 이 PC(Windows 11 · RTX 4060 Laptop 8GB · Ada)에서의 권장 |
| --- | --- |
| **dtype** | **`bf16` 우선**(Ada Lovelace 네이티브 지원, PyTorch AMP에서 loss scaling 불필요). `bf16`을 지원하지 않는 구형 GPU(Turing 등)면 `fp16` + `GradScaler`. CPU 추론은 8bit/4bit 가중치가 아니면 FP32가 안전하나 느리다 |
| **gradient checkpointing** | VRAM을 활성값에서 줄이는 대신 학습이 느려진다. GPT-SoVITS v3 풀 파인튜닝 14→12GB로 줄지만 **8GB에는 여전히 부족** → LoRA에서만 필요 시 |
| **batch size / 누적** | 항상 `batch_size=1`부터. 지원되는 학습 루프에서는 `accum_grad`(CosyVoice 공식 yaml 기본 `2`)로 유효 배치를 확보. GPT-SoVITS WebUI에는 누적 옵션이 없으면 batch 1–2로 두고 epochs·learning rate 조정 |
| **8-bit AdamW (`bitsandbytes`)** | 옵티마이저 상태 메모리를 크게 줄인다(공식 문서: 32bit 대비 약 75% 절감, 파라미터 수에 비례). 공식 설치 문서 기준 Python ≥3.10, PyTorch ≥2.6, Windows x86-64 PyPI 휠이 CUDA 11.8·12.4–12.6·12.8·13.0–13.5용으로 제공되고 README 지원표에 Windows 11/Server 2022+ NVIDIA CUDA(SM60+)가 LLM.int8/4bit/8bit 옵티마이저 모두 지원으로 표기돼 있다. **즉 최신 버전은 네이티브 Windows도 공식 지원**이므로 먼저 네이티브로 시도하고, CUDA·PyTorch 휠 충돌이나 리눅스 전용 의존성(DeepSpeed/NCCL·vLLM·sox·triton·flash-attn)이 필요한 CosyVoice 학습은 **WSL2(Ubuntu)** 를 쓴다. WSL2도 같은 8GB VRAM을 공유한다 |
| **`num_workers`** | Windows는 multiprocessing이 `spawn` 방식이라 `if __name__ == "__main__":` 가드와 최상위 `dataset`/`collate_fn` 정의가 필수다. 소량 데이터에서는 **`num_workers=0`** 이 spawn 오버헤드·메모리 중복을 피한다(공식 PyTorch DataLoader 문서) |
| **VRAM 비우기** | 브라우저 하드웨어 가속·게임·오버레이를 끄고, 학습 스크립트에서 추론 후 `torch.cuda.empty_cache()`. CosyVoice처럼 llm/flow/hifigan을 나눠 학습하는 구조를 활용 |
| **RAM 활용** | 31.7GB(여유 16–18GB)이므로 특징 캐시를 RAM에 올리거나 CPU ONNX 추출을 병행하기 좋다. 단, `num_workers` 를 늘리면 워커 수 × 부모 프로세스 메모리가 곱해진다 |

## 4. Windows 실무 주의사항

- **UTF-8**: PowerShell에서 `$env:PYTHONUTF8 = "1"`(필요하면 `$env:PYTHONIOENCODING = "utf-8"`)을 설정한다. 이 폴더의 스크립트는 입출력에 `encoding="utf-8"`(입력은 BOM 허용 `utf-8-sig`)을 명시하고 표준 출력도 UTF-8로 재설정하므로, 다른 콘솔 코드페이지에서도 파일은 깨지지 않는다.
- **경로**: `\` 와 `/` 를 모두 받고, 매니페스트·출력의 경로는 `/` 로 통일한다. Windows 기본 최대 경로 길이(260자)를 피하려고 `C:\tts\` 처럼 짧은 루트를 쓰고, 필요하면 Windows `LongPathsEnabled=1` 정책을 켠다. 데이터·캐시·체크포인트 경로에 한글·공백이 많으면 일부 외부 도구가 실패할 수 있어 ASCII 경로를 권장한다.
- **WSL2 vs 네이티브 선택 기준**:
  - **네이티브 Windows 권장**: GPT-SoVITS 통합 패키지/WebUI, 이 리포의 Python 표준 라이브러리 스크립트, 녹음·전처리.
  - **WSL2(Ubuntu) 권장**: Fun-CosyVoice3 학습(공식 설치 절차가 conda·sox·DeepSpeed·vLLM 등 리눅스 기준), `bitsandbytes` 버전 충돌이 날 때, CUDA 확장 빌드가 MSVC 때문에 막힐 때. WSL2에서도 NVIDIA 드라이버는 Windows 쪽 것을 공유하며 VRAM 8GB 한도를 그대로 받는다.
- **ffmpeg**: GPT-SoVITS는 루트에 `ffmpeg.exe`·`ffprobe.exe` 를 두는 것이 공식 안내다.
- **인코딩 사고 예방**: JSONL/TSV는 UTF-8(BOM 없이 저장 권장, 읽기는 BOM 허용). Excel로 TSV를 열었다 저장하면 코드페이지가 바뀔 수 있으므로 편집은 텍스트 편집기에서 한다.

## 5. 객관적 평가 지표

### 5.1 고정 문장으로 비교하기 (`eval_tts.py`)

학습하기 전 모델(`base`), 학습한 모델(`tuned`), 내가 직접 읽은 녹음(`me`)을 **같은 30문장**으로 비교한다. 실행 방법은 [README 6.2절](README.md#62-기준선--학습하기-전에-먼저-들어-본다)에 있다. 표를 읽을 때 네 가지를 주의한다.

- **사람 녹음도 0%가 아니다.** Zeroth-Korean 시험 분할에서 사람이 읽은 45개를 기본 설정(`large-v3-turbo`)으로 받아 적으니 CER이 6.9%였다. ASR이 틀리기도 하고 녹음 자체에 잡담이 섞인 것도 있었다. 그래서 모델은 0%가 아니라 `me` 와 비교한다.
- **숫자는 귀로 확인한다.** ASR은 "십 사 일"이라고 읽은 것을 "14일"로 바꿔 적는다(위 45개 중 10개). "3시"를 "삼 시"로 잘못 읽어도 "3시"로 적힐 수 있어 CER이 0%여도 안심할 수 없다. `report` 가 그런 문장 번호를 알려 준다.
- **구간이 0을 포함하면 차이를 구분하지 못한 것이다.** 문장을 늘리거나 차이가 없다고 본다.
- **CER은 음색과 억양을 재지 못한다.** `base` 의 30문장을 들으며 내 목소리로 들리는 문장을 센다. `eval_sentences_ko.tsv` 의 `check` 열에 문장마다 들을 점을 적어 두었다.

**글자를 잘못 바꿔 생긴 오류는 학습으로 고칠 수 없다.** 두 엔진 모두 음성을 만들기 전에 문장의 숫자와 기호를 먼저 바꾼다. 이 단계만 GPU 없이 평가 문장에 돌려 보니 이미 틀린 것이 있었다. 그래서 합성 직전에 우리가 먼저 [읽는 대로 한글로 바꿔](../docs/architecture-boundaries.md#korean-reading) 보낸다. 아래는 바꾸지 않고 보냈을 때다.

| 입력 | 맞는 읽기 | [GPT-SoVITS](https://huggingface.co/spaces/lj1995/GPT-SoVITS-ProPlus/blob/ff04190dad5756e473c831ddad14f95c0c087669/text/korean.py) | [CosyVoice 기본값](https://huggingface.co/spaces/FunAudioLLM/Fun-CosyVoice3-0.5B/blob/8f4b0bef877a96a87bd1e317d887825badfcf0d6/cosyvoice/cli/frontend.py) |
| --- | --- | --- | --- |
| 3시 15분 | 세 시 십오 분 | 세 시 십오 분 | three시 fifteen분 |
| 12만 8천 원 | 십이만 팔천 원 | **일이만** 팔천 원 | twelve만 eight천 원 |
| 4.5도 | 사 점 오 도 | **사(쉼)오** 도 | four.five도 |

| 표와 귀로 확인한 것 | 다음 행동 |
| --- | --- |
| 숫자·영어만 `me` 보다 나쁘다 | 녹음을 늘리지 않는다. `run.json` 의 `read_as` 에서 엔진에 보낸 글을 본다. `reading` 열과 다르면 변환 규칙을 고치고, 같은데 소리가 틀리면 엔진의 발음 문제다 |
| 평서·발음도 `me` 보다 나쁘다 | 참조 음성을 조용한 곳에서 다시 녹음해 한 번 더 잰다. 그래도 나쁘면 미세조정한다 |
| 발음은 `me` 와 비슷한데 내 목소리 같지 않다 | 50문장(약 5분)을 녹음해 미세조정한다 |
| 발음도 음색도 충분하다 | 학습하지 않고 이 상태로 쓴다 |

이 표는 음성 합성에서 흔히 쓰는 진단 순서이며 이 PC에서 확인한 규칙은 아니다. 기준선을 재 보고 맞지 않으면 고친다.

### 5.2 그 밖의 지표

`build_dataset_manifest.py` 의 train/val 분할은 **같은 문장·같은 prompt_id 가 train/val 에 동시에 가지 않도록** 묶어서 나누므로, val 점수는 외운 문장 암기가 아니라 일반화를 본다. 아래 지표는 5.1의 비교로 결론이 나지 않을 때 더한다.

| 지표 | 방법 | 해석 |
| --- | --- | --- |
| **CER / WER** | 생성 음성을 평가용 ASR로 전사(한국어 숫자·기호·띄어쓰기 정규화 동일 적용) 후 정답 대본과 비교 | 발음·내용 정확도. 기준 모델(미세조정 전)과 같은 문장 셋으로 비교 |
| **화자 유사도** | 생성 음성과 사용자 참조 음성의 ECAPA-TDNN 임베딩 **코사인 유사도** 평균 | 음색 유사도. 절대 임계값은 정하지 말고 기준 모델 대비 상승폭으로 판단 |
| **F0 상관** | 유성음 프레임 로그 F0 의 피어슨 상관, 로그 F0 RMSE, 발화별 F0 분포(평균·표준편차) | 운율 유사도. 화자 성대 특성에 따라 절대 F0가 다를 수 있으니 상대 윤곽 위주로 봄 |
| **발화 속도** | 생성 길이 / 참조 길이 또는 초당 음절 수 | 지나치게 빠르거나 느린지 확인 |
| **MOS (수동 청취)** | 아래 체크리스트로 1–5점, 블라인드·무작위 순서·같은 문장 셋 | 자동 지표가 못 잡는 자연스러움·잡음·억양 |

**MOS 수동 청취 체크리스트(권장)**: 평가할 음성 파일은 `anonymous_01.wav` 처럼 익명화하고, 기준 모델·미세조정 모델을 섞어 같은 문장·같은 텍스트로 생성한다. 최소 2명이 독립적으로 채점해 평균을 낸다.

| 항목(1=매우 나쁨 – 5=매우 좋음) | 확인 질문 |
| --- | --- |
| 자연스러움 | 억양·호흡·끊어읽기가 사람 말처럼 자연스러운가 |
| 화자 유사도 | 들어보고 "사용자 목소리"라고 느껴지는가 |
| 발음 정확도 | 받침·연음·숫자·외래어를 틀리지 않았는가 |
| 안정성 | 단어 반복·누락·끊김·잡음(금속성·윙윙거림)이 없는가 |
| 운율 | 쉐도잉 원문/본인 비교 시 리듬·강세가 적절한가 |

## 6. 참고 출처 (2026-12-22 확인)

- Zeroth-Korean: <https://www.openslr.org/40/>, <https://github.com/goodatlas/zeroth>
- Common Voice 약관·배포: <https://commonvoice.mozilla.org/terms/en.html>, Mozilla Data Collective 한국어 28.0 데이터시트
- Fun-CosyVoice3-0.5B: <https://huggingface.co/FunAudioLLM/Fun-CosyVoice3-0.5B-2512>, <https://github.com/FunAudioLLM/CosyVoice>, `examples/libritts/cosyvoice3/run.sh`·`conf/cosyvoice3.yaml`
- CosyVoice 라이선스 문의 이슈: `QwenAudio/CosyVoice` #1973 (2026-12-15)
- GPT-SoVITS: <https://github.com/bilibili/GPT-SoVITS>, 공식 Changelog `docs/en/Changelog_EN.md`(v3 14GB·체크포인트 12GB·LoRA 8GB, PR #2767), `lj1995/GPT-SoVITS` (MIT)
- Qwen3-TTS: <https://github.com/QwenLM/Qwen3-TTS>, <https://huggingface.co/Qwen/Qwen3-TTS-12Hz-0.6B-Base>
- HuBERT: <https://github.com/facebookresearch/fairseq> (MIT), ContentVec: <https://github.com/auspicious3000/contentvec> (MIT), SpeechBrain: <https://github.com/speechbrain/speechbrain> (Apache-2.0)
- bitsandbytes 설치·지원표: <https://huggingface.co/docs/bitsandbytes/installation>, README 지원표
- PyTorch Windows multiprocessing·DataLoader: <https://docs.pytorch.org/docs/stable/notes/windows.html>, <https://docs.pytorch.org/docs/stable/data.html>
