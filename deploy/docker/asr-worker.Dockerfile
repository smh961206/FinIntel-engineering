# 从已核验同架构播放镜像复用 FFmpeg/FFprobe，由发布快照提供锁定的 HTTPX wheel。
ARG BASE_IMAGE=finintel-playback-api:adr145-continuity
FROM ${BASE_IMAGE}
USER root
COPY httpx-0.29.0-py3-none-any.whl /tmp/httpx-0.29.0-py3-none-any.whl
RUN python -c 'import hashlib,pathlib,sysconfig,zipfile; p=pathlib.Path("/tmp/httpx-0.29.0-py3-none-any.whl"); assert hashlib.sha256(p.read_bytes()).hexdigest()=="6734dcf742ced6e8018e45d3f9f7728975b6b3e1085a24f3e2c056069d858bd1"; z=zipfile.ZipFile(p); assert all(not pathlib.PurePosixPath(n).is_absolute() and ".." not in pathlib.PurePosixPath(n).parts and pathlib.PurePosixPath(n).parts[0] in ("httpx","httpx-0.29.0.dist-info") for n in z.namelist()); z.extractall(sysconfig.get_paths()["purelib"]); z.close(); p.unlink()'
COPY --chown=10001:10001 src/ /app/src/
COPY --chown=10001:10001 config/ /app/config/
COPY --chown=10001:10001 prompts/ /app/prompts/
COPY --chown=10001:10001 schemas/ /app/schemas/
COPY --chown=10001:10001 openapi.yaml /app/openapi.yaml
USER 10001:10001
RUN python -c 'import httpx; from finintel.entrypoints.worker import build_application_worker; assert httpx.__version__ == "0.29.0"' && ffmpeg -version >/dev/null && ffprobe -version >/dev/null
