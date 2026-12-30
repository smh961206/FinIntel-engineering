# Docker 部署与发布架构 V1.0

## 现行拓扑

[基础 Compose](../../compose.yaml) 默认关闭真实采集、付费和公网访问。只发布 Web 回环端口，API、数据库、浏览器调试和指标均无宿主机端口。指定私网 IPv4 的访问见 [ADR-035](../adr/ADR-035.md) 与[局域网叠加配置](../../deploy/lan.compose.yaml)。Mac 个人组网使用[独立 HTTPS 入口](../development/M0-F07-MAC.md)，启用期间必须保持强制密码。

| 范围 | 服务与职责 |
|---|---|
| 常驻基础服务 | `db` 使用内部数据库网络。`web` 通过 Nginx 代理 `api`，两者共用内部前端网络，只有 Web 连接 edge。Web 不挂载媒体，API 只读并按授权提供播放。 |
| 常驻业务服务 | `collector` 负责采集与录制。`worker` 处理非批分析队列并运行维护任务。`batch-worker-1` 和 `batch-worker-2` 各以并发 1 专听 `batch_analysis`，禁用维护任务，CPU 竞争权重各为 256。`scheduler` 释放任务、派发 Outbox、补扫媒体清理并执行站内巡检。 |
| 一次性服务 | 数据库就绪后依次运行 `migrate` 与 [recover](../../backend/src/finintel/entrypoints/recover.py)。后者核对迁移版本和表数，恢复租约、失败投递与依赖，写入恢复标记。应用服务依赖这两步成功，Web 等待 API 健康。 |
| 显式授权 | [授权叠加配置](../../deploy/auth.compose.yaml)新增 `auth-egress`，替换 Collector 和 API 入口。Collector 只连数据库网络，通过私有套接字使用受控出口。自动录制另需[录制叠加配置](../../deploy/auto-record.compose.yaml)。启用授权通道可产生真实平台访问，不能只凭基础模式判断。 |

[镜像构建](../../deploy/docker/backend.Dockerfile)区分通用后端、回放 API 和含浏览器的 Collector。保持非 root、只读根、最小挂载、禁提权与浏览器沙箱。镜像中不得包含 .env、真实凭证和数据。基础镜像及依赖锁定后分架构验证。实例实际运行的镜像、叠加配置与服务状态须分别核对。

## 持久卷与权限
PG 用 named volume `/var/lib/postgresql/data`（PG17）；媒体、模型、exports、backups 用本地 bind 目录，secret files 单独。api 只读媒体及导出，collector 读写媒体，worker 读写媒体/模型/导出/备份，scheduler 按 ADR-098 读写受控媒体目录，仅就已释放并登记清理计划的文件执行补偿删除；backup 操作由 maintenance worker，restore 由明确授权的 offline operator。部署时预建目录并给 UID/GID 10001 最小权限；Docker Desktop 文件共享需实测。备份目录应在不同磁盘/设备；默认路径只是开发候选。数据库 owner/migrator 与 DML app 分离，backup 只读角色，所有服务启动检查权限，业务迁移显式授予必要权限；Collector 另用凭证专用角色，通用角色不授予平台密文读取权。DB 初始化脚本仅在空卷运行，变更 secret 不自动修改已有数据库角色密码。

## 容量与停机
建议8核/16GiB、150–250GB起步按实际码率估算；5路录制 CPU/磁盘实测，容器限制候选随 POC 调整。运行录像 7 天（从封存起），未转写/锁定/导出依赖不强删，磁盘阈值 80/90/95% + 10/5/2GiB；紧急状态受控停止采集而非耗尽。SIGTERM: API停止新写、scheduler停投递、worker停止认领并 checkpoint，collector先封存FFmpeg并保存gap；超过 grace 依靠持久恢复，不保证外部调用被撤回。数据库最后停止。

### Worker 逐实例切换

[ADR-315](../adr/ADR-315.md) 规定目标流程。能力和已验证版本见 [M1-14](../development/M1-14.md)。下列检查用于评审发布方案，单凭此文不能认定运行版本支持排空。

1. 在发布锁内按[逐服务检查](#逐服务检查)确认实际目标、版本、队列、挂载、回退兼容性及录制保护。区分 `worker` 和 `batch-worker-1`、`batch-worker-2`。实时 Worker 唯一时，切换间隙的新任务须先持久化，不能假定批处理实例会代接。
2. 只排空目标实例。核对它已停止接单、在途尝试与续租、外部调用状态、持久断点和交接结果。排空失败或超时停止切换。旧进程不能证明自己停止认领时，禁止用瞬时空队列或固定等待时间代替确认。
3. 经授权切换后，先核对新实例标识、版本、队列、领取与完成，再查期初存量和新到任务、丢失派发、未建任务、重复产物及费用。验证录制器与其他实例未变后方可继续下一台。核验失败暂停后续切换，保留现场，回退走相同保护。

## 发布操作与授权边界
1. 生成并安全保存密钥；`docker compose config --quiet`（勿公开展开后的 secret paths）；检查镜像、卷权限与宿主资源。
2. 构建锁定版本镜像；空 PG 环境执行迁移、回滚/恢复演练；全量离线集成测试。
3. 全新隔离实例首次启动可执行 `docker compose up -d --build`（真实 adapter/付费仍关闭），检查 `docker compose ps`、health 及业务快照；已有实例按下文 ADR-104 保护门禁仅更新必要服务。仅经明确授权开启实际服务。
4. 升级：先按 ADR-104 只读检查实际目标，仅录制器及会影响录制的变更等待所有直播自然结束，其他服务可立即独立更新。门禁通过后确认一致备份、按评审范围运行 migrate/recover、仅更新必要服务；失败回到兼容版本或隔离恢复，禁止自动破坏性 downgrade。停止现有服务同样遵守门禁；禁止以整栈重建或 `down -v` 绕过保护。

POC-00 确认 Docker Desktop、daemon、Compose 和 Buildx 可用，并完成 `docker compose config --quiet` 与最小 `hello-world` 容器 smoke。M0-01 已实际构建并在 linux/arm64 冒烟 backend、Playwright collector 和只读 web 镜像，基础镜像使用 manifest digest。后续 [M0-03 家庭服务器 TEST](../development/M0-03/home-test.md) 在 linux/amd64 验证了独立 Fake 栈，正式发布、真实授权及录制仍待验。M0-02 增加独立 `finintel-maintenance` 镜像，固定 Ubuntu 24.04 digest 和
PostgreSQL client 17.12 包版本，以 UID 10001 运行，仅提供 `psql/pg_dump/pg_restore`；
通用 backend runtime 仍不含 FFmpeg 或 PostgreSQL 客户端工具，Collector 保留 FFmpeg。
M0-02 当时四个最终镜像的完整扫描为 0 Critical/0 High，且没有漏洞例外或 VEX。该阶段 migrate/recover、
正式应用入口和安全启动链尚未实现；其后 M0-03 完成 Fake 启动基线，真实运行状态以最新证据为准。

## 健康检查与历史基线

M0-03 验证了当时的 Fake 启动链。当前 [API 健康检查](../../backend/src/finintel/main.py)读取数据库、应用要求的[迁移版本和表数](../../backend/src/finintel/app_runtime.py)、恢复标记与运行模式。[角色健康检查](../../backend/src/finintel/healthcheck.py)另核对角色心跳或授权通道。基础设施就绪不能证明真实录制、供应商准入或业务质量验收通过。

## 开发测试部署保护门禁

[ADR-104](../adr/ADR-104.md) 自 2026-12-27 起对抖音和 B 站所有账号统一生效，包括申明辉。下列任一对象存在时，禁止切换录制器或间接打断录制。无关服务可立即独立部署。

| 对象 | 判定为仍受保护的条件 |
| --- | --- |
| 直播会话 | `live_sessions.state` 为 `ACTIVE`、`SUSPECT_END` 或 `FINALIZING` |
| 直播监控 | `monitor_cursors.kind='live'` 且 `state` 为 `LIVE`、`UNKNOWN`，或 `cursor_data` 的 `last_known` 为 `LIVE` |
| 录制运行 | `recording_runs.ended_at IS NULL`，包括启动、录制、等待续录和停止封存 |
| 录制租约 | `recording_leases.expires_at > clock_timestamp()` |

### 逐服务检查

使用当前主线的[只读检查](../../scripts/check_live_recovery.py)。在本机 `finintel-demo` 执行 `backend/.venv/bin/python -B scripts/check_live_recovery.py`，按下表选择参数。每次只检查一个目标。

| 操作范围 | 参数 | 有直播时 |
| --- | --- | --- |
| 录制器代码、镜像、环境、挂载、网络或重启 | 不加参数或 `--service collector` | 退出 2，待全部自然结束并复查四类对象清零 |
| 确认不打断录制的独立更新，如 Web、API、Worker、两个批处理 Worker、Scheduler | `--service api` 等实际服务名 | 仍列出受保护对象，退出 0 仅适用于该服务独立切换 |
| 可能打断录制或影响未明确，如共享挂载变更、断开在用授权出口或数据库连接 | 服务名后加 `--affects-collector` | 按录制器检查，退出 2 |

1. 取得[发布锁](../development/R1.md#并行开发与本轮交付核对)后核对运行版本、依赖、共享挂载、在途任务和回退包。脚本读取实际状态，不能推断拟执行命令的副作用。查询失败退出 3，禁止据此放行。不得沿用旧工作树、历史发布包或其他服务的放行结论。
2. 混合发布先切换可以独立运行的服务。切换前再次复查，Compose 更新指定单一服务并使用 `--no-deps`，避免重建依赖。切换后核对目标健康及 Collector 容器 ID、启动时间、重启次数和挂载。旧录制器必须能与新版本共存。涉及录制器的部分单独记录待发布版本，严禁用停录、清理或整栈重启换取空闲。
3. 回退同样逐项检查。直接手工执行 Docker 不受脚本拦截，检查到切换之间也仍有新开播的可能。
