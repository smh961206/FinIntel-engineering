# 本机离线构建。沿用同一架构和 Ubuntu 版本的两个已构建镜像。
ARG FININTEL_IMAGE_TAG=linux-arm64
FROM finintel-collector:${FININTEL_IMAGE_TAG} AS media
USER root
# 只为 FFmpeg 提取依赖，不改 API 的动态库搜索路径或 Python 环境。
RUN set -eu; mkdir -p /opt/playback/lib; \
    cp /usr/bin/ffmpeg /opt/playback/ffmpeg; \
    ldd /usr/bin/ffmpeg > /tmp/media-libs; \
    ! grep -q 'not found' /tmp/media-libs; \
    awk '$2 == "=>" && $3 ~ /^\// {print $3}' /tmp/media-libs | \
    while read -r lib; do cp -L "$lib" /opt/playback/lib/; done; \
    cp -L "$(ldd /usr/bin/ffmpeg | awk '$1 ~ /^\/.*ld-linux/ {print $1}')" /opt/playback/loader; \
    cp -r /usr/share/doc /opt/playback/doc

FROM finintel-backend:${FININTEL_IMAGE_TAG} AS runtime
COPY --from=media /opt/playback /opt/playback
USER root
RUN printf '%s\n' '#!/bin/sh' 'exec /opt/playback/loader --library-path /opt/playback/lib /opt/playback/ffmpeg "$@"' > /usr/local/bin/ffmpeg \
    && chmod 0755 /usr/local/bin/ffmpeg
USER 10001:10001
RUN ffmpeg -version
