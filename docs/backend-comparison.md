# 한국어 TTS 백엔드 비교와 전환 기준

기본값은 유지한다. A는 실제 모델 비교의 기준선이고 독립 콘솔의 기본값은 계속 mock이다.
B는 [비교용 워커](../engines/qwen3_tts/README.md)가 있고 실제 가중치와 GPU로는 아직 돌려 보지 않았다. C는 평가 설계 단계다.
바로 아래 표에서 실기 수치와 비용은 모두 미측정이다.
어떤 공개 모델이 있고 왜 지금의 기본을 유지하는지는 [공개 모델 비교](#candidates)에 있다.

| 비교 항목 | A · GPT-SoVITS | B · Qwen3-TTS 0.6B Base | C · 관리형 HTTP |
|---|---|---|---|
| 권리 | 코드 MIT · 가중치 별도 확인 | 코드·가중치·음성 토크나이저 Apache-2.0 | 공급자 약관·출력 권리 확인 전 보류 |
| 한국어 | v2ProPlus 미세조정 · v5-turbo 제로샷 | 한국어 제로샷·미세조정 지원 | 한국어·복제·학습 계약별 확인 |
| 장비 | NVIDIA 우선 · CPU 성능 미측정 | GPU 메모리·CPU 실행 검증 필요 | CPU 클라이언트 · 서버 사양 별도 |
| 분리 | 전용 어댑터와 별도 API | 독립 HTTP 워커 · GPT import 0 | HTTP 변환 프록시 · GPT import 0 |
| 보안 | 무인증 upstream 격리 · 로컬 참조 | 로컬 참조 ID · 루프백 한정 | TLS·인증·보존 정책·전송 동의 필수 |
| 초기 / 월 고정 | 기존 장비·설치 / 감가상각 | 별도 모델 설치 / 저장비 | 연동비 / 최소 요금 확인 필요 |
| 종량 비용 | 로컬 전력 또는 GPU 시간 | 로컬 전력 또는 GPU 시간 | 문자·초당 공식 단가 확인 필요 |
| 확인 범위 | 어댑터 스텁 · 실기 필요 | 공식 패키지와 작은 무작위 모델(CPU) · 실기 필요 | 로컬 계약 스텁 · 공급자 미검증 |

<a id="candidates"></a>
## 제로샷과 미세조정이 되는 공개 모델 비교 (2026-12-29 조사)

공식 저장소의 README, LICENSE, 학습 스크립트를 읽은 결과다. 직접 합성하거나 학습해 보지 않았다.
링크는 읽은 시점의 줄을 가리킨다. 공식 자료에서 읽지 못한 값은 추측하지 않고 **미확인**으로 적는다.

### 라이선스와 상업 이용

| 후보 | 코드 | 가중치 | 상업 이용 판단 |
|---|---|---|---|
| GPT-SoVITS (지금의 내부 기본) | [MIT](https://github.com/RVC-Boss/GPT-SoVITS/blob/6d51ffceafbf240145619af4c92408a6e54b7924/LICENSE) | 이번에는 미확인. 2026-12-22 기록은 MIT | 기록대로면 가능. 보조 모델은 따로 확인 |
| Fun-CosyVoice3-0.5B | [Apache-2.0](https://github.com/FunAudioLLM/CosyVoice/blob/06becc8476ae40d1cb9afe8143e7311e650a301c/LICENSE) | 이번에는 미확인. 2026-12-22 기록은 Apache-2.0 | 보류. README에 [학술 목적 문구](https://github.com/FunAudioLLM/CosyVoice/blob/06becc8476ae40d1cb9afe8143e7311e650a301c/README.md?plain=1#L302)가 있다 |
| Qwen3-TTS 0.6B Base | [Apache-2.0](https://github.com/QwenLM/Qwen3-TTS/blob/022e286b98fbec7e1e916cb940cdf532cd9f488e/LICENSE) | [Apache-2.0](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-0.6B-Base/blob/5d83992436eae1d760afd27aff78a71d676296fc/README.md). 2026-12-31에 다시 확인했고 [음성 토크나이저](https://huggingface.co/Qwen/Qwen3-TTS-Tokenizer-12Hz)도 같다 | 가능. 카드에 비상업·학술 목적 제한 문구가 없다 |
| F5-TTS v1 | [MIT](https://github.com/SWivid/F5-TTS/blob/27769623ee6fe008b08cb112aaacc8051d731701/LICENSE) | [CC-BY-NC](https://github.com/SWivid/F5-TTS/blob/27769623ee6fe008b08cb112aaacc8051d731701/README.md?plain=1#L278) | **불가**. 가중치가 비상업용이다 |
| VoxCPM2 | [Apache-2.0](https://github.com/OpenBMB/VoxCPM/blob/300e4260b509066151d623dc9c0aa922cf82232b/LICENSE) | [Apache-2.0](https://github.com/OpenBMB/VoxCPM/blob/300e4260b509066151d623dc9c0aa922cf82232b/README.md?plain=1#L681) | 가능. 공식 README가 가중치까지 적었다 |
| Chatterbox Multilingual | [MIT](https://github.com/resemble-ai/chatterbox/blob/cc812d31d4a9b05452a1b906b086f5417a4cbd4a/LICENSE) | 미확인 | 보류. [2026년 8월에 유지보수가 끝났다](https://github.com/resemble-ai/chatterbox/blob/cc812d31d4a9b05452a1b906b086f5417a4cbd4a/README.md?plain=1#L7) |
| Fish Speech | [자체 라이선스](https://github.com/fishaudio/fish-speech/blob/0f8a12e8a651062fdee9c33a894bdccd3a8513f1/LICENSE) | [같은 라이선스, 일부는 연구용](https://github.com/fishaudio/fish-speech/blob/0f8a12e8a651062fdee9c33a894bdccd3a8513f1/README.md?plain=1#L49) | 조건부. [연 매출 50만 달러 미만](https://github.com/fishaudio/fish-speech/blob/0f8a12e8a651062fdee9c33a894bdccd3a8513f1/LICENSE#L23)만 되고 음성 생성 서비스로 여는 것은 별도 계약이다 |

'2026-12-22 기록'은 이 저장소가 고정한 버전의 모델 카드에서 읽은 [E18 결과](../research/results/E18.log)다.
2026-12-29 조사 환경에서는 모델 카드 사이트(huggingface.co) 접속이 403으로 막혀 지금의 카드와 대조하지 못했다.
Qwen3-TTS만 2026-12-31에 카드의 저장 사본(2026-11-02~12-26)으로 다시 확인했다. 고정한 리비전이 그때의 최신 커밋이었다.

### 기능과 장비

| 후보 | 한국어 | 제로샷 | 미세조정 | 추론 GPU 메모리 | 학습 GPU 메모리 |
|---|---|---|---|---|---|
| GPT-SoVITS | [지원](https://github.com/RVC-Boss/GPT-SoVITS/blob/6d51ffceafbf240145619af4c92408a6e54b7924/README.md?plain=1#L36) | [5초 음성](https://github.com/RVC-Boss/GPT-SoVITS/blob/6d51ffceafbf240145619af4c92408a6e54b7924/README.md?plain=1#L32) | [1분 음성부터](https://github.com/RVC-Boss/GPT-SoVITS/blob/6d51ffceafbf240145619af4c92408a6e54b7924/README.md?plain=1#L34) | 공식 수치 미확인 | 공식 수치 미확인. 이 프로젝트의 [실측 1회](https://github.com/ooMia/korean-tts-kit/issues/8) 최고 6,083MiB |
| Fun-CosyVoice3-0.5B | [지원](https://github.com/FunAudioLLM/CosyVoice/blob/06becc8476ae40d1cb9afe8143e7311e650a301c/README.md?plain=1#L15) | [지원](https://github.com/FunAudioLLM/CosyVoice/blob/06becc8476ae40d1cb9afe8143e7311e650a301c/README.md?plain=1#L15) | [공식 스크립트는 언어 모델 부분만](https://github.com/FunAudioLLM/CosyVoice/blob/06becc8476ae40d1cb9afe8143e7311e650a301c/examples/libritts/cosyvoice3/run.sh#L65). 한국어 미세조정 예시는 미확인 | 미확인 | 미확인 |
| Qwen3-TTS 0.6B Base | [지원](https://github.com/QwenLM/Qwen3-TTS/blob/022e286b98fbec7e1e916cb940cdf532cd9f488e/README.md?plain=1#L79) | [3초 음성](https://github.com/QwenLM/Qwen3-TTS/blob/022e286b98fbec7e1e916cb940cdf532cd9f488e/README.md?plain=1#L79) | [화자 한 명](https://github.com/QwenLM/Qwen3-TTS/blob/022e286b98fbec7e1e916cb940cdf532cd9f488e/finetuning/README.md?plain=1#L3). 한국어 결과는 미확인 | 미확인 | 미확인 |
| F5-TTS v1 | [공식 가중치는 중국어·영어](https://github.com/SWivid/F5-TTS/blob/27769623ee6fe008b08cb112aaacc8051d731701/src/f5_tts/infer/SHARED.md?plain=1#L49) | [참조 음성 입력](https://github.com/SWivid/F5-TTS/blob/27769623ee6fe008b08cb112aaacc8051d731701/README.md?plain=1#L201) | [지원](https://github.com/SWivid/F5-TTS/blob/27769623ee6fe008b08cb112aaacc8051d731701/src/f5_tts/train/README.md?plain=1#L56) | 미확인 | 미확인 |
| VoxCPM2 | [지원](https://github.com/OpenBMB/VoxCPM/blob/300e4260b509066151d623dc9c0aa922cf82232b/README.md?plain=1#L57) | [지원](https://github.com/OpenBMB/VoxCPM/blob/300e4260b509066151d623dc9c0aa922cf82232b/README.md?plain=1#L398) | [전체·LoRA, 5–10분 음성부터](https://github.com/OpenBMB/VoxCPM/blob/300e4260b509066151d623dc9c0aa922cf82232b/README.md?plain=1#L591) | [약 8GB](https://github.com/OpenBMB/VoxCPM/blob/300e4260b509066151d623dc9c0aa922cf82232b/README.md?plain=1#L380) | 미확인. 공식 안내 사이트 접속이 막혔다 |
| Chatterbox Multilingual | [지원](https://github.com/resemble-ai/chatterbox/blob/cc812d31d4a9b05452a1b906b086f5417a4cbd4a/README.md?plain=1#L239) | [지원](https://github.com/resemble-ai/chatterbox/blob/cc812d31d4a9b05452a1b906b086f5417a4cbd4a/README.md?plain=1#L26) | [공식 스크립트](https://github.com/resemble-ai/chatterbox/blob/cc812d31d4a9b05452a1b906b086f5417a4cbd4a/README.md?plain=1#L205). 한국어 결과는 미확인 | 미확인 | 미확인 |

Fish Speech는 라이선스 조건 때문에 후보에서 빼고 기능을 더 조사하지 않았다.

### 결정: 내부 기본은 그대로 두고 어댑터 뒤에 둔다

**GPT-SoVITS를 내부 기본으로 유지한다.** 대상 장비(RTX 4060 Laptop 8GB)에서 학습을 끝까지 돌려 본 기록이 있는 것은
이것 하나다. 후보들은 한국어 미세조정의 품질이나 8GB에서의 학습 여부가 아직 확인되지 않았다.

- **먼저 실측할 후보는 Qwen3-TTS다(2026-12-31 변경).** 저장소 주인이 이 후보와의 비교를 요청했고, 보류 이유였던 가중치
  라이선스를 확인했다. 학습 없이 같은 참조 음성과 30문장으로 비교한다([순서](../engines/qwen3_tts/README.md#compare)).
  한국어 품질과 8GB에서 도는지는 이 비교로 처음 재며, 미세조정은 범위 밖이다.
- **그다음 후보는 VoxCPM2다.** 공식 README가 가중치의 상업 이용, 한국어, 미세조정을 모두 적은 유일한 후보다.
  다만 추론만으로 약 8GB라 8GB 장비에서는 모자랄 수 있다. 시험할 [워커 뼈대](../engines/voxcpm2/README.md)를 두었고 합성은 아직 연결하지 않았다.
- **Fun-CosyVoice3**는 가중치 라이선스를 다시 확인한 뒤에 본다.
- **F5-TTS와 Fish Speech**는 라이선스 때문에, **Chatterbox**는 유지보수가 끝나서 쓰지 않는다.

쓰는 사람은 이 선택을 몰라도 된다. 학습과 점검은 [학습 백엔드 계약](architecture-boundaries.md#training-backend) 뒤에 있어,
바꿀 때는 어댑터를 더하고 기본값만 옮긴다. 실제 전환은 아래 [Go/No-Go](#실기-평가-절차와-gono-go)를 통과한 뒤에 한다.

## 권리와 배포 전제

[GPT-SoVITS LICENSE](https://github.com/RVC-Boss/GPT-SoVITS/blob/main/LICENSE)와
[Qwen 코드 LICENSE](https://github.com/QwenLM/Qwen3-TTS/blob/main/LICENSE)는 각각 MIT와 Apache-2.0이다.
두 코드 모두 고지 등 조건을 지키면 상업 이용과 재배포가 가능하다.
[공식 모델 목록](https://github.com/QwenLM/Qwen3-TTS#readme)의 한국어 지원 모델
[Qwen3-TTS-12Hz-0.6B-Base](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-0.6B-Base)를 B의 검토 대상으로 고정한다.
[기존 라이선스 표](../pipeline/README.md#42-모델도구-코드-라이선스와-가중치-라이선스를-분리해-확인)는
GPT 가중치를 MIT, Qwen 가중치를 Apache-2.0으로 기록한다.
[원본 잠금 목록](../research/sources.lock.tsv)의 Qwen 리비전은
`5d83992436eae1d760afd27aff78a71d676296fc`다. 가중치를 다시 확인했는지는 [공개 모델 비교](#candidates)의 라이선스 표에 있다.
각 모델의 고정 리비전, 토크나이저, 보조 모델, 입력 음성의 권리와 고지 의무를 확인하고
MIT, Apache-2.0, CC-BY-4.0, CC0-1.0 외 항목이나 미확인 항목이 남으면 도입·배포를 보류한다.
C도 상업 이용·공개·삭제·재학습 금지 조건을 문서로 확보한다.

## 비용을 비교하는 방법

동일한 월 요청량, 재시도율, 출력 분 수와 통화를 쓴다. 초기비, 월 고정비, 변동비를 따로 적고
월 합계를 **검사를 통과한 출력 분**으로 나눈다. 통과량 0은 탈락이다.

- 보유 장비는 추가 API 과금 0이다. 소비전력(kW) × 실행 시간 × 전력 단가에 장비 감가를 더한다.
- GCP 온디맨드는 같은 리전의 GPU와 VM 시간 단가 × 준비·유휴 포함 과금 시간에 디스크와 전송료를 더한다.
  [공식 단가 확인 필요](https://cloud.google.com/compute/gpus-pricing). 시작 전 예산 한도와 자동 종료를 설정한다.
- 관리형은 최소 약정과 포함량을 반영한 초과 문자 또는 오디오 초 × 단가에 재시도와 전송료를 더한다.
  공급자·단가표 날짜·과금 단위를 기록한다. 공식 단가 확인 전 유료 호출은 금지한다.

<a id="stub-only"></a>
## 로컬 벤치마크 재현

Windows Native Nushell, cwd 저장소 루트, Python 3.10 이상. data/eval/ref.current.json과
해당 WAV, 저장소 외부에 새 ZIP을 만들 권한, 루프백 포트 권한이 필요하다. 원본과 결과는 비공개로 유지한다.

```nu
$env.TTS_DATA_DIR = ($env.PWD | path join data)
let bundle = ($nu.home-path | path join voices.zip)
python scripts/export_voices_cli.py --format zip --out $bundle
python scripts/benchmark_backends.py --bundle $bundle --sentences pipeline/scripts/eval_sentences_ko.tsv --backends 'mock,http-vendor' --dry-run --out-dir data/benchmark
open data/benchmark/benchmark.json | get backends
```

- ZIP 또는 dir 형식의 매니페스트 인덱스와 현재 참조 WAV 하나(최대 100 MiB)의 SHA-256을 확인한다.
  json 전용 내보내기는 음원이 없어 쓸 수 없다. 원본 음성·전사문은 요청에 넣지 않는다.
- `--dry-run`을 생략해도 `stub-only`로 고정된다. 외부 URL과 키를 읽지 않는다.
  참조 해시와 문장을 함께 해시해 주파수를 정한다. 같은 MockEngine을 직접 호출하거나 루프백 HTTP로 호출한다.
  문장별 WAV 해시가 두 경로에서 같은지 확인한다. 음성 복제나 발음 평가에는 사용할 수 없다.
- 새 출력 폴더에 benchmark.json과 benchmark.md가 생긴다. 기본 TSV에서 경로별 성공 기준은 30/30이다.
  p50/p95는 성공한 synthesize 호출만 오름차순으로 정렬한 뒤 순위 올림 방식으로 계산한 밀리초다.
  HTTP 왕복은 포함하고 준비·품질 분석은 제외한다. 요청 실패 또는 두 경로의 WAV 해시 불일치가 있으면 보고서를 쓴 뒤 종료 코드 1을 반환한다.
- WAV는 임시 파일로만 분석한다. recorder/scripts/quality_gate_cli.py의 기본 판정을 별도로 집계하고 JSON의 failed_checks에 불량 항목을 남긴다.
  1초 사인파는 최소 길이 3초에 미달해 불량이 예상된다. 스텁의 시간과 판정은 실기 비교표에 넣지 않는다.

### 아바타 응답 시간 해석

[아바타 연동 계약](avatar-integration-contract.md)의 500 ms 참고선을 적용한다. 이 벤치마크는
`TTS_COMMERCIAL_ONLY`를 켜지 않은 로컬 개발 셸에서만 실행한다. 합성 성공 문장마다 기존 엔진 호출과 별도로
임시 루프백 컨트롤러의 `/v1/synthesize`에 같은 요청을 두 번 보낸다. GPU와 유료 API 호출은 없다.

| JSON 항목 | 관측 구간 |
|---|---|
| latency_ms | 기존 엔진 호출 시작부터 WAV 전체 반환까지 |
| ttfb_ms | 첫 HTTP 요청 전송 시작부터 WAV 본문 첫 바이트를 읽을 때까지. TCP 연결 준비 제외 |
| first_pcm_ms | 같은 요청에서 시험 WAV의 고정 44바이트 헤더 다음 첫 PCM 바이트까지 |
| cancel_ms | 두 번째 POST 전송 직후 클라이언트가 연결 종료를 시작한 때부터 서버의 응답 쓰기 함수가 반환될 때까지 |

첫 HTTP 응답은 엔진 ID와 WAV 전체를 원래 결과와 대조한다. 취소 전에 이미 합성이 끝난 표본은 버리고
최대 세 번 시도한다. 유효한 표본이 없으면 측정을 중단한다. 현재 컨트롤러는 WAV 전체가 준비된 후 전송하므로
취소 후에도 합성이 끝날 때까지 기다릴 수 있다. 취소 수치는 남은 서버 작업 시간이며 실제 재생 정지나 GPU 중단은 미측정이다.

JSON의 `budget_ms`는 500이다. 각 지표의 `*_p50_ms`, `*_p95_ms`와 500 ms 초과 건수
`*_over_budget`을 Markdown에도 표시한다. 참고선 초과만으로 종료 코드를 바꾸지 않는다.
기기·상용망·실제 모델의 예산 준수 여부는 별도 실기 측정이 필요하다.

<a id="issue-8"></a>
## 이슈 #8 검증 체크리스트

[먹먹한 참조 음성 문제](https://github.com/ooMia/korean-tts-kit/issues/8)는 실제 녹음 검증이 남아 있다.

| 항목 | GPU 없이 자동 검증한 범위 | Windows RTX 4060 Laptop 8GB에서 남은 작업 |
|---|---|---|
| 녹음 하한 | 합성 저음 증폭·고음 감쇠·3.4 kHz 저역 통과·피크 −0.8 dBFS 검출, JS/CLI 판정 비교 | 정상 녹음 50개로 오탐 수와 개인 기준선을 기록하고 마이크·게인 고정 |
| 참조 교체 | 새 해시 경로와 직후 요청의 참조 경로 확인 | 15~20 cm 거리에서 다시 녹음하고 이전·새 참조로 같은 문장을 합성해 캐시와 선명도 확인 |
| 모델 비교 | 로컬 시험음 30문장씩, 오류와 품질 판정 분리 | 같은 참조로 base와 v2ProPlus 미세조정 결과 비교. v5-turbo와 v5-dev는 제로샷만 사용 |
| 승인 | 결과 구조와 해시 대조 | CER·선명도·억양 폭·블라인드 청취, 지연·최고 VRAM·OOM 기록 후 아래 게이트 적용 |

음성과 개인별 측정 원자료는 Git에 올리지 않는다. 실기 결과가 나오기 전에 이슈를 종료하지 않는다.

## 계약과 오프라인 점검

Windows Native Nushell, cwd 저장소 루트, Python 3.10 이상과 루프백 임시 포트 권한만 필요하다.
아래 테스트는 mock과 로컬 가짜 HTTP 서버를 사용한다. 성공 기준은 각 명령의 OK다.

```nu
python -m unittest scripts.test_benchmark_backends
python -m unittest engines.test_backend_matrix engines.test_http_vendor engines.test_boundaries
```

공통 인터페이스는 [TtsEngine](../engines/base.py)이다. health, capabilities, options_schema 확인 후
빈 style은 각 엔진 기본값으로 매핑하고 미지원 옵션은 거절한다. 동기식 단일 WAV만 비교한다.
[HTTP 계약](standalone-ui.md)의 /synthesize 본문은 text, style, options뿐이다.
A는 서버가 읽는 참조 경로를 쓴다. [통합 이미지](docker.md)의 고정 커밋과 resampy==0.4.3을 유지한다. B의 워커는 사전 등록한 불투명 ID만 스키마로 허용한다. C는 같은 래퍼가 필요하다.
현재 CLI에서 서버로 자동 업로드하는 기능은 없다. C에 원본이나 로컬 경로를 보내지 않는다.
벤더 주소는 운영자만 설정하고 SSRF 차단과 별도로 DNS·송신 허용 목록을 적용한다.
토큰은 오류와 로그에서 제외한다. HTTP 제한 시간은 TTS_VENDOR_TIMEOUT_SEC(기본 30초)로 고정한다.
실패·무음·잘못된 WAV는 실패로 집계한다. 자동 재시도와 외부 전환을 끄고 운영 복구 시 직전 승인 엔진으로 되돌린다.

## 실기 평가 절차와 Go/No-Go

1. [내보내기](../README.md#voice-export) 결과에서 현재 참조 한 건의 SHA-256, 동의 범위, 정확한 전사문을 고정한다.
   학습에서 제외한 pipeline/scripts/eval_sentences_ko.tsv 30문장과 동일한 전처리·시드로 제로샷과 미세조정을 분리한다.
2. 승인 후 A는 [기준선 절차](../pipeline/README.md#62-기준선--학습하기-전에-먼저-들어-본다),
   A와 B는 [compare_workers.py](../engines/qwen3_tts/README.md#compare)로 같은 글과 참조를 보내고 조건이 같은지 대조한다.
   C는 래퍼를 준비한 뒤 /v1/synthesize로 문장별 요청을 보낸다. 결과는 data/eval/{a,b,c}/ 에 문장 번호로 저장한다.
   각 환경에서 첫 요청과 워밍업 후 3회 반복을 분리하고 지연 p50/p95, RTF, 실패율, 최고 VRAM/RAM을 기록한다.
   RTX 4060 Laptop 8GB와 M3 통합 메모리 8GB에서 각각 시험한다. CPU만 가능한 경우 별도 행으로 분리한다.
3. Windows Native Nushell, cwd 저장소 루트, Python 3.10+, 세 출력 폴더 읽기·쓰기 권한, 동일한 faster-whisper와
   캐시된 ASR 모델이 필요하다. 원본 WAV 헤더를 기록하고 같은 샘플레이트의 평가용 복사본을 쓴다.
   아래 검사는 음질 경고와 전사를 만들고 마지막 명령은 시스템별 CER 표를 출력한다.

```nu
for system in [a b c] {
  python recorder/scripts/quality_gate_cli.py $"data/eval/($system)" --format json
  python pipeline/scripts/eval_tts.py transcribe --wav-dir $"data/eval/($system)"
}
python pipeline/scripts/eval_tts.py report --system A=data/eval/a --system B=data/eval/b --system C=data/eval/c
```

4. 권리·동의·비용 한도·보안·계약 중 하나라도 미확인 또는 실패면 No-Go다.
   추가 후보는 대상 장비에서 OOM 없이 30/30 유효 WAV, 품질 실패율과 CER이 A 이하,
   사전 합의한 p95 및 월 예산 이내여야 한다. 짧은 문장의 길이 경고는 동일 기준으로 별도 검토한다.
   기본 전환은 여기에 문장별 CER 차이의 95% 신뢰구간 상한이 0 미만이고 블라인드 청취에서
   자연스러움과 화자 유사성이 모두 악화되지 않은 경우에만 승인한다. 나머지는 기존 기본값을 유지한다.
