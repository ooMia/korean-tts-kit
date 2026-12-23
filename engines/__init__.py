"""서드파티 TTS 엔진 래퍼 경계 (3계층 경계의 안쪽).

밖의 코드(controller, studio)는 이 패키지의 TtsEngine 인터페이스와 JSON Schema만 본다.
서드파티 프로토콜(api_v2.py 등)은 engines/<vendor>/adapter.py 안에만 둔다.
"""
