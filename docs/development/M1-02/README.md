# M1-02 · 会话状态与封存音频

当前实现与缺口见[主线复核](../M1-live-audit-20261226.md)和[现行路线](../roadmap.md)。[12 月 27 日逐项复核](acceptance-20261227.md)区分运行版本、离线证据与自然实播。[早期完成度审计](completion-audit.md)保留 24 个验收 ID 的历史证据。该审计区分 POC、合成覆盖与正式 M1-02 证据，任务状态仍以 `progress.yaml` 为准。

2026-12-18 验证见[稳定性专项、抖音复查与关场自动验收](acceptance.md)。关场验收和 72 小时运行观察均独立于采集。

已部署的[后台开播检测与工作台](live-monitor.md)单独记录。以下为离线组件实现，整体验收仍在进行。依据 [ADR-013](../../adr/ADR-013.md)、[直播间绑定 V2](../../architecture/live-room-binding-v2.md) 和[采集契约](../../architecture/capture-media.md)。没有启动 Collector、登录、取流、录制真实平台或调用付费服务。

## 边界

- [会话归约](../../../backend/src/finintel/recording/session.py)接收已经核验的本地场次和 UTC 观测。连续成功 OFFLINE 满 120 秒才进入结束处理，UNKNOWN 打断计时，迟到观测不改状态。新场次先结束旧场。断流后须有新 LIVE 确认，手动停止还须显式恢复。恢复时增加 run_no，拒绝旧代媒体。首帧偏移为零，传入由 PTS 映射得到的连续区间，按相邻区间生成有原因和精度的缺口。
- [音频解码器](../../../backend/src/finintel/recording/audio.py)只接收同一 run 有序连续、已封存的 TS 字节，每批五片，断流或结束时可提交少于五片的尾批。调用方负责封存校验、顺序及起点。FFmpeg 子进程只允许管道，输出 16 kHz 单声道 PCM16，按实际样本数写 WAV 头。run_id 为 UUID，seq 从零开始。start_ms 为会话偏移，end_ms 为起点加实际样本时长向上取整到毫秒。下一批起点须独立映射，避免累计舍入。
- 本批解码器设置单次输入 128 MiB、输出 60 秒和处理 30 秒的防护上限。超限报错，由上游保留封存片供恢复。此处未设置生产磁盘容量、队列或清理策略。

## 验证

在 backend 目录执行，宿主机 FFmpeg 9.1，含 libx264 和 AAC。首次合成流自适应场景切换导致关键帧边界与测试预期不同，测试固定 GOP 并关闭场景切换，生产解码仍按实际样本计数。

| 命令 | 退出码 | 范围 |
| --- | --- | --- |
| `.venv/bin/pytest -q tests/test_recording.py` | 0 | 5 项。覆盖下播确认、重连与缺口、手动停止及换场、真实本地 FFmpeg 双输出到 WAV、异常输入 |
| `.venv/bin/ruff check src/finintel/recording tests/test_recording.py` | 0 | 无告警 |
| `.venv/bin/mypy src/finintel/recording tests/test_recording.py` | 0 | 4 个文件 |

[测试](../../../backend/tests/test_recording.py)在临时目录生成 32 秒合成媒体，单输入 stream copy 输出目标 60 秒 MKV 和 6 秒 TS，结束后解码五片和尾片。双输出命令属于测试夹具。AT-003、CAP-03/04 仅有局部证据。尚未验证正式单路和五路监管、进程恢复、数据库租约和 fence、PTS 提取、磁盘有界积压及补提、播放器或平台门禁。真实链路仍依赖 M1-01，不能由这些测试判定通过。

无 API、数据库迁移、部署变更。回滚时同步撤回引用上述组件的联调测试及组件。下一步可离线开发封存清单与 PTS 映射。
