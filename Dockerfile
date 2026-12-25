# 녹음, 학습, 평가, 합성을 한 컨테이너에서 한다. 쓰는 법은 docs/docker.md 에 있다.
# GPT-SoVITS 코드와 사전학습 가중치는 이 바탕 이미지에 든 것을 쓴다. 버전이 섞이지 않게 날짜가 붙은 태그로 고정한다.

# 1 이면 바탕 이미지에 GPT-SoVITS V5 를 더한다. compose.v5.yaml 이 켠다. 0 이면 V5 단계는 실행하지도 내려받지도 않는다(BuildKit).
ARG GPT_SOVITS_V5=0

FROM xxxxrt666/gpt-sovits:cu128-lite-20260617-2d9193 AS gpt-sovits-0

# --- V5: 바탕 이미지에는 V5 의 코드도 가중치도 없다(2026-12-25 확인). V5 가 든 바탕 이미지가 나오면 이 단계들을 없앤다. ---

# 커밋으로 고정한다. .git 을 남겨 학습한 모델의 매니페스트에 GPT-SoVITS 커밋이 적히게 한다
FROM scratch AS v5-code
ADD --keep-git-dir=true https://github.com/RVC-Boss/GPT-SoVITS.git#6d51ffceafbf240145619af4c92408a6e54b7924 /

FROM gpt-sovits-0 AS v5-weights
ARG V5_WEIGHTS_REVISION=main
COPY scripts/fetch_v5_weights.py /tmp/
RUN python /tmp/fetch_v5_weights.py /v5 --revision "$V5_WEIGHTS_REVISION"

FROM gpt-sovits-0 AS gpt-sovits-1
# transformers 는 V5 의 requirements.txt 가 4.51 이상을 요구하고, 4.51.3 은 제작자의 V5 배포판이 맞춰 둔 하한이다.
# resampy 는 참조 음성을 읽을 때 언제나 쓰는데(TTS.py 의 match_librosa) requirements.txt 에 빠져 있다.
RUN python -m pip install --no-cache-dir transformers==4.51.3 resampy==0.4.3
COPY --from=v5-weights /v5/ /workspace/models/pretrained_models/gsv-v5-pretrained/
RUN rm -rf /workspace/GPT-SoVITS
COPY --from=v5-code / /workspace/GPT-SoVITS/
RUN set -e; cd /workspace/GPT-SoVITS; \
    test -f GPT_SoVITS/module/models_v5.py; \
    test -f GPT_SoVITS/s2_train_v3_lora.py; \
    python -c "import peft, resampy, transformers"

# --- 여기부터는 V5 를 켜든 끄든 같다 ---

FROM gpt-sovits-${GPT_SOVITS_V5}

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
