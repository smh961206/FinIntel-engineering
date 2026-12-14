# POC-03 抖音 CAP-02 直播取流与录制复测 · 2026-12-14 14:17

- 授权引用：`cap02-douyin-user-20261214-1417`
- 授权窗口：`2026-12-14T14:17:13+08:00` 至 `2026-12-14T16:17:13+08:00`
- 平台：抖音
- 目标：用户指定的抖音主页
- 平台请求：只读
- 临时登录态、密钥和二维码：测试结束后已删除
- 录制媒体：保留 24 小时，预计 `2026-12-15T14:26:00+08:00` 后由工作区清理任务删除

## 结果

状态：`PASS`

| 项目 | 实测 |
|---|---:|
| 自动绑定长期 `web_rid` | `434577089759` |
| 单场 `provider_room_id` | `7719020248250288950` |
| 目标 `sec_uid` 校验 | PASS |
| `web/enter` 页面签名请求 | PASS |
| HLS 录制时长 | 302.42s |
| 视频分片 | 6（5×60s + 2.029s 尾片） |
| Spool | 51 |
| PCM16 音频任务 | 11 |
| HLS 清单请求 | 136 |
| HLS 资源请求 | 154 |
| 媒体源文件 | 604,413,157 bytes |

## 校验

- `web/enter` 由授权 Chromium 页面自身生成，Adapter 只捕获该精确路径 JSON。
- 长期 `web_rid` 与目标主页 `sec_uid` 匹配，主播身份校验通过。
- 媒体经单上游 loopback 中继拉取，FFmpeg 不直接连接远端 CDN。
- 全部视频分片完成关键帧检查、流复制边界检查和全解码。
- 音频为 16 kHz 单声道 PCM16，11 个音频任务无错误。
- 录制末段覆盖到 5 分钟目标，尾部封存正常。
- 未记录 Cookie、访问令牌、`a_bogus` 值或签名媒体 URL。

## 数据处置

- AES-256-GCM Storage State、密钥和登录二维码已删除。
- 只保留脱敏结果、哈希、ffprobe 元数据和非敏感遥测。
- 临时媒体根目录：
  `/tmp/finintel-poc03-cap02-douyin-20261214-1417.eJIw3X`
- `ffmpeg_exit_code=255` 是按时长停止后的受控 FFmpeg 终止；
  `ffmpeg_transport_exit_ok=true`，分片与音频校验均通过。

## 证据文件

- `summary.json`
- `douyin-room-binding.json`
- `douyin-live-discovery.json`
- `live-recording.json`
- `ffmpeg-progress.txt`
- `ffprobe/`
