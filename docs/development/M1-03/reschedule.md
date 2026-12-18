# M1-03 · 未知费用对账后单次重发

2026-12-17，仅限离线 Fake 样本。沿用 [BR-09、AT-004](../../product/PRD.md)、[任务运行时](../../architecture/task-runtime.md)、[媒体保护](holds.md) 和 [ADR-054 提案](../../adr/ADR-054.md)。正式工作流仍待审核。

## 调用约束

1. 发生调用结果未知时保留原始尝试、费用预留和媒体保护。能恢复响应时应优先恢复结果。没有可信费用证据时保持等待。
2. 使用独立的 `BudgetService.reconcile_unknown` 核实费用。账本写入后仍须显式批准本次重发。离线宿主确认原响应无法恢复并接受重新计费后，向[专用入口](../../../backend/src/finintel/transcription/reschedule.py)传入当前任务 ID、revision、账本 ID、媒体根目录、Fake 注册表及 `approve_resend=True`。
3. 事务外按内容地址核对 WAV 实物、大小和 SHA-256。短事务内锁任务和最新失败尝试，核验代次、fence、配置、输入、Fake 运行、已结算预留及本次 reconciled 账本。复核媒体归属、ASR 保护及尚无原始识别。过期、已完成、暂停或其他状态拒绝。
4. 沿用原任务，提高修订号和派发代次，保存一次性账本引用，同时写入 Outbox 和带有 `asr_resend_confirmed` 原因的任务事件。领取后清除一次性批准。新尝试独立预算预留和结算，发布成功才释放原保护。历史账本和原尝试保留。

支持明确失败并标记 unknown 的 RETRY_WAITING 尝试，以及符合[丢失恢复规则](lost.md)的 LOST 尝试。未处理真实供应商对账、结果检查点恢复或人工操作界面。需保持受控卷不可替换。未新增数据库迁移或 API。回退前先停止派发，核对已批准未执行的任务和待对账预留，再同步回退专用入口与通用门禁，保留保护、账本和历史事件。

## 验证

在 backend 下，对 `src/finintel/transcription/{reschedule,persistence}.py` 及 `tests/{test_reschedule_inputs,integration/test_asr_reschedule}.py` 执行 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy`，均退出 0。`.venv/bin/pytest -q tests/test_transcription.py tests/test_reschedule_inputs.py --tb=short` 退出 0，12 项通过。

[临时 PG 测试](../../../backend/tests/integration/test_asr_reschedule.py)覆盖未对账、错误凭据、拒绝重发、通用重试与暂停、过期版本、损坏媒体、并发批准、旧消息和发布后的历史账本。统一联调命令与结果见[并行记录](../M1-parallel.md)。
