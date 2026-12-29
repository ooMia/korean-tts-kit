# VoxCPM2 후보 워커. 미검증: GPU 에서 돌려 보지 않았고 worker.py 는 아직 합성하지 않는다.
# 설치 단계와 버전은 공식 저장소에서 확인한 것만 쓴다(2026-12-29).
#   설치 명령, 요구 버전  pip install voxcpm · Python 3.10 이상 3.13 미만 · PyTorch 2.5.0 이상 · CUDA 12.0 이상
#                         https://github.com/OpenBMB/VoxCPM/blob/300e4260b509066151d623dc9c0aa922cf82232b/README.md?plain=1#L94-L97
#   시스템 패키지         https://github.com/OpenBMB/VoxCPM/blob/300e4260b509066151d623dc9c0aa922cf82232b/docker/Dockerfile#L22-L26
#   함께 쓰는 버전        https://github.com/OpenBMB/VoxCPM/blob/300e4260b509066151d623dc9c0aa922cf82232b/uv.lock
# 공식 Dockerfile(학습 화면용)의 바탕 이미지는 쓰지 않는다. PyTorch 가 2.5.1 이라, 버전을 묶지 않고 설치된 transformers 가
# "PyTorch 2.6 이상이 필요하다"며 PyTorch 를 끄는 것을 확인했다. 대신 공식 잠금 파일의 조합을 그대로 고정한다.
FROM python:3.12-slim

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends libsndfile1 ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# PyPI 의 리눅스용 torch 에는 CUDA 런타임이 들어 있다. 호스트에는 NVIDIA 드라이버만 있으면 된다.
RUN pip install --no-cache-dir voxcpm==2.0.3 \
        torch==2.10.0 torchaudio==2.10.0 torchcodec==0.10.0 transformers==5.3.0 \
    && python -c "import torch; from voxcpm import VoxCPM; assert torch.version.cuda"

# 가중치는 이미지에 넣지 않고 저절로 내려받지도 않는다. 받는 법은 README.md 에 있다.
ENV PYTHONUNBUFFERED=1 PYTHONUTF8=1 HF_HUB_OFFLINE=1 TTS_WORKER_MODEL_DIR=/app/model

WORKDIR /app
COPY worker.py ./

EXPOSE 8081
# 켜져 있는지만 본다. 합성할 수 있는지는 응답의 ok 가 말한다
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8081/health', timeout=3).read()"]

CMD ["python", "worker.py", "--host", "0.0.0.0"]
