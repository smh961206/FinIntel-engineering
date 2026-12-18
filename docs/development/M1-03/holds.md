# M1-03 · 终态 ASR 媒体保护对账

2026-12-17，离线 Fake 范围。遵循 [BR-09、AT-004](../../product/PRD.md)、[任务运行时](../../architecture/task-runtime.md)与[媒体释放协议](../../architecture/database/design.md)。工作流变更仍按 [ADR-054](../../adr/ADR-054.md) 等待审核。

## 释放条件

正常发布仍由[持久 ASR](persistence.md)在结果事务中释放自身保护。[对账扫描](../../../backend/src/finintel/transcription/holds.py)处理遗留保护，例如原任务已取消，另一等价任务完成同一分片。扫描只更新该任务的 `reason=asr` 记录的 `released_at`。不改变任务状态，不派发识别，不修改其他保护，不删除媒体。

- 仅检查 SUCCESS、FAILED、CANCELLED。预算等待、授权等待、等待重试、部分完成和处理中保留保护。取消或失败本身不足以释放，尚无有效原稿的核心分析仍需媒体。
- 全部尝试须已正常结束。运行中、失联、未证明停止的执行、未结算预留、已结算但缺少 reported 或 reconciled 账本的预留和未知调用保留保护。沿用 TaskRuntime 的费用对账判断，额外保留 UNKNOWN_EXTERNAL 运行，直至调用状态明确。
- 从同一内容、音频、分片序号和区间的原始识别记录反查版本、锚点、Fake 运行、成功尝试、成功任务及已结算账本。要求识别配置和完整输入一致。仅文件哈希相同或只有费用回执均不释放。
- PostgreSQL 按保护记录 UUID 翻页，默认每页 32 条。短事务锁定任务和保护，跳过在锁行，末页后重新从头扫描。重复执行不改写已释放时间。事务内不执行外部调用。

## 验证与回退

在 backend 下执行。静态检查对象为 `src/finintel/transcription/holds.py`、`tests/integration/test_asr_holds.py`。

- `.venv/bin/ruff format --check`、`.venv/bin/ruff check`、`.venv/bin/mypy` 均退出 0。
- `.venv/bin/pytest -q tests/test_transcription*.py tests/test_correction_inputs.py --tb=short` 退出 0，14 项既有回归通过。新增数据库路径由[临时 PG17 集成测试](../../../backend/tests/integration/test_asr_holds.py)验证，结果见[并行记录](../M1-parallel.md)。

无新增迁移。回退先停止扫描，再撤回调用方及模块。已释放记录保留，清理媒体前复核在途任务和共享保护。未接入真实供应商、未执行文件清理、长期积压压力测试或多进程故障演练。
