# 03. Windows + Docker 빠른 시작 — GPT-SoVITS-CU128-Lite

이 모듈은 **Windows 11에서 Docker Desktop으로 GPT-SoVITS를 띄워 `korean-tts-kit` 과 함께 쓰는 순서**를 처음부터 적는다. 7z 통합 패키지 내려받기와 conda 설치가 막혀 Docker로 넘어왔을 때(2026-12-23, 이 PC: RTX 4060 Laptop 8GB)를 기준으로 한다. [pipeline/README.md](README.md) 6절의 명령은 Windows 통합 패키지(`runtime\python.exe`) 기준이라 Docker에서는 경로 몇 곳이 달라진다. 달라지는 곳을 여기 모았다.

기본은 **Lite 이미지 `xxxxrt666/gpt-sovits:latest-cu128-lite` + `api_v2.py`** 다. `korean-tts-kit` 이 자체 UI(`studio/` · `eval-ui/` · `recorder/`)를 쓰므로 ASR·UVR5 사전 모델이 들어 있는 Full 이미지는 필요할 때만 고른다(2026-12-23 이 PC 실측 범위는 7절).

> 기준일: 2026-12-23(KST). 이 PC에서 실제로 실행해 확인한 범위와 확인하지 않은 것은 [7절](#7-확인한-것과-확인하지-않은-것)에 적었다.

## 1. 폴더 구조 — GPT-SoVITS가 최상위, 그 안에 korean-tts-kit

```text
<작업 폴더>\
└─ GPT-SoVITS\                     ← git clone https://github.com/bilibili/GPT-SoVITS.git
   ├─ docker-compose.yaml          ← 리포에 들어 있음
   ├─ api_v2.py · webui.py
   ├─ .git\info\exclude            ← korean-tts-kit/ 한 줄 추가 (커밋되지 않음)
   └─ korean-tts-kit\              ← git clone https://github.com/ooMia/korean-tts-kit.git
      ├─ pipeline\ · recorder\
      └─ data\                     ← 녹음·합성 결과 (git 제외)
```

이유는 셋이다.

- GPT-SoVITS 의 `docker-compose.yaml` 은 `.:/workspace/GPT-SoVITS` 로 **compose 파일이 있는 폴더를 컨테이너의 `/workspace/GPT-SoVITS` 로 마운트한다.** `korean-tts-kit` 을 그 안에 넣으면 compose 를 고치지 않아도 컨테이너에서 `/workspace/GPT-SoVITS/korean-tts-kit/` 로 보인다.
- 두 저장소는 각자 `git pull` 한다. GPT-SoVITS 저장소가 `korean-tts-kit/` 폴더를 추적하지 않도록 `.git/info/exclude` 에 한 줄을 넣는다. `.gitignore` 가 아니라 `.git/info/exclude` 에 넣는 것은 이 PC의 클론에만 적용하고 GPT-SoVITS 저장소에 커밋을 만들지 않기 위해서다.
- 녹음·합성 결과(`data/`, `*.wav` 등)는 `korean-tts-kit` 루트 `.gitignore` 가 막고, GPT-SoVITS 저장소에서는 `korean-tts-kit/` 폴더 전체가 exclude 된다.

### 1.1 받고 제외하기

```powershell
# GPT-SoVITS 와 korean-tts-kit 을 받을 상위 폴더에서
git clone https://github.com/bilibili/GPT-SoVITS.git
cd GPT-SoVITS
git clone https://github.com/ooMia/korean-tts-kit.git

# GPT-SoVITS 저장소가 korean-tts-kit 폴더를 건드리지 않게 로컬에서만 제외
Add-Content .git\info\exclude "`nkorean-tts-kit/"

git status --short
```

- `git status --short` 결과에 `korean-tts-kit` 이 보이지 않으면 제외가 먹은 것이다.
- `` "`nkorean-tts-kit/" `` 앞의 `` `n `` 은 줄바꿈이다. exclude 파일 끝에 줄바꿈이 없을 때 기존 줄에 이어 붙지 않게 첫머리에 넣는다.
- `korean-tts-kit` 은 비공개 저장소다. clone 이 인증을 묻는다면 이 PC에 GitHub 인증(자격 증명)이 되어 있는지 확인한다.
- 업데이트는 따로 한다: GPT-SoVITS 폴더에서 `git pull`(GPT-SoVITS), `git -C korean-tts-kit pull --ff-only`(korean-tts-kit).

## 2. 컨테이너 띄우기 (`GPT-SoVITS-CU128-Lite`)

GPT-SoVITS 저장소의 `docker-compose.yaml` 에는 서비스가 네 개 있다(2026-12-23 `main`): `GPT-SoVITS-CU126`, `GPT-SoVITS-CU126-Lite`, `GPT-SoVITS-CU128`, `GPT-SoVITS-CU128-Lite`. 공식 README 기준으로 `Lite` 는 ASR·UVR5 모델을 이미지에 넣지 않은 판이고, Full 은 들어 있다. **`korean-tts-kit` 은 자체 UI(`studio/` · `eval-ui/` · `recorder/`)와 `api_v2.py` 를 쓰므로 기본은 Lite 인 `GPT-SoVITS-CU128-Lite` 다.** ASR·UVR5 사전 모델이 필요할 때만 Full(`GPT-SoVITS-CU128`)을 고르거나 해당 모델을 따로 받는다. Lite 이미지와의 크기 비교·전환 기준은 [`docs/architecture-boundaries.md`](../docs/architecture-boundaries.md) 3절에 있다.

> **태그 주의**: 태그 없는 `xxxxrt666/gpt-sovits:latest` 는 `CU126-Lite` 를 가리킨다. CUDA 12.8 용 Lite 는 **`latest-cu128-lite`** 이고, 아래 서비스가 그 태그를 쓴다.

```powershell
# GPT-SoVITS 폴더에서 (docker-compose.yaml 이 있는 곳)
docker compose up -d GPT-SoVITS-CU128-Lite
```

리포의 `docker-compose.yaml` 에 적힌 `GPT-SoVITS-CU128-Lite` 설정:

| 설정 | 값 | 뜻 |
| --- | --- | --- |
| `image` | `xxxxrt666/gpt-sovits:latest-cu128-lite` | CUDA 12.8 용 Lite 이미지(ASR·UVR5 사전 모델 미포함). 처음 실행할 때 한 번 내려받는다([Docker Hub](https://hub.docker.com/r/xxxxrt666/gpt-sovits)) |
| `container_name` | `GPT-SoVITS-CU128-Lite` | 아래 `docker exec` 명령들이 쓰는 이름 |
| `ports` | `9871`–`9874`, `9880` | 9874=메인 WebUI, 9872=TTS 추론, 9873=UVR5, 9871=오디오 라벨링, 9880=API (`config.py`) |
| `volumes` | `.:/workspace/GPT-SoVITS` | compose 파일이 있는 폴더(GPT-SoVITS 저장소)를 컨테이너 `/workspace/GPT-SoVITS` 로 |
| `volumes` | `tools/asr/models` → `/workspace/models/asr_models`, `tools/uvr5/uvr5_weights` → `/workspace/models/uvr5_weights` | Lite 서비스에 함께 적힌 마운트. Lite 에서 빠진 ASR·UVR5 모델을 호스트에서 넣을 자리 |
| `environment` | `is_half=true` | fp16(반정밀도). GPU가 지원하면 메모리를 아낀다(공식 README) |
| `shm_size` | `"16g"` | 공유 메모리. Windows Docker Desktop 기본값이 작아 키워 둔다(공식 README) |
| `runtime` | `nvidia` | NVIDIA GPU를 컨테이너에 넘긴다 |
| `restart` | `unless-stopped` | Docker가 떠 있는 동안 컨테이너를 유지한다 |
| `tty`, `stdin_open` | `true` | `docker exec -it` 로 붙기 위한 설정 |

- **실측 크기·속도**(2026-12-23, 이 PC): `latest-cu128-lite` pull **170초**. `docker images` 표시 크기 Lite **28.8GB**, Full **38.3GB**. 내려받는 양(압축 기준)은 약 **10.19GB** 로 보인다(Full 은 14.34GB).
- **Lite 이미지는 2026-06-17 빌드**라 현재 `requirements` 보다 오래다(예: 이미지의 `transformers 4.50.0`, 현재 `requirements` 는 `>=4.51`). 이미지 안 코드를 그대로 쓸 때 이 차이를 염두에 둔다.
- **Full 이미지로 돌아가려면** 서비스 이름만 바꾼다: `docker compose up -d GPT-SoVITS-CU128`(이미지 `latest-cu128`, `docker images` 표시 38.3GB).

- `volumes` 의 `.` 는 상대 경로다. **`docker compose up` 은 `docker-compose.yaml` 이 있는 GPT-SoVITS 폴더에서 실행한다.** 공식 README 도 project root directory 에서 실행하고, 이미지를 쓰기 전에 저장소를 최신으로 pull 하라고 적는다.
- 컨테이너의 기본 작업 폴더는 `/workspace/GPT-SoVITS` 다(Dockerfile `WORKDIR`). 그래서 `docker exec` 에서 `python webui.py`, `python api_v2.py` 를 상대 경로로 실행할 수 있다.
- 컨테이너가 시작할 때 이미지의 시작 명령(Dockerfile `CMD`)이 마운트된 `GPT_SoVITS/pretrained_models` 를 `/workspace/models/pretrained_models` 를 가리키는 **심볼릭 링크**로 바꾼다(`G2PWModel`, `tools/asr/models`, `tools/uvr5/uvr5_weights` 도 같다). 가중치는 이미지 안에 있고, 이미지를 만들 때 공식 `install.sh` 가 `/workspace/models/pretrained_models` 로 받는다(`Docker/install_wrapper.sh`). 호스트 폴더에 가중치를 따로 받지 않는다.
  - 그래서 컨테이너를 띄운 뒤 GPT-SoVITS 폴더에서 `git status` 를 보면 `GPT_SoVITS/pretrained_models/.gitignore` 가 지워진 것으로 보일 수 있다(리포에 든 파일은 이 `.gitignore` 하나다). 이 경로를 `git checkout` 으로 되돌리면 링크가 사라지니 그대로 둔다.
- 다른 폴더에서 같은 이름의 컨테이너를 이미 띄워 둔 적이 있으면, 새 폴더에서 `up` 하기 전에 정리한다: `docker rm -f GPT-SoVITS-CU128-Lite`(또는 이전 폴더에서 `docker compose down`). 마운트가 옛 폴더를 가리키는 컨테이너가 남아 있으면 새 `korean-tts-kit` 경로가 컨테이너에 보이지 않는다.

## 3. GPU와 가중치 확인

```powershell
docker exec -it GPT-SoVITS-CU128-Lite nvidia-smi
docker exec -it GPT-SoVITS-CU128-Lite ls -la GPT_SoVITS/pretrained_models
docker exec -it GPT-SoVITS-CU128-Lite ls -la /workspace/models/pretrained_models/
```

2026-12-23 13:52 KST 이 PC에서 나온 출력(줄인 것, Full 이미지 `GPT-SoVITS-CU128` 로 확인):

```text
+-----------------------------------------------------------------------------------------+
| NVIDIA-SMI 620.73.02              KMD Version: 621.24        CUDA UMD Version: 13.5     |
+-----------------------------------------+------------------------+----------------------+
|   0  NVIDIA GeForce RTX 4060 ...    On  |   00000000:01:00.0 Off |                  N/A |
| N/A   35C    P8              1W /   45W |     289MiB /   8188MiB |      0%      Default |
+-----------------------------------------+------------------------+----------------------+

lrwxrwxrwx 1 root root 35 Dec 23 04:52 GPT_SoVITS/pretrained_models -> /workspace/models/pretrained_models
```

- **끝 슬래시 주의.** `ls -la GPT_SoVITS/pretrained_models` 는 끝에 `/` 가 없어서 **링크 한 줄만** 보인다. 정상이다. 안쪽을 보려면 링크 대상에 슬래시를 붙인 `ls -la /workspace/models/pretrained_models/` 를 쓴다.
- 안쪽 파일 목록은 이 실행에서 아직 확인하지 않았다. 아래 5절 예시가 쓰는 `v2Pro/s2Gv2ProPlus.pth` 와 `s1v3.ckpt` 는 [research/sources.lock.tsv](../research/sources.lock.tsv) 에 기록된 `lj1995/GPT-SoVITS` 가중치 이름이다. `ls` 결과에 없으면 서버를 켜기 전에 멈춘다(없는 경로를 `set_sovits_weights`/`set_gpt_weights` 로 넘기면 서버가 거절한다).
- 컨테이너 안에서 직접 둘러보려면 `docker exec -it GPT-SoVITS-CU128-Lite bash`.

## 4. 켜는 것 세 가지

| 켜는 것 | 실행하는 곳 | 여는 곳 | 쓰는 때 |
| --- | --- | --- | --- |
| `korean-tts-kit` 녹음기 | Windows 브라우저가 파일을 직접 연다(서버 불필요) | `GPT-SoVITS\korean-tts-kit\recorder\recorder\index.html` | ③ 녹음 |
| GPT-SoVITS WebUI | 컨테이너 | <http://127.0.0.1:9874> | ④ 1A 포맷팅·1B 학습·1C 추론(선택. Lite 이미지에서는 6.1절 주의) |
| GPT-SoVITS API 서버 | 컨테이너 | <http://127.0.0.1:9880> | ① 기준선 `eval_tts.py synth` · 기본 경로 |

`api_v2.py` 만 켜면 Lite 이미지에 `starlette` 고정이 필요 없다(6.1절). WebUI 는 학습·추론 화면이 필요할 때만 쓴다.

### 4.1 녹음기 UI (`korean-tts-kit`) — 서버 없이 브라우저로

Windows 탐색기에서 `GPT-SoVITS\korean-tts-kit\recorder\recorder\index.html` 을 Chrome 또는 Edge로 연다. 서버가 필요 없다. 마이크 권한이 막히면 [recorder/README.md 1.2절](../recorder/README.md#12-로컬-http-서버-마이크-권한이-막히면)처럼 `GPT-SoVITS\korean-tts-kit` 폴더에서 `python -m http.server 8000` 을 띄우고 <http://localhost:8000/recorder/recorder/> 를 연다. 녹음과 매니페스트는 페이지 메모리에만 있으므로 WAV 저장과 `recordings.jsonl` 다운로드를 먼저 한다.

### 4.2 GPT-SoVITS WebUI (1A 포맷팅·1B 학습·1C 추론)

> 선택 사항이다. `api_v2.py` 만 쓸 때는 이 화면을 열지 않는다.

```powershell
docker exec -it GPT-SoVITS-CU128-Lite python webui.py ko_KR
```

Windows 브라우저에서 <http://127.0.0.1:9874> 를 연다.

- **처음 여는 순간 `TypeError: unhashable type: 'dict'` 로 서버가 죽으면** [6.1절](#61-webui-첫-화면이-typeerror-unhashable-type-dict-로-죽을-때--starlette100)의 한 줄 명령(`docker exec -it GPT-SoVITS-CU128-Lite pip install "starlette<1.0.0"`)을 실행하고 WebUI 를 다시 켠다. Full 이미지에서 실제로 겪었고 같은 방법으로 열었다(2026-12-23, 사용자 확인). Lite 이미지에서 `webui.py` 를 여는 것은 시험하지 않았다 — 같은 오류가 날 수 있고, `api_v2.py` 만 쓸 때는 이 화면을 열지 않으므로 해당 없다.
- WebUI 는 `0.0.0.0:9874` 로 뜬다(`webui.py`). 화면에서 버튼으로 여는 보조 UI(오디오 라벨링 9871, TTS 추론 9872, UVR5 9873)도 같은 포트 매핑으로 뜬다.
- 언어 인자는 `tools/i18n/locale/` 에 있는 파일 이름(`.json` 앞까지)이어야 한다(`webui.py` 의 `scan_language_list`). 한국어 파일은 `ko_KR.json` 이므로 **`ko_KR`** 을 준다. `ko` 는 파일 이름이 아니라 인자가 무시되고 `Auto` 로 떨어진다.
- 1A·1B 절차와 8GB 설정은 [02 모듈 2.1절](02-disentanglement-and-training.md#21-gpt-sovits--windows-로컬-8gb-주력-경로)을 따른다.

### 4.3 API 서버 (`eval_tts.py synth` 용)

> 기본 경로다. Lite 이미지에서는 `api_v2.py` 만 켜면 `starlette` 고정이 필요 없다(6.1절).

```powershell
docker exec -it GPT-SoVITS-CU128-Lite python api_v2.py -a 0.0.0.0 -p 9880
```

- **`-a` 는 `0.0.0.0` 으로 준다.** `api_v2.py` 기본값은 `127.0.0.1` 인데, 그러면 컨테이너 안 자기 자신에서만 들을 수 있어 Windows 쪽에서 `http://127.0.0.1:9880`(Docker 포트 매핑을 거쳐)으로는 붙지 않는다.
- 서버가 9880 포트에서 대기하면 성공이다. 이 창은 그대로 두고 다른 명령은 다른 PowerShell 창에서 실행한다.
- **실측(2026-12-23, Lite 이미지, 컨테이너 `gsv-lite-api`, 소스 폴더는 마운트하지 않고 이미지 안 코드로 시험)**: `api_v2.py` 를 켜고 첫 HTTP 200(`/openapi.json`)까지 **49.3초**. 약 2분 동안 확인 요청 15회 모두 200, 재시작 0회, `unhashable type` 0건, `Traceback` 0건. 이미지의 `gradio 4.44.1` · `starlette 1.3.1` · `fastapi 0.137.1` · `torch 2.11.0+cu128` 에서 `starlette` 고정 없이 동작했다(6.1절).
- **한국어 합성 1회**(기본 v2 모델, 컴퓨터 음성을 참조로 사용): `POST /tts` 200, **32kHz 4.46초 wav**, 첫 요청 **30.1초**. 합성 뒤 GPU 메모리 **1,676/8,188MiB**. 음질은 듣고 평가하지 않았다.

## 5. 기준선 합성: `eval_tts.py synth` 는 컨테이너 안에서

참조 음성은 3–10초 PCM WAV 하나다. 본인 목소리나 동의받은 목소리만 쓴다. 파일은 `GPT-SoVITS\korean-tts-kit\data\eval\ref.wav` 에 두면 컨테이너에서 `/workspace/GPT-SoVITS/korean-tts-kit/data/eval/ref.wav` 로 보인다.

**`eval_tts.py synth` 는 실행하는 쪽의 파일을 직접 열어 3–10초 PCM WAV 인지 확인한 뒤(`wav_info`), 같은 경로 문자열을 API 서버에 그대로 보낸다(`ref_audio_path`).** 그래서 스크립트와 서버가 같은 파일 시스템을 봐야 한다. Docker에서는 호스트와 컨테이너의 경로가 다르므로 **`synth` 를 컨테이너 안에서 실행한다.**

```powershell
docker exec -it GPT-SoVITS-CU128-Lite python /workspace/GPT-SoVITS/korean-tts-kit/pipeline/scripts/eval_tts.py synth --ref-audio /workspace/GPT-SoVITS/korean-tts-kit/data/eval/ref.wav --ref-text "참조 음성에서 말한 문장" --out-dir /workspace/GPT-SoVITS/korean-tts-kit/data/eval/base --sovits-weights GPT_SoVITS/pretrained_models/v2Pro/s2Gv2ProPlus.pth --gpt-weights GPT_SoVITS/pretrained_models/s1v3.ckpt
```

- 컨테이너 기본 폴더가 `/workspace/GPT-SoVITS` 라 `--sovits-weights`·`--gpt-weights` 는 [README 6.2절](README.md#62-기준선--학습하기-전에-먼저-들어-본다)과 같은 상대 경로를 쓴다. `--api` 는 기본값(`http://127.0.0.1:9880`)이 컨테이너 안 서버를 가리켜 그대로 맞다.
- 결과 `data/eval/base/*.wav`·`run.json` 은 마운트된 폴더라서 Windows 쪽 `GPT-SoVITS\korean-tts-kit\data\eval\base\` 에 그대로 생긴다.
- 받아쓰기(`transcribe`, `faster-whisper` 필요)와 비교표(`report`)는 Windows 쪽 `korean-tts-kit` 폴더에서 실행한다.

```powershell
cd korean-tts-kit
python pipeline/scripts/eval_tts.py transcribe --wav-dir data/eval/base
python pipeline/scripts/eval_tts.py report --system base=data/eval/base
```

- 직접 읽은 녹음을 `data/eval/me/` 에 두었으면 `--system me=data/eval/me` 를 앞에 붙여 함께 비교한다.
- 이 `synth` 실행은 아직 하지 않았다(7절). `eval_tts.py` 는 지금까지 가짜 서버로만 시험했다([README 8절](README.md#8-확인하지-않은-것미실측)). `api_v2.py` 에 직접 `POST /tts` 로 한국어 합성 1회는 성공했지만(4.3절), `eval_tts.py synth` 를 이 API 에 붙이는 것은 아직 하지 않았다.

## 6. 자주 막히는 곳

- **심볼릭 링크에 끝 슬래시** — `ls -la GPT_SoVITS/pretrained_models` 는 링크 한 줄만 보인다. 안쪽은 `ls -la /workspace/models/pretrained_models/`.
- **`api_v2.py` 의 `-a 0.0.0.0`** — 기본 `127.0.0.1` 로는 Windows 쪽에서 포트 매핑으로 붙지 않는다.
- **컨테이너 경로와 호스트 경로** — `--ref-audio` 는 컨테이너 안 경로(`/workspace/GPT-SoVITS/...`)를 주고 `synth` 도 컨테이너 안에서 실행한다. Windows 경로를 주면 호스트 쪽 검사는 통과해도 컨테이너의 서버가 그 파일을 열지 못하고, 반대로 `/workspace/...` 를 Windows 쪽에서 실행하면 `참조 음성을 읽을 수 없다` 로 멈춘다.
- **음성·데이터는 git 밖으로** — `data/`, `*.wav` 는 `korean-tts-kit` 루트 `.gitignore` 가 막는다. `korean-tts-kit/` 폴더 전체는 GPT-SoVITS 의 `.git/info/exclude` 가 막는다. 커밋 전에 두 저장소에서 각각 `git status --short`.
- **`is_half=true`, `shm_size: "16g"`** — compose 에 이미 있는 값이다. 빼지 않고 그대로 쓴다.
- **8GB GPU 에서 한 번에 하나씩** — WebUI 와 API 서버를 함께 띄운 채 학습하면 8GB VRAM 이 빡빡하다. 무거운 작업은 하나만 돌린다([02 모듈](02-disentanglement-and-training.md#2-8gb-vram-현실-판정)의 운영 원칙).
- **끄기·다시 켜기** — `docker stop GPT-SoVITS-CU128-Lite` / `docker start GPT-SoVITS-CU128-Lite`. `restart: unless-stopped` 라서 직접 멈추지 않은 컨테이너는 Docker 가 떠 있는 동안 다시 올라온다. 가중치는 이미지 안에 있어 껐다 켜도 그대로다. 컨테이너 안에 `pip install` 로 얹은 패키지(6.1절의 `starlette<1.0.0`)도 껐다 켜면 남지만, 컨테이너를 새로 만들면(`docker compose down` 뒤 `up`) 이미지 상태로 돌아간다. 컨테이너를 지우려면 GPT-SoVITS 폴더에서 `docker compose down` — 이미지는 남으므로 다음 `docker compose up -d GPT-SoVITS-CU128-Lite` 때 다시 받지 않는다.
- **WebUI 언어 인자** — `ko` 가 아니라 `ko_KR` 다.
- **WebUI 첫 화면이 `TypeError: unhashable type: 'dict'`** — WebUI 를 쓸 때만 해당한다. 6.1절의 `docker exec -it GPT-SoVITS-CU128-Lite pip install "starlette<1.0.0"`. `api_v2.py` 만 쓸 때는 필요 없다(6.1절).

### 6.1 WebUI 첫 화면이 `TypeError: unhashable type: 'dict'` 로 죽을 때 — `starlette<1.0.0`

`docker exec -it GPT-SoVITS-CU128-Lite python webui.py ko_KR` 가 `Running on local URL:  http://0.0.0.0:9874` 까지 찍고도, 브라우저에서 <http://127.0.0.1:9874> 를 여는 첫 요청에서 서버 창에 `ERROR:    Exception in ASGI application` 이 쏟아지며 화면이 열리지 않는다(2026-12-23 이 PC의 Full 이미지에서 실제로 겪음). traceback 의 줄을 줄이면 이렇다.

```text
File "/root/conda/lib/python3.12/site-packages/gradio/routes.py", line 432, in main
    return templates.TemplateResponse(
File "/root/conda/lib/python3.12/site-packages/starlette/templating.py", line 148, in TemplateResponse
    template = self.get_template(name)
File "/root/conda/lib/python3.12/site-packages/jinja2/utils.py", line 515, in __getitem__
    rv = self._mapping[key]
TypeError: unhashable type: 'dict'
```

- **원인**: 이미지의 `gradio` 4.x 는 `TemplateResponse` 를 옛 시그니처 `TemplateResponse(name, context)` 로 부르는데, `starlette` 1.x 는 시그니처를 `TemplateResponse(request, name, ...)` 로 바꿨다. 그래서 `context` 딕셔너리가 템플릿 이름 자리(`name`)로 들어가고, Jinja2 템플릿 캐시가 그 딕셔너리를 키로 해시하다가 `unhashable type: 'dict'` 로 죽는다. `gradio` 를 올리지 않고 `starlette` 를 0.x 로 내려 맞춘다.
- **한 줄 해결**(사용자 확인, 2026-12-23):

  ```powershell
  docker exec -it GPT-SoVITS-CU128-Lite pip install "starlette<1.0.0"
  ```

  그 뒤 WebUI 를 다시 켜고(`docker exec -it GPT-SoVITS-CU128-Lite python webui.py ko_KR`) 브라우저를 새로고침하면 <http://127.0.0.1:9874> 가 열린다.
- **컨테이너를 다시 만들면 이 수정이 사라진다**: `pip install` 은 이미지가 아니라 그 컨테이너 위에 얹는 것이라서, `docker compose down` 뒤 `docker compose up -d GPT-SoVITS-CU128-Lite` 로 컨테이너를 새로 만들면 이미지의 `starlette` 1.x 로 돌아가 같은 `TypeError` 가 다시 난다. 그때는 위 한 줄 명령을 다시 실행한다. `docker stop`/`docker start` 나 `restart: unless-stopped` 로 다시 켜는 것은 컨테이너를 새로 만들지 않으므로 고친 상태가 남는다.
- **`api_v2.py` 만 쓸 때는 이 고정이 필요 없다**: `api_v2.py` 는 WebUI 첫 화면(Gradio 템플릿)을 쓰지 않는다. Lite 이미지(`gradio 4.44.1`, `starlette 1.3.1`, `fastapi 0.137.1`)에서 `api_v2.py` 를 그대로 띄워 약 2분간 15회 요청 모두 200·`unhashable type` 0건이었다(2026-12-23). 이 이미지에서 `webui.py` 를 여는 것은 시험하지 않았다. 위 `starlette<1.0.0` 핀은 **`webui.py`(Gradio 4.x WebUI)를 쓸 때만** 해당한다.
- **`fastapi` 가 `starlette>=1.6` 을 요구하는 이미지에서는 `starlette` 만 낮추면 실패한다**: 다른 이미지(`fastapi 0.168.4`)에서 `pip install "starlette<1.0.0"` 만 하면 `unhashable type` 은 0건이 되지만 `ImportError: cannot import name 'body_limit' from 'starlette.middleware'`(`fastapi/_body_limit.py`)로 기동에 실패했다(2026-12-23). 그런 이미지에서는 `fastapi` 도 함께 내려야 한다 — pip dry-run 에서 `fastapi 0.163.2` + `starlette 0.52.1` 조합이 충돌 없이 계산됐지만 실제 WebUI 기동은 확인하지 않았다.

## 7. 확인한 것과 확인하지 않은 것

**확인함 — Lite 이미지**(2026-12-23, 이 PC의 Windows PowerShell, 이미지 `xxxxrt666/gpt-sovits:latest-cu128-lite`, 컨테이너 `gsv-lite-api`, 소스 폴더 마운트 없이 이미지 안 코드, `127.0.0.1:9880` 에만 노출):

- pull 170초. `docker images` 표시 크기 Lite 28.8GB(Full 38.3GB).
- 버전: `gradio 4.44.1`, `starlette 1.3.1`, `fastapi 0.137.1`, `torch 2.11.0+cu128`.
- `api_v2.py` 기동 후 첫 HTTP 200(`/openapi.json`)까지 49.3초.
- 약 2분 유지: 확인 요청 15회 모두 200, 재시작 0회, `unhashable type` 0건, `Traceback` 0건.
- 한국어 합성 1회 `POST /tts`(기본 v2 모델): 200, 32kHz 4.46초 wav, 첫 요청 30.1초. 합성 뒤 GPU 메모리 1,676/8,188MiB.

**확인함 — Full 이미지**(2026-12-23, 컨테이너 `GPT-SoVITS-CU128`):

- `docker compose` 로 `GPT-SoVITS-CU128` 서비스 컨테이너가 떴다.
- 컨테이너 안 `nvidia-smi`: NVIDIA GeForce RTX 4060 Laptop GPU, 8188MiB, 드라이버 620.73.02, CUDA UMD 13.5.
- `GPT_SoVITS/pretrained_models -> /workspace/models/pretrained_models` 심볼릭 링크.
- `python api_v2.py -a 0.0.0.0 -p 9880` 실행 성공(사용자 확인).
- `python webui.py ko_KR` 실행 → 첫 브라우저 요청에서 `TypeError: unhashable type: 'dict'`(`gradio/routes.py:432` → `starlette/templating.py:148` → `jinja2/utils.py:515`, 6.1절) 확인 → `docker exec -it GPT-SoVITS-CU128 pip install "starlette<1.0.0"` 한 줄로 해결 → WebUI 를 다시 켜서 <http://127.0.0.1:9874> 화면이 열림(사용자 확인).
- 다른 이미지(`fastapi 0.168.4`)에서 `starlette<1.0.0` 만 낮추면 `ImportError: cannot import name 'body_limit' from 'starlette.middleware'` 로 기동에 실패하는 것 확인(6.1절).

**확인하지 않음**:

- 합성 음질 청취 평가.
- 소스 폴더를 마운트한 compose 방식(`GPT-SoVITS-CU128-Lite` 서비스)으로 띄우는 것 — Lite 시험은 이미지 안 코드로만 했다.
- `korean-tts-kit`(예: `eval_tts.py synth`)을 이 API 에 실연동하는 것.
- Lite 이미지에서 `webui.py` 를 여는 것(같은 `unhashable type` 이 날 수 있다).
- `/workspace/models/pretrained_models/` 안의 파일 목록.
- WebUI 화면에서 1A 포맷팅·1B 학습·1C 추론을 실제로 돌리는 것(화면이 열리는 것까지만 확인).
- `eval_tts.py synth` 로 실제 음성을 만드는 것(실제 GPT-SoVITS 서버에 붙이는 것은 이번이 처음이다).
- 녹음기 UI 를 이 폴더 구조에서 여는 것(파일은 같고 경로만 다르다).
- 이미지 태그 `latest-cu128`·`latest-cu128-lite` 가 저장소 `main` 의 어느 커밋인지.
