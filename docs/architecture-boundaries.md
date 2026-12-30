# 3계층 경계 — 서드파티 엔진 래퍼 · JSON Schema 동적 옵션 계약 · 얇은 컨트롤러

한국어 TTS 엔진은 바뀔 수 있다(GPT-SoVITS → Fun-CosyVoice3 등). 화면은 엔진을 모른 채로 옵션 폼을
그려야 하고, 엔진을 하나 더할 때 컨트롤러와 UI를 고치지 않아야 한다. 그래서 코드를 세 겹으로 나눈다.

```text
[브라우저 · studio/engine-console.html]
      │  GET  /api/engines   → license + capabilities + options_schema (동적 폼의 유일한 입력)
      │  POST /v1/synthesize {text, style, engine, options}  → audio/wav
      ▼
┌────────────────────────────────────────────────────────────────────┐
│ controller/  — 얇은 외부 웹 수신 (표준 라이브러리 http.server)          │
│   app.py            인증(선택 Bearer) · JSON 파싱 · 에러 매핑 400/404/502  │
│   schema_validator.py  JSON Schema 부분집합: 기본값 병합 + 검증          │
└────────────────────────────────────────────────────────────────────┘
      │  엔진 중립 요청: SynthesisRequest(text, style, options)
      ▼
┌────────────────────────────────────────────────────────────────────┐
│ engines/     — 서드파티 래퍼 경계                                       │
│   base.py TtsEngine 계약 · registry.py 등록·조회·메타 목록              │
│   mock.py MockEngine (사인파·무음 WAV)                                  │
│   gpt_sovits/adapter.py GPT-SoVITS api_v2.py HTTP 래퍼                  │
└────────────────────────────────────────────────────────────────────┘
      │  POST /tts  {ref_audio_path, prompt_text, text, ...}  (api_v2.py 전용)
      ▼
[GPT-SoVITS api_v2.py]        [MockEngine]
```

이 그림의 각 선이 곧 규칙이다.

## 1. 세 계층의 규칙

| 계층 | 파일 | 아는 것 | 모르는 것 |
| --- | --- | --- | --- |
| 수신(바깥) | [`controller/app.py`](../controller/app.py) | HTTP, 인증, JSON 오류 형식, `TtsEngine` 인터페이스 | `api_v2.py` 필드 이름, 엔진 옵션 이름 |
| 계약(가운데) | [`controller/schema_validator.py`](../controller/schema_validator.py) · `GET /api/engines` 의 JSON Schema | 표준 JSON Schema 부분집합, `description`·`x-group`·`x-advanced` 표시 주석 | 특정 엔진의 존재 |
| 엔진(안쪽) | [`engines/base.py`](../engines/base.py) · [`engines/registry.py`](../engines/registry.py) · [`engines/mock.py`](../engines/mock.py) · [`engines/gpt_sovits/adapter.py`](../engines/gpt_sovits/adapter.py) | 서드파티 프로토콜, 옵션 스키마, `style → 참조 음성` 매핑 | HTTP 수신, UI |

- **엔진 밖은 `api_v2.py` 를 모른다.** `controller/app.py` 와 `studio/engine-console.html` 에
  `ref_audio_path`, `prompt_text`, `text_split_method`, `temperature`, `top_k` 같은 이름이 없다.
  테스트 `ControllerBasicTests.test_boundaries_stay_isolated_from_api_v2_field_names` 와
  `StudioConsoleStaticTests.test_ui_does_not_know_engine_ids_or_api_v2_fields` 가 지킨다.
- **UI 는 엔진 코드를 모른다.** `GET /api/engines` 가 준 `capabilities` 와 `options_schema` 만 보고
  입력을 만든다. 엔진 드롭다운을 바꾸면 폼이 통째로 다시 그려진다.
  - `boolean` → 토글 체크박스
  - `enum` → 드롭다운
  - `number` · `integer` → 숫자 입력(최소·최대가 있으면 슬라이더와 함께)
  - `string` → 텍스트 입력
  - `description` →보조 문구와 `title` 툴팁
  - `x-group` → `<fieldset>` 묶음, `x-advanced: true` → 접힌 `<details>`
- **새 엔진 추가**는 `engines/<vendor>/adapter.py` 에 `TtsEngine` 구현을 넣고 `engines/registry.py` 에
  등록하기만 한다. `controller/` 와 UI 는 고치지 않는다.
- **옵션 계약**은 표준 JSON Schema 부분집합이다: `type`, `properties`, `required`,
  `additionalProperties: false`, `default`, `enum`, `minimum`, `maximum`. `controller/schema_validator.py`
  가 기본값을 채워 정규화하고, 맞지 않으면 모든 오류를 모아 `ValidationError` 를 낸다. 외부
  `jsonschema` 패키지를 쓰지 않는다. 모르는 옵션은 400 으로 거절한다.
- **`style` 은 중립 필드다.** 감정·화자·말투를 엔진마다 다른 이름으로 노출하지 않고 `style` 하나로
  추상화한다. GPT-SoVITS 어댑터는 `style` 을 `refs/{style}.wav` + `refs/{style}.txt` 로 푼다.

### 1.1 HTTP 계약

[아바타 연동 계약](avatar-integration-contract.md)은 BFF 인증, SBOM 검토와 제어 채널 분리를 설명한다.
어댑터의 `TtsEngine.license`는 불변 `EngineLicense`이며 상업 이용 기본값은 unknown이다.
`TTS_COMMERCIAL_ONLY=true`이면 컨트롤러는 엔진 선택 직후, 옵션 조회와 합성 전에 allow 여부를 확인한다.
카탈로그는 승인 여부와 관계없이 메타를 반환한다.

| 메서드·경로 | 인증 | 하는 일 |
| --- | --- | --- |
| `GET /healthz` | 없음 | 컨트롤러와 등록 엔진 상태. 서버가 살아 있으면 200, 엔진 하나라도 `ok=false` 이면 `status: "degraded"` |
| `GET /api/engines` | Bearer(토큰이 있을 때만) | `{default_engine, engines: [{engine_id, license, capabilities, options_schema}]}` |
| `POST /v1/synthesize` | Bearer(토큰이 있을 때만) | `{"text","style","engine","options"}` → `200 audio/wav` |

- 요청 본문의 허용 항목은 `text`, `style`, `engine`, `options` 뿐이다. `temperature` 같은 옵션을
  본문 위에 인라인으로 얹으면 400 `unknown_field` 로 거절한다.
- 오류 본문은 모두 `{"error": {"code", "message", "details"}}` JSON 이다.

| 상황 | HTTP | code |
| --- | --- | --- |
| 잘못된 JSON · 필수 항목 누락 · 모르는 옵션 · 범위 밖 옵션 · 인라인 감정 태그 · 모르는 style | 400 | `invalid_json` · `invalid_body` · `invalid_text` · `unknown_field` · `invalid_request` |
| 토큰 불일치 | 401 | `unauthorized` (`WWW-Authenticate: Bearer`) |
| 상업 모드에서 미승인 엔진 | 403 | `commercial_use_denied` |
| 모르는 엔진 · 없는 경로 | 404 | `engine_not_found` · `not_found` |
| 메서드 불일치 | 405 | `method_not_allowed` |
| 본문이 512KB 초과 | 413 | `payload_too_large` |
| 엔진 연결 실패 · 시간 초과 · 업스트림 거절 · 빈 소리/무음 | 502 | `engine_error` (`details: ["kind=..."]`) |

- **인증은 선택이다.** 환경변수 `TTS_CONTROLLER_TOKEN` 이 비어 있지 않을 때만 `Authorization: Bearer`
  를 검사한다. 비어 있으면 루프백(`127.0.0.1`, `localhost`) 바인딩만 허용하고 경고를 낸다.
  루프백이 아닌 주소에 바인딩하려면 토큰이 없을 때 컨트롤러가 시작을 거부한다.
- **CORS**는 `http://localhost:*` · `http://127.0.0.1:*` 오리진만 그대로 되돌려 주며 `*` 를 쓰지
  않는다. 정적 파일을 제공하지 않는다.

### 1.2 기존 `scripts/engine.py` · `scripts/tts_gateway.py` 와의 관계

기존 코드는 그대로 둔다. 서로 역할이 다르고 겹치지 않는다.

| 기존 | 역할 | 새 어댑터와의 관계 |
| --- | --- | --- |
| [`scripts/engine.py`](../scripts/engine.py) | `api_v2.py` 프로세스를 켜고, 가중치를 바꾸고, GPU 잠금을 잡고, 실패한 응답(1초 무음 200 등)을 걸러 내는 **관리자** | 어댑터는 **이미 켜진** `api_v2.py` 에 HTTP 로만 붙는다. 프로세스 관리·GPU 잠금은 하지 않는다 |
| [`scripts/tts_gateway.py`](../scripts/tts_gateway.py) | prod·카나리 분기, 고정 참조 음성, OpenAI 형식 `/v1/audio/speech` · `/tts` · `/jobs` | 어댑터 기본 주소(`http://127.0.0.1:9880`)는 [03 빠른 시작](../pipeline/03-docker-windows-quickstart.md)의 `api_v2.py -p 9880` 과 같다. 게이트웨이는 고정 참조 음성과 카나리용으로 그대로 쓴다 |

- 호환 경로: `engines/gpt_sovits/adapter.py` 는 `/tts` 에 `ref_audio_path`·`prompt_text` 를 포함해
  보낸다. 이는 `api_v2.py` 의 계약이며, 게이트웨이의 `/tts`(고정 참조 음성, `text`·`media_type`·
  `speed_factor` 만 허용)와는 다른 진입점이다. 어댑터 기본 주소(`http://127.0.0.1:9880`)는 게이트웨이
  포트와 겹치므로, 단독 컨트롤러(8000)를 따로 띄울 때만 쓴다.
- 기존 `scripts/` 테스트·`pipeline/`·`recorder/`·`eval-ui/`·`studio/` 테스트는 이 변경 뒤에도
  전부 다시 돌려 회귀 0건을 확인한다.

### 1.3 9880 통합 서버 — 컨트롤러 핵심 임베드와 `GatewayGSVEngine`

통합 서버(`scripts/tts_gateway.py --studio`)는 **혼자만 포트를 연다.** `controller/app.py` 의 HTTP
껍데기를 걮어낸 핵심(`core_get` · `core_post` · `synthesize`)을 같은 프로세스 안에서 불러
`/api/engines` · `/api/engines/health` · `/v1/synthesize` 를 연다(같은 Bearer 토큰· 같은 루프백/프록시 가드).

- **`engines/gpt_sovits/gateway_adapter.py` 의 `GatewayGSVEngine`** 이 `gpt_sovits` 엔진을 맡는다.
  HTTP 대신 게이트웨이가 준 `callable(text, style, options) -> wav` 를 부르고, 게이트웨이가
  `Engine.ensure(weights)` · 엔진 잠금 · GPU 잠금 · pause 규칙을 그대로 적용한다. 그래서 별도
  리스너·별도 토큰·추가 GPU 사용이 없다. `capabilities` · `options_schema` 는 `GSVEngineBase`
  공유로 `GPTSoVITSAdapter` 와 하나다.
- **참조 음성은 한 곳(`data/eval/ref.wav` + `ref.txt`)·기본 `style="ref"`** 다. `scripts/engine.py`
  의 `reference()` 와 `build_registry(refs_dir=data/eval, default_style="ref")` · 임베드 컨트롤러가
  같은 자리를 본다.
- **`api_v2.py` payload 를 만드는 곳은 `adapter.build_payload` 하나뿐**이다. `scripts/engine.py` 의
  `Engine.speak` 도 이 함수를 쓴다(필드 이름은 `engines/gpt_sovits/adapter.py` 밖에 없다).
- 단독 `controller/app.py`(기본 8000)는 테스트·개발용 CLI로 남는다. 같은 핵심 함수를 HTTP 로 감싼다.
- 상태 코드 계약: `409 reference_missing`(참조 음성 없음) · `503 engine_paused`+`Retry-After`
  (학습·평가로 쉼) · 그 밖엔 단독 컨트롤러와 같다(400/401/403/404/405/413/502).

## 2. 감정·스타일 제어 — 왜 `style` 중립 필드인가

1. **GPT-SoVITS `api_v2.py` 의 `/tts` 요청에는 감정·스타일 파라미터가 없다.** 문서화된 필드는
   `text`, `text_lang`, `ref_audio_path`, `prompt_text`, `prompt_lang`, `top_k`, `top_p`,
   `temperature`, `text_split_method`, `speed_factor`, `seed`, `parallel_infer`,
   `repetition_penalty`, `streaming_mode`, `media_type` 등이다.
2. **인라인 감정 태그는 기본 지원하지 않는다.** `[반갑게]` 같은 대괄호 태그는 감정 지시로 해석되지
   않고 글자 그대로 읽힌다. 그래서 어댑터는 대괄호로 감싼 글자 태그(`[반갑게]`, `[happy]`)를
   `EngineInputError`(400)로 거절하고 `style` 필드를 쓰라고 알린다. 숫자 인용 `[1]` 은 통과시킨다.
3. **감정·말투·음색은 3–10초 참조 음성에서 전사된다.** `api_v2.py` 는 `ref_audio_path` 의 음성과
   `prompt_text` 대본을 조건으로 합성한다. 즉 새 스타일은 새 파라미터가 아니라 **새 참조 음성 쌍**이다.
4. 그래서 이 프로젝트의 외부 계약은 엔진 중립 `style` 하나를 두고, GPT-SoVITS 어댑터가
   `data/eval/<style>.wav` + `<style>.txt` 로 매핑한다(기본 스타일 `ref`).

가능한 `style` 은 `capabilities.styles` 로 UI 에 그대로 전달된다. 새 스타일을 추가할 때는
`data/eval/` 에 아래 두 파일을 놓기만 하면 되고 코드는 고치지 않는다.

```text
data/eval/
├─ ref.wav       ← 기본 스타일. 3–10초 16-bit PCM WAV (본인 목소리 또는 동의받은 목소리)
├─ ref.txt       ← 그 음성에서 실제로 말한 문장 (UTF-8). 통합 화면의 참조 음성 녹음이 여기에 쓴다
└─ bright.wav    ← 추가 스타일을 쓴다면 같은 규칙으로
   bright.txt
```

어댑터가 참조 음성을 거절하는 조건:

- `style` 이름이 `^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$` 가 아니면 거절(경로 순회 `../` 차단)
- `<style>.wav` · `<style>.txt` 가 없으면 거절
- WAV 길이가 3–10초가 아니면 거절(벗어나면 GPT-SoVITS 가 합성 자체를 거절한다)
- 16-bit PCM 이 아니거나 WAV 로 읽을 수 없으면 거절
- 대본 `.txt` 가 비어 있으면 거절

참조 음성과 전사문은 음성 데이터이므로 리포에 올리지 않는다(루트 `.gitignore` 가 `data/`, `*.wav` 를
막는다).

<a id="korean-reading"></a>
## 2.1 숫자와 영어 — 엔진에 보내기 직전에 한글로 바꾼다

엔진마다 숫자를 다르게, 때로는 틀리게 읽는다([E07, E08](../research/README.md)). 그래서 [`engines/korean_reading.py`](../engines/korean_reading.py)
가 "12만 8천 원"을 "십이만 팔천 원"으로 바꾼 글을 보낸다. 표준 라이브러리만 쓰고 어떤 엔진인지 모른다.

| 글이 나가는 자리 | 거치는 것 |
| --- | --- |
| `build_payload` ([`gpt_sovits/adapter.py`](../engines/gpt_sovits/adapter.py)) | 화면의 말하기, `/tts`, `/v1/audio/speech`, `/jobs`, `/v1/synthesize`, 자동 평가, 에포크 비교, GPU 프로브 |
| `HttpVendorEngine.synthesize` ([`http_vendor.py`](../engines/http_vendor.py)) | 외부 벤더와 엔진 워커 |
| `eval_tts.py synth` ([`eval_tts.py`](../pipeline/scripts/eval_tts.py)) | `api_v2.py` 에 직접 보내는 기준선 합성 |

| 바꾼다 | 확신이 없어 그대로 둔다 |
| --- | --- |
| 정수, 소수, `12만 8천`, 연월일, 시각(`오후 3:15`), 전화번호, 버전(`2.0.1`), `3~5개` | 뜻에 따라 다른 `3번`, `20대`, `3:15`, `1/2`, `3-5`. 앞뒤에 단서가 있으면 바꾼다(`3번 반복` → 세 번, `3번 버튼` → 삼 번) |
| 단위가 붙은 수: `5개` → 다섯 개, `15시` → 십오 시, `50%`, `5kg`, `$5` | 모르는 단위가 붙은 100 미만의 수(`3도시`), 앞에 0 이 붙은 수, 번호일 수 있는 긴 수 |
| 대문자 약어(`GPU`, `B등급`)와 표에 있는 낱말(`Python`, `iPhone`) | 모르는 영어, 영어 문장, `MP3`·`5G` 처럼 섞인 이름, 주소와 파일 이름 |

- **그대로 둔 글은 이전처럼 엔진이 읽는다.** 거절하거나 지우지 않는다. 추측해서 틀리게 바꾸면 화면의 글과 다른 말이 소리로 나가기 때문이다.
  원하는 읽기가 있으면 글에 한글로 적는다.
- 틀릴 수 있는 추측 하나는 받아들인다. `3분` 은 늘 시간으로 보고 "삼 분"으로 읽는다. 사람을 셀 때는 "세 분"이라고 적는다.
- 참조 음성의 대본은 바꾸지 않는다. 이미 녹음한 말을 적은 것이라 추측이 녹음과 어긋날 수 있다.
- 학습 대본은 원래 한글로 풀어 적는다(`prepare_prompts.py` 가 숫자나 로마자가 든 문장을 뺀다). 이제 합성도 같은 표기를 쓴다.
- 평가는 `eval_sentences_ko.tsv` 의 `text` 열을 보내고 `reading` 열은 채점에만 쓴다. 변환기가 틀리면 평가에서도 틀린 채로 드러난다.
- 자동 평가는 두 모델을 매번 새로 합성하므로 비교 조건은 같다. 변환기를 넣기 전에 끝난 평가의 점수와는 바로 비교하지 않는다.

GPU 없이 어떻게 바뀌는지 볼 수 있다. 낱말이나 단위는 이 파일 위쪽의 표에 더하고 `engines/test_korean_reading.py` 에 사례를 적는다.

```nu
python engines/korean_reading.py "사과 5개는 12만 8천 원"
```

## 3. `CU128-Lite` 평가 — 이미지 크기와 선택

[Docker Hub `xxxxrt666/gpt-sovits` 태그 목록](https://hub.docker.com/r/xxxxrt666/gpt-sovits/tags)을
2026-12-23 확인한 값이다(linux/amd64, 압축 레이어 합계).

| 태그 | 크기(amd64) | 비고 |
| --- | --- | --- |
| `latest-cu128` (Full) | 14.34 GB | ASR·UVR5 모델 포함 |
| `latest-cu128-lite` | 10.19 GB | ASR·UVR5 모델만 빼고 나머지는 같음. **약 4.15 GB(≈29%) 절감**. 현재 [03 빠른 시작](../pipeline/03-docker-windows-quickstart.md)이 쓰는 이미지 |
| `latest` (태그 접미사 없음) | 9.82 GB | `latest-cu126-lite` 와 같은 digest(`b7d0b68c870d`) — **CU126-Lite** 이므로 주의 |
| `latest-cu126` | 13.98 GB | CUDA 12.6 Full |
| `latest-cu126-lite` | 9.82 GB | CUDA 12.6 Lite |

- **태그 없는 `latest` 는 `CU126-Lite` 다.** Ada(RTX 4060 Laptop)처럼 CUDA 12.8 이 필요한 PC에서
  `latest` 를 받으면 CU128 이 아니다. 항상 `-cu128` 이 붙은 태그를 쓴다.
- **이 프로젝트 기준으로는 Lite 를 권장한다.** 녹음은 `recorder/recorder/index.html` 로 3–10초 참조
  음성을 직접 만들고, 받아쓰기(ASR)는 Windows 쪽 `pipeline/scripts/eval_tts.py transcribe`
  (`faster-whisper`)에서, 노이즈 제거(UVR5)는 선택 단계(0-1)에서만 쓰기 때문에 컨테이너 안 ASR·UVR5
  모델이 필요 없다. 자체 UI 와 직접 녹음 기준으로는 14.34 GB 대신 10.19 GB 를 받는 편이 낫다.
- 적용 방법은 둘 중 하나다.
  1. GPT-SoVITS 폴더에서 업스트림 compose 의 서비스 이름을 쓴다: `docker compose up -d GPT-SoVITS-CU128-Lite`
     (컨테이너 이름이 달라지므로 `docker exec` 이름을 맞춘다).
  2. 기존 서비스 이름과 명령을 유지하려면 `docker-compose.yaml` 의 `GPT-SoVITS-CU128` 서비스
     `image:` 만 `xxxxrt666/gpt-sovits:latest-cu128-lite` 로 바꾼다.
- WebUI·`api_v2.py`·가중치 경로는 Full 과 같다. 다만 이미지에서 ASR·UVR5 모델을 빼므로 컨테이너 안에서
  UVR5·ASR 탭을 직접 쓸 계획이면 Full 이 필요하다. **이 PR에서는 실제로 이미지를 바꿔 받아 보거나
  용량 절감을 재지는 않았다**(Docker Hub 메타데이터 기준).

## 4. GPU 가 없을 때 서빙 대안

컨트롤러와 어댑터는 HTTP 경계만 보므로, `api_v2.py` (또는 compatible `/tts`)가 어디서 돌든
`--gpt-sovits-url` 만 바꾸면 된다. 컨트롤러·UI 코드는 바뀌지 않는다.

Windows Native Nushell, cwd 저장소 루트. Python 3.10 이상, 빈 8000 포트, 9880에서 실행 중인
호환 API와 양쪽에서 읽을 수 있는 data/refs가 필요하다. 시작 후 8000의 /healthz에서 엔진 상태를 확인한다.

```nu
python -m controller.app --host 127.0.0.1 --port 8000 --gpt-sovits-url http://127.0.0.1:9880 --refs-dir data/refs
```

합성 제한 시간은 기본 60초다. `--gpt-sovits-timeout <초>` 나 환경 변수 `TTS_GPT_SOVITS_TIMEOUT_SEC` 로 바꾸며, 둘 다 있으면 CLI 옵션을 쓴다.

| 상황 | 구성 | 주의 |
| --- | --- | --- |
| 로컬 GPU PC (RTX 4060 8GB) | 그대로 로컬에서 서빙 | 가장 단순. `scripts/engine.py`·`tts_gateway.py` 와 같은 GPU 를 나눠 쓴다 |
| 로컬 GPU PC + Cloudflare Named Tunnel | PC 에서 `cloudflared` 로 나가는 연결만 연다. 라우터 포트 포워딩 없음 | 공개 호스트 이름에는 Cloudflare Access(허용 이메일·서비스 토큰)를 걸고, 컨트롤러에는 `TTS_CONTROLLER_TOKEN` 을 둔다. 토큰만으로 공개하지 않는다 |
| 로컬 GPU PC + Tailscale | 사설 tailnet 안에서만 접근. `tailscale serve` 또는 tailnet 주소에 바인딩 | 루프백이 아닌 주소에 바인딩하면 컨트롤러가 `TTS_CONTROLLER_TOKEN` 을 요구한다 |
| 원격 GPU (Modal / GCP Spot GPU 등) | 그쪽에 `api_v2.py` 또는 `/tts` 호환 서버를 띄우고 `--gpt-sovits-url https://<원격>/…` 로 교체 | `ref_audio_path` 는 **서버 쪽 파일 시스템 경로**다. 호스트와 컨테이너 경로가 다른 [03 빠른 시작](../pipeline/03-docker-windows-quickstart.md) 5절 제약과 같다. 콜드 스타트·Spot 회수·시간당 비용을 따로 잰다 |

- 컨트롤러는 요청마다 엔진 URL 을 바꾸지 않는다. 원격으로 옮길 때는 컨트롤러를 어댑터 설정과 함께
  다시 띄운다(사용자 입력으로 URL 을 바꾸면 SSRF 경로가 된다).
- 이 세션에서는 Cloudflare Named Tunnel·Tailscale·Modal·GCP 경로를 실제로 구성하거나 측정하지 않았다.

## 독립 실행과 비교 경계

공통 레지스트리의 all은 mock과 gpt_sovits 조합이다. 독립 서버에서는 mock 또는 http-vendor만
선택하며 두 경로 모두 GPT 모듈을 가져오지 않는다. [비교 계획](backend-comparison.md)의
로컬·관리형 후보는 같은 HTTP 계약을 시험한다. 참조 등록은 각 래퍼의 책임이다.
`scripts/export_voices_cli.py`는 studio_api의 저장 형식만 읽는다. 서버 상태나
build_dataset_manifest의 학습 분할·절대 경로 생성을 호출하지 않으며 품질 판정을 다시 계산하지 않는다.

<a id="training-backend"></a>
## 학습과 점검의 경계

추론과 같은 방식으로 학습도 계약 뒤에 둔다. `scripts/ready_check.py` 와 `scripts/retrain_job.py` 는 고른 백엔드의
계약만 부르고, 어떤 엔진인지 모른다.

| 파일 | 하는 일 |
| --- | --- |
| [`engines/training_base.py`](../engines/training_base.py) | 계약 `TrainingBackend` 와 결과 형식(`Check`, `Problem`, `TrainingPlan`), 시험용·외부 서비스용 백엔드 |
| [`engines/gpt_sovits/training.py`](../engines/gpt_sovits/training.py) | 내부 기본 어댑터. 학습 순서, 폴더 구조, 가중치 파일, 설치 점검 |
| [`engines/registry.py`](../engines/registry.py) | `build_training_backend()` 가 `TTS_BACKEND` 로 하나를 고르고 그 어댑터만 불러온다 |

| 계약 | 뜻 |
| --- | --- |
| `check_env(project)` | 이 자리에서 학습할 수 있는지 고치는 순서대로 본다. 바꾸거나 내려받지 않는다 |
| `problems(request)` | 시작하기 전에 갖춰야 하는데 없는 것 |
| `dry_run(request)` | 실행하지 않고 순서만 돌려준다 |
| `prepare_command()` | 코드, 모델, 의존성을 준비하는 명령 한 줄 |
| `train(request)` | 학습하고 시험 합성까지 되면 staging 으로 등록한다 |

| `TTS_BACKEND` | 학습과 점검 |
| --- | --- |
| 비움, `default`, `all` | 내부 기본 어댑터 |
| `mock` | GPU 와 모델 없이 흐름만 본다. 점검은 '준비됐다'고 하지 않고, 학습은 거절한다 |
| `http-vendor` | 외부 서비스라 이 PC 에서 학습할 수 없다고 알린다 |

- **사용자에게 보이는 글에는 엔진 이름과 내부 경로가 없다.** 없는 것이 있으면 준비 명령을 알려 준다. 내부 파일과 어댑터
  이름은 `--verbose` 에서만 `[내부]` 로 시작하는 줄이나 JSON 의 `internal`·`adapter` 에 나온다.
- 학습기가 스스로 찍은 오류에서는 이름과 경로만 빼고 원인은 남긴다. 원문은 `data/runs/<model_id>/job.log` 에 있다.
- `--model-profile` 은 `standard`·`fast`·`research` 로 안내한다. 예전 값(`v2ProPlus`·`v5-turbo`·`v5-dev`)도 계속 받고,
  저장되는 기록과 API 에는 예전 값이 그대로 남는다. 웹 화면은 아직 예전 값을 보여 준다.
- 새 학습 엔진은 `engines/<이름>/training.py` 에 계약을 구현하고 `build_training_backend()` 에 등록한다. 두 명령은 고치지 않는다.
- 자동 평가(`gate_check.py`)와 서빙은 아직 내부 기본 엔진의 가중치 형식(파일 두 개)을 쓴다. 자세한 자리는
  [두 파일 가중치 제약](#two-file-weights)에 있다.

[`scripts/test_training_boundary.py`](../scripts/test_training_boundary.py) 가 도움말, 성공, 실패의 출력을 실제로 모아
엔진 이름이 나오면 실패한다.

<a id="engine-worker"></a>
## 엔진 워커의 경계 — 코어 하나, 엔진마다 이미지 하나

```text
[코어 · Dockerfile.standalone]  엔진 의존성 0개
      │  HTTP  GET /health · GET /capabilities · POST /synthesize
      ▼
[엔진 워커 · engines/<엔진>/Dockerfile]  의존성, 모델, GPU 는 모두 이쪽
      │  폴더  data/ 읽기 전용 · worker-data/<엔진>/ 에만 쓰기
```

- 코어와 워커 사이에는 HTTP(합성)와 폴더·명령(학습)만 있다. 서로의 파이썬 코드를 부르지 않는다.
- 코어는 `TTS_BACKEND=http-vendor` 와 `TTS_VENDOR_BASE_URL` 로 워커를 가리킨다. 새 엔진의 이름은 `compose.yaml` 에만 나온다.
- **기본 워커(`tts`)는 예외다.** 녹음, 학습, 평가, 서빙 화면까지 한 이미지에 있고 9880 을 직접 연다. 위 HTTP 계약의
  워커가 아니다. `compose.yaml` 의 `tts` 는 다른 워커에 붙도록 설정하지 않았고, 후보는 옆에 따로 켠 코어로 시험한다.

### 새 엔진 워커 체크리스트

**합성만 시험할 때** (코어를 고치지 않는다)

- [ ] `engines/<엔진>/Dockerfile` 하나에 의존성을 모두 넣는다. 가중치는 넣지 않고 빌드나 시작 때 내려받지 않는다
- [ ] `GET /health` 가 2초 안에 `200` 과 `{"ok": bool, "detail": "…"}` 로 답한다. 모델을 다 올려 합성할 수 있을 때만 `ok: true` 다.
      `ok` 를 빼면 코어는 200 만 보고 준비됐다고 여기므로 반드시 넣는다
- [ ] `GET /capabilities` 가 5초 안에 JSON 으로 답한다. 없으면 코어가 안전한 기본값(500자, 옵션 검사 없음)을 쓴다
- [ ] `POST /synthesize` 가 `{"text", "style", "options"}` 를 받아(`text` 의 숫자와 영어는 코어가 [한글로 바꿔](#korean-reading) 보낸다) **16-bit PCM WAV** 를 돌려준다. 빈 소리, 무음, 64MB 초과는 코어가 거절한다
- [ ] 입력이 잘못되면 400·413·422, 엔진이 실패하면 5xx 로 답한다. 실패를 소리로 꾸미지 않는다
- [ ] `TTS_VENDOR_TIMEOUT_SEC` 안에 답한다(코어 기본 30초, 후보 프로필은 120초)
- [ ] `compose.yaml` 에 프로필 하나로 워커와 코어를 더한다. 9880 이 아닌 빈 포트, `data/` 읽기 전용, 출력은 `worker-data/<엔진>/`,
      워커는 `internal` 네트워크에만 붙인다. 본보기는 `voxcpm2`, 합성까지 이어진 본보기는 `qwen3-tts` 다
- [ ] 사용자에게 보이는 글(`detail`, `display_name`, 오류)에 엔진 이름을 넣지 않는다
- [ ] [`engines/test_engine_workers.py`](../engines/test_engine_workers.py) 의 `PROFILES` 에 새 프로필을 더하고 통과시킨다

HTTP 응답과 오류를 코어가 어떻게 바꾸는지는 [표준 중립 계약](standalone-ui.md#표준-중립-계약-벤더-서버가-지키는-것)에 있다.

**학습까지 맡길 때** (위에 더해)

- [ ] `engines/<엔진>/training.py` 에 [학습 계약](#training-backend) `check_env`·`problems`·`dry_run`·`train` 을 구현하고 `build_training_backend()` 에 등록한다
- [ ] 입력은 승인된 스냅샷 폴더(`TrainingRequest.snapshot`)와 번들만 쓴다
- [ ] 결과를 등록하려면 아래 제약을 먼저 푼다

<a id="two-file-weights"></a>
### 두 파일 가중치 제약

모델 등록과 그 뒤의 평가·서빙은 **가중치가 정확히 두 파일**(`gpt.ckpt`, `sovits.pth`)이라고 정해 두었다. 파일이 하나이거나
폴더째인 엔진은 합성은 시험할 수 있어도 등록, 자동 평가, 카나리, 승격, 되돌리기는 쓸 수 없다. 묶여 있는 자리는 여기다.

| 자리 | 묶인 것 |
| --- | --- |
| [`models/manifest.schema.json`](../models/manifest.schema.json) | `weights_sha256` 이 `gpt`·`sovits` 두 값을 요구하고 다른 값을 막는다 |
| [`scripts/registry.py`](../scripts/registry.py) | `WEIGHTS`, `Project.weights()`, `register(gpt, sovits)`, `verify_weights()` |
| [`scripts/promote.py`](../scripts/promote.py) | `register` 가 `--style-weights` 와 `--voice-weights` 를 한 쌍으로 받는다 |
| [`scripts/engine.py`](../scripts/engine.py) · [`scripts/tts_gateway.py`](../scripts/tts_gateway.py) · [`scripts/gate_check.py`](../scripts/gate_check.py) | 두 파일을 기본 엔진의 서버에 차례로 올려 합성한다 |

풀 때는 매니페스트가 파일 이름과 SHA-256 의 목록을 담게 넓히고, 이미 등록된 두 파일 모델을 그대로 읽는 것부터 시험한다.
가짜 두 번째 파일을 만들어 맞추지 않는다. 해시와 되돌리기 기록이 사실과 달라진다.

## 5. 테스트와 확인 범위

Windows Native Nushell, cwd 저장소 루트, Python 3.10 이상과 루프백 포트 권한이 필요하다. 종료 시 OK를 확인한다.

- 경계 테스트: [`engines/test_boundaries.py`](../engines/test_boundaries.py) — JSON Schema 검증기,
  `TtsEngine` 계약, `MockEngine` WAV, `GPT-SoVITS` 어댑터 payload 변환(가짜 HTTP 서버),
  `controller/app.py` 통합(400/401/403/404/405/413/502), 인증·CORS·경로 순회, UI 정적 검사.
  ```nu
  python -m unittest discover -s engines -p 'test_*.py' -v
  ```
- UI 스모크: `studio/engine-console.html` 을 로컬 컨트롤러에 붙여 Playwright headless Chromium 으로
  엔진 드롭다운을 바꿔 가며 옵션 폼이 통째로 다시 그려지는지 확인했다(스크린샷 `.scratch/pr6-engine-console.png`).
- **확인한 것**: 가짜 HTTP 서버 기준 어댑터 변환과 오류 매핑, 컨트롤러 통합, 기존 테스트 전부 재실행.
  Docker Hub 태그 크기·digest, `api_v2.py` 요청 필드 목록.
- **확인하지 않은 것**: 실제 RTX 4060·Docker 컨테이너의 `api_v2.py` 에 붙여 실제 합성, 실제 목소리
  품질, `latest-cu128-lite` 이미지로의 실제 전환과 용량 절감 측정, 원격 GPU·터널 경로.

출처: [GPT-SoVITS `api_v2.py`](https://github.com/RVC-Boss/GPT-SoVITS/blob/main/api_v2.py),
[Docker Hub `xxxxrt666/gpt-sovits`](https://hub.docker.com/r/xxxxrt666/gpt-sovits/tags).
