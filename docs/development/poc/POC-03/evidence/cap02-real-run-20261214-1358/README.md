# POC-03 CAP-02 直播取流与录制复测 · 2026-12-14 13:58

- 授权引用：`cap02-user-20261214-1358`
- 授权窗口：`2026-12-14T13:58:03+08:00` 至 `2026-12-14T15:58:03+08:00`
- 平台：B站、抖音
- 目标：用户指定的 B站主页 `8739477` 与抖音目标主页
- 平台请求：只读
- 临时登录态、密钥和二维码：测试结束后已删除
- 录制媒体：保留 24 小时，预计 `2026-12-15T14:15:00+08:00` 后由工作区清理任务删除

## 结果

| 路径 | 结果 | 录制时长 | 视频分片 | Spool | PCM16 音频 |
|---|---|---:|---:|---:|---:|
| B站 FLV | PASS | 301.72s | 6 | 51 | 11 |
| B站 HLS | PASS | 303.99s | 6 | 52 | 11 |
| 抖音 `web/enter` HLS | NOT_LIVE / UNKNOWN | 0s | 0 | 0 | 0 |

### B站

- 自动绑定得到标准房间号 `545068`，目标 UID `8739477` 与房间 UID 一致。
- FLV 使用授权 BrowserContext 取得的官方直播 API、单上游 loopback 中继和 FFmpeg。
- FLV 包含 5 个完整 60 秒分片及 1 个 `0.678s` 尾片；全部视频分片完成解码，
  音频为 16 kHz 单声道 PCM16。
- HLS 包含 5 个完整 60 秒分片及 1 个 `9.131s` 尾片；清单和资源全部经过
  单上游 loopback 中继，共 91 次清单请求、104 个资源请求。
- 两条路径均未记录远端媒体 URL。

### 抖音

- 用户完成扫码后，目标主页能够进入自动解析流程。
- 主页未暴露正在直播的房间，执行器返回错误 `NO_ROOM`。
- 证据状态固定为 `provider_state=UNKNOWN`、`binding_state=UNRESOLVED`。
- 未执行直播录制，也未把未开播状态伪装成成功。

## 数据处置

- AES-256-GCM Storage State、密钥和二维码已删除。
- 只保留脱敏结果、哈希、ffprobe 元数据和非敏感遥测。
- 临时媒体根目录：
  `/tmp/finintel-poc03-cap02-20261214-1358.hm28c5`
- 媒体目录只含 FLV/HLS 录制产物，不含登录态或密钥。

## 证据文件

- `summary.json`
- `bilibili-room-binding.json`
- `bilibili-flv/live-recording.json`
- `bilibili-flv/ffmpeg-progress.txt`
- `bilibili-flv/ffprobe/`
- `bilibili-hls/live-recording.json`
- `bilibili-hls/ffmpeg-progress.txt`
- `bilibili-hls/ffprobe/`
- `douyin/room-binding.json`
- `douyin/login-status.json`
