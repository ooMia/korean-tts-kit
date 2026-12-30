# 주기적 재학습과 카나리 배포

녹음이 쌓이면 모델을 다시 학습하고, 지금 서비스하는 모델과 비교해 통과한 것만 트래픽 일부에 내보낸다. 사람이 듣고 승인해야 서비스가 바뀌고, 명령 한 줄로 되돌린다. 이 PC 한 대와 Cloudflare 무료 요금제만 쓴다.

**지금 상태(2026-12-23):** 코드와 테스트, [실패·롤백 훈련 기록](canary-drill.log)까지 있다. GPT-SoVITS와 받아쓰기 모델은 가짜로 대신해 시험했다. **실제 GPU, 실제 목소리, 실제 Cloudflare로는 아직 실행하지 않았다.** 무엇을 어떻게 재야 하는지는 [10절](#10-아직-재지-않은-것)에 있다.

통합 서버(`9880`)의 `/workbench/` 에서 세 탭을 쓰면 명령을 대신 부른다: **Training & Experiments** 는 학습 시작·중지·실행 이력·로그, **Eval & Canary** 는 자동 게이트·회귀 지표·청취 요약·카나리 10→50→100·승격/롤백·서빙 상태와 요청 통계(`GET /api/serving`), **Engine Console** 은 엔진 옵션을 바꿔 미리듣기 한다([`docs/docker.md`](docker.md)의 심화 워크벤치 절). 이 문서의 명령은 그대로 쓴다.

```text
data/inbox/                    녹음기가 내보낸 녹음, 받은 의견
   │ 1. intake.py              품질, 라이선스, 누수 검사
   ▼
data/approved/dataset-v…/      바뀌지 않는 스냅샷과 SHA-256
   │ 2. retrain_job.py         사전학습 모델에서 다시 학습한다. 그동안 서비스는 쉰다
   ▼
models/<model_id>/             3. 레지스트리에 staging 으로 등록
   │ 4. gate_check.py          prod 와 같은 문장, 참조 음성, 시드로 비교
   ▼
카나리 10% → 50%               5. tts_gateway.py 가 나눠 답하고, 카나리가 실패하면 prod 가 대신 답한다
   │ eval-ui 로 듣고 승인
   ▼
prod                           6. promote.py promote. 되돌릴 때는 promote.py rollback
```

## 1. 여섯 단계

| 단계 | 명령 | 통과 조건 | 통과하지 못하면 |
| --- | --- | --- | --- |
| 1. 데이터 승격 | `intake.py` | 내 목소리(`speaker1`), 허용한 라이선스, 녹음 품질 검사, 평가 문장이 아닐 것, 학습·검증 양쪽에 걸치지 않을 것 | 그 녹음만 `data/inbox/` 에 남고 이유가 나온다 |
| 2. 재학습 | `retrain_job.py` | 학습 단계마다 결과 파일이 다 있고, GPU 메모리가 비고, 새 가중치로 한 문장을 합성할 것 | 등록하지 않는다. 서비스하던 모델과 트래픽은 그대로다 |
| 3. 등록 | 2가 이어서 한다 | [형식](../models/manifest.schema.json)에 맞는 `manifest.json` 과 가중치의 SHA-256 | 반쯤 쓴 모델은 남지 않는다 |
| 4. 자동 평가 | 2가 이어서 한다. 따로 할 때는 `gate_check.py` | 생성 실패·무음·클리핑 0건, CER이 prod보다 1.0%p 넘게 나빠지지 않을 것, RTF 1.0 이내, p95 10초 이내 | `staging` 에 머물고 청취 세트도 만들지 않는다 |
| 5. 카나리 | `promote.py canary` | 지금의 prod와 비교한 자동 평가를 통과했을 것. 한 단계씩(10 → 50 → 100) | 나간 뒤에 연속 3번 실패하면 저절로 내려간다 |
| 6. 승격 | `promote.py approve`, `promote.py promote` | 사람이 블라인드로 들은 결과가 승인 조건에 들고, 지금 카나리로 나가 있을 것 | prod는 바뀌지 않는다 |

- 자동 평가는 카나리까지만 연다. 모든 트래픽을 새 모델로 보내는 일(비중 100, `force canary`, `promote`)은 사람의 승인도 있어야 한다.
- prod가 바뀌면 그 전에 통과한 모델도 새 prod와 다시 비교해야 한다.
- 기준값은 모두 [`scripts/canary.json`](../scripts/canary.json) 에 있다. RTF와 p95 기준은 재 보기 전에 정한 임시값이다.
- 선명도, 고역, 말소리 음량, 억양 폭도 같은 문장을 읽은 본인 녹음, prod, 새 모델을 나란히 재서 워크벤치의 **본인 녹음과 비교**에 보여 준다(`voice_metrics.py`). 두 모델이 모두 먹먹하면 함께 쓰는 참조 음성을, 새 모델만 먹먹하면 학습을 먼저 본다. 합격 조건은 아니다.
- CER은 받아쓰기로 잰 글자 오류율, RTF는 합성에 걸린 시간을 소리 길이로 나눈 값, p95는 100번 가운데 95번이 그 안에 끝나는 시간이다.
- 위 명령에는 모두 `--help` 와 `--dry-run` 이 있다. 종료 코드는 0 됨, 1 조건을 통과하지 못했거나 실패, 2 입력 문제, 3 지금은 할 때가 아님이다.

## 2. 처음 한 번 준비하기

먼저 갖출 것:

- [03 모듈](../pipeline/03-docker-windows-quickstart.md)대로 떠 있는 `GPT-SoVITS-CU128-Lite` 컨테이너
- `data/eval/ref.wav`(3–10초)와, 그 음성에서 말한 문장을 적은 `data/eval/ref.txt`
- [평가 문장 30개](../pipeline/scripts/eval_sentences_ko.tsv)를 직접 읽어 `data/eval/me/` 에 둔 녹음. [기준선을 잴 때](../pipeline/README.md#62-기준선--학습하기-전에-먼저-들어-본다) 만든 것을 그대로 쓴다

아래에서 PowerShell 명령은 `GPT-SoVITS` 폴더에서, bash 명령은 컨테이너 안의 `korean-tts-kit` 폴더에서 실행한다. **파이썬 명령은 모두 같은 컨테이너 안에서 실행한다.** 여러 명령이 겹치지 않게 막는 잠금이 컨테이너의 `/tmp` 에 있어, Windows 쪽에서 실행한 명령과는 서로 알아보지 못한다.

1. 토큰을 만든다.

   ```powershell
   docker exec GPT-SoVITS-CU128-Lite python -c "import secrets; print(secrets.token_urlsafe(32))"
   ```

2. 메모장으로 `korean-tts-kit\data\canary.env` 를 만들고 UTF-8로 저장한다. `data/` 는 git에 올라가지 않는다.

   ```text
   TTS_GATEWAY_TOKEN=<위에서 나온 값>
   ```

3. 컨테이너에 들어가 사전학습 모델을 첫 prod로 등록한다. 마지막 명령은 켤 준비가 됐는지만 확인한다.

   ```powershell
   docker exec -it --env-file korean-tts-kit/data/canary.env GPT-SoVITS-CU128-Lite bash
   ```

   ```bash
   cd korean-tts-kit
   python scripts/promote.py register base --model-profile standard --prod
   python scripts/tts_gateway.py --dry-run
   ```

4. 새 창에서 게이트웨이를 켠다. 끌 때는 Ctrl+C를 누른다.

   ```powershell
   docker exec -it --env-file korean-tts-kit/data/canary.env GPT-SoVITS-CU128-Lite python korean-tts-kit/scripts/tts_gateway.py --host 0.0.0.0
   ```

5. 다른 창에서 확인한다. 모델을 올리는 동안 `/healthz` 는 503으로 답한다.

   ```powershell
   Invoke-RestMethod http://127.0.0.1:9880/healthz
   $token = "<토큰>"
   $body = [Text.Encoding]::UTF8.GetBytes('{"input": "안녕하세요. 첫 문장입니다.", "response_format": "wav"}')
   Invoke-WebRequest -UseBasicParsing http://127.0.0.1:9880/v1/audio/speech -Method Post -Headers @{ Authorization = "Bearer $token" } -ContentType application/json -Body $body -OutFile korean-tts-kit\data\hello.wav
   ```

막히기 쉬운 곳:

- **9880 포트는 하나다.** [03 모듈 4.3절](../pipeline/03-docker-windows-quickstart.md#43-api-서버-eval_ttspy-synth-용)의 `api_v2.py` 와 게이트웨이가 같은 포트를 쓰므로 함께 켤 수 없다. 게이트웨이는 자기가 쓸 `api_v2.py` 를 컨테이너 안의 9881, 9882 포트에 직접 켠다.
- **창을 닫아도 게이트웨이가 남아 있을 수 있다.** 다시 켤 때 이미 켜져 있다고 나오면 `docker restart GPT-SoVITS-CU128-Lite` 를 실행한다.
- **GPU 메모리를 누가 쓰고 있다고 나오면** WebUI처럼 GPU를 쓰는 프로그램을 끈다. Windows가 평소에 쓰는 양이 원래 많으면 `gpu.max_idle_mib`(1500)를 올린다.
- **받아쓰기 도구가 없다고 나오면** 컨테이너 안에서 `pip install faster-whisper` 를 실행한다. 받아쓰기 모델은 처음 평가할 때 한 번 내려받는다.

## 2.1 사전 학습 모델 프로필 (v2ProPlus · v5-turbo · v5-dev)

GPT-SoVITS 사전 학습 모델의 경로·버전·파일명은 `scripts/pretrained_models.py` 한 곳(프로필 레지스트리)에만 둔다. `engine.py` · `retrain_job.py` · `promote.py` · `gate_check.py` · `serve.py` · 워크벤치는 여기서 읽는다. **기본은 `v2ProPlus`** 라서 `--model-profile` 을 주지 않으면 기존 동작·경로·산출물이 그대로다.

명령의 도움말과 출력에는 아래 '명령에서 쓰는 이름'만 나온다. 프로필 id 도 입력으로 계속 받으므로 예전 명령과 설정 파일을 고칠 필요가 없다. 매니페스트, `job.json`, API 에는 프로필 id 가 그대로 남는다.

| 명령에서 쓰는 이름 | 프로필 id | 고를 때 |
| --- | --- | --- |
| `standard` (기본) | `v2ProPlus` | 내 목소리로 학습할 때 |
| `fast` | `v5-turbo` | 학습 없이 빠르게 합성할 때 |
| `research` | `v5-dev` | 학습 없이, 느려도 비교와 연구에 쓸 때 |

| 프로필 id | 버전 문자열 | 아키텍처 | SoVITS·vocoder | 추론 | 파인튜닝 |
| --- | --- | --- | --- | --- | --- |
| `v2ProPlus` (기본) | `v2ProPlus` | `vits` (32kHz) | `v2Pro/s2Gv2ProPlus.pth` (+ `s2Dv2ProPlus.pth`) | VITS 단일 패스 | 검증됨(`stable`) · 파인튜닝 유일 지원 |
| `v5-turbo` | `v5turbo` | `diffusion` (CFM, 48kHz) | `gsv-v5-pretrained/s2Gv5turbo.pth` + `vocoder.pth` | 4스텝 no-CFG DMD | **미지원(`unsupported`) — Zero-Shot 전용** |
| `v5-dev` | `v5dev` | `diffusion` (CFM, 48kHz) | `gsv-v5-pretrained/s2Gv5dev.pth` + `vocoder.pth` | 32스텝 CFG | **미지원(`unsupported`) — Zero-Shot 전용** |

- 공식 위키 [GPT-SoVITS-features(Latest-Including-v5)](https://github.com/bilibili/GPT-SoVITS/wiki/GPT%E2%80%90SoVITS%E2%80%90features(Latest%E2%80%90Including%E2%80%90v5))(2026-10-07): **v5-turbo** 4스텝 no-CFG DMD 증류판은 실사용 고속 Zero-Shot 권장, **v5-dev** 32스텝 CFG는 연구·벤치마크용(일반 사용엔 느림).
- **v5 는 Zero-Shot 전용이고 소수 데이터셋 파인튜닝은 `v2ProPlus` 전용이다(2026-12-25 정정).** 고정한 업스트림 커밋 `e91506f` 의 `GPT_SoVITS/s2_train_v3_lora.py` · `GPT_SoVITS/s2_train_v3.py` 에는 `v5` · `v5turbo` · `v5dev` · `models_v5` · `vocoder` 참조가 전부 0건이라 v5 파인튜닝 경로가 아예 없다. 그래서 `v5-turbo` · `v5-dev` 는 `supports_finetune: false` · `finetune_maturity: "unsupported"` 이고, UI·CLI·매니페스트·`job.json` 에 `Zero-Shot 전용 · 업스트림 파인튜닝 미지원` 안내를 단다. `v5` 프로필로 파인튜닝을 요청하면 `retrain_job.py` 는 종료 코드 2, `POST /api/train` 은 HTTP 400 으로 거절한다.
- v5 도 GPT 가중치는 `s1v3.ckpt` 를 공용하고, `vocoder.pth` 가 필요하며 speaker verification(`sv/`)은 쓰지 않는다. v2ProPlus 파인튜닝은 `GPT_SoVITS/s2_train.py` + `configs/s2v2ProPlus.json` 이다.
- **장기 방향(2026-12-26):** `GPT-SoVITS` 와 `gsv-v5-pretrained` 의존성을 모두 떼어내고 모델을 갈아끼울 수 있는 **독립 백엔드**는 별도 로드맵으로 분리한다. 지금은 위 세 프로필(`v2ProPlus` 소수 데이터셋 파인튜닝 · `v5-turbo`·`v5-dev` Zero-Shot 전용) 구성을 유지하고, v5 파인튜닝·오버레이 추가 작업은 하지 않는다.
- 로컬 파일(MIT): `gsv-v5-pretrained/` 아래 `s2Gv5dev.pth`·`s2Gv5turbo.pth`·`vocoder.pth` (합계 약 1.59GB).

### 사전 학습 모델 폴더(root)

기본값은 `<gpt_sovits_root>/GPT_SoVITS/pretrained_models` 다. Windows PC 에서 `gpt_sovits_root` 가 `F:\FDE\GPT-SOVITS` 라면 같은 폴더가 **`F:\FDE\GPT-SOVITS\GPT_SOVITS\PRETRAINED_MODELS`** (Windows 는 대소문자 무시)이고, v5 폴더는 `F:\FDE\GPT-SOVITS\GPT_SOVITS\PRETRAINED_MODELS\gsv-v5-pretrained` 다. 다른 곳에 두었으면 환경 변수 `PRETRAINED_MODELS_ROOT` 또는 `canary.json` 의 `pretrained_models_root` 로 바꾼다(환경 변수가 설정값보다 우선).

```powershell
# PC에서 gsv-v5-pretrained 폴더 확인
powershell -NoProfile -Command "Get-ChildItem -Force 'F:\FDE\GPT-SOVITS\GPT_SOVITS\PRETRAINED_MODELS\gsv-v5-pretrained'"
```

```bash
# 컨테이너 안(korean-tts-kit)에서 GPU 없이 프로필·로컬 가중치 진단 (없으면 종료 코드 1, --verbose 를 붙이면 없는 파일의 경로까지)
python scripts/pretrained_models.py --check fast
```

### 선택과 기록

- **Zero-Shot 추론**(`v2ProPlus` · `v5-turbo` · `v5-dev` 모두): 워크벤치 ③/④ → 모델 프로필·모드에서 프로필과 `Zero-Shot 추론`을 고르고 ③의 **Zero-Shot 모델 등록**을 누른다(또는 `python scripts/promote.py register base-v5turbo --model-profile fast --mode zero-shot`). 학습 없이 사전 학습 가중치를 `base-v5turbo`(`v5-dev` 는 `base-v5dev`, `v2ProPlus` 는 기존 `base`) 모델로 staging 등록하고, ④에서 자동 평가·승인·승격한다. 대부분의 경우 이 Zero-Shot 등록만으로 충분하다(`v5-turbo` 는 고속 Zero-Shot 권장).
- **소수 데이터셋 파인튜닝**(`v2ProPlus` 전용): 모드에서 `소수 데이터셋 파인튜닝`을 고르고 ③의 **학습 시작**, 또는 `python scripts/retrain_job.py --dry-run` 로 명령을 먼저 확인한 뒤 `--pause-gateway` 로 실행한다. `v5-turbo`/`v5-dev` 를 고르면 워크벤치가 `소수 데이터셋 파인튜닝` 옵션을 비활성화하고 `Zero-Shot 추론`으로 자동 전환하며 배지를 띄운다. `retrain_job.py --model-profile fast` 는 종료 코드 2 로 거절한다.
- 매니페스트 `config`·`job.json`·`gate.json`·`models/events.jsonl` 에 `model_profile` 과 `mode`(`zero-shot` | `finetune`)가 additive 로 남는다. 기존 기록은 `config.model_profile` 이 없으면 기본 `v2ProPlus`, `mode` 는 `dataset_version` 유무로 정한다(학습한 모델이면 `finetune`, 아니면 `zero-shot`).
- `GET /api/models/profiles` 는 프로필 목록과 함께 로컬 가중치 존재 여부(`zero_shot_ready` · `finetune_ready` · `missing_*`), 경로, 체크 명령, `zero_shot_only` · `zero_shot_only_notice_ko`, 명령 계획을 돌려준다. `supports_finetune: false` 인 프로필은 `finetune_ready: false` 이고 `finetune_plan` 은 `null`, `ok` 는 `zero_shot_ready` 를 따른다. 누락이 있으면 워크벤치 카드에 누락 파일·경로·확인 명령이 보인다.

## 3. 주기적으로 다시 학습하기

[녹음기](../recorder/README.md)가 내보낸 WAV와 `recordings.jsonl` 을 `data/inbox/<아무 이름>/` 에 함께 둔다. 밖에서 받은 의견도 같은 형식으로 넣는다. 소리가 없는 의견은 학습에 쓰지 않고 수집함에 남는다.

손으로 할 때:

> 아래 `python scripts/...` 명령은 호스트 WSL 이 아니라 반드시 컨테이너 안에서 `docker compose exec tts python scripts/...` 로 실행한다(호스트에서 직접 돌리면 `PermissionError`·가중치 미탐지가 난다).

```bash
python scripts/intake.py
python scripts/retrain_job.py --dry-run
python scripts/retrain_job.py --pause-gateway
```

저절로 하게 할 때는 Windows 작업 스케줄러에 등록한다. 매일 새벽 3시에 확인하고, 새 스냅샷이 있으면서 **지난 학습(처음이면 첫 스냅샷) 뒤로 7일이 지났거나 새 녹음이 50개 이상일 때만** 학습한다.

```powershell
$run = 'exec GPT-SoVITS-CU128-Lite bash -c "cd korean-tts-kit && (python scripts/intake.py && python scripts/retrain_job.py --if-due --pause-gateway) >> data/schedule.log 2>&1"'
Register-ScheduledTask -TaskName korean-tts-kit-retrain -Action (New-ScheduledTaskAction -Execute docker -Argument $run) -Trigger (New-ScheduledTaskTrigger -Daily -At 3am) -Settings (New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun)
```

- `-WakeToRun` 은 절전 중인 PC를 깨우고, `-StartWhenAvailable` 은 놓친 시각의 작업을 나중에 시작한다. 따로 정하지 않으면 배터리로 쓰는 중에는 시작하지 않고 3일이 지나면 멈춘다([설정 문서](https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/new-scheduledtasksettingsset)). 노트북에서 밤새 학습하기에 맞는 기본값이라 바꾸지 않았다.
- Docker Desktop이 켜져 있어야 한다.
- 결과는 `data/schedule.log` 에 쌓인다. 새 모델이 나왔는지는 `python scripts/promote.py status` 로 본다.

학습과 평가 합성이 끝날 때까지 게이트웨이는 503(`Retry-After: 60`)으로 답한다. 8GB GPU에서 추론과 학습을 함께 돌리지 않기 위해서다. 그래서 쓰는 사람이 없는 시각에 돌린다. 받아쓰기는 CPU로 하므로 그 전에 서비스가 돌아온다.

한 번 시도한 스냅샷은 실패했어도 저절로 다시 돌리지 않는다. 원인을 고친 뒤 `--bundle data/approved/<스냅샷>/pipeline_bundle.json` 으로 직접 지정한다. 이미 학습한 녹음을 빼려면 WAV 이름 끝의 12자리를 `data/approved/dropped.txt` 에 한 줄씩 적고 `intake.py` 부터 다시 한다. 매번 사전학습 모델에서 시작하므로 다음 모델에는 그 녹음의 영향이 남지 않는다.

### 에포크 비교하고 되감기

자동 평가에서 탈락한 원인이 너무 오래 배운 것이라면, 다시 학습하지 않고 앞선 에포크의 가중치로 돌아가 볼 수 있다. 말투(GPT)는 기본으로 에포크마다 남기고(`retrain.gpt_checkpoint_every: 1`), 음색(SoVITS)은 마지막만 남긴다(`retrain.checkpoint_every: 0`). 학습 로그의 손실과 정확도는 **학습에 쓴 문장**에서 잰 값이라 새 문장을 잘 읽는지는 알려 주지 않는다. 그래서 학습하지 않은 평가 문장으로 비교한다.

```bash
python scripts/compare_epochs.py --dry-run          # 무엇을 몇 번 읽을지만 본다
python scripts/compare_epochs.py --pause-gateway    # 심화 워크벤치 ③ 의 "에포크 비교하기" 와 같다
```

- 음색을 마지막 에포크로 고정하고 말투만 바꿔 읽는다. 학습 전 모델과 골고루 고른 8개 에포크가 평가 문장 절반을 시드 3개로 읽고, 남은 것 가운데 셋만 나머지 절반으로 다시 확인한다. 고른 문장으로 다시 재면 점수가 후하게 나오기 때문이다.
- 표의 **오류율**은 받아쓰기 오류율, **이상한 소리**는 대본이나 본인 녹음보다 눈에 띄게 길거나(반복 의심) 짧은(누락 의심) 소리의 수다. 학습 전보다 나쁜 에포크는 뺀다. 길이 기준은 재서 정한 값이 아니라 넉넉히 잡은 값이다.
- **토큰 손실**은 평가 문장의 본인 녹음에서 잰 참고값이다. 낮다고 듣기 좋은 것은 아니며, 재지 못해도 비교는 끝까지 한다.
- 숫자는 들을 것을 줄이는 데만 쓴다. 억양은 재지 못하므로 남은 에포크를 듣고 골라 후보로 만든다.
- 결과는 `data/runs/<model_id>/epoch_comparison.json`, 소리는 그 옆 `comparison/` 에 남고, 다시 비교하면 새것으로 바뀐다.

간격은 따로 정할 수 있다. `--checkpoint-every` 는 둘에 함께, `--style-checkpoint-every` 는 말투에만 적용된다.

```bash
python scripts/retrain_job.py --checkpoint-every 2 --style-checkpoint-every 1 --pause-gateway
```

- 중간 가중치와 목록(`index.json`)이 `data/runs/<model_id>/checkpoints/` 에 남는다. 등록하는 것은 그대로 마지막 한 쌍이다. 저절로 지우지 않으므로 필요 없으면 폴더를 지운다. 말투 가중치 하나가 약 155MB라서 15개면 학습 한 번에 약 2.3GB다(파일 크기로 계산한 값). 남기지 않으려면 `--checkpoint-every 0` 으로 학습한다.
- 심화 워크벤치 ③에서 실행을 펼치면 쌍마다 **미리듣기**(GPU, 등록하지 않음)와 **이 체크포인트로 후보 만들기**가 있다. 만든 후보는 `parent_model_id` 가 원래 모델인 새 staging 모델이고, 자동 평가부터 다시 거친다.
- **학습기는 에포크가 간격의 배수일 때만 저장한다.** 기본 간격에서는 둘 다 마지막 에포크까지 저장된다. 지금 설정(SoVITS 8, GPT 15)에서 둘 다 간격 2를 쓰면 GPT의 마지막 15 에포크는 저장되지 않고 14 에포크가 등록된다. 시작할 때 알려 주고 `job.json` 의 `registered_epochs` 에 적는다. 마지막까지 쓰려면 `retrain.gpt_epochs` 를 간격의 배수로 맞춘다.
- 간격이 에포크 수보다 길면 아무것도 저장되지 않으므로 학습하기 전에 거절한다.

### 자동 평가가 끝까지 가지 못했을 때

판정(통과, 탈락)은 `manifest.json` 과 `gate.json` 에, 판정까지 가지 못한 이유는 `data/evals/<model_id>.json` 에 남는다. 화면 맨 위의 안내가 이 기록을 읽어 어디에서 왜 멈췄는지와 할 일 하나를 보여 준다. 컨테이너를 다시 켜도 그대로다.

| 상태(`state`) | 뜻 | 할 일 |
| --- | --- | --- |
| `running` | 진행 중. `phase`, `done`, `total` 이 진행률이다 | 기다린다 |
| `judged` | 판정했다 | 통과면 듣고 승인, 탈락이면 원인을 본다 |
| `blocked` | 받아쓰기 모델 내려받기 실패, 기준 모델의 무음, 가중치 변경, 예상하지 못한 오류 | `action` 에 적힌 한 가지를 하고 자동 평가를 다시 한다 |
| `stopped` | 사람이 멈췄다 | 자동 평가를 다시 한다 |
| (`running` 인데 프로세스가 없음) | 컨테이너가 꺼졌거나 메모리가 모자라 강제로 끝났다 | 자동 평가를 다시 한다 |

어느 경우든 학습한 모델은 남아 있으므로 다시 학습하지 않는다.

## 4. 내보내고, 듣고, 승격하고, 되돌리기

**내보내기.** 요청이 쌓이면 `status` 에서 요청 수, 실패 수, p95를 보고 비중을 올린다.

```bash
python scripts/promote.py canary <model_id> --weight 10
python scripts/promote.py status
python scripts/promote.py canary <model_id> --weight 50
```

**듣기.** Windows의 Chrome이나 Edge로 이 리포의 `eval-ui\index.html` 을 연다.

1. **매니페스트 JSON 불러오기**로 `data\gates\<시각>-<model_id>\eval_manifest.json` 을, **WAV 폴더 선택**으로 그 폴더를 고른다.
2. MUSHRA 30문장을 채점한다. 소리를 하나라도 재생하지 않은 문장은 세지 않는다. 마지막 문장은 **평가 완료 ✓**를 눌러야 저장된다.
3. 블라인드 튜링도 30문장을 다 한다. 두 모델이 한 문장씩 번갈아 나와서, 다 해야 새 모델이 15문장이 된다.
4. **동일 열화 비교**는 켜지 않는다. 켜고 채점한 문장은 세지 않는다.
5. **결과 JSON 내보내기**로 저장해 `data\eval_results.json` 에 둔다. 결과는 페이지 메모리에만 있으므로 `approve` 가 될 때까지 창을 닫지 않는다.

**승격.**

```bash
python scripts/promote.py approve <model_id> --results data/eval_results.json
python scripts/promote.py promote <model_id>
```

`approve` 는 파일에 든 요약을 믿지 않고 문장별 점수로 다시 센다. 승인 조건은 셋이다.

- MUSHRA로 30문장 이상을 들었고, 그 가운데 80% 이상에서 사람 음성에 90점 이상, 3.5 kHz 앵커에 10점 이하를 주었다.
- 새 모델의 평균 점수가 prod보다 낮지 않다.
- 새 모델을 사람 음성과 비교한 튜링 문장이 15개 이상이다. 정답률은 조건으로 삼지 않고 기록만 한다.

**되돌리기.** Windows에서 한 줄이다.

```powershell
docker exec --env-file korean-tts-kit/data/canary.env GPT-SoVITS-CU128-Lite python korean-tts-kit/scripts/promote.py rollback
```

- 카나리가 나가 있으면 카나리를 내리고, 없으면 직전 prod로 되돌린다. 둘 다 되돌리려면 두 번 실행한다. 이때 두 번째는 직전 prod를 엔진에 올리는 시간만큼 더 걸린다.
- 게이트웨이가 바뀐 모델로 답할 준비가 될 때까지 기다렸다가 걸린 시간을 보여 준다. 10초를 넘으면 종료 코드 1로 알린다.
- 카나리를 그대로 둔 채 잠시 모든 요청을 prod로 보내려면 `promote.py force primary`, 되돌리려면 `promote.py force none` 을 쓴다.

**저절로 내려갔을 때.** 카나리가 연속 3번 실패하면 비중이 0이 되고, 게이트웨이 창에 `경보:` 줄이, `models/events.jsonl` 에 `canary_stopped` 와 이유가 남는다. 메일이나 메신저로 보내지는 않는다. 고친 뒤 다시 내보낼 때는 10%부터 시작한다.

## 5. 부르는 주소

| 주소 | 하는 일 |
| --- | --- |
| `POST /v1/audio/speech` | OpenAI 형식. `input`(300자까지), `response_format`(`mp3` 기본, `wav`), `speed` 만 쓴다 |
| `POST /tts` | `text`(300자까지), `media_type`(`wav` 기본, `mp3`), `speed_factor` |
| `POST /jobs` | 긴 글(4,096자까지). `/v1/audio/speech` 와 같은 본문을 보내면 `id` 를 바로 돌려준다 |
| `GET /jobs/<id>`, `GET /jobs/<id>/audio` | 잡의 상태와 소리. 아직이면 409 |
| `GET /healthz` | 토큰 없이 본다. 답할 준비가 됐으면 200 |

- `/healthz` 말고는 모두 `Authorization: Bearer <토큰>` 이 필요하다. OpenAI SDK에서는 `base_url` 을 `…/v1` 로, `api_key` 를 이 토큰으로 준다.
- 소리는 `audio/wav` 나 `audio/mpeg` 로 나가고, `X-TTS-Model` 헤더에 답한 모델이 적힌다.
- 참조 음성은 요청으로 바꿀 수 없다. 바꿀 수 있으면 다른 사람 목소리를 흉내 내는 데 쓰일 수 있다.
- 요청 기록(`data/gateway/requests.jsonl`)에는 시각, 모델, 성공 여부, 걸린 시간, 글자 수만 남고 읽은 글은 남지 않는다.
- 긴 글은 300자 이하로 나눠 한 모델이 끝까지 읽고 한 파일로 잇는다. 끝난 잡은 최근 10개만 남고, 게이트웨이를 끄면 모두 지워진다.

## 6. Cloudflare에 연결하기

```text
손님 → tts.oomia.click (Worker) ─┬→ 주소 A ─┐
                                 └→ 주소 B ─┴→ cloudflared → 게이트웨이 :9880
```

1. **Worker.** `ooMia/mcp-web-stack` 의 `router/worker.js` 를 고치지 않고 쓴다. 그 폴더 README의 배포 순서대로 하되, **TTS용 Worker와 KV 네임스페이스를 새로 만들고** 사용자 지정 도메인을 `tts.oomia.click` 으로 한다. 정책은 네임스페이스마다 하나뿐이라, `mcp.oomia.click` 과 함께 쓰면 TTS 카나리를 올릴 때 MCP 트래픽도 움직인다. `promote.py` 는 KV에 다른 서비스의 정책이 있으면 덮어쓰지 않는다.
2. **터널.** Named Tunnel에 호스트 이름 두 개를 더해 둘 다 `http://localhost:9880` 으로 보낸다. 게이트웨이는 요청의 Host를 보고 라우터가 어느 쪽을 골랐는지 안다. cloudflared는 [`httpHostHeader`](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/configure-tunnels/cloudflared-parameters/origin-parameters/) 를 비워 두면 Host를 바꾸지 않으므로 그대로 둔다.
3. **환경 변수.** `data/canary.env` 에 다섯 줄을 더하고 게이트웨이를 다시 켠다. 토큰은 이 계정의 Workers KV를 편집하는 권한만 준다. 하나라도 비어 있으면 KV에 아무것도 올리지 않는다.

   ```text
   TTS_PRIMARY_ORIGIN=https://<주소 A>
   TTS_CANARY_ORIGIN=https://<주소 B>
   CF_ACCOUNT_ID=<계정 ID>
   CF_KV_NAMESPACE_ID=<새 네임스페이스 ID>
   CF_API_TOKEN=<토큰>
   ```

4. **첫 정책.** 컨테이너에 새로 들어가 아래를 실행한다. 서비스는 그대로 두고 지금 상태만 KV에 올린다.

   ```bash
   python scripts/promote.py force none
   ```

5. **확인.**

   ```powershell
   Invoke-RestMethod https://tts.oomia.click/__router/status
   Invoke-RestMethod https://tts.oomia.click/healthz
   ```

- 라우터의 토큰 검사는 `/mcp` 같은 정해진 주소에만 있다. TTS 토큰은 게이트웨이가 검사하고, 주소 A와 B를 직접 불러도 똑같이 검사한다.
- 라우터의 `X-Canary-Target: canary` 헤더로 내려간 카나리를 부를 수는 없다. 마지막 결정은 게이트웨이가 한다.
- KV 무료 한도는 하루 읽기 100,000번, 쓰기 1,000번이다([KV limits](https://developers.cloudflare.com/kv/platform/limits/)). 쓰기는 상태를 바꿀 때만 한다.
- 실제 주소, ID, 토큰은 이 리포에 적지 않는다.

## 7. 이렇게 만든 이유

**실시간으로 학습하지 않는다.** 잘못 읽거나 잡음이 섞인 녹음이 바로 서비스하는 목소리에 들어가기 때문이다. 학습은 언제나 사전학습 모델에서 시작해 스냅샷 전체로 한다. 지난 모델에 이어서 학습하면 더 빨리 끝나지만, 나쁜 녹음의 영향을 뺄 수 없고 어느 데이터로 만든 모델인지 말하기 어렵다. 대신 녹음이 늘수록 학습 시간이 길어진다.

**롤백을 KV에 맡기지 않는다.** KV에 쓴 값은 다른 지역에 보이기까지 [60초 이상 걸릴 수 있다](https://developers.cloudflare.com/kv/concepts/how-kv-works/). 10초 안에 되돌릴 수 없다. 그래서 무엇을 서비스할지는 이 PC의 `models/serving.json` 하나로 정하고 KV는 그 사본으로 둔다. 사본이 낡아 카나리 주소로 온 요청에도 게이트웨이는 prod로 답한다.

**모델 두 개를 미리 올려 둔다.** 되돌릴 때 가중치를 올리기 시작하면 그 시간만큼 늦는다. 그래서 prod와 다음에 필요한 모델(카나리, 없으면 직전 prod)을 엔진 두 개에 올려 두고, 되돌릴 때는 엔진만 바꾼다. 8GB에 두 개가 들어가는지는 재지 않았다. 들어가지 않으면 `engine.ports` 를 `[9881]` 하나로 줄인다. 그러면 카나리 요청마다 가중치를 바꿔 올리느라 느려진다.

**`api_v2.py` 의 답을 그대로 믿지 않는다.** 5xx와 시간 초과만 세면 고장 난 카나리를 놓친다. 이 서버는 합성하다 예외가 나면 [1초짜리 무음](https://huggingface.co/Dragonek-303/GPT-SoVits/blob/9cbbb4f9d3ffde9eb7df4e64ebd4c49eccc2aeca/GPT_SoVITS/TTS_infer_pack/TTS.py#L1516)을 만들어 200으로 보내고, 다른 오류는 [400](https://huggingface.co/Dragonek-303/GPT-SoVits/blob/9cbbb4f9d3ffde9eb7df4e64ebd4c49eccc2aeca/api_v2.py#L444)으로 보낸다. 설정에 적힌 가중치 파일이 없으면 [사전학습 모델로 바꿔 쓴다](https://huggingface.co/Dragonek-303/GPT-SoVits/blob/9cbbb4f9d3ffde9eb7df4e64ebd4c49eccc2aeca/GPT_SoVITS/TTS_infer_pack/TTS.py#L342). 그래서 게이트웨이는 400, 무음, 빈 소리, 시간 초과를 모두 실패로 세고, 가중치 파일이 있는지 먼저 확인한다.

**카나리가 실패하면 게이트웨이가 바로 prod로 다시 읽는다.** 손님은 오류를 보지 않고 조금 늦은 답을 받는다. 라우터의 우회만으로는 부족하다. 라우터는 502, 503, 504나 연결 오류일 때만 반대쪽으로 다시 보내므로 200으로 온 무음을 알아채지 못한다. 잘못된 요청 때문에 카나리를 내리지 않도록, 400과 무음은 같은 글을 prod가 읽어 냈을 때만 카나리의 실패로 센다.

**동기 요청은 90초 안에 끝낸다.** Cloudflare가 답을 기다리는 시간은 100초로 알고 시작했는데, 지금 문서의 기본값은 [125초](https://developers.cloudflare.com/fundamentals/reference/connection-limits/)다. 어느 쪽이든 넘지 않게 90초(`sync_budget_sec`)로 정했다. 300자가 넘는 글은 `/jobs` 로 받는다.

**자동 평가만으로 승격하지 않는다.** 평가 문장은 30개, 667글자다([E05](../research/README.md)). CER 1.0%p는 글자 일곱 개쯤이라 작은 차이는 구분하지 못한다. 30문장에서 실패가 없었어도 실제 실패율은 10%까지 될 수 있다([rule of three](https://en.wikipedia.org/wiki/Rule_of_three_(statistics))). CER은 음색과 억양도 재지 못한다. 그래서 실제 요청으로 보는 카나리와 사람의 귀가 남는다.

**재현은 입력과 설정까지다.** `manifest.json` 에 스냅샷과 사전학습 가중치의 체크섬, 학습 설정, GPT-SoVITS 커밋을 적는다. 같은 것을 다시 넣을 수 있다는 뜻이고, 가중치가 비트까지 같게 나온다는 뜻은 아니다([PyTorch 문서](https://docs.pytorch.org/docs/stable/notes/randomness.html)).

## 8. 학습만 다른 곳에서 하기

이 PC에서 학습이 너무 오래 걸리거나 8GB에 들어가지 않으면 Colab이나 GCP Spot VM에서 학습만 한다. 평가와 승격은 이 PC에서 한다.

1. 그곳에 GPT-SoVITS를 사전학습 모델까지 설치하고, [03 모듈 1절](../pipeline/03-docker-windows-quickstart.md#1-폴더-구조--gpt-sovits가-최상위-그-안에-korean-tts-kit)처럼 그 안에 이 리포를 둔다.
2. `data/approved/<스냅샷>/`, `data/eval/ref.wav`, `data/eval/ref.txt` 를 같은 자리에 옮긴다.
3. 그곳에서 학습만 한다.

   ```bash
   python scripts/retrain_job.py --bundle data/approved/<스냅샷>/pipeline_bundle.json --no-gate
   ```

4. `models/<model_id>/` 와 `data/runs/<model_id>/` 를 이 PC의 같은 자리로 가져온다. 뒤의 것이 없으면 예약 실행이 같은 데이터를 다시 학습한다.
5. 이 PC에서 평가한다.

   ```bash
   python scripts/gate_check.py <model_id> --pause-gateway
   ```

스냅샷에는 내 목소리가 들어 있다. 끝나면 그곳의 파일을 지운다. Spot VM은 켜 둔 시간만큼 돈이 들므로 VM과 디스크까지 지운다.

## 9. 파일과 테스트

| 위치 | 내용 | 지워도 되나 |
| --- | --- | --- |
| `data/inbox/` | 받은 녹음과 의견. 스크립트가 지우지 않는다 | 스냅샷에 들어간 녹음은 된다 |
| `data/approved/` | 스냅샷. 새 스냅샷이 이전 녹음을 모두 담는다 | **안 된다** |
| `models/<model_id>/` | 가중치와 `manifest.json` | prod, 직전 prod, 카나리는 **안 된다** |
| `models/serving.json`, `models/events.jsonl` | 지금 서비스하는 모델과 바뀐 기록 | **안 된다** |
| `data/runs/<model_id>/` | 학습 설정, 기록, 걸린 시간, GPU 메모리. 실패했을 때만 중간 파일(`work/`)이 남는다 | `work/` 는 된다 |
| `data/gates/` | 평가 음성과 점수, 청취 세트 | 승인한 뒤에는 된다 |
| `data/engine/`, `data/gateway/` | 엔진과 요청 기록 | 게이트웨이를 끈 뒤에는 된다 |

- 이 파일들은 git에 없다. `data/approved/` 와 `models/` 는 따로 백업한다.
- 모델은 저절로 지우지 않는다. 사전학습 가중치 한 벌이 약 355MB다([크기](../research/sources.lock.tsv)). `promote.py status` 로 보고 필요 없는 모델의 폴더를 지운다.
- 스냅샷의 `pipeline_bundle.json` 은 [`studio/`](../studio/README.md) 와 같은 형식이다.

```bash
python -m unittest discover -s scripts -p "test_*.py"
python scripts/drill.py
```

첫 줄은 GPU와 인터넷 없이 도는 테스트다. 둘째 줄은 아래 상황을 처음부터 끝까지 다시 해 보고 [`canary-drill.log`](canary-drill.log) 와 같은 기록을 화면에 낸다.

| 상황 | 기록의 단계 |
| --- | --- |
| 학습 실패, 실패한 스냅샷을 되풀이하지 않기, GPU가 쓰이는 중 | 3, 4, 5 |
| 자동 평가 탈락 | 7 |
| 승인 없는 승격 거절 | 8 |
| 카나리 롤백, 승격한 뒤의 롤백 | 9, 11 |
| 서비스하다 고장 난 카나리의 폴백과 자동 중단 | 12 |
| 게이트웨이 강제 종료 뒤 복구 | 13 |

## 10. 아직 재지 않은 것

앞의 여섯은 재는 방법과 결과가 남는 곳이 정해져 있다.

| 항목 | 왜 재야 하나 | 재는 방법 | 결과가 남는 곳 |
| --- | --- | --- | --- |
| RTX 4060 학습 시간, GPU 메모리 최고치 | 밤 사이에 끝나는지, 8GB에 드는지 | 첫 재학습에서 저절로 잰다 | `data/runs/<model_id>/job.json` 의 `steps` |
| 모델 두 개를 올렸을 때의 GPU 메모리 | 롤백이 바로 끝나려면 둘 다 올라가 있어야 한다 | 카나리를 낸 채 컨테이너에서 `nvidia-smi` | 재서 `engine.ports` 를 정한다 |
| 실제 RTF와 p95 | 지금 기준(1.0, 10초)은 임시값이다 | 첫 자동 평가에서 저절로 잰다 | `manifest.json` 의 `eval_summary.gate` |
| 실제 롤백 시간 | 10초 안이어야 한다 | `promote.py rollback` | 명령의 출력 |
| Cloudflare가 답을 기다리는 시간 | 문서는 125초인데 실제로 재지 않았다 | 아래 임시 서버 | `sync_budget_sec` 를 정한다 |
| 음질 | 이 파이프라인의 목적이다 | 자동 평가와 `eval-ui/` | `manifest.json` 의 `eval_summary` |

Cloudflare 시간은 게이트웨이를 끄고, 정한 시간만큼 늦게 답하는 서버를 같은 포트에 켜서 잰다.

```bash
cat > data/slow_server.py <<'E'
import http.server, time

class Slow(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        time.sleep(float(self.path[1:] or 0))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

http.server.ThreadingHTTPServer(("0.0.0.0", 9880), Slow).serve_forever()
E
python data/slow_server.py
```

```powershell
foreach ($seconds in 90, 110, 130) { curl.exe -s -o NUL -w "%{http_code} %{time_total}\n" "https://tts.oomia.click/$seconds" }
```

제한을 넘으면 [524](https://developers.cloudflare.com/support/troubleshooting/http-status-codes/cloudflare-5xx-errors/error-524/)가 온다.

그 밖에 확인하지 않은 것:

- **GPT-SoVITS 버전.** 학습 순서와 인자, 오류를 알리는 방식은 [고정한 사본](https://huggingface.co/Dragonek-303/GPT-SoVits/tree/9cbbb4f9d3ffde9eb7df4e64ebd4c49eccc2aeca)의 코드를 읽고 맞췄다. 이 PC에 받은 버전과 같은지는 모른다. `retrain_job.py --dry-run` 은 필요한 파일이 있는지까지만 확인한다.
- **컨테이너의 도구.** 사본의 설치 파일에는 `ffmpeg` 와 `faster-whisper` 가 들어 있지만 실제 이미지에서 보지는 않았다.
- **Windows에서만 되는 것.** 작업 스케줄러 등록, 절전에서 깨우기, Docker 공유 폴더에서 파일을 옮기고 이름을 바꾸는 동작.
- **실제 Worker, KV, 터널.** 라우터는 Node.js에서 실제 `worker.js` 로, KV는 가짜 서버로 시험했다.
- **남는 구멍 하나.** `retrain_job.py` 를 `kill -9` 로 끝내면 학습 프로세스가 GPU를 쥔 채 남을 수 있다. 그동안 게이트웨이는 GPU를 누가 쓰고 있다고 말하며 기다린다. `docker restart GPT-SoVITS-CU128-Lite` 로 푼다.
