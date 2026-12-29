# 아바타 음성 연동 계약

아바타 서비스는 발화별로 제어와 오디오를 연결한다. PR #65의 배포 자산 목록(SBOM)에는
엔진과 고정한 모델의 권리 근거를 기록하고, PR #66의 Control Frame은 상위 서비스가 소유한다.
아래는 이 저장소가 제공하는 HTTP 경계와 이를 호출하는 서버의 책임이다.

## 접속과 인증

| 환경 | 연결 | 인증과 노출 범위 |
|---|---|---|
| 로컬 개발 | 개발 클라이언트 → `127.0.0.1:9880` 독립 서버 | 루프백에서만 토큰 생략 가능. 직접 실행한 mock을 사용한다 |
| 상업 배포 | 앱 → 인증된 서비스 BFF → 사설 TTS 컨트롤러 | BFF가 서버 비밀 저장소에서 `<TTS_CONTROLLER_TOKEN>`을 읽어 `Authorization: Bearer <TTS_CONTROLLER_TOKEN>`으로 호출한다 |

상업 배포에서는 다음 조건을 모두 확인한다.

- 컨트롤러와 BFF에 같은 전용 토큰을 안전하게 주입한다. 네트워크 접근은 BFF에만 허용하고
  호스트 간에는 TLS를 쓴다. 브라우저, 앱 번들, Control Frame, URL, 액세스 로그에 토큰을 넣지 않는다.
- BFF는 앱 세션, 사용량 한도, 음성 이용 동의를 검사한다. 호출할 서버 주소와 엔진은 서버가 정한다.
  클라이언트가 보낸 Authorization, 임의의 URL, 파일 경로나 벤더 키를 그대로 전달하지 않는다.
- 컨트롤러에 `TTS_COMMERCIAL_ONLY=true`를 설정한다. 이 변수는 라이선스 검사만 켠다.
  토큰 설정과 네트워크 격리는 별도로 필요하다. 미설정 시 개발용 기존 동작을 유지한다.
- 통합 Studio 게이트웨이는 `TTS_GATEWAY_TOKEN`과 루프백·프록시 제한을 사용한다.
  상업 BFF는 전용 컨트롤러에 연결한다. Studio, 프리셋, 학습, 내부 워커를 공개하지 않는다.
  상업 모드에서는 기존 게이트웨이의 `POST /tts`, `/v1/audio/speech`, `/jobs`도
  엔진별 승인을 확인할 수 없어 403으로 거절한다. 두 서버 모두 이 모드에서 토큰 URL을 출력하지 않는다.

## 엔진 선택과 SBOM

`GET /api/engines`의 각 엔진에 `engine_id`, `capabilities`, `options_schema`, `license`가 있다.
예를 들어 로컬 mock의 license는 다음과 같다.

```json
{
  "commercial_use": "unknown",
  "credit_required": false,
  "license_url": null
}
```

| 필드 | 해석 |
|---|---|
| commercial_use | `allow`만 상업 요청 가능. `disallow`는 불가, `unknown`은 검토 미완료 |
| credit_required | 배포 때 고지 의무가 확인되면 true. 미확인 엔진의 false는 고지 면제를 보장하지 않는다 |
| license_url | 근거 문서 URL 또는 null. 링크 하나로 코드·가중치·보조 모델·화자 권리를 모두 증명할 수 없다 |

1. 운영자는 SBOM에 엔진 ID, 이미지 다이제스트, 모델·보조 자산 버전과 해시, 라이선스 근거,
   고지문, 승인 범위를 연결한다. 음성 원본이나 비밀값은 넣지 않는다.
2. 검토가 끝난 배포만 어댑터의 `EngineLicense`에 명시한다. 기본값은 unknown이다.
   벤더가 `/capabilities`에서 주장하는 권리나 요청 본문으로 바꿀 수 없다.
   내장 시험음, 범용 HTTP 어댑터, 기본 합성 어댑터 모두 현재 unknown이다.
   기본 합성 어댑터의 URL과 고지 의무는 고정한 MIT 코드의 재배포 기준이다.
   실제 로드된 가중치의 상업 이용은 확인되지 않았다.
3. BFF는 현재 배포에 대한 서버 허용 목록과 카탈로그에서 `commercial_use == "allow"`인 엔진의
   교집합만 선택한다. 고지가 필요하면 SBOM의 고지문을 제공한다. 목록 조회 실패, 만료, 누락,
   미승인 버전 또는 고지 근거 누락 시 중단한다. 배포·모델·카나리가 바뀌면 다시 심사한다.
4. 합성 요청에 승인된 engine을 명시한다. 컨트롤러는 엔진 생략 시에도 기본 엔진을 검사한다.
   상업 모드에서 거절되면 `403 commercial_use_denied`가 반환된다. 기본 엔진이나 외부 벤더로 재시도하지 않는다.
5. BFF는 `200 audio/wav`와 응답 헤더 `X-TTS-Engine`이 요청한 ID와 일치하는지 확인한 뒤에만
   오디오를 전달한다. 헤더가 없거나 다르면 폐기한다. 이 헤더는 실제 가중치의 해시를 보증하지 않는다.

## Control Frame과 오디오

| 채널 | 소유자 | 전달 내용 |
|---|---|---|
| 제어 | 상위 서비스·LLM → 아바타 | 발화 식별자, 순서, 취소, 표정·동작에 쓰는 `emotionTag` |
| 음성 | BFF → `POST /v1/synthesize` | `text`, `engine`, 선택적 `style`과 `options` |
| 결과 | TTS → BFF → 재생기 | WAV 본문, `X-TTS-Engine`, WAV에서 읽는 샘플레이트와 길이, BFF가 관측한 시간 |

BFF가 발화 식별자와 HTTP 요청을 대응시킨다. `emotionTag`나 Control Frame을 본문, 대본에 삽입한 태그,
또는 options에 싣지 않는다. 최상위에 미지원 필드를 넣으면 400 `unknown_field`다.
style은 엔진이 공개한 음성 스타일 중에서만 고른다. 현재 API는 완성된 WAV를 반환하며
단어별 타임스탬프, 입 모양 이벤트, 별도 취소 엔드포인트는 제공하지 않는다.

발화가 취소되면 상위 서비스가 해당 발화를 무효화한다. 재생기는 즉시 큐를 비우고 재생을 멈춘다.
BFF는 진행 중인 HTTP 연결을 취소하고 이전 발화의 늦은 응답을 폐기한다.
연결 종료만으로 엔진 연산 중단을 보장하지 않는다.

## 500 ms 예산 확인

[오프라인 벤치마크](backend-comparison.md#stub-only)는 로컬 시험음의 WAV 첫 바이트, 첫 PCM 바이트,
취소 후 남은 서버 처리 시간을 따로 보고한다. 500 ms는 각 관측값을 비교하는 참고선이다.
실기에서는 같은 발화 ID로 Control Frame 수신부터 실제 첫 재생까지, 취소 수신부터 마지막 재생까지를
각각 측정한다. 스텁 p95를 합산하거나 GPU·BFF·기기 재생 지연으로 대체하지 않는다.

### 로컬 거절 동작 재현

Windows Native Nushell, cwd 저장소 루트. Python 3.10 이상, 빈 9880 포트와 루프백 권한이 필요하다.
기존 TTS 토큰이 없는 로컬 개발 셸 두 개를 사용한다. 첫 창에서 시험 서버를 켠다.

```nu
with-env {TTS_COMMERCIAL_ONLY: "true"} {
  python scripts/serve_standalone.py --backend mock --host 127.0.0.1 --port 9880
}
```

두 번째 창에서 카탈로그의 unknown과 요청 거절 403을 확인한다. 종료는 첫 창에서 Ctrl+C다.

```nu
http get http://127.0.0.1:9880/api/engines | get engines.0.license
http post --full --allow-errors --content-type application/json http://127.0.0.1:9880/v1/synthesize {text: "시험", engine: mock} | get status
```
