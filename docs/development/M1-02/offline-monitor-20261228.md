# M1-02 双平台监控与恢复离线复验

2026-12-28，基于 `1df8a81c`。本轮验证 AT-054、AT-055，覆盖 AT-056、AT-058 的部分边界。沿用 [ADR-059](../../adr/ADR-059.md) 和 [ADR-149](../../adr/ADR-149.md) 的等待与复核要求。开发侧 Token 额度不可见。只运行模拟平台、隔离 PG17 和合成媒体，未发起真实识别或付费。

## 发现与修复

[轮询写入](../../../backend/src/finintel/collection/live_poll.py)原先仅当新旧原因均为 LIMITED 时才合并期限。状态查询和预取交错返回会出现两个问题。较晚收到的旧请求限频指令被直接丢弃，或后写入的本人验证清掉已承诺的等待时间。反过来，取流再报限频还可能覆盖验证暂停。

沿用原来的账号事务和 [平台冷却查询](../../../backend/src/finintel/collection/monitor_limits.py)。普通限频仍读原字段。只有需要同时保留其他观测时，在原游标 JSON 内记录 UTC 期限 `limited_until`。迟到、停用或换绑后的限频只延长等待，保留当前观测和验证。没有明确等待时间时沿用有界抖动退避。短指令不能提前解除长指令。巡检可同时提示验证与限频，期限结束后仍提示验证。

同因排查覆盖调度、排队后复核、EOF 复查、预取、重连、取流和业务巡检。已有守卫共用平台查询，无需增加调度器、依赖或迁移。巡检仍以纳入监控的账号为范围。旧程序无法解析重叠期限，回退前须等待相关冷却结束，并按录制保护分服务执行。离线复验后已[单独发布巡检与录制器](../M1-14.md#保录与续接修复上线)，待实播验证。

## 复验

- 修复前 `bash scripts/test_m1_pipeline.sh --monitor-check` 退出 1，原有场景含新进程复核 4 项通过，两种先后顺序在两个平台各失败一次。修复后通过下述联测重跑。
- `bash scripts/test_m1_pipeline.sh --live-recovery` 中的[采集角色测试](../../../backend/tests/integration/test_collector_credentials.py)在 PG 17.12 上分两组通过 8 项和 13 项。模拟时钟验证同平台新进程在第 89 秒仍拒绝，第 90 秒放行，另一平台可用。作品端只注入游标与查询候选。两平台慢轮询在连续离线第 119 秒未关场，随后 UNKNOWN 清空计时，再从首次离线起累计满 120 秒，只产生一个结束事件。另保留未中断的对照。
- 在 backend 运行 `.venv/bin/python -m pytest -q --tb=short tests/test_{auto_capture,media_cooldown,notice_live,identity_recovery,runtime_polling,platform_read_timeouts}.py`。首轮 297 通过，巡检夹具缺身份、沙箱禁止临时套接字各失败一项。明确模拟有效身份并允许临时套接字后 299 项通过，退出 0。
- 首轮完整 `bash scripts/test_m1_pipeline.sh --live-recovery` 前两组通过，第三组 163 项通过、4 项失败，退出 1。1 项迟到音频缺口断言与现行重排规则不符，3 项时间轴和总结被明确限流后无法重试。沿调用链查到 ASR 同因，见[拒绝与重发](../M1-03/retry-evidence-20261228.md)。定向修复复测 22 项通过，含同清单音频确认与视频中断恢复并发、关场后 7+1 片录像更正并保留原事件。修复后完整重跑分别通过 8、13、167 项，退出 0。

## 集成复验

独立分支 `1221328c`、`d1b1fbb2`、`f0db30fd` 对应监控、[短时积压](../M1-14.md#12-月-28-日晚短时过载与停止流入)及调用拒绝处理。合并主线 `7d408704` 后于 `e0cdaa61` 复查巡检、录像恢复和改动入口。临时 PG 专项前从本机主线运行 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service collector`，检查时均无受保护对象。未切换任何服务。以下均退出 0，各轮有重叠，不累计。

- 21:29:56 门禁复查后，沿用 `scripts/test_m1_pipeline.sh` 建立隔离 PG17，在 backend 执行 `python -m pytest -v -m integration --tb=short tests/integration/test_{recording_reconcile,recording_tail}.py`，16 项通过。包括关场后独立录像恢复、在播让行和SQL 语句超时回滚。
- 在 backend 执行 `.venv/bin/python -m pytest -q --tb=short tests/test_{auto_capture,media_cooldown,notice_live,identity_recovery,runtime_polling,platform_read_timeouts,analysis_resend,transcription_resend,transcription_asr_prior,transcription_asr_legacy,worker_charge_resume,worker_charge_resume_gaps,worker_charge_resume_stages,runtime_contracts,live_reconcile,summary_stage_recovery,live_empty_asr_diagnostics,closed_flv_retry,recording_read}.py`，650 项通过，有 1 条 Starlette 测试客户端依赖弃用警告。
- `backend/.venv/bin/python -m pytest -q --tb=short scripts/test_task_context.py scripts/test_worker_resume_entry.py` 61 项通过。16 个改动 Python 文件通过 Ruff、格式与 mypy，`bash -n scripts/test_m1_pipeline.sh` 和 `git diff --check` 通过。

## 剩余条件

[六场基线](session-baseline-20261228.md)仍缺独立应录清单，不能计算漏录率。等待授权的自然样本复查守卫、真实开播和取流、连续两场、断流、接管、关场与回放。五路、72 小时、业务卷硬配额和作品联合调度未验。两场已退役样本不补登。按[交付计划](../delivery-plan.md)转 M1-14 隔离验证。
