# Docker 部署与发布架构 V1.0

## 拓扑
六类常驻：web(Nginx)、api、collector、worker、scheduler、db。migrate 与 recover 是一次性任务，不属于常驻服务。默认仅 web 发布宿主机 127.0.0.1:8080；ADR-035 显式私有局域网模式可改为指定私有 IPv4。DB、API、浏览器调试、指标不发布端口。db 使用内部网络，api/collector/worker 所需出站独立网络；Docker 网络分离本身不等于域名出站限制。web 不挂载媒体目录，API 执行授权、Range/HLS。默认无外部通知、无自动采集、Fake 模型，真实功能经明确配置及 POC 开启。

启动：DB health→migrate（单一迁移进程，advisory lock，扩展预装）→recover（恢复、心跳/孤儿进程/费用及媒体检查）→API/Collector/Worker/Scheduler→web。Compose 支持 service_healthy 和 service_completed_successfully，见 https://docs.docker.com/compose/how-tos/startup-order/ 。长期重启不重新执行所有一次性任务；每个角色启动也要自行检查 schema/执行权与恢复门闩。更新前按下文 ADR-104 执行实际部署目标的只读录制保护门禁，受保护录制自然结束后才进行对应维护；等待或标记未知外部费用并备份检查；不假定 depends_on 会自动恢复依赖。

## 模板与实施约束
`compose.yaml` 已在 M0-03 形成可启动的 Fake 基线，Python package、前端 lockfile、Docker build 和 health CLI 已实现；各真实业务能力仍以任务验收状态为准。`deploy/docker/backend.Dockerfile` 多目标，Collector 附浏览器及 FFmpeg；通用 backend 与独立 PG17 maintenance 镜像分开，ADR-132 专用回放 API 镜像提供 FFmpeg/FFprobe，Worker 管理业务队列并发池。实际选定镜像/依赖版本后锁 digest，测试 linux/amd64 和 linux/arm64；Docker Desktop 与 Linux 宿主都验证挂载权限、sandbox、文件原子 rename、HLS。模板镜像变量是候选，生产构建前固定 digest。镜像中不带 .env、真实凭证、data；无 root 应用进程、cap_drop ALL、no-new-privileges、只读根、tmpfs；浏览器沙箱需要专项 seccomp/内核支持 POC，不可通过关闭 sandbox 绕过。

## 持久卷与权限
PG 用 named volume `/var/lib/postgresql/data`（PG17）；媒体、模型、exports、backups 用本地 bind 目录，secret files 单独。api 只读媒体及导出，collector 读写媒体，worker 读写媒体/模型/导出/备份，scheduler 按 ADR-098 读写受控媒体目录，仅就已释放并登记清理计划的文件执行补偿删除；backup 操作由 maintenance worker，restore 由明确授权的 offline operator。部署时预建目录并给 UID/GID 10001 最小权限；Docker Desktop 文件共享需实测。备份目录应在不同磁盘/设备；默认路径只是开发候选。数据库 owner/migrator 与 DML app 分离，backup 只读角色，所有服务启动检查权限，业务迁移显式授予必要权限；生产前评估细分 collector/worker/api 角色。DB 初始化脚本仅在空卷运行，变更 secret 不自动修改已有数据库角色密码。

## 容量与停机
建议8核/16GiB、150–250GB起步按实际码率估算；5路录制 CPU/磁盘实测，容器限制候选随 POC 调整。运行录像 7 天（从封存起），未转写/锁定/导出依赖不强删，磁盘阈值 80/90/95% + 10/5/2GiB；紧急状态受控停止采集而非耗尽。SIGTERM: API停止新写、scheduler停投递、worker停止认领并 checkpoint，collector先封存FFmpeg并保存gap；超过 grace 依靠持久恢复，不保证外部调用被撤回。数据库最后停止。

## 发布操作（实现完成后才可执行）
1. 生成并安全保存密钥；`docker compose config --quiet`（勿公开展开后的 secret paths）；检查镜像、卷权限与宿主资源。
2. 构建锁定版本镜像；空 PG 环境执行迁移、回滚/恢复演练；全量离线集成测试。
3. 全新隔离实例首次启动可执行 `docker compose up -d --build`（真实 adapter/付费仍关闭），检查 `docker compose ps`、health 及业务快照；已有实例按下文 ADR-104 保护门禁仅更新必要服务。仅经明确授权开启实际服务。
4. 升级：先按 ADR-104 只读检查实际目标，发现受保护对象则等待自然结束或取得该次明确授权。门禁通过后确认一致备份、按评审范围运行 migrate/recover、仅更新必要服务；失败回到兼容版本或隔离恢复，禁止自动破坏性 downgrade。停止现有服务同样遵守门禁；禁止以整栈重建或 `down -v` 绕过保护。

POC-00 确认 Docker Desktop、daemon、Compose 和 Buildx 可用，并完成 `docker compose config --quiet` 与最小 `hello-world` 容器 smoke。M0-01 已实际构建并在 linux/arm64 冒烟 backend、Playwright collector 和只读 web 镜像，基础镜像使用 manifest digest；AMD64 仍未实际运行。M0-02 增加独立 `finintel-maintenance` 镜像，固定 Ubuntu 24.04 digest 和
PostgreSQL client 17.12 包版本，以 UID 10001 运行，仅提供 `psql/pg_dump/pg_restore`；
通用 backend runtime 仍不含 FFmpeg 或 PostgreSQL 客户端工具，Collector 保留 FFmpeg。
M0-02 当时四个最终镜像的完整扫描为 0 Critical/0 High，且没有漏洞例外或 VEX。该阶段 migrate/recover、
正式应用入口和安全启动链尚未实现；其后 M0-03 完成 Fake 启动基线，真实运行状态以最新证据为准。

## M0-03 Fake 部署状态

`compose.yaml` 已成为实际可启动配置：

- 常驻：web、api、collector、worker、scheduler、db；一次性：migrate、recover。
- 启动顺序实际验证为 DB health → migrate → recover → API/Collector/Worker/Scheduler →
  web。migrate 失败时所有下游服务不会启动。
- 标准 Compose 仅 web 通过 `127.0.0.1:${FININTEL_PORT}:8080` 发布；2026-12-18 批准的 ADR-035 例外通过显式局域网叠加配置仅增加指定私有 IPv4 并强制密码。frontend/database 网络保持
  `internal: true`；Web 额外连接仅用于发布端口的最小 `edge` 网络。DB/API 无 host port。
- 所有应用容器 UID/GID 10001、只读根、cap-drop ALL、no-new-privileges 和 tmpfs。
  Collector 保留 Playwright Chromium Sandbox 与 FFmpeg；Fake 模式不启动真实采集。
- API `/api/v1/health` 报告 liveness、config、database、schema、82 张业务表、
  fake/paid/capture/remote 开关和 `business_runtime=not_implemented`。健康不等同真实业务可用。
- worker/collector/scheduler 使用非秘密 heartbeat 表示 Fake 进程存活；healthcheck 独立校验
  heartbeat、数据库/schema 与 Fake 开关。
- migrate 使用正式 Alembic、Procrastinate 官方迁移和 grants；四张 Procrastinate 表完整时
  幂等跳过，部分 schema 则 fail closed。

真实采集、付费 AI、金融工具、正式业务 SSE 和业务 API 仍关闭。M0-03 的 Compose 是
Fake/基础设施验证，不是产品功能上线。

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
