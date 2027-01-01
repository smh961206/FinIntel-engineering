# M1-14 交接故障回归

2026-12-31，任务 `M1-14-FAULT`，home-dev 基线 `569242b6`。依据 [ADR-315](../../adr/ADR-315.md) 核对 [M1-14 现有证据](../M1-14.md#集成范围)。本次只补[独立单测](../../../backend/tests/test_m114_handoff_faults.py)，不改运行组件、共享台账或业务规则。

## 已有覆盖与本次补充

| 原有证据 | 新增故障窗口 | 判定条件 |
| --- | --- | --- |
| [正常排空](../../../backend/tests/test_worker_control.py)和[本地发布回滚](../../../backend/tests/integration/test_worker_terminal_fence.py) | AT-012、FLOW-03。主题分析、语义分段、校对在本地发布退避时收到排空请求，各测保有租约和失租 | 停止接单，等待旧消费者返回。有效租约允许用同一结果重试发布，失租后拒绝再次进入发布事务。两种情况下业务处理器都只执行一次 |
| [历史预留](../../../backend/tests/test_transcription_asr_prior.py)和[丢派发恢复](../../../backend/tests/test_worker_dispatch_recovery.py) | AT-004、FLOW-02/06。较新尝试已有核账凭据，旧尝试仍有 reserved、submitted 或 unknown。分别走 ASR 直接调用和总结工具预留 | 其他任务的未决费用不阻断本任务的核账检查。旧代投递过期，当前代重复投递均不得建新尝试、改账或清掉恢复标记 |
| [单笔结算封存](../../../backend/tests/integration/test_worker_terminal_fence.py)和[跨页续接](../../../backend/tests/test_worker_charge_resume_stages.py) | FLOW-03/06、NFR-06 的任务恢复部分。首轮截断后核对修复轮，两笔回执倒序返回 | 旧预留未决、编号重复、末轮仍截断、核账后租约过期或出现更新代次，均保留在途标记并回滚。凭据完整且租约有效才封存。恢复两次都从第二页继续，第一页不再请求模型 |

## 执行记录

18:00 队号 342 在原 unit 队列运行。入队前、队内及 pytest 起跑前 HS-13 受限副本均返回 allow，共享锁空闲，无部署及完整 CI 占用。执行 `python -B -m pytest -q -p no:cacheprovider --tb=short backend/tests/test_m114_handoff_faults.py`，18 项通过，0 跳过，2.28 秒，退出 0。Ruff 格式检查通过，静态检查发现 1 项 ASYNC240、6 项 PT018。已将配置加载移出协程，拆分复合断言。

隔离复验逐步补齐运行环境。队号 346 在网络检查时缺少 awk，未运行单测。348 缺少配置，18 项初始化失败。350、352 分别缺少模板和输出契约，均为 12 项通过、6 项初始化失败。以上均不计入通过数。

2026-12-31 北京时间 18:58:14.603 至 18:58:17.263，队号 355 使用原 unit 队列，在 HS-13 放行后以只读方式挂载 14 份配置、30 份提示词和 36 份契约。隔离环境仅有回环网络，限 1 核、512 MiB。对修订版执行 Ruff check 和 format --check，均通过。执行 `python -B -m pytest -q -p no:cacheprovider --tb=short tests/test_m114_handoff_faults.py`，排空、跨尝试费用、断点三组各 6 项，合计 18 项通过、0 跳过，耗时 2.28 秒，退出 0。测试文件 SHA-256 为 `4a4af602ebfc5355cfa82ec15833449b7053b03b6b8899cf5a01559dd94cdd32`。仅记录本线，候选快照和合并树以 `coord.py evidence M1-14-FAULT` 及 `coord.py queue M1-14-FAULT` 为准。

`current heavy` 仅读取门禁结论。单测使用事件控制的进程内消费者、内存 SQLite 查询、模拟会话和合成回执。未运行 PG17、容器、真实 Worker 或模型，未使用生产或共享 TEST。合成回执中的付费字段仅用于构造校验输入，无供应商调用和费用。开发侧 Token 用量不可见。

保留真实任务交接、录制中自然中断、长时间流入与退避、逐笔供应商账单、实际回退等待验项。空闲交接不能证明在途续接。无迁移或运行时回退动作，撤销本次变更只涉及上述单测和本记录。
