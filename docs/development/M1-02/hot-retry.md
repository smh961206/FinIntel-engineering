# 已发现直播的热重试与低等待续录

2026-12-19。对应 [ADR-117](../../adr/ADR-117.md) 和 M1-02 / AT-001、AT-003、AT-054、CAP-04。无数据库迁移、无 API/Web/DTO 变更。

## 目标与边界

用户要求从发现直播到结束直播不丢录播。已经收到的媒体必须完整保存；平台、CDN、网络、进程或主机完全不可用期间从未收到的数据不能凭软件补造，仍须如实显示实际缺口。可关闭的是 FinIntel 自己造成的等待：失败运行结束后，不再固定等下一次 30 秒监控周期。

## 行为

- 直播捕获任务在 `AutoRecorder` 返回后，读取本场会话和最新 `RecordingRun`。只有会话未结束且现有 `automatic_retry` 接受该运行事实时才保持热重试。
- 重试等待按第 1、2、3……次可恢复尝试依次为 **1、2、4、8、16、30、30…秒**，上限 30 秒。等待后主动调用正常的 `LivePoll.poll`，重新核对平台状态、绑定、授权、限流与租约；只有返回同一场 LIVE 才再次调用自动录制。
- 明确 OFFLINE、关闭场次、手停、绑定/授权变化、终止格式或权限错误、`Limited`、本人验证及不可恢复异常立即退出热重试。平台返回 429 时，正常 `poll` 写入共享冷却，当前捕获任务停止，不重置限额。
- 候选轮换、滚动封存、可信前缀、完整关闭 MKV 末片和自然结束最终清单规则保持原样。热重试只缩短重新取得有效 LIVE/租约和媒体地址的等待。

## 验证

- `PYTHONPATH=src .venv/bin/python -m pytest -q tests/test_auto_capture.py --tb=short`：退出码 0，**98 passed**。新增回归确认 1～30 秒退避、终止失败和关闭场次不热试，以及任务在一次热重试后主动 `poll` 并再次调用同场录制。
- `PYTHONPATH=src .venv/bin/python -m pytest -q tests --ignore=tests/integration --tb=short`：**772 passed**；唯一 Unix 套接字权限用例在沙箱外单独复跑 **1 passed**。
- `bash scripts/test_m1_pipeline.sh`：退出码 0，**126 passed**。
- Ruff、格式和 `live_poll.py` mypy 退出 0；本轮未改前端，上一轮 Web 279 项与构建结果保持有效。

## 发布与回滚

提交 `3745512`，发布目录 `data/releases/hotretry117-3745512.RRlxAw`。21:51:50 Collector 更新为实例 `3df9090c402d` 并健康；部署前后只读门禁均为 `protected_nonexempt=0`、`exempt=0`，仅重建 Collector，API、DB、Worker、Scheduler、授权出口和 Web 实例均未变化。容器挂载 `hotretry117-3745512.RRlxAw/collector-src`，`live_poll.py` SHA-256 `67086c51…d399`、`bili_trial.py` SHA-256 `de3e4054…c056` 与发布文件一致。发布后活动场次、未结束运行和有效租约均为 0。

当前申明辉两个平台监控仍由用户侧关闭，尚无重新开启后的自然直播样本；热重试与即时重查的真实等待、真实断流缺口和最终封存继续等下一场验证，进度保持 `mock_only`。回滚只需恢复上一版 Collector 源码；已登记运行、媒体、缺口和审计不回写。
