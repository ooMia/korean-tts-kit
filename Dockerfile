# 녹음, 학습, 평가, 합성을 한 컨테이너에서 한다. 쓰는 법은 docs/docker.md 에 있다.
# GPT-SoVITS 코드와 사전학습 가중치는 이 바탕 이미지에 든 것을 쓴다. 버전이 섞이지 않게 날짜가 붙은 태그로 고정한다.
FROM xxxxrt666/gpt-sovits:cu128-lite-20260617-2d9193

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

COPY . /workspace/GPT-SoVITS/korean-tts-kit

# data/ 와 models/ 는 voice/ 아래에 마운트한다. 받아쓰기 모델도 그 안에 받아 두어 컨테이너를 새로 만들어도 남는다.
ENV PYTHONUTF8=1 HF_HOME=/workspace/GPT-SoVITS/voice/data/huggingface
WORKDIR /workspace/GPT-SoVITS/korean-tts-kit
EXPOSE 9880
# 학습하는 동안에는 /healthz 가 503 이므로 답이 오는지만 본다
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s \
    CMD python -c "import socket; socket.create_connection(('127.0.0.1', 9880), 3).close()"
CMD ["python", "scripts/serve.py", "--root", "/workspace/GPT-SoVITS/voice", "--host", "0.0.0.0"]
