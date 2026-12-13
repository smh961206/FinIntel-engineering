# POC-03 Stage B2 独立新授权预检（历史快照）

> 2026-12-14 ADR-015 修订后，本文件中的请求额度、预算授权和精确媒体 CDN 白名单均已失效。
> 文件保留为修订前预检证据；新的 Stage B2/B3 仍须取得平台、内容和时间授权，但不得重新创建
> 请求预算或逐域名白名单。

- 状态：`AWAITING_USER_ACTIVATION_AND_EXACT_MEDIA_CDN_REVIEW`
- 准备时间：2026-12-14
- 真实平台访问：`NONE`
- 历史授权复用：否

## 1. 本次用户授权范围

- 平台：B站、抖音
- B站目标：`https://space.bilibili.com/8739477`
- 抖音目标：`https://www.douyin.com/user/MS4wLjABAAAA6p5TFhYlqz_TXPBW0LPz3OuDvmghdxqB4WhDFXJslaUkoadExexYt0ASXiDw7nSU`
- 每平台业务 API：100 次
- 每平台登录请求：150 次
- 每平台页面导航：30 次
- 每平台静态资源：500 次
- 每平台媒体请求：300 次
- 每平台总请求：1080 次
- 每平台媒体字节：512 MiB
- 授权窗口：用户明确激活后 60 分钟
- 媒体保留：24 小时
- 单平台单场录制上限：10 分钟
- 媒体 CDN：尚未授权；仅在用户本地审核精确域名后另行确认

## 2. 已完成的离线门禁

- Ruff：PASS
- Ruff format：PASS
- mypy strict：PASS
- 宿主机 pytest：`60 passed, 5 skipped, 15 subtests passed`
- 容器 pytest：`65 passed, 15 subtests passed`
- Chromium 契约与 sandbox smoke：PASS
- 非 root UID/GID：`10001:10001`
- 只读根、无网络、`cap-drop=ALL`、`no-new-privileges`：PASS
- 镜像：`finintel-poc03@sha256:d9813847d26deeb289b6c8bc747a68162d9904c1e534d5f34f16f444ce1bd0ef`
- Docker Scout：751 个包，High/Critical 为 0

证据：

- `security-preflight/`
- `offline-container/`

## 3. 新增受控录制门禁

- FFmpeg 只连接容器内 `127.0.0.1` opaque 中继，不直接持有远端签名 URL。
- 中继在远端请求发出前通过 ADR-015 账本原子预占媒体请求和字节。
- 每个远端重定向跳次重新检查额度；跨 origin 重定向默认拒绝。
- 第二个 loopback 上游消费者被拒绝。
- 同一 FFmpeg 输入同时写 60 秒目标 MKV 和 6 秒有界 TS Spool。
- 独立本地 Audio Worker 只消费已封存 TS Spool，生成 16 kHz、单声道、PCM16 WAV。
- 实际录制时长受 600 秒硬上限约束。
- 原始远端 URL、签名参数、Cookie 和密钥不写入证据。

## 4. 待用户本地审核的 CDN 候选

下列域名只来自历史脱敏证据，用于本地审核提示，不代表本次已经观察或授权：

- B站媒体：`d1--cn-gotcha04.bilivideo.com`
- B站媒体：`d1--cn-gotcha09.bilivideo.com`
- B站历史重定向：`18803b4d1109f2c02fdf2e62a7e4cc5d.v.smtcdns.net`
- 抖音媒体：`pull-flv-f26.douyinliving.com`

本次实际 CDN 主机必须在激活后的只读发现请求中重新确认。发现阶段不得传输媒体字节；新主机或历史未列主机一律停止并等待用户另行确认。

## 5. 尚未执行

- 未创建预算授权。
- 未访问 B站、抖音真实页面或接口。
- 未下载媒体。
- 未运行 FFmpeg 真实平台录制。
- 未更新能力矩阵或把 POC-03 标记为 PASSED。
- 历史预算 FAIL 证据保持原样。
