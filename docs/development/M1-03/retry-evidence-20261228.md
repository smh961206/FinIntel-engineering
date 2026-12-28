# 2026-12-28 直播调用被拒、费用未知和人工重发

M1-06 调用准入与费用保护、M1-03 故障续接，关联 M1-14、M1-04 和 M1-07。AT-004、FLOW-03、FLOW-06、DB-09 部分离线证据。沿用 [ADR-241](../../adr/ADR-241.md)、[ADR-249](../../adr/ADR-249.md)、[ADR-315](../../adr/ADR-315.md)。开发侧 Token 不可见，无正式供应商调用、真实凭据、账单写入或服务切换。

## 复现和修复

1. 首轮完整录制恢复回归在时间轴和两种总结截断场景触发 `InvalidTaskTransition`。临时库逐笔核实，初次模拟 429 已明确拒绝，失败记录为 `retryable=true`、`not_sent`，但任务为 FAILED。ASR 的模拟限流也复现。原因为 [fail_attempt](../../../backend/src/finintel/runtime/service.py) 判定能否重试时仍读到外呼前的 submitted 标记，把已释放预留当成未知外部结果。
2. 仅在本次处理明确可重试、确认未发送、无分步工作流，且同一尝试的直接请求唯一、运行已可重试失败、预留已释放、无账本、历史无未决或已结算预留时更新该标记。后续仍检查全任务核账、原有次数与退避。真实失联、未知、已结算、多个预留、工具调用和分步断点不走此路径。没有对历史失败任务补投或更改账本。
3. 交叉检查 ASR、校对、分段、时间轴的人工重发。原 ASR、校对与分段检查把证据转为文本后只去掉普通空格，制表换行、全角空格、数字和数组均可被误当有效核对依据。复用时间轴已有的 JSON 字符串及非空白检查，统一到[重发许可](../../../backend/src/finintel/transcription/resend.py)。同任务、同账本、操作者和单次授权要求保留。仅有核账记录不放行。
4. 逐字稿的迟到缺口用例沿用旧的空值断言。核对 [ADR-308](../../adr/ADR-308.md) 和 `177ee628`、`bd7adeac` 的现行读取规则，保留原版本和原账单，跨缺口旧断点失效。用例改验左片在第 7 字同时收句收段、来源为确定性重建、右片保留、无新任务或重复收费。未修改排版逻辑。

## 回归证据

- 修复前，临时 PG17 单跑时间轴及两种截断均失败，3 个缺口场景通过。另跑 ASR 持久化和人工许可，限流场景失败、5 项通过。SQLite 模拟人工依据 4 项失败、4 项通过。均保留原失败场景。
- 修复后，复用 `scripts/test_m1_pipeline.sh` 新建独立 PG17 的初始化及应用角色，定向复测 22 项通过，退出 0。包含 6 个时间轴、截断和缺口场景，ASR 持久化 5 项及人工许可，授权等待 3 项，并发录像恢复与关场补登记 7 项。
- `bash scripts/test_m1_pipeline.sh --worker-resume` 新临时 PG 17.12，45 项通过，0 跳过，退出 0。核对租约、派发代次、断点、分章、未知费用和并发人工核准。ASR 到期测试只注入该任务候选和可用时刻，保留数据库锁和真实核账逻辑。限流先释放且无账本，到期仅入队一次，旧代拒写，新代一份逐字稿、一笔模拟结算并释放媒体保护。未知响应无账本，保留媒体、原派发代次和待核预留。
- `backend/.venv/bin/python -m pytest -q --tb=short scripts/test_worker_resume_entry.py` 49 项通过，退出 0。新增限流、未知、人工依据及并发核准逐名校验，入口缺项也失败。
- 在 backend 执行 `.venv/bin/python -m pytest -q --tb=short tests/test_{analysis_resend,transcription_resend,transcription_asr_prior,transcription_asr_legacy,worker_charge_resume,worker_charge_resume_gaps,worker_charge_resume_stages,runtime_contracts,live_reconcile,summary_stage_recovery,live_empty_asr_diagnostics}.py`。首轮暴露 SQLite 夹具缺少工具调用关联，补齐直接和工具两种来源后 256 项通过。增加预留缺失、未知、重复、工具和账本冲突反例后，`tests/test_analysis_resend.py` 独立复测 34 项通过，退出 0。不同轮次不相加。
- 另用同一临时库初始化方式运行 `tests/integration/test_{managed_service_runtime,asr_evidence,asr_review,asr_holds,failed_asr_recovery}.py`，6 项通过，退出 0。合成凭据覆盖共享轮换、在途配置延后、旧凭据与旧配置分别拒绝、回退后加载。另验错场检查点、重发证据、人工核查、保护和失败恢复。
- `bash scripts/test_m1_pipeline.sh --system-budget` 首次退出 1，任务摘要断言仍使用旧的 5 个字段。补齐现行 15 个计数，确认没有费用预留的未知任务只计入其他待核。独立 PG 复跑 1 项通过，退出 0。
- 改动文件的 Ruff、格式、mypy 和脚本语法检查通过。均复用现有 PG、SQLAlchemy、Fake 与 HTTP 替身，不新增依赖。

## 发布边界

离线复验后已完成[本机三台 Worker 常规排空和切换](../M1-14.md#保录与续接修复上线)。发布窗口内无新调用任务，未验证真实限流重试。

无迁移或模型、提示词、供应商配置变化。发布与回退均需逐实例排空并复查在途费用。旧版本可能再次误判明确拒绝或接受不合格的核对依据。自然实播的自动续接、真实账单、授权轮换及人工核准仍待验。没有真实执行的授权时不运行。

## 与任务中心合并复验

合入 `0bae7c11` 后的独立分支 `a555977c` 保留任务中心的统计改动和本轮重试条件。核对临时组合副本与合并后的 669 个受版本管理的后端文件，内容相同。21:31:33 主线复查录制保护，无受保护对象。以下均退出 0。

- 在 backend 运行 `.venv/bin/python -m pytest -q --tb=short tests/test_{task_filters,analysis_resend,runtime_contracts}.py`，47 项通过。16 个改动 Python 文件 Ruff、格式和 mypy 通过。
- 沿用上述临时 PG17 隔离入口，在组合副本 backend 执行 `python -m pytest -v -m integration --tb=short tests/integration/test_{task_delivery_pg,external_service_admin,asr_persistence}.py`，9 项通过。涵盖两平台历史交付、账单摘要、预算等待、限流、新旧代次及发送后未知。
