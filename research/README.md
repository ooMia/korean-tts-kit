# 연구 기록

문서의 수치와 판단이 어디서 나왔는지, 어떻게 다시 확인하는지 적는다. 2026-12-22에 [TIL PR 77](https://github.com/oomia-dev/TIL/pull/77)을 검토하며 진행했다.

## 다시 실행하기

```powershell
python research/replay.py --list
python research/replay.py
python research/replay.py online
python research/replay.py all
```

차례대로 목록, 인터넷 없이 되는 실험(약 30초), 자료를 받는 실험까지(처음에는 내려받기를 포함해 약 2분 30초), 받아쓰기 모델을 돌리는 느린 실험까지(약 8분)다. 핵심 값이 기록과 다르면 `FAIL` 과 달라진 값을 보여 준다.

- **고정한 것:** 외부 코드와 자료는 커밋이 고정된 주소에서 받아 [`sources.lock.tsv`](sources.lock.tsv)의 체크섬과 맞춰 본다. 파이썬 패키지는 하위 패키지까지 [`requirements/`](requirements/)에 버전을 적었다. `faster-whisper` 만 고정했을 때 하위 패키지 `av` 가 19.1로 올라가 받아쓰기가 멈춘 적이 있다.
- **필요한 것:** Python 3.11 이상. 목록 파일 첫 줄에 적힌 버전의 Python(E07은 3.11, 나머지는 3.13), E13P·E16은 PowerShell, E14·E17은 Node.js가 있어야 하며 없으면 그 실험만 건너뛴다. PowerShell이 다른 이름이면 환경변수 `PWSH` 로 알려 준다.
- **확인한 환경:** Linux(4코어 CPU, GPU 없음), Python 3.13.18, ffmpeg 6.1.1, PowerShell 7.4. Windows에서는 돌려 보지 않았다. E11과 E13은 bash를 쓰므로 WSL2가 필요하다.
- 통과한 출력은 [`results/`](results/)에 있다. 이 리포를 새로 복제한 폴더에서 캐시 없이 처음부터 돌려 저장한 것이다. `--save` 를 붙이면 새 출력으로 바꾼다.

## 알아낸 것

| 실험 | 확인한 사실 | 그래서 정한 것 |
| --- | --- | --- |
| E01 | 원본에 들어 있던 테스트 21개는 모두 통과한다. 아래 문제는 그 테스트가 다루지 않은 입력에서 나왔다 | 문제마다 실패하는 테스트를 먼저 쓰고 고쳤다 |
| E01 | 원본은 탈락한 녹음, 없는 파일, 이름이 겹친 파일을 학습 목록에 넣었다. 0.4초 파일을 5초라고 적어도 통과했다. Common Voice TSV를 넣으면 음성 파일 이름이 대본이 됐다 | WAV를 직접 재고, 탈락한 take는 빼고, 없는 파일과 겹친 이름은 멈춘다 |
| E01 | 원본은 다시 녹음한 take와 섀도잉이 있는 녹음기 출력을 거부했다 | 녹음을 `prompt_id` 가 아니라 파일 이름으로 구분한다 |
| E02 | `.gitignore` 가 하위 폴더에만 있으면 루트의 `data/`, `raw/`, `dataset/` 음성이 git에 잡힌다 | 루트 `.gitignore` 로 막는다 |
| E03, E03N | 1,000개 녹음(화자 12명)의 읽는 속도 중앙값은 초당 5.03자다. 12–60자 문장의 16.1%, 12–45자 문장의 2.9%가 10초를 넘는다 | 대본 길이 상한을 60자에서 45자로 낮춘다 |
| E04 | 고른 50문장 가운데 10초를 넘는 것이 60자에서는 7개, 45자에서는 0개다 | 위와 같다 |
| E05, E05N | 서로 다른 문장은 3,003개다. 숫자·영어·문장부호는 0개이고 87%가 "다"로 끝난다. 문장당 낭독자는 중앙값 7명(1–19명)이다 | 질문·숫자·영어 문장은 직접 써서 더한다. "105명이 같은 3,000문장을 읽었다"는 설명은 틀렸다 |
| E05 | 3,003개에서 50개를 고르면 1,492자, 약 4.9분이다. 평가 문장 30개는 약 2.2분이다 | 녹음 분량을 이 값으로 안내한다 |
| E06, E06R | 사람이 읽은 45개를 받아 적어도 CER이 6.9%다. 10개는 숫자로 적혔고 1개는 잡담이 섞인 녹음이라 110%였다 | 모델은 0%가 아니라 내가 읽은 녹음과 비교한다. 숫자 문장은 귀로 확인한다 |
| E06 | `small` 모델의 CER 11.0%는 숫자를 한글로 풀기만 해도 8.4%가 된다 | 받아쓰기 표기 때문에 생긴 오류를 발음 오류로 세지 않는다 |
| E06, E06P | `beam_size=1` 은 멀쩡한 녹음 2개를 빈 문장으로 적었고 `beam_size=5` 는 둘 다 적었다 | `beam_size=5` 를 쓴다 |
| E07 | GPT-SoVITS는 "12만"을 "일이만", "4.5도"를 "사(쉼)오도"로 바꾼다. 학습 목록의 "Python"은 글자 이름으로 읽는다. 추론에서는 영어를 영어 발음 모듈로 넘긴다 | 대본은 읽는 대로 한글로 적는다 |
| E08 | CosyVoice 기본 전처리는 숫자를 영어로 바꾼다("three시 fifteen분") | `text_frontend=False` 로 쓰고, 숫자는 먼저 한글로 바꾼다 |
| E09, E10, E11 | 원본 Colab 셀 6·9는 문법 오류였고, 셀 10은 Drive에 받을 폴더가 없으면 체크포인트를 옮기지 못했다. `num_workers=0` 과 `prefetch` 를 함께 쓰면 멈춘다. 공식 Space의 `train.py` 는 `--onnx_path` 를 받지 않는다 | 셀을 고치고 가중치 파일이 없으면 멈추게 했다 |
| E12 | GPT-SoVITS 학습은 `2-name2text.txt`, `4-cnhubert`, `5-wav32k` 를 읽는다. 음성 폴더를 지정하지 않으면 목록의 경로를 그대로 연다 | 특징을 따로 뽑지 않고, 목록에는 절대 경로를 쓴다 |
| E12 | GPT-SoVITS 화면의 참조 음성은 3–10초만 받는다. 언어 "한국어"는 글자를 모두 한국어로 읽고 "한국어·영어 혼합"은 영어를 따로 읽는다. 학습은 0.6초 초과 54초 미만의 음성만 쓴다 | 참조 음성을 3–10초로 안내한다 |
| E12 | CosyVoice3 공식 모델에는 `hift.pt` 가 있고 `hifigan.pt` 는 없다. 학습 코드는 가중치 파일이 없어도 경고만 한다 | 보코더는 학습하지 않는다 |
| E13, E13P | README 명령 14개가 bash와 PowerShell 7.4(Linux)에서 순서대로 실행된다 | 명령을 한 줄로 적는다 |
| E14 | 녹음기의 파서가 평가 문장 30개를 오류 없이 읽는다 | 같은 파일로 평가용 녹음도 한다 |
| E15 | Zeroth 공식 압축 파일은 `test_data_01/003/<화자>/` 아래에 전사문이 있다. `폴더/*.trans.txt` 로는 하나도 찾지 못한다 | 폴더를 넘기면 하위 폴더까지 읽는다 |
| E16 | 원본 README의 첫 명령은 PowerShell에서 문법 오류(`Missing expression after unary operator '--'`)로 멈춘다 | 줄 잇기(`\`)와 와일드카드를 쓰지 않는다 |
| E17 | 녹음기의 실제 함수로 만든 take 13개를 고르지 않고 넘겨도, 불합격 1개와 사람이 뺀 1개만 빠진다. 나머지 11개는 학습 목록에 들어가고 어느 폴더에서나 열린다 | 합격 take만 고르는 중간 스크립트를 두지 않는다 |
| E18 | 모델 카드의 가중치 라이선스는 GPT-SoVITS가 MIT, Qwen3-TTS와 Fun-CosyVoice3가 Apache-2.0, F5-TTS가 CC-BY-NC-4.0, Fish Speech 1.5가 CC-BY-NC-SA-4.0이다. Fun-CosyVoice3 카드에는 "academic purposes only" 문구도 있다 | 비상업 가중치는 쓰지 않는다. CosyVoice3는 배포하기 전에 다시 확인한다 |

숫자 5문장 중 GPT-SoVITS는 2개, CosyVoice는 5개를 틀리게 바꿨다. 이것은 **글자 변환만** 돌린 결과이고 음성을 들은 결과가 아니다.

## PR 리뷰에서 나온 결함

리뷰가 재현 방법과 함께 알려 준 결함이다. 모두 실패하는 테스트로 다시 확인한 뒤 고쳤다.

| 리뷰 | 문제 | 확인하는 테스트 |
| --- | --- | --- |
| [PR 69](https://github.com/oomia-dev/TIL/pull/69#discussion_r5013510699) | 길이가 추정값인 `.aac`·VBR `.mp3` 에서 마지막 발화가 사라짐 | `test_estimated_source_duration_keeps_last_utterance` |
| [PR 69](https://github.com/oomia-dev/TIL/pull/69#discussion_r5013510729) | `.webm`·`.mp4`·mu-law `.wav` 를 무손실로 기록 | `test_lossy_codec_is_flagged_whatever_the_extension` |
| [PR 69](https://github.com/oomia-dev/TIL/pull/69#discussion_r5013510738) | UTF-8이 아닌 태그가 든 원본에서 멈춤 | `test_source_tag_that_is_not_utf8_does_not_stop_the_run` |
| [PR 69](https://github.com/oomia-dev/TIL/pull/69#discussion_r5013510746) | 다시 나눈 뒤 남은 이전 음성이 새 전사문과 짝지어져 통과 | `test_leftover_audio_after_overwrite_is_not_passed` |
| [PR 77](https://github.com/oomia-dev/TIL/pull/77#discussion_r5014753939) | 20문장 중 18개가 검증 세트로 감 | `test_split_does_not_give_most_rows_to_validation` |
| [PR 78](https://github.com/oomia-dev/TIL/pull/78#discussion_r5014798193) | 학습 목록의 경로를 리포 루트에서 열 수 없음 | `test_gpt_sovits_list_points_to_real_files_from_any_folder` |
| [PR 77](https://github.com/oomia-dev/TIL/pull/77#discussion_r5016320556) | 직접 쓴 TSV의 `license`·`source` 열을 버리고 `CC-BY-4.0` 으로 기록 | `test_license_and_source_columns_of_own_tsv_are_kept` |
| [PR 77](https://github.com/oomia-dev/TIL/pull/77#discussion_r5016320596) | `--license`·`--source` 가 Zeroth 문장의 출처를 덮어씀 | `test_license_option_does_not_relabel_zeroth_sentences` |
| [PR 77](https://github.com/oomia-dev/TIL/pull/77#discussion_r5016320627) | 번호가 겹치는 녹음을 다른 문장과 짝짓고, 받아 적지 않은 녹음을 알리지 않음 | `test_recording_belongs_to_the_longest_matching_id`, `test_recordings_left_out_are_named` |
| [PR 78](https://github.com/oomia-dev/TIL/pull/78#discussion_r5016386918) | 파일 이름이 같아지는 두 문장 중 뒤에 녹음한 것이 저장되지 않음 | `test_core_unit_functions_and_wav_interop` |
| [PR 78](https://github.com/oomia-dev/TIL/pull/78#discussion_r5016386970) | 한 채널만 클리핑된 스테레오가 통과 | `test_clipping_in_one_stereo_channel_detected` |

PR 78의 두 결함을 고치다가 같은 저장 코드에서 하나를 더 찾았다. 녹음기가 대본의 라이선스 대신 화면의 기본값 `CC-BY-4.0` 을 적었다. `test_core_unit_functions_and_wav_interop` 이 함께 확인한다.

## TIL에 반영한 것

공개 리포에는 어느 프로젝트에서나 다시 쓸 수 있는 부분만 남겼다.

| PR | 반영한 커밋 | TIL에 있는 것 | 이 리포에만 있는 것 |
| --- | --- | --- | --- |
| [PR 77](https://github.com/oomia-dev/TIL/pull/77) | [`9e4e43e`](https://github.com/oomia-dev/TIL/commit/9e4e43ebcad03892a6431858be98b19681eeb8ab7257462a18350d23a5d4fa5a) | 대본 고르기, 녹음 검사, 학습 목록, 평가표 | PC 사양과 VRAM, 3분리 구조, 엔진별 학습 설정, Colab·GCP 절차, `eval_tts.py synth` |
| [PR 78](https://github.com/oomia-dev/TIL/pull/78) | [`80ce15d`](https://github.com/oomia-dev/TIL/commit/80ce15dc82e9b88a8ef1a54fb1b03734116a1aec5ad7acfd813fc32fc35a97e7) | 녹음기와 불량 녹음 검사 | 없음. 경로와 이름 표기만 다르다 |
| [PR 69](https://github.com/oomia-dev/TIL/pull/69) | [`071c8ad`](https://github.com/oomia-dev/TIL/commit/071c8adbd0b9d5d45c933d26a239d645b6b92a8c00fa457fa6afd954aae43993) | 음성 규격, 분할, 검사, 보관 안내 | 없음. 경로와 이름 표기만 다르다 |

## 들어 있는 자료

| 위치 | 내용 |
| --- | --- |
| `baseline/til-pr77-00fc20a/` | 수정하기 전 PR 77의 전체 사본(커밋 `00fc20a49ae356811c4408de22997d3205913b7219ea3df4fca04f9ace9e112f`). E01·E02·E04·E09의 비교 기준이며 고치지 않는다 |
| `data/zeroth_clip_seconds.json` | 녹음 1,000개의 문장과 길이 |
| `data/zeroth_unique_sentences.tsv` | 학습용 서로 다른 문장 3,003개 |
| `data/test_data_01/` | 시험용 전사문 369줄(화자 7명) |
| `data/asr_human_*` | 사람 녹음의 받아쓰기 결과. 모델과 `beam_size` 는 파일 이름에 있다 |
| `discussions/` | TIL PR 69·77·78의 본문, 댓글, 리뷰 원문 사본. 설계 이유와 검토 기록이다 |
| `experiments/` | 실험 스크립트. 파일 이름이 실험 번호로 시작한다 |

## 확인하지 않은 것

- **음성 합성.** GPT-SoVITS도 CosyVoice도 음성을 만들어 보지 않았다. 음질, 음색, 실제 서버 연결은 모른다. GPT-SoVITS 가중치의 주소와 체크섬은 `sources.lock.tsv` 의 `weights` 묶음에 있다.
- CPU에서 합성을 시험하려던 스크립트 초안은 한 번도 실행하지 않아 넣지 않았다. 합성은 `eval_tts.py synth` 로 한다.
- 각 엔진 코드의 라이선스와, 함께 내려받는 부품의 라이선스. E18은 가중치 모델 카드만 본다.
- 8GB VRAM에서의 학습, Colab GPU, 실제 Windows PC에서의 실행.
- CosyVoice3의 공식 학습 예제 원문. 접근할 수 있는 사본은 v1 예제뿐이라 [Colab 런북](../pipeline/notebooks/colab_t4_quickstart.md)의 학습 셀은 v1과 공식 Space 코드로 맞춘 것이다.
- GitHub의 최신 `train.py` 가 `--onnx_path` 를 받는지. E11은 공식 Space의 고정된 버전만 본다.

## 참고한 원문

- [Zeroth-Korean, OpenSLR 40](https://openslr.org/40/)과 [Hugging Face 사본](https://huggingface.co/datasets/kresnik/zeroth_korean)
- [GPT-SoVITS 제작자 Space](https://huggingface.co/spaces/lj1995/GPT-SoVITS-ProPlus/tree/ff04190dad5756e473c831ddad14f95c0c087669), [API와 전처리가 든 커뮤니티 사본](https://huggingface.co/kevinwang676/GPT-SoVITS-v3-api/tree/80b2033dccc8d5049c5bd652f602fdb9bcefc31f)
- [CosyVoice 공식 Space](https://huggingface.co/spaces/FunAudioLLM/Fun-CosyVoice3-0.5B/tree/8f4b0bef877a96a87bd1e317d887825badfcf0d6), [모델 카드](https://huggingface.co/FunAudioLLM/Fun-CosyVoice3-0.5B-2512), [학습 예제 커뮤니티 사본(v1)](https://huggingface.co/spaces/kevinwang676/CosyVoice-cpu/tree/f5c4e808b62a07327a344166987f3dc188a5915e)
- [PyTorch DataLoader 문서](https://docs.pytorch.org/docs/stable/data.html)
