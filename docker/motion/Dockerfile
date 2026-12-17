# Motion renderer: records an HTML/CSS/JS animation to MP4 (docker/motion/render.py).
# Build context: repository root. No secrets, no volumes; see docker-compose.motion.yml.
FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates tini ffmpeg \
        fonts-liberation fonts-noto-core fonts-noto-color-emoji fonts-noto-cjk fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

RUN pip install "playwright==1.57.0" "aiohttp==3.9.5" \
    && playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/motion
COPY docker/motion/render.py ./render.py
RUN useradd --system --uid 10003 --create-home --home-dir /home/motion motion
USER motion

EXPOSE 8090
ENTRYPOINT ["/usr/bin/tini", "--", "python", "/opt/motion/render.py"]
