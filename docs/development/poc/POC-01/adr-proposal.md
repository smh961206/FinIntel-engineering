# ADR 草案 · 合成流 POC 得到的媒体策略建议

- 状态：accepted_as_ADR-013
- 日期：2026-12-13
- 关联：ARCH-19～22、ARCH-40、POC-01
- 约束：本文件不修改已批准的 `docs/architecture/decisions.md`
- 正式决策：`docs/adr/ADR-013.md`（用户已于 2026-12-13 接受）

## 背景

POC-01 需要确认原始录像格式、音频旁路和浏览器回放策略。合成 HLS 环境已实际验证：

- Matroska stream copy 可以在真实关键帧边界产生 60 秒片。
- 同一 FFmpeg 视频+音频多输出在音频 FIFO 阻塞时不能隔离，视频不再增长。
- 同一 FFmpeg 即使输出多个本地文件，只要能把阻塞的音频消费端移到进程外，音频 worker 的 SIGSTOP/SIGKILL/积压不会改变主录像进程。
- 原始 MKV 不能直接假定所有浏览器均可播放；派生 H.264/AAC MP4 可播放和 seek。
- 真实 linux/arm64 容器中完成 stop/start、SIGKILL、源流暂停、持久卷和 manifest 恢复。

## 建议决策

1. 原始直播录像继续使用 Matroska，优先 stream copy，目标 60 秒并按实际关键帧切分。
2. 单路上游 FFmpeg 同时（a）stream copy 60 秒 MKV，（b）stream copy 6 秒本地 MPEG-TS spool；正式业务输入连接数保持为每路 1。
3. 独立音频 worker 只消费已封存的本地 6 秒 spool，生成 16 kHz、单声道、PCM16 WAV；5 个完整 spool 组成 30 秒任务，尾组按实际样本数封存并可由 15～60 秒策略调整。
4. 禁止把阻塞的音频 FIFO/网络输出作为上游 FFmpeg 的同进程输出；音频 worker 的故障不得进入采集进程关键路径。
5. 原始 MKV 保留不变；浏览器播放由独立派生任务生成 H.264/AAC MP4/HLS，失败不得反向阻塞或重启录制。
6. 重连必须新建 RecordingRun；HLS 重连从最新完整片开始，避免默认回看造成重复；gap 使用实测 PTS。
7. 异常 MKV 先保留原文件，再尝试受控 remux 恢复；恢复产物和原文件都保留引用，不以截断成功覆盖证据。
8. 启动恢复记录 runtime epoch、PID namespace、PID 1 start ticks、pid/pgid 和路径 marker；跨命名空间旧 PID只做状态回收，不发送信号。
9. 持久 manifest 必须与 DB/文件扫描三方对账，按 session/run/sequence 保持唯一，不允许覆盖已封存文件。

## 仍待验证

- Linux/amd64 目标容器运行；本次仅执行 linux/arm64。
- 6 秒 spool 在磁盘写入阻塞/磁盘满时的上游背压与清理策略。spool 和录像共享数据卷，POC 未做磁盘耗尽测试。
- 真实平台编码、协议、码率、签名 URL 和网络异常模式。
- 6 秒 spool 下正常完整 30 秒任务可用延迟中位数 `6.423s`，故障注入最大 `8.429s`；没有证据要求进一步缩短到 2 秒。

## 影响

- 每路增加 6 秒 TS spool、一个音频 worker 和短生命周期提取 FFmpeg；5 路目标下需要独立 watchdog、并发限制和 spool 积压指标。
- 本地原始媒体、short spool 和派生音频/播放媒体会增加磁盘占用，必须沿用 7 天、依赖 hold、磁盘阈值与清理规则。
- 需要按 session/run/segment 保存 PTS、samples、hash 和派生映射，不能使用序号乘固定时长。
- 本建议已写入 ADR-013；POC-01 媒体与容器门禁已经通过，不代表真实平台或 linux/amd64 已验证。
