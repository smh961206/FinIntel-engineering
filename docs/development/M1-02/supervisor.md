# M1-02 · 单机录制进程与租约

2026-12-17，进行中。依据 [ADR-013](../../adr/ADR-013.md) 和[采集契约](../../architecture/capture-media.md)实现。只在合成 MPEG-TS 上调用，未开启平台采集、真实账号、HTTP 或任意本地文件输入。外部接口仍受 M1-01、AT-044、AT-045 和真实授权限制。

## 处理边界

- [监管器](../../../backend/src/finintel/recording/supervisor.py)只接受已确认场次与上游传入的有限合成 TS。输入最多 64 MiB，校验 188 字节包同步，FFmpeg 固定参数、仅 pipe 输入、直接子进程独立组。一次输入同时输出 60 秒目标 MKV 和 6 秒目标 TS，两者按关键帧分段。处理超时 60 秒，失败或取消终止本次直接子进程并等待退出。
- [数据库租约](../../../backend/src/finintel/recording/lease.py)按博主行串行，校验存活博主与 ACTIVE、LIVE 场次。每次开录生成独立 UUID、同场递增 run_no、同博主递增 fence。租约 30 秒，每 5 秒检查长任务。记录运行代号、目录标识、PID、PGID，能读取 Linux procfs 时记录 PID 命名空间和进程启动 ticks。短事务使用数据库时钟，验证租约所有者、代次、到期时间与运行状态。外部进程不在事务中等待。
- 父进程和 FFmpeg 共享每博主的独占文件锁。必须使用同一个受控本地根目录，不可在线迁移或替换锁文件。父进程退出时仍由存活子进程持锁。过期接管还要核对旧运行的锁标识、原所有者和 fence。无法确认时拒绝接管，不对历史 PID 发信号。新场次或重启不覆盖旧目录。
- 录制完成后在工作线程读取两个 FFmpeg CSV 的实际时间边界，检查序列、区间和非空文件，计算 MKV 的 SHA-256，落盘后以硬链接发布不可覆盖的 manifest。提交终态前再次检查 fence，事务登记录像 MediaBlob、MediaArtifact、MediaSegment 和断流 RecordingGap。录像保留类别为 seven_days，整场封存前不提前设过期时间。只有数据库提交成功的结果交给独立音频解码；磁盘残留不能单独证明成功。
- 合成源结束视为断流，返回 RECONNECT_WAIT。下次录制要求再次确认 LIVE，提供前次封存终点与新起点。人工停止须显式恢复。跨 run 空洞由会话归约器计算。音频 Worker 使用已封存 TS，按实际 PCM 样本数映射音频时长。

## 本机检查

在 backend 目录执行。使用本机 FFmpeg 合成 8 秒 H.264/AAC 样本，数据库租约在单元测试中使用内存替身。PG17 链路的证据单独记录。

| 命令 | 结果 |
| --- | --- |
| `.venv/bin/pytest -q tests/test_recording_supervisor.py tests/test_recording.py tests/test_transcription_recording.py --tb=short` | 退出 0，12 项通过，含五博主并发、续录与时间缺口、继承锁、取消、失租、损坏输入和音频衔接 |
| `.venv/bin/ruff check src/finintel/recording tests/test_recording_supervisor.py` | 退出 0 |
| `.venv/bin/mypy src/finintel/recording tests/test_recording_supervisor.py` | 退出 0，6 文件 |

## 未验与回退

AT-002、AT-003、AT-012 仍保留正式验收。当前监管器按有限批次结束时封存，未实现长直播滚动消费、Spool 水位和磁盘保护。未验证 Linux 容器重启、进程崩溃三方对账、真实平台守卫、真实播放或 72 小时稳定性。同摘要引用共用数据库 Blob，重复文件和失败批次保留待对账，不能据目录自动清理。未开放平台入口或新增数据库迁移。回退先停止本批调用方并确认子进程退出，再撤回监管器、租约适配与测试，保留已写媒体及运行记录。
