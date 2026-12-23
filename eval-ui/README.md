# 블라인드 튜링 · MUSHRA 주관 평가 스튜디오 (`eval-ui`)

사람 녹음(`me`)과 TTS 음성을 **이름을 숨기고 무작위 순서로** 비교하는 주관 평가 도구와 평가 세트 준비 스크립트다. `eval-ui/index.html` 파일 하나를 브라우저로 열면 **ITU-R BS.1534-3 MUSHRA**(3.5 kHz·7 kHz 앵커)와 **블라인드 튜링 AB/2AFC**, **동일 열화 비교 토글**, 결과 JSON/CSV 내보내기가 바로 동작한다. 외부 CDN·npm·백엔드가 **0개**이고 음성·결과는 네트워크로 보내지 않는다.

> 기준일: 2026-12-23(KST). 스크립트는 Python 3 표준 라이브러리만 쓰고, `--generate-anchors` 의 앵커·사본 생성에만 `ffmpeg` CLI 가 필요하다. 음성 파일·평가 결과·생성 사본은 저장소에 넣지 않는다(`.gitignore`의 `*.wav`, `data/`).

## 0. 구성 파일

| 파일 | 역할 |
| --- | --- |
| [`index.html`](index.html) | 단일 HTML/CSS/Vanilla JS 평가 UI. 모드 1 MUSHRA, 모드 2 블라인드 튜링(2AFC), 동일 열화 비교, 신뢰도 판정, 데모 신호, JSON/CSV 내보내기. 순수 함수는 `/* CORE_START */` … `/* CORE_END */` 구획에 있다. |
| [`scripts/prepare_eval_set.py`](scripts/prepare_eval_set.py) | 시스템 폴더(`me`, `base`, `tuned` …)의 WAV 를 문장 번호로 짝지어 `eval_manifest.json` 을 만들고, 길이·샘플레이트·누락을 검사한다. `--generate-anchors` 로 ffmpeg 3.5 kHz·7 kHz 앵커(선택: 정규화·동일 열화 사본)를 만든다. |
| [`scripts/test_eval_ui.py`](scripts/test_eval_ui.py) | `unittest`. 매니페스트 매칭·누락 리포트·12초 초과 플래그·시드/덮어쓰기·ffmpeg 앵커 생성·HTML 정적 검사(외부 URL 0건, 두 모드·동일 열화·신뢰도·데모·내보내기), Node.js 가 있으면 CORE 순수 함수 단위 검증. |
| [`.gitignore`](.gitignore) | `__pycache__/`, `*.pyc`, `*.wav`, `data/` |

## 1. 실행 방법

### 1.1 파일 더블클릭 (`file://`)

`eval-ui/index.html` 을 Chrome 또는 Edge(권장)로 연다. 서버·설치가 필요 없다. 로컬 폴더에서 불러온 WAV 는 브라우저 안에서 디코딩하고 재생만 한다.

### 1.2 로컬 HTTP 서버 (파일 선택이 어려울 때)

리포 루트에서:

```bash
python3 -m http.server 8000
# Windows PowerShell: py -m http.server 8000
```

브라우저에서 `localhost:8000/eval-ui/` 를 연다.

### 1.3 데모 신호로 바로 체험

**데모 신호로 바로 체험** 버튼은 5문장 × `me`/`base`/`tuned` 를 코드로 합성해 바로 넣는다. 사람 목소리가 아닌 **합성 참고음**이며(화면에 경고 표시) UI 동작 확인용이다. 실제 평가에는 쓰지 않는다.

### 1.4 실제 WAV 불러오기

1. (권장) `prepare_eval_set.py` 로 만든 `eval_manifest.json` 을 **매니페스트 JSON 불러오기**로 연다. 문장 텍스트·범주·시스템 목록·기본 시드를 읽는다.
2. **WAV 폴더 선택**으로 `me/`, `base/`, `tuned/` 가 들어 있는 상위 폴더를 고르거나, **WAV 파일 여러 개 선택**으로 파일을 고른다. 파일 이름에 시스템과 문장 번호가 들어 있으면 된다.
   - 폴더: `me/s01.wav`, `base/s01.wav`, `tuned/s01.wav`
   - 파일 이름: `me_s01.wav`, `read_s01_take02.wav` (`_` 로 구분된 토막에 문장 번호가 있으면 된다 — `pipeline/scripts/eval_tts.py` 와 같은 규칙)
   - 미리 만든 앵커가 있으면 `anchor_3p5k/s01.wav`, `anchor_7k/s01.wav`(또는 매니페스트의 앵커 시스템)도 함께 불러온다. 없으면 UI 가 `me` 를 실시간 저역통과해 앵커를 만든다.
3. 결과는 **페이지 메모리에만** 있다. 새로고침·탭 닫기 전에 **결과 JSON 내보내기** / **결과 CSV 내보내기**로 저장한다.

## 2. 평가 세트 준비 — `prepare_eval_set.py`

```bash
python3 eval-ui/scripts/prepare_eval_set.py \
  --system me=data/eval/me --system base=data/eval/base --system tuned=data/eval/tuned \
  --sentences pipeline/scripts/eval_sentences_ko.tsv \
  --out data/eval/eval_manifest.json
```

- `--system id=폴더` 는 반복 지정한다. `me` 는 참조(사람) 시스템이다(없으면 경고). 문장 번호는 기본으로 `--sentences` TSV(`prompt_id`, `text`, 선택 `category`)에서 가져오고, 없으면 파일 이름에서 `s01`·`q03` 같은 토막을 찾는다.
- **빠진 문장 번호**는 `missing`(시스템별 목록)과 표준출력에 나온다.
- **플래그**: `duration_gt_max`(기본 12초 초과 — ITU-R BS.1534-3 권장 상한), `sample_rate_mismatch`(같은 문장의 시스템 간 샘플레이트 차이), `low_sample_rate`(기본 16000 Hz 미만), `multiple_takes`(같은 문장 파일이 여럿 — 이름순 마지막 파일 사용, `eval_tts.py` 와 같은 규칙), `unreadable_wav`.
- 기존 매니페스트가 있으면 `--overwrite` 없이는 쓰지 않는다(종료 코드 2).

### 2.1 앵커·사본 생성 (ffmpeg)

```bash
python3 eval-ui/scripts/prepare_eval_set.py \
  --system me=data/eval/me --system base=data/eval/base --system tuned=data/eval/tuned \
  --sentences pipeline/scripts/eval_sentences_ko.tsv \
  --out data/eval/eval_manifest.json \
  --generate-anchors --anchors-dir data/eval/anchors
# 함께 쓰기(선택): --normalize  --matched-degradation  --overwrite
```

- `--generate-anchors`: `me` 를 저역통과한 **7 kHz 앵커**(`anchor_7k/s01.wav`)와 **3.5 kHz 앵커**(`anchor_3p5k/s01.wav`)를 만들고 매니페스트에 앵커 시스템으로 추가한다. 필터는 UI 의 실시간 앵커와 같은 **24차 Butterworth(biquad 12단)** 를 ffmpeg `lowpass(poles=2,width=Q)` 12단으로 재현한다.
- `--normalize`: `normalized/<시스템>/<문장>.wav` — ffmpeg `loudnorm=I=-16:TP=-1.5:LRA=11`(single-pass, 짧은 클립에서는 근사).
- `--matched-degradation`: `matched_3p5k/<시스템>/<문장>.wav`, `matched_7k/<시스템>/<문장>.wav` — 모든 시스템에 같은 열화를 적용한 사본(3.5 kHz·7 kHz). 노이즈 동일 열화는 UI 에서 실시간으로만 할 수 있다.
- **ffmpeg 가 없으면** 앵커·사본 생성을 건너뛰고 그 사실을 알린다(종료 코드 3, 매니페스트는 기록). UI 는 파일 없이도 실시간 필터로 앵커를 만들 수 있다.

| 종료 코드 | 뜻 |
| --- | --- |
| `0` | 매니페스트 작성 완료(요청한 앵커·사본 생성 포함) |
| `1` | ffmpeg 실행 실패(매니페스트는 기록, `anchors.failed` 에 목록) |
| `2` | 입력 문제(폴더 없음, 옵션 오류, 기존 매니페스트 덮어쓰기 거부 등) |
| `3` | ffmpeg 가 없어 앵커·사본 생성을 건너뜀(매니페스트는 기록) |

### 2.2 매니페스트에 들어가는 것

`format: "korean-tts-kit-eval-manifest"`, `version: 1`, `seed`, `systems[]`(`id`, `role`: `reference`/`tts`/`anchor`, `filter_hz`, `count`, `missing`), `sentences[]`(`id`, `category`, `text`, `files`, `durations_sec`, `sample_rates`), `missing`, `flags[]`, `anchors`, `generated`, `summary`(문장·완전한 문장·누락·플래그 수 등). 파일 경로는 참고용이고, UI 는 사용자가 고른 파일 이름·폴더로 다시 매칭한다.

### 2.3 테스트

```bash
python3 -m unittest discover -s eval-ui/scripts -p "test_*.py" -v
```

## 3. 모드 1 — MUSHRA (ITU-R BS.1534-3)

한 문장의 시험(Trial)은 아래를 **이름을 숨기고 문장마다 무작위 순서**로 섞어 보여 준다(시드로 결정적 재현).

| 자극 | 내용 | 비고 |
| --- | --- | --- |
| 숨김 참조 | `me` 사람 녹음 그대로 | 필수. 이름 숨김 |
| 3.5 kHz 앵커 | `me` 를 3.5 kHz 저역통과 | 표준(저품질) 앵커. 체크박스로 켜고 끔(기본 켬) |
| 7 kHz 앵커 | `me` 를 7 kHz 저역통과 | 중간 품질 앵커. 체크박스로 켜고 끔(기본 켬) |
| TTS 시스템 | `base`, `tuned` … (최대 3개) | 화면에는 "자극 N"으로만 표시 |

- **실시간 전환**: 재생 중 다른 자극을 누르면 같은 재생 지점에서 바로 바뀐다(Web Audio `AudioBufferSourceNode`).
- **점수**: 0–100 연속 척도(Continuous Quality Scale). 0–20 **나쁨** / 20–40 **미흡** / 40–60 **보통** / 60–80 **좋음** / 80–100 **우수**. 기본값 50.
- **다음 문장**은 그 문장의 모든 자극을 한 번 이상 들어야 진행된다. 듣지 않고 넘기려면 **미청취 자극이 있어도 넘어가기**를 켠다(결과에 `played` 로 기록).
- 자극이 6개를 넘으면(숨김 참조+앵커 2+TTS 3) 남는 TTS 시스템은 그 문장에서 뺀다. TTS 시스템을 바꿔 다시 평가하라.
- **앵커 필터(실시간)**: `BiquadFilterNode` lowpass 12단(24차 Butterworth, Q 를 단마다 다르게). 3.5 kHz 앵커는 ITU-R BS.1534-3 의 3.5 kHz 저역통과 마스크(4 kHz 에서 ≥25 dB, 4.5 kHz 에서 ≥50 dB 감쇠)를 겨냥해 설계했고, 계산상 4 kHz 약 −29.0 dB, 4.5 kHz 약 −54.9 dB 다(4.5 kHz 마스크보다 4 kHz 여유 4 dB). 앵커 파일을 미리 만들어 불러오면 그 파일을 쓴다.

### 3.1 청취자 신뢰도 판정

문장마다 자동으로 계산한다(기본값):

- **숨김 참조 ≥ 90점** 그리고 **3.5 kHz 앵커 ≤ 10점** → 그 문장 **신뢰 가능**
- 하나라도 어기면 **신뢰도 주의**와 사유 표시. 결과 카드에서 기준값(숨김 참조 최소점수 / 3.5 kHz 앵커 최대점수)을 바꿔 다시 계산할 수 있다.

참고: ITU-R BS.1534-3 본문의 사후 스크리닝은 "숨김 참조를 90 미만으로 매긴 문장이 15% 초과" 또는 "중간 앵커(7 kHz)를 90 초과로 매긴 문장이 15% 초과"인 청취자를 제외한다. 이 도구는 한 청취자의 세션을 문장별로 표시하는 **단순화한 1인용 기준**이며, 청취자 패널(BS.1534-3 는 경험 있는 청취자 10–20명 권장)의 집계·제외 통계는 하지 않는다. 또한 BS.1534-3 는 결과가 대부분 80–100 에 몰리면 시험이 타당하지 않을 수 있다고 경고한다(적절한 내용이면 20–80 에 분포하는 것이 이상적).

## 4. 모드 2 — 블라인드 튜링 AB / 2AFC

- 같은 문장의 **사람(`me`) vs TTS 하나**를 A/B 무작위 순서로 들려주고 **어느 쪽이 사람 음성인가?** → `A` / `B` / `구분 불가`.
- 비교 TTS 시스템은 하나를 고르거나 기본 **문장마다 번갈아(라운드로빈)** 로 여러 시스템을 돌린다.
- 응답하면 그 문장의 정답(사람 쪽)을 보여 주고, 다음 문장으로 넘어간다. 문장별 결과 표에 TTS·사람 쪽·응답·결과를 남긴다.
- **정확도** = 정답 ÷ (정답+오답). **50% = 구분 불가**(찍기와 같음). **보정 정확도**는 `구분 불가`를 0.5(찍기)로 센 값이다. 정확도가 **60% 이하이면 "튜링급"** 배지가 붙는다.
- 사람 녹음은 마이크·방 특성 때문에 TTS 와 다른데, 이 차이가 단서가 되는 것을 줄이려면 아래 **동일 열화 비교**를 켜고 비교한다.

## 5. 동일 열화 비교 토글 · RMS 음량 맞추기

청취 조건 카드에서 모든 자극에 **똑같이** 적용한다(재생 중에 바꾸면 같은 지점에서 새 조건으로 다시 시작).

| 프리셋 | 적용 | 쓰는 목적 |
| --- | --- | --- |
| 끄기 | 없음 | 표준 MUSHRA 조건(앵커·신뢰도 기준은 이 조건 기준) |
| 전화급 3.5 kHz | 24차 Butterworth 저역통과 3.5 kHz | 마이크·방 차이를 줄이고 **운율·억양·리듬** 비교 |
| 광대역 7 kHz | 24차 Butterworth 저역통과 7 kHz | 위보다 약한 열화 |
| 약한 노이즈 (SNR ~18 dB) | 흰색 잡음을 신호 RMS 대비 18 dB 아래로 섞음 | 잡음 환경에서의 자연스러움·운율 |

- **왜 쓰나**: `me` 는 내 마이크·내 방에서 녹음되어 방 울림·주파수 응답·잡음이 TTS 와 다르다. 이 차이가 "사람 쪽 단서"가 되면 튜링 결과가 음색·장비 차이를 재게 된다. 양쪽에 같은 저역통과/잡음을 걸면 그 차이가 거의 사라지고 운율·억양·리듬만 남는다. MUSHRA 표준 평가에서는 끄고, 별도 조건으로 켜서 비교하는 것을 권장한다(조건이 섞이면 결과 카드에 경고가 뜬다).
- **RMS 음량 맞추기**(기본 켬): 모든 자극을 목표 RMS 0.1(≈ −20 dBFS)로 맞춘다(게인 0.05–20배 제한). 음량 차이로 인한 편향을 막는다. 끄면 원래 음량 차이를 들을 수 있다(음량 불균형 점검용).
- 필터는 **저역통과만** 있다(전화 대역의 300 Hz 고역통과 없음). 노이즈 SNR 은 신호 RMS 기준 근사값이고, 저역통과를 같이 걸면 실제 SNR 이 달라질 수 있다.

## 6. 키보드 단축키 · 결과 내보내기

| 키 | 동작 |
| --- | --- |
| `1`–`6` | 해당 순번 자극 재생/전환 (튜링: `1`=A, `2`=B) |
| `Space` | 현재(또는 마지막) 자극 재생/일시정지 |
| `Enter` | 현재 문장 저장하고 다음 문장 |
| `A` / `B` / `U` | (튜링) A가 사람 / B가 사람 / 구분 불가 |

**결과 JSON**: `tool`, `version`, `exported_at`, `demo`, `session`(모드, 시드, 동일 열화, RMS 맞춤, 앵커 설정, 문장 수, 시스템, 완료 여부), `thresholds`, `mushra.rows[]`(문장별 자극 구성·점수·청취 여부·타임스탬프), `mushra.summary`(시스템별 평균, 숨김 참조·3.5 kHz 앵커 평균, 문장별 신뢰도), `turing.rows[]`(A/B 에 어떤 시스템이었는지·응답·정오·조건), `turing.summary`(정확도·보정 정확도·개수·`turingGrade`).

**결과 CSV**(UTF-8 BOM, Excel 호환): 헤더는 `mode,sentence_id,item,role,score_0_100,answer,human_side,correct,degradation,gain_match,demo,seed`. MUSHRA 는 자극별 한 행, 튜링은 문장별 한 행이다. 각 행에 동일 열화·RMS 맞춤·시드·데모 여부가 들어가므로 조건이 다른 행을 나눠 집계할 수 있다.

내보내기는 브라우저 다운로드로만 한다(네트워크 요청 0건).

## 7. 4층 도구 스택 (객관 지표 + 주관 평가)

| 층 | 도구 | 무엇을 보나 | 이 저장소에서의 상태 |
| --- | --- | --- | --- |
| 1. 발음 정확도(지능도) | `Whisper large-v3` + `jiwer` **공백 무시 CER** | 대본과 받아쓴 글의 문자 오류율. 범주별 비교 | [../pipeline/scripts/eval_tts.py](../pipeline/scripts/eval_tts.py) `transcribe`/`report` 가 `faster-whisper` 로 이미 제공(CER 는 자체 계산, 공백·문장부호 제거) |
| 2. 화자 유사도(음색) | `WavLM-SV` / `ECAPA-TDNN`(SpeechBrain `spkrec-ecapa-voxceleb`) **SECS** | 참조 음성과 합성 음성의 화자 임베딩 코사인 유사도 | 미구현(외부 도구) |
| 3. 자연스러움·품질·스푸핑 | `UTMOSv2` / `NISQA` / `AASIST` | MOS 예측, 신호 품질(NISQA), 안티스푸핑/합성 판별 점수 | 미구현. [TTS4ALL-eval](#10-공식-출처) 이 여러 지표를 묶어 제공 |
| 4. 주관 평가(사람) | `webMUSHRA` / `BeaqleJS` + **이 로컬 UI** | MUSHRA(ITU-R BS.1534-3)·튜링 2AFC·동일 열화에서 사람이 직접 듣고 판단 | **이 PR 의 `eval-ui/index.html`** (외부 의존 0) |

- 1–3층은 심사·스크리닝용 객관 지표이고, 최종 판단(운율·음색·억양)은 4층 사람 청취로 한다. 객관 지표가 좋아도 주관 평가가 나쁠 수 있고 반대도 가능하다.
- CER·SECS·UTMOSv2·AASIST 는 이 저장소에 구현·실행하지 않았다(외부 도구이며 위 표의 상태는 "미구현/외부"를 뜻한다).

## 8. 실전 설정 & 한국어 함정

- **음량 정규화**: 모든 자극의 체감 음량을 맞춰야 한다. UI 의 RMS 맞추기(기본 켬) 또는 `prepare_eval_set.py --normalize`(ffmpeg `loudnorm`, -16 LUFS single-pass)를 쓴다. `loudnorm` single-pass 는 2–3초 클립에서 근사이므로, 공식 보고용이면 2-pass loudnorm 이나 LUFS 측정을 따로 거쳐라.
- **길이 ≤ 10–12초**: ITU-R BS.1534-3 권장에 따라 스크립트가 12초 초과를 플래그한다. 평가 문장 세트(`eval_sentences_ko.tsv`)는 짧은 문장 위주다. 긴 문장은 나눠 녹음·합성한다. MUSHRA 앵커는 `me` 참조가 있어야 만들어진다.
- **Whisper 숫자 정규화 함정**: Whisper 는 "12만"을 "십이만" 또는 "12만"으로, 영어는 대문자·기호를 다르게 받아쓴다. CER 계산 전에 **정답·가설 양쪽을 같은 규칙으로** 정규화해라(숫자→한국어 읽기, 문장부호·공백 제거, 영문 소문자). `eval_tts.py` 의 CER 은 공백·문장부호를 제거하지만 숫자 표기 변환은 하지 않는다. 숫자·영어 범주(`n01`–`n05`, `e01`–`e05`)는 CER 이 튀면 원문을 직접 보라.
- **공백 무시 CER**: 한국어 띄어쓰기는 관례적이라 공백을 그대로 두면 CER 이 부풀려진다. `jiwer` 를 쓸 때도 CER 전에 양쪽 공백을 제거해라(참고: `jiwer.cer(ref_nospace, hyp_nospace)`).
- **Whisper 전사 실패**: `beam_size=1` 은 멀쩡한 사람 음성도 빈칸으로 돌려주는 일이 있었다(`eval_tts.py` 는 `beam_size=5`).
- **앵커 필터 주의**: 실시간 앵커는 Web Audio biquad 12단(24차 Butterworth)이고, ffmpeg 사본도 같은 Q 로 만든 12단 `lowpass` 다. 이론 감쇠(4 kHz −29 dB, 4.5 kHz −54.9 dB)은 BS.1534-3 마스크(25 dB/50 dB)를 만족하지만, 공식 필터의 통과대역 리플(±0.1 dB) 규격까지 측정기로 확인한 것은 아니다. 앵커를 바꾸면 표준 앵커와의 비교는 별도 보고 대상이다.
- **MUSHRA 에서 동일 열화를 켜면** 앵커·숨김 참조의 점수 분포가 표준 조건과 달라진다. 신뢰도 기준은 끄기(표준) 조건에서 해석한다.
- **청취 환경**: 같은 헤드폰·같은 볼륨·조용한 방에서. 여러 청취자가 같으면 시드를 바꿔 순서 균형을 맞춘다. 한 사람의 결과는 예비이며, 표준에 가까운 결론은 경험 있는 청취자 10–20명 집계로 낸다.
- **`me` 폴더**는 평가 문장 30개를 직접 읽은 녹음이다(학습에 넣지 않은 문장). `data/eval/me`, `data/eval/base`, `data/eval/tuned` 경로는 [pipeline/README.md](../pipeline/README.md) 6.2절과 같다.

## 9. 성공 기준 표 (제안 — 이 도구로 아직 측정하지 않음)

| 단계 | 세트·도구 조건 | MUSHRA (신뢰도 통과 문장) | 블라인드 튜링 2AFC | CER (Whisper large-v3, 공백 무시) |
| --- | --- | --- | --- | --- |
| **MVP** | 30문장 `me`/`base`/`tuned` 준비, 누락 0, 12초 초과 0, 매니페스트 생성 | 1인 예비 청취에서 숨김 참조 ≥ 90·3.5 kHz 앵커 ≤ 10 통과, `base` 기록 | 30문장 1회 기록 존재 | `me`·`base` CER 표 기록 |
| **실사용** | 같은 세트로 반복 측정, 다수 청취자 | `tuned` 평균이 `base`보다 높고(차이의 근거 기록), 신뢰도 통과율 ≥ 80% | 정확도 < 75% (사람이 아직 구분) | `tuned` CER 이 `base`보다 낮고 3% 내외 |
| **튜링급** | 다수 청취자·여러 시드, 동일 열화 조건 포함 | 숨김 참조와 `tuned` 의 차이가 신뢰구간에서 분리되기 어려움 | **정확도 ≤ 60%** (50% = 구분 불가) | CER 2% 내외 이하 (참고: MagpieTTS ko 2.69%) |

수치는 방향을 정하기 위한 제안 기준이며, 이 저장소에서 실제 사람·TTS 청취로 검증한 값이 아니다.

## 10. 공식 출처

- **ITU-R BS.1534-3** (2015-10): *Method for the subjective assessment of intermediate quality level of audio systems* — <https://www.itu.int/rec/R-REC-BS.1534-3-201510-I/en> (PDF: <https://www.itu.int/dms_pubrec/itu-r/rec/bs/R-REC-BS.1534-3-201510-I!!PDF-E.pdf>). 3.5 kHz 표준 앵커·7 kHz 중간 앵커, 사후 스크리닝(90점·15% 규칙), 청취자 10–20명.
- **audiolabs/webMUSHRA** — <https://github.com/audiolabs/webMUSHRA>. 브라우저 MUSHRA 구현(`createAnchor35`/`createAnchor70`, `switchBack` 등).
- **TTS4ALL-eval** — <https://git-lium.univ-lemans.fr/jsalt2025/wp1/tts4all_eval>. CER/WER, UTMOSv2, AASIST, 화자 유사도, 운율(F0 expressivity), 어절 공간 등 다면 평가 툴킷.
- **NVIDIA MagpieTTS Multilingual 357M** — <https://huggingface.co/nvidia/magpie_tts_multilingual_357m>. 한국어 포함 12개 언어, CER·SSIM 표(ko CER 2.69%, v2607).
- (보조) **jiwer** — <https://github.com/jitsi/jiwer>; **SpeechBrain ECAPA-TDNN** — <https://github.com/speechbrain/speechbrain>.

## 11. 확인한 것 / 확인하지 않은 것

**확인한 것**
- `python3 -m unittest discover -s eval-ui/scripts -p "test_*.py" -v` — 23개 통과(Python 3.12.16, Node 22 로 CORE·전체 스크립트 구문 검사와 순수 함수 단언, ffmpeg n9.0.2 로 앵커·정규화·동일 열화 사본 생성과 감쇠 측정).
- ffmpeg 앵커 실측: 3.5 kHz 앵커에서 4.2 kHz 톤 −45.4 dB 감쇠·300 Hz −0.01 dB, 7 kHz 앵커에서 9 kHz 톤 95% 이상 감쇠(합성 PCM WAV 기준).
- headless Chromium(Playwright, 1360×1050) 스모크: 데모 5문장 MUSHRA(무작위 순서 5자극), 재생 중 전환·`Space` 일시정지/재개·숫자키 전환, CQS 라벨, 미청취 가드, 신뢰도 5/5(숨김 참조 96·3.5 kHz 앵커 4), 모드 2 튜링 A/B 전환·구분 불가·정확도 75%·보정 70%, 동일 열화 3.5 kHz/7 kHz/noise18 재생, JSON·CSV 내보내기(5+5행, CSV 31줄), 매니페스트+WAV 파일 불러오기(7개 매칭)와 실시간 앵커 필터 재생, 콘솔·페이지 오류 0건. 데스크톱 스크린샷은 작업 환경의 `.scratch/eval-ui-smoke.png` 에만 있고 저장소에 커밋하지 않는다.
- `file://` 로 연 페이지에서 `setInputFiles` 로 파일을 넣는 경로를 확인했다(OS 파일 선택 대화상자 자체는 확인하지 않음).

**확인하지 않은 것**
- **실제 사람 목소리·실제 TTS 음성으로 청취 평가를 하지 않았다**(사람 귀 청취 0회). 데모는 코드로 합성한 참고음이고, 테스트 WAV 도 합성 사인파다.
- 실제 오디오 하드웨어·Windows/macOS Chrome·Edge·Safari·Firefox 에서의 소리·지연·호환성을 확인하지 않았다(headless Chromium 만).
- 실시간 앵커 필터(Web Audio `BiquadFilterNode` 12단)의 실제 주파수 응답은 이론 계산으로 설계했을 뿐 브라우저에서 오프라인 측정하지 않았다. 실측한 것은 ffmpeg 사본의 감쇠뿐이다.
- 약한 노이즈(SNR ~18 dB)의 실제 SNR 은 신호 RMS 기준 근사이고, 저역통과와 함께 걸 때의 SNR·체감은 측정하지 않았다.
- 다인 MUSHRA 청취·통계(평균·신뢰구간·청취자 제외)는 이 도구에 없다(1인 세션 기록·내보내기만).
- `--normalize`(single-pass loudnorm)의 실제 LUFS 정확도는 측정하지 않았다.
- 4층 스택 중 Whisper/jiwer, WavLM-SV/ECAPA-TDNN, UTMOSv2/NISQA/AASIST 는 이 저장소에서 구현·실행하지 않았다.
- 세션 도중 동일 열화 조건을 바꾸면 각 결과 행에 조건이 기록되고 혼합 경고가 뜨지만, 조건별 분리 집계는 직접 나눠서 해야 한다.
- 성공 기준 표의 수치는 제안이며 실측 근거는 아직 없다.
