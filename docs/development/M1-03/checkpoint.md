# M1-03 · 已结算识别响应的恢复

2026-12-17。依据 [T5/T6](../../architecture/task-runtime.md)、BR-09、AT-004、[ADR-054 提案](../../adr/ADR-054.md)。仅限合成音频和 Fake 识别。扩展[租约失联流程](lost.md)中已结算且尚未发布的分支。

## 保存与核验

1. [识别处理器](../../../backend/src/finintel/transcription/persistence.py)拿到可结算的响应后，在持有任务锁并确认当前尝试、租约、代次和 fence 有效的短事务里，向任务结果清单写入 asr_response_v1。包括模拟原始响应、任务与尝试 ID、AgentRun、代次、fence 和完整输入摘要。暂存不产生可用稿件。
2. 结算时将该检查点的规范化 SHA-256 与费用和用量一并写入不可变账本。无有效权限时不写暂存，已发生费用仍沿用独立结算流程。暂存到结算之间发生故障时，不能仅凭暂存数据恢复或再次发送。
3. [核验器](../../../backend/src/finintel/transcription/checkpoint.py)从任务所有尝试反查 reported 费用，要求唯一账本、已结算预留、相同运行归属、模拟配置、请求 ID、用量、金额、币种和实际采样时长。重新计算摘要，拒绝旧格式缺少检查点、内容被改动或输入变化的情况。
4. 核验通过的 LOST 尝试由调度器派生新代次。新尝试复核保护与权属，直接走本地发布事务，不新增运行、预算预留或供应商请求。即使重放尝试再次失联，仍从原始结算记录核验。提交前再次比对响应、账本和当前输入，检查原稿不存在。发布成功后原始版本记录完整响应和原始 AgentRun，结果清单保留 replayed、费用和版本引用，清除暂存，媒体保护随事务释放。

## 验证与限制

- backend 下对 src/finintel/transcription 内的 checkpoint、persistence、lost、reschedule、holds 和 tests/integration/test_asr_checkpoint.py 运行 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy`，六个文件退出 0。
- backend 下 `.venv/bin/pytest -q tests/test_transcription.py tests/test_reschedule_inputs.py tests/test_correction_inputs.py --tb=short` 退出 0，14 项通过。
- [临时 PG 测试](../../../backend/tests/integration/test_asr_checkpoint.py)覆盖已结算后重复失联、检查点被修改或丢失。整批结果见[并行记录](../M1-parallel.md)。

本轮仅恢复租约丢失场景。明确失败的终态任务、缺少核验依据的历史账本、暂存后结算前失联、真实供应商的响应恢复仍需人工核查。未新增迁移和 API。回退前先停止调度并核对已有暂存和重放任务，不能用缺少本次核验逻辑的旧 Worker 领取这些任务。保留媒体保护、原始版本和账本。
