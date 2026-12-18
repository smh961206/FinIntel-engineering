# M1-04 · 合成直播下播后的部分报告调度

2026-12-17。沿用 [AT-005](../../product/PRD.md)、[下播等待窗口](../../architecture/task-runtime.md)、[覆盖率统计](coverage.md)、[部分报告](partial-report.md) 和 [ADR-054 提案](../../adr/ADR-054.md)。本轮限离线 Fake Worker。

## 触发与重复扫描

[维护循环](../../../backend/src/finintel/live_maintenance.py)独立运行[分页扫描器](../../../backend/src/finintel/timeline/schedule.py)。按场次 UUID 升序每页至多 8 场，末页后重新从头查找迟到分片、新校对版本和缺口。游标只控制轮询顺序，进程重启后可重新扫描。单场失败仅记录场次 ID 和异常类型，正文、数据库参数和文件路径不写入日志。

- 使用数据库时间判断等待窗口。必须为 FINALIZING 或 CLOSED，平台明确为 OFFLINE，存在逐字稿，至少有一条录制运行且全部是已停止的合成运行。下播时间与所有运行的结束时间都须达到 180 秒候选等待时长。未知平台状态、尾片仍在采集、缺稿等情况继续等待。
- 同场有未终止的部分报告任务时，由业务任务控制执行、重试、暂停和预算恢复。等待期间即使出现新缺口也不会另建任务绕过预算。人工取消后该场次停止自动调度。当前部分报告为人工稿时跳过。
- 候选查询不授予发布权限。沿用原入口复读覆盖与报告基线，相同快照复用已发布结果或同一业务任务。覆盖发生变化后按新快照创建任务。旧任务若在执行时发现输入过期，拒绝旧结果，后续扫描处理新输入。发布事务再次核验，保留历史版本和人工修改。
- 已发布场次仍会周期复核。定长分页约束每轮场次数，尚未压测大量历史会话或长时间直播。未启用真实供应商、完整标准报告、正式混合检索或前端入口。合成报告发布后由[独立扫描器](index.md)投递文本索引任务。

## 验证与回退

在 backend 目录执行。静态范围为 src/finintel/timeline/schedule.py 和 tests/integration/test_report_schedule.py。

- `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy` 均退出 0。
- `.venv/bin/pytest -q tests/test_coverage.py tests/test_timeline*.py --tb=short` 退出 0，13 项既有回归通过。
- [临时 PG17 联调](../../../backend/tests/integration/test_report_schedule.py)检查录制结束晚于下播、平台状态未知、单条分页、并发扫描、重复扫描、预算不足、迟到缺口和新旧版本衔接。统一命令及实测结果见[并行记录](../M1-parallel.md)。

无迁移。回退先停止 Worker 的 reports 扫描，核对已入队、执行中和预算等待任务，再回退扫描器；保留历史事件、账本、报告和媒体保护。
