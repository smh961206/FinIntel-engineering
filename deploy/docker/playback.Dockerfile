# 本机离线构建。沿用同一架构和 Ubuntu 版本的两个已构建镜像。
ARG FININTEL_IMAGE_TAG=linux-arm64
FROM finintel-collector:${FININTEL_IMAGE_TAG} AS media
USER root
# 只为 FFmpeg/FFprobe 提取依赖，不改 API 的动态库搜索路径或 Python 环境。
RUN set -eu; mkdir -p /opt/playback/lib; \
    cp /usr/bin/ffmpeg /usr/bin/ffprobe /opt/playback/; \
    ldd /usr/bin/ffmpeg > /tmp/media-libs; \
    ldd /usr/bin/ffprobe >> /tmp/media-libs; \
    ! grep -q 'not found' /tmp/media-libs; \
    awk '$2 == "=>" && $3 ~ /^\// {print $3}' /tmp/media-libs | sort -u | \
    while read -r lib; do cp -L "$lib" /opt/playback/lib/; done; \
    cp -L "$(ldd /usr/bin/ffmpeg | awk '$1 ~ /^\/.*ld-linux/ {print $1}')" /opt/playback/loader; \
    cp -r /usr/share/doc /opt/playback/doc

FROM finintel-backend:${FININTEL_IMAGE_TAG} AS runtime
COPY --from=media /opt/playback /opt/playback
USER root
RUN set -eu; for tool in ffmpeg ffprobe; do \
    printf '%s\n' '#!/bin/sh' "exec /opt/playback/loader --library-path /opt/playback/lib /opt/playback/$tool \"\$@\"" > "/usr/local/bin/$tool"; \
    chmod 0755 "/usr/local/bin/$tool"; \
    done
USER 10001:10001
RUN ffmpeg -version && ffprobe -version
