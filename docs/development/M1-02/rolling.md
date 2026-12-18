# M1-02 · 录制中的音频交接与磁盘保护

2026-12-17，离线实现。沿用 [单上游契约](../../adr/ADR-013.md) 和[监管边界](supervisor.md)。AT-002、AT-003、AT-012 仍待正式验收。

## 交接与恢复

[监管器](../../../backend/src/finintel/recording/supervisor.py)在 FFmpeg 输入运行期间按 100 毫秒间隔检查。FFmpeg 已写完整 CSV 行、后继 TS 文件已创建且前五片时间连续时，[滚动索引](../../../backend/src/finintel/recording/rolling.py)在工作线程计算 SHA-256、同步文件、发布只增不改的前缀清单。清单包含此前所有完整批次。使用硬链接和目录同步防止覆盖。音频解码和 ASR 在监管器之外运行。

[租约](../../../backend/src/finintel/recording/lease.py)按当前 fence 短事务更新 RecordingRun 的 manifest、manifest_sha256、audio_batches 和 last_end_ms。消费者只读已提交清单。FFmpeg 成功退出后，复核全部已发布前缀，再提交完整清单和尾片。已提交前缀的中断运行标为 INTERRUPTED，未封存的尾片不参与补投。仅有磁盘清单、缺少数据库提交时须保留待对账。

PgLeaseStore.recovery_point 只读检查归属和租约。有效租约拒绝接管，未留下前缀的失败批次不提供恢复终点。恢复调用方仍须重新确认 LIVE、核对偏移及录制意愿，持有独占锁，重新创建 run。已中断前缀的偏移采用 TS 清单终点，精确音频边界由音频投递方复验。未验证异常退出时的 MKV 尾片恢复、容器重启及 SQLite 对账。

## 本机保护与验证

RollingPolicy 默认保留 128 MiB 可用空间，每个合成批次的 TS 高水位为 128 MiB。启动前按输入大小四倍估算额外空间，录制期间和退出后再检查磁盘余量和批次 TS 占用。触发保护时终止当前录制，保留已有文件。候选参数仅用于本地合成流，周期检查可能有瞬时超量。未提供文件系统硬配额、跨进程容量预留、长期积压清理或生产磁盘压力保证。

在 backend 执行。首次使用 FFmpeg 原生 readrate 时，运行中交接测试超时，未通过。改用对齐 TS 包的分块管道，合成样本最多 40 份，readrate 指每秒供给份数，默认 0 即不限速。此选项仅用于测试窗口，不能用于测量平台时延。

| 命令 | 结果 |
| --- | --- |
| `.venv/bin/pytest -q tests/test_recording_rolling.py tests/test_recording_supervisor.py --tb=short` | 退出 0，10 项通过。含 40 秒合成流运行中读首批并校验摘要，尾片封存、低空间拒绝、模拟运行中磁盘压力、模拟租约及归属检查 |
| `.venv/bin/ruff check --fix` 与 `.venv/bin/mypy`，范围为 src/finintel/recording 下的 supervisor.py、lease.py、rolling.py 和 tests/test_recording_rolling.py | 均退出 0，4 文件 |

无迁移。回退前须停止新投递，待子进程退出并核对 INTERRUPTED 和 RECORDING 前缀未完成的媒体任务。已有清单及业务记录保留，消费者和监管器须一同回退。

## 2026-12-18 限容演练与加速长录制

在仓库或发布目录运行 `bash scripts/test_m1_pipeline.sh --storage-check`。使用临时 PG17、本机采集镜像、只读源码和独立 32 MiB tmpfs，不挂载业务媒体和登录凭证。

1. 供给 80 秒合成 TS 并保持输入打开。第一片 MKV 封存后，在内存盘创建 17 MiB 占位，使可用空间低于本次设置的 16 MiB 保留线。录制进入 INTERRUPTED，消费端复核两批共 10 个 TS。已封存 MKV 完整解码，无摘要尾片保留并跳过解码。低空间再次启动未创建第二次运行。
2. 只对合成副本等长修改一个字节，尾片检查拒绝。诊断命令退出 1，分别报告摘要不符、缺少摘要和运行级复核。未登记片段未进入回放。只释放占位文件，新建合成场次重新开录并封存两片，旧尾片仍在。
3. 在容器可写层加速处理 1800 秒合成流。验证 300 个 TS、30 个 MKV、视频摘要与回放时间轴，终点 1800064 毫秒，无登记缺口。媒体时长不代表连续运行了 30 分钟。

初次误用仅适用于 RECORDING 的对账函数，退出 1，改用中断后实际消费路径。之后生成长样本超过 20 秒，退出 1，仅该样本生成超时调至 90 秒。最终命令退出 0。独立快照在 backend 执行 `PYTHONPATH=src .venv/bin/python -m pytest -q tests/test_tail*.py tests/test_recording*.py tests/test_archive_check.py`，首次两项读取测试缺少现行接口必填字段，补齐后 122 项通过，1 条 Starlette 弃用警告。变更文件 Ruff、mypy 和脚本语法检查通过。

仅发布诊断及演练工具，无迁移。回滚可使用上一版工具目录。未测业务卷硬配额、长时间多路并发、实际写满磁盘或损坏媒体自动修复。下一步在隔离卷验证多路并发和容量临界条件。

基于 995b045 加本轮改动的独立快照运行 `bash scripts/test_m1_pipeline.sh`，临时 PG17 管线 75 项通过，退出 0。

### 4115074 部署复验

在本机 `data/releases/4115074/` 发布只读诊断和演练工具。发布目录分别运行 `bash scripts/test_m1_pipeline.sh --storage-check`、`bash scripts/test_m1_pipeline.sh --container-restart` 均退出 0，压力释放后新场封存成功，30 分钟合成录像终点 1800064 毫秒，重启演练再次验证缺口 [60064,65064) 毫秒。提交归档独立运行基础管线 75 项、上述单测 122 项通过，Ruff、mypy、静态设计检查退出 0。7 个业务容器健康，8080 健康检查 200。本轮未重启业务容器或操作真实场次。
