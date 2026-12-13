# POC-00 环境与上游审计实施报告

- 任务：POC-00
- 日期：2026-12-13
- 关联架构：ARCH-14、ARCH-77、ARCH-80、ARCH-81、ARCH-83
- 关联验收：DEP-01、SEC-10
- 授权范围：仅公开源码、包注册表元数据、镜像 manifest、本地离线契约与 Docker 最小 smoke
- 明确未做：真实平台登录/采集、付费 AI、金融或搜索接口、完整 Compose 启动、数据库/队列 POC

## 结论

POC-00 的审计与可复现环境工作完成：三组现有离线契约检查退出码均为 0，Compose 模板可由 Docker Compose CLI 成功解析，Docker daemon 可运行最小容器，三个上游仓库已固定到明确 commit 并完成代码、许可证、依赖和风险审计。

本结论不等于三个仓库可整体复用：

- `douyin-monitor` 当前 commit 没有 LICENSE 文件，GitHub API 的 `license` 字段为 `null`；只有 README 写“MIT”。在权利人补齐完整 MIT 文本和版权声明前，禁止复制源码。
- `bili-video` 的锁文件、测试和构建质量相对最好，但生产依赖审计有 1 个 critical、14 个 high 漏洞，且默认开启自动关注；只允许在完成升级、复扫并在 Python/PostgreSQL 中重写前参考逻辑。
- `DouyinLiveRecorder` 可作为 FFmpeg 重连与进程监督的参考，但代码含硬编码 Cookie、默认关闭 TLS 校验、存在 shell 字符串执行入口，且无锁文件、无自动化测试；禁止原样移植。

因此 POC-00 任务状态可记为 PASSED，但 `SEC-10` 的“第三方代码可复用”门禁为 BLOCKED。POC-01 与 POC-02仍可在不使用三仓源码、不调用真实平台的前提下启动；POC-03 对上述仓库的实际能力结论仍为 NOT_RUN。

## 环境

宿主机为 Apple M2、arm64、8 核、16 GiB 内存，macOS 26.7.3；工作盘可用约 225 GiB。开发工具包括 Python 3.12.12、uv 0.9.27、FFmpeg/FFprobe 9.1、PostgreSQL 17.12 客户端、Node 22.22.0、pnpm 10.28.2。

Docker Desktop 使用 `desktop-linux` context，server 与 client 均为 29.10.1，Compose 5.8.1，Buildx 0.39.0。Docker engine 为 `linux/aarch64`、8 CPU、8,319,705,088 字节内存、overlayfs；`hello-world` smoke 在 arm64 下退出 0。

候选镜像的 2026-12-13 manifest 与 amd64/arm64 child digest 已记录在 `environment.yaml`。这些是 tag 快照，不是最终发布 pin；M0-01 必须重新校验并锁定不可变 digest。

## 离线契约检查

| 命令 | 退出码 | 实际结论 |
|---|---:|---|
| `python scripts/validate_ai_contracts.py` | 0 | 32 schemas、24 templates、14 tools、18 schema fixtures 通过静态检查 |
| `python scripts/validate_runtime_contracts.py` | 0 | 107 paths、121 operations、111 schemas、14 workflows、116 nodes、32 SSE topics 通过内部 lint |
| `python scripts/validate_final_design.py` | 0 | Compose 结构、任务 DAG、150 个验收/POC ID 映射通过静态检查 |
| `docker compose config --quiet` | 0 | 使用显式候选镜像变量后配置可解析 |
| `docker run --rm hello-world` | 0 | Docker daemon 拉取并运行 arm64 最小容器成功 |

上述脚本只做内部静态检查，不替代 OpenAPI 3.1.1 官方验证器、SQL 执行、真实数据库、队列、浏览器、应用构建或 Compose 启动。

## 上游固定信息

| 仓库 | Commit | 许可证证据 | 依赖状态 | 审计结论 |
|---|---|---|---|---|
| [DouyinLiveRecorder](https://github.com/ihmily/DouyinLiveRecorder/commit/add187f8d8c7ff7d231fcbee45cbb4f1ed247d3a) | `add187f8d8c7ff7d231fcbee45cbb4f1ed247d3a` | MIT LICENSE，Copyright 2025 Hmily | 7 个直接依赖，无上游锁；审计快照 19 包 | 可参考，不可原样复用 |
| [douyin-monitor](https://github.com/eric1981/douyin-monitor/commit/7ec4852f56a09cdcdb1eb287b7b3fc45f2aa9a6c) | `7ec4852f56a09cdcdb1eb287b7b3fc45f2aa9a6c` | 仅 README 声明 MIT；无 LICENSE，GitHub API 无 license | 8 个直接依赖，无上游锁；审计快照 41 包 | 法律阻塞，禁止复制 |
| [bili-video](https://github.com/hcl-z/bili-video/commit/f298f87cd94b992a3ba74a9955df71d41618bab1) | `f298f87cd94b992a3ba74a9955df71d41618bab1` | MIT LICENSE，Copyright 2026 hcl-z | 10 个生产依赖、22 个开发依赖、锁内 415 包 | 逻辑可参考，依赖门禁阻塞 |

机器可读的完整登记在 `upstreams.yaml`，依赖快照、SBOM 和验证日志位于同目录。

## 可复用代码与必须重写点

| 来源 | 可参考文件 | 可采纳的逻辑 | 不能直接采纳 |
|---|---|---|---|
| DouyinLiveRecorder | `main.py:1175-1205`、`main.py:420-491`、`src/stream.py:29-80` | FFmpeg 重连/探测参数、录制子进程监督、流质量选择 | TLS 关闭、硬编码 Cookie、shell 字符串、平台大分支、无 fence 的线程集合 |
| douyin-monitor | `utils.py:13-66`、`spider.py:83-147`、`transcriber.py:202-232` | 分享文本中的链接识别、平台响应归一化、音频段映射 | 明文持久化会话、硬编码本机路径、浏览器指纹轮换、评论抓取、SQLite/UI |
| bili-video | `login.ts`、`cookie-jar.ts`、`secret-box.ts`、`poller.ts`、`anchor.ts`、`pipeline.ts`、`chunker.ts` | 扫码状态机、Cookie 绝对到期时间、AES-256-GCM、分页锚点失败屏障、阶段失效重跑、字幕边界切分 | 自动关注及所有平台写操作、SQLite、无鉴权 MCP、单进程队列 |

本项目不复制三个仓库的数据库或前端。若后续确需复制任何受 MIT 许可的具体源码，必须在同一变更中记录 commit、文件、许可证、NOTICE、修改说明并执行 SBOM/漏洞复扫。

## 验证与风险

- 两个 Python 仓库在 CPython 3.12 下 `compileall` 均退出 0；没有可执行的上游测试证据。
- `bili-video` 在宿主 Node 22 下虽然报 engine warning，但 `frozen-lockfile` 安装、类型检查、构建均通过；放开本地 loopback 后测试 342/342 通过。
- `bili-video` 的 `pnpm audit --prod` 退出 1，报告 73 个漏洞：1 critical、14 high、54 moderate、4 low。其 high/critical 问题阻断依赖或代码复用，直到升级并复扫。
- 两个 Python 仓库当前范围解析快照经 `pip-audit` 查询均为 0 个已知漏洞，但上游未锁版本，结果不能作为长期保证。
- 初次 `pip-audit -r` 在创建临时环境时触发本机 `ensurepip` 的 SIGABRT；改用 `pip --dry-run --report` 固化版本后完成审计，失败过程和替代方法均已记录。
- `pnpm licenses list` 因 install 后的 pnpm 包索引缺失而退出 1；`bili-video` SBOM 改由生产依赖树和包元数据生成，属于锁/树级 SBOM，不是镜像扫描。
- Python 仓库的无锁依赖、`douyin-monitor` 的许可证缺口、三个仓库的平台接口易变性、反爬/条款风险及 Cookie 安全缺陷，均不能被“静态检查通过”掩盖。

## 可复现及清理

执行 `scripts/poc00_offline_check.sh` 会创建 `.venv-poc-00`、按 `poc/POC-00/requirements.lock` 安装精确版本，运行三组契约检查、Docker daemon 检查和 Compose 解析。该脚本不启动应用、数据库或平台请求。

上游克隆位于 `/private/tmp/finintel-poc00-*`，可按需删除；本报告保留固定 commit 与 SHA-256，删除后仍可按同 commit 重建。POC-00 没有数据库迁移或数据变更，回滚只需撤销本任务代码/文档提交。

`MANIFEST.sha256` 保持为 POC-00 前的设计基线封印，不在本任务中重写，以保留原始设计来源；本任务的增删改由 Git 提交与差异审计。若正式契约内容变更，必须按契约变更流程显式更新并重新评审。

## 验收状态

| 验收 | 状态 | 证据与限制 |
|---|---|---|
| DEP-01 | PARTIAL | 宿主、工具、Docker、候选多架构 digest 和可复现离线脚本已记录；最终应用镜像/依赖锁仍由 M0-01 完成 |
| SEC-10 | BLOCKED_FOR_REUSE | commit、许可证、依赖快照、SBOM 和漏洞审计已记录；`douyin-monitor` 无许可证，`bili-video` 存在 high/critical 依赖漏洞，禁止代码或依赖复用 |

## 未测与后续

- 未运行正式 OpenAPI 验证器、SQL、Alembic、Procrastinate、浏览器、应用构建、Compose 启动和 72 小时测试。
- 未验证任何平台扫码、登录、直播状态、作品分页、下载、录制或回放能力。
- 未验证 ASR、OCR、Vision、Embedding、搜索、金融数据或任何真实费用。

下一可执行离线任务是 POC-01 与 POC-02；两者可并行，但都必须继续使用本地合成数据和临时真实数据库，不得默认启用真实采集或付费调用。
