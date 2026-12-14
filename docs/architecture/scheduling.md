# 定时调度与恢复 V0.5

> V1.0 状态同步：ARCH-57～70 已确认；全部实现参数、数据库扩展和真实运行仍须 POC。以下为 V0.5 契约技术内容。

`config/runtime/schedules.yaml` 为候选配置。业务 Scheduler 为 occurrence 真相源，Procrastinate periodic API 只可作为唤醒/辅助，不允许两个独立调度器各自生成日报。所有时间 UTC 存储，业务时区 Asia/Shanghai。使用 timezone-aware datetime + IANA zoneinfo，cron 解释器版本在 POC 锁定；cron 日周语义、DST 如允许用户改时区必须测试。interval 用上次 scheduled_for 推进，不用 task 完成时间形成漂移。

| 类型 | 默认 | 恢复策略 |
|---|---|---|
| 直播轮询 | 30s | 合并错过轮询，立即查当前状态；未知历史不可伪造 |
| 作品轮询 | 5min | 合并轮询，持久游标/分页重叠补偿，不推进失败游标 |

抖音直播轮询以账号数字 `platform_user_id` 为键，不以房间入口或 `web_rid` 是否存在为前提。
未开播允许 `web_rid=null`；开播后由当次 `provider_room_id` 经首方 reflow 校验并解析
`web_rid`，再进入 `web/enter`。每账号最多一个在途检查；网络、鉴权、风控和 Schema 失败
保持 `UNKNOWN` 并有界退避，不能累计为下播。
| 授权检查 | 30min | 合并，错误时提前触发受控检查 |
| Outbox / lease 恢复 | 30s | 合并扫描、分页、fence 检查 |
| 预算恢复扫描 | 60s及配置/结算事件 | 日/月同时足够、unknown 对账状态许可才放行 |
| 预测到期 | 15min候选 | 交易日及数据可得性检查，不因缺行情判失败 |
| 媒体清理 | 每小时 | 清理已到期且无依赖/锁定共享引用 |
| 磁盘保护 | 15s | Collector 本地紧急阈值即时生效，调度为辅助 |
| SSE事件清理 | 03:00 | 保留30天候选，更新 low watermark，重放范围不可跨缺口 |
| 日报 | 每日23:00 CST(北京时间) | 允许补跑，保留原 occurrence 时间、截止点、缺失 |
| 周报 | 周日23:00 北京时间 | 同上；周一为周起点 |
| 备份 | 每日04:00 | 合并到最近一次，恢复未完成备份先校验 |

## Occurrence 事务

Scheduler 用行锁 `schedules` / `FOR UPDATE SKIP LOCKED` claim due rows，计算明确 UTC scheduled_for，插入 `(schedule_id, scheduled_for)` 唯一 occurrence、生成对应 task/outbox、推进 next_run_at，同事务提交。对于 per-account 轮询，用 monitor_cursors.next_poll_at 按平台/账号错峰，唯一 task key 防重；禁止 cron 中执行外部请求和长时间持锁。调度配置修改对未来有效，已有 occurrence 的 timezone/配置快照冻结在 task.input_manifest。若重复 Scheduler 实例启动，DB 唯一约束/锁确保单 occurrence。

misfire policy: coalesce（轮询、清理、备份等合并为最近一次，审计跳过数量）；bounded_backfill（日报周报自动回补最近7天候选，超过范围标记 missed 并支持用户补跑，不能无限补齐多年报告）。停机跨过23:00的日报仍以原计划时点及明确的 cutoff 生成，迟到/事后发现证据在补充版本标注，不能伪装当时已知。自然日 `[00:00,next 00:00)` / 自然周 `[Mon 00:00,next Mon 00:00)`，初版截至 scheduled_for 23:00；之后23点至24点内容通过补充版本纳入，不算下一日报的新观点。报告 key 含 kind/scope/period/timezone，重跑不创建重复逻辑报告；已有人工版不自动覆盖。预算不足期间 occurrence 已登记，task WAITING_BUDGET，恢复后按截止版本及可用证据执行，不把生成时间当内容发表时间。

恢复顺序：DB readiness + migration check -> 检查 event epoch/水位 -> 清理 staging/孤儿文件、检查 FFmpeg -> 失效 lease/fence -> 对账 submitted/unknown paid calls -> 重新检查媒体 holds、预算与授权 -> outbox 和 QUEUED 任务修复 -> occurrence misfire -> 正常监控。备份 restore 需显式 maintenance barrier，停止新录制/外部请求、等待或 fence 所有写入者，在隔离 DB/目录恢复验证，再切换；旋转 SSE epoch 与会话，重建队列，不能直接恢复旧活跃 lease 并重复请求。现有恢复目标仍需实测。
