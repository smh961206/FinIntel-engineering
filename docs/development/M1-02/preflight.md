# M1-02 · 合成录制启动前复核

2026-12-17。补充 [AT-044](../../product/PRD.md) 和 [CAP-03](../../architecture/capture-media.md) 的离线验证。沿用 [ADR-026](../../adr/ADR-026.md)、[ADR-054 提案](../../adr/ADR-054.md) 和[合成候选](candidates.md) 的边界。

## 启动前检查

[观测入口](../../../backend/src/finintel/recording/monitor.py)保留本进程内的绑定快照与短时平台租约引用。两者不纳入打印结果，不得持久化或序列化传出。调用方已匹配本地场次并取得录制租约后，在启动合成进程前立即调用[复核入口](../../../backend/src/finintel/recording/preflight.py)。

1. 首次观测必须为 LIVE 且有未过期候选，观测时刻不能早于本地场次检测时间或晚于当前时间。
2. 按账号、UID、博主、房间、绑定修订号和场次复核启用状态。合成运行须为 STARTING，录制代次、租约持有者、场次和 fence 必须相符，租约以数据库时钟为准。
3. 使用同一平台租约再次读取合成状态及候选，不能通过刷新租约替代已失效的授权。请求期间不持有数据库事务。
4. 响应后重新查询上述数据库条件并复核平台租约。两轮候选各自必须仍有未到期项。任何异常均须中止启动，不能回退到旧结果。

两次观测不证明同一真实平台场次或实际 URL 一致，检查与进程启动间也存在竞态窗口。当前仅支持已匹配场次的合成 TS，未授权真实访问、取流或持久化媒体地址。

[合成启动入口](../../../backend/src/finintel/recording/bili_capture.py)从已匹配场次读取账号，先校验会话资格，首次筛选通过后由监管器获取租约。在录制事务结束、创建媒体目录前执行限时 25 秒的二次检查。有效录制租约内失败则登记 FAILED 并释放租约，租约失效仍由对账机制处理。只有合成 TS 经管道送入 FFmpeg。

## 验证与回退

在 backend 下，对 src/finintel/recording/{bili,monitor,preflight}.py 和 tests/test_recording_preflight.py 执行 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy`。首次类型检查发现测试未收窄模拟调用参数，补充非空断言后均退出 0。`.venv/bin/pytest -q tests/test_recording_{bili,candidates,preflight}.py --tb=short` 退出 0，48 项通过。临时 PG17 及启动联调见[并行记录](../M1-parallel.md)。

无迁移和公开接口。回退前停止新增合成启动请求，等待在途运行结束，同步回退调用入口、快照字段、复核模块与对应测试。不得绕过检查启用平台录制。

## 2026-12-18 · 最后一次授权查询期间的录制接管

最终数据库复核移至最后一次异步授权查询之后。录制租约和运行行使用 PostgreSQL `FOR SHARE ... SKIP LOCKED`，接管事务占用写锁时直接拒绝本次启动。短查询返回后同步核验进程内授权租约和两份候选期限。不会跨外部请求或进程启动持有数据库行锁。复核返回后到实际启动之间仍有竞态窗口，未验证跨主机运行。

[临时库测试](../../../backend/tests/integration/test_bili_start.py)在单连接池中暂停末次授权读取，另一协程使录制租约失效或完成旧代模拟对账后领取新代。旧调用应拒绝启动，不创建媒体目录，不覆盖新租约或过期运行。未接管的过期运行仍交给正常对账。

backend 下运行 `.venv/bin/ruff check`、`.venv/bin/ruff format` 和 `.venv/bin/mypy`，范围为 src/finintel/recording/preflight.py、tests/test_recording_preflight.py 和 tests/integration/test_bili_start.py，退出 0。`.venv/bin/pytest -q tests/test_recording_preflight.py --tb=short` 退出 0，10 项通过。临时 PG17 执行结果见[并行记录](../M1-parallel.md)。无新增迁移或公开 API，回退前停止合成启动并复核过期运行。

## 2026-12-18 M1-02 · AT-053 开录前并发变更

B 站合成启动的最后一次查询以 `FOR SHARE SKIP LOCKED` 检查博主、账号、场次、录制运行和租约。任一行正被更新时以 `TARGET_STALE` 放弃本次启动。无关字段的写入也可能使本次检查保守拒绝。事务在启动前结束，释放锁到创建进程之间仍存在竞态。

`backend/tests/integration/test_bili_start.py` 以两个连接分别模拟账号关闭监控、博主停用和场次转为 UNKNOWN，要求写事务未提交时及时拒绝，回滚后再次复核成功。仅覆盖合成路径，无真实平台或部署验证。无迁移，回退时停止合成启动调用方并撤回 `backend/src/finintel/recording/preflight.py` 及对应测试，保留录制数据。

- 修复前在仓库根目录执行 `PYTEST_ADDOPTS="-k pending_target_change" bash scripts/test_m1_pipeline.sh`，退出 1，三例均未抛出预期异常。
- backend 下对上述两个 Python 文件执行 `.venv/bin/ruff check`、`.venv/bin/ruff format --check` 和 `MYPYPATH=tests/integration .venv/bin/mypy`，均退出 0。
- 修复后仓库根目录 `bash scripts/test_m1_pipeline.sh` 退出 0，临时 PG17 通过 56 项。backend 下 `.venv/bin/pytest -q tests/test_recording_preflight.py --tb=short` 退出 0，10 项通过。
