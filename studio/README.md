# 선형 파이프라인 스튜디오 (`studio`)

한국어 TTS·VC 준비를 **0 → 1 → 2 → 3 → 4 → 5** 순서로 잇는 로컬 허브입니다. 단일 HTML 화면, 관계형 메타데이터(`pipeline_bundle.json`) CLI, 선택적 경량 HTTP 브리지로 구성되며 **Gradio·Starlette·FastAPI 없이** Python 3 표준 라이브러리만 씁니다. `studio/index.html`은 외부 CDN·npm·서버 없이 `file://`에서 열립니다.

> 기준일: 2026-12-23(KST). 이 모듈은 PR #4에서 **독립 모듈**로 먼저 추가했습니다. `recorder/`·`eval-ui/`와 `pipeline/03-docker-windows-quickstart.md`는 이 PR에서 고치지 않았고, 흩어진 도구를 한 진입점으로 묶는 작업은 **PR #5**에서 할 예정입니다.

## 0. 구성 파일

| 파일 | 역할 |
| --- | --- |
| [`index.html`](index.html) | 단일 HTML/CSS/Vanilla JS 선형 스튜디오 UI. 단계별 Entry Gate 배지, `Import JSON`·`Export JSON`·`Skip / 해제`, 관계형 아티팩트 표, 8GB 안전 기본값의 드라이런 명령 미리보기, 데모 번들, 선택적 브리지 상태 확인. 순수 함수는 `/* CORE_START */` … `/* CORE_END */` 구획에 있습니다. |
| [`scripts/bundle_cli.py`](scripts/bundle_cli.py) | `pipeline_bundle.json` CLI(Python 3 표준 라이브러리). `init`·`add`·`import-recordings`·`export-stage`·`merge`·`validate`·`plan-commands`. |
| [`bridge.py`](bridge.py) | 선택적 경량 HTTP 브리지(`http.server`만 사용). `/health`, `/api/plan`, `/api/validate-bundle`, `/api/gsv/status`. 기본 `127.0.0.1` 바인딩, 명령 미실행. |
| [`engine-console.html`](engine-console.html) | 독립 동적 옵션 패널. 컨트롤러 `GET /api/engines`의 `capabilities` + JSON Schema만으로 폼을 그리고 엔진을 바꾸면 통째로 다시 그린다. 외부 CDN·빌드 0. 폼 로직은 [`engine-console.js`](engine-console.js) 를 워크벤치와 공유한다. 경계 설계는 [`docs/architecture-boundaries.md`](../docs/architecture-boundaries.md) |
| [`workbench.html`](workbench.html) · [`workbench.js`](workbench.js) | 심화 워크벤치(9880 `/workbench/`). 4탭 셀(`?tab=engine|dataset|training|eval`): ① Engine Console(엔진 헬스·동적 옵션·프리셋·미리듣기), ② Voice Spec & Dataset QC(화자 스펙·품질(11항목)·take 이력(실패 중심 요약 기본 · 품질 라벨 hover/focus 툴팁 · `재녹음` → 우측 측면 재녹음 패널)·스냅샷·번들 게이트·`recordings.jsonl` 가져오기), ③ Training & Experiments(사전 학습 모델 프로필 `v2ProPlus`/`v5-turbo`/`v5-dev`와 Zero-Shot·파인튜닝 모드 선택·로컬 가중치 누락 안내·v5 Zero-Shot 전용 배지와 파인튜닝 옵션 비활성화·`canary.json` 파라미터 읽기 전용·학습 시작/중지·실행 이력·로그·중간 체크포인트 미리듣기와 되감기), ④ Eval & Canary(같은 프로필 선택·모델 목록의 프로필/모드 열·자동 게이트·회귀 지표·청취 요약·카나리 10→50→100·승격/롤백·서빙·요청 통계·권장 회귀 조치와 1클릭 GPU 프로브). GPU를 쓰는 버튼은 사람이 누를 때만 돈다 |
| [`lab.html`](lab.html) · [`lab.js`](lab.js) | 녹음 점검부터 배포까지 한 화면에서 하는 통합 워크벤치(9880 `/lab/`). 학습 옵션 폼은 `GET /api/training/schema` 의 `json_schema` 만 보고 그린다. 쓰는 법은 [`docs/docker.md`](../docs/docker.md#통합-워크벤치-lab) |
| [`settings-schema.js`](settings-schema.js) | 학습 설정 검사. JSON Schema 로 Zod 의 `.strict()` 검사를 만들고, JSON 글의 문제를 줄과 항목으로 알려 준다. 서버와의 일치는 [`scripts/test_settings_contract.py`](../scripts/test_settings_contract.py)가 [`settings_harness.js`](scripts/settings_harness.js)로 확인한다 |
| [`epochs.js`](epochs.js) | 통합 워크벤치의 에포크 비교, 미리듣기, 후보 만들기 |
| [`vendor/`](vendor/) | 브라우저에 싣는 Zod 한 파일과 라이선스. `npm ci && npm run vendor` 로 다시 만든다 |
| [`run-checkpoints.js`](run-checkpoints.js) | ③ 체크포인트 표가 쓰는 API 호출(`GET /api/runs/<id>/checkpoints`, `POST …/<쌍>/preview`·`/rewind`) |
| [`dataset-recorder.js`](dataset-recorder.js) | ② take 이력의 측면 재녹음 패널(PiP / Side Drawer). 페이지를 떠나지 않고 녹음 시작·정지 → Mono 16-bit WAV → `POST /api/dataset/quality-check` 11항목 즉시 판정 → 저장(`/api/recordings/…`) → take 이력 자동 갱신, `다음 실패 문장` 이동. 전용 녹음기 화면(`/recorder/?set=eval`)은 그대로 둔다 |
| [`connect-legacy.js`](connect-legacy.js) | 서버 모드 `/studio/legacy/` 에서만 주입되는 어댑터. deprecated 배너, 상대 링크 재배선(`../recorder/`→`/recorder/`, `../eval-ui/`→`/eval/`, N4), `recordings.jsonl` Import 를 `POST /api/bundle/import-recordings` 로 서버에 위임(M6). 원본 `index.html` 은 패치하지 않는다(`file://` 오프라인 번들 도구 보존) |
| [`ui-state.js`](ui-state.js) | 두 모드·녹음기·평가 화면이 공유하는 UI 상태(`localStorage["korean-tts-kit-ui-v1"]`, 옛 `korean-tts-kit-recorder-v1-<종류>` 읽기 호환). 계약: [`schema/ui-state.schema.json`](schema/ui-state.schema.json) |
| [`schema/`](schema/) | 공유 데이터 계약 문서: `recording-row.schema.json`(recordings.jsonl 행 v1) · `ui-state.schema.json` |
| [`scripts/test_studio.py`](scripts/test_studio.py) | `unittest`. CLI·브리지·HTML 정적 검사 + Node.js가 있으면 CORE 순수 함수·구문 검증과 ③·④ 버튼 동작(`scripts/workbench_harness.js`, 가짜 DOM). |
| [`.gitignore`](.gitignore) | `__pycache__/`, `*.pyc`, `*.wav`, `data/` |

### 왜 Gradio·Starlette를 피했나

GPT-SoVITS의 WebUI(1A 포맷팅·1B 미세조정·1C 추론)는 **그대로 GPT-SoVITS 것을 씁니다**. 이 리포의 녹음기·평가 UI는 이미 단일 HTML로 만들어져 있고, 여기에 또 다른 웹 프레임워크(Gradio·Starlette·FastAPI)를 얹으면 의존성 설치·버전 충돌(예: `starlette<1.0.0` 이슈, PR #2)·컨테이너 크기만 늘어납니다. 그래서 화면은 **파일 하나**, 파일 조작·검증은 **표준 라이브러리 CLI**, 기계 간 연결이 필요할 때만 **표준 라이브러리 HTTP 브리지**를 쓰는 세 겹 구조로 나눴습니다. 브리지는 선택 사항이며 없어도 전부 동작합니다.

## 1. 선형 7단계 흐름 (0 → 1 → 2 → 3 → 4 → 5)

| 단계 | 이름 | 쓰는 도구(지금은 독립 탭/CLI) | 산출물 | Skip |
| --- | --- | --- | --- | --- |
| **0** | 대본 준비 | `pipeline/scripts/prepare_prompts.py` | `prompts.jsonl`·`prompts.tsv`, 번들의 `prompts[]` | 가능 |
| **0-1** *(선택)* | 슬라이싱 · 노이즈 제거 (UVR5) | GPT-SoVITS WebUI UVR5 탭 | 처리된 음성(있을 때만 `source_stage: "0-1"`) | **기본 Skip 대상.** `<details><summary>`로 접혀 있음(닫힘 기본) |
| **0-2** *(선택)* | ASR 전사 · 교정 (Whisper) | `pipeline/scripts/eval_tts.py transcribe`·`report` | 교정 메모(있을 때만 `source_stage: "0-2"`) | **기본 Skip 대상.** `<details><summary>`로 접혀 있음(닫힘 기본) |
| **1** | 녹음 · 불량 검증 | [`recorder/`](../recorder/README.md) (독립 탭) + `bundle_cli.py import-recordings` | `role: "me"` 아티팩트·`recordings.jsonl` | 가능 |
| **2** | 매니페스트 · 누수 방지 분할 | `pipeline/scripts/build_dataset_manifest.py` + `bundle_cli.py` | `split`(train/val)이 붙은 `role: "me"` 아티팩트. **Machine A Export 지점** | 가능 |
| **3** | 포맷 · 학습 (1A/1B) | GPT-SoVITS WebUI (`webui.py ko_KR`) + `plan-commands` | 학습 결과. **Machine B Import 지점** | 가능 |
| **4** | 기준선 · 합성 (1C / `api_v2.py`) | `api_v2.py` + `pipeline/scripts/eval_tts.py synth` | `role: "base"`·`"tuned"` 아티팩트 | 가능 |
| **5** | 블라인드 평가 | [`eval-ui/`](../eval-ui/README.md) (독립 탭) | 평가 결과·앵커(`anchor_3k5`·`anchor_7k`) | 가능 |

- **0-1·0-2는 삭제하지 않았습니다.** `<details><summary>` 안에 접혀 있고, 버튼으로 펼치거나 `Skip / 해제`로 건너뜁니다. 직접 3–10초씩 녹음하는 경로는 두 단계를 건너뜁니다.
- 모든 단계 카드에 **Entry Gate 배지**(`준비됨` / `미충족` / `건너뜀` / `완료`), **`Import JSON`**, **`Export JSON`**, **`Skip / 해제`**, 관계형 아티팩트 표(`prompt_id`, `take`, `role`, `speaker_id`, `group_id`, `parent_id`, `status`, `sha256` + `split`)가 있습니다.

### 1.1 Entry Gate 규칙 (UI와 CLI가 같은 규칙)

`accepted` 또는 `verified` 상태를 **쓸 수 있는(usable)** 아티팩트로 봅니다. `rejected`는 완료 판정에서 빠집니다.

| 단계 | 입장 조건(entry) | 완료(done) |
| --- | --- | --- |
| `0` | 항상 | `prompts[]`에 항목이 있거나 `source_stage: "0"` 아티팩트가 있음 |
| `0-1` | `0`이 완료 또는 건너뜀 | `source_stage: "0-1"` 아티팩트가 있음 |
| `0-2` | `0`이 완료 또는 건너뜀 | `source_stage: "0-2"` 아티팩트가 있음 |
| `1` | `0`이 완료 또는 건너뜀 | usable `role: "me"` 아티팩트(`source_stage: "1"`)가 있음 |
| `2` | `1`이 완료 또는 건너뜀 | 번들 검증 오류 0건 + usable `role: "me"` 아티팩트에 `split`(train/val)이 있음 |
| `3` | `2`가 완료 또는 건너뜀 | `source_stage: "3"` 아티팩트 또는 `stages["3"].completed` |
| `4` | `3`이 완료 또는 건너뜀 | usable `role: "base"`/`"tuned"` 아티팩트(`source_stage: "4"`)가 있음 |
| `5` | `4`가 완료 또는 건너뜀 | `source_stage: "5"` 아티팩트 또는 `stages["5"].completed` |

배지는 `skipped` → **건너뜀**, `done` → **완료**, `entry` 충족 → **준비됨**, 그 밖은 **미충족** 순서로 정해집니다. 즉 `2` 단계에서 train/val 누수가 검출되면 완료가 취소되고 검증 오류 패널에 이유가 뜹니다.

## 2. `pipeline_bundle.json` 구조

```json
{
  "format": "korean-tts-kit-pipeline-bundle",
  "version": 1,
  "created_at": "2026-12-23T00:00:00Z",
  "updated_at": "2026-12-23T00:00:00Z",
  "label": "",
  "prompts": [
    { "prompt_id": "p0001", "text": "…", "license": "CC-BY-4.0", "group_id": "g-p0001" }
  ],
  "stages": {
    "0": { "skipped": false, "completed": false },
    "0-1": { "skipped": true, "completed": false },
    "0-2": { "skipped": true, "completed": false },
    "1": { "skipped": false, "completed": false },
    "2": { "skipped": false, "completed": false },
    "3": { "skipped": false, "completed": false },
    "4": { "skipped": false, "completed": false },
    "5": { "skipped": false, "completed": false }
  },
  "artifacts": [
    {
      "id": "me:p0001:t2",
      "prompt_id": "p0001",
      "take": 2,
      "role": "me",
      "speaker_id": "speaker1",
      "group_id": "g-p0001",
      "source_stage": "1",
      "sha256": "…64자리 소문자 hex 또는 null…",
      "parent_id": "me:p0001:t1",
      "status": "accepted",
      "split": "train",
      "path": "data/recordings/read_p0001_take02.wav"
    }
  ]
}
```

| 필드 | 허용값·규칙 |
| --- | --- |
| `role` | `me` · `base` · `tuned` · `anchor_3k5` · `anchor_7k` (그 외는 거부) |
| `status` | `pending` · `accepted` · `rejected` · `verified` |
| `source_stage` | `0` · `0-1` · `0-2` · `1` · `2` · `3` · `4` · `5` |
| `take` | 1 이상의 정수 |
| `group_id` | 누수 방지 묶음. 같은 `group_id`가 train과 val에 동시에 들어가면 오류 |
| `parent_id` | null 또는 존재하는 아티팩트 `id`. 없는 id·자기 자신·순환은 거부 |
| `sha256` | 64자리 소문자 hex 또는 null. 로컬 파일이 있으면 CLI가 자동 기록(`--no-hash`로 생략 가능) |
| `split` | `train` · `val` · null. 같은 `prompt_id`가 train/val에 나뉘어도 오류 |
| `id` | 비어 있지 않고 공백 없는 유일한 문자열. 기본 규칙 `{role}:{prompt_id}:t{take}` |
| `(prompt_id, take, role)` | 중복 금지 |

검증 오류 코드: `invalid_format`, `invalid_version`, `invalid_role`, `invalid_status`, `invalid_source_stage`, `invalid_take`, `missing_field`, `duplicate_artifact`, `duplicate_id`, `broken_parent`, `self_parent`, `parent_cycle`, `group_leakage`, `prompt_leakage`, `invalid_sha256`, `invalid_split`, `invalid_prompt`, `duplicate_prompt`, `invalid_stage`, `invalid_stage_state`. 경고: `missing_sha256`(메타데이터 전용), `unknown_prompt`.

## 3. 실행 방법

### 3.1 UI (`file://` 또는 로컬 HTTP)

`studio/index.html`을 Chrome 또는 Edge로 연다. **데모 번들 불러오기**를 누르면 실제 파일 없이 모든 Entry Gate·`Import`/`Export`/`Skip`·관계형 `parent_id` 링크를 바로 시험할 수 있습니다. 데모의 `0-1`·`0-2`는 접혀 있고 `건너뜀` 상태이며, 펼쳐서 `Skip / 해제`를 누르면 배지가 `준비됨`↔`건너뜀`으로 바뀝니다.

- **Export JSON**(단계별): 그 단계 이하의 `source_stage` 아티팩트만 담은 `pipeline_bundle_stage_<N>.json`을 내려받습니다(다운로드만 하고 네트워크로 보내지 않음).
- **Import JSON**(단계별): 파일을 골라 현재 번들에 병합합니다. 같은 키가 같은 내용이면 건너뛰고, 다르면 `artifact_conflict`로 거부합니다.
- **브리지 상태 확인**: 단계 4의 선택 기능입니다. 체크박스는 **기본 꺼짐**이고, `file://`에서는 아예 비활성화됩니다(CORS는 localhost 오리진만 허용). 켠 상태에서 `bridge.py`를 로컬 HTTP로 띄웠을 때만 `http://127.0.0.1:8765/health`를 버튼으로 확인합니다. 페이지를 여는 것만으로는 네트워크 요청이 0건입니다.

### 3.2 `bundle_cli.py`

모든 명령은 리포 루트에서 실행합니다(Linux·macOS·WSL2는 `python3`).

```bash
# 빈 번들 (선택 단계 0-1·0-2는 건너뜀으로 시작)
python3 studio/scripts/bundle_cli.py init --out pipeline_bundle.json --skip 0-1 --skip 0-2

# 녹음기 산출물(recordings.jsonl) 가져오기 + group_id 단위 train/val 분할
python3 studio/scripts/bundle_cli.py import-recordings \
  --bundle pipeline_bundle.json --recordings data/recordings/recordings.jsonl \
  --media-dir data/recordings --split-ratio 0.1 --seed 42

# 검증 (오류면 종료 코드 1, --json 이면 게이트까지 JSON)
python3 studio/scripts/bundle_cli.py validate --bundle pipeline_bundle.json

# Machine A: 단계 2까지 내보내기
python3 studio/scripts/bundle_cli.py export-stage --bundle pipeline_bundle.json --stage 2 --out stage2_export.json

# Machine B: 빈 번들에 합치기
python3 studio/scripts/bundle_cli.py merge --base machine_b.json --add stage2_export.json

# 드라이런 명령 미리보기 (아무것도 실행하지 않음)
python3 studio/scripts/bundle_cli.py plan-commands --bundle machine_b.json --runtime docker
```

| 부명령 | 하는 일 |
| --- | --- |
| `init --out FILE [--label TEXT] [--skip STAGE] [--overwrite]` | 빈 번들을 만든다. 기존 파일은 `--overwrite` 없이는 거부(종료 코드 2) |
| `add --bundle FILE --prompt-id P --take N --role R ... [--split train\|val] [--parent-id ID] [--path FILE] [--no-hash]` | 아티팩트 하나 추가. 로컬 파일이 존재하면 `sha256` 자동 기록. `--text`를 주고 프롬프트가 없으면 `prompts[]`에도 추가 |
| `import-recordings --bundle FILE --recordings recordings.jsonl [--stage 1] [--media-dir DIR] [--no-hash] [--split-ratio 0.1] [--seed 42]` | 녹음기 `recordings.jsonl`을 `role: "me"` 아티팩트로 가져온다. `status`/`accepted` 매핑, `group_id` 기본값 `g-<prompt_id>`, 프롬프트 자동 등록 |
| `export-stage --bundle FILE --stage S --out FILE [--overwrite]` | 단계 `S` 이하 `source_stage` 아티팩트만 담은 이동용 번들(`export.stage` 메타 포함) |
| `merge --base FILE --add FILE [--out FILE] [--overwrite]` | 다른 PC의 번들을 합친다. 동일 중복은 건너뛰고 다른 내용은 충돌(종료 코드 1) |
| `validate --bundle FILE [--json]` | 형식·role·부모 참조·중복·train/val 누수 검사 + 단계별 게이트 출력 |
| `plan-commands --bundle FILE [--runtime docker\|windows] [--batch-size 1] [--no-half] [--json]` | 1A/1B/`api_v2.py`/`eval_tts.py` **드라이런 문자열** 출력. 명령을 실행하지 않는다 |

종료 코드: `0` 성공, `1` 검증 실패·병합 충돌, `2` 입력·사용법 오류.

### 3.3 Machine A → Machine B 인계 순서

1. **Machine A** (녹음한 PC): `init` → `import-recordings --split-ratio 0.1 --seed 42`(또는 `add --split`) → `validate` → `export-stage --stage 2 --out stage2_export.json`.
2. 파일을 **Machine B**로 옮긴다(USB·스크랩·비공개 공유 중 편한 방법; 음성은 리포에 넣지 않는다).
3. **Machine B** (GPU 학습 PC): `init --out machine_b.json` → `merge --base machine_b.json --add stage2_export.json` (또는 UI 단계 3의 `Import JSON`). 단계 2가 완료로 바뀌고 단계 3이 `준비됨`이 된다.
4. `plan-commands --bundle machine_b.json`으로 8GB 안전 기본값(`batch_size=1`, `is_half=true`)이 적힌 1A/1B 명령을 복사해 GPT-SoVITS WebUI에서 직접 실행한다.

### 3.4 `bridge.py` (선택 · 읽기 전용)

```bash
python3 studio/bridge.py --port 8765 --bundle pipeline_bundle.json --gsv-api http://127.0.0.1:9880
```

| 메서드·경로 | 응답 |
| --- | --- |
| `GET /health` | `{ok: true, service, version, mode: "dry-run"\|"live", gsv_api: {url, checked, reachable}, bundle: {path, exists}}` |
| `GET /api/plan` | `bundle`를 검증하고 단계 3·4 드라이런 계획을 돌려준다. 번들이 없으면 404 |
| `POST /api/validate-bundle` | 본문 `pipeline_bundle.json`(또는 `{"bundle": …}`)을 검증해 `valid`·`errors`·`warnings`·`gates` 반환 |
| `POST /api/gsv/status` | 본문 `{"api": "http://127.0.0.1:9880", "timeout": 1.5}`로 `api_v2.py` 도달성 확인. 루프백 주소만, 타임아웃 `0.1–5초`, 예외 없이 `{ok, reachable, status, error}` |

보안 경계:

- 기본 바인딩은 **`127.0.0.1`**. 다른 호스트는 `--allow-remote`를 명시해야 하며 기본은 거부합니다.
- 정적 파일을 제공하지 않습니다. 허용 경로 외에는 404, `..`·`%2e`·`%2f`·`\`가 들어간 경로는 400입니다.
- CORS는 `http://localhost`·`http://127.0.0.1` 오리진만 그대로 되돌려 주며 `*`를 쓰지 않습니다. `Origin: null`(file://)은 허용하지 않으므로 UI의 브리지 확인은 `file://`에서 꺼집니다.
- **HTTP 요청 본문의 명령을 절대 실행하지 않습니다.** `subprocess`·`os.system`·`eval`·`exec`를 쓰지 않고, `plan-commands`가 만든 문자열을 응답으로 돌려줄 뿐입니다.
- `/api/gsv/status`는 루프백 HTTP(S) 주소만 확인합니다(SSRF 방지). 환경 프록시를 타지 않도록 `ProxyHandler({})`를 씁니다.
- 요청 본문 상한 2 MiB(초과 시 413), JSON 오류 400, 미지원 메서드 405.

### 3.5 `engine-console.html` — 3계층 경계 동적 옵션 콘솔 (독립 패널)

`index.html`을 건드리지 않고 추가한 독립 HTML 파일입니다. 컨트롤러(`controller/app.py`)를 켠 뒤
`file://`에서는 주소를 확인하고 **엔진 목록 불러오기**를 누르거나, 로컬 HTTP로 열 때 `?api=http://127.0.0.1:8000`을 붙여 자동으로 불러옵니다.

- `GET /api/engines`가 준 `capabilities.styles`로 스타일 드롭다운을, `options_schema`로 옵션 폼을 만듭니다(`boolean`→토글, `enum`→드롭다운, `number`/`integer`→숫자·슬라이더, `string`→텍스트, `description`→보조문구, `x-group`→묶음, `x-advanced`→접힌 `<details>`).
- 엔진 드롭다운을 바꾸면 폼이 통째로 다시 그려지고, 엔진별 입력값은 화면 메모리에만 보관합니다.
- `POST /v1/synthesize`로 `{text, style, engine, options}`를 보내 받은 WAV를 `<audio>`로 재생합니다. 토큰을 넣으면 `Authorization: Bearer`로 보냅니다(저장하지 않음).
- UI는 엔진 ID와 엔진 고유 옵션 이름을 모릅니다. 서버·경계 코드는 [`docs/architecture-boundaries.md`](../docs/architecture-boundaries.md)와 [`engines/test_boundaries.py`](../engines/test_boundaries.py) 참고.

## 4. 테스트

```bash
python3 -m unittest discover -s studio/scripts -p "test_*.py" -v
python3 -m unittest discover -s engines -p "test_*.py" -v
python3 -m unittest discover -s pipeline/scripts -p "test_*.py"
python3 -m unittest discover -s recorder/scripts -p "test_*.py"
```

- `test_studio.py`는 CLI 13개·브리지 8개·HTML 정적 5개·Node CORE 3개(총 29개)를 검사합니다. Node.js가 없으면 CORE 실행 검증 3개만 건너뛰고 나머지는 그대로 통과합니다.
- 브리지 테스트는 `make_server("127.0.0.1", 0, …)`로 빈 포트를 열어 `/health`·`/api/plan`·`/api/validate-bundle`(정상/오류/413)·`/api/gsv/status`(가짜 HTTP 서버로 도달, 닫힌 포트로 거부, 응답 없는 소켓으로 타임아웃, 비루프백 거부)·CORS·경로 순회·미지원 메서드를 확인하고, AST로 `subprocess`/`eval`/`exec` 부재를 검사합니다.

## 5. 확인한 것 / 확인하지 않은 것

**확인한 것**

- 2026-12-23 이 작업 환경(Python 3.12.16, Node 22.24.0): `studio` 29개 통과, `pipeline` 64개 통과, `recorder` 18개 통과.
- headless Chromium(1360×1050, `file://`) 스모크: 데모 번들 로드, 8개 게이트(`완료`·`건너뜀`·`준비됨`·`미충족`) 표시, `0-1`·`0-2` `<details>` 기본 닫힘·펼치기·`Skip`↔`해제` 토글, 관계형 아티팩트 표(headers 8종+`split`, `parent_id` 링크), 드라이런 명령 미리보기 기본값(`batch_size=1`, `is_half=true`, docker `-a 0.0.0.0 -p 9880`)과 옵션 반영, 단계 2 Export 다운로드, 초기화 후 빈 번들에 단계 3 Import(4개 추가·`준비됨`), 전체 번들 Export, 브리지 체크박스가 `file://`에서 꺼짐·비활성, 콘솔·페이지 오류 0건. 스크린샷은 작업 환경의 `.scratch/studio-smoke.png`에만 있고 저장소에 커밋하지 않습니다.
- 브리지 보안 단위 테스트: 기본 `127.0.0.1`, 비루프백 거부, CORS 와일드카드 없음·localhost만, 경로 순회 400/404, `$(touch …)` 같은 문자열을 넣어도 부작용 파일이 생기지 않음, `gsv_api`는 루프백 주소만, 타임아웃 시 예외 없이 `reachable: false`.

**확인하지 않은 것**

- **실제 1A/1B GPU 학습을 실행하지 않았습니다.** `plan-commands`와 UI의 명령 미리보기는 문자열만 만들며, 이 PC·Docker에서 돌려 보지 않았습니다.
- **실제 `api_v2.py` 서버에 연결하지 않았습니다.** `/api/gsv/status`의 도달 확인은 테스트용 가짜 HTTP 서버와 닫힌 포트·응답 없는 소켓으로만 확인했습니다.
- **실제 사람 녹음·`recordings.jsonl`로 전체 흐름을 돌려 보지 않았습니다.** 합성 JSON과 더미 파일로만 확인했습니다.
- 브리지를 Docker 컨테이너 안에서 띄워 호스트 UI와 연결하는 동작은 확인하지 않았습니다(`file://` CORS 차단 때문에 로컬 HTTP가 필요하며, 이 배치는 PR #5 범위).
- Windows·macOS의 Chrome·Edge·Safari·Firefox 렌더와 파일 선택 대화상자 자체는 확인하지 않았습니다(headless Chromium과 `setInputFiles`만).
- GPT-SoVITS WebUI 1A/1B의 명령은 `pipeline/02-disentanglement-and-training.md`와 `pipeline/03-docker-windows-quickstart.md`의 문서 근거를 따랐고, 공식 CLI 플래그를 새로 확인하지는 않았습니다(WebUI 사용 경로이므로).
- `recorder/`·`eval-ui/`를 한 진입점으로 묶는 PR #5 통합은 하지 않았습니다.
