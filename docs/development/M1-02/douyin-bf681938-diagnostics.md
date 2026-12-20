# 李大霄抖音场次录制异常与诊断弹窗复核

场次 `bf681938-dd55-4dee-812e-c80d2d391ada`，运行 `ba16aa73-f361-4e8e-9fea-ebe4b70a40e3`。以下时间均为北京时间，日期 2026-12-20。

## 只读排查

| 时间 | 证据 |
| --- | --- |
| 19:26:54.275 | 监控发现直播，启动唯一一次录制运行 |
| 19:26:55.358 | 收到首份 FLV 媒体，耗时约 1.082 秒 |
| 20:17:16.688 | 最后收到媒体 |
| 20:17:20.689 | 标记媒体接收停滞，日志记录 `媒体上游重连 reason=TIMEOUT count=1` |
| 20:17:31.322 | 运行结束，状态 INTERRUPTED，原因 FAILURE。相近时间 Collector 日志记录 `录制停止 OSError` |
| 20:19:55.829 | 审计记录 `recording.raw_input_recovery`，原始 FLV 前缀 420466655 字节，恢复尾段 23.592 秒 |
| 20:23:49.941 | 会话确认结束 |

候选连接失败累计为 DNS_NAME_NOT_FOUND 五次、IPC_TIMEOUT 一次。最后候选失败为 IPC_TIMEOUT。运行未记录 recoverable_failure、FFmpeg 退出码或错误分类。Supervisor 将非容量、非预检的一般异常归为 FAILURE，BiliTrial 记录的异常类为 OSError。现有日志未记录 errno、调用栈及失败操作，无法确认具体操作系统错误，也无法证明 DNS 或 IPC 超时直接导致该异常。OSError 不属于当前明确允许继续恢复录制的 RecorderProcessFailed 或 SpoolTimelineError 分类。本场无第二次录制运行。末次收件与确认关场间隔不能用于推算实际漏录。

## 文件与核验状态

- 数据库登记 51 个视频分片，跨度 0 至 3024205 毫秒，累计 3024189 毫秒。八处 2 毫秒 PTS 片界合计 16 毫秒，运行记录八处音频衔接证据。
- 正式最终清单 manifest.json 不存在，最后滚动清单 rolling-000100.json 存在。原始 FLV 恢复审计及末段 recovered-tail-000050.mkv 存在。恢复后终点由 3000613 毫秒延伸到 3024205 毫秒。
- 运行的 media_gap_validation 为 VERIFIED，media_gaps 为空，记录范围内没有已确认的双轨 MEDIA_DISCONTINUITY。media_validation_state 为 PARTIAL，表示正式录像独立恢复核验已经完成、临时直播 TS 分片仍待复核。tail_unverified 属于原异常封存证据。
- 回放接口 media_gap_pending 同时涵盖缺口扫描待完成、媒体 PENDING/PARTIAL 和延期归档。前端原先用该标志覆盖质量汇总的已核验结论，导致两条互相混淆的提示。

本次采用 PostgreSQL 只读事务、已有 Collector 日志、清单存在性及文件元数据检查。未重新执行逐包扫描或解码，未改变媒体、数据库、运行状态或部署。

## 弹窗优化

双轨缺口结论依据 recording_quality，回放待核验标记仅补充证据范围。分列正式录像文件、临时直播分片及延期归档状态。FAILURE 显示录制流程异常结束并明确具体错误未提供。并列已录时长和时间轴跨度，技术指标采用自适应双栏。复制内容按相同证据口径输出。

离线 fixture 复现本场单次 FLV 运行、PARTIAL、缺口汇总 incomplete=false、零处双轨缺口及回放 pending=true。相关前端 190 项测试、TypeScript、ESLint、Prettier、临时目录 Vite 构建通过。未做真实浏览器复验或部署。后续若要定位同类 OSError 的底层原因，应另行完善安全的异常分类、阶段、errno 等诊断证据，避免记录 URL 和凭证。
