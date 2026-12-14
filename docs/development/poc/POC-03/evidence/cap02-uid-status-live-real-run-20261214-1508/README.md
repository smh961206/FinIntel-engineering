# POC-03 抖音 UID 状态优先完整录制 · 2026-12-14

- 授权引用：`cap02-uid-status-live-user-20261214-1508`
- 授权窗口：`2026-12-14T15:08:02+08:00` 至 `2026-12-14T17:08:02+08:00`
- 决策：ADR-029
- 镜像：`finintel-poc03@sha256:797f386b9e93de2ae2698732246ca75e6a52fecd37fcd6d72b6a15dbf0808030`
- 平台：抖音
- 目标 `sec_uid`：
  `MS4wLjABAAAAhpDK50pfcIShQI4EYJX83cuNqLX8HCPycKsG4DMN-po`
- 平台请求：只读

## 结果

状态：`PASS`

| 项目 | 实测 |
|---|---|
| 目标数字主播 UID | `74907973890` |
| UID 直播状态 | `1`（LIVE） |
| 单场 `provider_room_id` | `7719020248250288950` |
| reflow 房间状态 | `2` |
| 长期 `web_rid` | `434577089759` |
| 身份校验 | PASS |
| HLS 录制时长 | 302.998s |
| 视频分片 | 6（5×60s + 4.015s 尾片） |
| Spool | 51 |
| PCM16 音频任务 | 11 |
| HLS 清单请求 | 135 |
| HLS 资源请求 | 154 |
| 源文件 | 748,974,736 bytes |

## 验证链路

1. 授权主页首方资料取得数字主播 UID `74907973890`。
2. `/webcast/distribution/check_user_live_status/` 返回 LIVE 和单场 room ID
   `7719020248250288950`。
3. `/webcast/room/reflow/info/` 返回相同 room ID、目标 `sec_uid` 和长期 `web_rid`
   `434577089759`。
4. 授权 Chromium 打开 `live.douyin.com/<web_rid>`，页面生成 `web/enter`。
5. `web/enter`、UID 状态和 reflow 的 room ID 一致，主播 `sec_uid` 匹配。
6. 选择 HLS，经单上游 loopback 中继录制；所有分片完成解码和关键帧检查。

## 首次尝试限制

第一次录制在约 284.48s 时因 HLS 分片缺失、时间戳损坏和 CDN 连接超时返回 FAIL。
FFmpeg 和分段器均正常退出，失败来自上游媒体完整性。失败证据保存在
`attempt-1-failed/`，未将其改写为成功。

同一授权窗口内第三次尝试复用有效会话，完成 5 分钟录制并 PASS。第二次尝试因会话复核
进入扫码流程后中止，没有生成媒体。

## 安全门禁

```text
docker scout cves --only-severity critical,high \
  local://finintel-poc03:uid-status-live-20261214-1508
exit=0
critical=0
high=0
medium=0
low=0
packages=751
```

## 数据处置

- 二维码、AES-256-GCM Storage State 和密钥已删除。
- 未记录 Cookie、密钥、`a_bogus` 值或签名媒体 URL。
- 测试过程中临时媒体约 4.1 GB；用户复核后要求立即删除，精确临时目录
  `/tmp/finintel-poc03-uid-status-live-20261214-1508.XH2rLi` 已删除，对应定时清理任务
  已移除。

## 证据文件

- `douyin-room-binding.json`
- `douyin-live-discovery.json`
- `live-recording.json`
- `ffmpeg-progress.txt`
- `ffprobe/`
- `attempt-1-failed/`
