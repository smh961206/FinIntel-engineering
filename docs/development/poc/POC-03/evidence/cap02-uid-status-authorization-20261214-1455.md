# POC-03 抖音 UID 状态优先直播授权 · 2026-12-14 14:55

- 授权引用：`cap02-uid-status-user-20261214-1455`
- 授权人：用户
- 时区：`Asia/Shanghai`
- 授权开始：`2026-12-14T14:55:12+08:00`
- 授权结束：`2026-12-14T16:55:12+08:00`
- 平台：抖音

## 目标

- 抖音主页：
  `https://www.douyin.com/user/MS4wLjABAAAAz-Nssy-G6nNshJODTK3VpEpjWsH1pMHODDPexGS5K-D6EAo5iASK_qCGRb7M5Rbe`

## 本次范围

- 从授权主页首方资料取得数字主播 UID。
- 按数字 UID 查询直播状态；未开播允许 `web_rid=null`。
- 开播后由当次 `provider_room_id` 经首方 reflow 校验并解析长期 `web_rid`。
- 通过授权 Chromium 页面生成的 `web/enter` 响应进入 HLS 取流，最多录制 5 分钟。
- 只执行只读请求、身份校验、媒体录制和脱敏证据归档。
- 临时媒体保留 24 小时；Cookie、二维码、密钥和签名 URL 不进入聊天、日志或版本库。

## 限制

- 不执行关注、评论、点赞、投币、收藏、私信或交易等平台写操作。
- 不绕过验证码、DRM、访问限制或平台限频。
- 目标未开播或状态无法确认时只记录 `NOT_LIVE/UNKNOWN`，不伪造成功。
- 授权到期后立即停止新的真实平台请求，不自动续期。
