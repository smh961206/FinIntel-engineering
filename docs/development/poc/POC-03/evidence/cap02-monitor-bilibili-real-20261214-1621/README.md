# POC-03 B站 CAP-02 持续检测与录制真实验证

- 日期：2026-12-14（Asia/Shanghai）
- 授权引用：`cap02-monitor-bilibili-user-20261214-1621`
- 授权窗口：`2026-12-14T16:21:36+08:00` 起 60 分钟
- 平台：B站
- 目标：`https://space.bilibili.com/260295435`
- 最终镜像：`finintel-poc03@sha256:9e57d233c85620e468fe7b03c08697472850463ff529b65e864ad447a0228ab4`
- 结论：CAP-02 在 POC-03 授权正常直播范围通过

## 结果

| 项目 | 实测 |
|---|---|
| 登录 | QR 扫码成功，官方 nav 校验 `VALID`，后续轮用 `STORED` |
| 自动绑定 | `binding_state=VERIFIED` |
| 目标 UID / 房间 UID | `260295435` / `260295435` |
| 标准房间号 | `8877477` |
| 首次开播检测 | 第 5 次轮询从 `UNKNOWN` 转为 `LIVE` |
| 下播前状态轮询 P95 | `897.918 ms`，8 个样本 |
| OFFLINE→LIVE 轮询间隔 | `30.606 s`，为相邻成功轮询的观测值，不是用户精确开播时刻 |
| 连续 OFFLINE | 5 次明确 OFFLINE |
| 会话结束确认 | 首次 OFFLINE 后 `122.493 s`，事件 `SESSION_ENDED` |
| 最终状态 | `live_status=0`、`provider_state=OFFLINE`、活动会话为空 |
| 1 分钟录制 | PASS |
| 录制媒体 | `60.003 s` 主分片 + `3.011 s` 尾片 |
| 编码 | H.264、AAC，1080×1920 |
| 解码检查 | ffprobe、packet probe、full decode 全部 exit 0 |
| 单上游 | PASS，最大并发 loopback 连接 1 |
| HLS 中继 | 15 次清单、19 个资源、43,339,514 bytes |
| 源文件 | 41,682,277 bytes，SHA-256 `b05f0bd6...eab43` |
| 音频 | 3 个 16 kHz 单声道 PCM16 任务 |
| Spool | 11 个 6 秒级分片 |

## 状态语义

- 直播中官方 `live_status=1`，映射 `LIVE`。
- 停止直播后先观察到 `live_status=2`；该值表示“轮播中”，不是主播正在直播。
  POC 保留原始值并在统一边界映射 `OFFLINE`。
- 最终状态回到 `live_status=0`，同样映射 `OFFLINE`。
- 不含目标主播直播的未知代码、网络、鉴权和结构异常仍映射 `UNKNOWN`，不会当作下播。

## 增量发现并修复

真实复测发现并修复了三个离线测试未覆盖的问题：

1. 同步 Playwright 状态探测必须在独立线程执行，不能运行在 `asyncio.run()` 的事件循环内。
2. 60 秒录制只产生一个完整视频分片；验收不能固定要求两个 60 秒分片。
3. B站 `live_status=2` 是“轮播中”，必须映射 `OFFLINE` 才能正确确认结束直播。

第一次录制产生的 58.616 秒 H.264/AAC 分片本身可完整解码；失败原因是短录制验收条件错误。
原始失败证据保存在 `recording-failed-v1/`，未覆盖或改写。修复后在同一授权窗口重新录制通过。

## 安全与数据处置

```text
docker scout cves --only-severity critical,high
Indexed 751 packages
No vulnerable package detected
```

- 最终镜像为 linux/arm64，Chromium sandbox 保持开启。
- 平台操作仅限读取目标主页、官方直播 API 和授权媒体。
- 未执行关注、评论、投币、收藏、分享或交易。
- 未记录 Cookie、AES 密钥、二维码或带签名的完整媒体 URL。
- 测试结束后已删除临时 AES-256-GCM Storage State、密钥、二维码和全部媒体目录。
- 媒体保留时间：0 小时，符合本次授权。

## 证据目录

- `authorization.md`
- `bilibili-auth-check.json`
- `bilibili-room-binding.json`
- `monitor-v1/`：修复前的首次监控；证明 UNKNOWN 中断不会结束会话。
- `monitor-v2/`：最终状态机；包含 OFFLINE→LIVE、连续 OFFLINE 和 SESSION_ENDED。
- `recording-failed-v1/`：第一次短录制及错误验收条件，保留失败原貌。
- `recording-success-v2/`：修复后的 1 分钟完整录制及 ffprobe/解码证据。
- `image-critical-high-v3.sarif`：最终镜像 Critical/High 扫描结果。
