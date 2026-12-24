ARG BUILD_FROM
FROM ${BUILD_FROM}

# Chromium vom System (nicht Playwrights eigener Download): unser PoC hat gezeigt,
# dass Akamai die Login-Challenge nur in einem echten Browser selbst loest.
RUN apk add --no-cache \
      chromium chromium-swiftshader nss freetype harfbuzz ca-certificates ttf-freefont fontconfig \
    && pip3 install --no-cache-dir \
      aiohttp==3.11.11 \
      websockets==14.1 \
      music-assistant-client==1.2.3

COPY run.sh /etc/services.d/deezer_arl/run
COPY app/ /opt/helper/
# Die Begleit-Integration wandert mit ins Image und wird von bootstrap.py nach
# /config/custom_components gespiegelt (map: config:rw).
COPY integration/ /opt/helper/integration/

RUN chmod a+x /etc/services.d/deezer_arl/run

CMD ["/init"]
