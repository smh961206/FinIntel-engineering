# M1-02 · 未登记录像对账

2026-12-17。沿用 [ADR-013](../../adr/ADR-013.md)、[ADR-054 提案](../../adr/ADR-054.md)和[异常退出对账](reconcile.md)，覆盖 AT-003、AT-012 的部分离线场景。

## 两种可信范围

- [滚动检查点](../../../backend/src/finintel/recording/rolling.py)同时记录已经关闭的 MKV 名称、长度、摘要和实际区间。要求 FFmpeg 已写完整 CSV 行、有后继文件、时钟连续、录像终点不晚于本次 TS 前缀终点。后续片保持未确认。旧格式无录像摘要时沿用仅确认 TS 前缀的行为。
- [监管器](../../../backend/src/finintel/recording/supervisor.py)等 FFmpeg 成功结束并封存完整清单后，先在有效租约下提交最终清单摘要，随后提交终态。若第二次提交前中断，[尾片复核](../../../backend/src/finintel/recording/tail.py)按前一次事务记录的摘要重新打开清单，检查场次、run、fence、切片名称、大小、摘要、时钟、已发布前缀与最终范围。最终摘要尚未提交时，磁盘上即便有完整清单也仅确认已登记的滚动前缀。

[扫描器](../../../backend/src/finintel/recording/reconcile.py)持原始录制锁，在事务外完成文件检查。随后锁定租约与运行，核验数据库时钟、所有者、代次和快照，拒绝已有后续运行的录像补登。同一事务登记录像、缺口和运行结果，完整清单恢复至 RECONNECT_WAIT，可继续按既有流程补投尾批。仅前缀时维持 INTERRUPTED 和 tail_unverified，未核验尾片保留。摘要不符时跳过该运行，等待复核。重复扫描不重建已提交的媒体。

## 证据和边界

- backend 下 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/mypy` 覆盖 src/finintel/recording、tests/test_tail_inputs.py 和 tests/integration/test_recording_tail.py，共 12 文件，退出 0。
- backend 下 `.venv/bin/pytest -q tests/test_recording*.py tests/test_tail_inputs.py --tb=short` 退出 0，31 项通过，含越界片保留、摘要变化、旧格式与缺口。
- [临时 PG 联调](../../../backend/tests/integration/test_recording_tail.py)使用 8 秒和 80 秒本机合成流，分别在最终摘要提交后和提交前注入异常。核验篡改拒绝及并发重复扫描，统一命令及结果见[并行记录](../M1-parallel.md)。

仅覆盖受控单机卷、合成输入和过期未结束运行。未自动认领无摘要的文件，未修复损坏 MKV，未验证真实断电、跨卷替换或播放器。无新增迁移和 API。回退前停止监管和扫描，先复核尚未完成的最终清单与在途补投，保留既有文件、摘要和媒体记录。

## 2026-12-18 M1-02 · AT-003、AT-012 无滚动检查点时中断

`backend/tests/integration/test_recording_tail.py` 新增 8 秒合成样本，清单落盘后、登记最终摘要前注入写入失败。使租约过期后扫描两次。没有已提交的滚动检查点时，运行以 FAILED 结束并保留 tail_unverified 标记，不生成媒体分段、不写恢复终点，原清单和录像逐字节不变。沿用原有对账规则。仅新增测试，回退不影响存量数据。

仓库根目录 `bash scripts/test_m1_pipeline.sh` 退出 0，临时 PG17 共 59 项通过。未模拟主机断电或真实平台故障。下一步可验证中断后同一场次重新开录时不会引用未确认尾片。

## 2026-12-18 M1-02 · AT-003、AT-012 同场次重新开录

`backend/src/finintel/recording/lease.py` 中，读取恢复点和领取录制租约共用封存终点检查。跳过无封存数据的 FAILED 运行。最新 RECONNECT_WAIT 或 INTERRUPTED 运行必须有合成标记、正整数批次数和终点，缺失时停止恢复。没有历史封存位置时只允许空前序终点和零起点。

`backend/tests/integration/test_recording_tail.py` 分别构造首次短录制失败、已有完整录制后短录制失败。先尝试把未登记清单的终点传回监管器，再按数据库恢复点重新录制。检查拒绝旧偏移时不消耗代次，成功时运行序号和 fence 各加一。无前序时不生成缺口。有前序时用合成起点指定 12 秒断流，只登记一个 DISCONNECT 区间。重复对账不登记失败尾片，旧文件保持原样。`backend/tests/test_recording_rolling.py` 补充缺少批次数的拒绝用例。

- 修复前仓库根目录执行 `PYTEST_ADDOPTS="-k short_unregistered_manifest" bash scripts/test_m1_pipeline.sh` 退出 1。无历史封存时未抛出租约冲突，有历史封存时通过。
- backend 下对上述三个文件执行 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`MYPYPATH=tests/integration .venv/bin/mypy`，均退出 0。`.venv/bin/pytest -q tests/test_recording*.py` 退出 0，86 项通过，Starlette TestClient 有一条弃用警告。
- 修复后仓库根目录执行 `bash scripts/test_m1_pipeline.sh` 退出 0，临时 PG17 共 60 项通过。

无数据库迁移或部署。回退前停止合成续录并等待进程退出，撤回租约模块及测试，保留运行和媒体记录。未验证真实平台时钟、主机断电或播放器缺口展示。下一步可离线核验播放器查询断流区间时不会跨缺口引用其他片段。
