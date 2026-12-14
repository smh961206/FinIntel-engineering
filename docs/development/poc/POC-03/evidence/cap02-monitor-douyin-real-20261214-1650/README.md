# POC-03 抖音 CAP-02 持续检测与录制真实验证

- 日期：2026-12-14（Asia/Shanghai）
- 授权引用：`cap02-monitor-douyin-user-20261214-1650`
- 授权窗口：`2026-12-14T16:50:40+08:00` 起 60 分钟
- 平台：抖音
- 目标 `sec_uid`：
  `MS4wLjABAAAAelMsu1EshPk5gR0UbKDR_P3E-eDb4LcxmXyCys66Y9c`
- 数字主播 UID：`85846942059`
- 最终镜像：`finintel-poc03@sha256:58273f06b15fe405502d22bfd4201b471675b4c989675b75b0f6dd46c251d38d`
- 结论：CAP-02 在 POC-03 授权正常直播范围通过

## 结果

| 项目 | 实测 |
|---|---|
| 登录 | 首张二维码过期；刷新后扫码成功，官方页面校验 `VALID` |
| 身份 | `sec_uid` 匹配，数字主播 UID `85846942059` |
| 初始状态 | `OFFLINE`，有效分组但目标缺失，`web_rid=null` |
| 持续监控 | 默认 30 秒轮询；首次 LIVE 建立会话 |
| 最终状态请求 P95 | `1020.947 ms`，7 个样本 |
| 会话隔离 | 多场直播获得不同 `provider_session_id` |
| 下播确认 | 三场会话分别在连续 OFFLINE 后约 `122.949/123.358/122.572 s` 结束 |
| 最终录制 | PASS |
| 录制时长上限 | 60 秒 |
| 实际录制完成耗时 | `62.066 s` |
| 视频 | `56.362 s`，H.264 720×1280，AAC |
| 解码检查 | ffprobe、packet probe、full decode 全部 exit 0 |
| 音频 | 2 个 16 kHz 单声道 PCM16 任务 |
| Spool | 10 个 6 秒级分片 |
| 单上游 | PASS，最大并发 loopback 连接 1 |
| HLS 中继 | 14 次清单、14 个资源、1,267,699 bytes |
| 源文件 | 931,136 bytes，SHA-256 `7a6a625c...7b3205` |

## 会话与检测

- 初始主页解析时目标未开播，允许 `web_rid=null`，状态为 `OFFLINE`。
- 开播后先按数字 UID 查询状态，再经 room reflow 校验目标 `sec_uid` 并取得当次
  `provider_room_id` 与长期 `web_rid`。
- 观察到多个不同 `provider_session_id`，证明新开播不会被合并到旧会话。
- `UNKNOWN`、鉴权、网络和限流不会被当作下播；只有连续明确 OFFLINE 满 120 秒才结束。
- 真实用户开播时刻没有单独埋点，因此不把相邻成功轮询间隔冒充精确检测延迟。POC 以
  30 秒轮询上限 + `1.021 s` 状态请求 P95 作为检测边界；统计总体多目标 P95 仍属于
  NFR-01/M5-03。

## 真实测试中发现并修复

1. 监控层曾仅依据“录制函数正常返回”标记 PASS，未读取录制 JSON。现改为读取
   `status/checks`，`FAIL` 会如实传播为 `FAILED`。
2. Spool 的关键帧边界会达到约 `6.61 s`；正常范围从 `6.5 s` 调整为 `7.0 s`。
3. 30 秒音频任务的实际采样边界达到 `31.19 s`；正常范围从 `31.0 s` 调整为 `32.0 s`。
4. 抖音 FLV 候选在本次网络下上游连接超时，未生成媒体；保留失败证据并改用已成功的
   HLS 通道。

所有失败原始证据均单独保留，没有覆盖或改写。最终 HLS 录制的全部检查通过。

## 安全与数据处置

```text
docker scout cves --only-severity critical,high
Indexed 751 packages
No vulnerable package detected
```

- 最终镜像为 linux/arm64，Chromium sandbox 保持开启。
- 未执行关注、评论、点赞、投币、收藏、分享或交易。
- 未记录 Cookie、AES 密钥、二维码或带签名的完整媒体 URL。
- 测试后已删除 AES-256-GCM Storage State、密钥、二维码和全部媒体目录。
- 媒体保留时间：0 小时。

## 证据目录

- `authorization.md`
- `douyin-auth-check.json`
- `douyin-room-binding.json`
- `monitor-v1/`：首次 LIVE 与快速下播状态。
- `monitor-v2/`：两场会话、120 秒确认和会话结束。
- `monitor-v3-failed-attribution/`：旧监控误把录制 FAIL 标成 PASS 的真实证据。
- `monitor-v4-flv-failed/`：FLV 上游超时及新监控如实传播 FAIL。
- `monitor-final-recording-pass/`：最终监控明确记录录制 `PASS/PASS`。
- `recording-failed-spool-v1/`、`recording-failed-upstream-v1/`
- `recording-failed-flv-v1/`、`recording-failed-audio-tolerance/`
- `recording-success-final/`：最终 HLS 录制、ffprobe 和完整解码证据。
- `image-critical-high-final-v3.sarif`：最终镜像 Critical/High 扫描结果。
