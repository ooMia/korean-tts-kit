# korean-tts-kit

한국어 문장을 넣으면 **내 목소리로 읽은 음성**이 나오고, 그 품질을 같은 문장으로 다시 잴 수 있게 하는 프로젝트다.

**지금 상태(2026-12-25):** 대본 고르기, 녹음, 검사, 학습 목록 만들기, 평가표, 재학습과 카나리 배포까지의 도구와 테스트가 있다. GPU 없는 Linux에서 가짜 엔진과 합성 음성(eSpeak NG)으로 녹음부터 합성까지 돌려 봤고, **실제 GPU·사람 목소리 품질은 아직 확인하지 않았다**(확인 범위는 [`docs/docker.md`](docs/docker.md) 5절). 첫 할 일은 아래 1번이다.

## GPU 없이 클론 직후 먼저 보기 (독립 UI)

GPU·GPT-SoVITS·가중치 없이 9880 에서 독립 엔진 콘솔을 바로 연다. 독립 서버는 `TTS_BACKEND=mock`(기본)과 `http-vendor`를 지원한다. 공통 레지스트리는 `gpt-sovits`와 `all`도 지원한다.

Windows Native Nushell, cwd 저장소 루트, Python 3.10 이상과 빈 9880 포트가 필요하다. 브라우저에서 독립 엔진 콘솔이 열리면 성공이다.

```nu
python scripts/serve_standalone.py   # 또는 docker compose -f compose.standalone.yaml up --build -d
```

실행 환경·성공 확인 기준·외부 HTTP 벤더 계약·새 벤더 추가 체크리스트는 [`docs/standalone-ui.md`](docs/standalone-ui.md)에 있다. 기존 GPT-SoVITS 통합 모드(`compose.yaml` · `scripts/serve.py`)는 그대로다.

<a id="voice-export"></a>
## 비공개 음성 내보내기

Windows Native Nushell, cwd 저장소 루트, Python 3.10 이상. 녹음이 끝난 읽기 가능한 data 폴더와
저장소 밖의 비공개 출력 공간이 필요하다. 본인 또는 전달 동의를 받은 음성만 사용한다.

```nu
$env.TTS_DATA_DIR = ($env.PWD | path join data)
python scripts/export_voices_cli.py --dry-run
python scripts/export_voices_cli.py --format zip --max-mb 100 --out ($nu.home-path | path join voices.zip)
```

첫 명령으로 원본을 지정하고 미리보기에서 건수·바이트·SHA-256·누락·중복을 확인한다.
마지막 명령이 성공하면 새 ZIP 루트에 `voices_manifest.json`, `CODEX_HANDOFF.md`와 선택한 audio 파일이 생긴다.
기존 대상은 덮어쓰지 않는다. `--format dir`은 새 폴더에 풀어서 쓰고 `--format json`은 새 폴더에 문서 두 개만 쓴다.
입력 우선순위는 `--data-dir` → `TTS_DATA_DIR` → 저장소 data다. 모든 모드에서 선택한 원본 합계가 기본 100 MiB를 넘으면 중단한다.

- 기본은 recordings.jsonl의 승인 녹음(실패 제외)과 ref.current.json이 가리키는 현재 참조다.
  `--include-failed`는 거절·실패 녹음, `--all-refs`는 이전 ref_*.wav와 ref.wav,
  `--include-other`는 미등록 WAV/FLAC/OGG/MP3도 포함한다. 마지막 옵션은 평가·출력 외 사적 파일까지 담을 수 있다.
- `--include-text`를 지정해야 녹음 전사문과 참조의 같은 이름 .txt가 들어간다.
  원래 경로와 이름은 익명화한다. WAV는 PCM 헤더로 확인하고 압축 음원은 서명만 확인해 길이·주파수·채널은 null이다.
  중복 음원은 각각 기록한다. 인덱스 해시는 items를 Python json.dumps의 sort_keys=True, 구분자 쉼표·콜론,
  기본 ASCII 이스케이프로 직렬화한 바이트의 SHA-256이다.
- 링크·경로 탈출과 흔한 비밀값 패턴을 차단한다. 음성 내용과 모든 태그의 개인정보를 자동 판별할 수 없으므로
  전달 전 직접 확인한다. 원본과 내보낸 파일은 Git에 올리지 않는다. [비교 절차와 비용](docs/backend-comparison.md)을 참고한다.

## GPU 없이 동일한 30문장 비교하기

Windows Native Nushell, cwd 저장소 루트. Python 3.10 이상, 루프백 통신 권한, 위에서 만든
현재 참조 WAV 한 개가 있는 ZIP과 새 출력 폴더가 필요하다. ZIP 대신 dir 번들도 쓸 수 있다.

```nu
python scripts/benchmark_backends.py --bundle ($nu.home-path | path join voices.zip) --sentences pipeline/scripts/eval_sentences_ko.tsv --backends 'mock,http-vendor' --dry-run --out-dir data/benchmark
open data/benchmark/benchmark.json | get mode
```

두 경로가 각각 30/30이고 모드가 `stub-only`인지 확인한다. JSON과 Markdown은 data/benchmark에 남는다.
참조 해시와 문장으로 같은 시험음을 생성한다. 실제 화자 복제, GPU 성능, 상용 API 품질은 평가하지 않는다.
[이슈 #8 체크리스트와 비용 비교](docs/backend-comparison.md#issue-8)를 참고한다.

## 한 번에 쓰기

- **실행 환경**: Windows Native Nushell, Docker Desktop 과 Compose v2
- **cwd**: 저장소 루트
- **사전 조건**: Docker 에서 NVIDIA GPU 를 쓸 수 있고, `data/` 에 쓸 수 있고, 9880 포트가 비어 있다
- **성공 확인**: 로그에 `http://localhost:9880/#token=…` 이 나오고, 그 주소에서 화면이 열린다

녹음, 학습, 평가, 합성을 이미지 하나로 묶었다. GPU가 있는 PC에서 아래를 실행하고 출력에 나온 주소를 연다. 자세한 것은 [`docs/docker.md`](docs/docker.md)에 있다.

```nu
docker compose up --build -d
docker compose logs tts
```

GPU 없이 흐름만 보거나 다른 엔진을 시험하려면 [Compose profiles](docs/docker.md#profiles)를 쓴다. 엔진마다 이미지가 따로다.

연 주소에서 1. 참조 음성과 2. 평가 문장 30개·학습 문장을 녹음하고 → 2. 학습 시작 → 3. 듣고 승인 → 4. 말하기로 이어진다. 녹음 화면은 지금 읽을 문장을 녹음 버튼 위에 크게 보여 주고, 방금 녹음을 바로 들려주며, 저장하면 다음 문장으로 넘어간다(키보드 `Space` 녹음, `Enter` 저장하고 다음 문장). 처음에는 참조 음성만 녹음해도 4. 말하기에서 사전학습 모델(`base`) 소리를 들어 볼 수 있다.

상단의 **`간편 모드 | 심화 워크벤치`** 로 두 화면을 오간다. 간편 모드(`/`)는 위의 녹음→학습→승인→말하기 동선 그대로이고, 심화 워크벤치(`/workbench/`)에는 같은 `9880` 포트에서 4탭이 모두 열린다: **Engine Console**(엔진 헬스·JSON Schema 동적 옵션·프리셋·`/v1/synthesize` 미리듣기), **Voice Spec & QC**(화자 스펙·품질 게이트(11항목)·take 이력·데이터 스냅샷·`recordings.jsonl` 가져오기와 번들 게이트), **Training & Experiments**(`canary.json` 파라미터 읽기 전용·학습 시작/중지·실행 이력·로그, 말투 에포크 비교, 중간 체크포인트 미리듣기와 되감기), **Eval & Canary**(모델별 자동 게이트·회귀 지표·청취 요약·카나리 10→50→100·서빙 상태와 요청 통계, 탈락 원인을 가르는 1클릭 GPU 프로브). 말투 가중치는 에포크마다 남고 음색은 마지막만 남는다([설명](docs/canary-mlops.md#에포크-비교하고-되감기)). 두 화면 맨 위에는 지금 어느 단계인지와 다음에 할 일 하나가 나온다. ③·④ 탭의 **모델 프로필** 드롭다운에서 사전 학습 모델 `v2ProPlus`(기본) · `v5-turbo`(고속 Zero-Shot 권장) · `v5-dev`(연구용)와 모드(`Zero-Shot 추론` / `소수 데이터셋 파인튜닝`)를 고른다. `v5` 는 Zero-Shot 전용이라(업스트림 `e91506f` 에 v5 파인튜닝 코드가 없다) `v5-turbo`/`v5-dev` 를 고르면 `소수 데이터셋 파인튜닝` 옵션이 비활성화되고 `Zero-Shot 추론`으로 자동 전환되며 `Zero-Shot 전용 · 업스트림 파인튜닝 미지원` 배지가 뜬다. 소수 데이터셋 파인튜닝은 `v2ProPlus` 전용이다([레지스트리와 경로 안내](docs/canary-mlops.md#21-사전-학습-모델-프로필-v2proplus--v5-turbo--v5-dev)). 참조 음성과 대본 점검, 학습 설정, 작업 기록, 실험 비교는 `/lab/` 의 **통합 워크벤치** 한 화면에서 한다([설명](docs/docker.md#통합-워크벤치-lab)). 예전 선형 허브는 `/studio/legacy/`에서 deprecated 배너와 함께 열리며(`file://` 오프라인 번들 도구로는 그대로), 거기 넣은 `recordings.jsonl` 은 서버 번들로 가져온다.

<a id="first-run"></a>
### 음성을 넣은 뒤 첫 실행 3줄

위의 `docker compose up --build -d` 로 켠 뒤, 저장소 루트의 Nushell 에서 차례로 실행한다(PowerShell 도 같다). 음성은 화면에서 녹음하거나 [정해진 자리](docs/docker.md#ready-check)에 넣는다.

```nu
docker compose exec tts python scripts/ready_check.py
docker compose exec tts python scripts/intake.py
docker compose exec tts python scripts/retrain_job.py --pause-gateway
```

첫 줄이 `준비됐다`로 끝나면 다음 줄로 간다. 막히면 먼저 할 일 한 가지만 나온다(내부 파일까지 보려면 `--verbose`). 고치고 첫 줄을 다시 실행한다. 둘째·셋째 줄은 화면의 **학습 시작**과 같다. 음성을 넣기 전에도 첫 줄로 GPU·디스크·모델을 미리 볼 수 있다. 무엇을 실제로 확인했는지는 [확인 범위 표](docs/docker.md#ready-check-scope)에 있다.

## 다음 할 일

1. **기준선 듣기.** 통합 화면에서는 참조 음성을 녹음한 뒤 4. 말하기로 사전학습 모델(`base`)의 소리를 바로 들어 본다. 모델을 학습하지 않고 고정 문장 30개로 비교해 보려면 GPT-SoVITS를 켜고 [`pipeline/` 6.2절](pipeline/README.md#62-기준선--학습하기-전에-먼저-들어-본다)을 따른다.
2. **판단.** [판단표](pipeline/02-disentanglement-and-training.md#51-고정-문장으로-비교하기-eval_ttspy)로 다음 행동을 고른다. 충분하면 학습하지 않는다.
3. **숫자·영어 문장 듣기.** 합성 직전에 "12만"을 "십이만"으로 바꾼다([무엇을 바꾸고 무엇을 두는가](docs/architecture-boundaries.md#korean-reading)). 글자가 맞게 바뀌는 것만 확인했고 소리는 아직 듣지 않았다. 평가 문장 `n01`–`n05`, `e01`–`e05` 를 듣고 `check` 열과 맞는지 본다.
4. **녹음과 미세조정.** 음색이 부족할 때만 50문장을 녹음한다.
5. **주기적 재학습.** 미세조정한 모델이 기준선보다 나으면 [재학습과 카나리 배포](docs/canary-mlops.md)를 켠다. 자동 평가에서 탈락하면 다시 학습하기 전에 ④ Eval & Canary의 프로브(약 10초)로 기준 모델도 같은 문장을 못 읽는지 본다. 남겨 둔 체크포인트가 있으면 ③에서 들어 보고 되감는다.

## 구성

| 폴더 | 하는 일 |
| --- | --- |
| [`pipeline/`](pipeline/README.md) | 전체 흐름, 대본 고르기, 녹음 검사, 학습 목록, 평가. **여기부터 읽는다** |
| [`recorder/`](recorder/README.md) | 브라우저 녹음기와 불량 녹음 검사 |
| [`eval-ui/`](eval-ui/README.md) | 블라인드 튜링(2AFC)·MUSHRA 주관 평가 UI와 평가 세트 매니페스트 준비 스크립트 |
| [`studio/`](studio/README.md) | 선형 0→5 파이프라인 허브: 단일 HTML UI, 관계형 `pipeline_bundle.json` CLI, 경량 HTTP 브리지, 심화 워크벤치 4탭(`workbench.html`·`workbench.js`), 레거시 어댑터(`connect-legacy.js`)와 UI 상태(`ui-state.js`)·스키마(`schema/`) |
| [`engines/`](docs/architecture-boundaries.md) · [`controller/`](docs/architecture-boundaries.md) | 3계층 경계: 서드파티 TTS 래퍼(`engines/`), JSON Schema 동적 옵션 계약, 얇은 HTTP 컨트롤러(`controller/`). 통합 서버(`9880`)는 컨트롤러의 핵심 함수를 같은 프로세스에 임베드한다. 설계는 [`docs/architecture-boundaries.md`](docs/architecture-boundaries.md) |
| [`voice-spec/`](voice-spec/README.md) | 이미 있는 긴 녹음을 자르고 형식을 검사 |
| [`research/`](research/README.md) | 지금까지의 실험, 원자료, 결과와 재현 명령 |
| [`scripts/`](docs/canary-mlops.md) | 녹음이 쌓이면 다시 학습하고, 통과한 모델만 카나리로 내보내고, 한 줄로 되돌린다 |

통합 이미지를 쓰지 않고 Windows 11 + Docker Desktop으로 GPT-SoVITS(`GPT-SoVITS-CU128-Lite`)를 띄우는 처음부터의 순서는 [`pipeline/03-docker-windows-quickstart.md`](pipeline/03-docker-windows-quickstart.md)에 있다.

## 명령

아래 검증은 Windows Native Nushell, cwd 리포 루트, Python 3.10 이상에서 실행한다. 각 테스트의 OK 또는 재현 성공을 확인한다. 로컬 HTTP 테스트에 루프백 포트 권한이 필요하다.

```nu
python -m unittest discover -s pipeline/scripts -p "test_*.py"
python -m unittest discover -s recorder/scripts -p "test_*.py"
python voice-spec/scripts/test_tts_voice_spec.py
python research/replay.py
python -m unittest discover -s scripts -p "test_*.py"
python -m unittest discover -s engines -p "test_*.py"
```

세 번째는 `ffmpeg`, 두 번째와 다섯 번째의 일부는 Node.js가 필요하다. 네 번째는 인터넷 없이 되는 실험만 다시 돌린다. 다섯 번째는 가짜 엔진으로 실행한다. 여섯 번째(3계층 경계)는 표준 라이브러리만 있으면 된다. Windows에서 바로 돌려 보지는 않았다.

## 지킬 것

- **목소리와 전사문은 올리지 않는다.** 루트 `.gitignore` 가 음성 파일, `data/`, `raw/`, `dataset/`, 모델 가중치를 막는다. 비공개 리포여도 같다.
- 참조 음성은 본인 목소리나 동의받은 목소리만 쓴다.
- 새 수치를 문서에 적을 때는 `research/` 에 재현 명령을 함께 넣는다.

## 출처

`pipeline/`, `recorder/`, `voice-spec/` 은 공개 리포 [oomia-dev/TIL](https://github.com/oomia-dev/TIL) 의 PR [77](https://github.com/oomia-dev/TIL/pull/77), [78](https://github.com/oomia-dev/TIL/pull/78), [69](https://github.com/oomia-dev/TIL/pull/69) 에서 커밋 이력과 함께 옮겼다. TIL에는 어느 프로젝트에서나 다시 쓸 수 있는 부분만 두고, 이 PC의 사양과 VRAM, 엔진별 학습 설정, Colab·GCP 절차, 합성(`synth`), 실험 기록은 이 리포에만 둔다. 외부 자료의 라이선스는 [NOTICE.md](NOTICE.md)에 있다.
