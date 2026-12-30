# HS-12-PROD · 生产迁移准入

## 2026-12-30 适配前调研

当前采集器只验证了 ARM64。目标为不放宽命名空间、网络和进程权限的 Linux AMD64。GitHub 检索 moby/moby、microsoft/playwright，比较启动、拒绝越权和渲染进程隔离。

- Moby v27.5.1 的 [系统调用表](https://github.com/moby/moby/blob/4c9b3b011ae4c30145a7b344c870bdda01b454e2/profiles/seccomp/default_linux.go#L526) 按架构区分 arch_prctl，[容器拒绝测试](https://github.com/moby/moby/blob/4c9b3b011ae4c30145a7b344c870bdda01b454e2/integration-cli/docker_cli_run_unix_test.go#L884) 实测 unshare 失败。通用运行时权限超出本项目所需。检索时主线 21e3f5ed，已有后续合并。
- Playwright v1.50.1 的 [Chromium 启动](https://github.com/microsoft/playwright/blob/dbc685ca98bf937a318f36b0de9ed6e48dac2db5/packages/playwright-core/src/server/chromium/chromium.ts#L318) 需显式启用沙箱，[启动测试](https://github.com/microsoft/playwright/blob/dbc685ca98bf937a318f36b0de9ed6e48dac2db5/tests/library/browsertype-launch.spec.ts) 验证浏览器生命周期，但不足以证明内核隔离。[容器策略](https://github.com/microsoft/playwright/blob/dbc685ca98bf937a318f36b0de9ed6e48dac2db5/utils/docker/seccomp_profile.json#L57) 放行 setns 等，不采用。主线 0b42939e 有后续服务端校验修复。
- 沿用本项目默认拒绝、受限 clone/unshare、嵌套 PID、额外过滤器、非特权网络隔离和现有镜像。仅在独立配置加入 AMD64 ABI 等效调用。无需额外服务或依赖，不引入上游代码。真实容器和目标来宾分别验收，不能启动或隔离证据不足均停止切换。以上版本用于对比，未判断为当前安全更新版本。

## 当日验收及未完成条件

- 主线 home-dev，交付 16 的 f997154e。对比 0c224638 到主线的后端、Web 源码和 Dockerfile 无差异。沿用既有候选并从其构建离线 playback API，未覆盖原 TEST。生产源 17:09 九服务健康，采集器重启 0，当时四类保护为空。未停源，未启用目标。
- home-dev 非特权无网络只读容器，采集器 b9d7d70b00ae。拒绝额外 mount 命名空间，Chromium 沙箱开启，1 浏览器、3 渲染进程的嵌套 PID、额外过滤器、NoNewPrivs 和零有效权限通过。Python 导入授权入口并用 subprocess 执行 FFmpeg 到 FFprobe 合成音频成功。额外 sh 管道报 Cannot fork，未据此开放 fork/vfork，生产命令与健康检查必须用实际入口复验。
- Windows 核对 HS-Prod 的 PG17.12、vector 1.0.0 独立合成库恢复、向量检索、索引与密文探针。未证明真实业务库可切换。尚需来宾实测、加密机外恢复、全部媒体校验、配置和凭据可用性、回退及录制与在途复查。Windows 系统映像 IMAGE01 暂停。HS-18 并行观察不阻塞本次迁移。
- 可移除目录的条件包括归档 Git 历史、stash、旧树及未提交工作，保留独立回退资料，解除本机计划任务和路径依赖，Windows 自行完成开发、CI、TEST 和发布演练。可停本机 Docker 还需确认 Windows 唯一生产业务、私网入口、备份与监控均独立运行。保留原件，不用实际删除或关停 Docker 来试错。

## HS-12-CUTOVER · 2026-12-30 正式切换交接

用户随后确认停机并授权在恢复、兼容性和保护核验后启动唯一生产，撤旧私网入口并清除 Mac 工程及 Docker 容器和镜像。只迁移 master 相关历史。Windows 映像备份仍暂停，HS-18 稳定性独立观察。以下按执行时点保留证据，正式上线与回退结果查 home-dev 协作库的部署尝试和 Windows 运维记录。

### 已核验

- 交付 17 的 68e94786 合并回归 135 项，CI 的 15 步退出 0，后端 3725、Web 1648、脚本 116 项通过，另有 465 项跳过。交付 18 的 d0993c85 仅调整协作规则，与 17 的全部应用、构建、配置、部署及脚本输入一致。CI 接收库只有 master。新交付再次在合并树回归，发布前复核输入无漂移。
- 用户自行停止 Mac 的 10 个容器。停机数据库正常关闭，原卷只读挂载，临时内存副本执行原保护 SQL、积压及费用检查。四类录制对象和在途任务均为零，三台 Worker 虽退出 1，未发现遗留执行中任务、待对账调用和孤立费用。最终 PG17 逻辑库 133217756 字节，排除本地与临时授权会话。独立内存库恢复完成。正式库数据仅在来宾解密，临时实例在 pgdata02 恢复后正常关机，89 表、203 索引、299 条统计逐项一致，任务 27633，版本 m109_0001，PostgreSQL 17.12，vector 1.0.0。首个空目录因初始化脚本被 shell 引入而在建角色前退出 2，保留原样。新空目录使用 0755 脚本独立执行。
- Mac 备份包含完整媒体、导出及旧工程回退资料。媒体和导出逐文件复算并与源一致，15867 个文件共 40247578939 字节，含全部 7853 条 ready 的摘要与字节数。数据库清单 in_backup=false 仅指 pg_dump 本身不含媒体。另行压缩、加密 148 片，必须在来宾逐一验证及恢复，不能按传输进度放行。第 119 片中断，重连核实网络与盘符，按确认回执降速续接，未覆盖成功片。
- 来宾 4 个 AMD64 镜像身份已验，采集器实际 Chromium 进程隔离通过。home-dev 全新合成目录、独立网络及凭据，关闭真实采集、付费及外部访问，迁移、恢复、9 个服务及网关实测。新域名及端口需要 Nginx map_hash_bucket_size 128，修正后身份、Host、Origin、Funnel 拒绝验证通过，未登录受保护接口返回 401。演练逐服务退出，原 TEST 8 服务健康。
- Mac 原 443 业务映射已单独撤销，备份、监控和同步启动项已归档。来宾已准备 12 个定义，配置摘要 280f9394532298bb664d3d623c811060ee50cd8d318146349e938c8dcfd1acd5。Windows 的受限 Hyper-V 双向 TLS 通道已验证。正式 HTTPS 8446 仅允许本人私网，禁止 Funnel、LAN 和公网直连。

### 切换和回退

1. 应用侧在最新合并提交执行 P2 独占发布，核对真实基线、交付号、源端停止、加密恢复和实际部署输入。生产端只由 Windows 运维在 HS-Prod 的 /data/finintel/hs12-restore-01/release.lock 下执行指定步骤。开发端不得直连生产 Docker。禁止同时部署监控变更。
2. 要求挂载和可用空间正常、逐文件恢复及权限核验通过、来宾释放临时实例、源端仍停止、无新写入。先仅启动 db 复查保护、在途及凭据解密。版本一致时仅执行一次 recover。逐个启动独立服务，逐实例核对 Worker，采集器上线前复查源端和保护状态。禁止控制真实直播、重复提交或触发付费试用。最终开启私网入口并核实身份及应用登录限制。
3. 失败时保留两端证据和有效原件。目标如已接单或录制，先保护业务，按数据增量与费用对账处理，禁止直接回切。撤销入口只限 FinIntel 路由。实际运行和数据均确认后才能清理 Mac，保留独立加密回退包、数据卷和外部工作树。冷启动、自然实播和 72 小时观察另行记账。

## HS-12-GATEWAY · 8446 独立中转验收

交付 19（3cc87729）尝试 10 已部署。生产盘回读 148 片、15867 个文件、40247578939 字节和 7853 条 ready 全部相符。数据库恢复后 299 项核对一致，recover 执行一次，10 项运行，9 项有健康检查且全部通过，采集器 39403729f06c 无重启。20 的 81b65ac1 仅登记清理待办。见 Windows 侧 HS-12-RESTORE-17-20261230、HS-12-CUTOVER-19-20261230 和 home-dev 的 ~/.local/share/hs12-app-17/handoff19/HS-12.md。

原入口就绪 204、首页和会话 403。根因是宿主中转剥离来路协议头后没有按 [ADR-344](../adr/ADR-344.md) 重建可信 HTTPS 标识。本次独立发布仅限 Windows 8446。由 Windows 运维负责离线正反例、空闲切换、来宾锁及回退。Mac 负责 P2、真实私网检查和清理。变更前后核对采集器身份、启动、挂载和重启次数，不中断录制。

验收要求包括 TLS 及首页和静态资源成功、会话强制口令、未登录受保护接口 401、跨站拒绝、原三个私网入口及 TEST 不变。离线检查须拒绝伪造身份和协议头。实际切换与独立验收分别查询 `coord.py history HS-12-GATEWAY` 的 deployed 和 accepted，未登记不算通过。后续自然实播、无人登录冷启动和长稳观察另记。

## HS-12-MAC-CLEANUP

2026-12-30 交付 19 和 21 均有部署和验收回执。用户明确授权清理切换期保留的外部工作树和数据卷。

- 首批移除 21 棵临时树。迁移任务移除 Mac 主目录及两棵发布树。经用户授权代核剩余 50 棵外部工作树，逐项核对 Git 归属、版本、索引、变更、忽略项、进程占用及备份。加密归档 145 项解密比对一致，包含外部树 143 项变更。另补存并回读 3 份测试日志。最终清单 74 个路径（含主目录）均不存在。
- 两份 Git 历史副本保留基线 c4479e05 和 109 个分支主线外提交。旧指针仅作归档。Mac 用户库下的 `Application Support/HomeServer-FinIntel/` 中，`backups/MAC-FINAL-20261230` 保存独立回退资料，`HS12-20261230/Mac-worktrees-removed.jsonl` 记录本次清理。恢复须先保护在途和录制、核对增量与费用，禁止双录。
- Docker Desktop 官方卸载器退出 0，已按用户决定删除旧虚拟磁盘及其中 3 个卷，清理应用、用户配置与缓存。保留 OrbStack 独立提供的命令和上下文。
- 退役后正式 HTTPS 首页证书验证通过、HTTP 200，TEST 首页 200，home-dev 可达。Windows 20:18 记录为 10 项运行、采集器未重启。抖音会话待验证，直播监控 UNKNOWN 继续按保护处理。未操作生产服务。密码登录、自然实播及长稳仍单列验收。

## HS-12-SSE · 8446 验证画面流

交付 21 已恢复首页和匿名会话，未覆盖本人验证流。应用 3cc87729 的 `apps/web/src/api/handoffStream.ts` 在读取事件前校验 MIME 和精确的 `Cache-Control: no-store`。后端 `main.py` 对授权响应提供该值。Windows 8446 中转把值统一改为 `private, no-store`，离线重现客户端拒绝。此差异能解释连接建立后立即退出，不能替代实际本人验证。

用户单独授权 Windows 原运维侧只修复 8446 的授权交接流。仅成功的 GET /api/v1/auth-sessions/{UUID}/handoff 且响应为 text/event-stream 时，保留单一 no-store 和实时逐帧刷新。其他 SSE、普通 JSON、错误响应保持原策略。继续校验本人、Host、Origin、租约和独立 Cookie，不缓存、记录、重复触发或重放授权内容。

离线验证真实合成事件在结束前可见、取消释放、同路径非流和其他路径保持原策略。独立锁内复查现场、旧版回退点、全部保护、无在途交接和入口空闲。仅独立中转可切换，若不能排除影响采集或续租则停止。不得重启业务容器。核销按 P2 history HS-12-SSE，匿名与离线验收不代替本人验证。HS-09-PROD 仍有独立门禁。
