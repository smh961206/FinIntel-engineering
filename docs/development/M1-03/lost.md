# M1-03 · 租约丢失后的 ASR 恢复

2026-12-17。依据 BR-09、AT-004、[任务运行时 T5/T6](../../architecture/task-runtime.md) 和 [ADR-054 提案](../../adr/ADR-054.md)。范围限本地合成音频和 Fake 识别。

## 执行与费用边界

[恢复扫描](../../../backend/src/finintel/runtime/recovery.py)按数据库时钟确认租约到期，持有任务及尝试行锁时检查[原识别与费用预留](../../../backend/src/finintel/transcription/lost.py)。检查运行归属、配置、模拟标志、代次和提交记录。旧尝试转为 LOST 并保留 fence。过期执行者不能续租、登记新请求或晋升结果。[处理器](../../../backend/src/finintel/transcription/persistence.py)创建运行前检查权限，预算提交后、发送前复核心跳，结束时仅更新仍在执行的运行。

| 丢失位置 | 处置 |
| --- | --- |
| 已认领但没有提交意图、运行或费用预留 | 进入安全重试，由调度器按新代次派发 |
| 已预留但预算记录仍为 reserved | 持锁撤回日、月预留，旧尝试不能再提交，允许安全重试 |
| 已提交但响应未知 | submitted 转 unknown，保留费用和媒体保护。按[单次重发规则](reschedule.md)独立对账后还须明确批准，复核最新 LOST 尝试 ID、fence、账本、文件与保护 |
| 已结算但未发布 | 保留账本及媒体，不自动重发，不将已知费用改为未知。后续需要结果检查点或人工核验 |

无效归属、相互矛盾或多条运行记录按未知处理。暂停或取消保留原控制语义。单次重发入口只接受符合凭据的 RETRY_WAITING 尝试，取消任务不能通过此入口恢复。尚未接真实供应商、响应检查点、实际进程杀死和费用核查界面。

## 验证与回退

- 在 backend 下运行 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy`，范围为 src/finintel/transcription 下 lost.py、reschedule.py、persistence.py 以及 src/finintel/runtime/recovery.py 和 tests/integration/test_asr_lost.py，均退出 0。
- 在 backend 下运行 `.venv/bin/pytest -q tests/test_reschedule_inputs.py tests/test_transcription.py --tb=short`，12 项通过，退出 0。
- [临时 PG17 测试](../../../backend/tests/integration/test_asr_lost.py)手动构造丢失时点并缩短租约，验证并发扫描、过期心跳、费用状态、旧消息与新 fence。完整验证命令和最终结果见[并行开发记录](../M1-parallel.md)。

未新增迁移和 API。回退前暂停扫描与派发，核对尚未执行的批准和费用预留，保留历史运行、账本和保护，再同步回退扫描器及识别处理器。
