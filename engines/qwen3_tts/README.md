# 비교용 후보 워커: Qwen3-TTS 0.6B Base (미검증)

학습하지 않고 **지금 엔진과 같은 참조 음성, 같은 글 30문장**으로 비교해 보는 자리다. 기본 엔진은 그대로다.
워커 코드는 공식 패키지에 작은 무작위 모델을 넣어 CPU에서 소리가 나오는 것까지 확인했다.
**진짜 가중치, GPU, 한국어 품질, 속도, GPU 메모리는 확인하지 않았다.** 이 비교가 그 값을 처음 재는 일이다.

| 하는 것 | 하지 않는 것 |
| --- | --- |
| 참조 음성 하나와 그 대본으로 읽기(제로샷) | 미세조정. 공식 학습 코드는 화자 한 명의 전체 미세조정이고 LoRA는 없다([출처](https://github.com/QwenLM/Qwen3-TTS/blob/022e286b98fbec7e1e916cb940cdf532cd9f488e/finetuning/README.md?plain=1#L3)) |
| 200자 이하의 글, 한국어 고정 | 긴 글 나누기, 말투 고르기, 실시간 스트리밍 |
| 받아 둔 가중치를 해시로 대조한 뒤 올리기 | 모델 내려받기, 모델 등록과 카나리 배포 |

## 라이선스

2026-12-31에 원문의 저장 사본으로 확인했다. 이 저장소에는 가중치를 넣지 않는다.

| 대상 | 라이선스 | 읽은 곳 |
| --- | --- | --- |
| 코드(`qwen-tts` 0.1.1) | Apache-2.0 | [LICENSE](https://github.com/QwenLM/Qwen3-TTS/blob/022e286b98fbec7e1e916cb940cdf532cd9f488e/LICENSE) |
| 가중치 `5d83992436eae1d760afd27aff78a71d676296fc` | Apache-2.0 | [그 버전의 모델 카드](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-0.6B-Base/blob/5d83992436eae1d760afd27aff78a71d676296fc/README.md). 비상업이나 학술 목적 제한 문구는 없었다 |
| 음성 토크나이저 | Apache-2.0 | [모델 카드](https://huggingface.co/Qwen/Qwen3-TTS-Tokenizer-12Hz). 가중치 폴더의 `speech_tokenizer/`에 든 파일과 SHA-256이 같다 |

화자 인코더는 본체 가중치 안에 있고, 이 워커는 다른 모델을 더 받지 않는다. 참조 음성은 본인 목소리나 동의받은 목소리만 쓴다.

<a id="compare"></a>
## 두 엔진 비교하기

- **실행 환경**: Windows Native Nushell, NVIDIA GPU를 쓸 수 있는 Docker Desktop과 Compose v2, Python 3.10 이상
- **cwd**: 저장소 루트
- **사전 조건**: 기본 워커가 9880에서 돌고 있고 **다시 녹음한 참조 음성**이 저장돼 있다. 빈 9892 포트, 디스크 여유 약 13GB(이미지)와 2.6GB(모델)
- **비용**: 이 PC에서만 돈다. API 요금은 없다

### 1. 이미지와 모델 준비 (한 번만)

```nu
docker compose build qwen3-tts qwen3-tts-ui
mkdir worker-data/qwen3-tts/model
docker run --rm -e HF_HUB_OFFLINE=0 -v $"($env.PWD)/worker-data/qwen3-tts/model:/app/model" korean-tts-kit-qwen3-tts hf download Qwen/Qwen3-TTS-12Hz-0.6B-Base --revision 5d83992436eae1d760afd27aff78a71d676296fc --local-dir /app/model
```

**성공 확인**: `worker-data/qwen3-tts/model/`에 `model.safetensors`(1.83GB)와 `speech_tokenizer/model.safetensors`(682MB)가 생긴다.

### 2. 지금 엔진(A)으로 30문장

```nu
python scripts/compare_workers.py synth --out data/eval/a
```

**성공 확인**: `30/30문장을 만들었다`. `읽은 모델`이 `base`가 아니면 학습한 모델로 읽은 것일 수 있다. 학습 없이 비교하려면 [`promote.py`](../../docs/canary-mlops.md)로 `base`를 서비스 모델로 두고 다시 한다.

### 3. 후보(B)로 바꿔 30문장

8GB GPU에서 둘을 함께 켜지 않으려고 기본 워커를 먼저 멈춘다.

```nu
docker compose stop tts
docker compose --profile qwen3-tts up -d qwen3-tts-ui
python scripts/compare_workers.py synth --out data/eval/b --port 9892 --token-file worker-data/qwen3-tts/ui/standalone/token
```

**성공 확인**: 모델을 올리는 동안 `기다리는 중`이 나오다가 `30/30문장을 만들었다`로 끝난다. 준비되지 않으면 이유가 나온다. 더 자세한 것은 `docker compose --profile qwen3-tts logs qwen3-tts`에 있다. 로그의 `SoX could not be found!`와 `flash-attn is not installed`는 무시해도 된다.

### 4. 기본 워커로 돌아가 결과 보기

```nu
docker compose --profile qwen3-tts stop qwen3-tts-ui qwen3-tts
docker compose start tts
python scripts/compare_workers.py report --system a=data/eval/a --system b=data/eval/b
for system in [a b] { docker compose exec tts python pipeline/scripts/eval_tts.py transcribe --wav-dir $"/workspace/GPT-SoVITS/voice/data/eval/($system)" }
python pipeline/scripts/eval_tts.py report --system a=data/eval/a --system b=data/eval/b
```

**성공 확인**: 첫 표 위에 `조건 확인: 참조 음성, 대본, 읽은 글, 시드가 같다`가 나온다. 조건이 하나라도 다르면 표 대신 무엇이 다른지 나온다. 마지막 표는 받아쓰기 오류율이다. 받아쓰기 모델은 처음 한 번 인터넷에서 내려받는다.

- 이름을 숨기고 들어 보려면 [`eval-ui`](../../eval-ui/README.md)에 `--system me=data/eval/me --system a=data/eval/a --system b=data/eval/b`로 넣는다.
- 다시 만들 때는 `synth`에 `--overwrite`를 붙인다. 시간을 여러 번 재려면 `--repeat 3`을 두 쪽에 똑같이 붙인다.
- GPU 메모리는 GPU 전체에서 쓰인 양이다. 브라우저 같은 다른 프로그램의 몫도 들어간다.
- 두 쪽 모두 먹먹하면 엔진보다 [참조 음성](https://github.com/ooMia/korean-tts-kit/issues/8)을 먼저 의심한다.

**같은 글을 읽히는 방법**: 평가 문장에 `reading`(숫자와 영어를 한글로 적은 읽기)이 있으면 두 엔진 모두에 그것을 보낸다. 그래서 워커 앞에 읽기 변환기가 있든 없든 결과가 같다. 원문을 스스로 읽는 힘을 보려면 두 쪽에 `--text original`을 붙인다.

## 워커의 규칙

| 파일 | 하는 일 |
| --- | --- |
| [`Dockerfile`](Dockerfile) | 의존성. 가중치는 넣지 않는다 |
| [`worker.py`](worker.py) | 코어가 부르는 `/health`, `/capabilities`, `/synthesize`. 모델을 부르는 곳은 `Speaker` 하나다 |

- 참조 음성은 스키마에 나온 ID(`ref-<SHA-256 앞 12자>`)로만 고른다. 요청으로 파일 경로나 주소를 줄 수 없다.
- 컨테이너는 `data/eval/`을 읽기만 하고 학습 녹음은 보지 못한다. 인터넷에 닿지 않는 네트워크에만 붙는다.
- 글 길이에 비해 소리가 끝나지 않으면 잘린 소리를 내지 않고 오류로 답한다. 한도는 한 글자에 0.5초, 여유 5초다.
- 읽을 글과 대본은 로그에 남기지 않는다.
- 구개음화 낱말은 소리대로 바꿔 모델에 넘긴다(`굳이` → `구지`). 합성어 예외는 `worker.py`의 `NOT_PALATALIZED`에 둔다.
- 끝에 `. ! ? … 。`가 없는 글에는 마침표를 붙여 모델에 넘긴다. 프레임 한도는 받은 글로 잰다.
- 마지막 문장 끝이 짧게 끊기지 않도록 글 **맨 끝**에 `네.`를 붙여 읽힌 뒤, 그 앞의 0.15초 이상 간격에서 잘라낸다. 간격이 없으면 시드를 바꿔 두 번 더 만들고, 그래도 없으면 `네.` 없이 읽는다. `네`가 남은 소리는 내보내지 않는다. 글을 문장별로 나눠 요청하면 문장마다 적용된다.
- 참조 음성 뒤에는 무음 0.5초를 덧붙여 모델에 넘긴다(원본 파일은 그대로). 간격이 더 자주 생긴다.
- 말끝 뒤 무음이 0.25초보다 짧으면 채운다. 말소리 끝은 -45dB로 판정해 약한 끝소리를 줄이지 않는다.
- 마지막 10ms가 -30dB보다 크면 파형이 잘린 것으로 보고 오류로 답한다. 모델이 생성을 일찍 끝내 마지막 음절이 빠진 출력은 걸러내지 못한다. 잘라낸 소리에는 이 검사와 길이 검사를 하지 않는다.
- 생성 시간: RTX 4060 Laptop 에서 문장 하나에 10–60초, 161자에 85초였다(0.6B, 전력 제한 상태). 40초를 넘기면 다시 만들지 않지만, 긴 글에서 잘라내기에 실패하면 UI 의 120초 한도(`TTS_VENDOR_TIMEOUT_SEC`)를 넘길 수 있다.

**알려진 한계** (0.6B, 청취자 1명이 이 워커의 출력을 들은 결과)

- 음색은 본인과 비슷하지만 억양이 외국인이 말하는 한국어처럼 들리거나, 흔한 기계 음성의 말투에 음색만 입힌 것처럼 들리는 출력이 있다.
- 받침이 다음 음절로 이어지는 발음이 틀릴 수 있다(`쏟아졌어요`가 [솓아졌어요]처럼 들림).
- `네.` 처리는 문장 끝을 위한 것이고 위의 두 가지는 고치지 않는다.

모델을 다른 폴더에 두려면 `.env`에 `QWEN3_TTS_MODEL_DIR=<폴더>`를 적는다. 버전을 올릴 때는 새 버전의 라이선스를 확인하고 `worker.py`의 `WEIGHTS`와 이 문서의 리비전을 함께 바꾼다.
