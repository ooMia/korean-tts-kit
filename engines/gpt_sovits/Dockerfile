# 녹음, 학습, 평가, 합성을 한 컨테이너에서 한다. 쓰는 법은 docs/docker.md 에 있다.
# 빌드 컨텍스트는 저장소 루트다(compose.yaml 의 tts). 따로 빌드하려면 루트에서 docker build -f engines/gpt_sovits/Dockerfile -t korean-tts-kit .
# 바탕 이미지는 날짜가 붙은 태그로 고정하고, 그 위에 GPT-SoVITS v5 코드를 커밋 SHA 로 고정해 덧씌운다(아래 GSV_UPSTREAM_REF).
# 사전학습 가중치는 바탕 이미지의 /workspace/models/pretrained_models 것을 그대로 쓰고, v5 가중치(gsv-v5-pretrained)는 compose.yaml 에서 읽기 전용으로 마운트한다.
FROM xxxxrt666/gpt-sovits:cu128-lite-20260617-2d9193

# 바탕 이미지(2026-06-17, GPT-SoVITS 2d9193b0)에는 v5 코드가 없다(grep v5turbo 0건).
# 업스트림 v5 배포 브랜치 cuda_graph_accel_v5 의 HEAD 를 SHA 로 고정한다. 올리거나 되돌릴 때는 이 값만 바꾼다.
#   예) docker compose build tts --build-arg GSV_UPSTREAM_REF=<40자리 SHA>
# 근거: RVC-Boss/GPT-SoVITS cuda_graph_accel_v5 (2026-10-09), GPT_SoVITS/module/models_v5.py 의 V5_VERSIONS 에 "v5turbo".
ARG GSV_UPSTREAM_REPO=RVC-Boss/GPT-SoVITS
ARG GSV_UPSTREAM_REF=e91506f1fba265e1841617c3042a1573206a7351

# 바탕 이미지는 가중치 링크를 기본 시작 명령에서 만든다. 시작 명령을 바꾸므로 여기서 만들어 둔다.
RUN set -e; cd /workspace/GPT-SoVITS; \
    rm -rf GPT_SoVITS/pretrained_models GPT_SoVITS/text/G2PWModel; \
    ln -s /workspace/models/pretrained_models GPT_SoVITS/pretrained_models; \
    ln -s /workspace/models/G2PWModel GPT_SoVITS/text/G2PWModel; \
    test -f GPT_SoVITS/pretrained_models/s1v3.ckpt; \
    test -f GPT_SoVITS/pretrained_models/v2Pro/s2Gv2ProPlus.pth; \
    test -f GPT_SoVITS/pretrained_models/v2Pro/s2Dv2ProPlus.pth; \
    test -d GPT_SoVITS/pretrained_models/sv; \
    ffmpeg -version > /dev/null; \
    python -c "import faster_whisper"

# GPT-SoVITS v5 코드 오버레이(위 GSV_UPSTREAM_REF). 소스만 바꾸고 가중치 폴더와 링크는 건드리지 않는다.
# - tar 에서 pretrained_models · text/G2PWModel 은 뺀다(바로 위에서 만든 심볼릭 링크다).
#   tools/asr/models · tools/uvr5/uvr5_weights 도 뺀다(바탕 이미지에서 /workspace/models 로 마운트되던 자리다).
# - 추가 pip 설치는 resampy==0.4.3 하나다(아래 RUN). 업스트림 requirements.txt 의 다른 차이는
#   funasr>=1.3.7 · transformers>=4.51,<5 둘뿐이고 이는 WebUI ASR(Fun-ASR-Nano·SenseVoice, 2026-06 bf81cdb · 2026-08 48b1a01)용이다.
#   api_v2.py 로 하는 TTS 추론·학습 경로는 바탕 이미지 패키지를 그대로 쓴다.
#   (AR 가속(cuda_graph)은 GPT_SoVITS/Accel 이 loguru·rich 를 찾고, 없으면 자동으로 보통 추론으로 떨어진다.)
RUN set -e; \
    python -c "import urllib.request; urllib.request.urlretrieve('https://codeload.github.com/${GSV_UPSTREAM_REPO}/tar.gz/${GSV_UPSTREAM_REF}', '/tmp/gsv-src.tar.gz')"; \
    mkdir -p /tmp/gsv-src; \
    tar -xzf /tmp/gsv-src.tar.gz -C /tmp/gsv-src --strip-components=1 \
        --exclude='*/GPT_SoVITS/pretrained_models' \
        --exclude='*/GPT_SoVITS/text/G2PWModel' \
        --exclude='*/tools/asr/models' \
        --exclude='*/tools/uvr5/uvr5_weights'; \
    cd /workspace/GPT-SoVITS; \
    cp -a /tmp/gsv-src/GPT_SoVITS/. GPT_SoVITS/; \
    cp -a /tmp/gsv-src/tools/. tools/; \
    cp -a /tmp/gsv-src/api_v2.py /tmp/gsv-src/config.py /tmp/gsv-src/webui.py /tmp/gsv-src/api.py .; \
    rm -rf /tmp/gsv-src /tmp/gsv-src.tar.gz; \
    test -L GPT_SoVITS/pretrained_models; \
    test -L GPT_SoVITS/text/G2PWModel; \
    test -f GPT_SoVITS/pretrained_models/s1v3.ckpt; \
    grep -q v5turbo config.py; \
    grep -q v5turbo GPT_SoVITS/module/models_v5.py; \
    grep -q v5turbo GPT_SoVITS/module/v5_inference.py; \
    python -m py_compile api_v2.py GPT_SoVITS/TTS_infer_pack/TTS.py GPT_SoVITS/module/models_v5.py GPT_SoVITS/module/v5_inference.py

# v5 코드(TTS.py)는 참조 음성을 16kHz 로 바꿀 때 resampy 를 부른다(모델 버전 무관 — v2ProPlus 합성도 멈출 수 있다).
# 바탕 이미지와 업스트림 requirements.txt 에 없으므로(PR #19 지적) 여기서 설치하고 불러 보기까지 확인한다.
RUN set -e; python -m pip install --no-cache-dir resampy==0.4.3; python -c "import resampy"

LABEL gsv_upstream_ref="${GSV_UPSTREAM_REF}"

COPY . /workspace/GPT-SoVITS/korean-tts-kit

# data/ 와 models/ 는 voice/ 아래에 마운트한다. 받아쓰기 모델도 그 안에 받아 두어 컨테이너를 새로 만들어도 남는다.
# TTS_KIT_ROOT 는 scripts/ 명령의 --root 기본값이다. 그래서 명령을 부를 때 컨테이너 안의 경로를 적지 않아도 된다.
ENV PYTHONUTF8=1 TTS_KIT_ROOT=/workspace/GPT-SoVITS/voice HF_HOME=/workspace/GPT-SoVITS/voice/data/huggingface
WORKDIR /workspace/GPT-SoVITS/korean-tts-kit
EXPOSE 9880
# 학습하는 동안에는 /healthz 가 503 이므로 답이 오는지만 본다
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s \
    CMD python -c "import socket; socket.create_connection(('127.0.0.1', 9880), 3).close()"
CMD ["python", "scripts/serve.py", "--root", "/workspace/GPT-SoVITS/voice", "--host", "0.0.0.0"]
