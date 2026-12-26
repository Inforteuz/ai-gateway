# Code sandbox: runs one Python program a chat model wrote and returns the video it made (docker/sandbox/run.py).
# Build context: repository root. No secrets, no network; see docker-compose.motion.yml.
FROM python:3.12-slim-bookworm AS wheels
RUN apt-get update && apt-get install -y --no-install-recommends gcc g++ pkg-config libcairo2-dev libpango1.0-dev
RUN pip wheel --no-cache-dir --wheel-dir /wheels \
        "manim==0.19.0" "numpy<3" pillow scipy matplotlib "moviepy>=2,<3" imageio imageio-ffmpeg \
        opencv-python-headless pydub

FROM python:3.12-slim-bookworm
ENV DEBIAN_FRONTEND=noninteractive PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
RUN apt-get update && apt-get install -y --no-install-recommends \
        tini ffmpeg libcairo2 libpango-1.0-0 libpangocairo-1.0-0 libpangoft2-1.0-0 libegl1 libgl1 \
        fonts-liberation fonts-noto-core fonts-noto-color-emoji fonts-noto-cjk fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
COPY --from=wheels /wheels /wheels
RUN pip install --no-index --find-links /wheels /wheels/*.whl && rm -rf /wheels
COPY docker/sandbox/run.py /opt/sandbox/run.py
RUN useradd --system --uid 10004 --no-create-home sandbox
USER sandbox
ENTRYPOINT ["/usr/bin/tini", "--", "python", "/opt/sandbox/run.py"]
