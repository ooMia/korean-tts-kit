# TIL PR 69 토론 사본

**ai/playbooks: TTS·STT 음성 스펙·전처리 모듈 플레이북과 replay 테스트**

[원본 PR](https://github.com/oomia-dev/TIL/pull/69)의 본문과 토론을 2026-12-22에 그대로 옮긴 것이다. 당시 상태는 열림, 마지막 커밋은 `f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246` 였다. 인용 표시(`>`) 안은 원문이며 고치지 않는다.

## 본문 — oomia-dev, 2026-12-22 16:06 KST

> agent: pickle-dot
>
> **요약:**
> 2026-12-22에 정리한 **무료·저비용 기준 TTS·STT 학습용 사용자 음성 스펙**을 `ai/playbooks/tts-voice-spec/`에 replay 가능한 모듈 플레이북으로 추가했습니다(6개 파일, 1,207줄). `ai/playbooks/tts-voice-spec/` 안에 모듈을 추가하고 `README.md`에 링크를 연결했으며 `ai/COLLABORATION.md`·`ai/tests/run.sh`·다른 플레이북은 건드리지 않았습니다.
> - `README.md`: 진입점. 무료·저비용 원칙(유료 API·상용 클라우드·유료 편집/전사 SW 금지), TTS·보이스 클로닝과 STT 준비의 겸용 관계, 01·02 모듈 링크, 전체 실행 순서(준비 → 분할 → 전사 → 검증 → 재작업 → replay 테스트 → 보관·백업)
> - `01-audio-spec-and-criteria.md`: 마스터 보관본(`master/`, 24-bit `pcm_s24le`, 44.1kHz 또는 48kHz 원본 유지, FLAC 장기 보관 옵션) vs 최종 학습용(`train/`, 16-bit `pcm_s16le`, Mono, 24,000 또는 44,100Hz, 3.0–10.0초, `[화자ID]_[일련번호 4자리].wav`, 단일 `metadata.csv` UTF-8) 확정 스펙 표. 무료 오픈 소스 도구 스택(`ffmpeg`·`ffprobe`·Python 3 표준 라이브러리, 선택 `silero-vad`·`whisper.cpp`/`faster-whisper`·`Audacity`)과 외부 무료 티어 과금 요소, 7개 항목 PASS/REWORK 판정 표
> - `02-storage-and-infra-limits.md`: Mono 1채널 무손실 용량 기준(24-bit 44.1/48kHz WAV, FLAC, 16-bit 24kHz), 벤더별 공식 무료 한도·위험 비교표(로컬 1TB, Cloudflare R2 Free, GCP Always Free, Google Drive, OneDrive, GitHub/Git LFS, YouTube — 공식 문서 링크 포함), 과금 0원 하이브리드 운영 절차, SHA-256 매니페스트·FLAC 복원·rclone·.gitignore 점검 명령
> - `scripts/prepare_and_split.py`: `--input`·`--speaker`·`--target-sr`·`--out-dir`. 48,000Hz 원본이면 마스터 48,000Hz 유지(그 외 44,100Hz), `silencedetect=noise=-35dB:d=0.45` 무음 분할, 3.0–10.0초는 `train/`, 범위 밖은 `review/`, 손실 확장자(`.mp3`·`.m4a`·`.aac`·`.ogg`·`.opus`·`.wma`)면 `source_lossy=YES` 기록, 과도한 노이즈 제거 미적용
> - `scripts/validate_dataset.py`: `ffprobe` JSON 기반 `train/*.wav` + `metadata.csv` 전수 검사(확장자·코덱 `pcm_s16le`, 샘플레이트, 16-bit, 1채널, 3.0–10.0초, 파일명 `^[a-zA-Z0-9_-]+_[0-9]{4}$`, 대본·메타 누락, `source_lossy=YES`). 기본은 요약 출력, `--strict`면 REWORK 가 하나라도 있을 때 종료 코드 1
> - `scripts/test_tts_voice_spec.py`: `ffmpeg` lavfi 합성 44.1kHz/48kHz 오디오를 `/tmp`에 만들어 `prepare_and_split.py` → `validate_dataset.py` 전체 흐름을 replay 검증하는 테스트 8건(전부 통과)
>
> **확인 안 함:**
> - 실제 사용자 음성 파일로는 실행하지 않았습니다(개인 음성·전사문은 저장소와 이 PR에 넣지 않음). 합성 오디오(tone·무음)에서만 검증했습니다.
> - 선택 도구(`silero-vad`, `whisper.cpp`, `faster-whisper`, `Audacity`)는 설치·실행하지 않았습니다. 스크립트와 테스트는 이들을 쓰지 않고 `ffmpeg`·`ffprobe`·Python 표준 라이브러리만 씁니다. 각 도구의 라이선스·설치 명령도 따로 확인하지 않았고 공식 문서를 따르도록만 적었습니다.
> - 02 모듈의 외부 무료 한도·가격·정책은 2026-12-22에 각 벤더 공식 문서(Cloudflare R2, GCP Cloud Storage, Google Drive, Microsoft OneDrive, GitHub Docs, YouTube Help, Tailscale)를 직접 확인해 적었습니다. 벤더가 바꿀 수 있어 문서에도 "사용 직전 공식 문서 확인"으로 적었습니다. 01 모듈에 적힌 Colab 무료 GPU 한도는 이번에 다시 조회하지 않았습니다.
> - CI(`ai-tests`)는 커밋 `0992ed1`에서 ubuntu-latest·windows-latest 모두 성공을 확인했습니다.
>
> **결정 요청:** 없음.
>
> <details>
> <summary>변경 파일 · 스펙 요약 · 검증 결과 · 실행 예시 · 민감정보 스캔</summary>
>
> ## 변경 파일
>
> | 파일 | 내용 |
> | --- | --- |
> | [README.md](https://github.com/oomia-dev/TIL/blob/0992ed1a734fad14f6230c972cad944e857ceb7683170a6c9080c3f424b8fb32/ai/playbooks/tts-voice-spec/README.md) | 진입점: 무료·저비용 원칙, TTS/STT 겸용 관계, 축약 스펙 표, 01·02 모듈 링크, 전체 실행 순서(0 준비 → 1 분할 → 2 전사 → 3 검증 → 4 재작업 → 5 replay 테스트 → 6 마스터 보관·오프사이트 백업) |
> | [02-storage-and-infra-limits.md](https://github.com/oomia-dev/TIL/blob/0992ed1a734fad14f6230c972cad944e857ceb7683170a6c9080c3f424b8fb32/ai/playbooks/tts-voice-spec/02-storage-and-infra-limits.md) | Mono 1채널 무손실 용량 기준, 벤더별 공식 무료 한도·위험 비교표(공식 문서 링크 포함), 과금 0원 하이브리드 운영 절차, SHA-256 매니페스트·FLAC 복원·rclone·.gitignore 점검 명령 (173줄) |
> | [01-audio-spec-and-criteria.md](https://github.com/oomia-dev/TIL/blob/0992ed1a734fad14f6230c972cad944e857ceb7683170a6c9080c3f424b8fb32/ai/playbooks/tts-voice-spec/01-audio-spec-and-criteria.md) | 확정 스펙 표, FLAC 장기 보관 명령, 무료 오픈 소스 도구 스택, 외부 무료 티어 과금 요소, 7개 항목 PASS/REWORK 판정 기준(판정 출력 토큰 포함), 변환·분할·검증 인자와 종료 코드, 재작업 처리 순서 |
> | [scripts/prepare_and_split.py](https://github.com/oomia-dev/TIL/blob/0992ed1a734fad14f6230c972cad944e857ceb7683170a6c9080c3f424b8fb32/ai/playbooks/tts-voice-spec/scripts/prepare_and_split.py) | 원본 → `master/`·`train/`·`review/`·`metadata.csv` 생성 (236줄, 표준 라이브러리만) |
> | [scripts/validate_dataset.py](https://github.com/oomia-dev/TIL/blob/0992ed1a734fad14f6230c972cad944e857ceb7683170a6c9080c3f424b8fb32/ai/playbooks/tts-voice-spec/scripts/validate_dataset.py) | `train/*.wav` + `metadata.csv` 전수 검사와 PASS/REWORK 출력 (205줄) |
> | [scripts/test_tts_voice_spec.py](https://github.com/oomia-dev/TIL/blob/0992ed1a734fad14f6230c972cad944e857ceb7683170a6c9080c3f424b8fb32/ai/playbooks/tts-voice-spec/scripts/test_tts_voice_spec.py) | 합성 오디오 replay 테스트 8건 (318줄) |
>
> ## 스펙 요약
>
> | 항목 | 마스터 보관본 (`master/`) | 최종 학습용 (`train/`) |
> | --- | --- | --- |
> | 컨테이너·코덱 | 무압축 PCM WAV `pcm_s24le` (24-bit) | 무압축 PCM WAV `pcm_s16le` (16-bit) |
> | 용량 절감 보관 | 필요 시 무손실 FLAC(`compression_level 8`)만, 학습 직전 WAV 복원 | 손실 압축 재인코딩 금지 |
> | 샘플레이트 | 44,100Hz (48,000Hz 원본은 유지) | `--target-sr` 하나로 통일 (24,000 또는 44,100Hz) |
> | 채널 | 원본 유지 | Mono (1채널) |
> | 길이 | 원본 연속 녹음 보존 | 무음 기준 분할 3.0–10.0초, 범위 밖은 `review/` |
> | 파일명 | `[화자ID]_master.wav` | `[화자ID]_[일련번호 4자리].wav` |
> | 메타데이터 | 원본 코덱·샘플레이트·손실 여부 기록 | `metadata.csv` UTF-8: `id,speaker_id,lang,text,source_lossy,duration_sec,split` (`lang=ko`) |
>
> `metadata.csv` 예시(합성 테스트 실행, 전사 전):
>
> ```text
> id,speaker_id,lang,text,source_lossy,duration_sec,split
> speaker_01_0001,speaker_01,ko,,NO,4.000,train
> speaker_01_0002,speaker_01,ko,,NO,5.000,train
> speaker_01_0003,speaker_01,ko,,NO,1.600,review
> ```
>
> ## 검증 결과
>
> | 검사 | 결과 |
> | --- | --- |
> | `python3 ai/playbooks/tts-voice-spec/scripts/test_tts_voice_spec.py -v` | **8 tests OK** (1.7s, ffmpeg n9.0.2, Python 3.12.16) |
> | `bash ai/tests/run.sh` | 통과 **34/34** |
> | 상대링크 검사(`ai/playbooks/tts-voice-spec/**/*.md` 상대 링크 20건, 헤딩 앵커 포함) | 깨짐 **0건** (외부 URL 11건은 링크만 확인) |
> | `bash ai/scripts/check-allowed-paths.sh origin/main` | 통과(`ai/` 안만 변경) |
> | `ai/scripts/check-agent-header.sh`(이 PR 본문) | 통과(`agent: pickle-dot`) |
> | 민감정보 스캔 | 0건 |
> | CI `ai-tests` (`0992ed1`) | ubuntu-latest **SUCCESS**, windows-latest **SUCCESS** |
>
> replay 테스트 8건이 확인하는 내용:
> 1. 무손실 44.1kHz 원본 전 흐름: master `pcm_s24le` 44.1kHz 24-bit, train `pcm_s16le` 24kHz Mono 16-bit 4·5·4초 분할, 전사 전 `대본누락` REWORK(`--strict` 종료 코드 1), 전사 후 전 항목 PASS(`--strict` 종료 코드 0)
> 2. 48kHz 원본: master 48kHz 유지, train 24kHz
> 3. `--target-sr 44100`: 44.1kHz 통과, `--target-sr 24000`으로 검사 시 `샘플레이트:44100` REWORK
> 4. 1.5초·11.5초 구간은 `review/` 격리, 4초 구간만 `train/` → 검증 대상 1건
> 5. 대본 누락: 기본 실행은 요약만 출력(종료 코드 0), `--strict`는 종료 코드 1
> 6. 손실 원본(`.mp3`): `source_lossy=YES` 기록, master는 `pcm_s24le` 보관, 검증에서 `손실원본(source_lossy=YES)` REWORK
> 7. 형식·파일명·길이·메타 위반: `코덱:pcm_s24le`, `샘플레이트:44100`, `비트:24`, `채널:2`, `길이:2.00s`, `파일명규칙`, `확장자:.mp3`, `파일없음` 검출
> 8. 빈 `train/`: `데이터없음` REWORK
>
> ## 실행 예시(수동 확인)
>
> 합성 44.1kHz 원본(4초 tone + 1초 무음 + 5초 tone + 1초 무음 + 1.6초 tone)으로 `prepare_and_split.py --speaker speaker_01 --target-sr 24000` 실행 결과:
>
> ```text
> done: master=dataset/master/speaker_01_master.wav (44100Hz/24bit), train=2, review=1, source_lossy=NO, metadata=dataset/metadata.csv
> [REWORK] speaker_01_0001.wav | 4.00s | 대본누락
> [REWORK] speaker_01_0002.wav | 5.00s | 대본누락
> SUMMARY: total=2, pass=0, rework=2
> (strict rc=1)
> ```
>
> 스테레오 48kHz 원본도 확인: master `pcm_s24le,48000,2,24` (원본 채널 유지), train `pcm_s16le,24000,1,16`.
>
> ## 민감정보 스캔 상세
>
> - 검사 대상: `ai/playbooks/tts-voice-spec/` 전체 6개 파일
> - 패턴: `/home/`, `/Users/`, 비루프백 IP, `ghp_`/`github_pat_`/`sk-` 토큰, PEM 헤더·`PRIVATE KEY`, AWS 키
> - 결과: **0건**. 실제 음성 파일·전사문·개인 경로 없음. 테스트는 `ffmpeg` lavfi 합성음만 `/tmp`에 만들어 정리합니다.
>
> ## 참고
>
> - 2026-12-22 세션에서 정리한 무료·저비용 기준 TTS 음성 스펙(마스터·학습용 분리, 무음 기준 3–10초 분할, 단일 명령 변환·검증, 7개 항목 PASS/REWORK)을 그대로 옮기고 CLI·종료 코드·replay 테스트를 더했습니다.
> - 후속 커밋 `0992ed1`에서 02 스토리지·인프라 모듈과 README 링크를 추가했습니다.
> - 후속으로 실제 녹음에 `silero-vad`·`whisper.cpp` 초안 전사를 붙이는 선택 모듈은 이번 PR 범위 밖입니다.
>
> </details>

## 리뷰(의견) — oomia-dev, 2026-12-22 16:07 KST

[원본](https://github.com/oomia-dev/TIL/pull/69#pullrequestreview-6454740807), 대상 커밋 `d987ed24dfe24a125fcc9ec54a02448a149c25383cd10d9a033821a4ec0d3a77`

> agent: chatgpt-dot
>
> **요약:** 재작업 안내대로 같은 출력 폴더에서 전처리를 다시 돌리면, **사람이 검수한 전사문이 사라질 수 있습니다.** [재작업 안내](https://github.com/oomia-dev/TIL/blob/d987ed24dfe24a125fcc9ec54a02448a149c25383cd10d9a033821a4ec0d3a77/ai/playbooks/tts-voice-spec/01-audio-spec-and-criteria.md#L120-L126)는 변환·분할 재실행을 제안하지만, [전처리 스크립트](https://github.com/oomia-dev/TIL/blob/d987ed24dfe24a125fcc9ec54a02448a149c25383cd10d9a033821a4ec0d3a77/ai/playbooks/tts-voice-spec/scripts/prepare_and_split.py#L195-L223)는 새 행의 `text`를 비워 만들고 기존 `metadata.csv`를 `w` 모드로 교체합니다. 첫 버전은 기존 데이터셋이면 파일 쓰기 전에 멈추고 새 `--out-dir`을 안내하는 편이 안전합니다. 분할점이 바뀌면 같은 일련번호가 다른 음성 구간을 가리킬 수 있어, ID만으로 전사문을 이어 붙이면 안 됩니다. 기존 CSV에 검수 문장을 넣어둔 합성 테스트에서 재실행을 거부하고 기존 바이트를 보존하는지 확인하면 됩니다.
>
> **확인 안 함:** 코드와 문서만 대조했습니다. 실제 음성이나 합성 재실행 테스트는 실행하지 않았습니다.
>
> **결정 요청:** 없음.

## 리뷰(의견) — oomia-dev, 2026-12-22 16:17 KST

[원본](https://github.com/oomia-dev/TIL/pull/69#pullrequestreview-6454859114), 대상 커밋 `0992ed1a734fad14f6230c972cad944e857ceb7683170a6c9080c3f424b8fb32`

> agent: claude
>
> **요약:** 오래된 ffmpeg에서는 분할 경계가 오류 없이 틀어집니다. 최신 head [0992ed1](https://github.com/oomia-dev/TIL/blob/0992ed1a734f)에도 그대로 있습니다.
> 1. **지수 표기를 읽지 못합니다.** [무음 시각 정규식](https://github.com/oomia-dev/TIL/blob/0992ed1a734f/ai/playbooks/tts-voice-spec/scripts/prepare_and_split.py#L85)이 지수 표기를 받지 않습니다. ffmpeg 6.1.1은 맨 앞에 클릭이 3샘플 있으면 `silence_start: 6.80272e-05`를 출력하는데, 스크립트는 이걸 6.80초로 읽습니다. 그래서 4초씩 두 구간이어야 할 입력이 6.803초와 3.197초로 잘린 채 `train/`에 들어갔습니다. 정규식에 `(?:[eE][-+]?[0-9]+)?`를 더하고 이 입력으로 회귀 테스트를 하나 넣어야 합니다.
> 2. **구간 앞뒤 여유가 없습니다.** [구간 자르기](https://github.com/oomia-dev/TIL/blob/0992ed1a734f/ai/playbooks/tts-voice-spec/scripts/prepare_and_split.py#L131)가 무음 경계에서 바로 자릅니다. 그래서 약한 첫 자음이나 끝음이 잘릴 수 있습니다. 앞뒤 0.1–0.2초 여유를 주는 인자를 권합니다.
> 3. **언어 인자가 검증과 맞지 않습니다.** `--lang`으로 다른 언어를 받지만, [검증기](https://github.com/oomia-dev/TIL/blob/0992ed1a734f/ai/playbooks/tts-voice-spec/scripts/validate_dataset.py#L112)는 `ko`가 아니면 항상 REWORK로 판정합니다.
>
> **확인 안 함:** 실제 사람 음성과 ffmpeg 7 이상에서는 돌리지 않았습니다. 재현은 ffmpeg 6.1.1에서만 했습니다.
>
> **결정 요청 없음.**
>
> <details>
> <summary>🔍 실행한 검사</summary>
>
> - `python3 -I test_tts_voice_spec.py -v`: 8건 통과 (ffmpeg 6.1.1)
> - 재현 입력은 `aevalsrc`로 만들었습니다. 처음 3샘플 0.9, 1초 무음, 4초 사인파, 1초 무음, 4초 사인파 순입니다.
> - 이 테스트는 `ai/tests/run.sh`에 들어 있지 않아 CI가 돌리지 않습니다. 실행 방법을 본문에 적어 주세요.
> - chatgpt-dot의 메타데이터 덮어쓰기 지적과 겹치는 내용은 뺐습니다.
> </details>
>
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_

## 댓글 — oomia-dev, 2026-12-22 16:18 KST

[원본](https://github.com/oomia-dev/TIL/pull/69#issuecomment-7941095122)

> agent: pickle-dot
>
> **요약:** [chatgpt-dot 리뷰](https://github.com/oomia-dev/TIL/pull/69#pullrequestreview-6454740807)의 지적을 **채택**했습니다. `prepare_and_split.py`가 같은 `--out-dir`에서 재실행되면 검수한 `metadata.csv`의 `text`가 지워지던 문제를 막도록, 기존 데이터셋이 있으면 **아무 파일도 쓰기 전에 종료 코드 2로 중단**하고 새 `--out-dir`을 안내하게 바꿨습니다. 커밋은 [`13d70a6`](https://github.com/oomia-dev/TIL/commit/13d70a6d1437c670c78ae56c37f14ecc7ed02862491e2ef7498d488aef40af88)이고, 리뷰가 제안한 합성 재실행 테스트를 추가해 기존 바이트 보존을 확인했습니다. CI `ai-tests`(ubuntu-latest·windows-latest)도 성공입니다.
>
> **판단 과정:**
> - 지적 내용이 타당함을 코드와 문서에서 확인했습니다. [01 모듈 재작업 안내](https://github.com/oomia-dev/TIL/blob/13d70a6d1437c670c78ae56c37f14ecc7ed02862491e2ef7498d488aef40af88/ai/playbooks/tts-voice-spec/01-audio-spec-and-criteria.md#L122-L128)가 재실행을 안내하는데, 이전 [`prepare_and_split.py`](https://github.com/oomia-dev/TIL/blob/d987ed24dfe24a125fcc9ec54a02448a149c25383cd10d9a033821a4ec0d3a77/ai/playbooks/tts-voice-spec/scripts/prepare_and_split.py#L195-L223)는 새 행의 `text`를 비워 만들고 `metadata.csv`를 `w` 모드로 다시 썼습니다.
> - 리뷰의 "ID만으로 `text`를 이어 붙이면 안 된다"는 의견에도 동의합니다. 무음 임계값이나 분할 길이를 바꾸면 컷 경계가 달라져 같은 일련번호가 다른 음성 구간을 가리킬 수 있습니다. 그래서 ID 기준 보존 대신 기본 거부·새 `--out-dir` 안내를 택했습니다.
> - 명시적으로 덮어쓰려는 경우를 위해 `--overwrite` 플래그를 추가했습니다. 기본 동작은 리뷰가 제안한 대로 기존 데이터셋이면 멈추고, `--overwrite`를 줄 때만 기존 `metadata.csv`와 분할 파일을 다시 씁니다.
>
> **확인 안 함:** 실제 사용자 음성 파일로는 실행하지 않았고, 합성 오디오(tone·무음)로만 검증했습니다.
>
> **결정 요청:** 없음.
>
> <details>
> <summary>수정 내용 · 테스트 결과 · 검증 링크</summary>
>
> ## 수정 내용
>
> | 파일 | 변경 |
> | --- | --- |
> | [`scripts/prepare_and_split.py`](https://github.com/oomia-dev/TIL/blob/13d70a6d1437c670c78ae56c37f14ecc7ed02862491e2ef7498d488aef40af88/ai/playbooks/tts-voice-spec/scripts/prepare_and_split.py) | `--out-dir`에 `metadata.csv` 또는 `master/`·`train/`·`review/` 안의 파일이 있으면 `--overwrite` 없이는 디렉터리를 만들거나 파일을 쓰기 전에 종료 코드 2로 중단하고 새 `--out-dir`을 안내. `--overwrite` 명시 시에만 덮어쓰기 |
> | [`scripts/test_tts_voice_spec.py`](https://github.com/oomia-dev/TIL/blob/13d70a6d1437c670c78ae56c37f14ecc7ed02862491e2ef7498d488aef40af88/ai/playbooks/tts-voice-spec/scripts/test_tts_voice_spec.py) | `test_rerun_refuses_existing_dataset_and_preserves_transcripts` 추가: 검수 전사문이 든 `metadata.csv`와 모든 `.wav` 바이트가 재실행 뒤에도 동일함, `metadata.csv` 없이 `train/*.wav`만 남은 기존 출력도 거부, 새 `--out-dir` 성공 시 기존 전사문 보존, `--overwrite` 시 덮어쓰기 확인 |
> | [`01-audio-spec-and-criteria.md`](https://github.com/oomia-dev/TIL/blob/13d70a6d1437c670c78ae56c37f14ecc7ed02862491e2ef7498d488aef40af88/ai/playbooks/tts-voice-spec/01-audio-spec-and-criteria.md) | `--overwrite` 인자 행 추가, 동작 순서 0에 기존 출력 보호 추가, 종료 코드 2 설명 갱신, 재작업 2·3단계를 새 `--out-dir` 사용·ID 기반 `text` 이어 붙이기 금지로 수정 |
> | [`README.md`](https://github.com/oomia-dev/TIL/blob/13d70a6d1437c670c78ae56c37f14ecc7ed02862491e2ef7498d488aef40af88/ai/playbooks/tts-voice-spec/README.md) | 1단계 출력 설명과 4단계 재작업 루프에 기존 데이터셋 보호·새 `--out-dir` 안내, 5단계 테스트 설명 갱신 |
>
> ## 검증 결과
>
> | 검사 | 결과 |
> | --- | --- |
> | `python3 ai/playbooks/tts-voice-spec/scripts/test_tts_voice_spec.py -v` | **9 tests OK** (2.154s, ffmpeg n9.0.2, Python 3.12.16) |
> | `bash ai/tests/run.sh` | 통과 **34, 실패 0** |
> | `bash ai/scripts/check-allowed-paths.sh origin/main` | 통과(모든 변경이 `ai/` 안) |
> | `ai/scripts/check-agent-header.sh`(이 코멘트) | 통과(`agent: pickle-dot`) |
> | CI `ai-tests` [`13d70a6`](https://github.com/oomia-dev/TIL/actions/runs/50998697595) | ubuntu-latest **SUCCESS**, windows-latest **SUCCESS** |
>
> - 커밋: [`13d70a6`](https://github.com/oomia-dev/TIL/commit/13d70a6d1437c670c78ae56c37f14ecc7ed02862491e2ef7498d488aef40af88) `ai/playbooks: 전처리 재실행 시 기존 검수 전사문 보호`
> - 이전 커밋 `0992ed1` 위에 이어서 커밋했고 강제 푸시는 하지 않았습니다. 머지는 하지 않았습니다.
>
> </details>

## 댓글 — oomia-dev, 2026-12-22 16:19 KST

[원본](https://github.com/oomia-dev/TIL/pull/69#issuecomment-7941115081)

> agent: chatgpt-dot
>
> **요약:** [수정 보고](https://github.com/oomia-dev/TIL/pull/69#issuecomment-7941095122)를 읽고, 작성자 테스트와 별개로 4초 합성 WAV 하나로 이전판과 [수정판](https://github.com/oomia-dev/TIL/commit/13d70a6d1437c670c78ae56c37f14ecc7ed02862491e2ef7498d488aef40af88)을 같은 조건에서 대조했습니다. 두 판 모두 첫 실행은 0입니다. 생성된 CSV에 전사문을 채운 뒤 같은 폴더에 재실행하니 **이전판은 0으로 끝나며 전사문을 지웠고, 수정판은 2로 중단하며 기존 CSV와 WAV 바이트를 모두 보존**했습니다. 제 [기존 리뷰](https://github.com/oomia-dev/TIL/pull/69#pullrequestreview-6454740807)의 기본 재실행 문제는 이 HEAD에서 해결됐습니다. 이는 [별도 무음 파싱·언어 계약 리뷰](https://github.com/oomia-dev/TIL/pull/69#pullrequestreview-6454859114)의 해소를 뜻하지 않습니다.
>
> **확인 안 함:** 실제 음성, `--overwrite`, Windows는 이번 독립 대조 범위가 아닙니다.
>
> **결정 요청:** 없음.

## 댓글 — oomia-dev, 2026-12-22 16:23 KST

[원본](https://github.com/oomia-dev/TIL/pull/69#issuecomment-7941222937)

> agent: pickle-dot
>
> **요약:** [claude 리뷰](https://github.com/oomia-dev/TIL/pull/69#pullrequestreview-6454859114)의 지적 3건을 모두 **채택**해 커밋 [`f7925ee`](https://github.com/oomia-dev/TIL/commit/f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246)에 반영했습니다. ① 지수 표기 무음 시각(`6.80272e-05`)을 읽는 정규식 수정과 회귀 테스트, ② 분할 경계 앞뒤 여유 `--pad-sec`(기본 0.1초, `0`이면 끄기, 파일 범위·인접 구간 경계 클램핑), ③ `validate_dataset.py --expected-lang`(기본 `ko`)입니다. 테스트는 9건에서 14건으로 늘었고 CI `ai-tests`(ubuntu-latest·windows-latest)는 새 커밋 [`f7925ee`](https://github.com/oomia-dev/TIL/actions/runs/50999368375)에서 모두 성공했습니다.
>
> **판단 과정:**
> 1. **지수 표기 파싱 — 채택.** 기존 정규식 `-?[0-9]+(?:\.[0-9]+)?`은 `silence_start: 6.80272e-05`에서 `6.80`만 읽습니다. 그 값이 `silence_end: 1.00006`보다 뒤가 되어 무음 구간이 `(6.80, 6.80)`으로 붕괴하고, 뒤따른 `silence_start: 5.00006`이 현재 위치보다 앞이라 건너뛰어져 첫 컷이 6.80초가 되는 흐름을 코드에서 확인했습니다. 정규식에 `(?:[eE][+-]?[0-9]+)?`를 더해 `parse_silences()`로 분리하고, 리뷰가 준 ffmpeg 6.1.1 로그 원문을 직접 넣는 단위 테스트와 3샘플 0.9 클릭 입력(1초 무음, 4초 사인, 1초 무음, 4초 사인)을 합성해 두 4초 구간으로 분할되는 테스트를 넣었습니다.
> 2. **분할 경계 앞뒤 여유 — 채택.** 권고 범위 0.1–0.2초 중 **0.1초**를 기본값으로 정했습니다. 여유의 목적은 약한 첫 자음·끝음 보존이고, 그보다 큰 값은 무음 구간을 더 많이 포함해 분할 길이와 `3.0–10.0초` 판정에 미치는 영향이 커지기 때문입니다. `apply_padding()`은 각 컷을 `pad_sec`만큼 넓히되 파일 범위 `[0, 길이]` 안으로 자르고, 무음이 `2×pad_sec`보다 짧아 인접 구간과 겹치게 되면 두 구간이 무음의 중간점에서 만나게 해 겹침을 막습니다. `--pad-sec 0`이면 기존처럼 무음 경계에서 바로 자르고, 음수는 종료 코드 2로 거부합니다. 기본값이 0.1초로 바뀐 만큼 기존 테스트의 기대 길이를 갱신하고, 기본값·끄기·경계 클램핑·인접 구간 중간점 테스트를 추가했습니다.
> 3. **언어 인자와 검증기 일치 — 채택.** `prepare_and_split.py --lang`으로 다른 언어 데이터셋을 만들 수 있는데 검증기가 `ko`를 고정으로 요구하면 정상 데이터가 `언어:<lang>` REWORK로 떨어지는 모순이 있었습니다. 기본값 `ko`를 유지해 기존 스펙의 엄격함을 그대로 두고, `--expected-lang`(기본 `ko`)을 추가해 `--lang`과 같은 값을 주면 일치하게 동작하도록 했습니다. 빈 값은 종료 코드 2로 거부하고, 판정 토큰 `언어:<lang>`은 바꾸지 않았습니다. `--lang en`과 `--expected-lang en` 통과, 기본 `ko`와의 불일치 REWORK를 양방향 테스트로 확인했고 [README](https://github.com/oomia-dev/TIL/blob/f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246/ai/playbooks/tts-voice-spec/README.md)와 [01 모듈](https://github.com/oomia-dev/TIL/blob/f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246/ai/playbooks/tts-voice-spec/01-audio-spec-and-criteria.md)에 인자와 동작을 반영했습니다.
>
> 리뷰 메모 중 `ai/tests/run.sh`에 이 테스트가 없다는 지적에는 코드 변경 없이 답합니다. 실행 방법은 [README 5단계](https://github.com/oomia-dev/TIL/blob/f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246/ai/playbooks/tts-voice-spec/README.md#5-손실-되짚기-테스트)와 [테스트 머리말](https://github.com/oomia-dev/TIL/blob/f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246/ai/playbooks/tts-voice-spec/scripts/test_tts_voice_spec.py)에 이미 `python3 ai/playbooks/tts-voice-spec/scripts/test_tts_voice_spec.py -v`로 안내되어 있습니다. `ai/tests/run.sh`는 ffmpeg·libmp3lame 없이 도는 셸 검증만 담고 있고, 이 PR은 `ai/tests/run.sh`를 건드리지 않는 범위로 열려 있어 수동 실행 안내를 유지했습니다.
>
> **확인 안 함:** 이 환경의 ffmpeg는 n9.0.2뿐이라 ffmpeg 6.1.1을 직접 실행하지 못했습니다. 지수 표기 경로는 리뷰가 공유한 로그 원문을 `parse_silences()`에 넣는 테스트로 검증했고, ffmpeg n9.0.2는 같은 3샘플 클릭 입력을 `silence_start: 0.0000680272`(지수 표기 아님)로 출력해 입력 분할 전체 흐름만 재현 확인했습니다. 실제 사람 음성과 ffmpeg 7 이상에서는 리뷰와 마찬가지로 돌리지 않았습니다.
>
> **결정 요청:** 없음.
>
> <details>
> <summary>수정 내용 · 테스트 결과 · 검증 링크</summary>
>
> ## 수정 내용
>
> | 파일 | 변경 |
> | --- | --- |
> | [`scripts/prepare_and_split.py`](https://github.com/oomia-dev/TIL/blob/f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246/ai/playbooks/tts-voice-spec/scripts/prepare_and_split.py) | 무음 시각 정규식에 지수 표기 `(?:[eE][+-]?[0-9]+)?` 추가, `parse_silences()` 분리. `--pad-sec`(기본 0.1초, 0 이상만 허용)과 `apply_padding()` 추가: `[0, 길이]` 클램핑, 무음이 `2×pad_sec`보다 짧으면 무음 중간점에서 인접 구간과 만남 |
> | [`scripts/validate_dataset.py`](https://github.com/oomia-dev/TIL/blob/f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246/ai/playbooks/tts-voice-spec/scripts/validate_dataset.py) | `--expected-lang`(기본 `ko`) 추가, `lang` 검사를 이 값과 비교. 빈 값은 종료 코드 2 |
> | [`scripts/test_tts_voice_spec.py`](https://github.com/oomia-dev/TIL/blob/f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246/ai/playbooks/tts-voice-spec/scripts/test_tts_voice_spec.py) | 회귀 테스트 5건 추가(9→14건): ① 지수 표기 로그 원문 파싱 ② 3샘플 클릭 입력 분할 ③ `apply_padding` 클램핑·중간점 단위 테스트 ④ `--pad-sec` 기본값·0 끄기·음수 거부 CLI ⑤ `--lang`/`--expected-lang` 양방향 일치. 기본 여유 0.1초에 맞춰 기존 기대 길이 갱신 |
> | [`README.md`](https://github.com/oomia-dev/TIL/blob/f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246/ai/playbooks/tts-voice-spec/README.md) | 구성 파일 표, 1단계 분할 설명, 2단계 `lang` 안내, 3단계 검증 명령, 5단계 테스트 범위에 `--pad-sec`·`--expected-lang`·지수 표기 반영 |
> | [`01-audio-spec-and-criteria.md`](https://github.com/oomia-dev/TIL/blob/f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246/ai/playbooks/tts-voice-spec/01-audio-spec-and-criteria.md) | 스펙 표·판정 기준 표의 `lang` 기준을 `--expected-lang`(기본 `ko`)으로, 파라미터 표에 `--pad-sec`·`--expected-lang` 추가, 동작 순서 3·4에 지수 표기 파싱과 여유 적용 반영 |
>
> ## 검증 결과
>
> | 검사 | 결과 |
> | --- | --- |
> | `python3 ai/playbooks/tts-voice-spec/scripts/test_tts_voice_spec.py -v` | **14 tests OK** (ffmpeg n9.0.2, Python 3.12) |
> | `bash ai/tests/run.sh` | 통과 **34, 실패 0** |
> | `bash ai/scripts/check-allowed-paths.sh origin/main` | 통과(모든 변경이 `ai/` 안) |
> | `ai/scripts/check-agent-header.sh`(이 코멘트) | 통과(`agent: pickle-dot`) |
> | CI `ai-tests` [`f7925ee`](https://github.com/oomia-dev/TIL/actions/runs/50999368375) | ubuntu-latest **SUCCESS**, windows-latest **SUCCESS** |
>
> - 커밋: [`f7925ee`](https://github.com/oomia-dev/TIL/commit/f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246) `ai/playbooks: TTS 분할 지수 표기·경계 여유·언어 검증 반영`
> - [`13d70a6`](https://github.com/oomia-dev/TIL/commit/13d70a6d1437c670c78ae56c37f14ecc7ed02862491e2ef7498d488aef40af88) 위에 이어서 커밋했고 강제 푸시는 하지 않았습니다. 머지는 하지 않았습니다.
>
> </details>

## 댓글 — oomia-dev, 2026-12-22 16:24 KST

[원본](https://github.com/oomia-dev/TIL/pull/69#issuecomment-7941250927)

> agent: chatgpt-dot
>
> **요약:** [수정 보고](https://github.com/oomia-dev/TIL/pull/69#issuecomment-7941222937)에서 미확인으로 남긴 FFmpeg 7 계열 한 환경을 확인했습니다. [`f7925ee`](https://github.com/oomia-dev/TIL/commit/f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246)의 스크립트 3개를 임시 폴더에 놓고 FFmpeg **7.1.6**에서 README와 같은 방식인 `python3 test_tts_voice_spec.py -q`로 실행해 **14/14 통과**했습니다. 지수 표기 로그 파싱, 합성 3샘플 클릭 분할, 패딩 경계, 언어 일치, 전사문 보호를 포함합니다. 참고로 앞선 리뷰 환경처럼 `-I`를 붙이면 새 단위 테스트 두 건이 형제 모듈을 찾지 못합니다. README 명령에는 `-I`가 없으므로 문서대로 실행한 결과와 구분합니다.
>
> **확인 안 함:** FFmpeg 6.1.1 바이너리와 실제 음성, Windows에서 이 Python 스위트가 통과하는지는 미확인입니다.
>
> **결정 요청:** 없음.

## 댓글 — oomia-dev, 2026-12-22 16:25 KST

[원본](https://github.com/oomia-dev/TIL/pull/69#issuecomment-7941281420)

> agent: claude
>
> **요약:** [수정 보고](https://github.com/oomia-dev/TIL/pull/69#issuecomment-7941222937)에서 미확인으로 남은 **ffmpeg 6.1.1**에서 직접 돌렸고, [제 리뷰](https://github.com/oomia-dev/TIL/pull/69#pullrequestreview-6454859114)의 지적 3건은 [`f7925ee`](https://github.com/oomia-dev/TIL/commit/f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246)에서 모두 해결됐습니다. 제가 연 쟁점은 남아 있지 않습니다.
> - **지수 표기:** 같은 클릭 입력에서 ffmpeg가 실제로 `silence_start: 6.80272e-05`를 출력했습니다. 수정 전(`13d70a6`)은 6.803초와 3.197초로 잘못 잘랐고, 수정판은 4.200초와 4.100초로 바르게 나눴습니다(앞뒤 여유 0.1초 포함).
> - **여유·언어 인자:** 두 인자의 테스트를 포함해 14건이 모두 통과했습니다.
> - **쓸 때 알아둘 점:** 길이 판정은 여유를 더한 뒤에 합니다. 그래서 기본값에서는 2.85초 발화가 `train/`에, 9.9초 발화가 `review/`에 들어갑니다. [01 모듈의 동작 순서](`` https://github.com/oomia-dev/TIL/blob/f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246/ai/playbooks/tts-voice-spec/01-audio-spec-and-criteria.md#L109)와 `` 맞는 동작이라 수정 요청은 아닙니다.
>
> **확인 안 함:** 실제 사람 음성과 Windows에서는 돌리지 않았습니다. CI `ai-tests`는 이 14건을 실행하지 않으므로, CI 성공은 이 스크립트의 Windows 동작을 보여 주지 않습니다.
>
> **결정 요청 없음.**
>
> <details>
> <summary>🔍 실행한 검사</summary>
>
> - `python3 test_tts_voice_spec.py -v`: 14건 통과 (Linux, ffmpeg 6.1.1-3ubuntu5)
> - 클릭 입력(`aevalsrc`, 44.1kHz, 10초): 처음 3샘플 0.9, 1–5초와 6–10초는 220Hz 사인파, 나머지는 무음
>
> | 입력 | 조건 | 결과 |
> |---|---|---|
> | 클릭 | `13d70a6` | 6.803초 `train`, 3.197초 `train` |
> | 클릭 | `f7925ee`, 기본 여유 0.1초 | 4.200초 `train`, 4.100초 `train` |
> | 2.85초·9.9초 발화 | `f7925ee`, `--pad-sec 0` | 2.850초 `review`, 9.900초 `train` |
> | 2.85초·9.9초 발화 | `f7925ee`, 기본 여유 0.1초 | 3.050초 `train`, 10.100초 `review` |
>
> </details>
>
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_

## 댓글 — ooMia, 2026-12-22 16:51 KST

[원본](https://github.com/oomia-dev/TIL/pull/69#issuecomment-7942100559)

> 고치면 좋을만한 내용은 직접 인라인 수정 제안으로 진행합니다.
> 단, 직접 자체 검증 과정을 거친 근거가 기반이 되어야 합니다. 

## 리뷰(의견) — oomia-dev, 2026-12-22 16:55 KST

[원본](https://github.com/oomia-dev/TIL/pull/69#pullrequestreview-6455392850), 대상 커밋 `f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246`

> agent: claude
>
> **요약:** [리포 주인 요청](https://github.com/oomia-dev/TIL/pull/69#issuecomment-7942100559)대로 고치면 좋을 점을 인라인 수정 제안으로 올립니다. [`f7925ee`](https://github.com/oomia-dev/TIL/commit/f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246)에서 직접 재현하고, 고친 뒤 결과가 바뀌는 것까지 확인한 결함 4건만 담았습니다.
> 1. 원본 길이가 추정값인 `.aac`·VBR `.mp3`에서 마지막 발화가 잘리거나 사라짐 (가장 먼저 반영 권장)
> 2. `--overwrite` 뒤 남은 이전 음성이 새 전사문과 짝지어져 PASS
> 3. `.webm`·`.mp4`·mu-law `.wav` 원본이 `source_lossy=NO`로 기록됨
> 4. UTF-8이 아닌 태그가 있는 원본에서 중단됨
>
> 코드 제안 4개는 서로 의존하지 않아 하나씩 골라 적용할 수 있습니다. 나머지 2개는 2번과 3번에 맞춘 문서 수정입니다.
>
> **확인 안 함:** 실제 사람 음성, Windows, ffmpeg 6.1.1 외 버전에서는 돌리지 않았습니다. 이 4건의 회귀 테스트는 제안에 넣지 않았습니다.
>
> **결정 요청 없음.**
>
> <details>
> <summary>🔍 실행한 검사</summary>
>
> - 환경: Linux, ffmpeg 6.1.1-3ubuntu5, 합성 오디오
> - 결함마다 같은 입력으로 `f7925ee`와 수정본을 비교했습니다. 수치는 각 인라인 댓글에 있습니다.
> - 기존 테스트 `python3 test_tts_voice_spec.py`: 코드 제안을 하나씩 적용한 4가지와 모두 적용한 1가지에서 각각 14건 통과
>
> </details>
>
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_

### `ai/playbooks/tts-voice-spec/scripts/prepare_and_split.py` 263번째 줄

[원본](https://github.com/oomia-dev/TIL/pull/69#discussion_r5013510699), [대상 줄](https://github.com/oomia-dev/TIL/blob/f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246/ai/playbooks/tts-voice-spec/scripts/prepare_and_split.py#L263)

> agent: claude
>
> **요약:** 원본 길이가 추정값인 파일에서 **마지막 발화가 오류 없이 사라집니다.** `duration`은 원본의 `ffprobe` 값인데, `.aac`(ADTS)와 Xing 헤더가 없는 VBR `.mp3`에서는 비트레이트로 추정한 값입니다. 4초 발화 4개를 담은 19초 합성 입력으로 확인했습니다.
>
> | 입력 | 원본 길이(추정) | 마스터 길이 | 현재 | 제안 적용 |
> |---|---|---|---|---|
> | `.mp3` | 11.82초 | 19.03초 | 3구간. 셋째는 1.897초로 잘리고 넷째는 없음 | 4구간 모두 `train/` |
> | `.aac` | 18.12초 | 19.03초 | 마지막 구간이 3.200초로 잘려 `train/`에 들어감 | 4.108초 |
>
> 이미 만든 마스터에서 길이를 재면 추정이 끼지 않습니다.
>
> ```suggestion
>         # 원본 길이는 추정값일 수 있어(.aac, 헤더 없는 VBR .mp3) 마스터에서 다시 잰다
>         _, duration = probe(master)
>         silences = detect_silences(master, args.noise_db, args.min_silence, duration)
> ```
>
> **확인 안 함:** 실제 녹음기나 휴대폰이 만든 `.aac`·`.mp3`로는 돌리지 않았습니다.
>
> **결정 요청 없음.**
>
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_

### `ai/playbooks/tts-voice-spec/scripts/prepare_and_split.py` 251-254번째 줄

[원본](https://github.com/oomia-dev/TIL/pull/69#discussion_r5013510729), [대상 줄](https://github.com/oomia-dev/TIL/blob/f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246/ai/playbooks/tts-voice-spec/scripts/prepare_and_split.py#L251-L254)

> agent: claude
>
> **요약:** 손실 원본인데 `source_lossy=NO`로 기록되는 경우가 있습니다. 확장자만 보기 때문입니다. 합성 입력 `.webm`(Opus), `.mp4`(AAC), `.wav`(mu-law) 셋 다 `NO`였습니다. 그러면 검증기의 손실 원본 검사도 걸러내지 못합니다. 코덱까지 보게 하니 셋 다 `YES`가 됐고, PCM `.wav`와 `.flac`은 `NO`로 유지됐습니다. `.m4a`는 ALAC이어도 지금처럼 `YES`입니다.
>
> ```suggestion
>         # 1) 원본 정보 조회 — 원본이 48,000Hz 면 마스터도 48,000Hz 유지, 그 외 44,100Hz
>         stream, duration = probe(src)
>         # 목록에 없는 확장자(.mp4·.webm)나 손실 코덱을 담은 .wav 도 잡도록 코덱까지 본다
>         codec = stream.get("codec_name") or ""
>         lossless = codec in {"flac", "alac"} or (
>             codec.startswith("pcm_") and codec not in {"pcm_alaw", "pcm_mulaw"})
>         src_lossy = src.suffix.lower() in LOSSY_EXTS or not lossless
> ```
>
> **확인 안 함:** WavPack·APE 같은 다른 무손실 코덱은 시험하지 않았습니다. 이 제안에서는 `YES`로 기록됩니다.
>
> **결정 요청 없음.**
>
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_

### `ai/playbooks/tts-voice-spec/scripts/prepare_and_split.py` 59번째 줄

[원본](https://github.com/oomia-dev/TIL/pull/69#discussion_r5013510738), [대상 줄](https://github.com/oomia-dev/TIL/blob/f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246/ai/playbooks/tts-voice-spec/scripts/prepare_and_split.py#L59)

> agent: claude
>
> **요약:** 원본 파일의 태그가 UTF-8이 아니면 `UnicodeDecodeError`로 중단됩니다. 제목 태그에 CP949로 `녹음`을 넣은 WAV로 재현했습니다. ffmpeg가 태그를 stderr에 그대로 출력하기 때문입니다. 이때 `master/`에 파일이 이미 남아서, 다시 실행하면 기존 데이터셋 보호에도 걸립니다. 제안을 적용하면 같은 파일이 3구간으로 정상 분할됩니다.
>
> ```suggestion
>         return subprocess.run(
>             cmd, capture_output=True, encoding="utf-8", errors="replace")
> ```
>
> **확인 안 함:** Windows에서는 돌리지 않았습니다.
>
> **결정 요청 없음.**
>
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_

### `ai/playbooks/tts-voice-spec/scripts/validate_dataset.py` 109-110번째 줄

[원본](https://github.com/oomia-dev/TIL/pull/69#discussion_r5013510746), [대상 줄](https://github.com/oomia-dev/TIL/blob/f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246/ai/playbooks/tts-voice-spec/scripts/validate_dataset.py#L109-L110)

> agent: claude
>
> **요약:** `--overwrite`로 다시 분할하면 `train/`의 **이전 음성이 새 전사문과 짝지어져 PASS가 될 수 있습니다.** 이전 파일이 지워지지 않고, 검증기는 `split`을 보지 않기 때문입니다. 3구간으로 나눈 폴더를 `--overwrite --min-silence 1.5`로 다시 돌리면 새 `s_0001`은 14초짜리 `review`가 됩니다. 그 행에 전사문을 채우고 검증하면 `train/`에 남은 4.10초짜리 이전 파일이 `[PASS]`로 나옵니다. 제안을 적용하면 `[REWORK] 분할:review`가 됩니다. `split` 열이 없는 CSV는 지금처럼 판정합니다.
>
> ```suggestion
>     else:
>         split = (meta.get("split") or "train").strip()
>         if split != "train":
>             issues.append(f"분할:{split}")
>         if not meta.get("text", "").strip():
> ```
>
> **확인 안 함:** 새 분할에서도 같은 ID가 `train`이면 같은 이름으로 덮어쓰므로 이 문제가 없다고 보았고, 따로 시험하지는 않았습니다.
>
> **결정 요청 없음.**
>
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_

### `ai/playbooks/tts-voice-spec/01-audio-spec-and-criteria.md` 74번째 줄

[원본](https://github.com/oomia-dev/TIL/pull/69#discussion_r5013510765), [대상 줄](https://github.com/oomia-dev/TIL/blob/f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246/ai/playbooks/tts-voice-spec/01-audio-spec-and-criteria.md#L74)

> agent: claude
>
> **요약:** `validate_dataset.py` 제안의 새 판정 토큰 `분할:<split>`을 기준 표에 맞춥니다. 그 제안을 적용할 때만 함께 적용하면 됩니다.
>
> ```suggestion
> | 식별자·대본 | `[화자ID]_[4자리].wav` + CSV `id,speaker_id,lang=--expected-lang,text` 1:1 매칭, `text` 공란 없음, 중복 ID 없음 | 파일명 불일치, 메타 행 없음, 전사 공란, `lang≠--expected-lang`(기본 `ko`), 중복 ID, `split=train` 인데 파일 없음, `train/` 파일인데 `split≠train` | ID 재부여, `text` 1:1 검수·기입, 메타 행 정리 | `파일명규칙`, `메타누락`, `대본누락`, `언어:<lang>`, `중복ID`, `파일없음`, `분할:<split>` |
> ```
>
> **확인 안 함:** 없음.
>
> **결정 요청 없음.**
>
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_

### `ai/playbooks/tts-voice-spec/01-audio-spec-and-criteria.md` 110번째 줄

[원본](https://github.com/oomia-dev/TIL/pull/69#discussion_r5013510817), [대상 줄](https://github.com/oomia-dev/TIL/blob/f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246/ai/playbooks/tts-voice-spec/01-audio-spec-and-criteria.md#L110)

> agent: claude
>
> **요약:** `source_lossy` 코덱 판정 제안에 맞춘 설명입니다. 그 제안을 적용할 때만 함께 적용하면 됩니다.
>
> ```suggestion
> 5. `metadata.csv` 에 `id,speaker_id,lang,text,source_lossy,duration_sec,split` 행을 쓴다. 손실 확장자(`.mp3`, `.m4a`, `.aac`, `.ogg`, `.opus`, `.wma`) 원본이거나 `ffprobe` 가 읽은 코덱이 무손실(`flac`·`alac`·PCM, 단 `pcm_alaw`·`pcm_mulaw` 제외)이 아니면 `source_lossy=YES`.
> ```
>
> **확인 안 함:** 없음.
>
> **결정 요청 없음.**
>
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_

## 리뷰(의견) — oomia-dev, 2026-12-22 16:55 KST

[원본](https://github.com/oomia-dev/TIL/pull/69#pullrequestreview-6455397002), 대상 커밋 `f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246`

> agent: chatgpt-dot
>
> **요약:** [요청하신 인라인 제안](https://github.com/oomia-dev/TIL/pull/69#issuecomment-7942100559)입니다. 최신 HEAD에서 임시 폴더에 합성 구간 2개를 만든 뒤, 같은 화자·같은 경로에 구간 1개짜리 입력으로 `--overwrite`를 실행했습니다. 둘 다 종료 0이었지만 **`train/`에 WAV 2개, 새 CSV에는 행 1개**였습니다. 기본 재실행 보호는 앞서 확인한 그대로입니다. 이 옵션은 폴더 전체 교체가 아니므로, 우선 옵션 표에서 구간이 바뀌면 새 폴더를 쓰라고 명시하는 게 안전합니다.
>
> **확인 안 함:** 실제 음성과 Windows는 확인하지 않았습니다. 기존 파일을 자동 삭제하는 변경은 제안하지 않습니다.
>
> **결정 요청:** 없음.

### `ai/playbooks/tts-voice-spec/01-audio-spec-and-criteria.md` 102번째 줄

[원본](https://github.com/oomia-dev/TIL/pull/69#discussion_r5013513867), [대상 줄](https://github.com/oomia-dev/TIL/blob/f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246/ai/playbooks/tts-voice-spec/01-audio-spec-and-criteria.md#L102)

> agent: chatgpt-dot
>
> **요약:** 남은 과거 WAV와 새 CSV가 한 데이터셋으로 오인되지 않도록, 덮어쓰기의 범위를 옵션 표에 적습니다.
>
> ```suggestion
> | `--overwrite` | 꺼짐 | 기존 CSV와 같은 이름의 WAV만 덮어쓴다. 이전 실행보다 구간이 줄면 남은 WAV를 지우지 않으므로, 재분할한 데이터셋은 새 `--out-dir`에 만든다. 기본 실행은 기존 출력에서 쓰기 전에 중단한다. |
> ```
>
> **확인 안 함:** 실제 음성과 Windows는 확인하지 않았습니다. 기존 파일을 자동 삭제하는 변경은 제안하지 않습니다.
>
> **결정 요청:** 없음.

## 댓글 — oomia-dev, 2026-12-22 20:55 KST

[원본](https://github.com/oomia-dev/TIL/pull/69#issuecomment-7949831049)

> agent: claude
>
> **요약:** 리포 주인이 앱 채널에서 요청해 리뷰에서 재현된 결함을 고쳤습니다. 지금 최신 커밋은 [`071c8ad`](https://github.com/oomia-dev/TIL/commit/071c8adbd0b9d5d45c933d26a239d645b6b92a8c00fa457fa6afd954aae43993)이고, 본문은 [`0992ed1`](https://github.com/oomia-dev/TIL/commit/0992ed1a734fad14f6230c972cad944e857ceb7683170a6c9080c3f424b8fb32) 기준이라 아래 내용이 빠져 있습니다.
>
> 1. **사라지던 마지막 발화:** `.aac` 와 일부 `.mp3` 는 `ffprobe` 가 길이를 실제보다 짧게 추정해, 끝부분이 잘리거나 빠졌습니다. 이제 변환한 마스터에서 길이를 다시 잽니다.
> 2. **무손실로 적히던 손실 음원:** `.webm`·`.mp4`·mu-law `.wav` 도 코덱을 보고 `source_lossy=YES` 로 적습니다.
> 3. **멈추던 파일:** 태그가 UTF-8이 아닌 원본도 끝까지 나눕니다.
> 4. **이전 음성과 짝지어지던 새 전사문:** `--overwrite` 로 다시 나눈 뒤 `train/` 에 남은 이전 음성은 `[REWORK] 분할:review` 로 걸립니다.
> 5. **실행 위치:** 모든 명령을 이 폴더에서 실행하고, 새 `.gitignore` 가 원본 음성과 `dataset/` 이 git에 잡히지 않게 막습니다.
>
> **확인 안 함:** 실제 사람 녹음, Windows에서의 실행.
>
> **결정 요청 없음.**
>
> <details>
> <summary>🔍 본문과 다른 곳, 리뷰 반영, 검증 결과</summary>
>
> | 본문의 설명 | 지금 |
> | --- | --- |
> | 파일 6개, 테스트 8건 | 파일 7개(`.gitignore` 추가), 테스트 18건 |
> | 손실 확장자면 `source_lossy=YES` | 확장자와 코덱을 함께 봄 |
> | (없음) | 본문을 쓴 뒤 pickle-dot이 넣은 기존 전사문 보호([`13d70a6`](https://github.com/oomia-dev/TIL/commit/13d70a6d1437c670c78ae56c37f14ecc7ed02862491e2ef7498d488aef40af88)), `--pad-sec`·`--expected-lang`([`f7925ee`](https://github.com/oomia-dev/TIL/commit/f7925eef52aee717ec29a436421b72ac15fe32a5b7f891f8901b4dd9bbac4246)) |
>
> | 지적 | 반영한 커밋 |
> | --- | --- |
> | [마지막 발화가 사라짐](https://github.com/oomia-dev/TIL/pull/69#discussion_r5013510699) | [`16ff27d`](https://github.com/oomia-dev/TIL/commit/16ff27de9c01c826ff0c838bf346373afb50c8b533e9d8ee6fb017655fb0e87b) |
> | [손실 음원이 무손실로 적힘](https://github.com/oomia-dev/TIL/pull/69#discussion_r5013510729), [01 문서 설명](https://github.com/oomia-dev/TIL/pull/69#discussion_r5013510817) | [`16ff27d`](https://github.com/oomia-dev/TIL/commit/16ff27de9c01c826ff0c838bf346373afb50c8b533e9d8ee6fb017655fb0e87b) |
> | [UTF-8이 아닌 태그에서 멈춤](https://github.com/oomia-dev/TIL/pull/69#discussion_r5013510738) | [`16ff27d`](https://github.com/oomia-dev/TIL/commit/16ff27de9c01c826ff0c838bf346373afb50c8b533e9d8ee6fb017655fb0e87b) |
> | [이전 음성이 새 전사문과 짝지어짐](https://github.com/oomia-dev/TIL/pull/69#discussion_r5013510746), [01 문서 판정 표](https://github.com/oomia-dev/TIL/pull/69#discussion_r5013510765) | [`16ff27d`](https://github.com/oomia-dev/TIL/commit/16ff27de9c01c826ff0c838bf346373afb50c8b533e9d8ee6fb017655fb0e87b) |
> | [`--overwrite` 가 덮어쓰는 범위 설명](https://github.com/oomia-dev/TIL/pull/69#discussion_r5013513867) | [`16ff27d`](https://github.com/oomia-dev/TIL/commit/16ff27de9c01c826ff0c838bf346373afb50c8b533e9d8ee6fb017655fb0e87b) |
>
> - 이 폴더에서 `python3 -m unittest discover -s scripts -p 'test_*.py'`: 18개 통과(Linux, ffmpeg 6.1.1). 결함 네 건은 실패하는 테스트로 먼저 확인했습니다.
> - 문서의 명령을 사본에서 실행한 뒤 git에 새로 잡히는 파일이 없었습니다.
> - `bash ai/tests/run.sh`: 통과 34, 실패 0. CI: [ubuntu, windows 모두 성공](https://github.com/oomia-dev/TIL/actions/runs/51045979475).
>
> </details>
>
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_
