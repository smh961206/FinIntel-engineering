# 直播连续捕获与真实断流复验

2026-12-19。范围是 M1-02 常态自动录制的连续取流、FFmpeg 容错、真实时间缺口、B 帧边界和自动重试状态。实现与 ADR 见 [ADR-118](../../adr/ADR-118.md)。

## 真实事故

申明辉抖音场次 `afe6834c-30a4-47e0-ab7e-3071ed012cfc` 于 21:56:45 自动建场。只读观察期间没有重启、停录、改配置或修改媒体。

| 运行 | 开始 | 结束 | 结果 | 已登记终点 |
| --- | --- | --- | --- | --- |
| 1 | 21:56:46 | 21:57:16 | `RecorderProcessFailed` | 14,082 ms |
| 2 | 21:57:28 | 21:58:23 | `RecorderProcessFailed` | 91,213 ms |
| 3 | 21:58:33 | 21:59:28 | `RecorderProcessFailed` | 158,467 ms |
| 4 | 21:59:36 | 22:00:02 | `SpoolTimelineError` | 184,769 ms |
| 5 | 22:00:12 | 22:00:15 | `PRECHECK / LEASE_STALE` | 无媒体 |

第 5 轮后超过 100 秒没有第 6 轮，期间场次仍为 `ACTIVE/LIVE` 且无有效租约。WebUI 与查询结果一致：顶部依次出现直播中启动、录制中、录制中断、录制失败及等待下播确认；回放保留中间真实片段，但在录制缺口处停止，开头与尾部标记不可用。

实际文件只在容器只读查询，未交给 FFmpeg 转码、未登记历史补写。第 4 轮 `spool-000002.ts` 的 DTS 严格递增；一次相邻帧从 DTS 16.527 秒到 16.582 秒，PTS 从 16.582 秒前跳至 17.848 秒，PTS-DTS 为 1.266 秒。旧校验误拒，新的测试保留这一真实形状，同时继续拒绝 PTS 早于 DTS、重复 PTS、DTS 倒序和损坏包。

## 修复

- 直播 FLV 输入移除 `-xerror`，使用 `+discardcorrupt` 和 mux 队列保护；stderr 只做有界内存读取并压成固定分类，退出码和分类写入运行记录，原始 stderr 不落库、不写日志。
- 自动录制在半截 FLV 标签、连接异常或读取超时后保持同一 FFmpeg 进程，用本次运行已确认的官方内存候选换线。正常完整标签边界的 EOF 先封存当前段，再由热重试建立下一段。
- 新连接只省略首连接已经接受过的 FLV 解码配置；未知或变化的视频/AAC 配置不做静默拼接。媒体正文不改写，时间戳按真实等待跨度前移。
- 无媒体 reflow 瞬时租约/状态/线路失败继续热重试；仍可自动恢复的 `FAILED`、`INTERRUPTED`、`STOPPED` 运行在只读投影中显示等待自动重试。

## 验证命令与结果

| 命令 | 结果 |
| --- | --- |
| `backend/.venv/bin/python -m pytest -q tests --ignore=tests/integration --tb=short`，沙箱外执行 | 退出 0，790 项通过 |
| `bash scripts/test_m1_pipeline.sh` | 退出 0，临时 PG17 完整回归 127 项通过 |
| `backend/.venv/bin/ruff check` 与 `ruff format --check`，范围为变更源码和测试 | 退出 0 |
| `backend/.venv/bin/mypy`，范围为六个变更源文件 | 退出 0 |
| 真实 FFmpeg 生成两段 FLV，首段中途截断后同进程续接 | 自动录制专项通过；最终只有一条 `STOPPED` 运行、`stream_reconnect_count=1`、两次媒体尝试，封存片段超过 18 秒 |

## 发布与真实验收边界

## 发布核对

- 发布目录 `data/releases/capture118-2w5qaycp`。API 以 `retry116-d3e5122.oG4Sai/api-src` 为基线仅替换 `live_read.py`；Collector 以 `hotretry117-3745512.RRlxAw/collector-src` 为基线仅替换 `bili_trial.py`、新增 `flv_continuity.py` 并替换 `packet_edges.py`、`retry.py`、`supervisor.py`。
- API 重建前与 Collector 重建前均执行 ADR-104 只读门禁，结果均为 `protected_nonexempt=0`、`exempt=0`、`total=0`。没有受保护或豁免的在途对象。
- API 实例 `02ebc7b761a3` 更新为 `28d5230e851a`，Collector `3df9090c402d` 更新为 `0144d45ce2ae`；两者健康且重启次数为 0。其它 DB、Worker、Scheduler、Web、授权出口五个常驻实例未重建，七个服务均健康。
- 容器内 `live_read.py` 及五个 Collector 文件 SHA-256 与本提交逐一一致；无数据库迁移。发布后旧事故场次 `CLOSED/OFFLINE`，无活动运行或有效租约，申明辉抖音监控保持开启并处于 `OFFLINE`。
- 真实验收仍未完成：下一场自然抖音直播需验证新版本首次媒体、持续录制、真实断流续接、缺口、自然下播封存和 WebUI/回放。上述发布核对不把临时 PG17 或合成媒体提升为真实平台通过。

回退时先在空闲状态确认门禁通过，恢复 API `retry116-d3e5122.oG4Sai/api-src`、Collector `hotretry117-3745512.RRlxAw/collector-src`，只重建对应服务；已登记运行、原始媒体、缺口与审计不回写。

## 2026-12-19 新版本真实直播复验

- 22:31:52 自动发现申明辉抖音新场 `9703cc9d-0684-456c-b5dc-2b4c7b2d61be`。首轮直连 reflow 先命中瞬时 `transport/business` 并回退官方授权页，运行 1 于 22:31:55 以 `PRECHECK/NETWORK` 结束且没有媒体；热重试在 22:31:56 创建运行 2。
- 运行 2 从 22:31:56 持续至 22:38:33，以 `STREAM_ENDED` 正常封存。实录 394,750 毫秒、7 个 MKV、66 个 TS，登记断流缺口 0，未触发同进程换线，无 FFmpeg 错误、无有效租约残留。场次于 22:40:44 正式 `CLOSED/OFFLINE`。
- 只读归档验收退出 0：`封存验收通过 1 次 7 片 394750 ms`、`已登记断流续录区间 []`。7 片摘要、时间轴和逐片音视频完整解码通过。
- WebUI 实时阶段顶部始终显示“直播中 · 录制中”，时长、租约与实时画面更新；下播后显示“已结束”、起止时间及已录时长 00:06:34。归档回放可播放，定位到 00:06:19 后媒体 `readyState=4` 且无错误。
- 仍有一个后续问题：直连 reflow 瞬时回退使发现到首份媒体约有 5 秒启动延迟，另见 [capture-start.md](capture-start.md)。用户已确认约 3 分钟处播放器回到开头是其主动操作，不是播放器故障。本次未在运行中修改或重启。
