# ADR-127 录制与媒体核验解耦复核

关联 [ADR-127](../../adr/ADR-127.md)、M1-02 及 ADR-126 历史回归。2026-12-20。

## 独立复核证据

- 以本机 DouyinLiveRecorder `f731dd2` 的持续输入、录制退出后媒体处理设计为参考，使用 FinIntel 单上游、录制租约及不可变证据实现。
- 合成本地 FLV 中模拟滚动 TS 核验持续失败，仍收到整个输入并在原运行归档约 40 秒完整录像。已公布前缀不变，未通过核验的 TS 不登记为可信音频源。
- 使用线程阻塞媒体核验超过 5 秒，独立录制心跳及后续输入保持，核验恢复后正常封存。
- 以真实 FFmpeg 子进程提前退出注入故障。原始 FLV 完整保存，正常流结束后独立派生，源文件及正式录像前缀保留，恢复录像完整解码。独立回放门禁核对原始输入关闭证据和视频清单。
- 对历史 B 站场次 `d200a01ff32648cfb528851040b60a0c` 的六个已关闭 MKV 只读逐包检查，起止与 CSV 一致。另构造 17 fps、两个 B 帧、跨 60 秒边界的 66 秒 FLV，首片 CSV 从零开始但实际首个音频包 PTS 为 95 ms，第二片音频比关键帧提前 116 ms。修正独立录像核验，以首片有界编码重排延迟及后继视频关键帧为证据，末端视频包时长仍须匹配 CSV，完整解码双轨。

## 已执行验证

| 命令 | 结果 |
| --- | --- |
| `pytest -q tests/test_input_journal.py tests/test_input_recovery.py tests/test_recording_rolling.py tests/test_recording_supervisor.py tests/test_recording_prefix.py tests/test_archive_check.py` | 124 项通过，退出 0。 |
| `bash scripts/test_m1_pipeline.sh` | 临时 PG17 最终 139 项通过，退出 0，包含 B 站、抖音正常结束后独立派生及恢复流程再次接管共四组实际 FFmpeg/数据库/回放验证。 |
| `pytest -q tests/test_recording_rolling.py::test_independent_video_verification_accepts_b_frame_segment_boundaries tests/test_input_recovery.py` | B 帧片界修正及输入恢复四项通过，退出 0。 |
| `pytest -q tests --ignore=tests/integration --deselect=tests/test_bili_trial.py::test_bili_auto_serial_connections` | 852 项通过，退出 0；唯一临时 Unix 套接字用例受控单跑通过。 |
| `pytest -q tests/test_recording_rolling.py::test_continuous_capture_survives_pending_spool_and_seals_video` | 时间边界异常和媒体探测超时两种故障注入均通过，退出 0。 |
| `pnpm exec vitest run --maxWorkers=1`、`pnpm typecheck`、`pnpm api:check` | 20 文件、285 项通过，类型及生成契约一致，退出 0。 |
| `pnpm exec vite build --outDir /private/tmp/finintel-adr127-web-independent` | 隔离构建通过，已有包体积警告，退出 0。 |

测试期间的运行保护只读门禁四项均为零，无保护对象及豁免对象。测试使用本地合成流及临时数据库，历史样本只做静态文件逐包读取。未连接平台、未改实际账号状态。

## 运行环境独立复核

发布快照 `data/releases/journal127-j0sjrq8v` 的 API、Collector 两份源码均与工作区 11 个修改及新增源文件逐字节一致。09:22 实际 API `57c3acb54bd9`、Collector `50a754cc4d72` 挂载该快照，七个常驻服务健康，其他实例保持。Web 现行入口与独立隔离构建摘要同为 `a54df78d35a6ae73fbd5ec10781c2c2732a80a7f090873a080cf172e8bab2ff4`。新版采集容器内三个录制模块导入通过。四项录制保护门禁均为零，无豁免对象；B 站 09:22:02.955425 为 OFFLINE，下一轮 09:22:07.955425，仍为五秒监控。抖音按现有单平台设置待切换。无数据库迁移。

## 正式发布

- 2026-12-20 依实际容器挂载创建独立快照 `data/releases/journal127-j0sjrq8v`，比较完整 Compose 配置，仅 API 和 Collector 的 `/app/src` 来源改变。发布前只读查四种保护对象，结果 `[]`，没有受保护或豁免对象；只更新 API `57c3acb54bd9` 与 Collector `50a754cc4d72`，七个常驻服务全部健康。
- 原子更新 Web 哈希资源与入口，入口容器内外 SHA-256 同为 `a54df78d35a6ae73fbd5ec10781c2c2732a80a7f090873a080cf172e8bab2ff4`。旧入口保存在发布目录；录制三关键模块 SHA-256 与工作区一致。无数据库迁移。
- 09:22:15 B 站轮询成功、OFFLINE，下一轮 09:22:20；抖音按用户原单平台选择仍未启用直播监控。已请用户准备新的自然实播。此时没有新场次录制，WebUI 真实播放仍待下一场。09:23:39 B 站再次成功轮询，下一轮 09:23:44。
- 发布前最终复跑输入、滚动、前缀和归档 112 项全部通过；本地 Unix 套接字限制项单跑 1 项通过；十个录制模块 mypy、相关 Ruff/格式 17 文件、`git diff --check` 均通过。已恢复文件重复派生须摘要一致，原 FLV 完整关闭证据已提交时才允许异常接管重新派生。四个参数化用例使用不同长度的合成媒体，避免共享临时 PG17 的合法内容去重跨用例引用隔离文件目录；完整管线再次通过 139 项，94.89 秒，退出 0。

## 后续正式验收

- 实际 B 站、抖音自然开播至下播各一场，记录真实开播时间、发现时间、首媒体、持续录制、自然关闭和完整起中尾回放，核对 WebUI 页头及归档。真实五路并发、72 小时运行及资源容量仍需专项验收。
- 用户授权、平台网络异常、共享磁盘保护和本地进程整体崩溃仍可能造成未收到的流；不得虚构缺失画面。新输入文件与现有 MKV、TS 同属原始录制证据，七天业务保留周期与未完成恢复的持有策略需纳入长期资源验收。
