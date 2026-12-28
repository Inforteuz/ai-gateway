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
# three.js for the 3D kit: a fixed version, with its add-ons' `from 'three'` pointed at the copy the renderer serves
RUN python -c "import urllib.request as u; u.urlretrieve('https://registry.npmjs.org/three/-/three-0.170.0.tgz', '/tmp/three.tgz')" \
    && echo "4a608a355dcaba72e0e5383cdc814303f5b6060b43c238cdf6932dceb699238d  /tmp/three.tgz" | sha256sum -c - \
    && mkdir -p studio && tar xzf /tmp/three.tgz -C /tmp \
    && cd /tmp/package && cp build/three.module.min.js examples/jsm/geometries/RoundedBoxGeometry.js \
        examples/jsm/utils/BufferGeometryUtils.js /opt/motion/studio/ \
    && sed -i "s#from 'three'#from 'https://studio.local/three.module.min.js'#" /opt/motion/studio/RoundedBoxGeometry.js \
        /opt/motion/studio/BufferGeometryUtils.js \
    && rm -rf /tmp/three.tgz /tmp/package
# The stories' browser gives way to the one somebody waits for (render.py, CALM_SHELL); /tmp is noexec, so it is made here
RUN shell=$(ls "${PLAYWRIGHT_BROWSERS_PATH}"/chromium_headless_shell-*/*/chrome-headless-shell) && test -x "$shell" \
    && printf '#!/bin/sh\nexec nice -n 15 %s "$@"\n' "$shell" > calm-shell && chmod 755 calm-shell
COPY docker/motion/studio/ ./studio/
COPY docker/motion/render.py ./render.py
RUN useradd --system --uid 10003 --create-home --home-dir /home/motion motion
USER motion

EXPOSE 8090
ENTRYPOINT ["/usr/bin/tini", "--", "python", "/opt/motion/render.py"]
