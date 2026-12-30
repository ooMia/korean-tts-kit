# Qwen3-TTS 0.6B Base 비교용 워커. 미검증: 진짜 가중치와 GPU 로는 돌려 보지 않았다.
# 버전의 출처(2026-12-31):
#   파이썬 3.12, 설치 명령  https://github.com/QwenLM/Qwen3-TTS/blob/022e286b98fbec7e1e916cb940cdf532cd9f488e/README.md?plain=1#L108-L118
#   transformers, accelerate  qwen-tts 0.1.1 이 스스로 고정한다(pyproject.toml). torch 는 고정하지 않으므로 여기서 고정한다
#   torch 2.9.1             이 조합으로 패키지를 불러와 작은 무작위 모델로 CPU 에서 합성해 본 버전. 공식 권장이 아니다
# 시스템 패키지는 넣지 않는다. 소리 파일은 파이썬 패키지에 든 라이브러리로 읽는다.
# 켤 때 "SoX could not be found!" 와 "flash-attn is not installed" 가 나오지만 이 워커가 쓰는 길에는 필요 없다.
FROM python:3.12-slim

# PyPI 의 리눅스용 torch 에는 CUDA 런타임이 들어 있다. 호스트에는 NVIDIA 드라이버만 있으면 된다.
RUN pip install --no-cache-dir qwen-tts==0.1.1 torch==2.9.1 torchaudio==2.9.1 \
    && python -c "import torch; from qwen_tts import Qwen3TTSModel; assert torch.version.cuda"

# 가중치는 이미지에 넣지 않고 저절로 내려받지도 않는다. 받는 법은 README.md 에 있다.
ENV PYTHONUNBUFFERED=1 PYTHONUTF8=1 HF_HUB_OFFLINE=1 \
    TTS_WORKER_MODEL_DIR=/app/model TTS_WORKER_REFERENCE_DIR=/app/reference

WORKDIR /app
COPY worker.py ./

EXPOSE 8081
# 켜져 있는지만 본다. 합성할 수 있는지는 응답의 ok 가 말한다
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8081/health', timeout=3).read()"]

CMD ["python", "worker.py", "--host", "0.0.0.0"]
