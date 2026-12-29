# 후보 워커: VoxCPM2 (미검증)

[다음에 실측할 후보](../../docs/backend-comparison.md#candidates)를 코어를 바꾸지 않고 시험하는 자리다.
**지금은 뼈대다.** 이미지에 패키지를 설치하고 코어와 HTTP 로 이어지는 데까지 있고, 합성은 연결하지 않았다.
합성을 요청하면 소리 대신 오류로 답한다. GPU 와 진짜 모델로는 돌려 보지 않았다.

| 파일 | 하는 일 |
| --- | --- |
| [`Dockerfile`](Dockerfile) | 공식 설치 명령과 공식 잠금 파일의 버전. 출처는 파일 맨 위에 있다. 가중치는 넣지 않는다 |
| [`worker.py`](worker.py) | 코어가 부르는 `/health`, `/capabilities`, `/synthesize`. 채울 곳은 `synthesize()` 와 `health()` 두 함수다 |

## 켜 보기

- **실행 환경**: Windows Native Nushell, NVIDIA GPU 를 쓸 수 있는 Docker Desktop 과 Compose v2
- **cwd**: 저장소 루트
- **사전 조건**: 빈 9891 포트, 이미지(약 14GB)와 모델을 둘 디스크 여유. GPU 메모리가 8GB 이면 기본 워커를 먼저 멈춘다(첫 줄)
- **성공 확인**: 로그의 주소를 열면 엔진이 하나 보이고, 상태 옆에 합성할 수 없는 이유가 나온다. 지금은 이것이 맞는 결과다

```nu
docker compose stop tts
docker compose --profile voxcpm2 up --build -d voxcpm2-ui
docker compose --profile voxcpm2 logs voxcpm2-ui
```

끄고 기본 워커로 돌아가기:

```nu
docker compose --profile voxcpm2 stop voxcpm2-ui voxcpm2
docker compose start tts
```

## 폴더

| 호스트 | 컨테이너 | 뜻 |
| --- | --- | --- |
| `data/` | `/app/data` | 녹음과 평가 음성. 읽기 전용 |
| `worker-data/voxcpm2/output/` | `/app/output` | 이 워커가 쓰는 유일한 곳 |
| `worker-data/voxcpm2/model/` 또는 `.env` 의 `VOXCPM2_MODEL_DIR` | `/app/model` | 직접 받아 둔 모델. 읽기 전용 |

워커는 인터넷에 닿지 않는 네트워크에만 붙어 있다. 모델을 저절로 내려받지도, 목소리를 밖으로 보내지도 못한다.

## 합성 연결하기

공식 README 에서 확인한 것만 적는다. 이 저장소에서 실행해 보지 않았다.

1. 모델을 받는다. 공식 안내는 `huggingface-cli download openbmb/VoxCPM2 --local-dir <폴더>` 다([출처](https://github.com/OpenBMB/VoxCPM/blob/300e4260b509066151d623dc9c0aa922cf82232b/docker/README.md?plain=1#L79)). 받기 전에 모델 카드의 라이선스를 확인한다.
2. `worker.py` 에서 모델을 한 번 불러 둔다: `VoxCPM.from_pretrained("/app/model", load_denoiser=False)`. 폴더 경로를 주면 내려받지 않는다([출처](https://github.com/OpenBMB/VoxCPM/blob/300e4260b509066151d623dc9c0aa922cf82232b/src/voxcpm/core.py#L35)).
3. `synthesize()` 에서 `model.generate(text=…, reference_wav_path=…)` 를 부른다. 결과는 실수 배열이므로 16-bit PCM WAV 로 바꿔 돌려준다. 샘플레이트는 `model.tts_model.sample_rate` 다([출처](https://github.com/OpenBMB/VoxCPM/blob/300e4260b509066151d623dc9c0aa922cf82232b/README.md?plain=1#L166)).
4. 모델을 다 올린 뒤에만 `health()` 가 `ok: true` 로 답하게 한다.
5. [새 엔진 워커 체크리스트](../../docs/architecture-boundaries.md#engine-worker)와 [Go/No-Go](../../docs/backend-comparison.md#실기-평가-절차와-gono-go)를 통과하는지 본다. 공식 수치로 추론에 GPU 메모리 약 8GB 가 필요해 8GB 장비에서는 모자랄 수 있다.
