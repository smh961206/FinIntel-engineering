# Stage B1 真实测试前补充检查

本轮只使用本地 HTTP 服务和合成 Playwright 页面，不访问真实平台。

| 检查 | 实现/结果 |
|---|---|
| Playwright 隐藏重试 | `route.fetch(..., max_retries=0)`；APIRequestContext `context.get(..., max_retries=0)` |
| APIRequestContext 500 | 单次调用只命中服务器 1 次 |
| HTTP Client 隐藏重试 | 不使用自动 redirect handler；仅显式 `attempts`，每次独立预留 |
| 重定向 | 每一跳重新 scope/额度检查；浏览器与 HTTP 客户端均覆盖 |
| 跨 origin 凭证隔离 | 跨 origin redirect 在目标请求发出前拒绝；Authorization/Cookie 不转发 |
| 浏览器后台网络 | 禁用 BackgroundNetworking、NetworkPrediction、Prerender、Preconnect、Sync |
| Service Worker/Worker | Service Worker 属性禁用，Worker/SharedWorker 禁用 |
| WebRTC/WebTransport | 构造器禁用 |
| WebSocket | 路由拦截并关闭，不连接服务器 |
| Beacon | `sendBeacon` 返回 false 且无网络命中 |
| FFmpeg 直接连接 | 当前测试镜像无 FFmpeg；网络执行器静态扫描无 subprocess/FFmpeg 调用 |
| 未知媒体长度 | chunk 原子预占并释放未使用余量 |
| 并发媒体流 | 4 路并发共享 40 bytes 预算，文件总量与账本均为 40 |
| Range | `Range: bytes=2-5` 收到 4 bytes，按实际字节计数 |
| 授权到期 | 在途慢速媒体流下一 chunk 前中止 |
| 授权撤销 | 在途慢速媒体流下一 chunk 前中止，部分文件进入清理 |
| 实际命中 | 测试服务器命中与账本请求/字节计数由测试分别断言 |
| Security Gate | 最终补充镜像 High/Critical=0 |
