# HS-09-PROD · 独立监控接入交接

## HS-09-ALIGN · 2026-12-31 当前状态

- 两类备份已永久停用。历史章节中的备份和恢复要求只记录当时的交付边界，不能用于恢复旧任务。生产保护、在途费用、实际维护与并发检查仍生效。
- 首次无人登录启动时网关和 WSL 已运行，宿主采集器、事件与指标转送没有正常运行。已修复转发自检，并将三个进程改为按用途使用受限机钥。非交互会话运行和指标回传已验证。下次自然完整开机须在首次人工登录前取得持续就绪、两轮新样本及事件链路证据。本次不重启。
- Beszel 主机指标已在用。容器和包视图的首次扩展因系统组设置失败撤回，原指标已恢复。新候选通过本地套接字校验双方身份，不添加附属组。生产验收须在切换后观察两次不同时间的十服务样本、更新计数、双卷与网络。出现缺项即按本轮清单撤回，保留原转送与业务。
- Dozzle 沿用已认证的生产事件入口。在浏览器的书签管理器导入本机私有书签，登录后直接打开单项。每项在同一事件源精确搜索完整服务字段，清除搜索可返回全部事件。没有状态变化时列表可能为空，不能据此推断实时健康。接收容器重建后复核短标识并更新书签。
- 本次核实了 [Dozzle 搜索参数](https://github.com/amir20/dozzle/blob/b72f9d62c82c27fb6a70fe447e19f5f2eb273976/assets/composable/logs/search.ts) 和 [搜索测试](https://github.com/amir20/dozzle/blob/b72f9d62c82c27fb6a70fe447e19f5f2eb273976/assets/components/search/Search.spec.ts)。60 条合成事件按十个服务精确分离，聚合与各服务共 11 个私网入口的证书及未登录跳转通过。登录后的筛选效果待验。书签只用于定位，不能授予或隔离权限。生产未开放容器管理、终端、原始业务日志或 Docker 套接字。

## 原交接记录

以下为 2026-12-30 的方案与当时的验收条件。

## 范围与现状

用户已在 Windows 监控对话明确批准接入 Beszel 主机指标和 Dozzle 脱敏白名单日志，须先取得 Mac 协调窗口及锁。仅使用现有宿主管理入口，不传凭据、真实日志或业务内容。HS-12 的 19/10、21/11 已验收，原锁已释放，禁止复用。20:18 Windows 迁移运维复核 10 个生产服务在运行，采集器未重启，仍有一项保护。此前该项为抖音直播监控 UNKNOWN。未解除保护前不实施生产变更。

| 项目 | 责任和边界 |
|---|---|
| Mac 应用侧 | 唯一 P2 协调方，负责 WSL 的限定接收、展示和回退。工作区为 home-dev 的独立任务树。 |
| Windows 监控会话 | 仅此会话可在独立窗口内执行生产设施变更，持来宾独占锁。须先提供具体变更清单、采集方式和可核验的来宾回退点。 |
| Windows 迁移运维 | 负责只读复核录制、挂载、在途任务、费用和实例基线，无监控写入权。 |

## WSL 准备

- 现有 hs-beszel 的 hub 和 metrics、hs-dozzle 的 reader、portal、dozzle 均健康。Dozzle 主容器已有 17 次历史重启，其他 4 个为 0。验收比较增量，不把历史重启算成本次变更。Beszel 18090 首页为 200，Dozzle 使用 localhost:19000 的 /dozzle/ 返回 307。保留原私网入口及身份校验。
- WSL 配置恢复目录为 `~/.local/share/hs09-prod-20261230/before`。两个 Compose 及三个代理配置已与原件校验一致，SHA256SUMS 文件摘要为 `d441dce6afbbeea04ca0023925bfd86b4fd7c6d14578fa6da3bd7f71a3576f28`。running 只记录实例、镜像、重启次数和健康状态。恢复点只覆盖这五份配置，不含 Hub 数据库、凭据、系统或来宾。涉及 Hub 持久数据时需先验证其独立备份及回退方法。
- Beszel Hub 现已禁用 SSH。计划按[官方连接说明](https://beszel.dev/guide/environment-variables)使用来宾主动建立的已认证 WebSocket。只允许专用代理链路，不暴露 Hub 管理界面。仅主机 CPU、内存、磁盘、网络。来宾代理没有 Docker 套接字、日志、业务目录、执行或控制权限。先确认实际版本和最小权限，无法限定指标时阻断。禁止复用 WSL metrics 的容器接口去连接生产。
- Dozzle 的 ACTIONS、SHELL 实际开关为 true，复核发现开发代理还接受写入和执行请求，不能用作生产只读边界。不能依靠[容器过滤](https://dozzle.dev/guide/filters)充当脱敏，也不能让[容器操作](https://dozzle.dev/guide/actions)触达生产。方案为只接收生产监控自身重建的枚举事件，WSL 独立无特权接收容器只向自身标准输出写入二次校验后的安全事件。Dozzle 只通过既有本地 reader 查看此容器。不开生产 Docker API、套接字、管理命令或业务日志采集通道。禁止将业务日志内容送入 WSL 后再脱敏。
- 提议白名单为三个字段。时间戳为 UTC RFC3339 秒，服务仅限 db、api、auth-egress、scheduler、worker、batch-worker-1、batch-worker-2、collector、web、gateway，状态仅限 healthy、unhealthy、starting、running、stopped、unknown。仅状态变化产生事件。拒绝新字段、重复字段、自由文本、外部 ID、换行、无效时间及非枚举值，拒绝时只计数，不记录原文。采集端不得拉取业务日志。白名单须两端确认后方可使用。
- 从来宾至 WSL 的转发须先核实独立身份、单向发起、精确端口与路径、双向认证、撤销和故障隔离。不得借用 8446 业务中转，不能开放局域网或公网。实际端口、证书交付、接收权限和来宾恢复点尚未确认。

## 放行和撤回

1. 保护对象、在途与费用状态需重新只读核验。任一保护存在、状态不明、其他发布占用或恢复点失效均暂停。不得用强停、清空状态或重启服务解除保护。
2. 再核对主线、审批、已回归交付、独立恢复点及离线正反例。由 Mac 取得新 P2 发布锁，绑定本轮交付、目标和基线，回执起止时间、试次及可只读核对的持锁标记。Windows 监控侧再取得来宾锁并复核。WSL 按需独占对应的 deploy.lock。未获明确放行或锁失效立即停止新增动作。
3. 验收只使用主机指标及合成事件正反例，确认拒绝越权来源、额外字段、业务正文和控制命令，保留原入口。核对业务实例、采集器启动和挂载不变、重启次数无新增。失败只撤本项新通道、接收和注册，恢复对应配置，保留现有监控和业务。
4. 分别记录准备、部署、验收和回退结果。仅在现场核实后核销。当前无发布窗口、无发布锁号，未修改生产或 WSL 在跑配置。

## HS-09-EVENTS · 仅 Dozzle 状态事件

20:36 抖音授权和轮询已恢复，交付 24 已核销。该快照不能替代监控窗口内的独立核验。Windows 监控会话负责来宾和宿主的专用认证内通道，Mac 仅协调及部署 WSL 本地接收器。Beszel 需另验身份、恢复点和数据范围，当前不接入。

2026-12-30 以 ContainerLogs、allowlist_key 搜索 GitHub。[Dozzle 固定版本输出](https://github.com/amir20/dozzle/blob/b72f9d62c82c27fb6a70fe447e19f5f2eb273976/internal/web/container_logs.go#L268-L282)和[复制用例](https://github.com/amir20/dozzle/blob/b72f9d62c82c27fb6a70fe447e19f5f2eb273976/assets/composable/logs/containerLogs.spec.ts#L76-L88)表明选中的事件正文能直接复制。[Fluent Bit v4.0.0](https://github.com/fluent/fluent-bit/blob/v4.0.0/plugins/filter_record_modifier/filter_modifier.c#L224-L275)和[字段筛选测试](https://github.com/fluent/fluent-bit/blob/v4.0.0/tests/runtime/filter_record_modifier.c#L188-L236)按键保留，不能验证枚举和重复字段。本次沿用 Dozzle 及现有只读代理，源端禁止读取业务日志，WSL 以标准库逐行解析、重新构造并在独立无网络的本机容器内再验，只有后者可输出。未复制外部源码，无新增依赖或第三方制品。


双方确认通道为宿主固定 VM ID 的 Hyper-V Socket 49092 和独立双向 TLS 1.3。来宾只读本地状态枚举，30 秒查一次，只发变更。固定命令为 wsl.exe -d Ubuntu-24.04 -u hsdev --exec /usr/bin/python3 -I -B /home/hsdev/.local/share/hs09-prod/receive.py events。无返回正文，UTF-8 仅 ASCII 子集，每条 LF 结束，含换行最多 256 字节，仅 ts、service、status。时间为 UTC 整秒且与接收时间相差不超过 120 秒。枚举见上。拒绝重复键、额外字段、转义和倒序，同状态去重，突发上限 20 条、每秒补回 2 条。只输出新状态，容器重启后在内存重建去重表。现有 Dozzle 只读代理只需看到 WSL 本地 hs-prod-events，拒绝新建网络及管理接口。

scripts/hs09_events/receiver.sh smoke 使用隔离临时容器，校验合成 gateway unknown、重复事件及额外 message 拒绝并只删除本次临时对象。生产模式 events 仅在协调锁、WSL 专属 deploy.lock 和来宾核验就绪后执行，Docker Rootless、无网络、只读根、非 root、禁额外能力，专属目录及 2 × 1 MiB 日志上限。本次无数据库迁移。回退先停新增转送，核对容器 ID、挂载和归属，仅撤销该接收器及新增目录，保持其他服务不变。实际部署、合成正反例和来宾验收按 P2 history HS-09-EVENTS 分开核销。

## HS-09-BESZEL · 主机指标

2026-12-30。Dozzle 状态事件已独立验收接收链路，未实测登录后界面。指标使用独立交付和专用通道。用户已确认持有 Hub 机外备份，未读取内容或试还原。允许主机名、系统与内核版本、CPU 型号与容量，以及 CPU、内存、磁盘和网络指标。禁止查看业务、凭据、容器、日志和探测网络。

本轮搜索 GitHub agent-connect、Sec-Websocket-Accept。对照 [Beszel 0.21.2 连接校验](https://github.com/henrygd/beszel/blob/c97759f0ca4badc824ab0ff43f1571cc3c8f3a72/internal/hub/agent_connect.go#L139-L149)及[集成测试](https://github.com/henrygd/beszel/blob/c97759f0ca4badc824ab0ff43f1571cc3c8f3a72/internal/hub/agent_connect_test.go#L770)、[Gorilla v1.5.3 握手](https://github.com/gorilla/websocket/blob/v1.5.3/client.go#L390-L417)及[压缩测试](https://github.com/gorilla/websocket/blob/v1.5.3/client_server_test.go#L753)。通用客户端可协商扩展，现有事件接收器只允许枚举文本。保留两端官方 WebSocket 实现，独立标准流适配只用 Python 标准库，不复制第三方实现或添加依赖。

- 须由用户在已登录的 Hub 创建单个系统。专属注册材料仅进入本机受保护的配对程序，禁止通用令牌、数据库直写和命令行传密。不得复制安装命令到对话。
- 独立受限通道只启动固定的 receive.py metrics，无 TCP 监听。WSL 先检查完整握手，仅重建固定 Agent 路径，不转发 Cookie、授权头、代理头、附加请求或压缩。校验升级回执后透传标准流。WSL 不解析二进制帧，来宾侧必须独立限制请求为主机采样、指纹绑定与必要心跳关闭，限制出站和访问权限，禁止 SSH 和 Docker。
- 合成回归使用 scripts/test_hs09_metrics.py。部署须重新核对独立恢复点、保护和在途状态、协调及来宾锁。仅新增受限指标接收及配套设施，禁止触碰原事件和业务服务。失败时先停新增转送和 Agent，校验归属与摘要后仅撤本轮增量。单节点由原管理员在界面核实后处理，不恢复整库，不改现有系统。离线结果、接通和真实指标可见性在 P2 分开核销。

## HS-09-BOOT · Windows 开机启动监控

目标是 Windows 冷启动后，即使没有用户交互登录，Beszel、Dozzle 的页面和两条生产监控通道也能恢复。适用用户授权限于监控启动方式，禁止更改采集器、业务服务、在途任务、既有网络策略或账号凭据。

### 依赖与核查

1. Windows 端先核实 WSL 发行版归属和保活方式、原有私网入口与两个监控转送任务。按[启动触发器](https://learn.microsoft.com/en-us/windows/win32/taskschd/boottrigger)和[登录类型](https://learn.microsoft.com/en-us/windows/win32/api/taskschd/ne-taskschd-task_logon_type)逐项验证。只有登录后可用的交互令牌不能满足要求。无密码的 S4U 有访问限制，实际运行时必须验证受限身份对专用通道和 WSL 的可用性。不导出配对密钥，不降低隔离要求。
2. home-dev 已启用 systemd 和用户驻留，Rootless Docker 与本机指标 Agent 已启用自启。五个原监控容器和独立事件接收器的[重启策略](https://docs.docker.com/engine/containers/start-containers-automatically/)均为 unless-stopped。保留原容器和挂载，避免另起一套栈。若人为停用过容器，单靠此策略不能保证恢复。
3. 交付 25 的三字段事件、交付 27 的官方 Agent 及出站限制沿用原范围。每种模式仅允许一个转送进程。入口可达、主机指标持续更新、合成白名单事件可见与越权字段拒绝分别核实。

### 窗口与停止条件

- 应用侧持新 P2 发布锁及两套 WSL 监控专锁，Windows 侧唯一执行宿主变更并持独占锁。记录任务定义与可恢复基线，在锁内复核录制保护、在途、费用、挂载、实例与现有监控链路。冲突或依赖不清时保留现场。
- 先做无交互身份验证，逐条切换和复核。失败时仅撤本次新增项，按保护门禁恢复原任务和转送，禁止并行双送或重启 Docker、WSL、Windows、来宾、录制器。无需业务数据库迁移。
- 任务定义、非交互会话实跑、无用户登录的真实冷启动分项登记。实际结果以 P2 history HS-09-BOOT 与宿主验收记录为准。未重启时保留下一次自然开机验收，不用手动触发代替冷启动结论。
