# M1-03 · 离线 ASR 异常核查清单

2026-12-17。依据 [BR-09、AT-004](../../product/PRD.md)、[任务运行时](../../architecture/task-runtime.md)、[ADR-054 提案](../../adr/ADR-054.md)和[已结算响应恢复](checkpoint.md)。本轮仅支持本地 Fake 识别。

## 命令

在 backend 目录配置本地测试库 FININTEL_DATABASE_URL，运行 `.venv/bin/python -m finintel.entrypoints.review_asr --limit 32`。若 next_cursor 非空，下一次追加 `--after 上页游标`。退出码 0 表示本页无提示，1 表示本页有核查项，2 表示参数或数据库读取错误。命令不改变任务状态，也不会触发重发。

## 范围与判读

[只读入口](../../../backend/src/finintel/transcription/review.py)为 `await review_asr(database, after=None, limit=32)`。每页独立使用 PostgreSQL REPEATABLE READ、READ ONLY 事务，按任务 UUID 严格向后翻页。每页检查 1 至 100 个符合签名和处理器要求的 Fake ASR 任务。仅返回有提示的任务 ID、状态、固定分类码以及下一页游标。即使当前页为空也应检查 next_cursor。跨页可能发生状态变化，复核最新结果时应从头重新扫描。

| 分类 | 含义 |
| --- | --- |
| UNKNOWN_COST、RESEND_REVIEW | 费用待核实或已有对账证据仍需检查重发资格，不能自动重发 |
| CHECKPOINT_UNSETTLED、CHECKPOINT_MISSING、CHECKPOINT_INVALID | 有暂存但缺少 reported 账本、已有账本但无暂存、内容或归属不符 |
| REPLAY_READY、REPLAY_BLOCKED | LOST 后的本地发布候选，或现有条件阻止重放。最终以新尝试的事务复核为准 |
| HOLD_MISSING、HOLD_RETAINED、TERMINAL_HOLD | 未完成任务缺保护、成功仍有保护、其他终态仍持有保护。最后一种可能是正常保留 |
| MEDIA_MISMATCH、INPUT_INVALID | 媒体数据库登记冲突或输入格式与归属异常 |
| LEASE_EXPIRED、CONTROLLED、BUDGET_WAIT、RETRY_WAIT | 执行租约失效或缺失、干预控制、等待预算、其他待重试 |

仅核对数据库，不读取音频文件，不输出转写原文、路径、凭证、供应商请求或原始错误。运行中仅检查保护、输入和租约等，不将正常提交误判为未知费用。已排队的任务由实际领取路径复核代次和检查点。无异常行不能证明可播放、可重发或已完成。核查复用[检查点纯校验](../../../backend/src/finintel/transcription/checkpoint.py)，不持有写锁、不改变 AgentRun、账本或保护，不唤醒任务。

## 验证与限制

- backend 目录执行 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy`，范围为 src/finintel/transcription/{checkpoint,review}.py 和 tests/integration/test_asr_review.py。
- backend 下 `.venv/bin/pytest -q tests/test_transcription.py tests/test_reschedule_inputs.py tests/test_correction_inputs.py --tb=short` 退出 0，14 项回归通过。
- [临时 PG 测试](../../../backend/tests/integration/test_asr_review.py)检查分页、未知费用、可恢复、篡改与缺少检查点、媒体保护缺失和任务清单不变。命令及实际结果见[并行记录](../M1-parallel.md)。

未压测大量任务或接入真实供应商。未新增迁移或公开 API。回退时撤下命令和核查入口，保留已有恢复机制与账本。
