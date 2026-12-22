# TTS·VC(음성 합성·음성 변환) 학습 파이프라인 플레이북

상업·공개 가능한 오픈 데이터셋·오픈 웨이트만으로 한국어 **TTS(음성 합성)·VC(음성 변환)** 학습 파이프라인을 다시 실행(replay)할 수 있게 모듈화한 플레이북이다.

핵심 철학은 **단순 `faster-whisper` 전사 프로토타이핑을 배제**하고, ① 오픈 한국어 음성 데이터셋의 **원문 대본으로 사용자가 낭독·섀도잉(shadowing)** 해 자기 데이터를 모으고, ② **발음/내용(content)과 화자 음색(timbre)·운율(F0/duration)을 분리(disentanglement)** 해 발음은 오픈 데이터셋(`Zeroth-Korean`, CC BY 4.0)의 힘을 레버리지하며 음색은 사용자 녹음으로 학습하고, ③ **`Fun-CosyVoice3-0.5B`(Apache-2.0)** 와 **`GPT-SoVITS`(MIT)** 오픈 웨이트에서 미세조정하는 것이다.

> 기준일: 2026-12-22(KST). 이 플레이북의 스크립트는 Python 3 표준 라이브러리만 쓰고 합성 데이터로 단위 테스트한다. 실제 개인 음성·전사문·모델 가중치는 저장소에 넣지 않는다(`.gitignore`).

## 1. 아키텍처 개요 (4단계)

```text
① 대본 큐레이션                 ② 낭독·섀도잉 수집·정렬           ③ 3분리 설계·특징 캐시               ④ 미세조정·평가
Zeroth-Korean(CC BY 4.0)  ──►  사용자가 prompts.tsv를 보고     ──►  Content: G2P/IPA + HuBERT/      ──►  GPT-SoVITS (로컬 8GB 주력)
Common Voice ko(CC0)           낭독/섀도잉 녹음(무압축 WAV)          ContentVec (발음·내용)               Fun-CosyVoice3-0.5B (추론/LoRA,
prepare_prompts.py             recordings.jsonl 매핑               Speaker: ECAPA-TDNN (음색)           풀 파인튜닝은 Colab T4/GCP)
  · 길이 필터(3–10초 목표)      prepare_prompts.py                    Prosody: F0·에너지·duration        build_dataset_manifest.py
  · 중복 제거 · 정규화            --verify-manifest                   오프라인 배치 추출 → .npy/.pt 캐시    · 라이선스 게이트 · 누수 없는
  · 음소/받침 다양성 층화 샘플링    · 매핑 누락/길이 이탈/라이선스          학습 시 인코더 언로드                  train/val 분할
                                                                                                          · GPT-SoVITS list / JSONL
```

1. **대본 큐레이션** — [01 모듈](01-data-and-shadowing.md). `prepare_prompts.py` 가 Zeroth-Korean `*.trans.txt`(또는 TSV/JSONL)에서 문장을 정규화·중복 제거·길이 필터한 뒤, 한글 초성/중성/종성·받침·연음 특징과 길이 구간으로 층화 샘플링해 `prompts.jsonl`+`prompts.tsv` 를 만든다.
2. **낭독·섀도잉 수집·정렬** — [01 모듈](01-data-and-shadowing.md). 사용자가 대본을 보고 낭독하거나 오픈 화자를 따라 읽어 녹음하고(`recordings.jsonl`), `prepare_prompts.py --verify-manifest` 로 원본 대본 ↔ 녹음 파일 매핑 누락, 길이 이탈(기본 3.0–10.0초), 라이선스 허용 여부를 점검한다.
3. **발음/화자/운율 분리 설계** — [02 모듈](02-disentanglement-and-training.md). 내용(Content)은 HuBERT/ContentVec과 한국어 G2P/IPA 음소, 음색(Speaker)은 ECAPA-TDNN 임베딩, 운율(Prosody)은 F0·에너지·duration으로 나눈다. 모든 특징은 오프라인 배치로 미리 추출해 캐시하고 본 학습 때 인코더를 VRAM에서 내린다.
4. **미세조정·평가** — [02 모듈](02-disentanglement-and-training.md). `build_dataset_manifest.py` 의 라이선스 게이트와 누수 없는 train/val 분할을 통과한 데이터로 **GPT-SoVITS**(로컬 8GB 주력)와 **Fun-CosyVoice3-0.5B**(8GB에서는 추론·양자화/LoRA, 풀 파인튜닝은 Colab T4 15GB 또는 GCP Spot VM)를 미세조정하고 CER/WER·화자 유사도·F0 상관·MOS로 평가한다.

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
- **전처리·특징 추출**(HuBERT/ContentVec·ECAPA-TDNN, CosyVoice campplus/speech tokenizer): 오프라인 배치로 미리 추출해 `.npy`/`.pt` 로 캐시하고, 본 학습 시 인코더를 VRAM에서 내린다.
- **메모리 절감 체크리스트**: `bf16`(RTX 30/40 세대 네이티브) / 구형은 `fp16`, `gradient_checkpointing`, `batch_size=1`, `bitsandbytes` 8-bit AdamW(공식 지원표 기준 Windows 11 x86-64 + PyTorch ≥2.6, Python ≥3.10; 리눅스 전용 스택은 WSL2), `num_workers=0`(Windows `spawn` 주의사항).
- Windows 실무 주의: PowerShell `PYTHONUTF8=1`, 짧은 작업 경로(260자 제한 회피), 네이티브 Windows(GPT-SoVITS·전처리) vs WSL2(CosyVoice 학습·CUDA 확장 빌드) 선택 기준.

## 3. PR #69(`ai/playbooks/tts-voice-spec/`)와의 연계

- [PR #69](https://github.com/oomia-dev/TIL/pull/69) 는 사용자 음성의 **마스터 보관본·무음 기준 분할·전사 검증 규격**(무압축 PCM WAV, 3.0–10.0초, `metadata.csv`, `prepare_and_split.py`·`validate_dataset.py`)을 담은 별도 플레이북이며, 2026-12-22 기준 승인 대기 중이다.
- 이 플레이북의 ①–②단계는 PR #69의 규격을 전제로 **대본 프롬프트 매니페스트와 녹음 매핑 검증**을 추가하는 짝이다. PR #69가 병합되면 `ai/playbooks/tts-voice-spec/` 의 분할·검증 스크립트로 녹음을 만든 뒤 이 플레이북의 `--verify-manifest` 와 `build_dataset_manifest.py` 로 이어 간다. (미병합 상태이므로 이 문서에서는 상대 경로 링크를 만들지 않고 PR 링크만 둔다.)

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

| 모델/도구 | 코드 라이선스 | 가중치 라이선스 | 판정·주의 |
| --- | --- | --- | --- |
| **Fun-CosyVoice3-0.5B** (FunAudioLLM/CosyVoice) | **Apache-2.0** | **Apache-2.0** (HF 카드 메타데이터) | ✅ 주력. 단 모델 카드의 "academic purposes only" 면책 문구 해석이 공개 이슈(`QwenAudio/CosyVoice` #1973)로 확인 중 → 상업 배포 전 확인 항목 |
| **GPT-SoVITS** (bilibili/GPT-SoVITS, 구 RVC-Boss 주소) | **MIT** | **MIT** (`lj1995/GPT-SoVITS`, HF) | ✅ 로컬 8GB 주력. UVR5·Damo ASR·Faster Whisper·G2PW·BigVGAN 등 선택 다운로드 구성요소는 각자 라이선스 확인 |
| **Qwen3-TTS** (0.6B Base 등) | **Apache-2.0** | **Apache-2.0** | ✅ 선택적 비교군 |
| F5-TTS | MIT | **CC-BY-NC-4.0** (Emilia 학습 때문) | ❌ 가중치 제외(비상업) |
| Fish Speech / OpenAudio | 별도 커뮤니티 라이선스 | Research / CC BY-NC-SA | ❌ 제외 |
| HuBERT (fairseq) | MIT | fairseq README는 사전학습 모델에도 MIT 적용 명시(일부 HF 카드는 Apache-2.0) | ⚠️ 모델별 표기 확인 |
| ContentVec | MIT | 원 배포 저장소의 가중치 별도 표기 확인 필요 | ⚠️ 확인 필요 |
| SpeechBrain ECAPA-TDNN (`spkrec-ecapa-voxceleb`) | Apache-2.0 | 카드 Apache-2.0, 학습 데이터 VoxCeleb(CC BY 4.0, 원본 영상 저작권 유지; 출처 간 상업 문구 엇갈림) | ⚠️ 배포 전 데이터 계보 확인. 평가·특징 추출 용도로 먼저 사용 |
| bitsandbytes | MIT | — | 공식 설치 문서: Windows x86-64 CUDA 휠·8-bit 옵티마이저 지원(Python ≥3.10, PyTorch ≥2.6) |

## 5. 구성 파일

| 파일 | 역할 |
| --- | --- |
| [`README.md`](README.md) | 진입점(이 문서): 아키텍처, 하드웨어 프로파일, 라이선스 매트릭스, 빠른 시작·체크리스트 |
| [`01-data-and-shadowing.md`](01-data-and-shadowing.md) | Zeroth-Korean·Common Voice ko 출처/구조/고지 의무, 대본 샘플링 전략, 낭독·섀도잉 녹음 프로토콜과 재녹음 판정 |
| [`02-disentanglement-and-training.md`](02-disentanglement-and-training.md) | 3분리 구조, 8GB VRAM 현실 판정·양자화 체크리스트, Windows 실무 주의, GPT-SoVITS/CosyVoice 학습 설정, 평가 지표 |
| [`scripts/prepare_prompts.py`](scripts/prepare_prompts.py) | 대본 프롬프트 생성(`prompts.jsonl`/`prompts.tsv`)과 `--verify-manifest` 검증 리포트(JSON/Markdown) |
| [`scripts/build_dataset_manifest.py`](scripts/build_dataset_manifest.py) | 라이선스 게이트, GPT-SoVITS 리스트(`wav\|speaker\|ko\|text`)·CosyVoice JSONL 변환, 누수 없는 train/val 분할 |
| [`scripts/test_pipeline.py`](scripts/test_pipeline.py) | `unittest`: 정규화·중복 제거·결정적 샘플링·덮어쓰기 방지·매핑/길이/라이선스 검출·라이선스 게이트·누수 0건·Windows 경로·BOM/UTF-8 |
| [`notebooks/colab_t4_quickstart.md`](notebooks/colab_t4_quickstart.md) | Colab T4(15GB)에서 Fun-CosyVoice3를 돌리는 단계별 셀 런북(실제 GPU 미검증 명시) |
| [`.gitignore`](.gitignore) | `__pycache__/`, `*.pyc`, `data/`, `*.wav`, `*.flac`, `*.pt`, `*.ckpt`, `*.npy` |

## 6. 빠른 시작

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

### 6.2 1단계 — 대본 프롬프트 만들기

```bash
python3 ai/playbooks/tts-vc-pipeline/scripts/prepare_prompts.py \
  --input data/zeroth/train_data_01 \
  --out-dir data/prompts \
  --target-count 50 \
  --seed 42
```

- 출력: `data/prompts/prompts.jsonl`, `data/prompts/prompts.tsv`. 기존 파일이 있으면 `--overwrite` 없이는 쓰지 않는다.
- 폴더를 넘기면 그 아래 `*.trans.txt` 를 모두 읽는다. 셸마다 처리가 다른 와일드카드(`*`)는 쓰지 않는다.
- 다른 파일을 더하려면 `--input` 을 한 번 더 쓴다. Zeroth-Korean 대본에 없는 질문·숫자·영어 문장은 직접 써서 더한다([01 모듈 1.1절](01-data-and-shadowing.md#11-zeroth-korean-openslr-40--핵심-대본발음-레버리지)).

### 6.3 2단계 — 녹음 매핑 검증

```bash
python3 ai/playbooks/tts-vc-pipeline/scripts/prepare_prompts.py \
  --verify-manifest data/recordings/recordings.jsonl \
  --prompts data/prompts/prompts.jsonl \
  --check-files \
  --report-json data/reports/verify.json \
  --report-md data/reports/verify.md
```

### 6.4 3단계 — 학습 매니페스트 빌드(라이선스 게이트·누수 검증)

```bash
python3 ai/playbooks/tts-vc-pipeline/scripts/build_dataset_manifest.py \
  --input data/recordings/recordings.jsonl \
  --gpt-sovits-list data/manifests/gpt_sovits_all.list \
  --cosyvoice-jsonl data/manifests/cosyvoice_all.jsonl \
  --split-dir data/manifests/splits \
  --val-ratio 0.1 --seed 42 \
  --report data/manifests/build_report.json
```

- GPT-SoVITS 리스트 한 줄은 `wav|speaker|ko|text` (공식 언어 사전에 맞춰 소문자 `ko`)이고 wav 는 절대 경로다. 녹음 폴더를 옮기면 다시 빌드한다. CosyVoice JSONL 의 `audio` 는 매니페스트에 적힌 경로 그대로이고 `split`(`train`/`val`), `license`, `duration_sec` 등이 들어간다.
- 같은 문장·같은 `prompt_id` 는 train/val 에 동시에 들어가지 않도록 묶어서 나누며, 빌드 후 누수 0건을 다시 검증한다.
- `--val-ratio > 0` 인데 문장·화자 겹침 때문에 검증 세트를 하나도 만들 수 없으면 빈 검증 파일을 쓰지 않고 종료 코드 2로 멈춘다. 학습 전용으로 빌드하려면 `--val-ratio 0` 을 명시한다.

### 6.5 4단계 — 학습·평가

- **GPT-SoVITS (로컬 8GB)**: [02 모듈 2.1절](02-disentanglement-and-training.md#21-gpt-sovits--windows-로컬-8gb-주력-경로)의 통합 패키지 경로 → `gpt_sovits_train.list` 로 1A 포맷팅 → 1B 미세조정(SoVITS LoRA/v2Pro, batch 1–2) → 1C 추론.
- **Fun-CosyVoice3-0.5B**: 8GB에서는 추론·LoRA, 풀 파인튜닝은 [Colab 런북](notebooks/colab_t4_quickstart.md) 또는 GCP Spot VM(짧게 생성→회수→삭제)으로 넘긴다.
- 평가: CER/WER, ECAPA-TDNN 코사인 유사도, F0 상관, MOS 청취 체크리스트([02 모듈 5절](02-disentanglement-and-training.md#5-객관적-평가-지표)).

### 6.6 테스트

```bash
python3 -m py_compile ai/playbooks/tts-vc-pipeline/scripts/prepare_prompts.py \
  ai/playbooks/tts-vc-pipeline/scripts/build_dataset_manifest.py \
  ai/playbooks/tts-vc-pipeline/scripts/test_pipeline.py
python3 -m unittest discover -s ai/playbooks/tts-vc-pipeline/scripts -p 'test_*.py' -v
```

## 7. 체크리스트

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
- [ ] 평가를 `split=val` 문장으로만 했고 기준 모델과 같은 조건으로 비교했는가

## 8. 확인하지 않은 것(미실측)

- 이 Windows PC(RTX 4060 Laptop 8GB)에서의 **실제 VRAM 피크·학습 시간·품질 수치**는 측정하지 않았다. 문서의 VRAM·배치·에폭 수치는 공식 문서 근거 또는 "추정/권장(미실측)"으로 표시했다.
- Colab T4 15GB·GCP Spot VM에서의 실제 학습 실행은 GPU가 없어 하지 않았다([Colab 런북](notebooks/colab_t4_quickstart.md) 상단에 명시).
- GCP 시간당 단가·리전별 GPU 쿼터는 콘솔에서 확인하지 않았다(**확인 필요**).
- Fun-CosyVoice3 모델 카드의 "academic purposes only" 문구와 Apache-2.0의 관계, ECAPA-TDNN 공개 가중치의 VoxCeleb 데이터 계보는 법적 확인 항목으로 남긴다.
