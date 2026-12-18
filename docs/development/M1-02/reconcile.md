# M1-02 · 合成录制异常退出对账

2026-12-17。沿用 ARCH-19、[ADR-013](../../adr/ADR-013.md)、[ADR-054 提案](../../adr/ADR-054.md) 和[滚动交接约定](rolling.md)。覆盖 AT-003、AT-012 部分离线场景，未完成正式验收。

## 判断与处置

[扫描器](../../../backend/src/finintel/recording/reconcile.py)按运行 ID 分页读取租约过期的合成运行，默认每页 8 条。只检查同一博主、同一场次、同一 fence 的未结束运行。复用监管器的非阻塞排他锁并核对锁标识，FFmpeg 仍持锁时跳过。受控卷和锁文件须在整个生命周期内保持不变。

- 未提交滚动批次且没有残缺的清单元数据时，运行记为 FAILED，没有新的恢复位置。
- 有已提交前缀时，在数据库事务外复核滚动清单摘要、会话、运行、fence、每批五片、从运行起点开始连续的时间范围、TS 长度及摘要、最后终点。重新锁定租约与运行，确认数据库时钟已过租约期限、所有者和快照未变，才记为 INTERRUPTED。结束时间为对账确认时刻，媒体偏移仍取已封存前缀。
- 两种终态均保留未核验尾片并标注 tail_unverified。过期但缺锁、清单损坏、状态或归属不符时，保留原运行等待排查。[租约](../../../backend/src/finintel/recording/lease.py)拒绝未对账的恢复位置查询和直接接管。对账不推断下播、不发信号、不自动拉流、不把目录中的孤立文件当作已发布媒体。

## 验证与回退

在 backend 目录执行，静态检查范围为 src/finintel/recording 下 lease.py、reconcile.py 和 tests/test_recording_prefix.py、tests/integration/test_recording_reconcile.py。

- `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy` 检查上述 4 文件均退出 0。
- `.venv/bin/pytest -q tests/test_recording_prefix.py tests/test_recording_rolling.py --tb=short` 退出 0，6 项通过。
- [临时 PG 测试](../../../backend/tests/integration/test_recording_reconcile.py)由测试进程持真实文件锁模拟子进程存活，使用合成字节验证有效租约、过期持锁、损坏、对账后重复扫描和新代次接管。另检查过期未对账时禁止补投、确认有效前缀后可补投。统一执行结果见[并行记录](../M1-parallel.md)。

未模拟真实断电、容器重建、SQLite 对账与 MKV 末片修复。无新增迁移。回退前暂停扫描、接管和补投，逐项核查过期未结束的运行，保留媒体和对账记录，再同步回退扫描器及租约逻辑。
