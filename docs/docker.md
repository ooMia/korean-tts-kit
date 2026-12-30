# 이미지 하나로 녹음부터 합성까지

사람의 목소리를 녹음해 TTS 모델을 만들고 쓰는 일을 컨테이너 하나, 주소 하나에서 한다. 한 사람의 목소리를 다룬다.

```text
브라우저 http://localhost:9880
   │ 녹음 저장            data/inbox/studio/ · data/eval/
   ▼
학습 시작                 intake.py → retrain_job.py → 자동 평가
   │ 듣고 승인            eval-ui
   ▼
이 모델 쓰기              promote.py
   ▼
POST /v1/audio/speech     다른 프로그램에서 부른다
```

## 독립 모드와 데이터 경계

[CPU Compose 실행법](standalone-ui.md#4-독립-docker-compose-cpu-only)은 mock 또는 http-vendor 전용이다.
호스트 ./data가 독립 컨테이너의 /app/data, 통합 컨테이너의 /workspace/GPT-SoVITS/voice/data에 대응한다.
두 서비스가 같은 9880 포트를 동시에 사용할 수 없다. 독립 이미지에는 내보내기 스크립트가 없다.
[호스트 CLI](../README.md#voice-export)의 TTS_DATA_DIR은 호스트 경로이며 Compose 마운트를 변경하지 않는다.

## 1. 켜기

- **실행 환경**: Windows Native Nushell. Docker Desktop(WSL2)과 Compose v2. 이 문서에서 따로 적지 않은 명령은 모두 이 기준이고 PowerShell 에서도 같다.
- **cwd**: 저장소 루트. `docker compose exec tts …` 뒤의 명령은 컨테이너의 기본 작업 폴더에서 돈다.
- **사전 조건**: Docker 에서 NVIDIA GPU 를 쓸 수 있고, `data/`·`models/` 에 쓸 수 있고, 9880 포트가 비어 있다.
- **성공 확인**: 로그에 `http://localhost:9880/#token=…` 이 나오고, 그 주소에서 화면이 열린다.

```nu
docker compose up --build -d
docker compose logs tts
```

출력에 나온 `http://localhost:9880/#token=…` 주소를 연다. 토큰은 그 브라우저에 저장되므로 다음부터는 `http://localhost:9880` 만 열면 된다.

- 이미지를 만드는 파일은 `engines/gpt_sovits/Dockerfile` 로 옮겼다. 위 명령과 서비스 이름 `tts`, 포트, 볼륨은 그대로다. `docker build .` 를 직접 쓰던 경우만 `docker build -f engines/gpt_sovits/Dockerfile -t korean-tts-kit .` 로 바꾼다.
- 바탕 이미지는 압축 크기로 약 10.9GB다. 처음 한 번 내려받는다.
- 이전에 쓰던 `GPT-SoVITS-CU128-Lite` 컨테이너가 9880 포트를 쓰고 있으면 먼저 끈다: `docker stop GPT-SoVITS-CU128-Lite`
- 토큰을 직접 정하려면 `.env` 에 `TTS_GATEWAY_TOKEN=<16자 이상>` 을 적는다. 비워 두면 만들어서 `data/gateway/token` 에 둔다.

<a id="profiles"></a>
### 다른 엔진 시험하기 (Compose profiles)

엔진마다 이미지가 따로라서 의존성이 섞이지 않는다. 코어는 고치지 않고 켤 서비스만 고른다.

| 켜는 것 | 명령 | 주소 | GPU |
| --- | --- | --- | --- |
| 기본 워커 (녹음부터 합성까지) | `docker compose up --build -d` | `127.0.0.1:9880` | 필요 |
| 기본 워커를 이름으로 고르기 | `docker compose --profile gpt-sovits up --build -d` | `127.0.0.1:9880` | 필요 |
| 흐름 점검 (시험음만 나온다) | `docker compose --profile mock up --build -d mock` | `127.0.0.1:9890` | 필요 없음 |
| 후보 엔진 (**미검증, 아직 합성하지 않는다**) | `docker compose --profile voxcpm2 up --build -d voxcpm2-ui` | `127.0.0.1:9891` | 필요 |
| 비교용 후보 (**미검증**, 모델을 먼저 받는다) | `docker compose --profile qwen3-tts up --build -d qwen3-tts-ui` | `127.0.0.1:9892` | 필요 |

- **실행 환경과 cwd**: 위와 같다(Windows Native Nushell, 저장소 루트).
- **사전 조건**: 쓸 포트가 비어 있다. 후보를 켤 때 GPU 메모리가 8GB 이면 `docker compose stop tts` 로 기본 워커를 먼저 멈춘다.
- **성공 확인**: `docker compose --profile mock logs mock` 에 나온 주소를 열어 "합성해서 WAV 받기"를 누르면 시험음이 나온다. 후보는 화면이 열리고 상태에 합성할 수 없는 이유가 보이면 여기까지는 된 것이다.
- **마지막에 서비스 이름을 꼭 적는다.** 기본 워커는 프로필이 없어 늘 켜지는 서비스다. `docker compose --profile mock up -d` 처럼 이름을 빼면 `tts` 도 함께 켜지고, GPU 가 없는 PC 에서는 실패한다.
- 시험용 서비스는 `data/` 를 바꾸지 않는다. 토큰과 출력은 `worker-data/` 에 둔다. 후보 워커는 `data/` 를 읽기만 하고 인터넷에도 닿지 않는다.
- 끌 때도 이름을 적는다: `docker compose --profile mock stop mock`

같은 30문장으로 기본 워커와 비교하는 순서는 [`engines/qwen3_tts/README.md`](../engines/qwen3_tts/README.md#compare)에 있다.
후보의 폴더와 다음 할 일은 [`engines/voxcpm2/README.md`](../engines/voxcpm2/README.md)에, 새 엔진을 붙이는 순서는 [새 엔진 워커 체크리스트](architecture-boundaries.md#engine-worker)에 있다.

### GPT-SoVITS v5 코드와 `gsv-v5-pretrained` 가중치

바탕 이미지(`cu128-lite-20260617-2d9193`, 2026-06-17)에는 v5 코드가 없다. 그래서 이미지를 빌드할 때 업스트림 `RVC-Boss/GPT-SoVITS` `cuda_graph_accel_v5` 브랜치의 커밋 하나(`e91506f1fba265e1841617c3042a1573206a7351`, 2026-10-09)를 tarball 로 받아 `/workspace/GPT-SoVITS` 위에 소스만 덧씌운다(`GSV_UPSTREAM_REF`). 가중치 폴더(`GPT_SoVITS/pretrained_models` → `/workspace/models/pretrained_models`)와 `GPT_SoVITS/text/G2PWModel` 링크는 그대로 두고, 추가 pip 설치는 `resampy==0.4.3` 하나다(아래).

`resampy==0.4.3` 은 v5 코드의 `GPT_SoVITS/TTS_infer_pack/TTS.py` 가 참조 음성을 16kHz 로 바꿀 때 부르는데(모델 버전을 가리지 않으므로 기본값 `v2ProPlus` 합성도 멈출 수 있다), 바탕 이미지에도 업스트림 `requirements.txt` 에도 없다(`PR #19` 지적). `engines/gpt_sovits/Dockerfile` 이 빌드 중에 설치하고 `python -c "import resampy"` 로 확인한다. 이미지를 빌드한 뒤에는 이 명령으로 한 번 더 본다.

```nu
docker compose run --rm --no-deps tts python -c "import resampy"
```

**v5 는 Zero-Shot 전용이다.** 업스트림 커밋 `e91506f` 의 `s2_train_v3_lora.py` · `s2_train_v3.py` 에는 v5·v5turbo·v5dev·models_v5·vocoder 참조가 0건이라 v5 파인튜닝 경로가 없다. 소수 데이터셋 파인튜닝은 `v2ProPlus` 전용이고, `v5-turbo`/`v5-dev` 로 파인튜닝을 요청하면 `retrain_job.py` 는 종료 코드 2, `POST /api/train` 은 400 으로 거절하며 워크벤치는 `소수 데이터셋 파인튜닝` 옵션을 비활성화하고 `Zero-Shot 추론`으로 자동 전환한다.

v5 가중치(`s2Gv5turbo.pth`·`s2Gv5dev.pth`·`vocoder.pth`)는 `compose.yaml` 이 `../GPT_SoVITS/pretrained_models/gsv-v5-pretrained` 를 컨테이너 안 `/workspace/models/pretrained_models/gsv-v5-pretrained` 에 **읽기 전용**으로 마운트한다. 저장소 부모에 `GPT_SoVITS`가 있으면 기본값이 그대로 맞는다. 다른 곳에 두었으면 `.env` 에 `GSV_V5_PRETRAINED_DIR=<호스트 경로>` 를 적는다.

```nu
docker compose up --build -d
docker compose exec tts python scripts/pretrained_models.py --check fast --verbose
docker compose exec tts grep -rn v5turbo /workspace/GPT-SoVITS/config.py /workspace/GPT-SoVITS/GPT_SoVITS/module/models_v5.py
```

- `--check fast` 는 가중치가 빠졌으면 종료 코드 1 로 끝나고, `--verbose` 를 붙이면 빠진 경로까지 출력한다. 마운트가 비어 있으면 먼저 호스트 폴더에 `s2Gv5turbo.pth`·`vocoder.pth` 가 있는지 본다.
- **올리기·되돌리기:** `GSV_UPSTREAM_REF` 만 바꿔 다시 빌드한다. 바탕 이미지의 코드(2026-06-17)로 되돌리려면 `docker compose build tts --build-arg GSV_UPSTREAM_REF=2d9193b0d3c0eae0c3a14d8c68a839f1bae157dc` 후 `docker compose up -d`. 빌드 전에 쓰던 이미지를 태그로 남겨 두고 태그만 되돌려도 된다: `docker image tag korean-tts-kit:latest korean-tts-kit:before-gsv-v5` → 되돌릴 때 `docker image tag korean-tts-kit:before-gsv-v5 korean-tts-kit:latest` 후 `docker compose up -d --no-build`.
- **의존성:** 업스트림 `requirements.txt` 와 바탕 이미지의 차이는 `funasr>=1.3.7` · `transformers>=4.51,<5` 둘뿐이고, 둘 다 WebUI ASR(Fun-ASR-Nano·SenseVoice)용이다. `api_v2.py` TTS 추론·학습 경로는 바탕 이미지 패키지와 우리가 더한 `resampy==0.4.3` 을 쓴다.

## 2. 녹음하고 학습하기

| 순서 | 화면에서 하는 일 | 저장되는 곳 |
| --- | --- | --- |
| 1 | 참조 음성 1개를 녹음한다. 여기까지만 해도 사전학습 모델로 들어 볼 수 있다 | `data/eval/ref.wav`, `ref.txt` |
| 2 | 평가 문장 30개를 녹음한다. 학습 데이터에는 넣지 않지만 자동 평가·청취 비교에 쓰므로 학습 전에 30개를 모두 녹음한다 | `data/eval/me/` |
| 3 | 학습 문장을 녹음한다. 10개부터 되고 50개를 권한다 | `data/inbox/studio/` |
| 4 | **학습 시작**을 누른다. 끝나면 자동 평가까지 이어서 한다 | `data/approved/`, `models/`, `data/gates/` |
| 5 | **듣고 승인**에서 MUSHRA와 블라인드 튜링을 30문장씩 끝내고 결과를 보낸다 | `data/gates/<…>/eval_results.json` |
| 6 | **이 모델 쓰기**를 누른다 | `models/serving.json` |

- 녹음은 **이 녹음 저장**을 눌러야 저장된다. 같은 문장을 다시 저장하면 새 녹음이 앞의 것을 대신하고, 앞의 소리 파일은 지우지 않는다.
- 녹음 화면에서는 지금 읽을 문장이 녹음 버튼 위에 크게 보인다. 다 읽으면 **Space**(또는 녹음 중지)로 멈추면 방금 녹음이 바로 재생되고, **Enter**(또는 **저장하고 다음 문장**)를 누르면 저장한 뒤 아직 안 녹음한 다음 문장으로 넘어간다.
- 대본 목록에는 문장마다 **미녹음 / 초안 있음 / 반영 완료** 배지가 붙고, 위에 `N / M 반영 완료` 와 진행 막대가 있다. **미완료 문장만 보기**로 빠진 문장만 골라 보거나 **다음 미완료로**로 바로 찾아갈 수 있다.
- 한 문장을 여러 번 녹음하면 덮어쓰지 않고 **take #1, #2, …** 로 모아 보여 준다. **★ 반영됨** 한 개가 데이터에 반영되는 take 이고, 다른 take 를 듣거나 **★ 이 take 반영**으로 바꿀 수 있다(학습 문장은 `recordings.jsonl` 의 `accepted` 와 `dropped.txt` 로, 평가 문장은 `data/eval/me/adopted.json` 으로 정한다).
- 참조 음성은 새로 녹음하지 않고 고를 수도 있다. 학습 문장 화면에서 반영한 take 의 **참조 음성으로 쓰기**를 누르면 그 녹음과 대본이 참조가 된다. 학습 데이터에도 그대로 남는다.
- **학습하기 전에 참조 음성을 다시 검사한다.** 참조를 먼저 녹음할 때는 비교할 본인 평균이 없으므로, 학습 녹음이 10개가 되면 그 중앙값과 비교해 불량이면 학습을 시작하지 않는다. `ready_check.py` 도 같은 기준을 쓴다.
- **2. 학습** 카드에 학습 녹음의 개수와 길이, 본인 평균보다 먹먹하거나 음량이 다른 녹음이 나온다. 알려 주기만 하고 학습을 막거나 녹음을 빼지 않는다.
- **대본과 대조하기**는 학습 녹음을 받아 적어 대본과 10% 넘게 다른 것을 보여 준다(`script_check.py`, CPU). 받아쓰기도 틀리므로 들어 보고 **대본대로 읽음**, **대본 고치기**, **다시 녹음** 가운데 하나를 고른다. 하지 않아도 학습할 수 있다. 고친 대본은 다음 스냅샷부터 들어가고 이미 만든 스냅샷은 바뀌지 않는다.
- 마지막으로 보던 문장과 미완료 필터는 브라우저 저장소에 남아, 다른 탭(통합 화면·평가 화면)을 다녀오거나 새로 고쳐도 그 자리에서 이어 간다(`korean-tts-kit-ui-v1`, 옛 키 `korean-tts-kit-recorder-v1-<종류>` 도 계속 읽는다).
- 학습·평가 작업이 도는 동안에는 참조·평가·학습 문장을 가리지 않고 **모든 녹음 저장과 take 반영(adopt)을 409로 막는다.** 진행 중에 스냅샷이 시점에 따라 달라지지 않게 하기 위해서다(작업이 끝나면 다시 저장할 수 있다).
- 학습하는 동안 합성은 503으로 답한다. 8GB GPU에서 둘을 함께 돌리지 않기 위해서다.
- 화면 맨 위의 안내가 **녹음 → 학습 → 자동 평가 → 듣고 승인 → 사용** 가운데 어디에 있는지와 다음에 할 일 하나를 보여 준다. 간편 모드와 심화 워크벤치가 같은 안내를 쓰고, 컨테이너를 다시 켜도 그대로다.
- 자동 평가의 받아쓰기 모델은 처음 한 번 인터넷에서 `data/huggingface/` 로 내려받는다. 이때 실패해도 학습한 모델은 남으므로 **자동 평가 다시**를 누르면 된다. 왜 멈췄는지는 화면 맨 위 안내에 남는다.
- 학습용 대본을 바꾸려면 첫 녹음 전에 `data/prompts/prompts.jsonl` 을 [`prepare_prompts.py`](../pipeline/README.md#63-대본-프롬프트-만들기) 로 다시 만든다.
- 통과 조건, 되돌리기, 외부 공개는 [재학습과 카나리 배포](canary-mlops.md)와 같다. 거기 나온 명령을 쓰려면 이렇게 실행한다.

  > `intake.py` · `retrain_job.py` · `promote.py` · `gate_check.py` 같은 스크립트는 호스트 WSL 이 아니라 반드시 컨테이너 안에서 `docker compose exec tts python scripts/...` 로 실행한다. 호스트에서 직접 돌리면 `PermissionError` 가 나거나 컨테이너 안의 가중치를 못 찾는다.

  ```nu
  docker compose exec tts python scripts/promote.py status
  ```

<a id="ready-check"></a>
### 학습하기 전에 한 번에 점검하기 (`ready_check.py`)

[첫 실행 3줄](../README.md#first-run)의 첫 줄이다. 학습·합성을 시작하지 않고, 내려받거나 `data/`·`models/` 를 바꾸지 않으며, 클라우드를 부르지 않는다. 아래 순서로 보고 **처음 막힌 것 하나와 할 일 한 가지**만 출력한다.

| 순서 | 보는 것 | 막히는 경우 |
| --- | --- | --- |
| 1 | GPU, CUDA, GPU 메모리 | GPU 가 없다 / 드라이버나 torch 가 맞지 않는다 / 메모리가 작거나 다른 프로그램이 쓴다 |
| 2 | 디스크 | `data/`·`models/` 가 있는 드라이브의 여유가 10GB 미만(재 본 값이 아니라 여유 있게 잡은 값) |
| 3 | 학습 코드, 사전 학습 모델, 파이썬 패키지, 기준 모델 | 파일이 없거나 받다가 끊겼다 / 패키지가 없다 / `base` 가 등록되지 않았다 |
| 4 | 더미 음성 드라이런 | 녹음 품질 11항목 → `intake.py` → `retrain_job.py --dry-run` 가운데 하나가 실패한다 |
| 5 | 넣은 음성 | 참조 음성, 평가 문장 30개, 학습 녹음 10개, 녹음 형식 가운데 하나가 모자란다 |

- 음성을 파일로 넣을 때의 자리는 `data/eval/ref.wav`(3–10초)와 `ref.txt`, `data/eval/me/read_<번호>_take01.wav`(번호는 [평가 문장](../pipeline/scripts/eval_sentences_ko.tsv)), `data/inbox/<아무 이름>/`(WAV 와 `recordings.jsonl`)이다. 모두 16-bit PCM WAV 여야 한다.
- 드라이런은 실행할 때마다 임시 폴더에 합성음을 만들어 쓰고 지운다. 사람 목소리가 아니며, 학습 코드와 모델 자리에는 빈 파일을 놓는다. 진짜 코드와 모델은 3번에서 따로 본다.
- 여기서 11항목은 녹음 품질 검사(`quality_gate_cli.py`)다. 이름이 비슷한 `gate_check.py` 는 학습이 끝난 모델을 GPU 로 비교하는 자동 평가라서, 학습 전에는 `retrain_job.py --dry-run` 이 그 준비물(기준 모델, 참조 음성, 평가 문장 녹음, 받아쓰기 도구)만 확인한다.
- 재지 못한 것은 통과로 세지 않는다. 판단할 수 없으면 종료 코드 3 이고, 학습을 막지 않는 것은 `미확인`으로 적는다. 게이트웨이가 GPU 를 쓰는 동안의 빈 메모리가 그렇다.
- 종료 코드는 0 됨, 1 막힘, 2 설정 문제, 3 판단할 수 없음이다. 나머지 항목까지 보려면 `--json`, GPU 가 없는 곳에서 드라이런만 보려면 `--rehearsal-only` 를 붙인다. 막힌 원인의 파일 이름과 경로가 필요하면 `--verbose` 를 붙인다.
- 컨테이너 안에서는 `--root` 를 주지 않아도 된다. 이미지가 환경 변수 `TTS_KIT_ROOT` 로 `data/` 와 `models/` 의 자리를 정해 둔다. 이 변수가 없던 이미지를 쓰고 있으면 `docker compose up --build -d` 로 한 번 다시 만든다.
- 드라이버가 없어 컨테이너가 켜지지 않으면 호스트에서 `python scripts/ready_check.py` 를 실행한다(Python 3.10 이상). 이때는 GPU 항목까지만 의미가 있다.

## 3. 다른 프로그램에서 부르기

Linux/WSL bash, cwd 저장소 루트. 통합 서버가 실행 중이고 curl, 유효한 토큰, 쓰기 권한이 필요하다.
토큰은 안전하게 주입한다. hello.wav가 재생되면 성공이다.

```bash
curl http://localhost:9880/v1/audio/speech -H "Authorization: Bearer <토큰>" -H "Content-Type: application/json" -d '{"input": "안녕하세요.", "response_format": "wav"}' -o hello.wav
```

주소와 항목은 [부르는 주소](canary-mlops.md#5-부르는-주소)에 있다. 녹음과 학습 화면은 `localhost` 로 온 요청에만 열린다. 터널로 밖에 공개해도 합성 API만 보인다.

### 심화 워크벤치 (`/workbench/`)

같은 `9880` 포트에서 열린다. 간편 모드 상단의 **`심화 워크벤치`** 또는 주소로 들어간다. (`?tab=engine|dataset|training|eval` 로 탭을 바로 열 수 있고, 선택 상태는 브라우저에 저장된다.)

- **① Engine Console**: 엔진 헬스(`GET /api/engines/health`)·엔진/스타일 선택·JSON Schema 동적 옵션 폼(`GET /api/engines`)·옵션 프리셋 저장(`GET/POST /api/engines/presets` → `data/studio/engine-presets.json`)·합성 미리듣기(`POST /v1/synthesize`).
- **② Voice Spec & Dataset QC**: 화자 스펙과 품질 게이트(11항목) 기준(`GET /api/voice-spec`), take 이력과 품질 결과(`GET /api/dataset/takes?kind=train|eval`, `POST /api/recordings/<종류>/<번호>/adopt/<take>`), 데이터 스냅샷(`GET /api/dataset`), 번들 검증·단계 게이트(`GET /api/bundle`, `POST /api/dataset/validate`), `recordings.jsonl` 가져오기(`POST /api/bundle/import-recordings`, 본문 상한 4MB, `413/422/409`)·번호들 JSON 병합(`POST /api/bundle/import`) → `data/studio/pipeline_bundle.json`.
- **③ Training & Experiments**: 사전 학습 모델 프로필·모드 선택(`GET /api/models/profiles` — `v2ProPlus`(기본)·`v5-turbo`·`v5-dev`, 로컬 가중치 존재 상태·누락 경로·확인 명령 포함), `scripts/canary.json` 학습 파라미터 읽기 전용(`GET /api/runs/config`, 경로·GPU 명령 제외), 학습 시작/중지(`POST /api/train` — 본문 선택 JSON `{model_profile, mode: "zero-shot"|"finetune"}` · `/api/stop`), 실행 이력(`GET /api/runs`)과 로그 꼬리(`GET /api/runs/<id>`, 40줄), 중간 체크포인트 목록·미리듣기·되감기(`GET /api/runs/<id>/checkpoints`, `POST /api/runs/<id>/checkpoints/<쌍>/preview`·`/rewind`). `v5-turbo`/`v5-dev` 를 고르면 `소수 데이터셋 파인튜닝` 옵션이 비활성화되고 `Zero-Shot 추론`으로 자동 전환되며 `Zero-Shot 전용 · 업스트림 파인튜닝 미지원` 배지가 뜬다. 파인튜닝은 `v2ProPlus` 전용이고, `v5`+`finetune` 요청은 HTTP 400 으로 거절한다([레지스트리 안내](canary-mlops.md#21-사전-학습-모델-프로필-v2proplus--v5-turbo--v5-dev)). 말투 에포크를 학습하지 않은 문장으로 비교하는 표(`POST /api/runs/<id>/compare`, `GET /api/runs/<id>/comparison`)도 여기 있다([에포크 비교하고 되감기](canary-mlops.md#에포크-비교하고-되감기)).
- **④ Eval & Canary**: 모델 프로필·모드 선택(③과 같은 저장값), 모델 목록(`GET /api/studio`, 모델마다 `model_profile`·`mode`), 자동 게이트 결과와 버튼 준비 상태(`GET /api/models/<id>/gate`, 게이트 전 `gate: null`, `canary_ready`·`promote_ready`·사유를 서버가 계산), 회귀 지표·청취 요약(`GET /api/models/<id>/regression?baseline=`), 카나리 10→50→100(`POST /api/models/<id>/canary`), 권장 회귀 조치(`GET /api/models/<id>/routing`)와 1클릭 GPU 프로브(`POST /api/routing/probe`, 게이트웨이가 잠시 쉰다), 승격·롤백(`POST /api/models/<id>/promote`·`/api/rollback`), 서빙·요청 통계(`GET /api/serving`).
- **레거시 선형 허브**는 `/studio/legacy/` 에서 연다. deprecated 배너와 링크 재배선이 붙고, 거기서 `recordings.jsonl` 을 Import 하면 서버 번들로 가져온다. 원본 `studio/index.html` 은 `file://` 오프라인 번들 도구로 그대로 남는다.
- `POST /v1/synthesize` 는 `{"text","style","engine","options"}` 만 받는다. `gpt_sovits` 엔진은 게이트웨이의 엔진 풀·GPU 잠금·쉼(pause) 규칙을 그대로 쓰고, 학습·평가 중이면 503(`engine_paused`)으로 답한다. 참조 음성이 없으면 409(`reference_missing`). 합성 결과는 `X-TTS-Engine` 헤더로 엔진을 알린다.
- 이 화면과 `/api/engines*`·`/v1/synthesize` · `/workbench/` · `/api/dataset*` · `/api/bundle*` · `/api/runs*` · `/api/voice-spec` · `/studio/legacy/` 도 간편 모드와 같은 “이 PC 전용”(루프백 + 프록시 헤더 0 + Bearer 토큰) 규칙을 따른다.

### 통합 워크벤치 (`/lab/`)

간편 모드나 심화 워크벤치 상단의 **`통합 워크벤치`** 로 들어간다. `녹음 점검` · `학습 설정` · `작업 기록` · `실험 비교` · `평가·배포` · `합성` 이 넓은 화면에서는 왼쪽, 좁은 화면에서는 아래에 같은 이름과 순서로 놓인다. 주소가 `?view=experiments&run=<run_id>` 처럼 화면과 실행을 담으므로 링크와 뒤로 가기가 그대로 된다. 엔진 콘솔, 측면 재녹음, 번들 가져오기, 사전 학습 모델 고르기, GPU 진단은 `전문 도구`(`/workbench/`)에 있다.

- **녹음 점검**은 참조 음성을 다시 검사한 결과, 본인 평균과 다른 녹음, 대본 대조를 보여 준다. 위의 버튼 하나가 지금 할 일(녹음, 참조 교체, 학습 설정)을 가리킨다.
- **학습 설정**은 프리셋, 입력 칸, 전체 설정 JSON 을 함께 둔다. 입력 칸을 바꾸면 JSON 이 바로 바뀐다. JSON 을 고치면 줄마다 문제를 알려 주고, 달라지는 항목을 확인해 `변경 적용` 을 눌러야 입력 칸에 반영된다. 그 전에는 입력 칸과 학습 시작이 잠긴다. JSON 에는 엔진 내부 이름 대신 `timbre_epochs` 같은 공개 이름을 쓴다. 서버가 쓰는 이름으로 붙여 넣어도 읽는다.
- **작업 기록**은 돌고 있는 작업과 멈추기, 지난 결과를 짧게 보여 준다. 기록을 고르면 실패 이유와 다음 할 일이 나오고, `학습 조건 비교` 가 그 실행을 `실험 비교` 에서 연다.
- **실험 비교**는 실행마다 학습 조건을 나란히 놓은 표, 기준 모델과의 회귀 비교·듣기·배포, 고른 실행의 로그·에포크 비교·평가를 보는 상세 판이다. 상세 판은 넓은 화면에서 오른쪽에 늘 있고, 좁은 화면에서는 아래에서 열린다.

프리셋 네 가지는 [`training-presets.json`](../engines/gpt_sovits/training-presets.json)에 있다. 값마다 막으려는 실패 사례와 하한·상한의 근거를 적고, 근거가 없는 끝에는 숫자를 채우지 않고 `verified: false` 와 이유를 남긴다.

학습 설정의 규칙은 `GET /api/training/schema` 의 `json_schema` 한 문서에 있다. `$defs` 에 엔진마다 하나씩 있고 `engine` 의 값이 그중 하나를 고른다. 서버와 화면이 이 선언을 함께 쓴다.

| 항목 | 뜻 |
|---|---|
| `x-step` | `{from, by}`. `from` 에서 센 간격에 맞아야 한다. `multipleOf` 는 0에서 세고 0.35 같은 소수를 잘못 거절할 수 있어 쓰지 않는다 |
| `x-rules` | `field` 는 `limit` 보다 클 수 없다 |
| `x-evidence` | 하한과 상한의 `verified` · `source` · `reason` |
| `x-name` | 화면의 JSON 에 적는 이름 |

화면은 이 문서로 Zod 의 `.strict()` 검사를 만든다([`settings-schema.js`](../studio/settings-schema.js)). 서버와 판정이 같은지는 `python -m unittest discover -s scripts -p test_settings_contract.py` 가 통과해야 할 글과 거절해야 할 글을 양쪽에 돌려 견준다(Node.js 필요). Zod 는 [`studio/vendor/zod.js`](../studio/vendor/zod.js) 한 파일로 묶어 두어 화면을 여는 데 Node.js 나 인터넷이 필요 없다. 버전을 올릴 때만 `studio/package.json` 을 고치고 `npm install && npm run vendor` 를 실행한다.

- 어느 엔진이든 `GET /api/runs` 와 `/api/runs/<id>` 는 `run_id` · `dataset_id` · `status` · `failure_reason`(`code` · `message` · `stage` · `title` · `action`) · `parent_run_id` · `options_snapshot` 을 준다. 이 항목이 생기기 전의 실패는 원인을 추측하지 않고 `unclassified` 로 둔다.
- `POST /api/train` 은 `{engine, options, parent_run_id, dataset_id}` 를 더 받는다. 모르는 키, 다른 타입, 범위나 간격(`step`)을 벗어난 값은 아무것도 시작하지 않고 422(`invalid_options`)로 답한다. `error.issues` 에 항목마다 `{field, code, message}` 가 있다. 명령으로는 `retrain_job.py --options '{"gpt_epochs": 20}' --parent-run <run_id>` 다. `--options` 는 `--checkpoint-every` · `--style-checkpoint-every` 와 함께 쓰지 않는다.
- `dataset_id` 를 주면 `parent_run_id` 가 학습한 그 스냅샷으로 다시 학습한다. 새 녹음을 검사해 넣는 단계를 건너뛰므로 조건만 바꾼 비교가 된다. 출발한 실행의 데이터와 다른 이름은 422, 스냅샷이 남아 있지 않으면 409다. 화면의 `출발한 실행과 같은 데이터로 학습` 이 이것이다. 명령으로는 `retrain_job.py --bundle <스냅샷 폴더>/pipeline_bundle.json` 이다.
- 새 엔진은 `TrainingBackend.options_schema()` 에 옵션을 선언한다([`engines/training_options.py`](../engines/training_options.py)). `min` · `max` 에는 근거(`source_ref`)가 있어야 하고, 근거가 없으면 `null` 과 `확인 안 함` 메모로 남긴다. 둘 다 아니면 선언할 때 오류가 난다. 근거가 범위 전체에 맞지 않으면 `unverified` 에 이유를 적는다. 함께 쓸 수 없는 값은 `option_rules()` 에 선언한다.

## 4. 이렇게 정한 이유

- **GPT-SoVITS 코드는 이미지 안의 고정 커밋을 쓴다.** 바탕 이미지 태그(`cu128-lite-20260617-2d9193`)에 날짜와 커밋이 박혀 있고, 그 위에 v5 코드를 업스트림 `cuda_graph_accel_v5` 커밋 SHA(`GSV_UPSTREAM_REF`) 하나로 덧씌운다. PC의 GPT-SoVITS 폴더를 덮어 마운트하면 새 코드와 이미지의 오래된 패키지가 섞이므로, 호스트에서는 가중치(`gsv-v5-pretrained`)만 읽기 전용으로 마운트한다.
- **입구는 게이트웨이 하나다.** `controller/` 와 GPT-SoVITS WebUI 는 따로 켜지 않는다. 9880 통합 서버가 컨트롤러의 핵심 함수를 같은 프로세스에 임베드해 `/api/engines*`·`/v1/synthesize` 로 노출하므로, 말투(style) 고르기와 옵션 실험은 심화 워크벤치의 Engine Console 탭에서 한다.
- **`data/` 와 `models/` 는 PC에 둔다.** 이미지를 새로 만들어도 녹음과 모델이 남는다. 둘 다 git과 이미지에 들어가지 않으므로 따로 백업한다.
- **녹음기와 평가 화면은 혼자서도 열린다.** 네트워크 코드는 `studio/connect-*.js` 에만 있고 게이트웨이가 붙여 준다.

## 5. 확인한 범위

2026-12-24에 GPU가 없는 Linux에서 확인했다. 소리는 사람 목소리가 아닌 합성 음성(eSpeak NG)이다.

- **실제 이미지와 GPT-SoVITS, CPU**: 이미지를 빌드하고 컨테이너를 켜서 녹음 45개를 API로 저장했다. 학습하기 전 합성, 스냅샷 만들기, 학습 여섯 단계(SoVITS와 GPT 각 1 에폭), 새 모델의 시험 합성과 등록, 자동 평가에 쓸 소리 60개(문장 30개씩 두 모델) 합성까지 됐다. 받아쓰기 모델은 이 환경의 네트워크가 막아 내려받지 못했으므로 **진짜 Whisper로 하는 채점은 확인하지 않았다.** 그렇게 평가가 실패한 뒤에도 원래 모델은 다시 합성했다.
- **가짜 엔진**: 녹음부터 승인, 새 모델로 바꾸기, 되돌리기까지 HTTP로만 하는 자동 테스트([`test_studio_api.py`](../scripts/test_studio_api.py)). 화면은 Chromium에서 가짜 마이크로 녹음·저장하고 학습을 시작해 평가 화면이 소리 90개를 불러오는 데까지 봤다.

2026-12-29에 Dockerfile 을 엔진 폴더로 옮긴 뒤 GPU 가 없는 Linux 에서 다시 확인했다.

- **기본 워커**: `engines/gpt_sovits/Dockerfile` 로 v5 코드 오버레이와 `resampy==0.4.3` 까지 이미지를 빌드했다. GPU 예약을 빼고 `nvidia-smi` 만 가짜로 넣어 켜니 `base` 모델이 CPU 에 올라갔고, `/healthz` 가 200, `import resampy` 와 `ready_check.py --rehearsal-only` 가 됐다. 합성은 하지 않았다.
- **mock 프로필**: 빌드하고 켜서 `/v1/synthesize` 로 WAV 를 받았다. 기본 워커와 함께 켜도 포트가 겹치지 않았다.
- **후보 프로필**: 시스템 패키지(`apt-get`) 단계만 빼고 빌드했다(그 서버가 이 환경에서 막혀 있다). 패키지를 불러오는 것까지 됐고, 코어와 이어 켜니 상태에 합성할 수 없는 이유가 나오고 합성 요청은 502 로 거절됐다. `data/` 쓰기와 인터넷 접속은 막혔다. 모델은 올리지 않았다.

2026-12-31에 비교용 후보(`qwen3-tts` 프로필)를 GPU 가 없는 Linux 에서 확인했다. 이미지(약 13GB)를 그대로 빌드하고, 공식 구조에 무작위 값을 넣은 작은 모델로 CPU 에서 켜서 30문장을 받고 비교표까지 만들었다. 소리는 잡음이다. 인터넷 접속과 `data/eval/` 쓰기는 막혔다. **진짜 가중치는 올리지 않았다.**

확인하지 않은 것:

- **GPU에서 도는 것 전부.** 학습 시간, 8GB에 들어가는지, 합성 속도, `compose.yaml` 의 GPU 연결.
- **Windows의 Docker Desktop.** `data/` 와 `models/` 를 공유 폴더로 쓸 때의 속도와 파일 권한.
- **음질.** 사람 목소리로 들어 본 적이 없다.
- **v5 가중치로 하는 Zero-Shot 합성과 gsv-v5-pretrained 마운트.** 진짜 v5 가중치 파일이 없는 곳에서만 돌렸다.

<a id="ready-check-scope"></a>
### 학습 전 점검에서 실제로 확인한 것 (2026-12-29)

GPU 가 없는 Linux(Python 3.13)에서 확인했다.

| 항목 | 여기서 실제로 돌린 것 | GPU·Windows 에서 확인하지 않은 것 |
| --- | --- | --- |
| 더미 음성 → 학습 직전 | 합성 녹음 13개의 품질 11항목, 스냅샷, `retrain_job.py --dry-run` 을 진짜 명령으로 완주. 네트워크 연결·학습 실행·폴더 밖 쓰기 0건 | 사람 목소리로 넣은 녹음 |
| GPU·CUDA·메모리 | 가짜 `nvidia-smi` 와 가짜 torch 의 답으로 판정과 순서만 시험 | 진짜 드라이버와 torch 의 답, RTX 4060 에서의 통과 |
| 사전 학습 모델 | 없는 파일, 빈 파일, 잘린 파일, LFS 포인터를 구분 | 진짜 가중치 파일. 해시는 대조하지 않는다 |
| 첫 실행 3줄 | `docker compose exec tts` 뒤의 파이썬 명령 3개를 가짜 GPT-SoVITS 로 끝까지 실행 | Docker Desktop, Nushell, PowerShell 에서 실행 |
| 학습과 합성 | 하지 않는다 | 학습 시간, 메모리, 음질. [이슈 #8](https://github.com/ooMia/korean-tts-kit/issues/8)에 2026-12-24 학습 1회(15.6분, 최고 6,083MiB)가 기록돼 있고 지금 코드로는 다시 재지 않았다 |
