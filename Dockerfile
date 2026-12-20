FROM python:3.12-slim-bookworm AS python-base
RUN test "$(dpkg --print-architecture)" = amd64 \
    && sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources

FROM python-base AS fetch
RUN apt-get update && apt-get install -y --no-install-recommends curl unzip bzip2
WORKDIR /build
RUN mkdir /out

FROM fetch AS speech-build
RUN apt-get install -y --no-install-recommends g++ cmake make
# Pin whisper.cpp to the exact source commit behind b5907 and build a CPU-only CLI.
RUN curl --fail --location --retry 3 --proto '=https' \
    https://github.com/ggml-org/whisper.cpp/archive/5eaee0cc9024eb9e9a99469199920c8b7f5cb9ec.tar.gz -o whisper.tar.gz \
    && tar xzf whisper.tar.gz --strip-components=1 \
    && cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF \
       -DGGML_NATIVE=OFF -DWHISPER_BUILD_TESTS=OFF -DWHISPER_BUILD_SERVER=OFF \
    && cmake --build build --target whisper-cli -j 4 \
    && install -s build/bin/whisper-cli /out/

FROM fetch AS linux-tools
RUN curl --fail --location --retry 3 --proto '=https' \
    https://github.com/k2-fsa/sherpa-onnx/releases/download/v2.0.4/sherpa-onnx-v2.0.4-linux-x64-static-no-tts.tar.bz2 -o sherpa.tar.bz2 \
    && echo '93fab6f14d1ea28ef98c01fef8bf16690e73a5067c39c51c3037affaec5390f0  sherpa.tar.bz2' | sha256sum -c - \
    && tar xjf sherpa.tar.bz2 --strip-components=1 \
    && install bin/sherpa-onnx-offline-speaker-diarization /out/ \
    && mkdir /runtime-libs \
    && if [ -d lib ]; then find lib -name '*.so*' -exec cp -a -t /runtime-libs/ {} +; fi
RUN curl --fail --location --retry 3 --proto '=https' \
    https://github.com/denoland/deno/releases/download/v2.9.9/deno-x86_64-unknown-linux-gnu.zip -o deno.zip \
    && echo '96d071a7efe3104f3aab665ea4cfd7be8268a9b0e1ecdb4648b0108da91dd909  deno.zip' | sha256sum -c - \
    && unzip -q deno.zip -d /out

FROM fetch AS steam-bootstrap
# Valve's bootstrapper updates itself the first time an item needs SteamCMD.
RUN curl --fail --location --retry 3 --proto '=https' \
    https://steamcdn-a.akamaihd.net/client/installer/steamcmd_linux.tar.gz -o steamcmd.tar.gz \
    && tar xzf steamcmd.tar.gz -C /out && test -x /out/steamcmd.sh

# Model and utility downloads are isolated from application edits for layer caching.
FROM fetch AS assets
RUN curl -fsSL --retry 3 --proto '=https' \
    https://github.com/yt-dlp/yt-dlp/releases/download/2026.12.12/yt-dlp -o /out/yt-dlp.pyz \
    && echo '64dc23fcd1838b1c085d20b4e60c63add7d8847f93348f58f28dc91ddf9a07cf  /out/yt-dlp.pyz' | sha256sum -c -
RUN curl -fsSL --retry 3 --proto '=https' \
    https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/nemo_en_titanet_small.onnx -o /out/speaker.onnx \
    && echo 'ad4a1802485d8b34c722d2a9d04249662f2ece5d28a7a039063ca22f515a789e  /out/speaker.onnx' | sha256sum -c -
RUN name=sherpa-onnx-pyannote-segmentation-3-0 \
    && curl -fsSL --retry 3 --proto '=https' \
       "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/$name.tar.bz2" -o segmentation.tar.bz2 \
    && tar xjf segmentation.tar.bz2 -C /out "$name/model.onnx" "$name/LICENSE" \
    && echo '220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079  /out/sherpa-onnx-pyannote-segmentation-3-0/model.onnx' | sha256sum -c - \
    && echo '14d7016ad68e7394d6e6b78d96cc2ae431c905287b89674cfdf021e79e62b8ba  /out/sherpa-onnx-pyannote-segmentation-3-0/LICENSE' | sha256sum -c -
RUN curl -fsSL --retry 3 --proto '=https' \
    https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo-q5_0.bin -o /out/whisper.bin \
    && echo '394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2  /out/whisper.bin' | sha256sum -c -

FROM python-base AS runtime
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates ffmpeg libarchive13 libgomp1 lib32gcc-s1 lib32stdc++6 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 1000 duboff \
    && useradd --uid 1000 --gid 1000 --create-home --shell /usr/sbin/nologin duboff

WORKDIR /app
RUN install -d -m 0700 -o duboff -g duboff .data .sessions /opt/steamcmd
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DUB_STEAMCMD=/opt/steamcmd/steamcmd.sh
COPY --from=steam-bootstrap --chown=1000:1000 /out/ /opt/steamcmd/
COPY --from=linux-tools /out/ /usr/local/bin/
COPY --from=linux-tools /runtime-libs/ /usr/local/lib/
RUN ldconfig
COPY --from=speech-build /out/ /usr/local/bin/

COPY --from=assets /out/ .tools/
COPY --chmod=0444 .tools/sample-720.mp4 .tools/sample-lines.json .tools/
USER duboff
RUN cd .tools && python yt-dlp.pyz --ignore-config --version && deno --version \
    && command -v whisper-cli && command -v sherpa-onnx-offline-speaker-diarization

COPY --chmod=0444 accounts.py branding.py catalog.py clipcounts.py vp_cache.py zipmetadata.py duboff.py packs.py server.py speech.py ./
COPY public/ ./public/
USER root
RUN chmod -R a=rX public
USER duboff

FROM runtime AS tests
ENV DUB_IMAGE_TESTS=1
COPY --chown=1000:1000 test_game.py ./
CMD ["python", "-m", "unittest", "-v"]

FROM runtime AS game
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import http.client; c=http.client.HTTPConnection('127.0.0.1',8765,timeout=3); c.request('GET','/'); raise SystemExit(c.getresponse().status != 200)"]
CMD ["python", "server.py", "--host", "0.0.0.0", "--port", "8765"]
