# 외부 자료

| 자료 | 이 리포에 든 것 | 라이선스와 고지 |
| --- | --- | --- |
| Zeroth-Korean ([OpenSLR 40](https://openslr.org/40/)) | `research/data/` 의 전사문, 녹음 길이, 받아쓰기 결과. 음성은 넣지 않았다 | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Lucas Jo(Atlas Guide Inc.)와 Wonkyum Lee(Gridspace Inc.)가 만들었다. 문장 중복 제거, 녹음 길이 측정, 자동 전사를 더했다 |
| [Zod](https://github.com/colinhacks/zod) 4.6.7 | [`studio/vendor/zod.js`](studio/vendor/zod.js). 화면이 쓰는 것만 한 파일로 묶었다 | [MIT](studio/vendor/zod.LICENSE). Copyright (c) 2025 Colin McDonnell |

아래는 실험할 때 고정한 주소에서 받아 쓰며 이 리포에 넣지 않는다. 주소와 체크섬은 [`research/sources.lock.tsv`](research/sources.lock.tsv)에 있다.

| 자료 | 묶음 이름 | 라이선스 표기 |
| --- | --- | --- |
| GPT-SoVITS 제작자 Space, 가중치 | `gsv-space`, `weights` | MIT |
| GPT-SoVITS 커뮤니티 사본 | `gptsovits-mirror` | 사본에는 표기 없음(원본 프로젝트는 MIT) |
| CosyVoice 공식 Space | `cosyvoice-space` | Apache-2.0(공식 모델 카드 기준) |
| CosyVoice 커뮤니티 사본 | `cosyvoice-mirror` | 사본의 카드는 MIT, 원본 프로젝트는 Apache-2.0 |
| 가중치 모델 카드 5개 | `licenses` | 카드마다 다르다. 라이선스 표기를 읽는 데만 쓴다 |
| WeText 영어 규칙 | `wetext-en` | Apache-2.0(패키지 표기. 규칙 파일의 별도 표기는 확인하지 않음) |
