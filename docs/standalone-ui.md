# 독립 UI — clone 직후 GPU·GPT-SoVITS·가중치 없이 9880 으로 연다

`korean-tts-kit` 를 클론한 직후, 외부 모델 백엔드 저장소(GPT-SoVITS 등)를 옆에 두지 않고도
9880 포트에서 **독립 엔진 콘솔**(`/`)과 엔진 API(`/api/engines` · `/v1/synthesize`)를 바로 연다.
엔진은 `TTS_BACKEND` 로 고른다.

아래는 공통 레지스트리 전체 목록이다. 독립 서버와 독립 이미지는 첫 두 행만 허용한다.

| `TTS_BACKEND` | 올라가는 엔진 | `engines/gpt_sovits/` import | 쓰는 곳 |
| --- | --- | --- | --- |
| `mock` (독립 서버 기본) | `MockEngine` (사인파·무음 WAV) | 안 함 | 클론 직후 UI·경계 시험 |
| `http-vendor` | `HttpVendorEngine` (외부 HTTP 벤더 1개) | 안 함 | 다른 TTS 벤더(FishSpeech·CosyVoice·OpenAI 호환 등) |
| `gpt-sovits` | `GPTSoVITSAdapter` | 함 | 기존 GPT-SoVITS api_v2.py 에 HTTP 로 붙기 |
| `all` (미설정 시 기본) | `mock` + `gpt_sovits` | 함 | 기존 동작 그대로(하위 호환) |

기존 GPT-SoVITS 통합 서버(`compose.yaml` · `Dockerfile` · `scripts/serve.py` · `scripts/tts_gateway.py`)는
그대로 남아 있고 이 독립 경로와 파일이 겹치지 않는다.

## 1. 실행 환경 · 사전 조건 (A-08)

- **실행 환경**: Linux / macOS / WSL2 **bash**, 또는 Windows 11 **PowerShell**. Docker 를 쓰면 Docker Desktop/Engine.
- **작업 디렉터리(`cwd`)**: `korean-tts-kit` 저장소 루트(클론한 폴더). 아래 모든 명령은 저장소 루트에서 실행한다.
- **사전 조건**:
  - `git` (저장소 받기)
  - **Python 3.10 이상** (표준 라이브러리만 쓴다. `pip install` 없음. 3.12 에서 검증)
  - GPU 없음 · GPT-SoVITS 없음 · 사전학습 가중치 없음 — 모두 필요 없다.
  - `http-vendor` 를 쓸 때만: 합성 계약(`/health` · `/capabilities` · `/synthesize`)을 말하는 외부 HTTP 서버 하나.

## 음성 내보내기와 평가

독립 콘솔은 녹음 목록을 만들지 않는다. 통합 Studio에서 녹음·참조를 저장한 뒤 호스트에서
[내보내기](../README.md#voice-export)를 실행한다. [비교 계획](backend-comparison.md)에 따라
현재 참조 해시를 대조한다. 번들은 HTTP 요청에 자동 첨부되지 않는다.

## 2. 로컬 Python 으로 바로 켜기 (mock)

클론 명령만 쓰기 가능한 상위 폴더에서 Git 읽기 권한으로 실행한다. 기존 체크아웃에서는 처음 두 줄을 생략한다.

### Linux / macOS / WSL2 bash

```bash
git clone https://github.com/ooMia/korean-tts-kit.git
cd korean-tts-kit
python3 scripts/serve_standalone.py
```

### Windows PowerShell

```powershell
git clone https://github.com/ooMia/korean-tts-kit.git
cd korean-tts-kit
python scripts/serve_standalone.py
```

`TTS_BACKEND` 를 비워 두면 독립 서버는 `mock` 으로 켜진다. 화면에 나오는 주소가 기본값이다:
`http://127.0.0.1:9880` (루프백 바인딩, 토큰 없음 — 이 PC 에서만 접근한다).

### 성공 확인 기준

서버를 켜 둔 채 같은 cwd의 새 셸에서 실행한다. curl 또는 PowerShell 웹 명령과 WAV 쓰기 권한이 필요하다.

1. 콘솔에 `korean-tts-kit 독립 UI: http://127.0.0.1:9880  (백엔드 mock, 엔진 mock)` 이 찍힌다.
2. 브라우저에서 `http://127.0.0.1:9880` 을 연다 → "연결됨: 엔진 1개 (mock)" · 엔진 헬스 **준비됨** · 동적 옵션 폼(파형·주파수·길이·고급 항목)이 보인다.
   → "합성해서 WAV 받기" 를 누르면 `받았다: …바이트 · audio/wav · 엔진 mock` 과 재생기가 나온다.
3. 아래 API 를 터미널에서 확인한다. 셋 다 기대한 값이어야 성공이다.

**bash**

```bash
curl -s http://127.0.0.1:9880/health
curl -s http://127.0.0.1:9880/api/engines
curl -sS -X POST http://127.0.0.1:9880/v1/synthesize \
  -H 'Content-Type: application/json' \
  -d '{"text":"안녕하세요. 독립 UI 시험 문장입니다.","engine":"mock"}' \
  -o standalone-check.wav -w '%{http_code} %{content_type} %{size_download}\n'
head -c 4 standalone-check.wav; echo
```

- `/health`(=`/healthz`) → `200`, `{"ok": true, "status": "ok", "mode": "standalone", "engines": {"mock": {"ok": true, …}}}`
- `/api/engines` → `200`, `"engines": [{"engine_id": "mock", "capabilities": {…}, "options_schema": {…}}]`
- `/v1/synthesize` → `200 audio/wav`, `size_download > 0`, 파일 앞 4바이트가 `RIFF`, 헤더 `X-TTS-Engine: mock`

**Windows PowerShell**

```powershell
(Invoke-RestMethod http://127.0.0.1:9880/health).status
(Invoke-RestMethod http://127.0.0.1:9880/api/engines).engines | Select-Object engine_id
$body = @{ text = "안녕하세요. 독립 UI 시험 문장입니다."; engine = "mock" } | ConvertTo-Json
Invoke-WebRequest -Uri http://127.0.0.1:9880/v1/synthesize -Method Post `
  -ContentType "application/json; charset=utf-8" -Body ([Text.Encoding]::UTF8.GetBytes($body)) -OutFile standalone-check.wav
(Get-Item standalone-check.wav).Length
```

토큰(`TTS_CONTROLLER_TOKEN`)을 걸었다면 API 요청에 `-H "Authorization: Bearer <토큰>"`(PowerShell: `-Headers @{ Authorization = "Bearer <토큰>" }`)을 붙이고,
브라우저는 `http://127.0.0.1:9880/#token=<토큰>` 으로 연다(토큰은 브라우저 저장소에만 남는다).

### 옵션

```bash
python3 scripts/serve_standalone.py --help
python3 scripts/serve_standalone.py --port 9881 --backend mock
python3 scripts/serve_standalone.py --dry-run        # 설정 확인만 하고 서버를 열지 않는다
```

| 플래그 · 환경 변수 | 기본값 | 뜻 |
| --- | --- | --- |
| `--host` | `127.0.0.1` | 바인딩 주소. 루프백 밖이면 `TTS_CONTROLLER_TOKEN` 이 필요하다(없으면 `data/standalone/token` 에 만들어 쓴다) |
| `--port` | `9880` | 포트(0이면 OS 가 고른다) |
| `--root` | 저장소 루트 | `data/` 가 있는 폴더(프리셋 `data/standalone/engine-presets.json`, 토큰 파일) |
| `--backend` | 환경 변수 `TTS_BACKEND`, 비면 `mock` | `mock` 또는 `http-vendor` |
| `TTS_CONTROLLER_TOKEN` | 비어 있음 | 있으면 `/api/*` · `/v1/synthesize` 에 `Authorization: Bearer` 를 요구한다 |

`serve_standalone.py` 는 `mock` · `http-vendor` 만 받는다. GPT-SoVITS 통합 서버는 기존 `scripts/serve.py` · `docker compose` 를 쓴다.

## 3. 외부 HTTP 벤더로 전환 (`TTS_BACKEND=http-vendor`)

### 환경 변수

| 변수 | 필수 | 뜻 |
| --- | --- | --- |
| `TTS_VENDOR_BASE_URL` | 예 | 벤더 주소. `http://` 또는 `https://`, 경로까지만(질의·조각·userinfo 금지) |
| `TTS_VENDOR_API_KEY` | 아니오 | 있으면 모든 요청에 `Authorization: Bearer <키>` 를 보낸다 |
| `TTS_VENDOR_ID` | 아니오 | 엔진 ID. 기본 `http-vendor` (`[A-Za-z0-9][A-Za-z0-9_-]{0,31}`) |
| `TTS_VENDOR_TIMEOUT_SEC` | 아니오 | 합성 한 번 제한 시간(초). 기본 `30` |

**bash**

```bash
TTS_BACKEND=http-vendor \
TTS_VENDOR_BASE_URL=http://127.0.0.1:8081 \
TTS_VENDOR_API_KEY="$TTS_VENDOR_API_KEY" \
python3 scripts/serve_standalone.py
```

**Windows PowerShell**

```powershell
$env:TTS_BACKEND = "http-vendor"
$env:TTS_VENDOR_BASE_URL = "http://127.0.0.1:8081"
$env:TTS_VENDOR_API_KEY = "<키>"
python scripts/serve_standalone.py
```

### 표준 중립 계약 (벤더 서버가 지키는 것)

| 요청 | 응답 | 없거나 실패하면 |
| --- | --- | --- |
| `GET {base}/health` | `200` JSON `{"ok": bool, "detail": "…"}` (평문 200 도 허용) | non-2xx · 연결 실패 → 엔진 헬스 `ok:false` (서버는 계속 산다) |
| `GET {base}/capabilities` | `200` JSON: `display_name`, `description`, `styles[]`, `default_style`, `inline_style_tags`, `max_text_length`, `options_schema` | 404 · 잘못된 JSON · 시간 초과 → **안전한 기본값**: `styles: []`, `default_style: null`, `max_text_length: 500`, `formats: ["wav"]`, `options_schema: {type: object, additionalProperties: true}` |
| `POST {base}/synthesize` | 본문 `{"text", "style", "options"}` → `200` **16-bit PCM WAV** 바이트 | 아래 오류 매핑 |

- `capabilities` 는 60초 캐시하고, 실패 결과는 5초만 캐시한다. UI 는 늘 `GET /api/engines` 가 준 스키마만 본다.
- `formats` 는 벤더가 무엇을 말하든 `["wav"]` 로 고정한다(이 어댑터는 WAV 만 돌려준다).
- `style` 이 `styles` 에 있으면 그 값만 허용하고, 비어 있으면 `default_style`(없으면 첫 style)을 쓴다.
  `styles` 가 비어 있으면 벤더의 기본 동작에 맡기고 아무 style 이나 보낸다.
- 벤더 `options_schema` 는 JSON Schema 부분집합(`type`, `properties`, `required`, `additionalProperties: false`, `default`, `enum`, `minimum`, `maximum`)일 때만 받고, 아니면 자유 통과 스키마로 되돌린다.

### 오류 매핑 (컨트롤러 HTTP 응답)

| 상황 | 어댑터 예외 | `POST /v1/synthesize` HTTP |
| --- | --- | --- |
| 빈 글 · `max_text_length` 초과 · 모르는 style · 스키마에 없는 option | `EngineInputError` (벤더 호출 전) | `400 invalid_request` |
| 벤더가 `400` · `413` · `422` | `EngineInputError` | `400 invalid_request` |
| 벤더가 `401` · `403` | `EngineUpstreamError("http")` | `502 engine_error` (키 설정을 확인하라는 메시지만, 키 값은 없음) |
| 벤더가 `404` · `429` · `5xx` · `3xx`(리다이렉트 미추적) | `EngineUpstreamError("http")` | `502 engine_error` |
| 시간 초과 | `EngineUpstreamError("timeout")` | `502 engine_error` |
| 연결 실패 | `EngineUpstreamError("unavailable")` | `502 engine_error` |
| 빈 응답 · WAV 아님 · 16-bit 아님 · 무음만 있음 | `EngineUpstreamError("audio")` | `502 engine_error` |

### 비밀값과 SSRF 가드

- `TTS_VENDOR_API_KEY` 는 `Authorization: Bearer` 헤더로만 나간다. **로그 · 오류 메시지 · `/health` · `/api/engines` 응답 ·
  예외 문자열**에 평문을 남기지 않는다(벤더가 오류 본문이나 capabilities 에 키를 되돌려 보내도 `***` 로 가린다).
- 주소는 **환경 변수(운영자)로만** 읽는다. 요청 본문·질의로 벤더 주소를 바꿀 수 없다(요청이 SSRF 통로가 되지 않는다).
- `http://`/`https://` 밖의 스킴, URL userinfo, `?질의`/`#조각` 을 거절한다.
- 클라우드 메타데이터 호스트(`metadata.google.internal` 등)와 링크 로컬·멀티캐스트·미지정 IP
  (`169.254.0.0/16`, `fe80::/10`, `::ffff:169.254.169.254`, `0.0.0.0`, `::`)를 거절한다. `127.0.0.1`·사설 대역은 로컬 벤더용으로 허용한다.
- HTTP 리다이렉트를 따라가지 않고(`_NoRedirect`), 시스템 프록시를 쓰지 않는다(`ProxyHandler({})`).
- DNS 이름으로 내부 주소를 가리키는 경우까지 막지는 않는다 — 벤더 주소는 운영자가 넣는 신뢰된 값이어야 한다.

## 4. 독립 Docker Compose (CPU-only)

Linux/WSL bash, cwd 저장소 루트. Docker Compose v2, 데몬 접근과 data 쓰기 권한, 빈 9880 포트가 필요하다.
로그의 주소로 콘솔을 열어 엔진 목록을 확인한다. 벤더 전환은 승인된 서버 정보와 새 .env.standalone 파일이 필요하다.

```bash
docker compose -f compose.standalone.yaml up --build -d
docker compose -f compose.standalone.yaml logs tts-standalone
```

- 이미지 `Dockerfile.standalone` = `python:3.12-slim` + 표준 라이브러리만. **GPU reservation 없음 · GPT-SoVITS 형제 경로 마운트 없음 ·
  `engines/gpt_sovits/` 를 이미지에 넣지 않음**. 볼륨은 `./data:/app/data` 하나뿐이다.
- 포트는 `127.0.0.1:9880:9880`. 컨테이너 안은 `0.0.0.0` 바인딩이라, `TTS_CONTROLLER_TOKEN` 이 없으면
  `data/standalone/token` 에 토큰을 만들어 쓰고 로그에 `토큰 포함 주소(http://…/#token=…)` 를 찍는다. 그 주소로 연다.
- 기본 백엔드는 `TTS_BACKEND=mock`. `http-vendor` 로 바꾸려면:

```bash
cp .env.standalone.example .env.standalone    # 값을 채운다(커밋하지 않는다)
docker compose -f compose.standalone.yaml --env-file .env.standalone up --build -d
```

컨테이너에서 호스트의 벤더 서버로 붙을 때는 `TTS_VENDOR_BASE_URL=http://host.docker.internal:<포트>` 를 쓴다
(`compose.standalone.yaml` 에 `host.docker.internal:host-gateway` 를 넣어 Linux Docker Engine 에서도 된다).

## 5. 향후 새 벤더 어댑터 추가 체크리스트 (5줄)

1. `engines/<벤더>.py`(또는 `engines/<벤더>/adapter.py`)에 `TtsEngine` 을 구현한다: `engine_id` · `capabilities()` · `options_schema()` · `health()` · `synthesize()`.
2. 비밀값은 환경 변수로만 읽고 로그 · 오류 · `health()` · `describe()` 응답에 평문을 쓰지 않는다.
3. `engines/registry.py` 의 `build_registry` `TTS_BACKEND` 분기에 추가하고, 다른 백엔드가 이 모듈을 import 하지 않게 그 분기 안에서만 import 한다.
4. `engines/test_<벤더>.py` 에 로컬 가짜 HTTP 서버로 정상 · 400/502 매핑 · 시간 초과 · 토큰 미노출 · 미임포트(subprocess) 테스트를 넣는다.
5. `controller/` · `studio/` 는 고치지 않고 `/api/engines` 스키마만으로 UI 가 동작하는지 확인하고, 계약이 다르면 이 문서의 표만 갱신한다.

## 6. 확인한 것과 확인하지 않은 것

- **확인(이 저장소 환경)**: `serve_standalone.py` 실제 기동 → `/health` · `/api/engines` · `/v1/synthesize`(mock WAV) · `/api/engines/presets` ·
  `TTS_BACKEND=mock|http-vendor` 에서 `engines.gpt_sovits` 미임포트, 로컬 가짜 HTTP 벤더로 `/health` · `/capabilities` · `/synthesize` ·
  인증 헤더 · 토큰 미노출 · 400/502 매핑. 전체 테스트 스위트(`scripts` · `engines` · `studio`).
- **확인하지 않음**: 실제 외부 TTS 벤더(FishSpeech·CosyVoice·OpenAI 호환 등) 서버에 붙인 합성, `docker build`·`docker compose -f compose.standalone.yaml up` 실기동
  (이 세션에는 Docker 가 없었다), Windows PowerShell 실기동.
