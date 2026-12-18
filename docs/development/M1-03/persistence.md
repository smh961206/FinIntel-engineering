# M1-03 · 封存音频与持久 ASR 任务

2026-12-17，进行中。依据 ARCH-21/22/57、ADR-013、ADR-044、ADR-045 和 [任务运行时](../../architecture/task-runtime.md)。保留 AT-004、DB-05、CAP-05、AI-02、FLOW-04、UI-008 正式验收。本批以临时 PG17 记录业务状态，识别响应、用量与费用均为本地 Fake。

## 事务与失败边界

- [enqueue_asr 与 ASRHandler](../../../backend/src/finintel/transcription/persistence.py) 接收已登记的 WAV 媒体引用，核对内容、录制批次、音轨、序号、区间、字节数和摘要。录制批次内 audio.seq 从零开始，上游须另传本场连续 sequence_no。任务按输入、配置与分片身份幂等，交由 TaskRuntime 同事务创建 Task、媒体 hold、派发 Outbox 和事件。媒体登记先于任务入队，进程在其间中止时仍须由上游按已登记媒体补投。
- 只注册离线 Fake 识别。任务输入无路径、音频内容和凭证。预检失败明确未发送，未知价格或预算不足进入 WAITING_BUDGET，保留媒体。预留关联 AgentRun、TaskAttempt，以便从业务任务追踪费用。确定未发送的限流释放预留、进入等待重试。发送后不确定标记 unknown，保留预留且等待对账。供应商调用不持有数据库事务。
- 已报告费用先由 BudgetService 单独记账，即使后续发布失败也保留回执。TaskRuntime 在完成事务内检查 fence、控制、租约，发布回调重新检查媒体、任务和原始稿冲突。原始文档、不可变版本、分片、SEGMENT 锚点、逐字稿事件、任务成功与媒体 hold 释放同事务落库。发布后再次校验执行权。拒绝覆盖已识别音频及已有场次序号，通用重跑入口不负责原始稿换版。
- 本批尚未实现真实音频供应商调用、PG 多进程配额、历史版本重跑、PT-001/002 自动校对或失败终止后的媒体释放策略。进程在提交、结算、发布之间崩溃时仍须按账本及任务状态对账，不能自动再次扣费。当前生产授权与数据库结构不变。回退前暂停该类任务派发，核对在途预留及 hold，再同步回退处理器、注册和调用方。保留已有业务记录。

## 验证

在 backend 下执行。数据库测试需 M004_APP_ASYNC_DSN 指向临时 PG17。[集成测试](../../../backend/tests/integration/test_asr_persistence.py)直接执行 TaskWorker，验证派发 Outbox 记录，不覆盖队列消费者进程。

| 命令 | 结果 |
| --- | --- |
| `.venv/bin/ruff check src/finintel/transcription/persistence.py tests/integration/test_asr_persistence.py` | 退出 0 |
| `.venv/bin/mypy src/finintel/transcription/persistence.py tests/integration/test_asr_persistence.py` | 退出 0 |
| `.venv/bin/pytest -q tests/test_transcription*.py` | 退出 0，12 项通过，含本地 FFmpeg 尾片 |
| 仓库根目录 `bash scripts/test_m1_pipeline.sh` | 联调负责人实测退出 0，临时 PG 17.12 共 7 项通过，其中 ASR 5 项。覆盖幂等及成功发布、预算不足、限流、未知费用和过期 fence 拒绝 |
