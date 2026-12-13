# ADR 草案 · 合成流 POC 得到的媒体策略建议

- 状态：proposed_for_user_review
- 日期：2026-12-13
- 关联：ARCH-19～22、ARCH-40、POC-01
- 约束：本文件不修改已批准的 `docs/architecture/decisions.md`

## 背景

POC-01 需要确认原始录像格式、音频旁路和浏览器回放策略。合成 HLS 环境已实际验证：

- Matroska stream copy 可以在真实关键帧边界产生 60 秒片。
- 同一 FFmpeg 视频+音频多输出在音频 FIFO 阻塞时不能隔离，视频不再增长。
- 独立音频 FFmpeg 阻塞时录像继续。
- 原始 MKV 不能直接假定所有浏览器均可播放；派生 H.264/AAC MP4 可播放和 seek。

## 建议决策

1. 原始直播录像继续使用 Matroska，优先 stream copy，目标 60 秒并按实际关键帧切分。
2. 音频使用独立、受 Supervised 的 FFmpeg 旁路进程，16 kHz、单声道、PCM16 WAV、目标 30 秒；产品化可采用 15～60 秒可配置范围。
3. 不在正式录制中依赖“同一 FFmpeg 多输出”保证故障隔离。
4. 原始 MKV 保留不变；浏览器播放由独立派生任务生成 H.264/AAC MP4/HLS，失败不得反向阻塞或重启录制。
5. 重连必须新建 RecordingRun；HLS 重连从最新完整片开始，避免默认回看造成重复；gap 使用实测 PTS。
6. 异常 MKV 先保留原文件，再尝试受控 remux 恢复；恢复产物和原文件都保留引用，不以截断成功覆盖证据。
7. 启动恢复先验证 pid/pgid/启动身份/路径 marker；无法确认旧进程终止时拒绝新开录。

## 仍待验证

- 在目标容器、只读根文件系统和资源限制下重跑上述路径。
- 2 秒 HLS 源和 60 秒 MKV 目标的封片延迟中位数在该环境约 3.1 秒；如果实时派生/预览有更严格目标，需要验证更短源片或 fMP4/TS。
- 真实平台编码、协议、码率、签名 URL 和网络异常模式。
- Linux/amd64 与 arm64 的目标容器行为。

## 影响

- 录像与音频进程数增加；5 路目标下需调度 5 个独立音频 FFmpeg，并进行独立 watchdog。
- 本地原始媒体和派生媒体双写会增加磁盘占用，必须沿用 7 天、依赖 hold、磁盘阈值与清理规则。
- 需要按 session/run/segment 保存 PTS、samples、hash 和派生映射，不能使用序号乘固定时长。
- 容器重启门禁通过前，POC-01 和 CAP-04 保持 PARTIAL/IN_PROGRESS。
