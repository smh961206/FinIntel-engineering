# POC-03 抖音 UID 状态对照授权 · 2026-12-14 15:43

- 授权引用：`cap02-uid-status-compare-user-20261214-1543`
- 授权人：用户
- 时区：`Asia/Shanghai`
- 授权开始：`2026-12-14T15:43:40+08:00`
- 授权结束：`2026-12-14T16:43:40+08:00`
- 平台：抖音
- 请求类型：只读

## 目标

- 开播对照：
  `https://www.douyin.com/user/MS4wLjABAAAAhpDK50pfcIShQI4EYJX83cuNqLX8HCPycKsG4DMN-po`
- 未开播对照：
  `https://www.douyin.com/user/MS4wLjABAAAAz-Nssy-G6nNshJODTK3VpEpjWsH1pMHODDPexGS5K-D6EAo5iASK_qCGRb7M5Rbe`

## 本次范围

- 在两个目标主页提取并校验 `sec_uid` 和数字主播 UID。
- 每个目标执行一次 UID 直播状态查询；LIVE 时继续执行一次首方 reflow 身份校验。
- 使用登录 Storage State 和不带登录 Storage State 的授权 BrowserContext 做脱敏响应结构对照。
- 只保留身份、状态、脱敏结构指纹、布尔校验和耗时。

## 排除范围

- 不执行 `web/enter`、媒体解析或 HLS 录制。
- 不执行关注、评论、点赞、收藏、私信或交易等写操作。
- 不绕过验证码、DRM、访问限制或限频。
- 不记录二维码、Cookie、密钥、原始响应、`a_bogus` 或签名 URL。

## 停止条件

- 任一目标身份不一致、授权失效或出现平台限频时停止。
- 两个目标各完成一次状态查询，或 LIVE 目标完成一次 reflow 后停止。
- 授权到期后立即停止新的真实平台请求，不自动续期。
