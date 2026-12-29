# M1-02 关场核验与全局保护回归

2026-12-30，AT-003、AT-005。处理 [ADR-311 恢复套件](live-recovery-311.md) 执行时遇到的夹具冲突。依据 [部署保护规则](../../architecture/deployment.md#开发测试部署保护门禁)，每次 PG 与媒体回归前均从主线执行 `backend/.venv/bin/python -B scripts/check_live_recovery.py --service collector`。只在未发现受保护对象时使用本机新建的临时 PG17、合成音视频、私有套接字与模拟平台。没有操作业务会话、队列、录制文件或生产数据库。

## 故障和排查边界

- 修复前 `bash scripts/test_m1_pipeline.sh --live-recovery` 的游标 16 项和授权 13 项通过，业务 169 项通过、3 项失败，退出 1。封存后的 FLV 核验返回 2，B 站与抖音正常录制的只读验收返回 `BUSY`。
- 换全新临时库，仅跑三个已关场分卷和双平台两项，分卷均通过，双平台仍失败。沿 `recording_protected` 的直接调用路径复查同类入口，再单跑默认套件的 B 站 `test_direct_continuous[limit]`，同样返回 2。前者受其他用例在共享库预留的未结束对象干扰，后两处夹具在关闭合成会话后仍遗留自身的直播监控状态。
- 生产检查在有未结束会话、直播或未知游标、未结束运行和有效租约时正确让行。保留 [生产保护](../../../backend/src/finintel/recording/reclaim_status.py)、[只读验收](../../../backend/src/finintel/recording/acceptance.py) 和[归档检查](../../../backend/src/finintel/recording/archive_check.py) 原判定。另查删除拒绝路径和独立副本回归，前者先校验已删除对象，后者自身覆盖忙碌与空闲边界，本轮未改这两类用例。

## 调整

1. [临时 PG 入口](../../../scripts/test_m1_pipeline.sh) 在无参数与 `--live-recovery` 两个混合套件中，仅在本机新建容器内、测试数据写入前克隆空模板。归档分组只用同端口、同应用角色的独立库，随测试容器一起释放。独立 `--archive-audio` 继续用自己的新库。[连接选择](../../../backend/tests/integration/live_fixture.py) 拒绝非回环地址、默认端口、端口不符、所有者账号、附加连接参数等输入，见[连接测试](../../../backend/tests/integration/test_live_fixture.py)与[入口测试](../../../scripts/test_worker_resume_entry.py)。
2. [双平台自动录制](../../../backend/tests/integration/test_auto_record.py) 在两次开播时都写回模拟监控状态。关场后先确认仍有直播游标时必须返回 `BUSY`，再写回本用例的离线观测，核对解码成功、索引完整和故意损坏时的失败。[B 站重连](../../../backend/tests/integration/test_bili_start.py) 逐次写回 119 秒、未知中断、重新连续 120 秒的状态及最近成功时间，仅在确认关场后执行整场核验。
3. [尾段恢复](../../../backend/tests/integration/test_recording_tail.py) 要求临时库确实空闲。移除共享库忙时绕开自动核验或提前返回的路径。保留忙时让行、探针超时、锁占用、批次中途开播和完整、截断、空文件的逐项验证。

## 复核记录

- `PYTEST_ADDOPTS="-k '(test_deferred_spool_recovers_independently_closed_video and False-True) or (test_auto_record and (bilibili-False-False or douyin-False-False)) or (test_direct_continuous and limit)'" bash scripts/test_m1_pipeline.sh` 单独复核 6 项通过，另有 276 项未选择。退出 0。
- 在仓库根目录设置 `P=backend/.venv/bin/python` 后运行 `PYTHONPATH=backend/src:backend/tests:scripts "$P" -B -m pytest -q --tb=short -p no:cacheprovider scripts/test_{worker_resume_entry,evaluate_audio_batches}.py backend/tests/test_r4_audio_tail.py backend/tests/integration/test_live_fixture.py backend/tests/test_{recording_acceptance,archive_check,archive_audio,archive_hls,notice_archive}.py`，212 项通过，退出 0。
- `bash -n scripts/test_m1_pipeline.sh`，在 `backend` 下对上述六个 Python 文件运行 `.venv/bin/ruff format --check`、`.venv/bin/ruff check` 和 `MYPYPATH=tests:tests/integration:../scripts .venv/bin/mypy --follow-imports=silent`，均退出 0。
- 00:56:26 保护为空后执行 `bash scripts/test_m1_pipeline.sh --live-recovery`，依次 16、13、172 项通过，退出 0。01:01:05 重新检查无保护对象后运行无参数 `bash scripts/test_m1_pipeline.sh`，282 项通过，退出 0。01:08:15 再检查后运行 `bash scripts/test_m1_pipeline.sh --archive-audio`，12 项通过，退出 0。不同入口存在重复用例，不相加计数。
- `backend/.venv/bin/python -B scripts/check_task_consistency.py` 与 `--current` 两种口径均覆盖 73 项，`git diff --check` 退出 0。

本项只改测试入口、夹具与说明。无业务迁移、上线或服务重启，回退可撤销该项测试提交。保留独立应录清单、双平台连续两场、自然断流与真实高码率尾音的待验状态。01:08 只读查询在本机录制器更新后仍无自然新场，可独立推进 M2-01 联合调度回归。
