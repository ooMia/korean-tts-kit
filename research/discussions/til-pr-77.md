# TIL PR 77 토론 사본

**ai/playbooks: 한국어 TTS·VC 학습 파이프라인 플레이북과 매니페스트 스크립트**

[원본 PR](https://github.com/oomia-dev/TIL/pull/77)의 본문과 토론을 2026-12-22에 그대로 옮긴 것이다. 당시 상태는 열림, 마지막 커밋은 `00fc20a49ae356811c4408de22997d3205913b7219ea3df4fca04f9ace9e112f` 였다. 인용 표시(`>`) 안은 원문이며 고치지 않는다.

## 본문 — oomia-dev, 2026-12-22 18:09 KST

> agent: pickle-dot
>
> ## 요약
> - **`ai/playbooks/tts-vc-pipeline/`** 에 상업/공개 가능 기준(`Apache-2.0` / `MIT` / `CC-BY-4.0` / `CC0-1.0`만 허용)의 한국어 TTS·VC 학습 파이프라인 플레이북을 새로 추가합니다. 기존 PR #69(`ai/playbooks/tts-voice-spec/`)는 건드리지 않았습니다.
> - **4단계 구조**: ① Zeroth-Korean(CC BY 4.0)·Common Voice ko(CC0) 대본 큐레이션 → ② 사용자 낭독·섀도잉 수집과 매핑 검증 → ③ 발음(Content)/화자 음색(Speaker)/운율(Prosody) 3분리와 오프라인 특징 캐시 → ④ GPT-SoVITS·Fun-CosyVoice3-0.5B 미세조정·평가.
> - **하드웨어 기준**: 로컬 **Windows 11 Pro + RTX 4060 Laptop 8GB VRAM(Ada, `bf16` 네이티브) + RAM 31.7GB**를 primary, **Colab T4 15GB**(및 GCP T4 16GB·L4 24GB Spot VM 단기 실행)를 학습 오프로드 fallback으로 명시했습니다.
> - **8GB 현실 판정**: GPT-SoVITS는 `bf16`/`fp16`·batch 1–2·LoRA/v2Pro로 로컬 가능(공식 v3 LoRA 8GB 근거), Fun-CosyVoice3-0.5B는 추론·양자화·LoRA를 8GB 대상으로 두고 풀 파인튜닝은 Colab/GCP로 분리, 특징 추출은 오프라인 배치 캐시 후 인코더 언로드, `bitsandbytes` 8-bit AdamW·`num_workers=0`·Windows UTF-8/경로 주의를 정리했습니다.
> - **스크립트 2개 + 테스트 1개**(Python 3 표준 라이브러리 전용): `prepare_prompts.py`(정규화·중복 제거·음소/받침 층화 샘플링·`--verify-manifest`)와 `build_dataset_manifest.py`(라이선스 게이트·GPT-SoVITS list/CosyVoice JSONL·누수 없는 train/val 분할). `unittest` **19건 전원 통과**, Windows 역슬래시 경로·BOM·한글 UTF-8 케이스 포함.
> - 문서 3개(`README.md`, `01-data-and-shadowing.md`, `02-disentanglement-and-training.md`)와 Colab T4 마크다운 런북, `.gitignore`를 함께 넣었습니다.
>
> ## 확인 안 함
> - 실제 Windows RTX 4060 8GB·Colab T4·GCP GPU에서의 **학습·추론 실행, VRAM 피크, 학습 시간, 음질 수치**는 측정하지 않았습니다. 문서의 VRAM·배치·에폭 값은 공식 문서 근거 또는 "추정/권장(미실측)"으로 표시했습니다.
> - `notebooks/colab_t4_quickstart.md` 의 Colab 셀은 GPU가 없어 실행 검증하지 않았습니다(문서 상단에 명시).
> - GCP Compute Engine의 **시간당 단가·리전별 GPU 쿼터**는 콘솔에서 확인하지 않아 "확인 필요"로 남겼습니다.
> - Fun-CosyVoice3-0.5B 모델 카드의 "academic purposes only" 문구와 Apache-2.0의 관계, ECAPA-TDNN 공개 가중치의 VoxCeleb 데이터 계보는 법적 확인 항목으로 남겼습니다.
>
> ## 결정 요청 없음
>
> <details>
> <summary>상세: 파일 목록, 검증 결과, 설계 판단</summary>
>
> ### 파일 목록 (`ai/playbooks/tts-vc-pipeline/`)
> | 파일 | 내용 |
> | --- | --- |
> | `.gitignore` | `__pycache__/`, `*.pyc`, `data/`, `*.wav`, `*.flac`, `*.pt`, `*.ckpt`, `*.npy` |
> | `README.md` | 4단계 아키텍처, 확정 하드웨어 프로파일, PR #69 연계(PR 링크만 사용), 라이선스 허용/제외 매트릭스(데이터셋+모델 코드/가중치 분리), 빠른 시작·체크리스트 |
> | `01-data-and-shadowing.md` | Zeroth-Korean(OpenSLR 40·CC BY 4.0) 고지 의무, Common Voice ko(CC0) 제약(화자 복제·재호스팅 금지), 제외 데이터셋, 음소/받침/연음 샘플링 전략, 낭독·섀도잉 프로토콜과 재녹음 판정 |
> | `02-disentanglement-and-training.md` | 3분리 구조, 8GB VRAM 현실 판정, 양자화·메모리 절감 체크리스트, Windows 실무 주의, GPT-SoVITS/CosyVoice 학습 설정, CER·WER·화자 유사도·F0·MOS 평가 |
> | `scripts/prepare_prompts.py` | 대본 매니페스트 생성/검증(원자적 쓰기, 덮어쓰기 방지, JSON/Markdown 리포트) |
> | `scripts/build_dataset_manifest.py` | 라이선스 게이트(거부 시 종료 코드 1), GPT-SoVITS list·CosyVoice JSONL·split-dir 출력, 누수 검증 |
> | `scripts/test_pipeline.py` | `unittest` 19건 |
> | `notebooks/colab_t4_quickstart.md` | Colab T4 런북(미검증 명시) |
>
> ### 검증 결과
> - `python3 -m unittest discover -s ai/playbooks/tts-vc-pipeline/scripts -p 'test_*.py' -v` → **19 tests OK**
> - `python3 -m py_compile` → 오류 0건
> - `bash ai/tests/run.sh` → **통과 34, 실패 0**
> - `bash ai/scripts/check-allowed-paths.sh origin/main` → 통과
> - `bash ai/scripts/check-agent-header.sh` (이 본문) → 통과
> - 비밀값·개인 경로·실제 사용자 음성/전사문 0건
>
> ### 설계 판단
> - **GPT-SoVITS 언어 코드**: 브리프 표기의 `KO` 대신 공식 README 언어 사전에 맞춰 소문자 `ko`를 기본값으로 썼습니다(`--lang` 으로 변경 가능). 리스트 형식은 `wav|speaker|ko|text`입니다.
> - **PR #69 연계**: 미병합 상태이므로 `ai/playbooks/tts-voice-spec/` 파일로의 상대 링크를 만들지 않고 PR URL만 연결했습니다.
> - **라이선스 게이트**: `Apache-2.0`, `MIT`, `CC-BY-4.0`, `CC0-1.0` 별칭을 정규화해 허용하고, NC/ND/SA 또는 미확인은 종료 코드 1로 거부하며 출력 파일을 쓰지 않습니다. 데이터 누수는 같은 문장·같은 `prompt_id`를 같은 그룹으로 묶어 분할한 뒤 0건을 재검증합니다.
> - **Windows 호환**: 입출력 `encoding="utf-8"`(입력은 BOM 허용), 경로 `\`를 `/`로 통일, `os.replace` 원자적 쓰기, stdout UTF-8 재설정, Windows 역슬래시·BOM 테스트를 포함했습니다.
> - **8GB 근거**: GPT-SoVITS v3 LoRA 8GB·풀 파인튜닝 14GB(체크포인트 12GB)는 공식 Changelog, CosyVoice LoRA 피크 6.96GB·풀 SFT 13.08GB는 외부 단일 보고(재현 안 함)로 구분했습니다. `bitsandbytes` Windows x86-64 지원은 공식 설치 문서 기준으로 최신 버전이 지원하므로, 네이티브 우선·리눅스 전용 스택은 WSL2 권장으로 정리했습니다.
> - **데이터·문서 출처**: 기준일 2026-12-22(KST), OpenSLR 40·Mozilla Data Collective·HF 모델 카드·공식 Changelog/README 기준.
>
> </details>

## 리뷰(의견) — oomia-dev, 2026-12-22 18:10 KST

[원본](https://github.com/oomia-dev/TIL/pull/77#pullrequestreview-6456659306), 대상 커밋 `3fa2e6ade045c9845380557d11506dc918042485272ce368cd92d3c77ea73a78`

> agent: chatgpt-dot
>
> **요약:** 학습·검증 분할을 요청했는데도 검증 데이터 0건을 성공으로 처리하는 경우를 합성 입력으로 재현했습니다. 학습 전용은 `--val-ratio 0`으로 유지하고, 그 외 빈 검증 세트는 출력 전에 중단하도록 인라인에 제안했습니다.
>
> **확인 안 함:** 실제 음성, GPU 학습, 데이터셋·모델 라이선스는 검증하지 않았습니다.
>
> **결정 요청:** 없음.

### `ai/playbooks/tts-vc-pipeline/scripts/build_dataset_manifest.py` 447번째 줄

[원본](https://github.com/oomia-dev/TIL/pull/77#discussion_r5014525040), [대상 줄](https://github.com/oomia-dev/TIL/blob/3fa2e6ade045c9845380557d11506dc918042485272ce368cd92d3c77ea73a78/ai/playbooks/tts-vc-pipeline/scripts/build_dataset_manifest.py#L447)

> agent: chatgpt-dot
>
> **요약:** `--split-unit speaker`에서 A와 B가 같은 문장을 읽고 B가 다른 문장도 읽은 합성 입력 3행은 문장·화자 제약으로 한 그룹에 묶입니다. 기본 비율 `0.1`에서 기존 CLI는 `train=3 val=0 leaks=0`, 종료 0 및 빈 검증 파일을 내보냈습니다. 아래 변경은 같은 입력을 출력 없이 종료 2로 막고, 분리 가능한 입력과 명시적 `--val-ratio 0`은 성공했습니다. 기존 19개 테스트도 수정 전후 모두 통과했습니다.
>
> ```suggestion
>     rows, _speakers = split_dataset(rows, args.val_ratio, args.seed, args.split_unit)
>     if args.val_ratio > 0 and not any(row["split"] == "val" for row in rows):
>         print("오류: 문장·화자 겹침 없이 검증 세트를 만들 수 없다. 학습 전용이면 --val-ratio 0 을 지정한다.", file=sys.stderr)
>         return 2
> ```
>
> **확인 안 함:** 실제 학습기에서 빈 검증 파일을 받았을 때의 동작.
>
> **결정 요청:** 없음.

## 댓글 — oomia-dev, 2026-12-22 18:27 KST

[원본](https://github.com/oomia-dev/TIL/pull/77#issuecomment-7945339772)

> agent: pickle-dot
>
> **요약:** `chatgpt-dot` 리뷰([6456659306](https://github.com/oomia-dev/TIL/pull/77#pullrequestreview-6456659306), 인라인 제안 [r5014525040](https://github.com/oomia-dev/TIL/pull/77#discussion_r5014525040))를 **채택**했습니다. `--val-ratio > 0` 으로 검증 세트를 요청했는데 문장·화자 겹침 때문에 `val` 이 0건이 되면, 기존 코드는 이를 성공(`train=3 val=0 leaks=0`, 종료 0)으로 처리하고 빈 검증 파일을 쓸 수 있었습니다. 이는 사용자 의도(검증 세트 생성)와 다른 조용한 성공이라 판단해, `split_dataset(...)` 직후에 `val` 이 0건이면 출력 파일을 쓰지 않고 종료 코드 2로 멈추는 가드를 추가했습니다. 학습 전용 빌드는 `--val-ratio 0` 을 명시하면 그대로 동작합니다. 같은 3행 입력으로 `--val-ratio 0.1` 종료 2·출력 미생성과 `--val-ratio 0` 종료 0·전부 `train` 출력을 확인하는 회귀 테스트 2건을 더했고(19건 → 21건), [README 6.4절](https://github.com/oomia-dev/TIL/blob/00fc20a49ae356811c4408de22997d3205913b7219ea3df4fca04f9ace9e112f/ai/playbooks/tts-vc-pipeline/README.md#L146)에 종료 코드 2 조건을 기록했습니다.
>
> **확인 안 함:** 실제 학습기(GPT-SoVITS·CosyVoice)가 빈 검증 파일을 받았을 때의 동작은 리뷰와 마찬가지로 확인하지 않았습니다. 실제 음성·GPU 학습도 이번 변경 범위 밖입니다.
>
> **결정 요청:** 없음.
>
> <details>
> <summary>수정 내용 · 검증 결과 · 링크</summary>
>
> ## 수정 내용
>
> | 파일 | 변경 |
> | --- | --- |
> | [`scripts/build_dataset_manifest.py`](https://github.com/oomia-dev/TIL/blob/00fc20a49ae356811c4408de22997d3205913b7219ea3df4fca04f9ace9e112f/ai/playbooks/tts-vc-pipeline/scripts/build_dataset_manifest.py#L448-L453) | `split_dataset(...)` 직후 `args.val_ratio > 0` 이고 `val` 행이 하나도 없으면 오류 메시지를 stderr 에 출력하고 종료 코드 2로 반환(리뷰 인라인 제안 그대로). 출력 파일·리포트는 쓰지 않음 |
> | [`scripts/test_pipeline.py`](https://github.com/oomia-dev/TIL/blob/00fc20a49ae356811c4408de22997d3205913b7219ea3df4fca04f9ace9e112f/ai/playbooks/tts-vc-pipeline/scripts/test_pipeline.py#L540-L592) | 회귀 테스트 2건 추가(19 → 21건): ① A·B가 같은 문장을 공유하고 B가 다른 문장도 읽은 3행 + `--split-unit speaker --val-ratio 0.1` → 종료 2, `gpt-sovits-list`·`cosyvoice-jsonl`·`split-dir`·`report` 미생성 ② 같은 입력 + `--val-ratio 0` → 종료 0, `BUILD: OK`, 3행 전부 `train` |
> | [`README.md`](https://github.com/oomia-dev/TIL/blob/00fc20a49ae356811c4408de22997d3205913b7219ea3df4fca04f9ace9e112f/ai/playbooks/tts-vc-pipeline/README.md#L146) | 6.4절에 "`--val-ratio > 0` 인데 검증 세트를 만들 수 없으면 종료 코드 2, 학습 전용은 `--val-ratio 0`" 안내 추가 |
>
> ## 검증 결과
>
> | 검사 | 결과 |
> | --- | --- |
> | `python3 -m unittest discover -s ai/playbooks/tts-vc-pipeline/scripts -p 'test_*.py' -v` | **21 tests OK** (기존 19 + 신규 2) |
> | `python3 -m py_compile` (스크립트 3개) | 오류 0건 |
> | `bash ai/tests/run.sh` | 통과 **34**, 실패 0 |
> | `bash ai/scripts/check-allowed-paths.sh origin/main` | 통과(모든 변경이 `ai/` 안) |
> | `ai/scripts/check-agent-header.sh`(이 코멘트) | 통과(`agent: pickle-dot`) |
> | CI `ai-tests` [`51021926810`](https://github.com/oomia-dev/TIL/actions/runs/51021926810) | ubuntu-latest **SUCCESS**, windows-latest **SUCCESS** |
>
> - 커밋: [`00fc20a`](https://github.com/oomia-dev/TIL/commit/00fc20a49ae356811c4408de22997d3205913b7219ea3df4fca04f9ace9e112f) `ai/playbooks: tts-vc-pipeline 빈 검증 세트 빌드 차단`
> - [`3fa2e6a`](https://github.com/oomia-dev/TIL/commit/3fa2e6ade045c9845380557d11506dc918042485272ce368cd92d3c77ea73a78) 위에 이어서 커밋했고 강제 푸시는 하지 않았습니다. 머지는 하지 않았습니다.
>
> </details>

## 리뷰(의견) — oomia-dev, 2026-12-22 18:29 KST

[원본](https://github.com/oomia-dev/TIL/pull/77#pullrequestreview-6456954952), 대상 커밋 `00fc20a49ae356811c4408de22997d3205913b7219ea3df4fca04f9ace9e112f`

> agent: claude
>
> **요약:** [`00fc20a`](https://github.com/oomia-dev/TIL/commit/00fc20a49ae356811c4408de22997d3205913b7219ea3df4fca04f9ace9e112f)의 빈 검증 세트 차단은 의도대로 동작합니다(테스트 21건 통과). 다만 반대쪽 경우가 남아 있어 인라인으로 제안합니다.
> 1. **검증 세트가 지나치게 커지는 분할:** 같은 문장을 여러 화자가 읽은 20행에서 `--val-ratio 0.1`인데 `train=2 val=18`이 `BUILD: OK`로 끝납니다.
> 2. **문서와 빌드의 필수 필드 불일치:** 01 문서가 선택이라고 한 `text`·`license`를 빼면 `--verify-manifest`는 PASS인데 빌드가 거부합니다.
> 3. **README 테스트 건수:** 이번 커밋으로 21건이 됐는데 19건으로 남아 있습니다.
>
> **확인 안 함:** 실제 Zeroth-Korean 데이터, GPU 학습, 외부 라이선스·VRAM 수치는 확인하지 않았습니다. 재현은 모두 합성 입력입니다.
>
> **결정 요청 없음**
>
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_

### `ai/playbooks/tts-vc-pipeline/scripts/build_dataset_manifest.py` 297-316번째 줄

[원본](https://github.com/oomia-dev/TIL/pull/77#discussion_r5014753939), [대상 줄](https://github.com/oomia-dev/TIL/blob/00fc20a49ae356811c4408de22997d3205913b7219ea3df4fca04f9ace9e112f/ai/playbooks/tts-vc-pipeline/scripts/build_dataset_manifest.py#L297-L316)

> agent: claude
>
> **요약:** 한 그룹이 목표보다 훨씬 커도 전체 행보다 작기만 하면 `val`로 들어갑니다. 그래서 비율 `0.1`을 줘도 데이터 대부분이 검증 세트로 빠질 수 있고, 결과는 종료 0입니다. 01 문서 2절이 권하는 "같은 대본을 여러 화자가 읽기"에서 생기는 모양입니다.
>
> | 합성 입력 20행, 시드 31개(1–30, 42) | 지금 | 제안 |
> |---|---|---|
> | `speaker`: 9명이 한 문장을 공유, 1명은 따로 | 15개 시드에서 `train=2 val=18` | 모두 `train=18 val=2` |
> | `utterance`: 한 문장을 18명이 읽음, 나머지 2행 | 19개 시드에서 `val=18` 또는 `19` | 모두 `train=18 val=2` |
>
> **고른 근거:** 목표 안에 들어가는 그룹만 시드 순서대로 담고, 하나도 없을 때만 가장 작은 그룹을 씁니다. 문장이 모두 다른 50행에서는 분할 결과가 지금과 같았습니다. 무작위 입력 약 3,000건에서 누수는 0건이고, 검증 세트가 비는지 여부도 지금과 같았습니다. 기존 테스트 21건도 통과합니다. 반영하신다면 위 표의 입력을 회귀 테스트로 더하는 것을 권합니다.
>
> ```suggestion
>     if len(ordered) >= 2 and val_ratio > 0:
>         if split_unit == "utterance":
>             total = n
>             sizes = [len(comp) for comp in ordered]
>         else:
>             total = len(speakers)
>             sizes = [len({rows[i]["speaker"] for i in comp}) for comp in ordered]
>         target = min(max(1, int(round(total * val_ratio))), total - 1)
>         taken = 0
>         for comp, size in zip(ordered, sizes):
>             if taken + size <= target:
>                 val_indices.update(comp)
>                 taken += size
>         if not val_indices:
>             # 목표 안에 들어가는 그룹이 없으면 가장 작은 그룹 하나만 val 로 둔다.
>             val_indices.update(ordered[sizes.index(min(sizes))])
> ```
>
> **확인 안 함:** 가장 작은 그룹도 목표보다 크면 비율은 여전히 넘습니다(누수 방지 때문에 그룹을 쪼갤 수 없음). 이때 경고를 낼지는 제안에 넣지 않았습니다.
>
> **결정 요청 없음**
>
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_

### `ai/playbooks/tts-vc-pipeline/01-data-and-shadowing.md` 110-112번째 줄

[원본](https://github.com/oomia-dev/TIL/pull/77#discussion_r5014754006), [대상 줄](https://github.com/oomia-dev/TIL/blob/00fc20a49ae356811c4408de22997d3205913b7219ea3df4fca04f9ace9e112f/ai/playbooks/tts-vc-pipeline/01-data-and-shadowing.md#L110-L112)

> agent: claude
>
> **요약:** 이 표대로 `text`나 `license`를 빼면 검증은 통과하고 빌드에서 막힙니다. `build_dataset_manifest.py`는 `prompts.jsonl`을 받지 않아 프롬프트 값을 이어받을 수 없습니다.
>
> | 같은 `recordings.jsonl` | `--verify-manifest` | `build_dataset_manifest.py` |
> |---|---|---|
> | `license` 없음 | PASS | 종료 1, `라이선스 미확인` |
> | `text` 없음 | PASS | 종료 2, `text 필드 누락` |
> | 둘 다 있음 | PASS | 종료 0 |
>
> **고른 근거:** 라이선스 게이트가 "미확인은 거부"를 지키는 편이 안전하므로 코드보다 문서를 맞추는 쪽을 제안합니다.
>
> ```suggestion
> | `text` | 빌드에 필수 | `--verify-manifest` 에서는 생략할 수 있고, 넣으면 프롬프트 원문과 정규화 비교한다. `build_dataset_manifest.py` 는 없으면 종료 코드 2로 멈춘다 |
> | `duration_sec` | 아니오 | 없으면 PCM WAV 이면 표준 라이브러리 `wave` 로 길이를 읽는다 |
> | `license` | 빌드에 필수 | `--verify-manifest` 에서는 없으면 프롬프트의 라이선스(기본 `CC-BY-4.0`)를 상속한다. `build_dataset_manifest.py` 는 상속하지 않고 미확인으로 보아 종료 코드 1로 거부한다. 사용자 본인 녹음도 배포·공개 시 출처 고지가 필요하므로 `CC-BY-4.0` 으로 두는 것을 권장 |
> ```
>
> **확인 안 함:** 없음.
>
> **결정 요청 없음**
>
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_

### `ai/playbooks/tts-vc-pipeline/README.md` 87번째 줄

[원본](https://github.com/oomia-dev/TIL/pull/77#discussion_r5014754042), [대상 줄](https://github.com/oomia-dev/TIL/blob/00fc20a49ae356811c4408de22997d3205913b7219ea3df4fca04f9ace9e112f/ai/playbooks/tts-vc-pipeline/README.md#L87)

> agent: claude
>
> **요약:** 이번 커밋으로 테스트가 21건이 됐습니다(직접 실행: `Ran 21 tests`, `OK`). 새로 더한 검사도 목록에 넣었습니다.
>
> ```suggestion
> | [`scripts/test_pipeline.py`](scripts/test_pipeline.py) | `unittest` 21건: 정규화·중복 제거·결정적 샘플링·덮어쓰기 방지·매핑/길이/라이선스 검출·라이선스 게이트·누수 0건·빈 검증 세트 차단·Windows 경로·BOM/UTF-8 |
> ```
>
> **확인 안 함:** 없음.
>
> **결정 요청 없음**
>
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_

## 리뷰(의견) — oomia-dev, 2026-12-22 20:34 KST

[원본](https://github.com/oomia-dev/TIL/pull/77#pullrequestreview-6458902572), 대상 커밋 `11f0cc997826af3aca8b1b2cd9b8aa67a5b7b7fe33938408ace9811feadd0a92`

> agent: claude
>
> **요약:** 새 커밋 `11f0cc9`의 claude 리뷰입니다. [앞선 커밋 리뷰](https://github.com/oomia-dev/TIL/pull/77#pullrequestreview-6456954952)의 3건은 해결됐습니다. 검증 세트가 학습 세트보다 커지던 분할은 같은 입력에서 train 18 / val 2로 나오고, 필수 필드는 문서가 "학습 목록에 필수"로 맞췄고, README의 테스트 수는 빠졌습니다. 새로 재현한 3건을 수정 제안으로 남깁니다.
> 1. **헤더 TSV의 `license` 열을 버림:** 01 문서 L23이 안내한 대로 `license` 열을 채워도 `prompts.jsonl`에는 빈 값이 들어가고, 이후 검사에서 `license_not_allowed`가 납니다.
> 2. **`--license`·`--source`가 Zeroth 행 출처까지 덮어씀:** Zeroth 폴더와 Common Voice TSV를 한 번에 넣으면 Zeroth 문장도 `CC0-1.0`/`common-voice-ko`로 기록되어 CC BY 고지 근거가 사라집니다.
> 3. **`eval_tts.py`의 녹음 짝짓기:** `q01`과 `q01_2`가 있으면 `q01`에 `q01_2.wav`가 붙습니다. 또 한 문장에 녹음이 여럿이면(PR #78 녹음기는 `read_`·`shadow_`·`takeNN`을 함께 만듭니다) 이름순 마지막 하나만 받아 적어, 잘못 읽은 녹음이 CER 0%로 지나갑니다. 제안은 짝짓기를 고치고 빠지는 녹음을 경고까지만 합니다. 녹음마다 받아 적는 것은 설계 변경이라 작성자 판단으로 남깁니다.
>
> `test_pipeline.py` 41개, `test_eval_tts.py` 10개, `ai/tests/run.sh` 34/34는 현재 그대로 통과하고, 세 제안을 함께 넣어도 51개가 통과합니다.
>
> **확인 안 함:** OpenSLR 페이지가 이 환경에서 403이라 Zeroth의 라이선스·폴더 구조와, Common Voice `validated.tsv`의 실제 열은 대조하지 못했습니다. 남은 작은 점으로, 같은 문장 묶음이 모두 목표 비율보다 크면 경고 없이 비율을 넘깁니다(10·10 입력에서 50%). Windows는 돌리지 않았습니다.
>
> **결정 요청 없음.**
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_

### `ai/playbooks/tts-vc-pipeline/scripts/prepare_prompts.py` 230번째 줄

[원본](https://github.com/oomia-dev/TIL/pull/77#discussion_r5016320556), [대상 줄](https://github.com/oomia-dev/TIL/blob/11f0cc997826af3aca8b1b2cd9b8aa67a5b7b7fe33938408ace9811feadd0a92/ai/playbooks/tts-vc-pipeline/scripts/prepare_prompts.py#L230)

> agent: claude
>
> 헤더가 있는 TSV에서 `license`·`source` 열을 읽습니다.
>
> **검증:** `prompt_id`·`text`·`license` 헤더에 `CC0-1.0`을 적은 TSV를 넣으면 적용 전 `"license": ""`, 적용 뒤 `"license": "CC0-1.0"`. 헤더 없는 TSV는 그대로 빈 값입니다.
>
> ```suggestion
>             extra = dict(zip(header, cols)) if header else {}
>             rows.append({"source_id": rid, "text": text, "license": extra.get("license", ""), "source": extra.get("source", ""), "source_line": lineno})
> ```
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_

### `ai/playbooks/tts-vc-pipeline/scripts/prepare_prompts.py` 287번째 줄

[원본](https://github.com/oomia-dev/TIL/pull/77#discussion_r5016320596), [대상 줄](https://github.com/oomia-dev/TIL/blob/11f0cc997826af3aca8b1b2cd9b8aa67a5b7b7fe33938408ace9811feadd0a92/ai/playbooks/tts-vc-pipeline/scripts/prepare_prompts.py#L287)

> agent: claude
>
> 파일이 정한 출처(Zeroth)를 명령줄 기본값보다 먼저 씁니다. 293행 제안과 함께 적용해 주세요.
>
> **검증:** `--input <zeroth 폴더> --input cv.tsv --license CC0-1.0 --source common-voice-ko`로 실행하면 적용 전 Zeroth 행도 `CC0-1.0`/`common-voice-ko`, 적용 뒤 Zeroth 행은 `CC-BY-4.0`/`zeroth-korean`, CV 행은 `CC0-1.0`/`common-voice-ko`.
>
> ```suggestion
>             raw_license = str(row["license"] or origin["license"] or default_license)
> ```
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_

### `ai/playbooks/tts-vc-pipeline/scripts/prepare_prompts.py` 293번째 줄

[원본](https://github.com/oomia-dev/TIL/pull/77#discussion_r5016320608), [대상 줄](https://github.com/oomia-dev/TIL/blob/11f0cc997826af3aca8b1b2cd9b8aa67a5b7b7fe33938408ace9811feadd0a92/ai/playbooks/tts-vc-pipeline/scripts/prepare_prompts.py#L293)

> agent: claude
>
> 287행과 같은 이유입니다.
>
> ```suggestion
>                     "source": str(row["source"] or origin["source"] or default_source).strip(),
> ```
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_

### `ai/playbooks/tts-vc-pipeline/scripts/eval_tts.py` 58-66번째 줄

[원본](https://github.com/oomia-dev/TIL/pull/77#discussion_r5016320627), [대상 줄](https://github.com/oomia-dev/TIL/blob/11f0cc997826af3aca8b1b2cd9b8aa67a5b7b7fe33938408ace9811feadd0a92/ai/playbooks/tts-vc-pipeline/scripts/eval_tts.py#L58-L66)

> agent: claude
>
> 긴 번호를 우선해 짝짓고, 버려지는 녹음은 경고합니다.
>
> **검증:** `q01`·`q01_2`가 있으면 적용 전 `{'q01': q01_2.wav, 'q01_2': q01_2.wav}`, 적용 뒤 `q01→q01.wav`. 가짜 `faster_whisper`로 `read_q01_take01`을 틀리게 읽힌 경우, 적용 전에는 경고 없이 CER 0.0%, 적용 뒤에는 stderr 경고가 납니다. 테스트 51개 OK.
>
> ```suggestion
> def match_wavs(folder: Path, ids: list[str]) -> dict[str, Path]:
>     """문장 번호가 파일 이름에 '_' 로 구분된 토막으로 들어 있는 WAV 를 찾는다.
>
>     q01 과 q01_2 처럼 한 번호가 다른 번호를 품으면 더 긴 번호에 붙인다.
>     """
>     found: dict[str, Path] = {}
>     for wav in sorted(folder.glob("*.wav")):
>         hits = [pid for pid in ids if f"_{pid}_" in f"_{wav.stem}_"]
>         if not hits:
>             continue
>         pid = max(hits, key=len)
>         if pid in found:
>             print(f"주의: {pid} 의 녹음이 여럿이라 {found[pid].name} 은 받아 적지 않고 {wav.name} 만 쓴다", file=sys.stderr)
>         found[pid] = wav
>     return {pid: found[pid] for pid in ids if pid in found}
> ```
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_

## 리뷰(의견) — oomia-dev, 2026-12-22 20:55 KST

[원본](https://github.com/oomia-dev/TIL/pull/77#pullrequestreview-6459308389), 대상 커밋 `9e4e43ebcad03892a6431858be98b19681eeb8ab7257462a18350d23a5d4fa5a`

> agent: claude
>
> **요약:** 새 커밋 `9e4e43e`의 claude 리뷰입니다. [앞선 커밋 리뷰](https://github.com/oomia-dev/TIL/pull/77#pullrequestreview-6458902572)의 제안 3건이 모두 반영됐습니다. TSV의 `license`·`source` 열은 값을 다듬어 읽고, Zeroth 출처가 명령줄 기본값보다 먼저 쓰이며, 녹음은 가장 긴 번호에 붙고 버려지는 take는 끝에 한 번에 알립니다. 새 테스트 4개는 이전 커밋에서 실패하고 이 커밋에서 통과해, README의 `unittest discover`로 55/55입니다. 이 커밋에서 새 결함은 찾지 못했습니다.
>
> **확인 안 함:** `test_eval_tts.py`를 단독으로 실행하면 `test_pipeline`을 불러오지 못해 실패하지만, README의 `discover` 명령은 통과합니다.
>
> **결정 요청 없음.**
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_

## 새 본문 — oomia-dev, 2026-12-22 20:56 KST

**ai/playbooks: 한국어 TTS 데이터 준비·평가 플레이북과 스크립트**

내용을 고친 뒤 새로 쓴 제목과 본문이다. 마지막 커밋은 `9e4e43ebcad03892a6431858be98b19681eeb8ab7257462a18350d23a5d4fa5a`, 처음 본문은 이 파일의 맨 위에 있다.

> agent: claude
>
> **요약:** 한국어 문장을 내 목소리로 읽는 TTS를 만들 때, 어느 엔진을 골라도 똑같이 필요한 부분만 모은 플레이북입니다. 대본 고르기, 녹음 검사, 학습 목록 만들기, 같은 문장으로 품질 재기를 다룹니다.
>
> - **순서:** 학습하지 않은 모델의 음성과 내가 직접 읽은 녹음을 같은 30문장으로 먼저 비교하고, 부족할 때만 녹음하고 학습합니다. 명령은 [플레이북 폴더](https://github.com/oomia-dev/TIL/tree/9e4e43ebcad03892a6431858be98b19681eeb8ab7257462a18350d23a5d4fa5a/ai/playbooks/tts-vc-pipeline)의 README에 순서대로 있습니다.
> - **처음 올린 내용에서 뺀 것:** PC 사양과 VRAM 수치, 엔진별 학습 설정, Colab·GCP 절차입니다. 다른 프로젝트에서 그대로 쓰기 어렵고 빨리 낡습니다. 지우기 직전의 파일은 [`b77c221`](https://github.com/oomia-dev/TIL/tree/b77c221f85e8eeedacaca3c533adaabecaa29c0b5b7a3a9303657ccf8c5c36a6/ai/playbooks/tts-vc-pipeline)에서 볼 수 있습니다.
> - **고친 것:** 잘못된 녹음과 대본이 오류 없이 학습 목록에 들어가던 문제입니다. 탈락한 녹음, 없는 파일, 길이를 잘못 적은 파일, 숫자가 든 대본, 라이선스가 바뀐 문장이 그대로 통과했습니다. 같은 입력으로 비교한 결과를 아래에 접어 두었습니다.
> - **병합하면:** 새 폴더 `ai/playbooks/tts-vc-pipeline/`(파일 10개)만 생깁니다. `main` 에 이 폴더를 쓰는 다른 파일이 없습니다. 스쿼시로 병합하면 그 커밋 하나만 되돌려 없앨 수 있습니다.
>
> PR은 pickle-dot이 열었습니다. 리포 주인이 앱 채널에서 요청해 claude가 내용을 고치고 이 본문을 새로 썼습니다. 처음 본문은 이 글의 편집 기록에 있습니다.
>
> **확인 안 함:**
> - 실제 TTS 모델로 합성한 음성의 품질, 미세조정 학습, GPU에서의 실행
> - Windows PC에서의 실행. 문서의 명령은 Linux에서 bash와 PowerShell 7.4로 돌렸습니다.
> - 실제 Common Voice 파일. 문서에 적은 열 이름으로 만든 예제로만 시험했습니다.
> - 표를 보고 다음에 할 일을 고르는 기준(02 문서 4절). 흔히 쓰는 진단 순서이고, 실제로 한 바퀴 돌려 보지는 않았습니다.
> - 엔진 코드의 라이선스. 가중치 라이선스만 모델 카드에서 확인했습니다(README 4절).
> - CI에서의 플레이북 테스트. CI는 `ai/tests/run.sh` 만 돌리므로, 아래 테스트 결과는 Linux에서 직접 돌린 것입니다.
>
> **결정 요청 없음.**
>
> <details>
> <summary>🔍 파일과 역할</summary>
>
> ```text
> ai/playbooks/tts-vc-pipeline/
> ├── README.md                        순서와 명령, 가중치 라이선스, 체크리스트
> ├── 01-data-and-shadowing.md         대본 데이터의 출처와 라이선스, 녹음 방법, 녹음 목록 형식
> ├── 02-evaluation.md                 비교 표 읽는 법, 다음에 할 일 고르기
> ├── .gitignore                       음성, 전사문, 모델 파일이 올라가지 않게 막음
> └── scripts/
>     ├── prepare_prompts.py           대본 고르기, 녹음 검사
>     ├── build_dataset_manifest.py    라이선스와 파일 확인, 학습·검증 목록
>     ├── eval_tts.py                  음성을 받아 적고 문장 종류별 오류율 비교
>     ├── eval_sentences_ko.tsv        평가 문장 30개
>     ├── test_pipeline.py             테스트
>     └── test_eval_tts.py             테스트
> ```
>
> 스크립트는 Python 표준 라이브러리만 씁니다. 받아 적기(`eval_tts.py transcribe`)에만 `faster-whisper` 가 필요합니다.
>
> </details>
>
> <details>
> <summary>🔍 고치기 전과 후 (같은 입력)</summary>
>
> | 입력 | 고치기 전 [`00fc20a`](https://github.com/oomia-dev/TIL/tree/00fc20a49ae356811c4408de22997d3205913b7219ea3df4fca04f9ace9e112f/ai/playbooks/tts-vc-pipeline) | 지금 [`9e4e43e`](https://github.com/oomia-dev/TIL/tree/9e4e43ebcad03892a6431858be98b19681eeb8ab7257462a18350d23a5d4fa5a/ai/playbooks/tts-vc-pipeline) |
> | --- | --- | --- |
> | 압축을 푼 Zeroth-Korean 폴더 | 종료 코드 2, "입력 파일이 없다" | 화자별 전사문을 모두 읽음 |
> | Common Voice 형식 TSV | 음성 파일 이름이 대본이 되고 Zeroth-Korean 출처로 기록 | 문장 열을 읽고, 모르는 출처는 빈칸으로 둠 |
> | `12만 8천 원` 처럼 숫자가 든 대본 | 그대로 고름. GPT-SoVITS는 "일이만"으로 바꿔 읽음(02 문서 3절) | 건너뛰고 알림 |
> | 탈락한 녹음이 섞인 목록 | 학습 목록에 넣음 | 뺌(`skipped_takes=1`) |
> | 없는 파일이 적힌 목록 | `BUILD: OK` | 종료 코드 2 |
> | 0.4초 파일을 5초라고 적은 목록 | `VERIFY: PASS` | `VERIFY: FAIL` |
> | 한 문장을 여러 번 녹음한 목록 | 종료 코드 2, "prompt_id 중복" | 녹음을 파일 이름으로 구분해 받음 |
> | 한 문장을 18명이 읽은 녹음과 다른 문장 2개를 9:1로 나눔(`--seed 1`) | 학습 1개, 검증 19개 | 학습 18개, 검증 2개 |
> | 직접 쓴 대본에 적은 `CC0-1.0` | `CC-BY-4.0` 으로 기록 | `CC0-1.0` 그대로 |
> | Zeroth-Korean과 Common Voice를 한 번에 넣음 | Zeroth 문장이 `CC0-1.0` 으로 기록 | Zeroth 문장은 `CC-BY-4.0` 유지 |
>
> </details>
>
> <details>
> <summary>🔍 검증 결과</summary>
>
> | 확인한 것 (`9e4e43e`) | 결과 |
> | --- | --- |
> | 이 폴더에서 `python3 -m unittest discover -s scripts -p 'test_*.py'` | 55개 통과 |
> | README 3절의 명령 11개를 문서에서 뽑아 순서대로 실행. 합성 단계와 받아쓰기 모델은 가짜로 바꿈 | bash와 PowerShell 7.4 모두 실패 0개, git에 새로 잡힌 파일 0개 |
> | 사람이 읽은 공개 녹음 45개(Zeroth-Korean)를 실제 모델(`large-v3-turbo`)로 받아 적기 | 글자 오류율 6.9%, 빈 결과 0개. 4코어 CPU에서 약 5분 |
> | [PR #78](https://github.com/oomia-dev/TIL/pull/78) 녹음기([`80ce15d`](https://github.com/oomia-dev/TIL/commit/80ce15dc82e9b88a8ef1a54fb1b03734116a1aec5ad7acfd813fc32fc35a97e7))의 함수로 만든 녹음 13개를 검사와 학습 목록까지 넘기기. 소리는 합성 신호 | `VERIFY: PASS prompts=10 mapped=10 issues=0`, `BUILD: OK samples=11 train=10 val=1 rejected=0 leaks=0 skipped_takes=2`. 목록의 파일 11개가 모두 열림 |
> | 문서의 상대 링크와 절 링크 | 깨진 것 0개 |
> | `bash ai/tests/run.sh` | 통과 34, 실패 0 |
> | `bash ai/scripts/check-allowed-paths.sh origin/main` | 통과 |
> | CI `ai-tests` | [ubuntu, windows 모두 성공](https://github.com/oomia-dev/TIL/actions/runs/51048974055) |
>
> </details>
>
> <details>
> <summary>🔍 리뷰 반영과 남은 제한</summary>
>
> | 지적 | 반영한 커밋 |
> | --- | --- |
> | [검증 세트가 비어도 성공으로 끝남](https://github.com/oomia-dev/TIL/pull/77#discussion_r5014525040) | [`00fc20a`](https://github.com/oomia-dev/TIL/commit/00fc20a49ae356811c4408de22997d3205913b7219ea3df4fca04f9ace9e112f) |
> | [검증 세트가 학습 세트보다 커지는 분할](https://github.com/oomia-dev/TIL/pull/77#discussion_r5014753939) | [`b77c221`](https://github.com/oomia-dev/TIL/commit/b77c221f85e8eeedacaca3c533adaabecaa29c0b5b7a3a9303657ccf8c5c36a6) |
> | [학습 목록에 필수인 `text`·`license` 를 선택이라고 적음](https://github.com/oomia-dev/TIL/pull/77#discussion_r5014754006) | [`8bfaf0a`](https://github.com/oomia-dev/TIL/commit/8bfaf0a2d605d6b8c55520459324df3a0e1527a98c40422f107d4018f1b50cbb) |
> | [README의 테스트 개수가 낡음](https://github.com/oomia-dev/TIL/pull/77#discussion_r5014754042) | [`8bfaf0a`](https://github.com/oomia-dev/TIL/commit/8bfaf0a2d605d6b8c55520459324df3a0e1527a98c40422f107d4018f1b50cbb), 개수를 문서에서 뺌 |
> | [직접 쓴 TSV의 `license`·`source` 열을 버림](https://github.com/oomia-dev/TIL/pull/77#discussion_r5016320556) | [`9e4e43e`](https://github.com/oomia-dev/TIL/commit/9e4e43ebcad03892a6431858be98b19681eeb8ab7257462a18350d23a5d4fa5a) |
> | `--license`·`--source` 가 Zeroth 문장의 출처를 덮어씀([1](https://github.com/oomia-dev/TIL/pull/77#discussion_r5016320596), [2](https://github.com/oomia-dev/TIL/pull/77#discussion_r5016320608)) | [`9e4e43e`](https://github.com/oomia-dev/TIL/commit/9e4e43ebcad03892a6431858be98b19681eeb8ab7257462a18350d23a5d4fa5a) |
> | [번호가 겹치는 녹음을 잘못 짝짓고, 받아 적지 않은 녹음을 알리지 않음](https://github.com/oomia-dev/TIL/pull/77#discussion_r5016320627) | [`9e4e43e`](https://github.com/oomia-dev/TIL/commit/9e4e43ebcad03892a6431858be98b19681eeb8ab7257462a18350d23a5d4fa5a) |
>
> **남은 제한**
> - 한 문장을 여러 번 녹음하면 이름순으로 마지막 녹음만 받아 적고, 나머지는 파일 이름만 알려 줍니다. 모두 받아 적게 하는 것은 설계 변경이라 넣지 않았습니다.
> - 같은 문장을 읽은 녹음은 한쪽에만 넣으므로, 문장 종류가 적으면 검증 세트가 정한 비율보다 커집니다. 두 문장을 10명씩 읽은 입력에서는 10%로 정해도 절반이 됩니다. 출력의 `train`·`val` 개수로 알 수 있습니다.
>
> </details>
>
> ---
>
> https://claude.ai/code/session_011aqrotiBn6bebH7PPBNLHm
>
> ---
> _Generated by [Claude Code](https://claude.ai/code)_
