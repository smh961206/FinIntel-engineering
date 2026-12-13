# M0-01 镜像安全与精简前后对比

## 1. 镜像

| 镜像 | 修复前 Digest | 修复前大小 | 修复后 Digest | 修复后大小 | 变化 |
|---|---|---:|---|---:|---:|
| backend | `sha256:f3b1c4da9610aa4f4821cf57a11f3debfb58ad592633659eb88af2228da5064c` | 1086.4 MiB | `sha256:e56bb02e396899c7d1d66b548c7f3c74022cc8f4adaa179e5780a2e9c3b447f5` | 347.8 MiB | -68.0% |
| collector | `sha256:6ed913e75aeb65d04552a6324b8aa9d0667b7f79e9379a5f95a903c24762fd57` | 3811.6 MiB | `sha256:9f283e1789b0eb93801ba6845bb97d9c67c97bca5fd12aaab5274ab5d26f7c36` | 3744.2 MiB | -1.8% |
| web | `sha256:9b407201317b8d3ec58e62dfd8c60fd1bd2b7a76bcb461cd4427edf999919bb4` | 108.6 MiB | `sha256:d1d10c3912e8e13ec0316c0bcfe1127ab7321f9de8d7e340efb7d609fc80e066` | 19.7 MiB | -81.9% |

所有重建、扫描和后续门禁必须核对 Digest；不能只看本地 tag。

## 2. 扫描结果

| 镜像 | 修复前 Critical | 修复前 High | 修复后 Critical | 修复后 High | Medium | Low |
|---|---:|---:|---:|---:|---:|---:|
| backend | 0 | 7 | 0 | 0 | 39 | 5 |
| collector | 1 | 11 | 0 | 0 | 207 | 17 |
| web | 0 | 2 | 0 | 0 | 0 | 0 |

合计消除 1 Critical、20 High。最终策略门禁没有使用例外或 VEX。

## 3. 基础镜像

| 角色 | 修复前 | 最终 |
|---|---|---|
| backend Python | `python:3.12.12-slim-trixie@sha256:f3fa41d7...`，Python 3.12.12，含 Debian/FFmpeg/psql 工具链 | `ubuntu:24.04@sha256:168a88cc...`，系统 Python 3.12.3，动态链接修补 `libexpat1` |
| Collector | `mcr.microsoft.com/playwright/python:v1.66.0-noble@sha256:3bf4f79e...` | 同一官方 Playwright 1.66.0 基镜，移除 GStreamer Bad 和全局 pip/virtualenv |
| web | `nginxinc/nginx-unprivileged:1.30.6-alpine@sha256:f5116ed4...` 后层升级 Nginx | `alpine:3.25@sha256:69447917...` + 精确 `nginx=1.30.9-r0` |
| uv | `ghcr.io/astral-sh/uv:0.9.27@sha256:143b40f4...` | 同一版本，仅存在于 builder |
| Node | `node:22.22.0-bookworm-slim@sha256:dd9d2197...` | 同一版本，仅存在于 Web builder |
| PostgreSQL/pgvector | `pgvector/pgvector:pg17@sha256:5b07d56d...` | 未变化 |

### 被否决候选

- `python:3.12-alpine` 扫描为 0 High/Critical，但实际 `pyexpat` 内嵌
  `expat 2.9.0`，命中 4 条 High 的受影响范围。该候选被拒绝，避免扫描器假阴性。
- `nginx:1.30.9-alpine` 基础镜像仍有 Alpine 3.24 的 musl/busybox 两条 High，并新增
  zlib `CVE-2026-4738` Critical。因此未采用，改用已被扫描仓库修复的 Alpine 3.25。
- Debian Bookworm Nginx unprivileged 当前仍为 Nginx 1.28.0，低于已修复 Nginx critical
  的 1.30.7，未采用。

## 4. 精简动作

- backend 改为多阶段 builder + runtime，最终不包含 uv。
- backend 通用 runtime 移除 FFmpeg；FFmpeg 只保留在 Collector。
- backend 移除当前任务不执行的 `psql/pg_dump`；备份/恢复客户端将在 M5-01 使用独立维护镜像，
  避免把当前未使用的 Perl/数据库工具带进常驻 runtime。
- backend 切换为 Ubuntu 系统 Python，`pyexpat` 动态链接
  `libexpat1=2.6.1-2ubuntu0.9`，不是扫描器不可见的静态副本。
- Collector 最终移除全局 `pip`、`virtualenv` 及其 dist-packages；应用依赖保留在
  `/app/.venv`。
- Collector 移除实际运行不需要且当前 Ubuntu 无修复的 GStreamer Bad 插件集。
- Web 改用 Alpine 3.25，安装精确 Nginx 1.30.9，移除未使用的 curl 和动态模块。

## 5. 回归

- `make smoke-images`：通过。
- 非 root Chromium sandbox：通过，未使用 `--no-sandbox`。
- H.264/AAC MP4：`canPlayType=probably`，播放和 seek 至 2 秒通过。
- HLS→MKV stream copy：输出视频+音频两流。
- HLS→16 kHz 单声道 PCM16 WAV：通过。
- Nginx：UID 101、只读根、`/healthz` 与 CSP 通过。

AMD64 没有实际运行；以上数据全部为 linux/arm64。
