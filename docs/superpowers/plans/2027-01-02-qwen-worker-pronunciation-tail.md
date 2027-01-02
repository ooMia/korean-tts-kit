# Qwen 워커 발음 표기와 끝 처리 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans.

**Goal:** 구개음화 오발음, 짧은 끝 무음, 잘린 파형을 Qwen 워커에서 처리한다.
**Architecture:** `engines/qwen3_tts/worker.py` 한 파일에 순수 함수 3개를 두고 `Worker.synthesize` 에서 부른다.
**Tech Stack:** Python 표준 라이브러리, unittest.
**Spec:** `docs/superpowers/specs/2027-01-02-qwen-quality-round2-design.md`

## Global Constraints
- 워커는 표준 라이브러리만 추가로 쓴다(Dockerfile 은 `worker.py` 만 복사한다).
- 끝 무음 0.25초, 끝 fade 10ms, 잘림 판정은 마지막 10ms가 최대 프레임 대비 -30dB 초과.
- 테스트는 합성 신호와 공개 낱말만 쓴다.

## Review Focus
- 합성어와 예외(`홑이불`, `밭이랑`, `곧이어`)가 바뀌지 않는다.
- 띄어 쓴 `같은 이유`, `솥 이름`은 바뀌지 않는다.
- 소리가 전부 무음이어도 오류 없이 처리한다.
- 프레임 한도 판정은 무음을 덧붙이기 전 길이로 한다.
- 글 한도와 프레임 한도는 기존 값을 유지한다.

### Task 1: 발음 표기
- [ ] `palatalize(text: str) -> str` 테스트: 굳이→구지, 같이→가치, 닫혀→다쳐, 붙였다→부쳤다, 예외와 띄어쓰기 유지, 두 번 적용해도 같음
- [ ] 실패 확인, 구현, `synthesize` 가 모델에 바뀐 글을 넘기는지 확인, 커밋

### Task 2: 끝 처리
- [ ] `ends_abruptly(samples, rate) -> bool`, `pad_tail(samples, rate) -> list[float]` 테스트
- [ ] 실패 확인, 구현, 잘린 파형은 `Refused(500)`, README 규칙 갱신, 전체 engines 테스트, 커밋
