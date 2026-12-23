#!/usr/bin/env python3
"""Cloudflare 라우터(Worker)가 읽는 트래픽 정책을 Workers KV 에 올린다. scripts/ 의 다른 스크립트가 쓴다.

정책의 기준은 언제나 이 PC 의 models/serving.json 이고 KV 는 그 사본이다. KV 에 쓴 값은 세계 각지에 퍼지는 데
60초 이상 걸릴 수 있어(https://developers.cloudflare.com/kv/concepts/how-kv-works/) 롤백을 KV 에 맡기지 않는다.
사본이 낡아 카나리로 온 요청도 게이트웨이가 prod 로 답한다.

아래 환경 변수가 모두 있을 때만 올린다. 주소와 토큰은 git 에 올리지 않는다.
  TTS_PRIMARY_ORIGIN, TTS_CANARY_ORIGIN    터널이 게이트웨이로 보내는 두 주소
  CF_ACCOUNT_ID, CF_KV_NAMESPACE_ID        TTS 전용 네임스페이스. 다른 라우터와 함께 쓰지 않는다
  CF_API_TOKEN                             그 계정의 Workers KV 편집 권한만 있는 토큰
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request

NEEDED = ("TTS_PRIMARY_ORIGIN", "TTS_CANARY_ORIGIN", "CF_ACCOUNT_ID", "CF_KV_NAMESPACE_ID", "CF_API_TOKEN")
KEY = "policy"  # 라우터가 이 이름으로 읽는다


def policy(state: dict) -> dict:
    return {
        "primary_origin": os.environ["TTS_PRIMARY_ORIGIN"],
        "canary_origin": os.environ["TTS_CANARY_ORIGIN"],
        "canary_weight": state["canary_weight"],
        "force_target": state["force_target"],
        "failover_enabled": True,
        "sticky_enabled": True,
    }


def _request(method: str, body: bytes | None = None) -> bytes:
    account, namespace = (urllib.parse.quote(os.environ[name], safe="") for name in ("CF_ACCOUNT_ID", "CF_KV_NAMESPACE_ID"))
    base = os.environ.get("CF_API_BASE") or "https://api.cloudflare.com/client/v4"
    request = urllib.request.Request(
        f"{base}/accounts/{account}/storage/kv/namespaces/{namespace}/values/{KEY}",
        data=body,
        method=method,
        headers={"Authorization": f"Bearer {os.environ['CF_API_TOKEN']}", "Content-Type": "application/octet-stream"},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.read()


def push(state: dict) -> str | None:
    """정책을 올리고 결과를 한 줄로 돌려준다. 설정이 없으면 None. 롤백을 막지 않도록 예외를 던지지 않는다."""
    if not all(os.environ.get(name) for name in NEEDED):
        return None
    new = policy(state)
    try:
        try:
            owner = json.loads(_request("GET")).get("primary_origin")
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            owner = None
        if owner not in (None, new["primary_origin"]):
            return "KV 를 바꾸지 않았다. 이 네임스페이스의 정책은 다른 서비스의 것이다. CF_KV_NAMESPACE_ID 를 확인한다."
        _request("PUT", json.dumps(new).encode())
    except (OSError, ValueError) as exc:
        return f"KV 에 정책을 올리지 못했다({exc}). 게이트웨이는 이미 바뀌었으므로 답은 맞게 나간다."
    return f"KV 에 정책을 올렸다(카나리 {new['canary_weight']}%, 강제 {new['force_target'] or '없음'}). 퍼지는 데 1분쯤 걸릴 수 있다."
