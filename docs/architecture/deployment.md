# Docker 部署与发布架构 V1.0

## 现行拓扑

[基础 Compose](../../compose.yaml) 默认关闭真实采集、付费和公网访问。只发布 Web 回环端口，API、数据库、浏览器调试和指标均无宿主机端口。指定私网 IPv4 的访问见 [ADR-035](../adr/ADR-035.md) 与[局域网叠加配置](../../deploy/lan.compose.yaml)。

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

## 发布操作与授权边界
1. 生成并安全保存密钥；`docker compose config --quiet`（勿公开展开后的 secret paths）；检查镜像、卷权限与宿主资源。
2. 构建锁定版本镜像；空 PG 环境执行迁移、回滚/恢复演练；全量离线集成测试。
3. 全新隔离实例首次启动可执行 `docker compose up -d --build`（真实 adapter/付费仍关闭），检查 `docker compose ps`、health 及业务快照；已有实例按下文 ADR-104 保护门禁仅更新必要服务。仅经明确授权开启实际服务。
4. 升级：先按 ADR-104 只读检查实际目标，发现受保护对象则等待自然结束或取得该次明确授权。门禁通过后确认一致备份、按评审范围运行 migrate/recover、仅更新必要服务；失败回到兼容版本或隔离恢复，禁止自动破坏性 downgrade。停止现有服务同样遵守门禁；禁止以整栈重建或 `down -v` 绕过保护。

POC-00 确认 Docker Desktop、daemon、Compose 和 Buildx 可用，并完成 `docker compose config --quiet` 与最小 `hello-world` 容器 smoke。M0-01 已实际构建并在 linux/arm64 冒烟 backend、Playwright collector 和只读 web 镜像，基础镜像使用 manifest digest；AMD64 仍未实际运行。M0-02 增加独立 `finintel-maintenance` 镜像，固定 Ubuntu 24.04 digest 和
PostgreSQL client 17.12 包版本，以 UID 10001 运行，仅提供 `psql/pg_dump/pg_restore`；
通用 backend runtime 仍不含 FFmpeg 或 PostgreSQL 客户端工具，Collector 保留 FFmpeg。
M0-02 当时四个最终镜像的完整扫描为 0 Critical/0 High，且没有漏洞例外或 VEX。该阶段 migrate/recover、
正式应用入口和安全启动链尚未实现；其后 M0-03 完成 Fake 启动基线，真实运行状态以最新证据为准。

## 健康检查与历史基线

M0-03 验证了当时的 Fake 启动链。当前 [API 健康检查](../../backend/src/finintel/main.py)读取数据库、应用要求的[迁移版本和表数](../../backend/src/finintel/app_runtime.py)、恢复标记与运行模式。[角色健康检查](../../backend/src/finintel/healthcheck.py)另核对角色心跳或授权通道。基础设施就绪不能证明真实录制、供应商准入或业务质量验收通过。

## 开发测试部署保护门禁

[ADR-104](../adr/ADR-104.md) 约束通过 Codex 对话执行的开发测试部署。提交、推送和构建镜像不改运行实例，可以直接进行；会停止、重启、重建或替换 `collector`，或可能通过修改挂载、网络、数据库锁和共享资源影响在途录制的部署，执行前必须对实际目标只读检查并按本节处理。

| 对象 | 判定为仍受保护的条件 |
| --- | --- |
| 直播会话 | `live_sessions.state` 为 `ACTIVE`、`SUSPECT_END` 或 `FINALIZING` |
| 直播监控 | `monitor_cursors.kind='live'` 且 `state` 为 `LIVE`、`UNKNOWN`，或 `cursor_data` 的 `last_known` 为 `LIVE` |
| 录制运行 | `recording_runs.ended_at IS NULL`，包括启动、录制、等待续录和停止封存 |
| 录制租约 | `recording_leases.expires_at > clock_timestamp()` |

平台只涉及抖音和 B 站。除唯一豁免外，任一对象存在即阻止本次 Collector 更新。唯一豁免必须同时满足 `creators.name = '申明辉'`，且抖音账号 `platform_accounts.platform='douyin'`、`web_rid='15600057606'`，或 B 站账号 `platform='bilibili'`、`room_id='8877477'`。仅有相同名称或相同房间号不构成豁免；平台昵称、直播标题、历史会话房间号不得用于豁免。

发现受保护对象时，在发出停止或部署命令前退出并报告阻碍项，不得停录、封存、清理或强制重启。只能等待其自然结束并重新检查通过，或取得用户对该次操作范围的明确新授权。通过后只更新必要服务，避免整栈重建顺带替换 Collector。该门禁是指令约束，不会拦截绕过 Codex 的 Docker 命令，也未消除检查后新直播开始的竞态；程序强制与运行期排空机制需另行评审。
