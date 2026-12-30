# TTS·VC(음성 합성·음성 변환) 학습 파이프라인

상업·공개 가능한 오픈 데이터셋·오픈 웨이트만으로 한국어 **TTS(음성 합성)·VC(음성 변환)** 학습 파이프라인을 다시 실행(replay)할 수 있게 모듈로 나눴다.

첫 목표(MVP)는 **한국어 문장을 넣으면 내 목소리로 읽은 음성이 나오고, 그 품질을 같은 문장으로 다시 잴 수 있는 상태**다. 순서는 다음과 같다.

1. 학습하지 않은 **`GPT-SoVITS`(MIT)** 에 내 목소리 3–10초를 넣어 기준선을 잰다.
2. 부족한 것이 음색일 때만 오픈 데이터셋의 **원문 대본으로 낭독·섀도잉(shadowing)** 해 자기 데이터를 모은다.
3. 그 데이터로 미세조정하고 같은 문장으로 다시 잰다.

발음과 운율은 사전학습 모델이 이미 배운 것을 쓰고, 내 녹음으로는 음색을 맞춘다. `Zeroth-Korean`(CC BY 4.0)은 읽을 대본으로 쓴다. `faster-whisper` 전사는 학습 대본으로 쓰지 않고 채점에만 쓴다. **`Fun-CosyVoice3-0.5B`(Apache-2.0)** 는 GPT-SoVITS로 한 바퀴를 끝낸 뒤 같은 문장으로 비교한다.

> 기준일: 2026-12-22(KST). 이 파이프라인의 스크립트는 Python 3 표준 라이브러리만 쓰고(`eval_tts.py transcribe` 만 `faster-whisper` 필요) 합성 데이터로 단위 테스트한다. 실제 개인 음성·전사문·모델 가중치는 저장소에 넣지 않는다(`.gitignore`).

## 1. 전체 흐름 (4단계)

```text
① 기준선 (학습 없음)        ② 판단                     ③ 녹음                      ④ 미세조정
내 목소리 3–10초 1개   ──►  eval_tts.py report    ──►  prepare_prompts.py     ──►  build_dataset_manifest.py
eval_tts.py synth           · 범주별 CER               · 대본 50문장 고르기         · 라이선스·파일 검사
  고정 문장 30개            · 내가 읽은 녹음과 비교    · 녹음                       · GPT-SoVITS 학습 목록
eval_tts.py transcribe      · 직접 듣고 음색 판단      · --verify-manifest          GPT-SoVITS 1A·1B
                            음색이 부족할 때만 ③                                    └─► ①의 문장으로 다시 잰다
```

1. **기준선** — `eval_tts.py synth` 가 켜 둔 GPT-SoVITS API에 고정 문장 30개([`eval_sentences_ko.tsv`](scripts/eval_sentences_ko.tsv))를 보내 음성을 만들고, `transcribe` 가 받아 적는다. 같은 문장을 내가 직접 읽은 녹음도 함께 잰다.
2. **판단** — `eval_tts.py report` 의 표와 직접 들은 결과로 다음 행동을 고른다. 판단 기준은 [02 모듈 5절](02-disentanglement-and-training.md#5-객관적-평가-지표)에 있다. 여기서 충분하면 학습하지 않는다.
3. **녹음** — [01 모듈](01-data-and-shadowing.md). `prepare_prompts.py` 가 Zeroth-Korean 전사문(또는 TSV/JSONL)에서 문장을 정규화·중복 제거·길이 필터한 뒤, 한글 초성/중성/종성·받침·연음 특징과 길이 구간으로 층화 샘플링해 `prompts.jsonl`+`prompts.tsv` 를 만든다. 녹음한 뒤 `--verify-manifest` 로 매핑 누락, 길이 이탈(기본 3.0–10.0초), 라이선스 허용 여부를 점검한다.
4. **미세조정** — [02 모듈](02-disentanglement-and-training.md). `build_dataset_manifest.py` 의 라이선스 게이트와 누수 없는 train/val 분할을 통과한 데이터로 **GPT-SoVITS** 를 로컬 8GB에서 미세조정하고 ①로 돌아가 같은 문장으로 다시 잰다. 학습에 필요한 특징은 GPT-SoVITS가 스스로 뽑으므로 따로 만들지 않는다.

## 2. 확정 하드웨어 프로파일과 실행 단계

| 단계 | 환경 | 용도 |
| --- | --- | --- |
| **1차(primary)** | **로컬 Windows 11 Pro(64-bit) + Intel Core i7-12650H + NVIDIA GeForce RTX 4060 Laptop GPU 8GB VRAM(Ada Lovelace, `bf16` 네이티브) + RAM 31.7GB(평소 여유 16–18GB) + NVMe 477GB + 외장 HDD 1.86TB** | 대본·전처리 스크립트, 녹음, 특징 추출, **GPT-SoVITS 추론·소규모 LoRA/미세조정**, Fun-CosyVoice3 추론/LoRA 시도 |
| **2차(fallback)** | **Colab T4 15GB**(무료/저비용 단발 실험) | Fun-CosyVoice3 풀 파인튜닝·LoRA 실험 오프로드 ([Colab 런북](notebooks/colab_t4_quickstart.md)) |
| **2차(선택, FinOps)** | **GCP Compute Engine GPU**(T4 16GB · L4 24GB Spot VM 등) | 풀 파인튜닝이 꼭 필요할 때만 짧게 생성 → 체크포인트 외장 HDD/버킷 회수 → **즉시 종료/삭제(상시 기동 금지)**. 시간당 단가·리전 GPU 쿼터는 콘솔 미실측 → **확인 필요** |
| **보조** | macOS Pro(Apple Silicon/MPS) | 녹음·추론 보조만. CUDA 전용 패키지 제약으로 학습 메인은 비권장 |

### 8GB VRAM 현실 판정 요약 (상세 근거는 [02 모듈 2절](02-disentanglement-and-training.md#2-8gb-vram-현실-판정))

- **GPT-SoVITS (MIT)**: `bf16`/`fp16`, `batch_size=1–2`, (지원되는 학습 루프에서는) gradient accumulation 조합으로 **추론·소규모 LoRA/미세조정이 현실적으로 가능**. 공식 Changelog가 v3 LoRA 8GB를 명시한다. Windows 통합 패키지(`go-webui.bat`/`go-webui.ps1`) 또는 `pwsh -F install.ps1 ...` 경로를 쓴다.
- **Fun-CosyVoice3-0.5B (Apache-2.0)**: **추론(FP16/INT8 시도)·LoRA는 8GB 대상**, 풀 파인튜닝은 8GB에서 OOM 위험이 크므로 **Colab T4 15GB 또는 LoRA로 분리**한다.
- **전처리·특징 추출**: GPT-SoVITS는 WebUI 1A 단계, CosyVoice는 공식 추출 스크립트가 한다. 이 단계를 먼저 끝내면 본 학습 때 인코더가 VRAM을 차지하지 않는다.
- **메모리 절감 체크리스트**: `bf16`(RTX 30/40 세대 네이티브) / 구형은 `fp16`, `gradient_checkpointing`, `batch_size=1`, `bitsandbytes` 8-bit AdamW(공식 지원표 기준 Windows 11 x86-64 + PyTorch ≥2.6, Python ≥3.10; 리눅스 전용 스택은 WSL2), `num_workers=0`(Windows `spawn` 주의사항).
- Windows 실무 주의: PowerShell `PYTHONUTF8=1`, 짧은 작업 경로(260자 제한 회피), 네이티브 Windows(GPT-SoVITS·전처리) vs WSL2(CosyVoice 학습·CUDA 확장 빌드) 선택 기준.

## 3. 다른 폴더와의 관계

- [`recorder/`](../recorder/README.md): 대본 파일을 읽어 녹음하고 `recordings.jsonl` 을 만든다. ③ 녹음 단계에서 쓴다.
- [`eval-ui/`](../eval-ui/README.md): `me`/`base`/`tuned` WAV 를 문장 번호로 묶어 평가 매니페스트를 만들고, 브라우저 단일 HTML 로 블라인드 튜링(2AFC)과 MUSHRA(3.5 kHz·7 kHz 앵커, 동일 열화 토글)로 직접 들어 비교한다. ①·④의 주관 평가를 맡는다.
- [`voice-spec/`](../voice-spec/README.md): 이미 있는 긴 녹음을 3–10초로 자르고 형식을 검사한다. 녹음기를 쓰지 않을 때의 대안이다.
- [`research/`](../research/README.md): 이 문서의 수치와 판단이 나온 실험과 재현 명령이 있다.

## 4. 라이선스 허용/제외 매트릭스

### 4.1 데이터셋

| 대상 | 라이선스 | 판정 | 근거·비고 |
| --- | --- | --- | --- |
| **Zeroth-Korean** (OpenSLR 40) | **CC BY 4.0** | ✅ 허용(주력) | <https://www.openslr.org/40/>. 학습 51.6h+평가 1.2h, 105명+10명, 3,000문장. 저자·출처·라이선스 링크·변경 사실 고지 |
| **Common Voice 한국어** | **CC0-1.0** | ✅ 허용(보조, 내용 한정) | Mozilla Data Collective 전용 배포. "화자 음성 복제·모방 금지", "재호스팅 금지" 제약 준수 — 화자 음색 학습에 쓰지 않고 문장·내용 보강에만 사용 |
| KSS | CC BY-NC-SA 4.0 | ❌ 제외 | NC(비상업)+SA |
| Seoul Corpus (OpenSLR 113) | CC BY-NC 2.0 | ❌ 제외 | NC |
| KsponSpeech·AI Hub 자유대화/방송 등 재배포본 | AI Hub 약관(내국인 승인·제3자 재배포 제한) | ❌ 제외 | 재배포 제한·약관 확인 필요 |
| Pansori-TEDxKR·MagicHub ASR-KCSC·ETRI KMSAV 등 | CC BY-NC-ND / NC-SA | ❌ 제외 | NC/ND/SA |

`build_dataset_manifest.py` 는 **`Apache-2.0`, `MIT`, `CC-BY-4.0`, `CC0-1.0` 만 통과**시키고, `NC`/`ND`/`SA` 또는 미확인 라이선스가 하나라도 있으면 종료 코드 1로 거부한다.

### 4.2 모델·도구 (코드 라이선스와 가중치 라이선스를 분리해 확인)

링크가 달린 가중치 라이선스는 2026-12-22에 그 버전의 모델 카드에서 확인했다([E18](../research/README.md)).

| 모델/도구 | 코드 라이선스 | 가중치 라이선스 | 판정·주의 |
| --- | --- | --- | --- |
| **Fun-CosyVoice3-0.5B** (FunAudioLLM/CosyVoice) | **Apache-2.0** | [**Apache-2.0**](https://huggingface.co/FunAudioLLM/Fun-CosyVoice3-0.5B-2512/blob/29e01c4e8d000f4bcd70751be16fa94bf3d85a18/README.md) | ✅ 주력. 단 모델 카드의 "academic purposes only" 면책 문구 해석이 공개 이슈(`QwenAudio/CosyVoice` #1973)로 확인 중 → 상업 배포 전 확인 항목 |
| **GPT-SoVITS** (bilibili/GPT-SoVITS, 구 RVC-Boss 주소) | **MIT** | [**MIT**](https://huggingface.co/lj1995/GPT-SoVITS/blob/8f8857563c040d542de108a2c18b0425abd6c9c5/README.md) | ✅ 로컬 8GB 주력. UVR5·Damo ASR·Faster Whisper·G2PW·BigVGAN 등 선택 다운로드 구성요소는 각자 라이선스 확인 |
| **Qwen3-TTS** (0.6B Base 등) | **Apache-2.0** | [**Apache-2.0**](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-0.6B-Base/blob/5d83992436eae1d760afd27aff78a71d676296fc/README.md) | 선택적 비교군. 2026-12-31에 가중치 권리를 다시 확인했다. [비교용 워커](../engines/qwen3_tts/README.md)로 학습 없이 비교한다 |
| F5-TTS | MIT | [**CC-BY-NC-4.0**](https://huggingface.co/SWivid/F5-TTS/blob/84e5a410d9cead4de2f847e7c9369a6440bdfaca/README.md) (Emilia 학습 때문) | ❌ 가중치 제외(비상업) |
| Fish Speech / OpenAudio | 별도 커뮤니티 라이선스 | [CC-BY-NC-SA-4.0](https://huggingface.co/fishaudio/fish-speech-1.5/blob/275a984d33c33659e39eed41ff5bcd6e67517f4c/README.md)(1.5 기준) | ❌ 제외 |
| HuBERT (fairseq) | MIT | fairseq README는 사전학습 모델에도 MIT 적용 명시(일부 HF 카드는 Apache-2.0) | ⚠️ 모델별 표기 확인 |
| ContentVec | MIT | 원 배포 저장소의 가중치 별도 표기 확인 필요 | ⚠️ 확인 필요 |
| SpeechBrain ECAPA-TDNN (`spkrec-ecapa-voxceleb`) | Apache-2.0 | 카드 Apache-2.0, 학습 데이터 VoxCeleb(CC BY 4.0, 원본 영상 저작권 유지; 출처 간 상업 문구 엇갈림) | ⚠️ 배포 전 데이터 계보 확인. 평가·특징 추출 용도로 먼저 사용 |
| bitsandbytes | MIT | — | 공식 설치 문서: Windows x86-64 CUDA 휠·8-bit 옵티마이저 지원(Python ≥3.10, PyTorch ≥2.6) |

## 5. 구성 파일

| 파일 | 역할 |
| --- | --- |
| [`README.md`](README.md) | 진입점(이 문서): 전체 흐름, 하드웨어 프로파일, 라이선스 매트릭스, 빠른 시작·체크리스트 |
| [`01-data-and-shadowing.md`](01-data-and-shadowing.md) | Zeroth-Korean·Common Voice ko 출처/구조/고지 의무, 대본 샘플링 전략, 낭독·섀도잉 녹음 프로토콜과 재녹음 판정 |
| [`02-disentanglement-and-training.md`](02-disentanglement-and-training.md) | 3분리 구조, 8GB VRAM 현실 판정·양자화 체크리스트, Windows 실무 주의, GPT-SoVITS/CosyVoice 학습 설정, 평가 지표 |
| [`03-docker-windows-quickstart.md`](03-docker-windows-quickstart.md) | Windows + Docker(`GPT-SoVITS-CU128-Lite`)로 띄우기: 폴더 구조, compose, GPU·가중치 확인, WebUI·API, `eval_tts.py synth` 경로 |
| [`scripts/prepare_prompts.py`](scripts/prepare_prompts.py) | 대본 프롬프트 생성(`prompts.jsonl`/`prompts.tsv`)과 `--verify-manifest` 검증 리포트(JSON/Markdown) |
| [`scripts/build_dataset_manifest.py`](scripts/build_dataset_manifest.py) | 라이선스 게이트, GPT-SoVITS 리스트(`wav\|speaker\|ko\|text`)·CosyVoice JSONL 변환, 누수 없는 train/val 분할 |
| [`scripts/eval_tts.py`](scripts/eval_tts.py) | 고정 문장 합성(`synth`), 받아쓰기(`transcribe`), 범주별 CER 비교표(`report`) |
| [`scripts/eval_sentences_ko.tsv`](scripts/eval_sentences_ko.tsv) | 평가 문장 30개(평서·의문·숫자·영어·발음·긴문장)와 들을 때 확인할 점. 직접 쓴 문장이며 학습에 넣지 않는다 |
| [`scripts/test_eval_tts.py`](scripts/test_eval_tts.py) | `unittest`: 가짜 서버·가짜 전사 모듈로 확인하는 `eval_tts.py` 의 입출력과 계산 |
| [`scripts/test_pipeline.py`](scripts/test_pipeline.py) | `unittest`: 정규화·중복 제거·결정적 샘플링·덮어쓰기 방지·매핑/길이/라이선스 검출·라이선스 게이트·누수 0건·Windows 경로·BOM/UTF-8 |
| [`notebooks/colab_t4_quickstart.md`](notebooks/colab_t4_quickstart.md) | Colab T4(15GB)에서 Fun-CosyVoice3를 돌리는 단계별 셀 런북(실제 GPU 미검증 명시) |
| [`.gitignore`](.gitignore) | `__pycache__/`, `*.pyc`, `data/`, `*.wav`, `*.flac`, `*.pt`, `*.ckpt`, `*.npy` |

주관 평가(블라인드 튜링·MUSHRA) 도구와 평가 세트 준비 스크립트는 [`eval-ui/`](../eval-ui/README.md) 에 있다.

## 6. 빠른 시작

> 모든 명령은 **리포 루트**에서 실행한다. 녹음과 결과는 루트의 `data/` 에 생기고, 루트 `.gitignore` 가 막는다.

명령은 PowerShell과 bash에서 똑같이 동작하도록 한 줄로 적었다. Linux·macOS·WSL2에서는 `python` 대신 `python3` 를 쓴다.

아래 명령은 Windows PowerShell 또는 표시된 bash, cwd 저장소 루트, Python 3.10 이상,
data 읽기·쓰기 권한을 전제로 한다. GPU 확인은 NVIDIA 드라이버가 필요하다.
Docker exec는 실행 중인 컨테이너의 GPT-SoVITS 루트에서 동작한다. 테스트는 OK를 확인한다.

### 6.1 환경 확인

```powershell
# PowerShell (Windows)
$env:PYTHONUTF8 = "1"
python --version          # Python 3.10+ 권장 (3.8+ 표준 라이브러리로 스크립트 동작)
nvidia-smi                # RTX 4060 Laptop 8GB, 드라이버/CUDA 확인
```

```bash
# Linux / macOS / WSL2
python3 --version
```

### 6.2 기준선 — 학습하기 전에 먼저 들어 본다

학습하지 않은 모델도 참조 음성 하나로 내 목소리를 흉내 낸다. 이 결과를 먼저 재 두면 녹음을 더 모을지, 입력 문장을 다듬을지, 학습 없이 쓸지를 근거를 보고 고를 수 있다. 참조 음성은 **본인 목소리나 동의받은 목소리만** 쓴다.

Windows에서 Docker Desktop으로 띄우는 경우에는 [03 모듈](03-docker-windows-quickstart.md)의 순서를 따른다. API 서버는 `docker exec -it GPT-SoVITS-CU128-Lite python api_v2.py -a 0.0.0.0 -p 9880` 으로 켜고, `synth` 는 컨테이너 안에서 `--ref-audio /workspace/GPT-SoVITS/korean-tts-kit/data/eval/ref.wav` 로 실행한다(호스트와 컨테이너의 경로가 다르다).

1. GPT-SoVITS 폴더에서 API 서버를 켠다. 아래 경로는 Windows 통합 패키지 기준이다.

   ```powershell
   runtime\python.exe api_v2.py -a 127.0.0.1 -p 9880
   ```

2. 다른 창을 열어 고정 문장 30개를 합성한다. `--ref-audio` 는 3–10초 WAV, `--ref-text` 는 그 음성에서 실제로 말한 문장이다. 가중치를 적지 않으면 서버 설정의 기본 모델이 쓰이므로 비교할 때는 반드시 적는다. 쓴 설정은 `run.json` 에 남는다.

   ```powershell
   python pipeline/scripts/eval_tts.py synth --ref-audio data/eval/ref.wav --ref-text "참조 음성에서 말한 문장" --out-dir data/eval/base --sovits-weights GPT_SoVITS/pretrained_models/v2Pro/s2Gv2ProPlus.pth --gpt-weights GPT_SoVITS/pretrained_models/s1v3.ckpt
   ```

3. 같은 30문장을 직접 읽어 `data/eval/me/` 에 저장한다(약 2분 분량). 파일 이름에 문장 번호가 들어 있으면 된다(`s01.wav`, `read_s01_take01.wav`).

4. 받아 적고 비교한다. 전사는 `pip install faster-whisper` 가 필요하고 기본으로 CPU에서 돈다(4코어 CPU에서 문장당 약 5초).

   ```powershell
   python pipeline/scripts/eval_tts.py transcribe --wav-dir data/eval/me
   python pipeline/scripts/eval_tts.py transcribe --wav-dir data/eval/base
   python pipeline/scripts/eval_tts.py report --system me=data/eval/me --system base=data/eval/base
   ```

표를 읽는 법과 다음 행동을 고르는 기준은 [02 모듈 5절](02-disentanglement-and-training.md#5-객관적-평가-지표)에 있다.

### 6.3 대본 프롬프트 만들기

```powershell
python pipeline/scripts/prepare_prompts.py --input data/zeroth/train_data_01 --out-dir data/prompts --target-count 50 --seed 42
```

- 출력: `data/prompts/prompts.jsonl`, `data/prompts/prompts.tsv`. 기존 파일이 있으면 `--overwrite` 없이는 쓰지 않는다.
- 폴더를 넘기면 그 아래 `*.trans.txt` 를 모두 읽는다. 셸마다 처리가 다른 와일드카드(`*`)는 쓰지 않는다.
- 다른 파일을 더하려면 `--input` 을 한 번 더 쓴다. Zeroth-Korean 대본에 없는 질문·숫자·영어 문장은 직접 써서 더한다([01 모듈 1.1절](01-data-and-shadowing.md#11-zeroth-korean-openslr-40--핵심-대본발음-레버리지)).

### 6.4 녹음 매핑 검증

[녹음기](../recorder/README.md)에 `data/prompts/prompts.tsv` 를 불러와 녹음하고, 저장된 WAV와 `recordings.jsonl` 을 `data/recordings/` 에 둔다. 목록을 직접 적을 때의 형식은 [01 모듈 3.3절](01-data-and-shadowing.md#33-녹음-매니페스트recordingsjsonl)에 있다.

```powershell
python pipeline/scripts/prepare_prompts.py --verify-manifest data/recordings/recordings.jsonl --prompts data/prompts/prompts.jsonl --check-files --report-json data/reports/verify.json --report-md data/reports/verify.md
```

이 검사는 파일의 길이와 형식만 본다. 대본과 다르게 읽은 녹음은 받아쓰기로 찾는다. 오류율이 높은 문장부터 나오므로 위에서부터 들어 보고 다시 녹음한다.

```powershell
python pipeline/scripts/eval_tts.py transcribe --wav-dir data/recordings --sentences data/prompts/prompts.tsv
python pipeline/scripts/eval_tts.py report --system rec=data/recordings --sentences data/prompts/prompts.tsv --worst 10
```

한 문장을 여러 번 읽었으면 이름순으로 마지막 녹음만 받아 적고, 빠진 파일 이름을 끝에 알려 준다. 그 파일도 학습에 쓰려면 직접 들어 확인한다.

### 비교용 음성 고정

검증한 recordings.jsonl과 eval/ref.current.json이 있는 data를 [내보내기 CLI](../README.md#voice-export)로
미리 확인하고 dir 형식으로 보관한다. 누락이 없고 is_current_ref가 참인 항목이 하나인지 확인한다.
[백엔드 비교](../docs/backend-comparison.md)에서는 해당 rel_path와 SHA-256을 고정한다.
내보낸 인덱스는 아래 학습 목록의 입력으로 사용하지 않는다.

### 6.5 학습 매니페스트 빌드(라이선스 게이트·누수 검증)

```powershell
python pipeline/scripts/build_dataset_manifest.py --input data/recordings/recordings.jsonl --gpt-sovits-list data/manifests/gpt_sovits_all.list --cosyvoice-jsonl data/manifests/cosyvoice_all.jsonl --split-dir data/manifests/splits --val-ratio 0.1 --seed 42 --report data/manifests/build_report.json
```

- GPT-SoVITS 리스트 한 줄은 `wav|speaker|ko|text` (공식 언어 사전에 맞춰 소문자 `ko`)이고 wav 는 절대 경로다. 녹음 폴더를 옮기면 다시 빌드한다. CosyVoice JSONL 의 `audio` 는 매니페스트에 적힌 경로 그대로이고 `split`(`train`/`val`), `license`, `duration_sec` 등이 들어간다.
- 같은 문장·같은 `prompt_id` 는 train/val 에 동시에 들어가지 않도록 묶어서 나누며, 빌드 후 누수 0건을 다시 검증한다.
- `--val-ratio > 0` 인데 문장·화자 겹침 때문에 검증 세트를 하나도 만들 수 없으면 빈 검증 파일을 쓰지 않고 종료 코드 2로 멈춘다. 학습 전용으로 빌드하려면 `--val-ratio 0` 을 명시한다.

### 6.6 미세조정하고 다시 재기

- **GPT-SoVITS (로컬 8GB)**: [02 모듈 2.1절](02-disentanglement-and-training.md#21-gpt-sovits--windows-로컬-8gb-주력-경로)의 통합 패키지 경로 → `gpt_sovits_train.list` 로 1A 포맷팅 → 1B 미세조정(SoVITS LoRA/v2Pro, batch 1–2).
- **다시 재기**: 1B가 저장한 가중치로 같은 문장을 합성해 기준선과 비교한다. 참조 음성은 바꾸지 않는다.

  ```powershell
  python pipeline/scripts/eval_tts.py synth --ref-audio data/eval/ref.wav --ref-text "참조 음성에서 말한 문장" --out-dir data/eval/tuned --sovits-weights "<저장된 .pth>" --gpt-weights "<저장된 .ckpt>"
  python pipeline/scripts/eval_tts.py transcribe --wav-dir data/eval/tuned
  python pipeline/scripts/eval_tts.py report --system me=data/eval/me --system base=data/eval/base --system tuned=data/eval/tuned
  ```

- **Fun-CosyVoice3-0.5B**: 위 한 바퀴를 끝낸 뒤 [Colab 런북](notebooks/colab_t4_quickstart.md)에서 학습 없이 같은 문장을 합성해 먼저 비교한다. 학습(LoRA·풀 파인튜닝)은 이 비교에서 더 나을 때만 시작한다.

### 6.7 테스트

```powershell
python -m py_compile pipeline/scripts/prepare_prompts.py pipeline/scripts/build_dataset_manifest.py pipeline/scripts/eval_tts.py
python -m unittest discover -s pipeline/scripts -p 'test_*.py' -v
```

## 7. 체크리스트

- [ ] 학습하기 전에 `me` 와 `base` 를 같은 문장으로 비교한 표를 남겼는가
- [ ] 미세조정 결과가 `base` 보다 나은가 (95% 구간이 0을 포함하지 않고, 직접 들어도 나은가)
- [ ] 데이터 라이선스가 `Apache-2.0`/`MIT`/`CC-BY-4.0`/`CC0-1.0` 중 하나인가 (NC/ND/SA/미확인 0건)
- [ ] Zeroth-Korean 출처·저자·라이선스·변경 사실 고지를 남겼는가
- [ ] Common Voice ko는 화자 복제·재호스팅에 쓰지 않았는가
- [ ] 대본은 중복 제거·길이 필터(3–10초 목표)를 거쳤고 `--seed` 로 재현 가능한가
- [ ] `--verify-manifest` 가 PASS (매핑 누락 0, 길이 이탈 0, 라이선스 위반 0)인가
- [ ] 실제 음성 파일·전사문이 git 에 들어가지 않았는가 (`git status`, `*.wav`/`data/` 0건)
- [ ] `build_dataset_manifest.py` 가 누수 0건으로 OK 인가
- [ ] GPT-SoVITS는 Windows 네이티브 8GB 설정(`bf16`/`fp16`, batch 1–2, LoRA/v2Pro)으로 시작했는가
- [ ] Fun-CosyVoice3 풀 파인튜닝은 8GB에서 시도하지 않고 Colab T4 15GB/GCP Spot VM으로 넘겼는가
- [ ] GCP Spot VM을 쓰면 체크포인트 회수 후 즉시 중지·삭제했는가
- [ ] 평가 문장을 학습에 넣지 않았고, 참조 음성과 시드를 바꾸지 않고 비교했는가

## 8. 확인하지 않은 것(미실측)

- 이 Windows PC(RTX 4060 Laptop 8GB)에서의 **실제 VRAM 피크·학습 시간·품질 수치**는 측정하지 않았다. 문서의 VRAM·배치·에폭 수치는 공식 문서 근거 또는 "추정/권장(미실측)"으로 표시했다.
- 6절의 `python` 명령은 PowerShell 7.4(Linux)와 bash에서 적힌 순서대로 실행해 확인했다(합성 서버와 전사 모델은 가짜). **Windows PC에서는 실행하지 않았다.**
- `eval_tts.py synth` 는 `api_v2.py` 설명에 적힌 주소와 형식에 맞춰 만들고 가짜 서버로 시험했다. **실제 GPT-SoVITS 서버에 연결해 음성을 만들어 보지는 않았다.** 통합 패키지 안의 파이썬 경로와 v2ProPlus 가중치를 API로 바꾸는 동작도 확인하지 않았다.
- Windows + Docker 경로는 2026-12-23에 Lite 이미지(`latest-cu128-lite`)로 `api_v2.py` 기동·한국어 합성 1회(`POST /tts`)까지 확인했고, Full 이미지로 컨테이너 실행·GPU 인식·`webui.py ko_KR` 화면 열림(`starlette<1.0.0` 고정 후)까지 확인했다. 범위는 [03 모듈 7절](03-docker-windows-quickstart.md#7-확인한-것과-확인하지-않은-것)에 있다.
- Colab T4 15GB·GCP Spot VM에서의 실제 학습 실행은 GPU가 없어 하지 않았다([Colab 런북](notebooks/colab_t4_quickstart.md) 상단에 명시).
- GCP 시간당 단가·리전별 GPU 쿼터는 콘솔에서 확인하지 않았다(**확인 필요**).
- Fun-CosyVoice3 모델 카드의 "academic purposes only" 문구와 Apache-2.0의 관계, ECAPA-TDNN 공개 가중치의 VoxCeleb 데이터 계보는 법적 확인 항목으로 남긴다.
