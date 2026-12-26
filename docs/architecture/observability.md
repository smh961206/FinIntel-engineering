# 可观测性与运行告警 V1.0

## 本地空闲基线与复测

按 [ADR-305](../adr/ADR-305.md)，运行 `backend/.venv/bin/python scripts/runtime_baseline.py --samples 21 --interval 3` 读取本机 finintel-demo 九个常驻容器。无需启动新服务。对照前后保留相同采样点数、间隔、监控账号数、打开页面与浏览器可见性。队列或任务活动、直播、录制分组比较。无任务窗口仍包含监控、健康检查与可能的用户请求。容器 CPU 为逻辑核百分比，合计可超过 100%。P95 取最近秩，短窗口只供诊断。

- 输出 CPU、内存、Chromium 进程数、队列与直播活动、数据库提交及顺序扫描增量。每个点包含采样自身的一次只读事务和少量检查。统计重置、容器替换等不能拿来对照。已启用 pg_stat_statements 时只报语句编号、总耗时和缓存块计数。未启用则标记 unavailable，不安装扩展，不读取 SQL 正文。
- `peak.monitored` 按 Collector 的账号开关、博主启用与未归档条件计数。是否实际发起探测另看 probe、授权状态及上次成功时间。`peak.scheduled_cursors` 仅统计有下次检测时间的直播游标，可能含已关闭账号。早期版本 ed5fd38a 将这个数字记在 monitored，历史对照须区分口径。
- 加上 `--cpu-time` 可在启用 cgroup v2 的本机容器首尾读取 `cpu.stat` 的累计微秒数，除以各自实测时长得到 `cpu_time.services`，总和为 `cpu_time.total_pct`。默认的 `cpu_total_pct` 仍来自 Docker 逐点采样。两种测量的窗口边界略有差异，累计值不可直接与历史点样本相减。缺少计数、计数倒退或启动时间变化时本次复测无效。
- Worker 和 Scheduler 沿用本地心跳。API 与 Collector 在已有探针请求时节流写入容器临时目录 finintel-activity.json，写入失败不改变就绪判断。service_activity 按首尾记录的实际跨度计算差值。旧容器缺字段、进程重启或心跳未推进为 unknown。聚合项只用固定操作和阶段名，禁止用账号、房间、任务编号、URL、凭证与请求正文。
- calls 是调用次数，us 是累计耗时（微秒），两者相除得到平均耗时。API 按 operation_id 统计至响应头返回，不计持续推流时长。probe 是两平台后台探测，browser 计应用显式新建的页面与上下文，隐式渲染进程另看 Chromium 样本。scan 为各维护阶段，inspection 为业务巡检。scheduler.idle 表示本轮没有释放或发布，cleanup.plans 是进入安全复核的计划次数，cleanup.cached 是省去复查次数。观察空闲窗口之外，还要核对活跃时开播到确认、录制启动、ASR、排队、任务收尾与清理重试的业务时间。

以下保留原规划指标。

采用 Python logging/JSON 结构化日志 + PostgreSQL 业务审计 + 内部健康及低基数指标；预留 Prometheus/OpenTelemetry 接口，不强制部署额外常驻监控栈。日志记录 UTC 时间、level、service、event、request_id、task_id、attempt_id、workflow_id、session_id、provider、duration_ms、error_code；用户文本/提示词/HTTP body 默认不进入普通日志，必要诊断存独立受控资产，严禁 Cookie、API Key、签名 URL、模型内部思考内容。可观测性 ID 不作为指标标签。docker json-file max-size 20m/max-file 5 候选，任务/费用审计长期保留；普通日志30天候选，诊断文件按分类清理。

| Metric（建议） | 类型 / 标签 | 初始告警 |
|---|---|---|
| collector_active_recordings | gauge platform | 状态异常/断流持续 |
| capture_gap_seconds_total | counter platform | 缺口新增通知 |
| task_queue_depth | gauge queue,state | 实时积压持续增长 |
| task_oldest_age_seconds | gauge queue | realtime >90s 持续2min 候选 |
| task_attempts_total | counter queue,outcome | 失败率异常 |
| asr_end_to_end_seconds | histogram platform | P95目标90s完整链路另测 |
| provider_requests_total | counter provider,capability,outcome | 429/401 连续异常 |
| provider_latency_seconds | histogram provider,capability | 超时趋势 |
| budget_reserved/spent | gauge period,currency | 80%预警/100%阻断 |
| unknown_usage_count | gauge provider | 任何未对账费用告警 |
| storage_free_bytes | gauge volume | 10/5/2GiB 分级 |
| sse_replay_lag_events | gauge | 持续积压或reset异常 |
| backup_last_success_timestamp | gauge | 超过26h告警 |
| worker_heartbeat_age_seconds | gauge role | >60s 检查租约 |
| live_room_binding_total | counter platform,mode,state | 自动解析/人工补充/冲突率异常 |
| live_room_binding_duration_seconds | histogram platform,outcome | 绑定长期无法完成 |
| douyin_web_enter_total | counter outcome,error_code | 风控、Schema变化或媒体解析连续失败 |

metrics 仅内部访问；不把用户ID、房间号、URL、证券代码、task UUID当标签。房间绑定和
Douyin `web/enter` 日志不得包含 Cookie、`msToken`、完整 query、`a_bogus` 或签名媒体 URL。
告警 dedupe key + 首次/最后时间、发生次数、解除状态，普通故障不刷屏；重要告警站内持久化。
日志/trace 贯穿 API→Task→Attempt→Provider→Version→SSE，实际工具结果与外部 request ID
可追溯。Trace 只存脱敏元数据，采样不影响账本及审计。

健康：liveness 仅本进程响应；readiness 检查 DB/schema/恢复门闩、角色心跳；外部供应商故障显示 degraded，不使录制因 AI 不可用而重启。API `/api/v1/health` 公共内容仅最小状态；详细状态需会话。worker/scheduler/collector 的 `finintel.healthcheck --role ...` 由 foundation 实现，需检测实例自身实际进度/心跳，不能永远返回0。

## 本机持续性能观测（ADR-305）

`scripts/runtime_watch.py` 每次采集一个端点。复用 `runtime_baseline.py` 的本机目标、只读事务、cgroup v2 累计 CPU 和数据库计数重置规则。连续两点形成一个窗口。稳定服务名、容器 ID 和启动时间必须一致，窗口间隔为 40～100 秒，各容器与数据库采样跨度的差不得超过 10 秒。首次、重启、换容器、计数回退和采样故障分别以预热或缺口记录，不用零补齐。单角色心跳过期或不连续时该角色的活动计数为 null。报告超过 150 秒未更新时标记 stale。

- 预警参数为未见业务活动时九容器 CPU 总和超过单核的 20%，或费用预留表顺序扫描超过每分钟 30 次。前者沿用本轮目标，后者约为正常巡检每分钟 6 次的五倍。单窗记录 spikes，同类连续 3 个有效超标窗口记录 sustained。业务活动清除空闲 CPU 连续计数，费用异常独立判断。统计表变化、过期和缺口不能作为验收证据。
- 采集主机使用 macOS 当前登录用户的 launchd，任务名 `local.finintel.runtime-watch`。登录和每 60 秒执行一次发布目录冻结的脚本。依赖本机 Docker 和项目 Python 3.12 环境，休眠与退出登录期间不保证采集。数据仅保存在本机 `data/runtime-observation-305`，日记录按 UTC 日期保留最近七个自然日。只记录低基数计数和运行状态，不持久化 SQL 原文、参数、Cookie 或业务文本。
- 执行 `backend/.venv/bin/python scripts/runtime_watch.py --directory data/runtime-observation-305 --report` 读取最新窗口与分日趋势。报告显示空闲均值、P95、峰值、预留表扫描峰值、持续异常窗口及不完整记录数。无可用数据、采集中断或当前记录过期时退出码为 2。可同时查看 `latest.json` 和相应日期的 JSONL，按各角色的 reservation 阶段计数缩小排查范围。仅本机记录，不外发通知。
- 回退监测时用 `launchctl bootout gui/$(id -u)/local.finintel.runtime-watch` 卸载当前用户任务，再将对应的 plist 移出 `~/Library/LaunchAgents`，保留历史记录。后端单独按录制保护回退，不需要重启 Docker、调整数据库或清除账本。
