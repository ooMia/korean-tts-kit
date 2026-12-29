# 심화 워크벤치 · 실패한 작업에서 다음 행동까지

[정본과 두 참고 문서](https://github.com/ooMia/TIL/tree/2d6b054/ai/skills/ui-ux-architecture) 적용. 기준 main 47d8204. 이 디렉터리에서 `python -m http.server 8777 --bind 127.0.0.1`로 실행하고 루트 페이지를 연다. 모든 조작은 탭 안에서만 유효하다.

## 1 · 현재 흐름 (관찰 사실)

|진입 → 행동|상태와 결과 · 코드 위치|
|---|---|
|studio/workbench.html #panel-engine → 엔진·스타일 → 동적 폼 → 합성|engine-console.js loadEngines, synthesize가 상태와 오류를 표시하고 controller/app.py가 빈 글을 거부하거나 WAV를 반환한다.|
|#panel-dataset → 녹음 종류 → 실패만/전체|workbench.js renderTakes에서 문제를 고르고 재녹음하거나 채택한다. 프로필·모드는 학습 패널에도 나오며 setSelection으로 공유한다.|
|#panel-training → 설정 조회 → 실행 이력 → 로그 보기|renderConfig는 표를 그린다. renderStudio는 작업 없음·진행·중단·종료를, showRun은 단계·로그·불러오기 실패를 표시한다.|
|#panel-eval → 모델 → 회귀 비교 → 일부 배포·승격·복구|loadRegression은 저장값 또는 운영 모델을 우선하고 전체 모델을 나열한다. 자기 비교도 가능하다. renderModelDetail은 서버 판정과 사유를 표시하지만 청취 링크는 탈락 시 숨긴다. 상태 모순의 실재 여부는 확인 안 함.|

[이슈 #8](https://github.com/ooMia/korean-tts-kit/issues/8)의 13개 녹음과 참조 선명도는 과거 측정이다. 당시 검사 통과가 원인 확정을 뜻하지 않는다. 후속 댓글은 11항목 검사를 설명한다. 아래 예시는 별개인 [훈련 로그](../canary-drill.log) 2~11단계다. 합성·받아쓰기 대역을 썼으므로 실제 음질이나 운영 현황으로 해석하지 않는다. 실행 ID, 실제 장비 상태, 사용 빈도는 확인 안 함.

## 2 · 네 가지 과업에서 생기는 마찰

|사용자와 Before|합성: After · NN/g|
|---|---|
|처음 합성할 때 동적 옵션을 지나야 글 입력란이 나온다|글부터 입력하고 요청 내용을 확인한다. #2 실제 언어, #6 인식|
|실패를 찾는 사람이 실행 행에서 별도 로그 버튼을 찾는다|행 전체로 상세를 열고 목록 선택을 유지한다. #1 상태 가시성|
|다시 학습할 사람이 종료 코드와 로그를 해석해야 한다|메모리 부족과 다음 조치를 한곳에 제시한다. #9 오류 진단·복구|
|반복 실험에서 읽기 전용 표의 값을 기억한다|기본값과 초안을 나란히 보고 개별 복원한다. #6 인식, #3 통제|
|평가자가 실수로 자기 모델을 기준으로 고른다|운영 모델을 기본으로 두고 자기 선택을 막는다. #5 오류 예방|
|자동 통과를 승격 승인으로 착각할 수 있다|배포 옆에 청취 조건을 표시하고 승인 기록 재생 후 변경 전후를 확인한다. #5 오류 예방|
|되돌리기 대상은 서빙 상태와 대조해야 한다|버튼에 복귀 모델을 명시하고 확인한다. #4 일관성|

## 3 · 구조 선택

가정: 재방문자는 상세와 목록을 자주 오가며 초보자는 글부터 입력한다. 합성: 녹음·가져오기·학습·로그·평가·서빙 중 진단에 필요한 것만 남겼다. [WWDC25 359](https://developer.apple.com/videos/play/wwdc2025/359/)의 시간(기록 순서), 진행(승인 전후), 패턴(음색·말투)을 적용했다.

|§5 후보|장점|위험과 판단|
|---|---|---|
|수평 탭 + 공통 설정 화면|목록 폭 확보|실험 중 설정 왕복이 필요해 제외|
|단계형 + 단계별 입력·마지막 확인|첫 학습 순서가 명확|진단으로 바로 가기 어려워 제외|
|고정 레일 + 인라인 초안 + 상세 패널|작업 전환과 복귀가 빠르다|목록 폭이 줄지만 좁은 창에서 하단으로 옮길 수 있어 채택|

합성: §4 빈도/파급력/위험도 순으로 글 입력은 높음/낮음/낮음이라 기본 노출, 학습 설정은 중간/중간/낮음이라 한 번 펼쳐 편집한다. 값은 [기본 설정](../../scripts/canary.json) 기반이며 다음 학습용 초안이다. 승격은 낮음/높음/높음이라 별도 평가 화면에서 scripts/studio_workbench.py의 _ready_state 조건 중 해당 기록에 필요한 것만 재현한다. 실제 요청은 보내지 않는다.

## 4 · §6 자가 감사와 추적

[NN/g](https://www.nngroup.com/articles/ten-usability-heuristics/), HIG [위계](https://developer.apple.com/design/human-interface-guidelines/layout#Visual-hierarchy)·[적응](https://developer.apple.com/design/human-interface-guidelines/layout#Adaptability)·[공개](https://developer.apple.com/design/human-interface-guidelines/disclosure-controls#Disclosure-buttons), [M3 Navigation rail](https://m3.material.io/components/navigation-rail/overview) May 2025. 2026-12-29 UTC 원문 재접속은 프록시 403으로 확인 안 함. 정본의 official-sources.md 발췌를 따랐다.

[KEEP] 중요도·정렬·그룹화·점진적 공개·조작 분리·대비·키보드 접근. 합성: [FILTERED: 전용 공개 컨트롤 → HTML 버튼과 aria-expanded] [FILTERED: 시스템 색상 API → CSS 변수] [FILTERED: 전용 재질·아이콘·기기별 절 → 제외].

|조항|화면 위치와 실제 구현 · 합성|확인|
|---|---|---|
|§3.3, §5 고정 목적지|nav [role=tab] 왼쪽 → 1050px 이하 하단, 같은 DOM과 활성 알약|합성 → 작업 기록 → 실험 → 평가·배포|
|§3.2 위계 1–3|#history h1, .dataset, #rows 아래 정렬된 .record|목록과 상세 분리|
|§3.2 위계 4–5|#advanced 바로 다음 #fields|기본 접힘, 공개 버튼 한 개|
|§3.1 #1 상태|.record em과 #detail em이 records의 같은 badge 사용|세 행 일치|
|§3.1 #2·#9 복구|#info h3 다음 p, #next|메모리 부족 → 학습 조건 비교|
|§3.1 #5 실수|#baseline option:disabled|후보 둘 모두 자기 차단, 승격 후 운영 모델 자체는 base로 비교|
|§3.1 #6 인식|#deploy:disabled 옆 #reason|승인 전 차단, 승인 후 확인·취소 가능|
|§4.2 위험|dialog form, #undo|승격 후 base 복귀 확인|
|§4.2 차이|#diff, #fields button, #reset|배치 변경과 전체 복원 확인. 한 묶음이라 섹션과 전체 동일. 재시작 설정 없음|
|§6 주 행동|.primary, dialog[open] 동안 배경 강조 해제|동시 노출 최대 하나|
|§6 키보드|nav [aria-selected], #advanced[aria-expanded], :focus-visible|Tab·방향키·Space·Enter·Escape 확인|
|§6 모션|prefers-reduced-motion: no-preference에서만 전환|reduce에서 활성 애니메이션 0|

Playwright / Chromium 156.0.8078.79 헤드리스, 1440×900 및 390×844 각각 두 테마에서 네 과업을 재생했다. 합성 요청 미리보기, 세 행 상세, 설정 변경, 모의 승인·승격·복구를 확인했다. 문서 scrollWidth − innerWidth 0px, 콘솔 오류·페이지 예외 0건. 표시된 글자와 입력 요소의 계산된 색 및 가장 가까운 불투명 배경의 WCAG 상대 휘도 기준 최소 대비는 라이트 5.98:1, 다크 7.18:1이다. 실제 음성·GPU·실서비스·스크린리더는 시안 범위 밖으로 확인 안 함.
