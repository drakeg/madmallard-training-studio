FROM python:3.15-slim AS web
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --uid 10001 --create-home studio && mkdir /data && chown studio /data
COPY app.py transcription.py worker.py drafting.py ai_drafting.py .
COPY templates templates
COPY static static
USER studio
ENV TRAINING_DB=/data/training.sqlite3
EXPOSE 8080
CMD ["waitress-serve","--listen=0.0.0.0:8080","app:app"]

FROM python:3.15-slim AS whisper-build
RUN apt-get update && apt-get install -y --no-install-recommends git cmake build-essential ca-certificates && rm -rf /var/lib/apt/lists/*
RUN git clone --depth 1 --branch v1.8.3 https://github.com/ggml-org/whisper.cpp.git /src && cd /src && test "$(git rev-parse HEAD)" = 2eeeba56e9edd762b4b38467bab96c2517163158 && cmake -S . -B build -DBUILD_SHARED_LIBS=OFF -DGGML_NATIVE=OFF -DWHISPER_BUILD_TESTS=OFF && cmake --build build --target whisper-cli -j2

FROM web AS worker
USER root
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libgomp1 libstdc++6 && rm -rf /var/lib/apt/lists/*
COPY --from=whisper-build /src/build/bin/whisper-cli /usr/local/bin/whisper-cli
COPY --from=whisper-build /src/LICENSE /usr/share/doc/whisper-cpp/LICENSE
USER studio
CMD ["python","worker.py"]

FROM web AS default
