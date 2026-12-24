# Basis direkt im Dockerfile: Der Supervisor injiziert BUILD_FROM nur noch, wenn eine
# (deprecated) build.yaml vorhanden ist - ohne build.yaml gilt der ARG-Default.
# ghcr.io/home-assistant/base ist Alpine + s6-overlay (/init) und multi-arch (amd64, arm64).
ARG BUILD_FROM=ghcr.io/home-assistant/base:3.23
FROM ${BUILD_FROM}

ENV PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Alles aus den Alpine-Paketen. Auf musl sind pip-Versionspins (aiohttp) eine
# Kompilierfalle; py3-* liefert der Distros-Paketierer bereits musl-kompiliert.
# chromium + chromium-swiftshader: uns fehlt in der Container-GPU, ohne Swiftshader
# startet der headless-Browser nicht sauber.
RUN apk add --no-cache \
      chromium \
      chromium-swiftshader \
      nss \
      freetype \
      harfbuzz \
      ca-certificates \
      ttf-freefont \
      fontconfig \
      python3 \
      py3-aiohttp \
      py3-websockets

WORKDIR /opt/helper
COPY app/ /opt/helper/
# Die Begleit-Integration wandert mit ins Image und wird von bootstrap.py nach
# /config/custom_components gespiegelt (map: config:rw).
COPY integration/ /opt/helper/integration/
COPY run.sh /etc/services.d/deezer_arl/run
RUN chmod 755 /etc/services.d/deezer_arl/run

CMD ["/init"]
