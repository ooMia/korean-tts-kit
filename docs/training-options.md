# 학습 기록에서 설정을 바꿔 재실행하기

심화 워크벤치의 ③ 탭에서 **작업 기록 → 실행 선택 → 실험에서 조정**으로 이동한다. 모바일에서는 선택한 실행의 정보가 하단 시트에 열린다. 기본값, 기록값, 변경할 값을 비교하고 고급 파라미터를 조정한다. **이 설정으로 재실행**은 원래 승인본을 사용한다. **새 학습 설정**은 기존 녹음 검사와 최신 스냅샷 선택을 거친다. 두 경우 모두 학습 중 게이트웨이가 일시 중단될 수 있다. 학습은 새 후보를 만들고 자동 평가한다. 운영 모델을 바꾸지 않는다.

## 공통 계약

- GET /api/runs의 각 행과 GET /api/runs/{run_id}의 summary는 scripts/studio_workbench.py의 RunCore를 따른다. run_id는 실행 폴더 이름, dataset_id는 승인본 이름(과거 기록에 없으면 null), status는 학습 상태다. registered는 등록 완료이며 자동 평가 합격 여부는 별개다.
- failure는 학습 실패 시 code, message, action을 담는다. 메모리 부족을 구분하고 나머지는 로그 확인을 안내한다. 원본 오류는 기존 상세 로그에서 확인한다. 자동 평가 탈락은 /api/studio의 해당 모델 gate로 표시한다.
- compare는 등록된 모델의 회귀 조회 경로다. 기준은 운영 모델이며, 이미 측정된 조합만 표시한다. 등록 전에는 null이다. 다른 모델을 직접 고를 수 있다.
- rerun은 POST /api/train에 보낼 run_id와 dataset_id 쌍이다. 실행이 끝나지 않았거나 승인본이 없으면 null이다. 서버는 경로를 입력받지 않고 해당 실행의 데이터셋과 대조한다. 재학습 전에 기존 무결성·누수 검사를 그대로 수행한다.
- options는 실행 시 저장한 입력값이다. 이전 job.json에 값이 없으면 null이며 기본값을 과거 값으로 표시하지 않는다. 기본값은 GET /api/runs/config의 options_schema.properties에서 읽는다. read_only는 디스크의 설정 파일에 적용된다.
- POST /api/train은 기존 model_profile, mode에 선택적인 options 객체를 받는다. 지정한 값만 이번 작업에 덮어쓴다. 잘못된 키·타입·범위·간격·저장 주기나 Zero-Shot 옵션은 422, 미지원 프로필의 파인튜닝은 400이다. CLI는 같은 검사를 거치는 --options JSON을 지원한다.

## 설정 근거와 한계

engines/registry.py의 학습 어댑터 중 실제 학습은 GPT-SoVITS v2ProPlus만 지원한다. mock과 http-vendor는 빈 스키마를 반환한다. v5-turbo와 v5-dev는 Zero-Shot 전용이다. 새 숫자 설정은 어댑터의 options_schema와 실제 학습 입력 변환에 선언한다. 폼과 표는 integer 및 number 속성을 순회한다.

기본값은 [프로젝트 설정](../scripts/canary.json)의 retrain에서 읽는다. [공식 코드](https://github.com/RVC-Boss/GPT-SoVITS/blob/e91506f1fba265e1841617c3042a1573206a7351/webui.py)는 배포 이미지가 고정한 버전이다. minimum과 maximum은 입력 정책이다. 장비별 안전 범위는 확인 안 함으로 safe_min과 safe_max 모두 null이다.

|항목|기본|입력 범위·간격|근거|
|---|---:|---|---|
|배치 크기|1|1–40개, 1씩|공식 119–136, 1711–1717, 1791–1797행. 말투 쪽 상한 40을 공유 입력에 적용한다. 음색 쪽은 메모리에 따라 달라져 고정 안전 상한을 제시하지 않는다. 반정밀도가 꺼지면 기존 어댑터가 절반으로 줄인다(최소 1).|
|음색 학습|8|1–25회, 1씩|공식 123–127, 1719–1726행|
|말투 학습|15|2–50회, 1씩|공식 1799–1806행|
|텍스트 학습률 배율|0.4|0.2–0.6배, 0.05씩|공식 1728–1735행|
|중간 저장 간격|0|0은 끄기, 1회씩|[Job.problems](../engines/gpt_sovits/training.py). 고정 maximum은 생략하고 두 학습 횟수 중 작은 값을 넘으면 거부한다.|

공식 1764행의 기울기 체크포인트는 이 버전의 조정 대상이 아니다. 중간 가중치 저장 간격과 구분한다. 측정된 GPU 안전 범위나 음질 개선 효과는 확인하지 않았다.

## 검증

- scripts에서 `python -m unittest test_retrain_job test_training_boundary test_studio_api`를 실행한다. 대역 학습기로 승인본 재사용, 실제 입력 파일과 기록, 운영 모델 유지 여부를 검사한다.
- 저장소 루트에서 `python studio/scripts/test_studio.py`를 실행한다.
- Playwright와 Chromium이 있으면 `python studio/scripts/check_training_views.py NEW_OUTPUT_DIR`로 새 폴더에 두 뷰를 캡처한다. 임시 게이트웨이에 훈련 로그 3·6단계와 프로젝트 기본값으로 만든 테스트 데이터를 넣고, 학습 프로세스를 시작하기 직전의 명령까지 검사한다.
