"""이 엔진과 학습기가 스스로 찍은 글에서 엔진의 이름과 경로를 빼는 곳. 표준 라이브러리만 쓴다."""

from __future__ import annotations

import re
from typing import Any

from engines.training_base import hide_places


def hide(project: Any, text: str) -> str:
    """오류의 뜻은 남기고 이름과 경로만 뺀다.

    우리가 쓰는 문구에는 쓰지 않는다. 문구는 처음부터 엔진 이름 없이 적는다.
    """
    text = hide_places(text, project.root, engine=project.sovits_root)
    text = re.sub(r"""[^\s"',:()]*(?:GPT[-_ ]?SoVITS|TTS_infer_pack)[^\s"',:()]*""", "<엔진>", text, flags=re.I)
    return re.sub(r"\b(?:api_v2|s[12]_train\w*)(?:\.py)?\b|\bs1v3\.ckpt\b|\bs2[GD]v[25]\w*(?:\.pth)?", "<엔진 파일>", text)
