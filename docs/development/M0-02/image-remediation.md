# M0-02 维护镜像修复与精简

## 结论

PG17 客户端没有加入通用 backend 镜像。独立 `finintel-maintenance` 镜像只用于
backup/restore 和 schema maintenance，基于锁定的 Ubuntu 24.04 manifest digest，并精确
安装 PostgreSQL 17.12 客户端。

第一次实现直接使用 `postgres:17.12-bookworm@sha256:1eff...c50d7`，安全门禁被阻断：

| 阶段 | 镜像内容 | Critical | High | Unknown | Medium | Low | 结论 |
|---|---|---:|---:|---:|---:|---:|---|
| 修复前 | 官方 PostgreSQL server 镜像 | 4 | 52 | 6 | 49 | 71 | BLOCKED |
| 修复后 | 最小 PG17 client 镜像 | 0 | 0 | 0 | 23 | 3 | PASS |

修复前共有 182 条原始发现；去重后 56 个 CVE/组件行，逐项矩阵见
[`cve-disposition.md`](cve-disposition.md)。完整未过滤 SARIF：

- `docs/development/M0-02/evidence/image-scans/before-remediation/maintenance-base-linux-arm64.sarif.json`
- `docs/development/supply-chain/reports/image-scans/current/maintenance-linux-arm64.sarif.json`

## 采用的精简

- 删除 PostgreSQL server、Docker entrypoint、Go 构建/运行工具和镜像内置数据库工具链。
- 复用已通过扫描的 Ubuntu 24.04 manifest digest。
- 只安装：
  - `postgresql-client-17=17.12-1.pgdg24.04+1`
  - `postgresql-client-common=297.pgdg24.04+1`
  - `libpq5=19.0-2.pgdg24.04+1`
- 安装后移除 `curl/gnupg` 及其自动安装依赖、APT 列表。
- 以 UID/GID `10001` 运行，最终镜像不含 PostgreSQL server 或 FFmpeg。
- 实际 `psql`、`pg_dump`、`pg_restore` 版本均为 17.12。

维护镜像由 `make images` 构建、`make smoke-images` 运行、`make scan-images` 扫描、
`make security-gate` 判定，并由 `make image-sbom` 生成 CycloneDX SBOM。

## 未改变的安全边界

- 没有审批任何漏洞例外，`vulnerability-exceptions.yaml` 仍为空。
- 没有使用 VEX 降低扫描严重性。
- 没有关闭 Chromium Sandbox、TLS 校验或删除媒体共享库。
- Collector 的 Chromium、FFmpeg/H264/AAC/MP4 seek 回归仍通过。
- 通用 backend 仍不含 `psql`、`FFmpeg` 或构建工具。

## 未验证

- linux/amd64 maintenance 镜像构建、运行和扫描。
- 使用真实备份包执行 `pg_restore`；M0-02 只验证 PG17 客户端可执行和版本。
- 维护镜像与最终 recover/backup entrypoint 的 Compose 接线，属于后续维护/恢复任务。
