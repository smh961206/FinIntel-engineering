# 可观测性与运行告警 V1.0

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
