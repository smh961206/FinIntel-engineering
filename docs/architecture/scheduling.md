# 调度与恢复

## 当前进程职责

- Collector 的[直播轮询](../../backend/src/finintel/collection/live_poll.py)按平台账号隔离，基础周期 5 秒。同账号检查串行，单次检查可并行验证独立官方接口。异常会退避，周期不能当成开播时延承诺。抖音长期房间优先与 UID 发现详见[绑定规格](live-room-binding-v2.md)。
- [Scheduler](../../backend/src/finintel/runtime/scheduler.py)释放等待任务并派发 Outbox，数据库通知负责唤醒，空闲轮询最多退避到 5 秒。已登记的直播媒体清理按通知或 30 秒补扫，仍须复核释放条件。[站内巡检](../../backend/src/finintel/notice_inspection.py)由同一服务另起协程。
- [进程入口](../../backend/src/finintel/entrypoints/scheduler.py)还启动[下播核验](../../backend/src/finintel/recording/closeout_patrol.py)和[关场封装](../../backend/src/finintel/recording/envelope_store.py)。前者每 30 秒最多只读核对一场，后者每轮最多处理一次录制，有游标时等待 30 秒，无游标时等待 120 秒。两者遇到录制保护均让行。
- [主 Worker](../../backend/src/finintel/live_maintenance.py)在已授权的长期模式下分阶段扫描、接续和补偿。两个批处理 Worker 只消费批分析队列。
- [启动恢复](../../backend/src/finintel/entrypoints/recover.py)核对数据库、执行权和投递。尚未启用的周期报告、预测及备份计划不能据候选表推断已经定时运行。

## 调度契约与规划参数

`config/runtime/schedules.yaml` 为候选配置。业务 Scheduler 为 occurrence 真相源，Procrastinate periodic API 只可作为唤醒/辅助，不允许两个独立调度器各自生成日报。所有时间 UTC 存储，业务时区 Asia/Shanghai。使用 timezone-aware datetime + IANA zoneinfo，cron 解释器版本在 POC 锁定；cron 日周语义、DST 如允许用户改时区必须测试。interval 用上次 scheduled_for 推进，不用 task 完成时间形成漂移。

| 类型 | 默认 | 恢复策略 |
|---|---|---|
| 直播轮询 | 30s（早期候选，现行见上） | 合并错过轮询，立即查当前状态，不伪造历史 |
| 作品轮询 | 5min | 合并轮询，持久游标/分页重叠补偿，不推进失败游标 |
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

## 规划中的 Occurrence 事务

Scheduler 用行锁 `schedules` / `FOR UPDATE SKIP LOCKED` claim due rows，计算明确 UTC scheduled_for，插入 `(schedule_id, scheduled_for)` 唯一 occurrence、生成对应 task/outbox、推进 next_run_at，同事务提交。对于 per-account 轮询，用 monitor_cursors.next_poll_at 按平台/账号错峰，唯一 task key 防重；禁止 cron 中执行外部请求和长时间持锁。调度配置修改对未来有效，已有 occurrence 的 timezone/配置快照冻结在 task.input_manifest。若重复 Scheduler 实例启动，DB 唯一约束/锁确保单 occurrence。

misfire policy: coalesce（轮询、清理、备份等合并为最近一次，审计跳过数量）；bounded_backfill（日报周报自动回补最近7天候选，超过范围标记 missed 并支持用户补跑，不能无限补齐多年报告）。停机跨过23:00的日报仍以原计划时点及明确的 cutoff 生成，迟到/事后发现证据在补充版本标注，不能伪装当时已知。自然日 `[00:00,next 00:00)` / 自然周 `[Mon 00:00,next Mon 00:00)`，初版截至 scheduled_for 23:00；之后23点至24点内容通过补充版本纳入，不算下一日报的新观点。报告 key 含 kind/scope/period/timezone，重跑不创建重复逻辑报告；已有人工版不自动覆盖。预算不足期间 occurrence 已登记，task WAITING_BUDGET，恢复后按截止版本及可用证据执行，不把生成时间当内容发表时间。

恢复顺序：DB readiness + migration check -> 检查 event epoch/水位 -> 清理 staging/孤儿文件、检查 FFmpeg -> 失效 lease/fence -> 对账 submitted/unknown paid calls -> 重新检查媒体 holds、预算与授权 -> outbox 和 QUEUED 任务修复 -> occurrence misfire -> 正常监控。备份 restore 需显式 maintenance barrier，停止新录制/外部请求、等待或 fence 所有写入者，在隔离 DB/目录恢复验证，再切换；旋转 SSE epoch 与会话，重建队列，不能直接恢复旧活跃 lease 并重复请求。现有恢复目标仍需实测。
