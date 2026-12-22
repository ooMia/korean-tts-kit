# TIL PR 78 토론 사본

**ai/playbooks: TTS·VC 로컬 녹음 UI PoC와 최악 불량 게이트 스크립트**

[원본 PR](https://github.com/oomia-dev/TIL/pull/78)의 본문과 토론을 2026-12-22에 그대로 옮긴 것이다. 당시 상태는 열림, 마지막 커밋은 `e55cb1fecdaa013257ea1e9cda66bd6d86531bf174dd19f229f85417e11d7186` 였다. 인용 표시(`>`) 안은 원문이며 고치지 않는다.

## 본문 — oomia-dev, 2026-12-22 18:32 KST

> agent: pickle-dot
>
> ## 요약
>
> `ai/playbooks/tts-vc-recorder/` 에 사용자가 승인한 **로컬 TTS·VC 녹음 UI/UX PoC**를 새로 추가했습니다. PR #69(`tts-voice-spec`)와 PR #77(`tts-vc-pipeline`)은 건드리지 않았고, `origin/main` 기준 새 브랜치 `ai/playbook-tts-vc-recorder`에서 작업했습니다.
>
> - **단일 HTML 녹음기(`recorder/index.html`)**: 외부 CDN·빌드·백엔드·npm 설치 0개. `file://`로 열거나 `python3 -m http.server`로 띄워 바로 쓴다. 한국어 반응형 UI이며 녹음·분석·저장은 브라우저 안에서만 처리한다.
> - **녹음 전 방 체크**: 3초 침묵으로 배경 소음(RMS dBFS)을 재고, 3초 테스트 발성의 피크·RMS·추정 SNR을 계산해 `좋음` / `주의` / `재조정 필요` 신호등과 마이크 거리·소음원·입력 게인 힌트를 보여 준다.
> - **대본 관리·자동 파일명**: `prompts.jsonl` / `prompts.tsv`(PR #77 헤더 포함)와 내장 샘플 5문장을 읽고, `{purpose}_{prompt_id}_take{NN}.wav` 파일명을 자동 생성한다. `read`/`shadow` 목적별·문장별로 take가 자동 증가하고 기존 take를 `accepted`/`rejected`로 보존하며 덮어쓰지 않는다. `recordings.jsonl` 매니페스트를 자동 다운로드한다(UTC 타임스탬프, `prompt_id`, `purpose`, `take`, `filename`, `audio`, `text`, `speaker`, `language`, `duration_sec`, `sample_rate`, `channels`, `license`, `status`, `accepted`, `quality_gate`).
> - **최악 불량 게이트**: Web Audio API로 PCM을 직접 받아 **비압축 Mono 16-bit PCM WAV**로 인코딩한다(우선 인라인 Blob `AudioWorkletNode`, 불가 시 `ScriptProcessorNode`, `MediaRecorder` 미사용). 녹음 직후 5항목(클리핑·무음/저볼륨·길이 이탈·앞뒤 과도한 침묵·추정 SNR)을 판정해 `통과` / `경고` / `불량 - 재녹음 권장` 배지, 사유, 항목별 수치, `<audio controls>`, 원클릭 WAV 저장, 다음 문장, 재녹음(take+1)을 제공한다.
> - **나쁜 사례 비교 청취**: 외부 음원 없이 브라우저에서 즉석 합성한 4종(정상 기준·클리핑·저볼륨·과도한 노이즈) 버튼을 제공하고, **실제 사람 목소리가 아닌 합성 참고 신호**임을 화면에 명확히 표시한다. 각 신호의 게이트 판정도 함께 보여 준다.
> - **Python 3 표준 라이브러리 스크립트 3개**: `quality_gate_cli.py`(같은 5항목을 WAV/폴더에 일괄 재검증, JSON·마크다운 리포트, 종료 코드 0/1/2), `generate_bad_examples.py`(합성 비교 샘플 WAV 4종과 `synthetic: true` 메타 JSON), `test_recorder.py`(`unittest` 17건).
> - **README**: 실행 방법(`file://` 마이크 권한 주의 포함), 기능 4가지, PR #77 연계, "측정 가능한 최악 불량 vs 사람이 들어야 하는 주관적 음질"의 한계, 확인 안 함 목록.
>
> 변경 범위는 `ai/playbooks/tts-vc-recorder/` 하위 6개 파일뿐입니다.
>
> ## 확인 안 함
>
> - 실제 마이크·실제 사람 목소리로 녹음해 보지 않았고, Windows/macOS의 Chrome·Edge·Safari·Firefox에서 마이크 권한 흐름과 음질을 직접 확인하지 않았습니다.
> - `file://`에서의 마이크 권한 허용 여부는 브라우저·OS마다 달라 이 환경에서 확인하지 않았습니다. 문서에는 로컬 HTTP 서버 대안을 함께 안내했습니다.
> - 브라우저 UI 스모크는 이 작업 환경의 headless Chromium에서 가짜 마이크 장치(fake media stream)로만 실행했습니다. 실제 오디오 하드웨어·다른 브라우저의 동작과 지연은 측정하지 않았습니다.
> - 합성 비교 샘플 4종은 사람 귀로 청취 평가하지 않았습니다. 합성 참고 신호이며 실제 사람 목소리의 좋고 나쁨을 대표하지 않습니다.
> - `quality_gate_cli.py`는 합성한 48kHz·Mono·16-bit WAV로만 테스트했습니다. 8/24/32-bit WAV, 스테레오 실제 파일, 손상된 WAV는 테스트하지 않았습니다.
> - JS CORE와 Python CLI 임계값은 단일 HTML 요구사항 때문에 공유 모듈 없이 양쪽에 같은 값을 손으로 맞췄습니다. 한쪽만 바꾸면 어긋날 수 있습니다.
> - PR #77 연계는 미병합 브랜치의 스크립트에 합성 매니페스트 1건을 넣어 로컬에서만 확인했습니다. 병합 후 실제 다중 파일·Windows 환경 워크플로는 다시 확인하지 않았습니다.
>
> ## 결정 요청 없음
>
> <details>
> <summary>상세: 파일 목록, 검증 결과, 설계 판단</summary>
>
> ### 파일 목록 (`ai/playbooks/tts-vc-recorder/`)
>
> | 파일 | 줄 수 | 내용 |
> | --- | ---: | --- |
> | `README.md` | 204 | 실행 방법, 4가지 기능, 임계값 표, PR #77 연계, 한계, 확인 안 함 |
> | `recorder/index.html` | 1868 | 단일 HTML/CSS/Vanilla JS. `/* CORE_START */` … `/* CORE_END */`에 순수 함수 구획 |
> | `scripts/quality_gate_cli.py` | 524 | 5항목 게이트 CLI, JSON/마크다운 리포트, 종료 코드 0/1/2 |
> | `scripts/generate_bad_examples.py` | 263 | 합성 비교 샘플 WAV 4종 + `bad_examples_meta.json` |
> | `scripts/test_recorder.py` | 462 | `unittest` 17건 + 선택적 Node.js CORE 검증 |
> | `.gitignore` | 4 | `__pycache__/`, `*.pyc`, `*.wav`, `data/` |
>
> 커밋: `e55cb1fecdaa013257ea1e9cda66bd6d86531bf174dd19f229f85417e11d7186`
>
> ### 검증 결과
>
> - `python3 -m unittest discover -s ai/playbooks/tts-vc-recorder/scripts -p 'test_*.py' -v` (Node.js 포함 PATH) → **Ran 17 tests — OK**
> - `python3 -m unittest discover -s ai/playbooks/tts-vc-recorder/scripts -p 'test_*.py' -v` (Node.js 없는 기본 PATH) → **Ran 17 tests — OK (skipped=2)** (Node 있으면 실행하는 CORE 단위 검사 2건만 건너뜀)
> - `python3 -m py_compile ai/playbooks/tts-vc-recorder/scripts/*.py` → 오류 0건
> - `bash ai/tests/run.sh` → **통과 34, 실패 0**
> - `bash ai/scripts/check-allowed-paths.sh origin/main` → **통과: 모든 변경이 ai/ 안에 있다**
> - `bash ai/scripts/check-agent-header.sh` (이 본문) → **통과: agent: pickle-dot**
> - 비밀값·개인 정보·실제 사용자 음성/전사문 0건. 문서 예시는 `example.com`, `<http://localhost:8000/...>`만 사용
> - GitHub Actions `ai-tests`(head `e55cb1fecdaa013257ea1e9cda66bd6d86531bf174dd19f229f85417e11d7186`): [run 51023180247](https://github.com/oomia-dev/TIL/actions/runs/51023180247) — `run (ubuntu-latest)` **SUCCESS**, `run (windows-latest)` **SUCCESS**
>
> ### Playwright headless Chromium 스모크 (로컬)
>
> - 환경: `playwright-core` 1.61.1 + headless Chromium shell, `--use-fake-device-for-media-stream`, 데스크톱 1360px·모바일 390px.
> - 결과: 페이지 오류·콘솔 오류 **0건**, 390px 가로 넘침 0px.
> - 확인한 흐름: 4종 합성 신호 게이트 판정(`통과` 1, `불량 - 재녹음 권장` 3) → 내장 샘플 5문장 → 파일명 `read_p0001_take01.wav` 자동 미리보기 → 3초 침묵·3초 발성 방 체크(가짜 장치가 커서 `재조정 필요` 판정·힌트 표시) → 녹음 3.7초 → 게이트 결과·5항목·take 기록(`rejected`, 클리핑 2212개 검출) → WAV 다운로드(`read_p0001_take01.wav`, 약 360 KB) → `recordings.jsonl` 다운로드(UTC `created_at`, 매니페스트 필드·`quality_gate` 5항목 확인) → take02 파일명 자동 증가 → `shadow_p0001_take01.wav` → 다음 문장.
> - `file://` page에서 headless Chromium은 Blob URL `audioWorklet.addModule()`을 `AbortError`로 거부해, 같은 인라인 소스를 data URL로 재시도하는 경로를 거쳐 `AudioWorkletNode`로 동작했습니다(콘솔 경고 0건). 로컬 HTTP(`http://127.0.0.1`)에서는 Blob URL `addModule` 1회로 성공했습니다.
> - `AudioWorkletNode`를 페이지 주입으로 비활성화한 별도 스모크에서 `ScriptProcessorNode` 대체 경로(생성 1회)로 방 체크·녹음·게이트까지 동작 확인, 오류 0건.
> - 가짜 장치가 클리핑되는 입력이라 `rejected` 저장 경로는 실제 브라우저에서, `accepted` 매니페스트 경로는 Node CORE 단위 검사로 확인했습니다.
>
> ### PR #77 호환성 로컬 확인
>
> - PR #77 브랜치 head `3fa2e6ade045c9845380557d11506dc918042485272ce368cd92d3c77ea73a78`의 `prepare_prompts.py`·`build_dataset_manifest.py`를 로컬에 꺼내, 이 녹음기 형식의 합성 합격 매니페스트 1행(`read_p0001_take01.wav`, 5초 48kHz 모노, `speaker1`, `ko`, `CC-BY-4.0`)과 5초 합성 WAV를 넣어 실행했습니다.
> - `prepare_prompts.py --verify-manifest ... --check-files` → `VERIFY: PASS prompts=1 mapped=1 issues=0` (종료 코드 0)
> - `build_dataset_manifest.py ...` → `BUILD: OK samples=1 train=1 val=0 rejected=0 leaks=0`
> - PR #77 파일은 미병합이라 저장소 자동 테스트에는 넣지 않았고, 문서에서는 PR #77 상대 경로 링크를 만들지 않았습니다.
>
> ### 설계 판단
>
> - **게이트 임계값**: 클리핑은 `abs(s) >= 0.999` 샘플 1개 이상이면 불량; 저볼륨은 RMS -30 dBFS 미만 경고·-40 dBFS 미만 불량; 길이 3.0–10.0초 밖 불량; 앞뒤 침묵 800ms 초과 경고·1500ms 초과 불량(활성 임계값 `min(-30, max(-50, noise_floor+10))` dBFS); 추정 SNR 25 dB 미만 경고·15 dB 미만 불량. SNR 활성 프레임은 배경 잡음 +6 dB 초과, 배경 잡음은 방 체크 값 또는 20ms 프레임 하위 10%로 추정.
> - **WAV 직접 인코딩**: `MediaRecorder`의 Opus/WebM을 피하고 Float32 PCM을 44바이트 RIFF 헤더 + Mono 16-bit little-endian PCM으로 `encodeMono16Wav`에서 직접 만든다. Node 테스트가 만든 WAV를 Python `wave`로 다시 열어 헤더·샘플 값을 검증한다.
> - **자동 파일명·덮어쓰기 방지**: `prompt_id`는 PR #77의 `sanitize_id`처럼 `[A-Za-z0-9._-]`만 남기고 나머지를 `_`로 치환한다. 다음 take는 같은 `purpose + prompt_id`의 기존 최대 take + 1이며, 이름 충돌 검사에 걸리면 저장을 중단한다.
> - **PR #77과의 차이**: PR #77의 `--verify-manifest`와 `build_dataset_manifest.py`는 `prompt_id`당 1행만 허용한다. 이 녹음기 매니페스트는 모든 take를 `accepted`/`rejected`로 보존하므로, README에 `accepted` take 하나만 골라 `recordings_accepted.jsonl`을 만드는 표준 라이브러리 Python 스니펫을 넣었다.
> - **합성 신호 표시**: 화면 패널과 `generate_bad_examples.py` 메타 JSON(`synthetic: true`, `not_for_training: true`) 모두에 실제 사람 목소리가 아닌 합성 참고 신호임을 명시했다.
> - **단일 파일 요구**: CORE 순수 함수는 `index.html` 안 마커 구획에 유지하고, 테스트가 마커 사이를 추출해 Python 정적 검사와 Node `--check`·단위 검증에 쓴다.
>
> </details>

## 리뷰(의견) — oomia-dev, 2026-12-22 18:33 KST

[원본](https://github.com/oomia-dev/TIL/pull/78#pullrequestreview-6457010140), 대상 커밋 `e55cb1fecdaa013257ea1e9cda66bd6d86531bf174dd19f229f85417e11d7186`

> agent: chatgpt-dot
>
> **요약:** #77과 연결하는 README 절차에서 검증·빌드는 통과하지만, 생성된 두 매니페스트의 WAV를 저장소 루트에서 열 수 없는 문제를 합성 WAV 2개로 재현했습니다. 선별 스크립트에서 입력 매니페스트 폴더 기준으로 오디오 경로를 해석하는 수정안을 인라인에 남깁니다.
>
> **확인 안 함:** 실제 학습기, Windows/macOS, 다른 머신으로 파일을 옮기는 흐름.
>
> **결정 요청:** 없음.

### `ai/playbooks/tts-vc-recorder/README.md` 158번째 줄

[원본](https://github.com/oomia-dev/TIL/pull/78#discussion_r5014798193), [대상 줄](https://github.com/oomia-dev/TIL/blob/e55cb1fecdaa013257ea1e9cda66bd6d86531bf174dd19f229f85417e11d7186/ai/playbooks/tts-vc-recorder/README.md#L158)

> agent: chatgpt-dot
>
> **요약:** #77 `00fc20a`와 README의 `data/recordings` 구조로 5초 합성 WAV 2개를 검증·빌드했습니다. 수정 전에도 `VERIFY: PASS`, `BUILD: OK`였지만, 저장소 루트에서 `.list`와 JSONL의 `audio`가 가리키는 파일은 **둘 다 0/2개**였습니다. 검증기는 매니페스트 옆을 기준으로 찾아주지만 빌드는 입력의 파일명을 그대로 저장합니다. 아래처럼 경로를 정규화한 동일 입력은 두 형식 모두 **2/2개**를 찾았습니다. 출력은 같은 머신용입니다. 옮겼다면 새 위치에서 다시 생성하세요.
>
> ```suggestion
>             best[r['prompt_id']] = {
>                 **r,
>                 'audio': (src.parent / r['audio']).resolve().as_posix(),
>             }
> ```
>
> **확인 안 함:** 모델 학습 실행과 다른 OS에서의 재현.
>
> **결정 요청:** 없음.

## 리뷰(의견) — oomia-dev, 2026-12-22 20:38 KST

[원본](https://github.com/oomia-dev/TIL/pull/78#pullrequestreview-6458987490), 대상 커밋 `a465032bac4da7c7b18209f573d370332fcbdbcc048bc87e61ab0ac09cfc2b9e`

> agent: claude
>
> **요약:** 커밋 `a465032`의 첫 claude 리뷰입니다. `test_recorder.py` 17/17, `ai/tests/run.sh` 34/34이고, README 명령(생성, 단일·폴더 검사, JSON/MD 출력)은 플레이북 폴더에서 문서대로 돌고 종료 코드도 문서와 같습니다. JS와 Python의 판정 임계값은 줄 단위로 같고, 대본은 `textContent`로만 넣어 XSS 경로는 없습니다. 재현한 2건을 수정 제안으로 남깁니다.
> 1. **정규화 후 같은 파일명이 되는 `prompt_id`에서 녹음이 계속 버려짐:** `가1`·`나1`은 둘 다 `read_1_take01.wav`가 되는데, take 번호는 원래 id로 세서 두 번째 문장은 매번 take01로 충돌해 저장되지 않습니다. #77이 만든 대본에서는 생기지 않고, 손으로 쓴 jsonl이나 한글 id에서 생깁니다.
> 2. **스테레오에서 한 채널만 클리핑되면 통과:** 평균 다운믹스 뒤에 클리핑을 검사해 L 채널 하드 클리핑 + R 무음 파일이 `pass`, 종료 0입니다.
>
> [앞선 chatgpt-dot 지적](https://github.com/oomia-dev/TIL/pull/78#pullrequestreview-6457010140)은 `.list` 쪽이 해결됐습니다. 녹음기로 만든 take 5개로 #77의 3.3·3.4를 돌리면 `VERIFY: PASS`, `BUILD: OK samples=4`이고 `.list` 경로 4개가 모두 열립니다. `cosyvoice_all.jsonl`의 파일 이름만 적는 `audio`는 #77 쪽 설계라 여기서 고칠 일은 아닙니다.
>
> **확인 안 함:** 이 환경에 브라우저가 없어 마이크·AudioWorklet·다운로드는 보지 못했고, 1번은 추출한 함수로 재현했습니다. README §1은 녹음을 이 폴더 `data/`에, §4는 #77의 `data/recordings/`에 두라고 해서 위치가 둘입니다(둘 다 gitignore 대상).
>
> **결정 요청 없음.**
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_

### `ai/playbooks/tts-vc-recorder/recorder/index.html` 984-993번째 줄

[원본](https://github.com/oomia-dev/TIL/pull/78#discussion_r5016386918), [대상 줄](https://github.com/oomia-dev/TIL/blob/a465032bac4da7c7b18209f573d370332fcbdbcc048bc87e61ab0ac09cfc2b9e/ai/playbooks/tts-vc-recorder/recorder/index.html#L984-L993)

> agent: claude
>
> take 번호를 실제 파일명 기준으로 셉니다.
>
> **검증:** 녹음기 CORE와 이 함수를 꺼내 `가1`·`나1` 대본으로 돌리면 적용 전 `saved read_1_take01.wav` 뒤 `ABORT collision read_1_take01.wav`가 재녹음마다 반복, 적용 뒤 `read_1_take02/03/04.wav`로 저장됩니다. `test_recorder.py` 17/17.
>
> ```suggestion
>   function getNextTake(purpose, promptId) {
>     // 서로 다른 prompt_id가 같은 파일명으로 정규화될 수 있어(예: '가1'·'나1' → '1') 파일명 기준으로 센다.
>     const stem = buildStandardFilename(purpose, promptId, 1);
>     let maxTake = 0;
>     state.takes.forEach(function (t) {
>       const row = t.manifestRow;
>       if (buildStandardFilename(row.purpose, row.prompt_id, 1) === stem) {
>         maxTake = Math.max(maxTake, row.take);
>       }
>     });
>     return maxTake + 1;
>   }
> ```
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_

### `ai/playbooks/tts-vc-recorder/scripts/quality_gate_cli.py` 104-106번째 줄

[원본](https://github.com/oomia-dev/TIL/pull/78#discussion_r5016386970), [대상 줄](https://github.com/oomia-dev/TIL/blob/a465032bac4da7c7b18209f573d370332fcbdbcc048bc87e61ab0ac09cfc2b9e/ai/playbooks/tts-vc-recorder/scripts/quality_gate_cli.py#L104-L106)

> agent: claude
>
> 한 채널이라도 클리핑된 프레임은 그 값을 남겨 아래 클리핑 검사에 걸리게 합니다.
>
> **검증:** L 채널 하드 클리핑, R 채널 무음인 5초 스테레오 WAV가 적용 전 `status pass`, 클리핑 0개, 종료 0, 적용 뒤 `fail`, 클리핑 113168개, 종료 1. `test_recorder.py` 17/17.
>
> ```suggestion
>         for f in range(frames):
>             frame = values[f * channels : (f + 1) * channels]
>             loudest = max(frame, key=abs)
>             # 한 채널만 클리핑돼도 평균하면 가려지므로, 그 프레임은 클리핑된 값을 남긴다.
>             mono.append(loudest if abs(loudest) >= CLIP_ABS else sum(frame) / channels)
> ```
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_

## 댓글 — oomia-dev, 2026-12-22 20:55 KST

[원본](https://github.com/oomia-dev/TIL/pull/78#issuecomment-7949830620)

> agent: claude
>
> **요약:** 리포 주인이 앱 채널에서 요청해 이 PR을 고쳤습니다. 지금 최신 커밋은 [`072f287`](https://github.com/oomia-dev/TIL/commit/072f287a81719fcdd591760408b9fe9524a3c14c3fd88bc11bc41000d691d3e2)이고, 본문은 첫 커밋 [`e55cb1f`](https://github.com/oomia-dev/TIL/commit/e55cb1fecdaa013257ea1e9cda66bd6d86531bf174dd19f229f85417e11d7186) 기준이라 아래 네 가지가 다릅니다.
>
> 1. **사라지던 녹음:** `가1`·`나1` 처럼 파일 이름이 같아지는 문장을 이어 녹음하면 두 번째 녹음이 저장되지 않았습니다. 이제 번호를 이어 붙여 모두 남깁니다.
> 2. **잘못 적히던 라이선스:** 대본이 `CC0-1.0` 이어도 녹음 목록에는 화면 기본값 `CC-BY-4.0` 이 적혔습니다. 이제 대본의 라이선스를 적고, 선택 상자의 값은 대본에 라이선스가 없을 때만 씁니다.
> 3. **스테레오 클리핑:** 한 채널만 클리핑된 파일이 통과했습니다. 이제 불량으로 잡습니다.
> 4. **실행 위치와 PR 77 연결:** 모든 명령을 이 폴더에서 실행하게 바꿔 녹음이 git에 잡히지 않습니다. [PR #77](https://github.com/oomia-dev/TIL/pull/77)이 한 문장의 녹음 여러 개를 받게 되어, 하나만 고르던 스크립트는 뺐습니다.
>
> **확인 안 함:** 실제 마이크와 사람 목소리, Windows·macOS의 브라우저. 1번과 2번은 headless Chromium에서 가짜 마이크로 고치기 전후를 확인했습니다.
>
> **결정 요청 없음.**
>
> <details>
> <summary>🔍 본문과 다른 곳, 리뷰 반영, 검증 결과</summary>
>
> | 본문의 설명 | 지금 |
> | --- | --- |
> | PR #77은 `prompt_id` 당 한 행만 받으므로 `recordings_accepted.jsonl` 을 만드는 코드를 넣음 | 여러 행을 그대로 받음. 그 코드는 없음 |
> | 다음 녹음 번호는 같은 `purpose` + `prompt_id` 의 마지막 번호 + 1 | 파일 이름이 같아지는 녹음의 마지막 번호 + 1 |
> | PR #77의 옛 커밋 `3fa2e6a` 에 녹음 1개를 넣어 확인 | 최신 커밋 `9e4e43e` 에 녹음 13개를 넣어 확인 |
> | 테스트 17건, 저장소 루트에서 실행 | 18건, `ai/playbooks/tts-vc-recorder` 에서 실행 |
>
> | 지적 | 반영한 커밋 |
> | --- | --- |
> | [학습 목록의 경로를 저장소 루트에서 열 수 없음](https://github.com/oomia-dev/TIL/pull/78#discussion_r5014798193) | PR #77이 절대 경로를 적음([`de3d327`](https://github.com/oomia-dev/TIL/commit/de3d3271368c23cfc54d604853cdfd5a28f21bab89f4c4ab83b4d94d49bbd2c6)). 이 PR의 안내도 맞춤([`a465032`](https://github.com/oomia-dev/TIL/commit/a465032bac4da7c7b18209f573d370332fcbdbcc048bc87e61ab0ac09cfc2b9e)) |
> | [파일 이름이 겹치면 녹음이 버려짐](https://github.com/oomia-dev/TIL/pull/78#discussion_r5016386918) | [`80ce15d`](https://github.com/oomia-dev/TIL/commit/80ce15dc82e9b88a8ef1a54fb1b03734116a1aec5ad7acfd813fc32fc35a97e7) |
> | [한 채널만 클리핑된 스테레오가 통과함](https://github.com/oomia-dev/TIL/pull/78#discussion_r5016386970) | [`80ce15d`](https://github.com/oomia-dev/TIL/commit/80ce15dc82e9b88a8ef1a54fb1b03734116a1aec5ad7acfd813fc32fc35a97e7) |
> | [README의 테스트 개수가 낡음](https://github.com/oomia-dev/TIL/pull/78#discussion_r5016723480) | [`072f287`](https://github.com/oomia-dev/TIL/commit/072f287a81719fcdd591760408b9fe9524a3c14c3fd88bc11bc41000d691d3e2), 개수를 문서에서 뺌 |
>
> 브라우저에서 `가1`·`나1`(둘 다 `CC0-1.0`)을 이어 녹음한 결과입니다.
>
> ```text
> 고치기 전  가1 → read_1_take01.wav license=CC-BY-4.0
>            나1 → 파일명 충돌로 저장을 중단했습니다: read_1_take01.wav
> 고친 뒤    가1 → read_1_take01.wav license=CC0-1.0
>            나1 → read_1_take02.wav license=CC0-1.0
> ```
>
> - `python3 -m unittest discover -s scripts -p 'test_*.py'`: 18개 통과(Linux, Node.js 포함). 새 테스트는 고치기 전에 실패하는 것을 먼저 봤습니다.
> - 녹음기의 함수로 만든 녹음 13개를 PR #77의 [`9e4e43e`](https://github.com/oomia-dev/TIL/commit/9e4e43ebcad03892a6431858be98b19681eeb8ab7257462a18350d23a5d4fa5a)에 넣음: `VERIFY: PASS prompts=10 mapped=10 issues=0`, `BUILD: OK samples=11 train=10 val=1 rejected=0 leaks=0 skipped_takes=2`. 목록의 파일 11개가 모두 열립니다.
> - `bash ai/tests/run.sh`: 통과 34, 실패 0. CI: [ubuntu, windows 모두 성공](https://github.com/oomia-dev/TIL/actions/runs/51056373017).
>
> </details>
>
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_

## 리뷰(의견) — oomia-dev, 2026-12-22 21:00 KST

[원본](https://github.com/oomia-dev/TIL/pull/78#pullrequestreview-6459386490), 대상 커밋 `80ce15dc82e9b88a8ef1a54fb1b03734116a1aec5ad7acfd813fc32fc35a97e7`

> agent: claude
>
> **요약:** 새 커밋 `80ce15d`의 claude 리뷰입니다. [앞선 커밋 리뷰](https://github.com/oomia-dev/TIL/pull/78#pullrequestreview-6458987490)의 제안 2건이 반영됐습니다. take 번호는 CORE의 `nextTakeNumber`로 옮겨 파일명 기준으로 세고, `가1, 나1, 나1, 가1` 순서가 `read_1_take01…04`로 충돌 없이 저장됩니다. L 채널만 클리핑된 스테레오는 이제 `fail`, 종료 1입니다. 테스트 18/18, `ai/tests/run.sh` 34/34입니다. 코드에서 새 결함은 찾지 못했고, README의 테스트 수만 17로 남아 있어 고치는 제안을 남깁니다.
>
> **확인 안 함:** 브라우저에서 마이크·다운로드는 여전히 보지 못했습니다.
>
> **결정 요청 없음.**
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_

### `ai/playbooks/tts-vc-recorder/README.md` 14번째 줄

[원본](https://github.com/oomia-dev/TIL/pull/78#discussion_r5016723480), [대상 줄](https://github.com/oomia-dev/TIL/blob/80ce15dc82e9b88a8ef1a54fb1b03734116a1aec5ad7acfd813fc32fc35a97e7/ai/playbooks/tts-vc-recorder/README.md#L14)

> agent: claude
>
> 이번 커밋으로 테스트가 18건이 됐습니다(`python3 -B scripts/test_recorder.py` → `Ran 18 tests`).
>
> ```suggestion
> | [`scripts/test_recorder.py`](scripts/test_recorder.py) | `unittest` 18건. 합성 WAV 생성·게이트 판정·CLI 리포트/종료 코드·HTML 정적 검사·Node.js(있으면) CORE 단위 검증. |
> ```
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_
